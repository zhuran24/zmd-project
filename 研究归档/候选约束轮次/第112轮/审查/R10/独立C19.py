"""照 C19 条文另写一份。pair(...) 算一对相邻行的 (a1, a2, b) 三个余量，strip(...) 算矮条两式。也能给 扫.py 用。"""
def segs(cells, W):
    """一行里的固定障碍：(贴左右端的总格数, [中间宽 3 以上的段宽])"""
    k, big, x = 0, [], 0
    while x < W:
        if x not in cells: x += 1; continue
        y = x
        while y < W and y in cells: y += 1
        if x == 0 or y == W: k += y - x
        elif y - x >= 3: big.append(y - x)
        x = y
    return k, big
def pair(W, r, mach, boxes, fixed):
    """mach = [(x,y,w,h,竖口?,上面口的流量,下面口的流量)]，流量 20 为一条满带；boxes = [(x,y)]；fixed = 障碍格集合"""
    H = 0; V = []; D = []; k = 0
    for rho in (r, r + 1): a, big = segs({x for x, y in fixed if y == rho}, W); k += a; D += big
    for x, y in boxes: D += [3] * sum(y <= rho < y + 3 for rho in (r, r + 1))
    for x, y, w, h, up, top, bot in mach:
        on = [y <= rho < y + h for rho in (r, r + 1)]
        if all(on): D += [w, w]
        elif any(on):
            if up: f = bot if on[0] else top; V.append((w, -(-f // 20)))
            elif (w, h) == (3, 3): H += 1
            else: D.append(w)
    G = 2 * W - 3 * H - sum(w for w, _ in V) - sum(D) - k; T = sum(t for _, t in V)
    return 3 * (G + len(D) + 2) - 3 * H - sum(4 * t - w for w, t in V), G - T, 10 * W + 6 - 18 * H - sum(4 * w + 6 * t for w, t in V) - sum(5 * d - 3 for d in D) - 5 * k
def strip(L, n3, n5, n64, nb, k, P): return 10 * L + 6 - 18 * n3 - 44 * n5 - 34 * n64 - 12 * nb - 5 * k, 6 * L + 6 + 2 * P - 12 * n3 - 24 * n5 - 18 * n64 - 6 * nb - 3 * k
def 式(k):
    from collections import defaultdict
    if k.H < 2 and k.W < 2: return None
    sent = defaultdict(float); step = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}; opp = {"上": "下", "下": "上", "左": "右", "右": "左"}
    for x, y, s, g, v, *_ in k.r["流"]: sent[x - k.x0, y - k.y0, s] += v; d = step[s]; sent[x - k.x0 + d[0], y - k.y0 + d[1], opp[s]] += v
    M = [m for m in k.机 if m.x >= 0 and m.y >= 0 and m.x + m.w <= k.W and m.y + m.h <= k.H]; face = lambda m, s: sum(sent[c[0], c[1], s] for c in ([(m.x + i, m.y if s == "上" else m.y + m.h - 1) for i in range(m.w)] if s in "上下" else [(m.x if s == "左" else m.x + m.w - 1, m.y + i) for i in range(m.h)]))
    if any(face(m, m.进边) <= 0 or face(m, m.出边) <= 0 for m in M): return None
    box = [(f.x, f.y) for f in k.定 if f.类 == "协议储存箱"]; fix = set(k.空地格) | {(x, y) for f in k.定 if f.类 != "协议储存箱" for x in range(f.x, f.x + f.w) for y in range(f.y, f.y + f.h) if k.内(x, y)}; out = {}
    for name, W, H, mm, bb, ff, ends in (("横", k.W, k.H, [(m.x, m.y, m.w, m.h, m.出边 in "上下", face(m, "上"), face(m, "下")) for m in M], box, fix, "上下"), ("竖", k.H, k.W, [(m.y, m.x, m.h, m.w, m.出边 in "左右", face(m, "左"), face(m, "右")) for m in M], [(y, x) for x, y in box], {(y, x) for x, y in fix}, "左右")):
        for r in range(H - 1):
            for n, v in zip(("a1", "a2", "b"), pair(W, r, mm, bb, ff)): out[name + n] = min(out.get(name + n, 1e9), v)
        if 2 <= H <= 6:
            r = (H - 1) // 2; kk = sum(segs({x for x, y in ff if y == q}, W)[0] for q in (r, r + 1)); cnt = lambda a: sum(min(m[2], m[3]) == a for m in mm); P = len({(t.边, t.格, t.向) for t in k.过 if t.速 and t.边 in ends}); c, d = strip(W, cnt(3), cnt(5), cnt(4), len(bb), kk, P); out[name + "c"], out[name + "d"] = c, d
    return out
