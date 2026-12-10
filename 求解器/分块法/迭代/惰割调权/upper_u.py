"""复用归档大区模型，按失败大区的局部决策短期回避。"""

from time import monotonic
from common_u import Upper as ArchivedUpper, OK, cp, solve, SIZES3, walls


from balance import sample, penalty, target_pct, plant_cost, flow_balance, soft_pair
from common_u import body_area, wall_cells, SHAPE
from allocation import Allocation
from split_u import LeafLayout, SeamFeatures


class Upper(ArchivedUpper):
    def __init__(self, parent, k, cap, method):
        self.parent = parent
        p = dict(parent, 框=[0, 0, *parent["框"][2:]])
        layout = LeafLayout(p, k, method)
        Allocation.__init__(self, layout, cap)

    def machines(self):
        from collections import Counter
        self.g = SeamFeatures(self.layout,self.m)
        totals = Counter()
        for name, n in self.p["规格"].items():
            totals[SHAPE[name]] += n
        for i in self.rows:
            row = [self.var(0, min(self.cap, totals[t])) for t in range(3)]
            self.m.add(sum(row) <= self.cap)
            self.shape.append(row)
            self.body.append(sum(a*b*n for (a,b),n in zip(SIZES3,row)))
            self.poles.append(0)  # decode() exposes this archived field only.

    def facilities(self):
        from collections import Counter
        from common_u import demand_rows
        p = self.p
        types = Counter(ore for side, t, ore in walls(p))
        self.wallcounts = [[] for _ in self.rows]
        for i, ids in enumerate(self.layout.leaves):
            for side, edge_id in [("左", ids[0]), ("下", ids[3])]:
                if edge_id != (-1 if side == "左" else -4) or not self.layout.wall_starts[side]:
                    continue
                ores = {ore: self.var(0, n) for ore, n in types.items()}
                self.ores[i, side] = ores
                self.bound(sum(ores.values()), ("wall", i, side), "eq")
                self.wallcounts[i].extend(ores.values())
                for ore, count in ores.items():
                    self.supply[i][ore, 20].append(count)
        for ore, n in types.items():
            self.m.add(sum(row[ore] for row in self.ores.values()) == n)
        self.fixed = [4 * sum(counts) for counts in self.wallcounts]
        W, H = p["框"][2:]
        for name, size in [("核心", 9), ("空地", 6)]:
            if name not in p:
                continue
            X, Y = self.var(0, W - size), self.var(0, H - size)
            axis = self.flag() if name == "核心" else None  # 1 = 上下
            for A, B, s in self.objectlist:
                self.disjoint((A, B, s, s), (X, Y, size, size))
            self.objectlist.append((X, Y, size))
            for side, t, _ in walls(p):
                if side == "左":
                    footprint, front = (0, t, 1, 3), (1, t + 1, 1, 1)
                else:
                    footprint, front = (t, H - 1, 3, 1), (t + 1, H - 2, 1, 1)
                self.disjoint((X, Y, size, size), footprint)
                self.disjoint((X, Y, size, size), front)
            owners = []
            for i, (x, y, u, v) in enumerate(self.g.bounds):
                on = self.flag()
                owners.append(on)
                for expr in [
                    X >= x,
                    Y >= y,
                    X + size <= u,
                    Y + size <= v,
                ]:
                    self.guarded(self.m.add(expr).only_enforce_if(on), ("rect", i), "eq")
                self.fixed[i] += size * size * on
                if name == "核心":
                    for r in p[name]["出矿"]:
                        self.supply[i][r["矿"], 20].append(r["数"] * on)
                    for tag in demand_rows(p[name]["收货"]):
                        self.demand[i][tag].append(on)
            self.m.add(sum(owners) == 1)
            self.fixtures[name] = (X, Y, axis, owners)

        self.boxes = []
        for box in p.get("成品箱",[]):
            owners = [self.flag() for _ in self.rows]
            self.m.add_exactly_one(owners)
            self.boxes.append(owners)
            for i,on in enumerate(owners):
                self.fixed[i] += 9*on
                for tag in demand_rows(box["收货"]):
                    self.demand[i][tag].append(on)

    def transport(self):
        p = self.p
        target = target_pct(p)
        deficits, excesses, bypasses, terms = [], [], [], []
        self.load = []
        avg_solid = (body_area(p) + 5 * wall_cells(p) + 225 * ("核心" in p)
                     + 36 * ("空地" in p)) // self.K
        self.count_deviation = self.var(0, 4 * 70**2)
        for i, (x, y, u, v) in enumerate(self.g.bounds):
            _, slack, total, bypass = flow_balance(self, i)
            core = self.fixtures["核心"][3][i] if "核心" in self.fixtures else 0
            reserve = self.fixtures["空地"][3][i] if "空地" in self.fixtures else 0
            d, o = soft_pair(self, slack - 144*core, self.body[i], target, 4, 100*total)
            deficits.append(d)
            excesses.append(o)
            bypasses.append(bypass)
            terms.append(1600 * plant_cost(self, i))
            if "核心" in self.fixtures:
                terms.extend((900 * penalty(self, self.shape[i][1], core),
                              6000 * penalty(self, reserve, core)))
            if "空地" in self.fixtures:
                terms.append(3500 * penalty(self, self.ge(sum(self.wallcounts[i]), 1), reserve))
            if self.K >= 6:
                terms.extend((1200 * penalty(self, 20 - (u-x)),
                              1200 * penalty(self, 20 - (v-y))))
            solid = self.body[i] + self.fixed[i] + 144*core
            self.m.add(self.count_deviation >= solid - avg_solid)
            self.m.add(self.count_deviation >= avg_solid - solid)
            self.load.append(self.body[i] + self.fixed[i] + total)
        peak = self.var(0, 4 * 70**2)
        self.m.add_max_equality(peak, deficits)
        self.m.minimize(1200*peak + 350*sum(deficits) + 250*sum(excesses) + sum(terms)
                        + 400*self.cross + 300*sum(bypasses) + 3*self.count_deviation)


