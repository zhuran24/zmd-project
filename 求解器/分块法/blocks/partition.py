"""分块只有两个动作。split 翻译已经做出的决定，verify_partition 从父题复核交接。

所有框和口位都用全局坐标。每次穿越都产生一对同号口，不对物料做净额抵消。
本模块不选择切法、加载割、猜口位或调用求解器。
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from itertools import combinations

from .contract import BlockContract, Box, OPPOSITE, Pin, Power, Rect, Restrictions
from .contract import coverage, Count
from .flow import balance
from .validate import require, validate


@dataclass(frozen=True, slots=True)
class Region:
    frame: Rect
    specs: tuple[Count, ...] = ()
    boxes: tuple[Box, ...] = ()
    quota: tuple[Count, ...] | None = None


@dataclass(frozen=True, slots=True)
class Exchange:
    src: int
    dst: int
    item: str
    rate: int
    count: int


@dataclass(frozen=True, slots=True)
class Plan:
    parent: BlockContract
    children: tuple[BlockContract, ...]
    exchanges: tuple[Exchange, ...]

    def verify_for(self, request, choices) -> None:
        choices.check_selection(request, self.parent)
        verify_partition(self.parent, self.children, self.exchanges)
        if choices.cap is not None:
            require(all(c.machines <= choices.cap for c in self.children), "超过本轮单块台数预算")

    @property
    def crossings(self) -> int:
        return (sum(len(b.pins) for b in self.children) - len(self.parent.pins)) // 2


def shared_edge(a: Rect, b: Rect) -> tuple[str, int, int] | None:
    """返回 a 面向 b 的边及相邻格位的闭区间。角接触没有公边。"""
    if a.right == b.x or a.x == b.right:
        side = "右" if a.right == b.x else "左"
        lo, end = max(a.y, b.y), min(a.bottom, b.bottom)
    elif a.bottom == b.y or a.y == b.bottom:
        side = "下" if a.bottom == b.y else "上"
        lo, end = max(a.x, b.x), min(a.right, b.right)
    else:
        return None
    return (side, lo, end - 1) if lo < end else None


def clip_pin(parent: Rect, frame: Rect, p: Pin) -> Pin:
    start, end = frame.span(p.side)
    lo, hi = max(start, p.lo), min(end, p.hi)
    require(
        lo <= hi and frame.cell(p.side, lo) == parent.cell(p.side, lo),
        f"框 {frame} 不接触外口 {p.id}",
    )
    require(p.slot is None or lo <= p.slot <= hi, f"外口 {p.id} 的定格在框外")
    return replace(p, lo=lo, hi=hi)


def _child_environment(q: BlockContract, f: Rect, pin_ids: set[int]):
    def covers(p):
        return f.intersect(coverage(p)) is not None

    def keep(items, predicate):
        return tuple(x for x in items if predicate(x))

    # 兄弟块可以共享父框里的桩。是否还允许借父框外的新桩，在父框合并时核验。
    power = Power(
        "relaxed_ignore" if q.power.mode == "relaxed_ignore" else "relaxed_shared_pool",
        keep(q.power.fixed, covers),
        keep(q.power.forbidden, covers),
    )
    rules = replace(
        q.rules,
        forbid_mouth_cells=keep(q.rules.forbid_mouth_cells, f.on_edge),
        forbid_bridge_cells=keep(q.rules.forbid_bridge_cells, f.contains),
    )
    t = q.temporary
    temporary = Restrictions(
        tuple((i, v) for i, v in t.pinned if i in pin_ids),
        keep(t.forbidden_mouths, f.on_edge),
        keep(t.forbidden_bridges, f.contains),
        keep(t.forbidden_poles, covers),
        keep(t.required_poles, covers),
    )
    return power, rules, temporary


def _child(q: BlockContract, region: Region, pins: tuple[Pin, ...]) -> BlockContract:
    f = region.frame
    walls = tuple(w for w in q.walls if w.rect(q.root).intersect(f))
    core = q.core if q.core and q.core.rect and q.core.rect.intersect(f) else None
    reserves = tuple(clip for r in q.reserves if (clip := f.intersect(r)))
    power, rules, temp = _child_environment(q, f, {p.id for p in pins})
    return BlockContract(
        f,
        q.root,
        region.specs,
        pins,
        walls,
        region.quota,
        core,
        region.boxes,
        reserves,
        power,
        rules,
        temp,
    )


def split(
    q: BlockContract,
    regions: tuple[Region, ...],
    flows: tuple[Exchange, ...],
    external_owners: tuple[int, ...],
) -> Plan:
    ports = [[] for _ in regions]
    for p, owner in zip(q.pins, external_owners, strict=True):
        require(0 <= owner < len(regions), "外口所属框不存在")
        ports[owner].append(clip_pin(q.frame, regions[owner].frame, p))
    fid = max((p.id for p in q.pins), default=-1) + 1
    for flow in flows:
        i, j = flow.src, flow.dst
        require(0 <= i < len(regions) and 0 <= j < len(regions) and i != j, "邻区编号错误")
        edge = shared_edge(regions[i].frame, regions[j].frame)
        if not edge or not 0 < flow.count <= edge[2] - edge[1] + 1:
            raise ValueError(f"过界数与公边不符 {flow}")
        side, lo, hi = edge
        for _ in range(flow.count):
            ports[i].append(Pin(fid, side, "出", flow.item, flow.rate, lo, hi))
            ports[j].append(Pin(fid, OPPOSITE[side], "进", flow.item, flow.rate, lo, hi))
            fid += 1
    children = tuple(_child(q, r, tuple(pins)) for r, pins in zip(regions, ports, strict=True))
    verify_partition(q, children, flows)
    return Plan(q, children, flows)


def _verify_ports(
    parent: BlockContract, children: tuple[BlockContract, ...], flows: tuple[Exchange, ...]
) -> None:
    by_id = defaultdict(list)
    for b in children:
        for p in b.pins:
            by_id[p.id].append((b.frame, p))
    for p in parent.pins:
        occurrences = by_id.pop(p.id, [])
        require(len(occurrences) == 1, f"外口 {p.id} 遗失或被复制")
        f, delivered = occurrences[0]
        require(clip_pin(parent.frame, f, p) == delivered, f"改变了父题的外口 {p.id}")

    # 从上层交接清单逐条核对。只看子题是否配平会漏掉两侧同时删改的情况。
    next_id = max((p.id for p in parent.pins), default=-1) + 1
    counts = Counter()
    for exchange in flows:
        i, j = exchange.src, exchange.dst
        require(0 <= i < len(children) and 0 <= j < len(children) and i != j, "交接编号有误")
        a, b = children[i].frame, children[j].frame
        edge = shared_edge(a, b)
        require(edge and type(exchange.count) is int and exchange.count > 0, "交接不在公边上")
        side, lo, hi = edge
        direction = (i, j) if parent.rules.allow_boundary_bridge else tuple(sorted((i, j)))
        counts[direction] += exchange.count
        require(counts[direction] <= hi - lo + 1, "同向交接超过公边容量")
        for _ in range(exchange.count):
            ends = by_id.pop(next_id, ())
            require(len(ends) == 2 and {f for f, _ in ends} == {a, b}, f"交接 {next_id} 缺端或重复")
            for f, p in ends:
                require(
                    f in (a, b)
                    and (p.io, p.side) == (("出", side) if f == a else ("进", OPPOSITE[side])),
                    f"交接 {next_id} 方向有误",
                )
                require((p.item, p.rate) == (exchange.item, exchange.rate), "过界货物或速率被改写")
                require((p.lo, p.hi) == (lo, hi) and p.slot is None, "初始内口必须保留完整公边")
            next_id += 1
    require(not by_id, "出现未声明的内部交接")


def verify_partition(
    q: BlockContract, children: tuple[BlockContract, ...], flows: tuple[Exchange, ...]
) -> None:
    """不依赖上层的 CP 变量，重新核对父题声明给各块的物理条件。"""
    validate(q)
    require(q.target is None and (not q.core or q.core.xy is not None), "父题仍有未选址的设施")
    require(len(children) >= 2, "至少拆成两块")
    for b in children:
        validate(b)
        require(not b.target and (not b.core or b.core.xy), "子题含未选址设施")
        require(b.root == q.root and b.frame.intersect(q.frame) == b.frame, "子块越界")
        require(not balance(b), f"子块收支不平 {b.frame}")
        require(
            b.reserves == tuple(c for r in q.reserves if (c := b.frame.intersect(r))),
            "更改了保留地",
        )
        power, rules, temp = _child_environment(q, b.frame, {p.id for p in b.pins})
        require((b.power, b.rules, b.temporary) == (power, rules, temp), "外部条件丢失")
    require(sum(b.frame.area for b in children) == q.frame.area, "子块未铺满")
    require(all(not a.frame.intersect(b.frame) for a, b in combinations(children, 2)), "子块重叠")
    actual = Counter()
    for b in children:
        actual.update(dict(b.specs))
    require(actual == Counter(dict(q.specs)), "机器清单不符")
    require(Counter(x for b in children for x in b.boxes) == Counter(q.boxes), "成品箱不符")
    require([b.core for b in children if b.core] == ([q.core] if q.core else []), "核心不符")
    require(Counter(w for b in children for w in b.walls) == Counter(q.walls), "墙口不符")
    require(all((b.quota is None) == (q.quota is None) for b in children), "改变了墙口分配方式")
    if q.quota is not None:
        allocated = Counter()
        for b in children:
            allocated.update(dict(b.quota))
        require(allocated == Counter(dict(q.quota)), "墙口配额不符")
    _verify_ports(q, children, flows)
