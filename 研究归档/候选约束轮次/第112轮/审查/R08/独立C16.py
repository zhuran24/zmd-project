"""照 C16 条文另写一份，不看对方脚本的写法：每列、每个 [a,b] 全枚举，不取断点。也能直接给 扫.py 用。
strong=True 时再对每个机高子集 T 各算一遍（定理对 U 的任意子集都成立，条文只写了整个 U）。"""
from functools import lru_cache; from itertools import combinations
@lru_cache(None)
def phi(L, S):
    best = 0; todo = [0]; seen = {0}
    while todo:
        v = todo.pop(); best = max(best, v)
        for s in S:
            if v + s <= L and v + s not in seen: seen.add(v + s); todo.append(v + s)
    return best
def coef(S):
    """(单桩台, 单桩高, 压列少几台, 压列少多高, 一端台, 一端高, 端桩压列少几台, 少多高)"""
    lo, hi = min(S), max(S); S = tuple(sorted(S)); return 2 + 10 // lo, phi(10, S) + 2 * hi, 10 // lo - 2 * (4 // lo), phi(10, S) - 2 * phi(4, S), 1 + 5 // lo, phi(5, S) + hi, 5 // lo - 4 // lo, phi(5, S) - phi(4, S)
def slack(hs, K, I, J, beta):
    a = coef(set(hs)); return a[0] * K + a[4] * beta - len(hs) - a[2] * I - a[6] * J, a[1] * K + a[5] * beta - sum(hs) - a[3] * I - a[7] * J
def axis(W, H, wall, own, mach, poles, strong=False):
    """wall = (左,右,上,下)；mach = [(x,y,w,h)] 整台在窗里；poles 左上角。返回 (台余量, 高余量)"""
    L, Rr, T, D = wall; lo = 0 if own or L else -1; hi = W - 2 if own or Rr else W - 1; up, dn = int(not own and not T), int(not own and not D)
    if own: poles = [p for p in poles if 0 <= p[0] <= W - 2 and 0 <= p[1] <= H - 2]
    best = None
    for x in range(W):
        U = [(max(lo, mx - 6), min(hi, mx + w + 4), h) for mx, my, w, h in mach if mx <= x < mx + w and (own or L or mx >= 5) and (own or Rr or mx + w <= W - 5)]
        if not U: continue
        for a in range(lo, hi + 1):
            for b in range(a, hi + 1):
                hs = [h for l, r, h in U if a <= l and r <= b]
                if not hs: continue
                mid = [p for p in poles if a <= p[0] <= b and 0 <= p[1] <= H - 2]; I = sum(p[0] in (x, x - 1) for p in mid)
                J = sum(up and p[1] == -1 or dn and p[1] == H - 1 for p in poles if a <= p[0] <= b and p[0] in (x, x - 1))
                kinds = sorted(set(hs)); groups = [c for n in range(1, len(kinds) + 1) for c in combinations(kinds, n)] if strong else [kinds]
                for g in groups:
                    s = slack([h for h in hs if h in g], len(mid), I, J, up + dn); best = s if best is None else (min(best[0], s[0]), min(best[1], s[1]))
    return best
def both(k, strong=False):
    if not k.机 or not k.有电: return None
    m = [(u.x, u.y, u.w, u.h) for u in k.机 if u.x >= 0 and u.y >= 0 and u.x + u.w <= k.W and u.y + u.h <= k.H]; w = k.墙
    got = [axis(k.W, k.H, (w["左"], w["右"], w["上"], w["下"]), k.自供, m, k.桩, strong), axis(k.H, k.W, (w["上"], w["下"], w["左"], w["右"]), k.自供, [(y, x, h, wd) for x, y, wd, h in m], [(b, a) for a, b in k.桩], strong)]; got = [g for g in got if g]
    return (min(g[0] for g in got), min(g[1] for g in got)) if got else None
def 式(k):
    v, s = both(k), both(k, True)
    return v and {"台": v[0], "高": v[1], "台·各机高": s[0], "高·各机高": s[1]}
