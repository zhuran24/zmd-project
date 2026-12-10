"""复用归档大区模型，按失败大区的局部决策短期回避。"""

from time import monotonic
from common_u import Upper as ArchivedUpper, OK, cp, solve, SIZES3, walls


from balance import sample
from common_u import body_area, wall_cells, SIDES
from collections import Counter
from library_soft import literal
from allocation import Allocation
from split_u import LeafLayout


class Upper(ArchivedUpper):
    def __init__(self, parent, k, cap, method):
        self.parent = parent
        p = dict(parent, 框=[0, 0, *parent["框"][2:]])
        Allocation.__init__(self, LeafLayout(p, k, method), cap)

    def transport(self):
        tot_body = max(1, body_area(self.p))
        area = self.layout.w * self.layout.h
        tot_net = (area - tot_body - 4 * wall_cells(self.p)
                   - 177 * int("核心" in self.p) - 36 * int("空地" in self.p))
        self.target_pct = max(15, 100 * tot_net // tot_body)
        avg_body = tot_body // self.K
        self.max_deviation = self.var(0, area)
        self.count_deviation = self.var(0, tot_body)
        self.deficits = []
        self.load = []
        for i in self.rows:
            pins = self.ports[i]
            for tag in self.tags:
                net = sum(sum(pins[tag, d, "进"]) - sum(pins[tag, d, "出"]) for d in range(4))
                self.m.add(net + sum(self.supply[i][tag]) == sum(self.demand[i][tag]))
            x, y, u, v = self.g.bounds[i]
            for d in range(4):
                self.m.add(sum(sum(vs) for (_, side, _), vs in pins.items() if side == d)
                           <= (v-y if d%2 else u-x))
            tot_pins = sum(sum(vs) for vs in pins.values())
            space = self.g.get(("area", i)) - self.body[i] - self.fixed[i]
            if "核心" in self.fixtures:
                space -= 96 * self.fixtures["核心"][3][i]
            self.load.append(self.body[i] + self.fixed[i] + tot_pins)
            di = self.var(0, area)
            self.deficits.append(di)
            self.m.add(100 * (space + di) >= self.target_pct * self.body[i] + 100 * tot_pins)
            self.m.add(self.max_deviation >= di)
            for delta in (self.body[i]-avg_body, avg_body-self.body[i]):
                self.m.add(self.count_deviation >= delta)
        self.m.minimize(500*self.cross + 900*self.max_deviation
                        + 220*sum(self.deficits) + 2*self.count_deviation)


def project_core(a):
    """Any accepted core leaf is a subset of its macro and needs four clear faces."""
    if "空地" in a.fixtures:
        sx, sy, _, _ = a.fixtures["空地"]
        a.m.add(sx >= 3)
        a.m.add(sy <= 61)
    if "核心" not in a.fixtures:
        return
    X, Y, axis, owners = a.fixtures["核心"]
    dx, dy = 2 - axis, 1 + axis
    a.m.add(X - dx >= 8)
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


def fixture_terms(a, i, f):
    """Local macro fixtures. Wall starts are fixed by the cutting grid; ore counts are decisions."""
    from library import literal
    from collections import Counter

    x, y, u, v = a.g.bounds[i]
    for key, name in (("core", "核心"), ("reserve", "空地")):
        if name not in a.fixtures:
            if f[key]:
                yield 0, "eq", 1
            continue
        X, Y, axis, owners = a.fixtures[name]
        yield owners[i], "eq", int(bool(f[key]))
        if key == "core" and f[key]:
            omit = {"位置", "出矿轴"}
            yield int({k:v for k,v in a.p[name].items() if k not in omit} ==
                      {k:v for k,v in f[key].items() if k not in omit}), "eq", 1
        if f[key]:
            pos = f[key]["位置"] if key == "core" else f[key]
            yield X - x, "eq", pos[0]
            yield Y - y, "eq", pos[1]
            if key == "core":
                yield axis, "eq", int(f[key]["出矿轴"] == "上下")
    for side in ("左", "下"):
        required = [(t, ore, depth) for s, t, ore, depth in f["walls"] if s == side]
        ores = a.ores.get((i, side), {})
        inventory = Counter(ore for t, ore, d in required)
        # Upper.decode assigns ore types in insertion order to increasing starts.
        if required and [o for _,o,_ in sorted(required)] != [o for o in ores for _ in range(inventory[o])]:
            yield 0, "eq", 1
        for ore in set(ores) | set(inventory):
            yield ores.get(ore, 0), "eq", inventory[ore]
        for t, ore, depth in required:
            shift = y if side == "左" else x
            yield (v - y if side == "左" else u - x), "ge", t + 3
            offsets = [
                literal(a, start - shift, "eq", t)
                for start in a.layout.wall_starts[side]
            ]
            yield sum(offsets), "ge", 1
            if side == "下":
                yield v - y, "eq", depth + 1

def install_macro_guards(a, cuts, avoid):
    from district import orientations

    a.literals = {}
    def exclude(terms):
        flags = [literal(a, *t) for t in terms]
        a.m.add_bool_or([1-f if isinstance(f, int) else ~f for f in flags])

    for i, (x,y,u,v) in enumerate(a.g.bounds):
        for cut in cuts:
            for r in orientations(cut["kind"], cut["rule"]):
                terms = list(fixture_terms(a, i, r["fixture"]))
                if cut["kind"] == "pack":
                    terms.extend((z, "ge", n) for z,n in zip(a.shape[i], r["shapes"]) if n)
                    op = "le"
                else:
                    row = a.counts[i]
                    terms.extend((z, "eq", r["specs"].get(k,0)) for k,z in row.items())
                    if set(r["specs"]) - row.keys():
                        continue
                    for side,io,item,rate,n in r["face"]:
                        terms.append((sum(a.ports[i].get(((item,rate), SIDES.index(side),io),())), "eq", n))
                    terms.append((sum(sum(vs) for vs in a.ports[i].values()), "eq",
                                  sum(p[-1] for p in r["face"])))
                    from common_u import digest
                    boxes = Counter(digest(b) for b in r["boxes"])
                    ids = [digest(b) for b in a.p.get("成品箱", [])]
                    for key in set(ids) | set(boxes):
                        terms.append((sum(o[i] for k,o in zip(ids,a.boxes) if k == key), "eq", boxes[key]))
                    op = "eq" if r["face"] else "le"
                terms.extend((z, op, n) for z,n in ((u-x,r["w"]), (v-y,r["h"])) if n is not None)
                exclude(terms)
        for r in avoid:
            terms = [(u-x, "le", r["w"]), (v-y, "le", r["h"]),
                     (sum(a.wallcounts[i]), "ge", r["walls"])]
            terms.extend((z, "ge", n) for z,n in zip(a.shape[i],r["shapes"]) if n)
            exclude(terms)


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
    install_macro_guards(a, [], avoid)
    pilot = a.m.clone()
    for z, value in zip(a.layout.cuts, sample(a.layout, seed) or ()):
        pilot.add(z == value)
    ps, pr = solve(pilot, start + (end-start)*0.35, seed, workers)
    # The ordinary pilot is an observed proposal. Check it before accepting a hint
    # or a fallback. This records actual cross-location hits, including unchanged ids.
    hits = []
    if cuts and pr in OK:
        from district import guard_matches, orientations
        from common_u import digest
        candidate = a.plan(ps)
        for i, q in enumerate(candidate["blocks"]):
            for c in cuts:
                if any(guard_matches(c["kind"], r, q) for r in orientations(c["kind"],c["rule"])):
                    hits.append(dict(id=digest(c["rule"]), i=i, box=q["框"],
                                     source_i=c["source"]["i"], source_box=c["source"]["q"]["框"],
                                     source_method=c["source"]["method"], method=method))
    install_macro_guards(a, cuts, [])
    if pr in OK and not hits:
        for j, v in enumerate(ps.response_proto.solution):
            a.m.add_hint(a.m.get_int_var_from_proto_index(j), v)
    s, st = solve(a.m, end, seed, workers)
    if pr in OK and not hits and (st not in OK or ps.objective_value < s.objective_value):
        s, st = ps, pr
    rec = dict(
        status=st,
        pilot=pr, pilot_hits=hits,
        seconds=monotonic() - start,
        method=method,
        avoid=len(avoid),
        cuts=len(cuts),
    )
    if st not in OK:
        return None, None, rec
    return a.plan(s), None, rec
