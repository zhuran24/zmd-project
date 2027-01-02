"""真图窗上配随机价格场，逐个算 C18 余量。候选只考了 4 组设计好的场；定理说任意场都成立，所以这里每窗随机配几组。
口位两种：给准；只给整边（那就是把真图当合同问）。固定设施按它真实用的口收钱，比条文更严。混带、双向桥的窗单独计数。
用法 撞C18.py 进程 每图窗数 每窗几组场"""
import sys, random; from collections import Counter, defaultdict; from multiprocessing import get_context; from pathlib import Path; import numpy as np
B = Path(__file__).resolve().parents[2]; sys.path[:0] = [str(Path(__file__).parent), str(B / "00-Claude-检查方案与门禁")]; import 扫; from 核证书 import panel, knap, S, DX, OP, BIG
SZ = {3: (3, 3), 5: (5, 5)}
def field(g, W, H, n):
    """几种随机场：各货各向的斜坡、几个尖峰、纯噪声，叠起来；再把离开价压到不高过邻格进入价。"""
    U = np.zeros((W, H, 4, n), dtype=np.int64); V = U.copy(); X, Y = np.meshgrid(np.arange(W), np.arange(H), indexing="ij"); k = g.choice((0, 1, 2, 3))
    for i in range(n):
        if k != 3: a, b = g.randint(-4, 4), g.randint(-4, 4); base = a * X + b * Y; U[:, :, :, i] += base[:, :, None]; V[:, :, :, i] += base[:, :, None]
        for s in range(4): t = g.randint(0, 3); U[:, :, s, i] += t; V[:, :, s, i] -= g.choice((0, t))
        if k >= 1:
            for _ in range(3): x, y, z = g.randrange(W), g.randrange(H), g.randint(-9, 9); U[x, y, :, i] += z; V[x, y, :, i] += z
    if k >= 2: r = np.random.default_rng(g.randrange(10**9)); U += r.integers(-2, 3, U.shape); V += r.integers(-2, 3, V.shape)
    return U, V, k
