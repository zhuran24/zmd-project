"""复用归档大区模型，按失败大区的局部决策短期回避。"""

from time import monotonic
from common_u import Upper, OK, cp, solve, SIZES3, walls


def macro_pack(q, end):
    from common_u import SHAPE
    from collections import Counter

    m = cp.CpModel()
    w, h = q["框"][2:]
    counts = Counter()
    for k, n in q["规格"].items():
        counts[SHAPE[k]] += n
    xs, ys = [], []
    for i, (a, b) in enumerate(SIZES3):
        last = None
        for _ in range(counts[i]):
            d = m.new_bool_var("转") if a != b else 0
            x = m.new_int_var(0, w, "x")
            y = m.new_int_var(0, h, "y")
            u = m.new_int_var(0, w, "u")
            v = m.new_int_var(0, h, "v")
            xs.append(m.new_interval_var(x, a + (b - a) * d, u, ""))
            ys.append(m.new_interval_var(y, b + (a - b) * d, v, ""))
            if last is not None:
                m.add(x * h + y > last)
            last = x * h + y
    m.add_no_overlap_2d(xs, ys)
    _, st = solve(m, end, first=True)
    if st == "INFEASIBLE":
        return dict(size=[w, h], shape=[counts[i] for i in range(3)], frame=None)
    return None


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
    X, Y, _, owners = a.fixtures["核心"]
    ring = (X - 1, Y - 1, 11, 11)
    for i, (x, y, u, v) in enumerate(a.g.bounds):
        for cond in (X >= x + 1, Y >= y + 1, X + 10 <= u, Y + 10 <= v, a.shape[i][0] >= 1):
            a.m.add(cond).only_enforce_if(owners[i])
    if "空地" in a.fixtures:
        sx, sy, _, _ = a.fixtures["空地"]
        a.disjoint(ring, (sx, sy, 6, 6))
    for side, t, _ in walls(a.p):
        fixture = (0, t, 2, 3) if side == "左" else (t, a.layout.h - 2, 3, 2)
        a.disjoint(ring, fixture)


def macro(parent, k, cap, method, cuts, avoid, seed, end, workers):
    start = monotonic()
    a = Upper(parent, k, cap, method, cuts)
    project_core(a)
    from geometry import fixture_capacity

    for i, j, axis in a.layout.seams:
        if a.objectlist:
            raw = a.g.get(("seam", i, j, axis))
            cap = fixture_capacity(a, a.g.get(("segment", i, j, axis)), axis, a.objectlist, raw)
            a.m.add(sum(z for u, v, _, z in a.arcs if {u, v} == {i, j}) <= cap)
    scopes = [scope(a, i) for i in a.rows]
    for i, values in avoid:
        a.m.add_forbidden_assignments(scopes[i], [values])
    pilot = a.m.clone()
    for z, value in zip(a.layout.cuts, a.layout.sample(seed, True)):
        pilot.add(z == value)
    ps, pr = solve(pilot, start + (end - start) * 0.4, seed, workers)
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
