"""复用归档大区模型，按失败大区的局部决策短期回避。"""

from time import monotonic
from common_u import Upper as ArchivedUpper, OK, cp, solve, SIZES3, walls


from balance import empty_cells, sample
from common_u import count


class Upper(ArchivedUpper):
    def transport(self):
        n = count(self.p)
        empty = empty_cells(self.p)
        area = self.layout.w * self.layout.h
        self.dev_limit = 100 * area
        self.max_deviation = self.var(0, self.dev_limit)
        self.count_deviation = self.var(0, self.K * self.cap)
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
            bodies = sum(self.shape[i])
            space = self.g.get(("area", i)) - self.body[i] - self.fixed[i]
            self.load.append(self.body[i] + self.fixed[i] + sum(sum(vs) for vs in pins.values()))
            self.m.add(100*space >= (84*empty//n)*bodies)
            delta = 100*space - (100*empty//n)*bodies
            for signed in (delta, -delta):
                self.m.add(self.max_deviation >= signed)
            for signed in (self.K*bodies-n, n-self.K*bodies):
                self.m.add(self.count_deviation >= signed)


def macro_pack(q):
    from screens import quick

    return quick(q, 1)[1]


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
    for (j, s), ores in a.ores.items():
        if j == i:
            result.extend(ores.values())
    result.extend(v for aa, bb, t, v in a.arcs if i in (aa, bb))
    result.extend(v for (j, *_), v in a.boundary.items() if j == i)
    return result


def project_core(a):
    """Any accepted core leaf is a subset of its macro and needs four clear faces."""
    if "核心" not in a.fixtures:
        return
    X, Y, axis, owners = a.fixtures["核心"]
    dx, dy = 2 - axis, 1 + axis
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


def fixed_pack_terms(a, i, r):
    """Local macro fixtures. Wall starts are fixed by the cutting grid; ore counts are decisions."""
    from library import literal
    from collections import Counter

    x, y, u, v = a.g.bounds[i]
    f = r["fixture"]
    for key, name in (("core", "核心"), ("reserve", "空地")):
        if name not in a.fixtures:
            if f[key]:
                yield 0, "eq", 1
            continue
        X, Y, axis, owners = a.fixtures[name]
        yield owners[i], "eq", int(bool(f[key]))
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
    for z, n in zip(a.shape[i], r["shapes"]):
        if n:
            yield z, "ge", n
    for expr, n in ((u - x, r["w"]), (v - y, r["h"])):
        if n is not None:
            yield expr, "le", n


def macro(parent, k, cap, method, cuts, avoid, seed, end, workers, keep=()):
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
    from library import literal

    a.literals = {}
    for c in cuts:
        if c["kind"] == "pack" and not any(c["rule"]["fixture"].values()):
            r = c["rule"]
            for i, (x, y, u, v) in enumerate(a.g.bounds):
                for W, H in {(r["w"], r["h"]), (r["h"], r["w"])}:
                    guards = [
                        (z, "ge", n) for z, n in zip(a.shape[i], r["shapes"]) if n
                    ]
                    guards.extend(
                        (e, "le", n)
                        for e, n in ((u - x, W), (v - y, H))
                        if n is not None
                    )
                    flags = [literal(a, *t) for t in guards]
                    a.m.add_bool_or(
                        [1 - z if isinstance(z, int) else ~z for z in flags]
                    )
        elif c["kind"] == "pack":
            for i in a.rows:
                guards = [
                    literal(a, *term) for term in fixed_pack_terms(a, i, c["rule"])
                ]
                a.m.add_bool_or([1 - z if isinstance(z, int) else ~z for z in guards])
        elif c["method"] == method:
            a.m.add_forbidden_assignments(scopes[c["i"]], [c["values"]])
    for i, values in avoid:
        if isinstance(i, tuple):
            # Duplicate CP variables across neighbouring region scopes need only one column.
            joint = {
                v.index: (v, n)
                for j, vals in zip(i, values)
                for v, n in zip(scopes[j], vals)
            }
            a.m.add_forbidden_assignments(
                [v for v, _ in joint.values()], [[n for _, n in joint.values()]]
            )
        else:
            a.m.add_forbidden_assignments(scopes[i], [values])
    pilot = a.m.clone()
    if keep:
        for i, vals in keep:
            for z, value in zip(scopes[i], vals, strict=True):
                pilot.add(z == value)
    else:
        for z, value in zip(a.layout.cuts, sample(a.layout, seed) or ()):
            pilot.add(z == value)
    ps, pr = solve(pilot, start + (end-start)*0.28, seed, workers)
    guided = None
    if not keep and seed % 3 != 1:
        from archive_seed import guide
        witness_model = a.m.clone()
        if guide(a, witness_model, seed):
            gs, guided = solve(witness_model, start+(end-start)*0.67, seed, workers)
            if guided in OK:
                result = a.plan(gs)
                return result, [[gs.value(z) for z in vs] for vs in scopes], dict(
                    status=guided, pilot=pr, archive_guide=guided, seconds=monotonic()-start,
                    method=method, avoid=len(avoid), cuts=len(cuts), kept=0)
    if pr in OK:
        for j, v in enumerate(ps.response_proto.solution):
            a.m.add_hint(a.m.get_int_var_from_proto_index(j), v)
    s, st = solve(a.m, end, seed, workers)
    if pr in OK and (st not in OK or ps.objective_value < s.objective_value):
        s, st = ps, pr
    rec = dict(
        status=st, archive_guide=guided,
        pilot=pr,
        seconds=monotonic() - start,
        method=method,
        avoid=len(avoid),
        cuts=len(cuts), kept=len(keep),
    )
    if st not in OK:
        return None, None, rec
    return a.plan(s), [[s.value(z) for z in vs] for vs in scopes], rec
