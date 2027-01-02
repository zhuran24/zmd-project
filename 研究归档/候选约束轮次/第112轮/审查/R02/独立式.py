"""C01、C02 照条文第 2 节另写一遍，没看候选脚本的算法。单位 1/20 件。式(k) 给 扫.py 用。"""
from collections import defaultdict
from itertools import product
from math import ceil
AX = {"左": "X", "右": "X", "上": "Y", "下": "Y"}; OPPO = {"左": "右", "右": "左", "上": "下", "下": "上"}
def side_sum(d, s, io): return {g: v for (a, b, g), v in d.items() if (a, b) == (s, io)}
def measure(k):
    W, H = k.W, k.H; phi, edges = defaultdict(int), set(); S, D, wallL, wallB = (defaultdict(int) for _ in range(4)); cell = {}
    for f in k.定:
        for a in range(f.w):
            for b in range(f.h): cell[f.x + a, f.y + b] = f
    def rig_out(x, y, s, g, v):
        S[AX[s], g] += v; f = cell.get((x, y))
        if f and f.类 == "仓库取货口":
            if f.w == 1 and f.x == 0 and s == "右": wallL[g] += v
            if f.h == 1 and f.y == H - 1 and s == "上": wallB[g] += v
    for t in k.过:
        if not t.速: continue
        phi[t.边, t.向, t.货] += t.速; edges.add((t.边, t.向, t.格))
        if t.里 in ("机", "定"):
            x, y = {"左": (0, t.格), "右": (W - 1, t.格), "上": (t.格, 0), "下": (t.格, H - 1)}[t.边]
            if t.向 == "出": rig_out(x, y, t.边, t.货, t.速)
            else: D[AX[t.边], t.货] += t.速
    for t in k.流:
        if not t.速: continue
        if t.起 in ("机", "定"): rig_out(t.x, t.y, t.向, t.货, t.速)
        if t.止 in ("机", "定"): D[AX[t.向], t.货] += t.速
    P = defaultdict(int)
    for s, io, _ in edges: P[s, io] += 1
    cap = defaultdict(int)
    for m in k.机:
        a = AX[m.出边]; n = m.h if a == "X" else m.w; cap[a, "出"] += n; cap[a, "进"] += n
    for f in k.定:  # 箱、核心只知道占地，不知道朝向：两轴都按最多算，只会把直顶上界算大，式子更松
        for a in "XY":
            if f.类 == "协议储存箱": cap[a, "出"] += 3; cap[a, "进"] += 3
            if f.类 == "协议核心": cap[a, "出"] += 6; cap[a, "进"] += 14
        if f.类 == "仓库取货口": cap["X", "出"] += f.w == 1 and W == 1; cap["Y", "出"] += f.h == 1 and H == 1
    goods = sorted({g for _, _, g in phi} | {g for _, g in S} | {g for _, g in D}); n_b = sum(v[1] != "桥接器" for v in k.运.values())
    return dict(W=W, H=H, T=len(k.运), n=n_b, phi=phi, P=P, S=S, D=D, wallL=wallL, wallB=wallB, cap=cap, goods=goods)
def axis(q, a):
    """一条轴上的 (直顶上界, 切线和, 贯通上界, 进入向左端头两项, 离开向左端头两项)。"""
    lo, hi, t1, t2, span, n = ("左", "右", "上", "下", q["H"], q["W"]) if a == "X" else ("上", "下", "左", "右", q["W"], q["H"]); phi, P, S, D, G = q["phi"], q["P"], q["S"], q["D"], q["goods"]
    L = min(P[lo, "进"], P[lo, "出"], P[hi, "进"], P[hi, "出"], span); d, f = {}, {}
    for io, own in (("进", D), ("出", S)):
        d[io] = min(P[lo, io] + P[hi, io], q["cap"][a, io], 2 * span); f[io] = min(20 * d[io], sum(min(phi[lo, io, g] + phi[hi, io, g], own[a, g]) for g in G))
    direct = min(f["进"] + f["出"], 20 * min(d["进"] + d["出"], 2 * span)); made = {g: S["X", g] + S["Y", g] for g in G}
    def cross(far, near_len, far_len, ded):
        """往 far 那边过这条切线至少多少。near_len 是来的那半边的宽，far_len 是 far 那半边的宽。"""
        best = 0
        for a1, a2, b1, b2 in product((0, 1), repeat=4):
            v = -20 * ((a1 + a2) * near_len + (2 - b1 - b2) * far_len)
            for g in G: v += max(0, phi[far, "出", g] - phi[far, "进", g] - ded[g] + a1 * phi[t1, "出", g] + a2 * phi[t2, "出", g] - b1 * phi[t1, "进", g] - b2 * phi[t2, "进", g])
            best = max(best, v)
        return best
    psi = 0
    for c in range(1, n):
        # X 轴：取货口在左墙，往右的切线 c>=2 时可少扣它。Y 轴：取货口在底墙，往上的切线 r<=H-2 时可少扣它
        right = made if a == "Y" or c == 1 else {g: made[g] - q["wallL"][g] for g in G}; left = made if a == "X" or c == n - 1 else {g: made[g] - q["wallB"][g] for g in G}
        go, back = cross(hi, c, n - c, right), cross(lo, n - c, c, left); psi += max(go, back, go + back - 20 * L)
    into = sum(S[a, g] + phi[lo, "进", g] + phi[hi, "进", g] for g in G); away = sum(D[a, g] + phi[lo, "出", g] + phi[hi, "出", g] for g in G); return direct, psi, L, into, away
def 式(k):
    q = measure(k); x, y = axis(q, "X"), axis(q, "Y"); T = q["T"]; phi, S, D = q["phi"], q["S"], q["D"]
    net = {g: phi["左", "进", g] + phi["右", "进", g] + S["X", g] - phi["左", "出", g] - phi["右", "出", g] - D["X", g] for g in q["goods"]}; turn = ceil(sum(v for v in net.values() if v > 0) / 20) + ceil(sum(-v for v in net.values() if v < 0) / 20)
    one = min((20 * (T + L) - max(i, o) + d - p) / 20 for d, p, L, i, o in (x, y)); both = (20 * (2 * T + x[2] + y[2]) - max(x[3] + y[3], x[4] + y[4]) + x[0] + y[0] - x[1] - y[1] - 20 * turn) / 20
    return {"C01": one, "C02 拐弯": q["n"] - turn, "C02 联立": both}
