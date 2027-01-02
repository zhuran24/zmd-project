"""照 C15 条文另写一份核心，能慢就慢：可达集直接列出来，叠放次序全列。参数和候选脚本的 eval_c15_both_axes 一样，便于逐个比。
limit=True 照条文只问“组合不超过 24 种，或最上、最下一台”；False 每一台都问（定理本来就对每一台成立）。"""
from collections import defaultdict, Counter; from itertools import product
OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}; up20 = lambda v: 0 if v <= 0 else -(-v // 20)
def flip(W, H, wall, res, pins, units, boxes, mand, opt, quota):
    a = {"左": "下", "下": "左", "右": "上", "上": "右"}; span = lambda s: H if s in "左右" else W
    return H, W, {a[s]: v for s, v in wall.items()}, {(H - 1 - y, W - 1 - x) for x, y in res}, [(a[s], io, g, v, span(s) - 1 - hi, span(s) - 1 - lo, c) for s, io, g, v, lo, hi, c in pins], units, boxes, [(a[s], span(s) - 3 - st, o, r) for s, st, o, r in mand], [], quota
def one(W, H, wall, res, pins, units, boxes, mand, opt, quota, limit, flipped_opt=()):
    if not units or H < 2: return None
    F = [(x, y) for x in range(W) for y in range(H) if (x, y) not in res]
    if not F: return -1
    x0, x1, y0, y1 = min(c[0] for c in F), max(c[0] for c in F), min(c[1] for c in F), max(c[1] for c in F); Wf, Hf = x1 - x0 + 1, y1 - y0 + 1
    if Wf > 9: return None
    body, front, ports = set(), set(), []
    for s, st, ore, rate in mand:
        if s == "左":
            body |= {(0, st + i) for i in range(3)}
            if rate > 0: ports.append((st + 1, ore, rate)); front |= {(1, st + 1)} if W >= 2 else set()
        else:
            body |= {(st + i, H - 1) for i in range(3)}
            if rate > 0 and H >= 2: front.add((st + 1, H - 2))
    lw = {st + i for s, st, *_ in mand if s == "左" for i in (0, 1)}; avail = [sum((x, r) not in res and (x, r + 1) not in res and not (x == 0 and r in lw) for x in range(W)) for r in range(H - 1)]
    phi = Counter()
    for s, io, g, v, *_ in pins: phi[s, io, g] += v
    T = Counter((w, h, tuple(sorted(n.items())), tuple(sorted(m.items()))) for _, w, h, n, m in units); goods = {g for _, _, g in phi} | {g for t in T for side in t[2:] for g, _ in side} | {"源矿", "蓝铁矿"}
    clear = sum(all((x, y) not in res and (x, y) not in body for y in range(H)) for x in range(W)); dn = {g for g in goods if phi["上", "进", g] > 0 and phi["下", "出", g] > 0}; un = {g for g in goods if phi["下", "进", g] > 0 and phi["上", "出", g] > 0}
    num = lambda s, io, G: len({c for a, b, g, v, lo, hi, c in pins if a == s and b == io and g in G}); two = 0 if wall.get("上") or wall.get("下") or not dn or not un else min(num("上", "进", dn), num("下", "出", dn), num("下", "进", un), num("上", "出", un))
    hard, wallish = res | body | front, res | body; Y = {}
    for t in T:
        w0, h0, need, make = t
        for o in "上下左右":
            w, h = (w0, h0) if o in "上下" else (h0, w0); ok = []
            for y in range(y0, y1 - h + 2):
                for x in range(x0, x1 - w + 2):
                    if any((x + i, y + j) in hard for i in range(w) for j in range(h)): continue
                    fine = True
                    for s, io, want in ((OPP[o], "进", dict(need)), (o, "出", dict(make))):
                        k = up20(sum(want.values()))
                        if not k: continue
                        edge = {"上": y == 0, "下": y + h == H, "左": x == 0, "右": x + w == W}[s]; a, b = (x, x + w - 1) if s in "上下" else (y, y + h - 1)
                        if edge: fine &= not wall.get(s) and all(phi[s, io, g] >= v for g, v in want.items()) and len({c for s2, io2, g, v, lo, hi, c in pins if s2 == s and io2 == io and want.get(g, 0) > 0 and lo <= b and hi >= a}) >= k
                        else: near = [(i, y - 1 if s == "上" else y + h) for i in range(a, b + 1)] if s in "上下" else [(x - 1 if s == "左" else x + w, j) for j in range(a, b + 1)]; fine &= sum(c not in wallish for c in near) >= k
                    if fine: ok.append(y); break
            Y[t, o] = ok
        if not any(Y[t, o] for o in "上下左右"): return -1
    dim = lambda t, o: (t[0], t[1]) if o in "上下" else (t[1], t[0]); wm = {t: min(dim(t, o)[0] for o in "上下左右" if Y[t, o]) for t in T}; hm = {t: min(dim(t, o)[1] for o in "上下左右" if Y[t, o]) for t in T}; net = {t: {g: dict(t[3]).get(g, 0) - dict(t[2]).get(g, 0) for g in goods} for t in T}
    def margin(r, t, o, d, top, extra):
        w, h = dim(t, o); left = avail[r] - w
        if left < 0: return left
        need, make = dict(t[2]), dict(t[3]); rem = h - d; zero, D, Un, bi = 0, 0, 0, []
        for g in goods:
            lo = hi = phi["上", "进", g] - phi["上", "出", g] + sum(c * net[q][g] for q, c in top.items())
            for q, c in extra.items():
                a, b = min(0, net[q][g]), max(0, net[q][g])
                if w + wm[q] <= avail[r]: a, b = min(a, -dict(q[2]).get(g, 0)), max(b, dict(q[3]).get(g, 0))
                lo += c * a; hi += c * b
            if g in ("源矿", "蓝铁矿"):
                for y, ore, v in ports:
                    if y <= r and ore == g: lo += v; hi += v
                    elif y <= r and ore not in ("源矿", "蓝铁矿") and (not quota or quota.get(g, 0) > 0): hi += v
                n = sum(st + 1 <= r for st in opt)
                if n: hi += min(20 * n, 20 * quota.get(g, 0) if quota is not None else 20 * n)
            a, b = need.get(g, 0), make.get(g, 0)
            if o == "上": lo += b; hi += b
            elif o == "下": lo -= a; hi -= a
            else: lo += max(0, b - 20 * rem) - min(a, 20 * d); hi += min(b, 20 * d) - max(0, a - 20 * rem)
            loose = [0]
            for s, io, g2, v, p, q, _ in pins:
                if g2 != g or s not in "左右": continue
                z = v if io == "进" else -v
                if q <= r: lo += z; hi += z
                elif p <= r: loose = list({a + b for a in loose for b in (0, z)})
            if any(lo + z <= 0 <= hi + z for z in loose): continue
            pos = [lo + z for z in loose if lo + z > 0]; neg = [-(hi + z) for z in loose if hi + z < 0]
            if pos and neg: bi.append((min(pos), min(neg)))
            elif pos: D += min(pos)
            else: Un += min(neg)
        L = min(two, clear, left); best = 10**9; states = {(D, Un)}
        for a, b in bi: states = {z for p, q in states for z in ((p + a, q), (p, q + b))}
        for p, q in states: a, b = up20(p - 60 * boxes), up20(q - 60 * boxes); best = min(best, max(a, b, a + b - L))
        return left - best
    def best(t, top, extra, lo, hi):
        out = -10**9
        for o in "上下左右":
            h = dim(t, o)[1]
            for y in Y[t, o]:
                if lo <= y <= hi - h: out = max(out, min(margin(y + d - 1, t, o, d, top, extra) for d in {1, h // 2, h - 1}))
        return out
    stack = [t for t in T if wm[t] >= Wf // 2 + 1]; rest = {t: T[t] for t in T if t not in stack}; res_ = []
    if stack:
        if sum(T[t] * hm[t] for t in stack) > Hf: return -1
        m = sum(T[t] for t in stack)
        for j in range(1, m + 1):
            combos = [(t, dict(zip(stack, c))) for t in stack for c in product(*(range(T[q] - (q == t) + 1) for q in stack)) if sum(c) == j - 1]
            if limit and len(combos) > 24 and j not in (1, m): continue
            v = max(best(t, top, rest, y0 + sum(c * hm[q] for q, c in top.items()), y1 + 1 - sum((T[q] - (q == t) - top[q]) * hm[q] for q in stack)) for t, top in combos); res_.append(-1 if v == -10**9 else v)
    else:
        for t in T:
            if W - min(t[0], t[1]) <= 4: v = best(t, {}, {q: T[q] - (q == t) for q in T}, 0, H); res_.append(-1 if v == -10**9 else v)
    return min(res_) if res_ else None
def both(*a, limit=True):
    v = [one(*a, limit), one(*flip(*a), limit)]; v = [x for x in v if x is not None]; return min(v) if v else None
