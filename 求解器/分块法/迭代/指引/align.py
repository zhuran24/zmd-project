"""一轮的相邻接口协商。保留主模型选出的邻居、货速、条数和父题钉口。"""

from collections import Counter
import random
import time

from contracts import (
    SIDES,
    edge,
    geometry_class,
    normalized,
    rect_cells,
    relocate,
    slot_at,
    step,
)
from audit import audit_plan
from loop import YES, NO, UNK
from policy import choose

FIELDS = ("边", "向", "货", "速", "格")


def pin(row):
    return tuple(row[k] for k in FIELDS)


def witness(result):
    return [pin(r) for r in result["解"]["实际格位"]]


def prior_pin_rules(engine, child):
    """同框及原循环允许平移的硬回话。本轮新证单独入账。"""
    frame = tuple(child["框"])
    target = normalized(child, True)
    rules = set()
    cuts = {
        **engine.proofs.get(frame, {}),
        **engine.translations.get(geometry_class(frame), {}),
    }
    for cut in cuts.values():
        if cut["范围"] in ("定边", "三机身八边计数"):
            continue
        q = cut["题"]
        if tuple(q["框"]) != frame:
            q = relocate(q, frame)
        if normalized(q, True) == target:
            rules.add(frozenset(pin(r) for r in q["过界带"] if "格" in r))
    return rules


def with_pins(q, pins):
    rest = Counter(tuple(r[k] for k in FIELDS[:4]) for r in q["过界带"])
    rest.subtract(r[:4] for r in pins)
    if min(rest.values(), default=0) < 0:
        raise ValueError("所钉接口超过标签份额")
    rows = [*pins, *rest.elements()]
    return normalized(dict(q, 过界带=[dict(zip(FIELDS, r)) for r in rows]))


def waiting(reason, scope="未调用"):
    return dict(状态=UNK, 依据=reason, 范围=scope)


