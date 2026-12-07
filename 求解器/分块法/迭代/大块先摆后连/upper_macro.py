"""定法 A 的单级联合模型。刀位、成员、设施归属、逐货速邻边流同时可动。"""

import os
from collections import Counter, defaultdict
from time import monotonic
from unittest.mock import patch
from macro_common import (
    Allocation,
    Layout,
    partition,
    SHAPE,
    SIZES3,
    area_account,
    SIDES,
    OK,
    demand_rows,
    validate_contract,
    rect_cells,
    edge,
    step,
    solve,
)


class Upper(Allocation):
    def __init__(self, parent, k, cap, method, cuts=()):
        self.parent = parent
        p = dict(parent, 框=[0, 0, *parent["框"][2:]])
        if method in ("横带", "竖带"):
            tree = partition([None] * k, int(method == "横带"))
            with patch.dict(Layout.__init__.__globals__, topology=lambda *_: tree):
                layout = Layout(p, k, method)
        else:
            layout = Layout(p, k, method)
        super().__init__(layout, cap)
        for cut in cuts:
            self.install(cut)
        # A unit of cross dominates every possible value of both balance terms.
        count_span = self.cap * len(self.rows)
        self.m.minimize(
            (self.dev_limit + 1) * (count_span + 1) * self.cross
            + (count_span + 1) * self.max_deviation
            + self.count_deviation
        )

    def machines(self):
        total = Counter()
        for spec, n in self.p["规格"].items():
            total[SHAPE[spec]] += n
        for i in self.rows:
            row = [self.var(0, min(self.cap, total[s])) for s in range(3)]
            if "空地" in self.p and os.environ.get("MACRO_RESERVE_ALONE") == "1":
                on = self.flag()
                self.m.add(sum(row) >= on)
                self.m.add(sum(row) <= self.cap * on)
            else:
                self.m.add_linear_constraint(sum(row), 1, self.cap)
                on = 1
            self.shape.append(row)
            self.body.append(sum(n * a * b for n, (a, b) in zip(row, SIZES3)))
            self.poles.append(on)
        # specs() enforces both the shape identities and the factory totals.

    def facilities(self):
        super().facilities()
        if "空地" in self.fixtures:
            _, _, _, owners = self.fixtures["空地"]
            for i, on in enumerate(self.poles):
                if isinstance(on, int):
                    continue
                x, y, u, v = self.g.bounds[i]
                self.m.add(owners[i] == 1).only_enforce_if(~on)
                self.m.add(u - x == 6).only_enforce_if(~on)
                self.m.add(v - y == 6).only_enforce_if(~on)
        self.boxes = []
        for box in self.p.get("成品箱", []):
            owners = [self.flag() for _ in self.rows]
            self.m.add_exactly_one(owners)
            self.boxes.append(owners)
            for i, on in enumerate(owners):
                self.fixed[i] += 9 * on
                for t in demand_rows(box["收货"]):
                    self.demand[i][t].append(on)
        if "核心" in self.fixtures:
            X, Y, axis, owners = self.fixtures["核心"]
            # Each collecting face has seven contacts. More than seven receives need both.
            if len(demand_rows(self.p["核心"]["收货"])) > 7:
                for i, (x, y, u, v) in enumerate(self.g.bounds):
                    for expr in (
                        X >= x + axis,
                        X + 9 + axis <= u,
                        Y >= y + 1 - axis,
                        Y + 10 - axis <= v,
                    ):
                        self.m.add(expr).only_enforce_if(owners[i])

    def flow(self):
        self.tags = sorted(
            set().union(
                *(r.keys() for r in self.supply + self.demand),
                {(r["货"], r["速"]) for r in self.p["过界带"]}
            )
        )
        # Acyclic per-tag flow is encouraged by cost. Transfer through a third block is legal.
        self.boundary = {}
        self.spans = {}
        for i, j, axis in self.layout.seams:
            cap = self.g.get(("seam", i, j, axis))
            vs = []
            for a, b, d in [(i, j, 1 + axis), (j, i, (3 + axis) % 4)]:
                for tag in self.tags:
                    v = self.var(0, max(self.layout.w, self.layout.h))
                    self.ports[a][tag, d, "出"].append(v)
                    self.ports[b][tag, (d + 2) % 4, "进"].append(v)
                    vs.append(v)
                    self.arcs.append((a, b, tag, v))
                self.spans[a, b] = d
            self.m.add(sum(vs) <= cap)
        for (side, io, it, rate), n in Counter(
            (r["边"], r["向"], r["货"], r["速"]) for r in self.p["过界带"]
        ).items():
            d = SIDES.index(side)
            normal = (1, 2, 3, 0)[d]
            vs = []
            for i, ids in enumerate(self.layout.leaves):
                if ids[normal] == -1 - normal:
                    v = self.var(0, n)
                    self.ports[i][(it, rate), d, io].append(v)
                    self.boundary[i, d, io, it, rate] = v
                    vs.append(v)
            self.m.add(sum(vs) == n)
        self.cross = sum(v for *_, v in self.arcs)

    def transport(self):
        k = len(self.rows)
        total = sum(self.p["规格"].values())
        area = self.layout.w * self.layout.h
        base = area_account(self.p)
        fixed = (
            base["机身"]
            + base["固定及预留"]
            + 9 * len(self.p.get("成品箱", []))
            + sum(r["数"] for r in self.p.get("墙口", []))
            + 4 * k
        )
        reference = round(100 * (fixed + len(self.p["过界带"])) / area)
        self.dev_limit = 200 * area
        self.max_deviation = self.var(0, self.dev_limit)
        self.count_deviation = self.var(0, k * self.cap)
        self.load = []
        for i in self.rows:
            pins = self.ports[i]
            for t in self.tags:
                net = sum(
                    sum(pins[t, d, "进"]) - sum(pins[t, d, "出"]) for d in range(4)
                )
                self.m.add(net + sum(self.supply[i][t]) == sum(self.demand[i][t]))
            x, y, u, v = self.g.bounds[i]
            for d in range(4):
                self.m.add(
                    sum(sum(vs) for (_, s, _), vs in pins.items() if s == d)
                    <= (v - y if d % 2 else u - x)
                )
            # wall landing cells already included in fixed. A pole can power multiple roles.
            space = (
                self.g.get(("area", i))
                - self.body[i]
                - self.fixed[i]
                - 4 * self.poles[i]
            )
            self.m.add(space >= 0)
            area_i = self.g.get(("area", i))
            load = area_i - space + sum(sum(vs) for vs in pins.values())
            self.load.append(load)
            # Search policy, never a physical infeasibility certificate. Bound
            # utilization on both sides of the same factory-wide nominal density.
            delta = 100 * load - reference * area_i
            active = self.poles[i]
            for condition in (
                delta >= -6 * area_i,
                delta <= 9 * area_i,
                self.max_deviation >= delta,
                self.max_deviation >= -delta,
            ):
                self.m.add(condition).only_enforce_if(active)
            machine_delta = k * sum(self.shape[i]) - total
            for deviation in (machine_delta, -machine_delta):
                self.m.add(self.count_deviation >= deviation).only_enforce_if(active)
            if not isinstance(self.poles[i], int):
                self.m.add(sum(sum(vs) for vs in pins.values()) == 0).only_enforce_if(
                    ~self.poles[i]
                )

        # Balance the amount of work as well as the space available per unit of work.
        total_load = sum(self.load)
        for i, load in enumerate(self.load):
            self.m.add(5 * k * load >= 4 * total_load).only_enforce_if(self.poles[i])
            self.m.add(5 * k * load <= 6 * total_load).only_enforce_if(self.poles[i])

    def install(self, cut):
        # Translate a proof to every leaf. Conditional facts are computed in local coordinates.
        from relax_macro import upper_guard

        for i in self.rows:
            self.m.add_bool_or(
                [
                    z.Not() if not isinstance(z, int) else 1 - z
                    for z in upper_guard(self, i, cut)
                ]
            )

    def plan(self, s):
        raw = self.decode(s)
        qs = [r["合同"] for r in raw["块"]]
        ox, oy, _, _ = self.parent["框"]
        for i, q in enumerate(qs):
            q["框"][:2] = [q["框"][0] + ox, q["框"][1] + oy]
            for name in ("空地", "核心"):
                if name in q:
                    pos = q[name] if name == "空地" else q[name]["位置"]
                    pos[:] = [pos[0] + ox, pos[1] + oy]
            for j, owners in enumerate(self.boxes):
                if s.value(owners[i]):
                    q.setdefault("成品箱", []).append(self.p["成品箱"][j])
        seg = [[] for _ in qs]
        for a, b, item, rate, n in raw["线路"]:
            for i, j, io in ((a, b, "出"), (b, a, "进")):
                d = self.spans[i, j]
                rect = qs[i]["框"]
                ax = d % 2
                peer = qs[j]["框"]
                lo, hi = max(rect[ax], peer[ax]), min(
                    rect[ax] + rect[ax + 2], peer[ax] + peer[ax + 2]
                )
                slots = list(range(lo - rect[ax], hi - rect[ax]))
                seg[i].append(
                    dict(
                        side=SIDES[d],
                        io=io,
                        item=item,
                        rate=rate,
                        n=n,
                        slots=slots,
                        peer=j,
                    )
                )
        for (i, d, io, it, rate), v in self.boundary.items():
            n = s.value(v)
            if n:
                r = dict(边=SIDES[d], 向=io, 货=it, 速=rate)
                qs[i]["过界带"].extend(dict(r) for _ in range(n))
                seg[i].append(
                    dict(
                        side=SIDES[d],
                        io=io,
                        item=it,
                        rate=rate,
                        n=n,
                        peer=None,
                        slots=list(range(qs[i]["框"][2 + d % 2])),
                    )
                )
        for q in qs:
            validate_contract(q)
        return dict(
            blocks=qs,
            segments=seg,
            lines=raw["线路"],
            cross=s.value(self.cross),
            loads=[s.value(v) for v in self.load],
            knives=[s.value(v) for v in self.layout.cuts],
        )


