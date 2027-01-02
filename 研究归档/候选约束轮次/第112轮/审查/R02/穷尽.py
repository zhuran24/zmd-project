"""小地上把 C01、C02 原样编进反例机（最大最小都用精确等式，不放松），求“左端减右端”的最大值。最大值 <= 0 且证到最优，就是这块地上没有反例。
用法 穷尽.py 核数 每题秒数"""
import sys; from itertools import product; from pathlib import Path
H0 = Path(__file__).resolve().parent; sys.path[:0] = [str(H0.parents[1] / "00-Claude-检查方案与门禁"), str(H0)]
from 小格 import *; import 独立式
AX = {"左": "X", "右": "X", "上": "Y", "下": "Y"}; BIG = 4000
def encode(z):
    m, W, H, G = z.m, z.W, z.H, z.goods; new = lambda lo=-BIG, hi=BIG: m.new_int_var(lo, hi, "")
    def top(xs): v = new(); m.add_max_equality(v, xs); return v
    def low(xs): v = new(); m.add_min_equality(v, xs); return v
    def pos(x): v = new(0); m.add_max_equality(v, [x, 0]); return v
    phi = {(s, io, g): z.过量(s, io, g) for s in S for io in "进出" for g in G}; P = {}
    for s in S:
        for io in "进出":
            lanes = []
            for c in z.cells:
                if not {"上": c[1] == 0, "下": c[1] == H - 1, "左": c[0] == 0, "右": c[0] == W - 1}[s]: continue
                key = (c, s) if io == "出" else ((c[0] + STEP[s][0], c[1] + STEP[s][1]), OPP[s]); on = [z.on[(*key, g)] for g in G if (*key, g) in z.on]
                if on: b = m.new_bool_var(""); m.add_max_equality(b, on); lanes.append(b)
            P[s, io] = sum(lanes)
    Sg, Dg, cap = {(a, g): 0 for a in "XY" for g in G}, {(a, g): 0 for a in "XY" for g in G}, {"X": 0, "Y": 0}
    for (b, name, kind, x, y, w, h, o), t in zip(z.place, z.load):
        need, make = RECIPE[name]; a = AX[o]; cap[a] = cap[a] + b * (h if a == "X" else w)
        for g, c in need.items(): Dg[a, g] = Dg[a, g] + c * t
        for g, c in make.items():
            if c == .2: k = m.new_int_var(0, 4, ""); m.add(5 * k == t); Sg[a, g] = Sg[a, g] + k
            else: Sg[a, g] = Sg[a, g] + c * t
    out = {}
    for a, (lo, hi, t1, t2, span, n) in {"X": ("左", "右", "上", "下", H, W), "Y": ("上", "下", "左", "右", W, H)}.items():
        L = low([P[lo, "进"], P[lo, "出"], P[hi, "进"], P[hi, "出"], span]); d, f = {}, {}
        for io, own in (("进", Dg), ("出", Sg)):
            d[io] = low([P[lo, io] + P[hi, io], cap[a], 2 * span]); f[io] = low([20 * d[io], sum(low([phi[lo, io, g] + phi[hi, io, g], own[a, g]]) for g in G)])
        direct = low([f["进"] + f["出"], 20 * (d["进"] + d["出"]), 40 * span]); made = {g: Sg["X", g] + Sg["Y", g] for g in G}
        def cross(far, near_len, far_len): return top([0] + [sum(pos(phi[far, "出", g] - phi[far, "进", g] - made[g] + a1 * phi[t1, "出", g] + a2 * phi[t2, "出", g] - b1 * phi[t1, "进", g] - b2 * phi[t2, "进", g]) for g in G) - 20 * ((a1 + a2) * near_len + (2 - b1 - b2) * far_len) for a1, a2, b1, b2 in product((0, 1), repeat=4)])
        psi = 0
        for c in range(1, n): go, back = cross(hi, c, n - c), cross(lo, n - c, c); psi = psi + top([go, back, go + back - 20 * L])
        into, away = (sum(own[a, g] + phi[lo, io, g] + phi[hi, io, g] for g in G) for own, io in ((Sg, "进"), (Dg, "出"))); out[a] = (direct, psi, L, into, away)
    up = lambda x: (lambda q: (m.add(20 * q >= x), m.add(20 * q <= x + 19), q)[2])(new(0))
    net = {g: phi["左", "进", g] + phi["右", "进", g] + Sg["X", g] - phi["左", "出", g] - phi["右", "出", g] - Dg["X", g] for g in G}; turn = up(sum(pos(v) for v in net.values())) + up(sum(pos(-v) for v in net.values()))
    T = z.运格; nb = T - sum(t["桥接器"] for t in z.tile.values() if "桥接器" in t); d, p, L, i, o = out["X"]; e = out["Y"]
    return {"C01": [i - d + p - 20 * (T + L), o - d + p - 20 * (T + L)], "拐弯": [20 * (turn - nb)], "C02": [i + e[3] - d - e[0] + p + e[1] + 20 * turn - 20 * (2 * T + L + e[2]), o + e[4] - d - e[0] + p + e[1] + 20 * turn - 20 * (2 * T + L + e[2])]}
CASES = [(3, 3, "", {"精炼炉:蓝铁块": 0}), (4, 3, "", {"精炼炉:蓝铁块": 0}), (3, 4, "", {"研磨机:致密蓝铁粉末": 0}), (4, 4, "", {"精炼炉:蓝铁块": 0}), (4, 4, "右下", {"研磨机:致密蓝铁粉末": 0}), (4, 4, "", {"精炼炉:蓝铁块": 1}), (5, 4, "", {"精炼炉:蓝铁块": 1}), (5, 4, "左", {"粉碎机:砂叶粉末": 1}), (4, 5, "", {"粉碎机:荞花粉末": 1}), (6, 4, "", {"精炼炉:蓝铁块": 1}), (5, 5, "", {"精炼炉:蓝铁块": 1}), (7, 4, "上", {"精炼炉:钢块": 2}), (7, 5, "", {"研磨机:致密蓝铁粉末": 1}), (6, 6, "", {"精炼炉:蓝铁块": 2}), (6, 6, "左下", {"种植机:砂叶": 1})]
if __name__ == "__main__":
    n, sec = int(sys.argv[1]), float(sys.argv[2])
    for W, H, wall, types in CASES:
        line = []
        for name in ("C01", "拐弯", "C02"):
            for j in range(2 if name != "拐弯" else 1):
                z = 小格(W, H, 墙=wall, 型=types, 供="不管", 专带=False, 满载=False); need = sum(types.values())
                if need: z.m.add(z.台() == need)
                over = encode(z)[name][j]; z.m.maximize(over); s = cp.CpSolver(); s.parameters.max_time_in_seconds, s.parameters.num_workers = sec, n; st = s.status_name(s.solve(z.m)); v = s.objective_value if st in ("OPTIMAL", "FEASIBLE") else None; r = z.记(s) if v is not None else None
                check = None
                if r: got = 独立式.式(块(r)); check = (len(自核(r)), round(min(v_ for k_, v_ in got.items() if k_.startswith(name[:2]) or name == "拐弯" and k_ == "C02 拐弯"), 3))
                line.append(f"{name}{'入出'[j]} {'证到最优' if st == 'OPTIMAL' else st} 最大超出 {v} 上界 {s.best_objective_bound:g} {check} {s.wall_time:.0f}s")
        print(W, H, wall or "无墙", types, "｜", " ｜ ".join(line), flush=True)
