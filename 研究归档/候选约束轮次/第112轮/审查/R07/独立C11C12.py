"""C11、C12 照条文第 2 节另写一遍，只用自己以前写的 R02/独立式.measure 取数。流量单位 1/20 件；C12 的权重用 12 分之几，合起来 240 份一件。式(k) 给 扫.py 用。
C12 的证明说对任意 0～1 的权重都成立，所以除了条文那 71 组，另加若干组随机权重（按窗定种子），记作 C12 随机。"""
import sys, random; from collections import defaultdict; from itertools import product; from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "R02")); from 独立式 import measure, AX
up = lambda v: -(-v // 20) if v > 0 else 0
def more(k):
    q = measure(k); W, H = k.W, k.H; q["边货"] = defaultdict(set); q["口"] = []; outs, ins = defaultdict(set), defaultdict(set); own, rig = {}, []
    for m in k.机: rig.append(dict(w=m.w, h=m.h, a=AX[m.出边], S=defaultdict(int), D=defaultdict(int), 类="机", x=m.x, y=m.y)); [own.__setitem__((m.x + i, m.y + j), rig[-1]) for i in range(m.w) for j in range(m.h)]
    for f in k.定: rig.append(dict(w=f.w, h=f.h, a=None, S=defaultdict(int), D=defaultdict(int), 类=f.类, x=f.x, y=f.y)); [own.__setitem__((f.x + i, f.y + j), rig[-1]) for i in range(f.w) for j in range(f.h)]
    step = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}
    def put(cell, s, g, v, io):
        r = own[cell]; r["S" if io == "出" else "D"][g] += v; (outs if io == "出" else ins)[AX[s]].add((cell, s)); r.setdefault("轴", set()).add(AX[s])
    for t in k.过:
        if not t.速: continue
        q["边货"][t.边, t.向, t.格].add(t.货); q["口"].append((t.边, t.向, t.货, t.速, t.格))
        if t.里 in ("机", "定"): put({"左": (0, t.格), "右": (W - 1, t.格), "上": (t.格, 0), "下": (t.格, H - 1)}[t.边], t.边, t.货, t.速, t.向)
    opp = {"左": "右", "右": "左", "上": "下", "下": "上"}
    for t in k.流:
        if not t.速: continue
        if t.起 in ("机", "定"): put((t.x, t.y), t.向, t.货, t.速, "出")
        if t.止 in ("机", "定"): dx, dy = step[t.向]; put((t.x + dx, t.y + dy), opp[t.向], t.货, t.速, "进")
    q.update(outs={a: len(outs[a]) for a in "XY"}, ins={a: len(ins[a]) for a in "XY"}, rig=rig); return q
AXIS = {"X": ("左", "右", "上", "下"), "Y": ("上", "下", "左", "右")}
def c11(q):
    P, phi, S, D, G, T = q["P"], q["phi"], q["S"], q["D"], q["goods"], q["T"]; R = {}
    for a in "XY":
        lo, hi, t1, t2 = AXIS[a]; n, span = (q["W"], q["H"]) if a == "X" else (q["H"], q["W"]); L = min(P[lo, "进"], P[lo, "出"], P[hi, "进"], P[hi, "出"], span); d, f = {}, {}
        for io, own, cnt in (("进", D, q["ins"][a]), ("出", S, q["outs"][a])):
            fit = sum(all(own[a, g] > 0 for g in gs) for (s, i, _), gs in q["边货"].items() if s in (lo, hi) and i == io); d[io] = min(fit, cnt, q["cap"][a, io], 2 * span); f[io] = min(20 * d[io], sum(min(phi[lo, io, g] + phi[hi, io, g], own[a, g]) for g in G))
        dc = min(d["进"] + d["出"], 2 * span); df = min(f["进"] + f["出"], 20 * dc); made = {g: S["X", g] + S["Y", g] for g in G}
        def cross(far, c, ded, flip):
            """过第 c 条线、往 far 那半边去的运输带至少多少。flip：far 是坐标小的那头。"""
            best = 0; near, rest = (n - c, c) if flip else (c, n - c); side = {(s, io): defaultdict(int) for s in (t1, t2) for io in "进出"}
            for s, io, g, v, p in q["口"]:
                if s in (t1, t2) and (p < c if flip else p >= c): side[s, io][g] += v
            for b1, b2 in product((0, 1), repeat=2): best = max(best, -20 * rest * (2 - b1 - b2) + sum(max(0, phi[far, "出", g] - phi[far, "进", g] - ded[g] + side[t1, "出"][g] + side[t2, "出"][g] - b1 * side[t1, "进"][g] - b2 * side[t2, "进"][g]) for g in G))
            return best
        pf = pc = 0
        for c in range(1, n):
            go = cross(hi, c, made if a == "Y" or c == 1 else {g: made[g] - q["wallL"][g] for g in G}, False); back = cross(lo, c, made if a == "X" or c == n - 1 else {g: made[g] - q["wallB"][g] for g in G}, True)
            pf += max(go, back, go + back - 20 * L); pc += max(up(go), up(back), up(go) + up(back) - L)
        pi, po = P[lo, "进"] + P[hi, "进"], P[lo, "出"] + P[hi, "出"]; fi, fo = (sum(phi[lo, io, g] + phi[hi, io, g] for g in G) for io in "进出"); so, si = sum(S[a, g] for g in G), sum(D[a, g] for g in G)
        R[a] = dict(L=L, dc=dc, df=df, pc=pc, pf=pf, 度入=q["outs"][a] + pi, 度出=q["ins"][a] + po, 量入=so + fi, 量出=si + fo)
    X, Y = R["X"], R["Y"]; L = X["L"] + Y["L"]; one = [(2 * T + 2 * r["L"] - r["度入"] - r["度出"] + 2 * r["dc"] - 2 * r["pc"]) / 2 for r in (X, Y)]; base = -X["dc"] - Y["dc"] + X["pc"] + Y["pc"]; bf = -X["df"] - Y["df"] + X["pf"] + Y["pf"]
    two = [(3 * T + min(X["L"], Y["L"]) - X[z] - Y[z] - base) / 3 for z in ("度入", "度出")]; mix = [(20 * (4 * T + 2 * L) - 20 * (X["度" + z] + Y["度" + z] + base) - X["量" + z] - Y["量" + z] - bf) / 80 for z in "入出"]
    return {"C11 一": min(one), "C11 二": min(two), "C11 三": min(mix)}