def project_core(a):
    """Any accepted core leaf is a subset of its macro and needs four clear faces."""
    if "空地" in a.fixtures:
        sx, sy, _, _ = a.fixtures["空地"]
        a.m.add(sx >= 3)
        a.m.add(sy <= a.layout.h - 8)
    if "核心" not in a.fixtures:
        return
    X, Y, axis, owners = a.fixtures["核心"]
    dx, dy = 2 - axis, 1 + axis
    a.m.add(X - dx >= 8)
    a.m.add(Y - dy >= 2)
    a.m.add(X + 9 + dx <= a.layout.w - 2)
    a.m.add(Y + 9 + dy <= 62)
    ring = (X - dx, Y - dy, 9 + 2*dx, 9 + 2*dy)
    for i, (x, y, u, v) in enumerate(a.g.bounds):
        for cond in (X >= x + dx, Y >= y + dy, X + 9 + dx <= u, Y + 9 + dy <= v):
            a.m.add(cond).only_enforce_if(owners[i])
    if "空地" in a.fixtures:
        sx, sy, _, _ = a.fixtures["空地"]
        a.disjoint(ring, (sx, sy, 6, 6))
    for side, t, _ in walls(a.p):
        fixture = (0, t, 2, 3) if side == "左" else (t, a.layout.h - 2, 3, 2)
        a.disjoint(ring, fixture)


def scope(a, i):
    result = [*a.layout.cuts, *a.counts[i].values(), *a.half[i].values()]
    for x, y, ax, owners in a.fixtures.values():
        result.append(owners[i])
        for field in (x, y, ax):
            if field is not None:
                local = a.var(0, 70)
                a.m.add(local == field).only_enforce_if(owners[i])
                a.m.add(local == 0).only_enforce_if(~owners[i])
                result.append(local)
    result.extend(owners[i] for owners in a.boxes)
    for (j, s), ores in a.ores.items():
        if j == i:
            result.extend(ores.values())
    result.extend(v for aa, bb, t, v in a.arcs if i in (aa, bb))
    result.extend(v for (j, *_), v in a.boundary.items() if j == i)
    return result


def macro(parent, k, cap, method, cuts, avoid, seed, end, workers):
    start = monotonic()
    a = Upper(parent, k, cap, method)
    project_core(a)
    from geometry import fixture_capacity

    for i, j, axis in a.layout.seams:
        if a.objectlist:
            raw = a.g.get(("seam", i, j, axis))
            cap = fixture_capacity(
                a, a.g.get(("segment", i, j, axis)), axis, a.objectlist, raw
            )
            a.m.add(sum(z for u, v, _, z in a.arcs if {u, v} == {i, j}) <= cap)
    scopes = [scope(a, i) for i in a.rows]
    from library_soft import literal

    a.literals = {}
    for c in cuts:
        if c["kind"] == "trees" and c["method"] == method:
            a.m.add_forbidden_assignments(scopes[c["i"]], [c["values"]])
    for i, values in avoid:
        # A short-lived exclusion references only the four sides of this
        # rectangle and its own allocation. Unrelated sibling cuts stay free.
        indices = sorted({v for v in a.layout.leaves[i] if v >= 0})
        indices.extend(range(len(a.layout.cuts),len(scopes[i])))
        a.m.add_forbidden_assignments([scopes[i][j] for j in indices],
                                      [[values[j] for j in indices]])
    pilot = a.m.clone()
    for z, value in zip(a.layout.cuts, sample(a.layout, seed) or ()):
        pilot.add(z == value)
    ps, pr = solve(pilot, start + (end-start)*0.35, seed, workers)
    if pr in OK:
        for j, v in enumerate(ps.response_proto.solution):
            a.m.add_hint(a.m.get_int_var_from_proto_index(j), v)
    s, st = solve(a.m, end, seed, workers)
    if pr in OK and (st not in OK or ps.objective_value < s.objective_value):
        s, st = ps, pr
    rec = dict(
        status=st,
        pilot=pr,
        seconds=monotonic() - start,
        method=method,
        avoid=len(avoid),
        cuts=len(cuts),
    )
    if st not in OK:
        return None, None, rec
    return a.plan(s), [[s.value(z) for z in vs] for vs in scopes], rec
