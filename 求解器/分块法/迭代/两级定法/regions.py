"""两级均为切线、设施归属、规格台数、逐货速网络流的联合定法 A。"""

from collections import Counter, defaultdict
from time import monotonic
from base import (
    Allocation,
    Layout,
    SIDES,
    OK,
    solve,
    walls,
    demand_rows,
    geometry,
    rect_cells,
    edge,
    step,
    validate_contract,
)


def present(p, name):
    return p[name]["位置"] if name == "核心" else p[name]


def side_of(a, b):
    x, y, w, h = a
    X, Y, W, H = b
    for normal, low, high, side in [
        (x + w == X, max(y, Y), min(y + h, Y + H), "右"),
        (X + W == x, max(y, Y), min(y + h, Y + H), "左"),
        (y + h == Y, max(x, X), min(x + w, X + W), "下"),
        (Y + H == y, max(x, X), min(x + w, X + W), "上"),
    ]:
        if normal and low < high:
            return side, low, high
    raise ValueError("线路两端无共享边")


def blocked(plan):
    return {
        pt
        for row in plan["块"]
        for _, box in geometry(row["合同"])
        for pt in rect_cells(box)
    }


def slots(a, b, fixed):
    side, lo, hi = side_of(a, b)
    d = SIDES.index(side)
    offset = a[d % 2]
    legal = []
    for t in range(lo, hi):
        c = edge(a, side, t - offset)
        if c not in fixed and step(c, d) not in fixed:
            legal.append(t)
    return side, lo, hi, legal


