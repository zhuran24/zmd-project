"""只协调同一张分法的交界。口位冲突或选不到桩都不能否决父题。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from itertools import product
from time import monotonic
from typing import Iterator, Literal

from ortools.sat.python import cp_model as cp

from .catalog import TRANSPORT
from . import verify
from .contract import BlockContract, Contact, GridLayout, OPPOSITE, Pin, Restrictions
from .partition import Plan, shared_edge, verify_partition
from .power import PoleTimeout, select_poles
from .validate import require


@dataclass(frozen=True, slots=True)
class Link:
    send: int
    receive: int
    outlet: Pin
    inlet: Pin
    first: int
    last: int

    @property
    def id(self):
        return self.outlet.id


def links(children: tuple[BlockContract, ...]) -> tuple[Link, ...]:
    """上层同时生成两端及共同编号。无配对的内口是输入错误，不能猜一个对手。"""
    indexed = defaultdict(list)
    for i, q in enumerate(children):
        for p in q.pins:
            indexed[p.id].append((i, p))
    result = []
    for fid, ends in sorted(indexed.items()):
        if len(ends) == 1:
            i, p = ends[0]
            for other in children:
                edge = shared_edge(children[i].frame, other.frame)
                if edge and edge[0] == p.side and max(p.lo, edge[1]) <= min(p.hi, edge[2]):
                    raise ValueError(f"内部过界带 {fid} 缺少对端")
            continue
        require(len(ends) == 2, "过界带编号重复")
        (i, a), (j, b) = sorted(ends, key=lambda pair: pair[1].io != "出")
        require(
            a.io == "出" and b.io == "进" and (a.item, a.rate) == (b.item, b.rate),
            f"过界带 {fid} 流向、货种或带速不符",
        )
        edge = shared_edge(children[i].frame, children[j].frame)
        require(edge and edge[0] == a.side and b.side == OPPOSITE[a.side], f"过界带 {fid} 未相邻")
        lo = max(edge[1], a.window[0], b.window[0])
        hi = min(edge[2], a.window[1], b.window[1])
        result.append(Link(i, j, a, b, lo, hi))
    return tuple(result)


class SlotClock:
    """只扣生成定口建议的时间。把控制权交给试摆后暂停计时。"""

    def __init__(self, budget_s):
        self.deadline = monotonic() + budget_s

    def left(self):
        return max(0, self.deadline - monotonic())

    def requesting(self, iterator):
        for value in iterator:
            suspended = monotonic()
            yield value
            self.deadline += monotonic() - suspended


def slot_choices(children: tuple[BlockContract, ...], budget_s: float) -> Iterator[dict[int, int]]:
    clock = SlotClock(budget_s)
    yield from clock.requesting(_assignments(children, clock))


def _assignments(children, clock):
    if not clock.left():
        return
    edges = links(children)
    if not edges:
        yield {}
        return
    model = cp.CpModel()
    variables = {}
    by_direction = defaultdict(list)
    for e in edges:
        if e.first > e.last:
            return
        v = model.new_int_var(e.first, e.last, str(e.id))
        variables[e.id] = v
        direction = (e.send, e.receive)
        if not all(children[i].rules.allow_boundary_bridge for i in direction):
            direction = tuple(sorted(direction))
        by_direction[direction].append(v)
    for group in by_direction.values():
        model.add_all_different(group)

    while clock.left():
        solver = cp.CpSolver()
        solver.parameters.num_search_workers = 1
        solver.parameters.max_time_in_seconds = clock.left()
        status = solver.solve(model)
        if status == cp.MODEL_INVALID:
            raise ValueError(solver.solution_info())
        if status not in (cp.OPTIMAL, cp.FEASIBLE):
            return
        chosen = {k: solver.value(v) for k, v in variables.items()}
        yield chosen
        model.add_forbidden_assignments(list(variables.values()), [list(chosen.values())])


def _contacts(q, layout):
    """只信物理占格。Contact.kind 是可省略的记录。"""
    by_cell = {xy: u.kind[0] for u in layout.units for xy in u.rect.cells()}
    slots = {c.id: c.slot for c in layout.pins}
    return {
        p.id: Contact(p.id, slots[p.id], by_cell[q.frame.cell(p.side, slots[p.id])]) for p in q.pins
    }


def _touches(contacts, edge):
    return contacts[edge.send][edge.id], contacts[edge.receive][edge.id]


def _needs_transport(a: Contact, b: Contact) -> bool:
    return a.kind not in TRANSPORT and b.kind not in TRANSPORT


def _fix_side(child, p, slot):
    x, y = child.frame.cell(p.side, slot)
    return (x, y, p.side)


def _requests(children, edges, contacts, slots, clock):
    """如果两端都用机身顶线，两种让步方向都可以再试。"""
    pinned = [[] for _ in children]
    conflicts = []
    for edge in edges:
        slot = slots[edge.id]
        for i in (edge.send, edge.receive):
            pinned[i].append((edge.id, slot))
        a, b = _touches(contacts, edge)
        if a.slot == b.slot == slot and _needs_transport(a, b):
            conflicts.append(edge)
    for choices in product((False, True), repeat=len(conflicts)):
        if not clock.left():
            return
        banned = [[] for _ in children]
        for choose_in, edge in zip(choices, conflicts):
            i, p = (edge.receive, edge.inlet) if choose_in else (edge.send, edge.outlet)
            banned[i].append(_fix_side(children[i], p, slots[edge.id]))
        trial = tuple(
            c.restrict(Restrictions(pinned=tuple(pins), forbidden_mouths=tuple(mouths)))
            for c, pins, mouths in zip(children, pinned, banned)
        )
        yield trial


def _exposed_bridges(plan, layouts, contacts):
    banned = [set() for _ in layouts]
    for i, (child, picture) in enumerate(zip(plan.children, layouts, strict=True)):
        for unit in picture.units:
            if unit.kind[0] != "桥接器":
                continue
            for other in plan.children:
                edge = shared_edge(child.frame, other.frame)
                if edge is None:
                    continue
                side, lo, hi = edge
                slot = unit.xy[1] if side in ("左", "右") else unit.xy[0]
                if not lo <= slot <= hi or child.frame.cell(side, slot) != unit.xy:
                    continue
                if not any(p.side == side and contacts[i][p.id].slot == slot for p in child.pins):
                    banned[i].add(unit.xy)
    return banned


def repairs(plan: Plan, layouts: tuple[GridLayout, ...], budget_s: float):
    """依次产生需要重摆的派生题。每次都从原始约定重新派生。"""
    clock = SlotClock(budget_s)
    yield from clock.requesting(_trials(plan, layouts, clock))


def _trials(plan, layouts, clock):
    if not clock.left():
        return
    contacts = [_contacts(c, g) for c, g in zip(plan.children, layouts, strict=True)]
    # 没有申报的贴边桥仍可能自动接通。额外尝试移走这些桥，不改动原题。
    avoid = _exposed_bridges(plan, layouts, contacts)
    if any(avoid):
        yield tuple(
            c.restrict(Restrictions(forbidden_bridges=tuple(sorted(banned))))
            for c, banned in zip(plan.children, avoid, strict=True)
        )
    edges = links(plan.children)
    for slots in _assignments(plan.children, clock):
        yield from _requests(plan.children, edges, contacts, slots, clock)


@dataclass(frozen=True)
class Join:
    status: Literal["JOINED", "CONFLICT", "UNDECIDED"]
    layout: GridLayout | None = None
    reason: str = ""


def combine(plan: Plan, pictures: tuple[GridLayout, ...], budget_s: float) -> Join:
    """原图未验完留待续验。只有证实无法同时使用这一组图，才请求改口或重摆。"""
    deadline = monotonic() + budget_s
    if budget_s <= 0:
        return Join("UNDECIDED", reason="拼接时间用完")
    verify_partition(plan.parent, plan.children, plan.exchanges)
    try:
        for q, picture in zip(plan.children, pictures, strict=True):
            verify.check(q, picture, budget_s=max(0, deadline - monotonic()))
        contacts = [_contacts(c, g) for c, g in zip(plan.children, pictures, strict=True)]
        issue = _conflict(plan, contacts)
        if issue:
            return Join("CONFLICT", reason=issue)
        poles = select_poles(plan.parent, pictures, deadline - monotonic())
        if poles is None:
            return Join("CONFLICT", reason="当前图没有兼容的供电方案")
        try:
            layout = verify.combine(
                plan.parent, plan.children, pictures, poles, budget_s=max(0, deadline - monotonic())
            )
        except ValueError as exc:
            return Join("CONFLICT", reason=str(exc))
        # verify.combine 最后一步已对原父题执行 check。
        return Join("JOINED", layout)
    except (verify.VerifyUndecidedError, PoleTimeout) as exc:
        return Join("UNDECIDED", reason=str(exc))


def _conflict(plan, contacts):
    by_side = defaultdict(list)
    for edge in links(plan.children):
        a, b = _touches(contacts, edge)
        if a.slot != b.slot:
            return "两侧口位不同"
        if _needs_transport(a, b):
            return "两侧均为非运输端口"
        by_side[edge.send, edge.outlet.side, a.slot].append(a.kind)
        by_side[edge.receive, edge.inlet.side, b.slot].append(b.kind)
    if any(len(kinds) > 1 and any(k != "桥接器" for k in kinds) for kinds in by_side.values()):
        return "同一格边反向共用时两端均须为桥接器"
    return None


def needs_repair(original: BlockContract, trial: BlockContract, picture: GridLayout) -> bool:
    """原图已按 original 核过。只根据本轮新约束决定是否重摆，其他校验异常向外报告。"""
    if original.power != trial.power or original.rules != trial.rules:
        return True
    actual = _contacts(original, picture)
    at_slot = defaultdict(list)
    for pin in trial.pins:
        current = actual[pin.id]
        if pin.slot is not None and pin.slot != current.slot:
            return True
        at_slot[pin.side, current.slot].append(current.kind)
    return any(len(kinds) > 1 and any(k != "桥接器" for k in kinds) for kinds in at_slot.values())
