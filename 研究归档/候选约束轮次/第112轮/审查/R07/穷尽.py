"""把 C11、C12 照条文编进反例机（混带、桥、半载全放开，最大最小都用等式），求左端减右端最多能到多少。大于 0 就是反例。编码是另写的，没看候选的。
用法 穷尽.py 进程 每题秒数"""
import sys; from itertools import product; from pathlib import Path; from multiprocessing import get_context
H0 = Path(__file__).resolve().parent; sys.path[:0] = [str(H0.parents[1] / "00-Claude-检查方案与门禁"), str(H0)]; sys.dont_write_bytecode = True
from 小格 import *; import 独立C11C12 as M
AX = {"左": "X", "右": "X", "上": "Y", "下": "Y"}; AXIS = {"X": ("左", "右", "上", "下"), "Y": ("上", "下", "左", "右")}; BIG = 400000
def encode(z):
    m, W, H, G = z.m, z.W, z.H, z.goods; new = lambda lo=-BIG, hi=BIG: m.new_int_var(lo, hi, "")
    def top(xs): v = new(); m.add_max_equality(v, xs); return v
    def low(xs): v = new(); m.add_min_equality(v, xs); return v
    def pos(x): return top([x, 0])
    def up(x): q = new(0); m.add(20 * q >= x); m.add(20 * q <= x + 19); return q
    def any_(bs): b = m.new_bool_var(""); m.add_max_equality(b, bs) if bs else m.add(b == 0); return b
    def both(a, b): c = m.new_bool_var(""); m.add_min_equality(c, [a, b]); return c
    edges = {k[:2] for k in z.on}; act = {e: any_([z.on[(*e, g)] for g in G if (*e, g) in z.on]) for e in edges}; isT = {}
    for c in z.cells: isT[c] = b = m.new_bool_var(""); m.add(b == z.T[c])
    rim = {s: [c for c in z.cells if {"上": c[1] == 0, "下": c[1] == H - 1, "左": c[0] == 0, "右": c[0] == W - 1}[s]] for s in S}; far = lambda c, s: (c[0] + STEP[s][0], c[1] + STEP[s][1]); at = lambda c, s: c[1] if s in "左右" else c[0]
    gate = {(s, "出"): [(at(c, s), (c, s)) for c in rim[s] if (c, s) in edges] for s in S} | {(s, "进"): [(at(c, s), (far(c, s), OPP[s])) for c in rim[s] if (far(c, s), OPP[s]) in edges] for s in S}
    fl = lambda e, g: z.f.get((*e, g), 0); phi = {(s, io, g): sum(fl(e, g) for _, e in gate[s, io]) for s in S for io in "进出" for g in G}; P = {k: sum(act[e] for _, e in v) for k, v in gate.items()}
    Sg, Dg, cap, hasS, hasD = {(a, g): 0 for a in "XY" for g in G}, {(a, g): 0 for a in "XY" for g in G}, {"X": 0, "Y": 0}, {(a, g): [] for a in "XY" for g in G}, {(a, g): [] for a in "XY" for g in G}
    for (b, name, kind, x, y, w, h, o), t in zip(z.place, z.load):
        need, make = RECIPE[name]; a = AX[o]; cap[a] = cap[a] + b * (h if a == "X" else w)
        for g, c in need.items(): Dg[a, g] = Dg[a, g] + c * t; hasD[a, g].append(b)
        for g, c in make.items():
            hasS[a, g].append(b)
            if c == .2: k = m.new_int_var(0, 4, ""); m.add(5 * k == t); Sg[a, g] = Sg[a, g] + k
            else: Sg[a, g] = Sg[a, g] + c * t
    hasS, hasD = ({k: any_(v) for k, v in d.items()} for d in (hasS, hasD)); inside = set(z.cells); cnt = {(a, io): 0 for a in "XY" for io in "进出"}
    for c, s in edges:
        if c in inside: cnt[AX[s], "出"] = cnt[AX[s], "出"] + both(act[c, s], isT[c].negated())
        if far(c, s) in inside: cnt[AX[s], "进"] = cnt[AX[s], "进"] + both(act[c, s], isT[far(c, s)].negated())
    R, made = {}, {g: Sg["X", g] + Sg["Y", g] for g in G}
    ways = [dict(t) for t in {tuple(sorted((g, w.get(g, 0)) for g in G)) for w in M.WAYS} if any(v for _, v in t)]
    for a, (lo, hi, t1, t2) in AXIS.items():
        n, span = (W, H) if a == "X" else (H, W); L = low([P[lo, "进"], P[lo, "出"], P[hi, "进"], P[hi, "出"], span]); d, d0, f, f0 = {}, {}, {}, {}
        for io, own, has in (("进", Dg, hasD), ("出", Sg, hasS)):
            fit = []
            for s in (lo, hi):
                for _, e in gate[s, io]:
                    bad = any_([both(z.on[(*e, g)], has[a, g].negated()) for g in G if (*e, g) in z.on]); fit.append(both(act[e], bad.negated()))
            share = sum(low([phi[lo, io, g] + phi[hi, io, g], own[a, g]]) for g in G); d[io] = low([sum(fit), cnt[a, io], cap[a], 2 * span]); d0[io] = low([P[lo, io] + P[hi, io], cap[a], 2 * span]); f[io] = low([20 * d[io], share]); f0[io] = low([20 * d0[io], share])
        dc = low([d["进"] + d["出"], 2 * span]); df = low([f["进"] + f["出"], 20 * dc]); df0 = low([f0["进"] + f0["出"], 20 * (d0["进"] + d0["出"]), 40 * span])
        def cross(side, c, flip):
            rest = c if flip else n - c; part = lambda s, io, g: sum(fl(e, g) for p, e in gate[s, io] if (p < c if flip else p >= c))
            return top([0] + [sum(pos(phi[side, "出", g] - phi[side, "进", g] - made[g] + part(t1, "出", g) + part(t2, "出", g) - b1 * part(t1, "进", g) - b2 * part(t2, "进", g)) for g in G) - 20 * rest * (2 - b1 - b2) for b1, b2 in product((0, 1), repeat=2)])
        pf = pc = 0
        for c in range(1, n): go, back = cross(hi, c, False), cross(lo, c, True); pf = pf + top([go, back, go + back - 20 * L]); ug, ub = up(go), up(back); pc = pc + top([ug, ub, ug + ub - L])
        gos, backs = [0], [0]
        for w in ways if n > 1 else []:
            jump = 0
            for (b, name, kind, x, y, pw, ph, o), t in zip(z.place, z.load):
                need, make = RECIPE[name]; lo_, li = round(5 * sum(w.get(g, 0) * c for g, c in make.items())), round(5 * sum(w.get(g, 0) * c for g, c in need.items())); size = pw if a == "X" else ph
                jump = jump + t * (min(lo_, li) * min(n - 1, size + 1 if AX[o] == a else size - 1) + max(0, lo_ - li) * (n - 1))
            wt = lambda s, io: sum(w.get(g, 0) * phi[s, io, g] for g in G); mom = lambda io, rev: sum(w.get(g, 0) * (n - 1 - p if rev else p) * fl(e, g) for s in (t1, t2) for p, e in gate[s, io] for g in G)
            gos.append(5 * ((n - 1) * (wt(hi, "出") - wt(hi, "进")) + mom("出", False) - mom("进", False)) - jump); backs.append(5 * ((n - 1) * (wt(lo, "出") - wt(lo, "进")) + mom("出", True) - mom("进", True)) - jump)
        go, back = top(gos), top(backs); chain = top([go, back, go + back - 1200 * (n - 1) * L]); tot = lambda d_, io: sum(d_[a, g] + phi[lo, io, g] + phi[hi, io, g] for g in G)
        R[a] = dict(L=L, dc=dc, df=df, df0=df0, pf=pf, pc=pc, chain=chain, 度入=cnt[a, "出"] + P[lo, "进"] + P[hi, "进"], 度出=cnt[a, "进"] + P[lo, "出"] + P[hi, "出"], 量入=tot(Sg, "进"), 量出=tot(Dg, "出"))
    X, Y, T = R["X"], R["Y"], z.运格; net = {g: phi["左", "进", g] + phi["右", "进", g] + Sg["X", g] - phi["左", "出", g] - phi["右", "出", g] - Dg["X", g] for g in G}; turn = up(sum(pos(v) for v in net.values())) + up(sum(pos(-v) for v in net.values()))
    out = {"C11 一": X["度入"] + X["度出"] - 2 * X["dc"] + 2 * X["pc"] - 2 * T - 2 * X["L"]}
    for q in "入出":
        deg = X["度" + q] + Y["度" + q] - X["dc"] - Y["dc"] + X["pc"] + Y["pc"]; out["C11 二" + q] = deg - 3 * T - low([X["L"], Y["L"]]); out["C11 三" + q] = 20 * deg + X["量" + q] + Y["量" + q] - X["df"] - Y["df"] + X["pf"] + Y["pf"] - 80 * T - 40 * (X["L"] + Y["L"])
        out["C12 单" + q] = 60 * (X["量" + q] - X["df0"]) + X["chain"] - 1200 * (T + X["L"]); out["C12 双" + q] = 60 * (X["量" + q] + Y["量" + q] - X["df0"] - Y["df0"]) + X["chain"] + Y["chain"] + 1200 * turn - 1200 * (2 * T + X["L"] + Y["L"])
    return out