class Align:
    def __init__(self, engine, parent, children, node, depth, number, limit):
        self.engine, self.parent, self.children = engine, parent, children
        self.node, self.depth, self.number, self.limit = node, depth, number, limit
        self.random = random.Random(engine.a.seed + node * 1009 + number)
        self.owner = {
            pos: i for i, q in enumerate(children) for pos in rect_cells(q["框"])
        }
        self.blind = [[pin(r) for r in q["过界带"]] for q in children]
        self.expected = [self.routes(i, pins) for i, pins in enumerate(self.blind)]
        self.prior_rules = [prior_pin_rules(engine, q) for q in children]
        assert not self.hits_prior(self.blind), "上层初选命中已有格位硬回话"
        self.fixed = [set() for _ in children]
        for r in parent["过界带"]:
            if "格" in r:
                side, io, item, rate, k = pin(r)
                pos = edge(parent["框"], side, k)
                i = self.owner[pos]
                self.fixed[i].add(
                    (side, io, item, rate, slot_at(children[i]["框"], side, pos))
                )
        self.free = []
        self.cache = {}
        self.exact_failures = set()
        self.placed = set()
        self.tested = set()
        self.attempts = 0
        self.prefixes = []

    def hits_prior(self, lanes):
        return any(
            rule.issubset(rows)
            for rules, rows in zip(self.prior_rules, lanes)
            for rule in rules
        )

    def endpoint(self, i, row):
        side, _, _, _, k = row
        c = edge(self.children[i]["框"], side, k)
        n = step(c, SIDES.index(side))
        return self.owner.get(n), n

    def routes(self, i, rows):
        return Counter((self.endpoint(i, r)[0], *r[:4]) for r in rows)

    def log(self, event, **data):
        self.engine.event(event, 节点=self.node, 层=self.depth, 轮=self.number, **data)

    def solve(self, i, pins, stage):
        e = self.engine
        q = with_pins(self.children[i], pins)
        key = (i, tuple(sorted(pins)))
        if key in self.cache:
            self.log("协商本轮复用", 序=i, 阶段=stage)
            return self.cache[key]
        if time.monotonic() >= e.deadline:
            return waiting("总时限，未调用")
        child_node = e.node + 1
        result = e.drive(q, self.depth + 1, self.limit)
        self.log(
            "协商试题",
            序=i,
            子节点=child_node,
            阶段=stage,
            合同=q,
            状态=result["状态"],
            范围=result["范围"],
            文件=result.get("文件"),
        )
        if stage != "放格" and result["状态"] == NO and result["范围"] != "递归":
            self.exact_failures.add(i)
            e.learn_trial(self.node, self.number, i, q, result)
        if result["状态"] in (YES, NO):
            self.cache[key] = result
        return result

    def choose_witness(self, i, pins, attempt, first):
        pins = set(pins)
        current = self.free[i]
        if attempt >= 2 and first:
            # 换先行叶的一只口，区间仍为上层给该标签选的公共边段。
            choices = [
                r
                for r in self.blind[i]
                if self.endpoint(i, r)[0] is not None and r not in pins
            ]
            self.random.shuffle(choices)
            occupied = {(r[0], r[4]) for r in pins}
            actual = set(witness(current))
            for row in choices:
                side = row[0]
                size = self.children[i]["框"][2 + int(side in "左右")]
                values = [
                    (*row[:4], k)
                    for k in range(size)
                    if (side, k) not in occupied
                    and (*row[:4], k) not in actual
                    and self.endpoint(i, (*row[:4], k))[0] == self.endpoint(i, row)[0]
                ]
                if values:
                    pins.add(self.random.choice(values))
                    break
        for _ in range(2):
            if not pins <= set(witness(current)):
                current = self.solve(i, pins, "邻边钉口")
                if current["状态"] != YES:
                    return None
            rows = witness(current)
            actual = self.routes(i, rows)
            if actual == self.expected[i]:
                return current
            # 放开整条边时可能走错 T 结的半边。在错段上补钉原上层的格，
            # 已从邻居继承的位置优先，仅对完整空缺段使用原格。
            wrong = {
                k[0:2]
                for k in (actual - self.expected[i]) | (self.expected[i] - actual)
            }
            extra = {
                r for r in self.blind[i] if (self.endpoint(i, r)[0], r[0]) in wrong
            }
            if not extra or any((self.endpoint(i, r)[0], r[0]) in wrong for r in pins):
                return None
            pins.update(extra)
        return None

    def fit(self, order, attempt):
        fixed = [set(s) for s in self.fixed]
        chosen = {}
        for i in order:
            if time.monotonic() >= self.engine.deadline:
                break
            self.tested.add(i)
            result = self.choose_witness(i, fixed[i], attempt, not chosen)
            if result is None:
                break
            chosen[i] = result
            self.placed.add(i)
            for row in witness(result):
                j, pos = self.endpoint(i, row)
                if j is None or j in chosen:
                    continue
                side, io, item, speed, _ = row
                other = SIDES[(SIDES.index(side) + 2) % 4]
                fixed[j].add(
                    (
                        other,
                        "进" if io == "出" else "出",
                        item,
                        speed,
                        slot_at(self.children[j]["框"], other, pos),
                    )
                )
        self.log("协商换边", 次=attempt + 1, 顺序=order, 接上=list(chosen))
        self.prefixes.append(chosen)
        if len(chosen) == len(order):
            results = [chosen[i] for i in range(len(order))]
            kids = [with_pins(q, witness(r)) for q, r in zip(self.children, results)]
            audit_plan(self.parent, kids, False)
            assert not self.hits_prior(
                [witness(r) for r in results]
            ), "实物与上轮硬回话冲突"
            self.children[:] = kids
            return results
        return None

    def complete_prefix(self):
        """补齐尚未摆出者的格位，保留一张通过合同核账的共同分法。"""
        for seen in sorted(self.prefixes, key=len, reverse=True):
            chosen = dict(seen)
            while chosen:
                lanes = [
                    [r for r in rows if self.endpoint(i, r)[0] not in chosen]
                    for i, rows in enumerate(self.blind)
                ]
                for i, result in chosen.items():
                    lanes[i] = witness(result)
                    for r in lanes[i]:
                        j, pos = self.endpoint(i, r)
                        if j is None or j in chosen:
                            continue
                        s = SIDES[(SIDES.index(r[0]) + 2) % 4]
                        lanes[j].append(
                            (
                                s,
                                "进" if r[1] == "出" else "出",
                                *r[2:4],
                                slot_at(self.children[j]["框"], s, pos),
                            )
                        )
                if self.hits_prior(lanes):
                    self.log("协商补格命中已有证明", 已选=list(chosen))
                    chosen.popitem()
                    continue
                kids = [with_pins(q, rows) for q, rows in zip(self.children, lanes)]
                try:
                    audit_plan(self.parent, kids, False)
                except ValueError as err:
                    # 两个先行叶可能给同一角格分配了不能共格的口。
                    self.log("协商补格冲突", 已选=list(chosen), 原因=str(err))
                    chosen.popitem()
                    continue
                self.children[:] = kids
                return chosen
        return {}

    def run(self):
        self.free = [self.solve(i, (), "放格") for i in range(len(self.children))]
        results = None
        if all(r["状态"] == YES for r in self.free):
            order = list(range(len(self.children)))
            for attempt in range(self.engine.a.align_tries):
                if time.monotonic() >= self.engine.deadline:
                    break
                if attempt == 1:
                    order.reverse()
                elif attempt > 1:
                    self.random.shuffle(order)
                self.attempts += 1
                results = self.fit(order, attempt)
                if results is not None:
                    break
        joined = results is not None
        if not joined:
            kept = self.complete_prefix()
            results = []
            for i, free in enumerate(self.free):
                actual = {pin(r) for r in self.children[i]["过界带"]}
                if i in kept:
                    r = kept[i]
                elif free["状态"] == YES and set(witness(free)) == actual:
                    r = free
                elif free["状态"] == NO and free["范围"] == "递归":
                    # 放格递归域的排空依赖上层的紧排规则。
                    r = waiting("放格递归域排空，父合同仍未定", "递归")
                elif free["状态"] != YES:
                    r = free
                else:
                    r = waiting(
                        "同轮其他子题未得放格见证"
                        if not self.attempts
                        else "相邻格位未全部对齐"
                    )
                results.append(r)
        for i, (q, r) in enumerate(zip(self.children, self.free)):
            _, cutoff, _ = choose(q, self.engine.a)
            self.log(
                "协商结算",
                序=i,
                直解=sum(q["规格"].values()) <= cutoff,
                放格=r["状态"],
                试过对格=i in self.tested,
                曾接到先行块=i in self.placed,
                钉口有证否=i in self.exact_failures,
                定格已摆=results[i]["状态"] == YES,
                全对上=joined,
                尝试次数=self.attempts,
            )
        return results
