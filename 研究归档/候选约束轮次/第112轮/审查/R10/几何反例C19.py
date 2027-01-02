"""只留占格和“口前要留够格”，货和带子的走法全放开，求 C19 各式最多能超出多少。放开后都不超过 0，正式规则下就更不会。
机器两面各要 t 格（1 到面宽），口前格要么是窗里没被占的格，要么面正贴开放窗边。随机障碍、箱子、墙。求到最优才算。
用法 几何反例C19.py 进程 题数 种子"""
import sys, random; from collections import defaultdict, Counter; from multiprocessing import get_context; from ortools.sat.python import cp_model as cp; from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent)); from 独立C19 import segs
SH = [(3, 3), (5, 5), (6, 4), (4, 6)]
def one(seed):
    g = random.Random(seed); low = g.random() < .5; W, H = g.randint(3, 16), g.randint(2, 6) if low else g.randint(2, 11); wall = {s: g.random() < .35 for s in "上下左右"}; r = (H - 1) // 2 if low else g.randrange(H - 1); fix = set()
    for _ in range(g.choice((0, 0, 1, 2, 3))):
        a, b = g.choice(((1, 1), (2, 2), (3, 1), (1, 3), (4, 2), (1, 2))); x, y = g.randrange(W), g.randrange(H); fix |= {(i, j) for i in range(x, min(W, x + a)) for j in range(y, min(H, y + b))}
    m = cp.CpModel(); at = defaultdict(list); M = []; free = lambda c: 1 - sum(at[c])
    for w, h in SH:
        for x in range(W - w + 1):
            for y in range(H - h + 1):
                cells = [(x + i, y + j) for i in range(w) for j in range(h)]
                if fix & set(cells): continue
                for up in ((True, False) if (w, h) in ((3, 3), (5, 5)) else ((w == 6,))):
                    face = w if up else h; t = (g.randint(1, face), g.randint(1, face)) if g.random() < .4 else (1, 1); v = m.new_bool_var(""); M.append((v, x, y, w, h, up, t)); [at[c].append(v) for c in cells]
    B = []
    for x in range(W - 2):
        for y in range(H - 2):
            cells = [(x + i, y + j) for i in range(3) for j in range(3)]
            if not fix & set(cells): v = m.new_bool_var(""); B.append((v, x, y)); [at[c].append(v) for c in cells]
    m.add(sum(v for v, *_ in B) <= g.choice((0, 0, 1, 3)))
    for c, vs in at.items(): m.add_at_most_one(vs)
    P = []
    for v, x, y, w, h, up, t in M:
        for s, need in zip(("上", "下") if up else ("左", "右"), t):
            edge = {"上": y == 0, "下": y + h == H, "左": x == 0, "右": x + w == W}[s]
            if edge:
                if wall[s]: m.add(v == 0)
                elif s in "上下": P.append(v)
                continue
            front = [(x + i, y - 1 if s == "上" else y + h) for i in range(w)] if up else [(x - 1 if s == "左" else x + w, y + i) for i in range(h)]; front = [c for c in front if c not in fix]; m.add(sum(1 - sum(at[c]) for c in front) >= need).only_enforce_if(v) if front else m.add(v == 0)
    k, D0 = 0, []
    for q in (r, r + 1): a, big = segs({x for x, y in fix if y == q}, W); k += a; D0 += big
    Hh, Vw, Vt, D, Dn, c18, c12 = [], [], [], list(D0), len(D0), [], []
    for v, x, y, w, h, up, t in M:
        on = [y <= q < y + h for q in (r, r + 1)]; kind = min(w, h); c18.append(v * {3: 18, 5: 44, 4: 34}[kind]); c12.append(v * {3: 12, 5: 24, 4: 18}[kind])
        if all(on): D.append(2 * w * v); Dn = Dn + 2 * v
        elif any(on):
            if up: Vw.append(w * v); Vt.append((t[1] if on[0] else t[0]) * v)
            elif (w, h) == (3, 3): Hh.append(v)
            else: D.append(w * v); Dn = Dn + v
    for v, x, y in B:
        n = sum(y <= q < y + 3 for q in (r, r + 1)); D.append(3 * n * v); Dn = Dn + n * v
    G = 2 * W - 3 * sum(Hh) - sum(Vw) - sum(D) - k; nb = sum(v for v, *_ in B); goals = {"a1": 3 * sum(Hh) + 4 * sum(Vt) - sum(Vw) - 3 * (G + Dn + 2), "a2": sum(Vt) - G, "b": 18 * sum(Hh) + 4 * sum(Vw) + 6 * sum(Vt) + 5 * sum(D) - 3 * Dn + 5 * k - 10 * W - 6}
    if low: goals["c"] = sum(c18) + 12 * nb + 5 * k - 10 * W - 6; goals["d"] = sum(c12) + 6 * nb + 3 * k - 6 * W - 6 - 2 * sum(P)
    out = {}
    for n, e in goals.items():
        m.maximize(e); s = cp.CpSolver(); s.parameters.num_workers, s.parameters.max_time_in_seconds = 1, 40; st = s.solve(m); out[n] = (s.status_name(st), round(s.objective_value) if st in (cp.OPTIMAL, cp.FEASIBLE) else None)
    return seed, (W, H, r, sorted(fix), wall), out
if __name__ == "__main__":
    n, N, s0 = map(int, sys.argv[1:4]); st = defaultdict(Counter); top = defaultdict(lambda: -999); eq = Counter(); bad = []
    with get_context("fork").Pool(n) as p:
        for seed, info, out in p.imap_unordered(one, range(s0, s0 + N), chunksize=4):
            for k, (name, v) in out.items():
                st[k][name] += 1
                if v is not None: top[k] = max(top[k], v); eq[k] += v == 0; bad += [(seed, k, v, info)] if v > 0 else []
    for k in sorted(st): print(k, dict(st[k]), "最多超出", top[k], "正好取等的题", eq[k])
    print("超出", len(bad), bad[:3])
