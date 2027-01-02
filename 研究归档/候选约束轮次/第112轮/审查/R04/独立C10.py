"""C10 照条文第 2 节另写一遍，没用候选脚本的函数。单位 1/20 件。
式(k)     真图窗（给 扫.py）。多算一条更强的“强”：切线上把所有被同一件刚体盖住上下两格的列都算上，直接对真实位置查，不取最小。
合同(d)   旧分块记录（给 比C10.py）。侧口落在切线哪边逐个枚举成和的集合。"""
import sys; from collections import defaultdict; from pathlib import Path
H0 = Path(__file__).resolve().parent; sys.path[:0] = [str(H0.parents[1] / "00-Claude-检查方案与门禁"), "~/zmd-work/约束与任务制-20261230/求解器/分块法"]
up = lambda v: -(-v // 20)
def flip(s): return {"上": "左", "下": "右", "左": "上", "右": "下"}[s]
def bridge(pins, wall, W):
    """pins: (边,向,货,速,lo,hi,边界格键)。返回能双向直穿的列数上限。"""
    if wall["上"] or wall["下"]: return 0
    on = lambda s, io: {p[2] for p in pins if p[0] == s and p[1] == io}; n = lambda s, io: len({p[6] for p in pins if p[0] == s and p[1] == io})
    if not (on("上", "进") & on("下", "出") and on("下", "进") & on("上", "出")): return 0
    return min(n("上", "进"), n("上", "出"), n("下", "进"), n("下", "出"), W)
def needs(pins, eat, make, L, H):
    """每条切线 c=1..H-1 至少几条格边。"""
    goods = {p[2] for p in pins} | set(eat) | set(make); out = [None]
    for c in range(1, H):
        state = {(0, 0)}
        for g in goods:
            sums = {0}
            for s, io, g2, v, lo, hi, _ in pins:
                if g2 != g or s == "下": continue
                v = v if io == "进" else -v
                if s == "上" or hi < c: sums = {a + v for a in sums}
                elif lo < c: sums = sums | {a + v for a in sums}
            pair = {(max(0, a - eat.get(g, 0)), max(0, -a - make.get(g, 0))) for a in sums}
            pair = {p for p in pair if not any(q != p and q[0] <= p[0] and q[1] <= p[1] for q in pair)}; state = {(a + x, b + y) for a, b in state for x, y in pair}
            best = {}
            for a, b in state: best[a] = min(b, best.get(a, 10**9))
            keep, low = set(), 10**9
            for a in sorted(best):
                if best[a] < low: keep.add((a, best[a])); low = best[a]
            state = keep
        out.append(min(max(up(a), up(b), up(a) + up(b) - L) for a, b in state))
    return out
def axis(W, H, pins, wall, eat, make, shapes, fix):
    """shapes: 一定在块里的刚体 (宽,高)；fix: 定死的矩形 (x,y,w,h)。返回余量。"""
    if H < 2: return 99
    need = needs(pins, eat, make, bridge(pins, wall, W), H); blk = [None] + [len({x for a, b, w, h in fix if b < c < b + h for x in range(max(a, 0), min(a + w, W))}) for c in range(1, H)]; slack = min(W - need[c] - blk[c] for c in range(1, H))
    for w, h in shapes:
        if w > W or h > H: return -1
        if h > 1: slack = min(slack, max(min(W - w - need[c] - blk[c] for c in range(y + 1, y + h)) for y in range(H - h + 1)))
    return slack
def turn(pins, wall, shapes, fix): return [(flip(s), *r) for s, *r in pins], {flip(s): v for s, v in wall.items()}, [(h, w) for w, h in shapes], [(b, a, h, w) for a, b, w, h in fix]
def both(W, H, pins, wall, eat, make, shapes, fix): p, q, r, f = turn(pins, wall, shapes, fix); return min(axis(W, H, pins, wall, eat, make, shapes, fix), axis(H, W, p, q, eat, make, r, f))
def window(k):
    eat, make = defaultdict(int), defaultdict(int); pins = []
    for t in k.过:
        if t.速: pins.append((t.边, t.向, t.货, t.速, t.格, t.格, t.格)); 
        if t.速 and t.里 in ("机", "定"): (eat if t.向 == "进" else make)[t.货] += t.速
    for t in k.流:
        if t.速 and t.起 in ("机", "定"): make[t.货] += t.速
        if t.速 and t.止 in ("机", "定"): eat[t.货] += t.速
    rig = [(b.x, b.y, b.w, b.h) for b in (*k.机, *k.定)] + [(x, y, 2, 2) for x, y in k.内桩]; land = [(a - k.x0, b - k.y0, w, h) for a, b, w, h in k.r.get("空地", ())]; return pins, eat, make, rig, land
def 式(k):
    pins, eat, make, rig, land = window(k); W, H = k.W, k.H; out = both(W, H, pins, k.墙, eat, make, {(w, h) for _, _, w, h in rig}, land)
    strong = both(W, H, pins, k.墙, eat, make, set(), land + rig); return {"C10": out, "强": strong}
def 合同(d):
    from blocks.catalog import SPECS, size, PRODUCTS
    W, H = d["W"], d["H"]; (fx, fy), (rw, rh) = d["xy"], d["root"]; wall = {"左": fx == 0, "上": fy == 0, "右": fx + W == rw, "下": fy + H == rh}; pins = [(*p, i) for i, p in enumerate(d["过"]) if p[3] > 0]; eat, make = defaultdict(int), defaultdict(int); sure, free, fix = set(), set(), list(d["空地"])
    for n, k in d["规格"].items():
        for g, v, _ in SPECS[n]["进货"]: eat[g] += v * k
        for g, v, _ in SPECS[n]["出货"]: make[g] += v * k
        (sure if size(n)[0] == size(n)[1] else free).add(size(n))
    if d["箱"]:
        sure.add((3, 3))
        for g in PRODUCTS: eat[g] += 60 * d["箱"]                       # 箱子能收多少按口数封顶，宁松
    if d["核"]:
        xy, _, outs, ins = d["核"]
        for o in outs: make[o[1]] += 20 * o[2]
        for g, v in ins: eat[g] += v
        if xy and all(isinstance(v, int) for v in xy): fix.append((xy[0] - fx, xy[1] - fy, 9, 9))
        else: sure.add((9, 9))
    if d["供电"] == "self_contained" and d["规格"]: sure.add((2, 2))
    if sum(d["配额"].values()):
        for g, k in d["配额"].items(): make[g] += 20 * k
    else:
        for s, a, g in d["墙口"]:
            if g: make[g] += 20; fix.append((0, a - fy, 1, 3) if s == "左" else (a - fx, H - 1, 3, 1))
    turns = [sure | {(6, 4)}, sure | {(4, 6)}] if free else [sure]
    return max(both(W, H, pins, wall, eat, make, t, fix) for t in turns)