def tickets(plan, seed):
    """每条大区线路选公共分派坐标。只用于两边分配叶号，精确块接受整条叶缝。"""
    from random import Random

    rng = Random(seed)
    edges = defaultdict(list)
    for a, b, item, rate, n in plan["线路"]:
        edges[min(a, b), max(a, b)].extend([(a, b, item, rate)] * n)
    fixed = blocked(plan)
    result = [[] for _ in plan["块"]]
    for (a, b), lanes in sorted(edges.items()):
        fa, fb = [plan["块"][i]["合同"]["框"] for i in (a, b)]
        sa, lo, hi, ts = slots(fa, fb, fixed)
        sb = SIDES[(SIDES.index(sa) + 2) % 4]
        if len(ts) < len(lanes):
            raise ValueError("大区段容量")
        rng.shuffle(lanes)
        for j, (src, dst, item, rate) in enumerate(lanes):
            t = ts[(2 * j + 1) * len(ts) // (2 * len(lanes))]
            for i, nb, side in [(a, b, sa), (b, a, sb)]:
                result[i].append(
                    [nb, side, "出" if src == i else "进", item, rate, lo, hi, t]
                )
    return result


class Joint(Allocation):
    def __init__(
        self,
        parent,
        k,
        cap,
        method,
        *,
        budgets=None,
        ports=(),
        half=None,
        cuts=(),
        reserve=10,
        fixture_leaf=True
    ):
        self.parent = parent
        self.budgets = budgets
        self.leaf_cap = cap
        self.tickets = ports
        self.inherited_half = half
        self.reserve = reserve
        self.fixture_leaf = fixture_leaf
        ox, oy, w, h = parent["框"]
        local = dict(parent, 框=[0, 0, w, h], 过界带=[])
        layout = Layout(local, k, method)
        super().__init__(layout, max(budgets) * cap if budgets else cap)
        for rule in cuts:
            i = rule["i"]
            # 对 UNKNOWN 和范围受限的失败一律只作本次搜索的负荷/面积偏好。
            if "subplan" in rule:
                self.exclude_subplan(rule)
            elif "shapes" in rule or "specs" in rule:
                W, H = rule["size"]
                x, y, u, v = self.g.bounds[i]
                for A, B in (
                    [(W, H)] if rule.get("oriented") else sorted({(W, H), (H, W)})
                ):
                    terms = [self.ge(u - x, A + 1), self.ge(v - y, B + 1)]
                    if "specs" in rule:
                        inventory = [
                            (self.counts[i].get(k, 0), n)
                            for k, n in rule["specs"].items()
                        ]
                    else:
                        inventory = zip(self.shape[i], rule["shapes"])
                    terms.extend(self.ge(n - 1, z) for z, n in inventory if n)
                    self.m.add_bool_or(terms)
            else:
                self.m.add_bool_or(
                    [
                        self.ge(self.g.get(("area", i)), rule["area"] + 1),
                        self.ge(rule["n"] - 1, sum(self.shape[i])),
                    ]
                )
        self.m.minimize(1001 * self.cross - self.floor)

    def exclude_subplan(self, rule):
        plan, owners = rule["subplan"]
        values = list(zip(self.layout.cuts, rule["cuts"], strict=True))
        for i, row in enumerate(plan["块"]):
            values.extend(
                (v, row["合同"]["规格"].get(k, 0)) for k, v in self.counts[i].items()
            )
            values.extend(
                (v, row["半圈拆分"].get(k, 0)) for k, v in self.half[i].items()
            )
        lines = Counter()
        for a, b, it, rate, n in plan["线路"]:
            lines[a, b, it, rate] += n
        values.extend((v, lines[a, b, it, rate]) for a, b, (it, rate), v in self.arcs)
        values.extend((v, int(owners[j] == i)) for j, i, v in self.exterior)
        self.m.add_forbidden_assignments(
            [v for v, _ in values], [[n for _, n in values]]
        )

    def facilities(self):
        self.fixed = [0 for _ in self.rows]
        self.wallowners = []
        self.exterior = []
        ox, oy, W, H = self.parent["框"]
        # 逐口保留原题的矿；同一大区内二次切割也不能交换矿种。
        for side, t, ore in walls(self.p):
            axis = int(side == "左")
            choices = []
            for i, ids in enumerate(self.layout.leaves):
                if ids[0] != -1 if side == "左" else ids[3] != -4:
                    continue
                x, y, u, v = self.g.bounds[i]
                on = self.flag()
                self.m.add((x, y)[axis] <= t).only_enforce_if(on)
                self.m.add((u, v)[axis] >= t + 3).only_enforce_if(on)
                self.m.add((u - x if side == "左" else v - y) >= 2).only_enforce_if(on)
                self.supply[i][ore, 20].append(on)
                self.fixed[i] += 4 * on
                self.wallowners.append((i, side, t, ore, on))
                choices.append(on)
            self.m.add_exactly_one(choices)
        for name, size in [("核心", 9), ("空地", 6)]:
            if name not in self.parent:
                continue
            if self.budgets:
                X, Y = self.var(0, W - size), self.var(0, H - size)
                axis = self.flag() if name == "核心" else None
            else:
                X, Y = present(self.parent, name)
                X, Y = X - ox, Y - oy
                axis = (
                    int(self.parent[name]["出矿轴"] == "上下")
                    if name == "核心"
                    else None
                )
            owners = []
            for i, (x, y, u, v) in enumerate(self.g.bounds):
                on = self.flag()
                owners.append(on)
                # 保留一格环边。大区选宿主，并给二级留下完整的接货面。
                for expr in (X >= x + 1, Y >= y + 1, X + size < u, Y + size < v):
                    self.m.add(expr).only_enforce_if(on)
                if self.budgets:
                    anchors = (
                        [X == x + 2, Y == y + 2]
                        if name == "核心"
                        else [X + size == u - 2, Y + size == v - 2]
                    )
                    for e in anchors:
                        self.m.add(e).only_enforce_if(on)
                elif self.fixture_leaf:
                    self.m.add(sum(self.shape[i]) == 0).only_enforce_if(on)
                self.fixed[i] += size * size * on
                if name == "核心":
                    for r in self.p[name]["出矿"]:
                        self.supply[i][r["矿"], 20].append(r["数"] * on)
                    for tag in demand_rows(self.p[name]["收货"]):
                        self.demand[i][tag].append(on)
            self.m.add_exactly_one(owners)
            self.fixtures[name] = X, Y, axis, owners
        if len(self.fixtures) == 2:
            for a, b in zip(self.fixtures["核心"][3], self.fixtures["空地"][3]):
                self.m.add(a + b <= 1)
        for i in self.rows:
            n = sum(self.shape[i])
            if self.budgets:
                dedicated = (
                    sum(o[i] for *_, o in self.fixtures.values())
                    if self.fixture_leaf
                    else 0
                )
                self.m.add(n <= self.leaf_cap * (self.budgets[i] - dedicated))
                count = self.var(0, self.budgets[i])
                self.m.add(self.leaf_cap * count >= n)
                self.m.add(self.leaf_cap * count < n + self.leaf_cap)
                self.body[i] += 4 * (count - self.poles[i])
                self.poles[i] = count
        if self.inherited_half is not None:
            for k in self.p["规格"]:
                if "半圈种植" in k:
                    self.m.add(
                        sum(r[k] for r in self.half) == self.inherited_half.get(k, 0)
                    )

    def flow(self):
        # 边界即使只有借道货，也须进入两侧守恒方程。
        for _, _, _, item, rate, *_ in self.tickets:
            self.demand[0][item, rate]
        super().flow()
        for j, (_, side, io, item, rate, lo, hi, t) in enumerate(self.tickets):
            d = SIDES.index(side)
            slot = t - self.parent["框"][d % 2]
            if not lo <= t < hi:
                raise ValueError("大区协调格越出邻段")
            choices = []
            for i, ids in enumerate(self.layout.leaves):
                idx = (1, 2, 3, 0)[d]
                if ids[idx] != -1 - idx:
                    continue
                b = self.g.bounds[i]
                on = self.flag()
                self.m.add(b[d % 2] <= slot).only_enforce_if(on)
                self.m.add(b[d % 2 + 2] > slot).only_enforce_if(on)
                self.ports[i][(item, rate), d, io].append(on)
                self.exterior.append((j, i, on))
                choices.append(on)
            self.m.add_exactly_one(choices)

    def transport(self):
        self.floor = self.var(0, 1000)
        for i in self.rows:
            area = self.g.get(("area", i))
            avail = area - self.fixed[i] - self.body[i]
            # 控制最小净余百分比，同跨带数时最大化最紧区域的净余格。
            self.m.add(100 * avail >= self.reserve * area)
            self.m.add(self.floor <= avail)
            incoming, via, middle = [], [], []
            sinks = sum(sum(v) for v in self.demand[i].values())
            for tag in self.tags:
                ins, outs = [
                    [sum(self.ports[i].get((tag, d, io), ())) for d in range(4)]
                    for io in ("进", "出")
                ]
                loc = sum(self.demand[i][tag])
                self.m.add(sum(self.supply[i][tag]) + sum(ins) == loc + sum(outs))
                incoming.extend(ins)
                if not self.budgets:
                    through = self.var(0, 70)
                    self.m.add(through >= sum(ins) - loc)
                    via.append(through)
                    for d, flow in enumerate(ins):
                        if isinstance(flow, int) and flow == 0:
                            continue
                        opp = (d + 2) % 4
                        floor = self.var(0, 70)
                        self.m.add(floor >= flow - loc - sum(outs) + outs[opp])
                        length = self.g.get(("distance", i, int(d % 2 == 0)))
                        middle.append(self.product(length, floor, 4900))
            n = sum(incoming)
            self.m.add(avail >= n)
            self.m.add(2 * avail >= n + sinks)
            if not self.budgets:
                # 丢弃角格折扣的保守下界，已足以通过既有核验器的借道检查。
                cost = 2 * (n + sum(via)) + sum(middle)
                self.m.add(2 * avail >= cost)
                self.m.add(2 * avail >= cost + sinks - n + sum(via))

    def plan(self, s):
        plan = self.decode(s)
        ox, oy = self.parent["框"][:2]
        for i, side, t, ore, on in self.wallowners:
            if s.value(on):
                q = plan["块"][i]["合同"]
                origin = q["框"][int(side == "左")]
                q.setdefault("墙口", []).append(
                    dict(边=side, 起=t - origin, 数=1, 矿=ore)
                )
        owners = {}
        for j, i, on in self.exterior:
            if s.value(on):
                nb, side, io, item, rate, *_ = self.tickets[j]
                plan["块"][i]["合同"]["过界带"].append(
                    dict(边=side, 向=io, 货=item, 速=rate)
                )
                owners[j] = i
        for r in plan["块"]:
            q = r["合同"]
            q["框"][0] += ox
            q["框"][1] += oy
            for name in ("核心", "空地"):
                if name in q:
                    pos = present(q, name)
                    pos[0] += ox
                    pos[1] += oy
            validate_contract(q)
        return plan, [owners[j] for j in range(len(owners))]


def optimize(model, seconds, workers, seed):
    """均分几何先求一个联合模型候选，余时放开全部刀位。"""
    t = monotonic()
    s0 = None
    try:
        balanced = model.layout.sample(seed, True)
    except ValueError as err:
        if str(err) != "拓扑没有合法切法":
            raise
        r0 = dict(status="NO_GEOMETRY_SEED", solve=0, history=[], reason=str(err))
    else:
        fixed = model.m.clone()
        for var, target in zip(model.layout.cuts, balanced, strict=True):
            fixed.add(var == target)
        s0, r0 = solve(fixed, seconds * 0.40, workers, seed)
    if r0["status"] in OK:
        for i, v in enumerate(s0.response_proto.solution):
            model.m.add_hint(model.m.get_int_var_from_proto_index(i), v)
    s, r = solve(model.m, max(0.01, seconds - (monotonic() - t)), workers, seed)
    best = s if r["status"] in OK else None
    if r0["status"] in OK and (
        best is None or s0.objective_value < best.objective_value
    ):
        best = s0
    plan = model.plan(best) if best is not None else None
    return plan, dict(
        fixed=r0,
        joint=r,
        cut_values=(
            [best.value(v) for v in model.layout.cuts] if best is not None else None
        ),
    )