def propose(parent, k, cap, method, cuts, seed, seconds, workers, avoid):
    start = monotonic()
    a = Upper(parent, k, cap, method, cuts)
    variables = [
        *a.layout.cuts,
        *(v for row in a.counts for v in row.values()),
        *(v for *_, v in a.arcs),
        *a.boundary.values(),
    ]
    for value in avoid:
        a.m.add_forbidden_assignments(variables, [value])
    # First obtain an inventory/flow hint under ordinary balanced geometry.
    pilot = a.m.clone()
    for v, t in zip(a.layout.cuts, a.layout.sample(seed, True)):
        pilot.add(v == t)
    ps, st = solve(pilot, start + seconds * 0.40, seed, workers)
    if st in OK:
        for j in range(len(a.m.proto.variables)):
            z = a.m.get_int_var_from_proto_index(j)
            a.m.add_hint(z, ps.value(z))
    s, status = solve(a.m, start + seconds, seed, workers)
    source = "联合"
    joint = status
    if st in OK and (status not in OK or ps.objective_value < s.objective_value):
        s, status, source = ps, st, "定刀启动有解"
    record = dict(
        status=status,
        pilot=st,
        joint=joint,
        source=source,
        seconds=monotonic() - start,
        method=method,
    )
    if status not in OK:
        return None, None, record
    return a.plan(s), [s.value(v) for v in variables], record