def slack(k, g, wide):
    W, H = k.W, k.H; opens = [s for s in S if not k.墙[s]]; ok = np.ones((W, H), bool)
    for c in k.空地格: ok[c] = False
    for f in k.定:
        for x in range(f.x, f.x + f.w):
            for y in range(f.y, f.y + f.h):
                if k.内(x, y): ok[x, y] = False
    M = list(k.机); own = {(m.x + a, m.y + b): j for j, m in enumerate(M) for a in range(m.w) for b in range(m.h)}; fixc = {(x, y) for f in k.定 for x in range(f.x, f.x + f.w) for y in range(f.y, f.y + f.h)}; need = [dict(进=Counter(), 出=Counter()) for _ in M]; fixed = []; sup = Counter(); goods = set(); bound = []; must = set()
    for x, y, s, it, v, *_ in k.r["流"]:
        if v <= 0: continue
        if v != int(v): return None
        v = int(v); p = (x - k.x0, y - k.y0); q = (p[0] + DX[s][0], p[1] + DX[s][1]); i, o = k.内(*p), k.内(*q)
        if not (i or o): continue
        goods.add(it)
        if i != o: bound.append((s, "出", it, v, p) if i else (OP[s], "进", it, v, q))
        if i and p in own: need[own[p]]["出"][it] += v; sup[it] += v
        if o and q in own: need[own[q]]["进"][it] += v
        if i and p in fixc: fixed.append((p, s, "出", it, v)); sup[it] += v
        if o and q in fixc: fixed.append((q, OP[s], "进", it, v))
        if o and not i: sup[it] += v
    if not goods or any(f.类 == "协议储存箱" for f in k.定): return None
    goods = sorted(goods); n = len(goods); gi = {a: i for i, a in enumerate(goods)}; U, V, kind = field(g, W, H, n); pins = [(s, io, it, v, *((c[1], c[1]) if s in "左右" else (c[0], c[0]))) if not wide else (s, io, it, v, 0, (H if s in "左右" else W) - 1) for s, io, it, v, c in bound]
    at = defaultdict(list)
    for j, (s, io, it, v, a, b) in enumerate(pins):
        for z in range(a, b + 1): at[(*{"上": (z, 0), "下": (z, H - 1), "左": (0, z), "右": (W - 1, z)}[s], s, io, it)].append((j, v))
    for a, s in enumerate(S):
        b = (a + 2) % 4
        for x in range(W):
            for y in range(H):
                c = x + DX[s][0], y + DX[s][1]
                if k.内(*c) and ok[x, y] and ok[c]: V[x, y, a] = np.minimum(V[x, y, a], U[c][b])
    def price(c, s, io, it):
        q = c[0] + DX[s][0], c[1] + DX[s][1]; i = gi[it]; a, b = S.index(s), (S.index(s) + 2) % 4
        if k.内(*q): return int(U[q][b, i] if io == "出" else -V[q][b, i]) if ok[q] else BIG
        return int(V[c][a, i] if io == "出" else -U[c][a, i]) if s in opens and at.get((*c, s, io, it)) else BIG
    solid = {(*c, s, io) for c, s, io, *_ in fixed}; ext = 0
    for s, io, it, v, a, b in pins: cs = [{"上": (z, 0), "下": (z, H - 1), "左": (0, z), "右": (W - 1, z)}[s] for z in range(a, b + 1)]; ext += v * min(int(U[c][S.index(s), gi[it]] if io == "进" else -V[c][S.index(s), gi[it]]) for c in cs if ok[c] or (*c, s, io) in solid)
    Mg = np.array([min(20, sup[a]) if sup[a] else 20 for a in goods], dtype=np.int64); ax = {(a, b): knap(U[:, :, S.index(a)] - V[:, :, S.index(b)], Mg) for a, b in ("上下", "下上", "左右", "右左")}; one = np.maximum(knap(np.max([U[:, :, i] - V[:, :, j] for i in range(4) for j in range(4) if i != j], axis=0), Mg), np.maximum(ax["左", "右"], ax["右", "左"]) + np.maximum(ax["上", "下"], ax["下", "上"]))
    R = {0: np.zeros((W, H), dtype=np.int64), 1: one.copy(), 2: np.maximum(0, one - g.randint(0, 60)), 3: np.full((W, H), int(np.median(one)))}[g.randrange(4)]; R[~ok] = 0; fixpay = sum(v * price(c, s, io, it) for c, s, io, it, v in fixed); pay = 0; area = 0; done = {}
    for m, nd in zip(M, need):
        key = (min(m.w, m.h), max(m.w, m.h), *(tuple(sorted(nd[io].items())) for io in ("进", "出"))); area += m.w * m.h
        if key not in done:
            best = BIG
            for o in S:
                w, h = (key[0], key[0]) if key[0] == key[1] else (6, 4) if o in "上下" else (4, 6)
                for x in range(W - w + 1):
                    for y in range(H - h + 1):
                        if not ok[x:x + w, y:y + h].all(): continue
                        t = int(R[x:x + w, y:y + h].sum())
                        for s, io in ((OP[o], "进"), (o, "出")):
                            if not nd[io] or t >= BIG: continue
                            pts = [(x + i, y if s == "上" else y + h - 1) for i in range(w)] if s in "上下" else [(x if s == "左" else x + w - 1, y + i) for i in range(h)]; its = sorted(nd[io]); edge = not k.内(pts[0][0] + DX[s][0], pts[0][1] + DX[s][1])
                            if edge and any(sum({j: v for c in pts for j, v in at.get((*c, s, io, it), ())}.values()) < nd[io][it] for it in its): t = BIG; break
                            t += int(panel([np.array([[price(c, s, io, it) for c in pts]]) for it in its], [nd[io][it] for it in its])[0])
                        best = min(best, t)
            done[key] = best
        pay += done[key]
    act = defaultdict(set)
    for j, (s, io, it, v, c) in enumerate(bound): act[s, io].add(c if not wide else j)
    rows = [y for y in range(H) if ok[:, y].all()]; cols = [x for x in range(W) if ok[x].all()]; L = lambda ss, free: 0 if not set(ss) <= set(opens) else min(len(free), *(len(act[s, io]) for s in ss for io in "进出"))
    E = sum(sorted((int(np.minimum(ax["左", "右"], ax["右", "左"])[:, y].sum()) for y in rows), reverse=True)[:L("左右", rows)]) + sum(sorted((int(np.minimum(ax["上", "下"], ax["下", "上"])[x].sum()) for x in cols), reverse=True)[:L("上下", cols)])
    room = int(ok.sum()) - area; w = np.sort(np.maximum(0, one - R)[ok])[::-1]; lane = defaultdict(set)
    for x, y, s, it, v, *_ in k.r["流"]:
        if v > 0 and k.内(x - k.x0, y - k.y0): lane[x, y, s].add(it)
    two = any((x + DX[s][0], y + DX[s][1], OP[s]) in lane for x, y, s in lane); return int(w[:room].sum()) + E - (fixpay + ext + pay - int(R.sum())), any(len(v) > 1 for v in lane.values()), two, kind
def work(job):
    i, r, n, f = job; g = random.Random(i * 11 + 5); out = []
    for w in 扫.windows(r, n, g):
        k = 扫.块(r, w)
        if k.W * k.H > 260 or len(k.机) > 12: continue
        for _ in range(f):
            wide = g.random() < .5; v = slack(k, g, wide)
            if v: out.append((v[0], v[1], v[2], wide, r["src"], w))
    return out
if __name__ == "__main__":
    n, each, f = map(int, sys.argv[1:4]); P = 扫.load(); random.Random(9).shuffle(P); P.sort(key=lambda r: not r["src"].startswith("难") and "小格" not in r["src"]); T = Counter(); low = defaultdict(lambda: 10**12); bad = []
    with get_context("fork").Pool(n) as p:
        for o in p.imap_unordered(work, [(i, r, each, f) for i, r in enumerate(P[:int(sys.argv[4])])], chunksize=8):
            for s, mix, two, wide, *src in o: key = ("整边" if wide else "给准", "混带" if mix else "", "双向桥" if two else ""); T[key] += 1; low[key] = min(low[key], s); T["贴边 0"] += s == 0; bad += [(s, *src)] if s < 0 else []
    for k in sorted(T, key=str): print(k, T[k], "最小余量", low.get(k))
    print("违反", len(bad), sorted(bad, key=lambda t: t[0])[:4])