铁, 粉, 钢 = "精炼炉:蓝铁块", "粉碎机:蓝铁粉末", "精炼炉:钢块"
CASES = [(3, 3, "", {铁: 0}), (4, 3, "", {铁: 0}), (4, 4, "", {铁: 0}), (4, 4, "", {铁: 1}), (5, 4, "", {铁: 1}), (4, 5, "左", {"粉碎机:砂叶粉末": 1}), (5, 5, "", {"粉碎机:荞花粉末": 1}), (6, 4, "右", {铁: 1}), (7, 4, "", {铁: 1, 粉: 1}), (4, 7, "", {铁: 1, 粉: 1}), (8, 3, "", {铁: 1, 粉: 1}), (7, 5, "", {"研磨机:致密蓝铁粉末": 1}), (6, 6, "", {"种植机:砂叶": 1}), (7, 5, "", {"封装机:高容谷地电池": 1})]
NAMES = ["C11 一", "C11 二入", "C11 二出", "C11 三入", "C11 三出", "C12 单入", "C12 单出", "C12 双入", "C12 双出"]
def one(job):
    i, name, sec = job; W, H, wall, types = CASES[i]; z = 小格(W, H, 墙=wall, 型=types, 供="不管", 专带=False, 满载=False); need = sum(types.values())
    if need: z.m.add(z.台() == need)
    z.m.maximize(encode(z)[name]); s = cp.CpSolver(); s.parameters.max_time_in_seconds, s.parameters.num_workers = sec, 3; st = s.status_name(s.solve(z.m)); ok = st in ("OPTIMAL", "FEASIBLE"); r = z.记(s) if ok else None; chk = None
    if r: got = M.式(块(r)); key = {"C11 一": "C11 一", "C11 二": "C11 二", "C11 三": "C11 三", "C12 单": "C12 单轴", "C12 双": "C12 双轴"}[name[:5]]; chk = (len(自核(r)), round(got[key], 4))
    return i, name, st, s.objective_value if ok else None, chk, round(s.wall_time, 1), (r if ok and s.objective_value > 0 else None)
if __name__ == "__main__":
    import pickle; jobs = [(i, nm, float(sys.argv[2])) for i in range(len(CASES)) for nm in NAMES]; bad = []
    with get_context("fork").Pool(int(sys.argv[1])) as p:
        for i, nm, st, v, chk, t, r in p.imap(one, jobs): print(CASES[i][:3], CASES[i][3], nm, st, "最多超出", v, "自核错、独立余量", chk, t, "秒", flush=True); bad += [(i, nm, r)] if r else []
    print("超出的", len(bad)); pickle.dump(bad, open(H0 / "穷尽_超出.pkl", "wb"))
