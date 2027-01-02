"""只留占格和供电（带子、货全放开），求 C16 左边减右边最大能到多少。放开以后都不超过 0，正式规则下更不会超过。
每题随机取窗、墙、自供或借桩、一列、一段 [a,b]、一组机高；机器只放 U 里的，桩可放到窗外。求到最优才算数。
用法 几何反例.py 进程 题数 种子"""
import sys, random; from collections import defaultdict, Counter; from itertools import combinations; from multiprocessing import get_context; from pathlib import Path; from ortools.sat.python import cp_model as cp
sys.path.insert(0, str(Path(__file__).parent)); from 独立C16 import coef
SH = [(3, 3), (5, 5), (6, 4), (4, 6)]; SETS = [c for n in range(1, 5) for c in combinations((3, 4, 5, 6), n)]
def one(seed):
    r = random.Random(seed); W, H = r.randint(3, 20), r.randint(3, 30); own = r.random() < .35; wall = [r.random() < .5 for _ in range(4)]; L, R, T, D = wall
    lo, hi = (0 if own or L else -1), (W - 2 if own or R else W - 1); S = r.choice(SETS); x = r.randrange(W)
    opts = [(mx, my, w, h) for w, h in SH if h in S for mx in range(max(0, x - w + 1), min(x, W - w) + 1) for my in range(H - h + 1) if (own or L or mx >= 5) and (own or R or mx + w <= W - 5)]
    iv = lambda m: (max(lo, m[0] - 6), min(hi, m[0] + m[2] + 4))
    if {h for *_, h in opts} != set(S): return seed, None
    a = r.choice([iv(m)[0] for m in opts]); b = max(iv(m)[1] for m in opts) if r.random() < .5 else r.choice([iv(m)[1] for m in opts]); opts = [m for m in opts if a <= iv(m)[0] and iv(m)[1] <= b]
    if {h for *_, h in opts} != set(S): return seed, None
    P = [(px, py) for px in range(0 if own or L else -9, (W - 1 if own or R else W + 8)) for py in range(0 if own or T else -9, (H - 1 if own or D else H + 8))]
    m = cp.CpModel(); u = [m.new_bool_var("") for _ in opts]; p = {q: m.new_bool_var("") for q in P}; at = defaultdict(list)
    for v, (mx, my, w, h) in zip(u, opts):
        for i in range(w):
            for j in range(h): at[mx + i, my + j].append(v)
        m.add_bool_or([v.negated(), *(p[q] for q in P if q[0] - 5 < mx + w and mx < q[0] + 7 and q[1] - 5 < my + h and my < q[1] + 7)])
    for (px, py), v in p.items():
        for i in (0, 1):
            for j in (0, 1): at[px + i, py + j].append(v)
    for vs in at.values(): m.add_at_most_one(vs)
    for h in S: m.add_bool_or([v for v, o in zip(u, opts) if o[3] == h])
    up, dn = int(not own and not T), int(not own and not D); K = sum(v for q, v in p.items() if a <= q[0] <= b and 0 <= q[1] <= H - 2); on = [q for q in P if a <= q[0] <= b and q[0] in (x, x - 1)]
    I = sum(p[q] for q in on if 0 <= q[1] <= H - 2); J = sum(p[q] for q in on if up and q[1] == -1 or dn and q[1] == H - 1); c = coef(S); out = []
    for left, k, i, e, j in ((sum(u), c[0], c[2], c[4], c[6]), (sum(v * o[3] for v, o in zip(u, opts)), c[1], c[3], c[5], c[7])):
        m.maximize(left + i * I + j * J - k * K - e * (up + dn)); s = cp.CpSolver(); s.parameters.num_workers, s.parameters.max_time_in_seconds = 1, 60; st = s.solve(m)
        out.append((s.status_name(st), round(s.objective_value) if st in (cp.OPTIMAL, cp.FEASIBLE) else None, round(s.best_objective_bound) if st in (cp.OPTIMAL, cp.FEASIBLE) else None))
    return seed, out, (W, H, own, wall, x, a, b, S)
if __name__ == "__main__":
    n, N, s0 = map(int, sys.argv[1:4]); st = Counter(); top = [Counter(), Counter()]; bad = []; by = defaultdict(lambda: [-99, -99]); skip = 0
    with get_context("fork").Pool(n) as pool:
        for got in pool.imap_unordered(one, range(s0, s0 + N), chunksize=8):
            if got[1] is None: skip += 1; continue
            for i, (name, v, ub) in enumerate(got[1]):
                st[name] += 1; top[i][v] += 1
                if v is not None: by[got[2][7]][i] = max(by[got[2][7]][i], v)
                if v is not None and v > 0: bad.append(got)
    print("题", N - skip, "不适用", skip, "状态", dict(st)); print("超出 > 0：", len(bad), bad[:3])
    for i, nm in enumerate(("台", "高")): print(nm, "取等的题", top[i][0], "最大值分布", sorted(((k, v) for k, v in top[i].items() if k is not None), reverse=True)[:6])
    print("每组机高的最大值（0 就是取得到等号）", {k: tuple(v) for k, v in sorted(by.items())})
