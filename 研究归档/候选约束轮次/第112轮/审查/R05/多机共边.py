"""剩下几块要几台一起算才死。做法：每种大机先用 逐货单机 找出全部走得通的（位置, 进货面），看它是不是只能贴着某条外边直接收（或直接发）某种货；
只能这样的几台，收的货加起来不能超过那条外边的总量。两台同时贴同一边时机身不重叠，所以口也不重叠，可以直接加。"""
import sys; sys.argv = ["x"]; from 逐货单机 import *
A = {d["号"]: d for d in pickle.load(open(B / "00-Claude-检查方案与门禁/底账/分块.pkl", "rb"))}
def poses(k, name):
    row = SPECS[name]; w0, h0 = size(name); eat, make = {g: v for g, v, _ in row["进货"]}, {g: v for g, v, _ in row["出货"]}; out = []
    for w, h, sides in ((w0, h0, "上下"), (h0, w0, "左右")) if w0 != h0 else ((w0, h0, "上下左右"),):
        for x in range(k.W - w + 1):
            for y in range(k.H - h + 1):
                body = k.ok(x, y, w, h)
                if body is None: continue
                hub = k.hub(body)
                for s in sides:
                    if all(reach(k, body, hub, side_cells(x, y, w, h, e), e, io, {g: a[g] for g in S}, p) >= 0 for e, io, a in ((s, "进", eat), (OPP[s], "出", make)) for m in range(1, len(a) + 1) for S in combinations(a, m) for p in ((False, True) if io == "出" else (False,))): out.append((x, y, w, h, s))
    return out
for n in sys.stdin.read().split():
    d = A[n]; k = 地(d); print("==", n, d["W"], "×", d["H"], "压", round(d["压"], 3)); force = defaultdict(int); names = defaultdict(list)
    for name, c in d["规格"].items():
        if not c: continue
        P = poses(k, name)
        if not P: continue
        edge = lambda p, e: {"上": p[1] == 0, "下": p[1] + p[3] == k.H, "左": p[0] == 0, "右": p[0] + p[2] == k.W}[e]
        for io, way in (("进", lambda s: s), ("出", lambda s: OPP[s])):
            for e in "上下左右":
                if all(way(p[4]) == e and edge(p, e) for p in P):
                    for g, v, _ in SPECS[name]["进货" if io == "进" else "出货"]: force[e, io, g] += v * c; names[e, io, g].append((name, c))
    for (e, io, g), v in force.items(): print("  ", "超" if v > k.phi[e, io, g] else "够", e, io, g, "要", v, "有", k.phi[e, io, g], names[e, io, g])
    big = [(size(x), c, x) for x, c in d["规格"].items() if c and min(size(x)) > 3]; print("   大中机", sum(c * (6 if s[0] != s[1] else 5) for s, c, _ in big), "长边", max(d["W"], d["H"]), big)
    from ortools.sat.python import cp_model as cp
    m = cp.CpModel(); use = defaultdict(list); pick = []
    for (w0, h0), c, name in big:
        P = sorted({p[:4] for p in poses(k, name)}); v = [m.new_bool_var("") for _ in P]; m.add(sum(v) == c); pick.append((name, c, len(P), P[:6]))
        for b, (x, y, w, h) in zip(v, P):
            for a in range(w):
                for e in range(h): use[x + a, y + e].append(b)
    for l in use.values(): m.add_at_most_one(l)
    s = cp.CpSolver(); s.parameters.num_workers = 1; print("   大中机各挑走得通的位置、互不重叠：", s.status_name(s.solve(m)), pick)
