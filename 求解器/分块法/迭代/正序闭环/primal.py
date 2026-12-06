"""同一联合模型的初始解和刀位精修。只使用本批模型自己的 CP 解。"""

from time import monotonic
from modules import solve
from cuts import covers

OK = ("FEASIBLE", "OPTIMAL")


def hints(model, solver):
    model.clear_hints()
    for i, v in enumerate(solver.response_proto.solution):
        if i >= len(model.proto.variables):
            break
        model.add_hint(model.get_int_var_from_proto_index(i), v)


def search(a, seconds, seed, hard):
    end = monotonic() + seconds
    details = []
    blocked = []
    old = None
    if seconds > 1.5:
        # 几何起点只由树和父框计算。规格分配与物料流即使在这一步也都是未知量。
        p = a.m.clone()
        if a.foreign_clauses:
            tautology = p.add_bool_or([True]).proto
            for i in a.foreign_clauses:
                p.proto.constraints[i].copy_from(tautology)
        for v, t in zip(a.layout.cuts, a.layout.sample(seed, True)):
            p.add(v == t)
        old, st = solve(p, min(1.0, seconds * 0.22), seed)
        details.append(["均分起点", st])
        if st in OK:
            proposal, _ = a.plan(old)
            blocked = [
                (j, k)
                for j, c in enumerate(hard)
                for k, q in proposal["叶"].items()
                if int(k) != c["i"] and covers(c, q, int(k))
            ]
            if blocked:
                details.append(["异块割实拦", proposal])
                old = None
            else:
                hints(a.m, old)
        else:
            old = None
    s, st = solve(a.m, max(0.001, end - monotonic() - min(0.65, seconds * 0.10)), seed)
    details.append(["联合", st])
    if old is not None and (st not in OK or old.objective_value < s.objective_value):
        s, st = old, "FEASIBLE"
    if st == "FEASIBLE" and end - monotonic() > 0.04:
        p = a.m.clone()
        for z in [
            *(v for row in a.counts for v in row.values()),
            *(v for *_, v in a.arcs),
            *a.boundary.values(),
        ]:
            p.add(z == s.value(z))
        hints(p, s)
        polished, status = solve(p, max(0.001, end - monotonic()), seed)
        details.append(["本轮合同再调刀位", status])
        if status in OK and polished.objective_value < s.objective_value:
            s = polished
    if st in OK:
        hints(a.m, s)
    return s, st, details, blocked