IRON = "蓝铁矿 蓝铁块 蓝铁粉末 致密蓝铁粉末 钢块 钢制零件 钢质瓶".split(); STONE = "源矿 源石粉末 致密源石粉末".split(); DONE = "高容谷地电池 精选荞愈胶囊".split()
qiao = lambda p: {"荞花种子": 6, "荞花": 12, "荞花粉末": p, "细磨荞花粉末": 12}; sha = lambda p: {"砂叶种子": 6, "砂叶": 12, "砂叶粉末": p}; full = lambda gs: dict.fromkeys(gs, 12)
WAYS = [{**a, **b, **c, **d, **e} for a in ({}, full(IRON)) for b in ({}, full(STONE)) for c in ({}, qiao(6), qiao(12)) for d in ({}, sha(4), sha(12)) for e in ({}, full(DONE))][1:]
def c12(q, ways):
    P, phi, S, D, G, T, W, H = (q[z] for z in ("P", "phi", "S", "D", "goods", "T", "W", "H")); R = {}
    for a in "XY":
        lo, hi, t1, t2 = AXIS[a]; n, span = (W, H) if a == "X" else (H, W); L = min(P[lo, "进"], P[lo, "出"], P[hi, "进"], P[hi, "出"], span); d, f = {}, {}
        for io, own in (("进", D), ("出", S)): d[io] = min(P[lo, io] + P[hi, io], q["cap"][a, io], 2 * span); f[io] = min(20 * d[io], sum(min(phi[lo, io, g] + phi[hi, io, g], own[a, g]) for g in G))
        direct = min(f["进"] + f["出"], 20 * min(d["进"] + d["出"], 2 * span)); go = back = 0
        for w in ways:
            if n < 2: break
            wt = lambda s, io: sum(w.get(g, 0) * phi[s, io, g] for g in G); jg = jb = 0
            for r in q["rig"]:
                o, i = (sum(w.get(g, 0) * v for g, v in r[z].items()) for z in "SD")
                if not o: continue
                if r["类"] == "仓库取货口":
                    left, bottom = r["w"] == 1 and r["x"] == 0, r["h"] == 1 and r["y"] == H - 1
                    jg += o * (1 if a == "X" and left else n - 1); jb += o * (1 if a == "Y" and bottom else n - 1); continue
                if r["类"] == "协议核心": jg += o * (n - 1); jb += o * (n - 1); continue
                size = r["w"] if a == "X" else r["h"]; same = r["a"] == a if r["a"] else r["轴"] != {"Y" if a == "X" else "X"}; j = min(o, i) * min(n - 1, size + 1 if same else size - 1) + max(0, o - i) * (n - 1); jg += j; jb += j
            far = lambda io: sum(w.get(g, 0) * v * p for s, z, g, v, p in q["口"] if s in (t1, t2) and z == io); near = lambda io: sum(w.get(g, 0) * v * (n - 1 - p) for s, z, g, v, p in q["口"] if s in (t1, t2) and z == io)
            go = max(go, (n - 1) * (wt(hi, "出") - wt(hi, "进")) + far("出") - far("进") - jg); back = max(back, (n - 1) * (wt(lo, "出") - wt(lo, "进")) + near("出") - near("进") - jb)
        psi = max(go, back, go + back - 240 * (n - 1) * L); R[a] = (L, direct, psi, sum(S[a, g] + phi[lo, "进", g] + phi[hi, "进", g] for g in G), sum(D[a, g] + phi[lo, "出", g] + phi[hi, "出", g] for g in G))
    X, Y = R["X"], R["Y"]; net = {g: phi["左", "进", g] + phi["右", "进", g] + S["X", g] - phi["左", "出", g] - phi["右", "出", g] - D["X", g] for g in G}; turn = up(sum(v for v in net.values() if v > 0)) + up(sum(-v for v in net.values() if v < 0))
    one = min((240 * (T + L) - 12 * max(0, i - d, o - d) - p) / 240 for L, d, p, i, o in (X, Y)); both = (240 * (2 * T + X[0] + Y[0] - turn) - 12 * max(0, X[3] + Y[3] - X[1] - Y[1], X[4] + Y[4] - X[1] - Y[1]) - X[2] - Y[2]) / 480; return one, both
def rand_ways(k, n=6):
    g = random.Random(repr((k.源, k.窗))); goods = [*IRON, *STONE, *DONE, *qiao(6), *sha(4)]; return [{x: g.choice((0, 12, 12, g.randint(0, 12))) for x in goods} for _ in range(n)]
def 式(k):
    q = more(k); a, b = c12(q, WAYS); c, d = c12(q, rand_ways(k)); return {**c11(q), "C12 单轴": a, "C12 双轴": b, "C12 随机单轴": c, "C12 随机双轴": d}
