"""不用 C08 的任何公式，独立判“这块里有没有一种机器放在哪都喂不进、吐不出”。
一台机器放定以后，对它进货那一面（或出货那一面）的任意一组货 S：S 的件数都得沿运输格走到口上，每条有向格边每 tick 至多 1 件（20 份）。
S 只可能来自：外边上同向同货的口、出这种矿的取货口或核心、别的机器或箱子。别的刚体至少 3×3，所以凡是放得下 3×3 的格都当成要多少有多少。
最大流 < 需要，这个位置就不行；所有位置、朝向都不行，这块就死。全是放松，判死才算数。
用法 逐货单机.py 进程"""
import sys, json, glob, pickle; from collections import Counter, defaultdict; from itertools import combinations; from pathlib import Path; from multiprocessing import get_context
import numpy as np; from ortools.graph.python import max_flow
H0 = Path(__file__).resolve().parent; B = H0.parents[1]; sys.path[:0] = [str(H0), str(B / "审查/R04"), str(B / "候选/scripts"), str(B / "00-Claude-检查方案与门禁"), "~/zmd-work/约束与任务制-20261230/求解器/分块法"]; sys.dont_write_bytecode = True
from blocks.catalog import SPECS, size
STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}; OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}; INF = 10**6
class 地:
    def __init__(k, d):
        k.d, k.W, k.H = d, d["W"], d["H"]; W, H = k.W, k.H; (fx, fy), (rw, rh) = d["xy"], d["root"]; k.solid, k.front, k.ore = set(), set(), defaultdict(int); q = d["配额"]; full = sum(q.values()) == len(d["墙口"]) and sum(q.values()) > 0; k.cells = {(x, y) for x in range(W) for y in range(H)}
        for x, y, w, h in d["空地"]: k.solid |= {(x + a, y + b) for a in range(w) for b in range(h)}
        for s, a, g in d["墙口"]:
            if g or full:
                body = [(0, a - fy + i) for i in range(3)] if s == "左" else [(a - fx + i, H - 1) for i in range(3)]; k.solid |= set(body); f = (1, a - fy + 1) if s == "左" else (a - fx + 1, H - 2); k.front.add(f)
                for o in ([g] if g else [o for o, n in q.items() if n]): k.ore[body[1], o] = 20
        k.loose = not full and any(g is None for _, _, g in d["墙口"])   # 墙口开不开没定：不当障碍，矿当作到处都有
        k.core = None
        if d["核"]:
            xy = d["核"][0]
            if xy and all(isinstance(v, int) for v in xy): k.core = {(xy[0] - fx + a, xy[1] - fy + b) for a in range(9) for b in range(9)}; k.solid |= k.core
            else: k.loose = True
        k.solid &= k.cells; k.front &= k.cells; k.phi = defaultdict(int)
        for s, io, g, v, *_ in d["过"]: k.phi[s, io, g] += v
    def hub(k, body):
        ban = k.solid | k.front | body; free = np.ones((k.W + 1, k.H + 1), bool)
        for x, y in ban: free[x, y] = False
        out = set()
        for x in range(k.W - 2):
            for y in range(k.H - 2):
                if free[x:x + 3, y:y + 3].all(): out |= {(x + a, y + b) for a in range(3) for b in range(3)}
        return out
    def ok(k, x, y, w, h): c = {(x + a, y + b) for a in range(w) for b in range(h)}; return c if not (c & k.solid or c & k.front) else None
def side_cells(x, y, w, h, s): return [(x + i, y) for i in range(w)] if s == "上" else [(x + i, y + h - 1) for i in range(w)] if s == "下" else [(x, y + i) for i in range(h)] if s == "左" else [(x + w - 1, y + i) for i in range(h)]
def reach(k, body, hub, ports, side, io, want, push=False):
    """往 ports 那一面（io=进 就是喂它）最多能走多少件 want 里的货，减去该走的件数。从口往外只展开不在 hub 里的格，碰到 hub 就当无穷。
    出货时（自己不吃矿的机器才问），展开到的格上若有取货口正吐矿，矿也得从同一批格走掉：把它和这台机器的货合成一种，一起往外送。"""
    need = sum(want.values())
    goods = set(want); ids, arcs, src = {}, [], 0; snk = 1; cap_side = {}
    def nid(key):
        if key not in ids: ids[key] = len(ids) + 2
        return ids[key]
    def outer(s):                                  # 整条外边合起来不超过这组货的总量；每种货另算太细，合起来只会更松
        n = nid(("边", s))
        if s not in cap_side: cap_side[s] = 1; arcs.append((src, n, sum(k.phi[s, io, g] for g in goods | ({"源矿", "蓝铁矿"} if push else set()))))
        return n
    todo, seen = [], set()
    for p in ports:
        q = (p[0] + STEP[side][0], p[1] + STEP[side][1])
        if q not in k.cells: arcs.append((outer(side), snk, 20))
        elif q not in k.solid and q not in body:
            arcs.append((nid(q), snk, 20)); todo.append(q)
    while todo:
        c = todo.pop()
        if c in seen: continue
        seen.add(c); n = nid(c)
        if c in hub or k.loose and any(g in ("源矿", "蓝铁矿") for g in goods): arcs.append((src, n, INF)); continue
        for s, (dx, dy) in STEP.items():
            e = (c[0] + dx, c[1] + dy)
            if e in body: continue
            if e not in k.cells: arcs.append((outer(s), n, 20)); continue
            if e in k.solid:
                if io == "进":
                    for g in goods:
                        if (e, g) in k.ore: arcs.append((src, n, 20))
                elif push and any((e, g) in k.ore for g in ("源矿", "蓝铁矿")) and c in k.front: arcs.append((n, snk, 20)); need += 20
                if k.core and e in k.core: arcs.append((src, n, 20))
                continue
            arcs.append((nid(e), n, 20)); todo.append(e)
    if not arcs: return -1
    f = max_flow.SimpleMaxFlow(); a = np.array(arcs, np.int64); f.add_arcs_with_capacity(a[:, 0], a[:, 1], np.minimum(a[:, 2], INF)); f.solve(src, snk); return f.optimal_flow() - need
def fits(k, name):
    """(放得下的位置数, 走得通的位置有没有)。"""
    row = SPECS[name]; w0, h0 = size(name); eat, make = {g: v for g, v, _ in row["进货"]}, {g: v for g, v, _ in row["出货"]}; n = 0
    for w, h, sides in ((w0, h0, "上下"), (h0, w0, "左右")) if w0 != h0 else ((w0, h0, "上下左右"),):
        for x in range(k.W - w + 1):
            for y in range(k.H - h + 1):
                body = k.ok(x, y, w, h)
                if body is None: continue
                n += 1; hub = k.hub(body) if k.W * k.H < 900 else k.hub(body)
                for s in sides:                     # s 是进货那一面
                    good = True
                    for side, io, all_ in ((s, "进", eat), (OPP[s], "出", make)):
                        ports = side_cells(x, y, w, h, side)
                        for m in range(1, len(all_) + 1):
                            for S in combinations(all_, m):
                                want = {g: all_[g] for g in S}
                                if reach(k, body, hub, ports, side, io, want) < 0 or io == "出" and not {"源矿", "蓝铁矿"} & set(eat) and reach(k, body, hub, ports, side, io, want, True) < 0: good = False; break
                            if not good: break
                        if not good: break
                    if good: return n, True
    return n, False
def dead(d, only=None):
    """哪几种机器无处可放。"""
    k = 地(d); return [n for n in d["规格"] if d["规格"][n] and (only is None or size(n) in only) and not fits(k, n)[1]]
if __name__ == "__main__":
    import verify_c08 as C8; from 咬合 import 题; from 比C10 import plain, BlockContract, RUN
    A = pickle.load(open(B / "00-Claude-检查方案与门禁/底账/分块.pkl", "rb")); D = pickle.load(open(B / "00-Claude-检查方案与门禁/底账/死题.pkl", "rb"))
    def c8(d):
        v = C8.合同式(题(d)); v = v if isinstance(v, dict) else {"式": v}; return {n: x for n, x in v.items() if x is not None and x < 0}
    with get_context("fork").Pool(int(sys.argv[1])) as p: mine = p.map(dead, A, chunksize=8); theirs = p.map(c8, A, chunksize=32); real = p.map(dead, D)
    a, b = {d["号"] for d, m in zip(A, mine) if m}, {d["号"] for d, t in zip(A, theirs) if t}; flat = {d["号"] for d in A if d["压"] <= 1 + 1e-7}
    print("C08 判死", len(b), "其中压扁没判死", sorted(b & flat)); print("逐货单机判死", len(a), "其中压扁没判死", len(a & flat), sorted(a & flat)); print("C08 判死里我也判死", len(a & b), "没判的", sorted(b - a)); print("我判死 C08 没判", len(a - b))
    print("无处可放的机型", Counter(n for m in mine for n in m).most_common(12)); why = {d["号"]: t for d, t in zip(A, theirs) if t}; print("没判的那些 C08 是哪一式", {n: why[n] for n in sorted(b - a)})
    print("死活题：死的拦下", [d["号"] for d, m in zip(D, real) if m and d["真"] == "死"], "误拦活题", [d["号"] for d, m in zip(D, real) if m and d["真"] == "活"])
    rows = [plain(BlockContract.from_dict(json.loads(l)["题"]), 号=json.loads(l)["组"]) for l in open(RUN / "约束与任务制-20261230/C2/低占比/题.jsonl")]; print("低占比", Counter((d["号"], bool(dead(d))) for d in rows))
    for where in ("取样_步长", "取样_顶点", "取样_现解", "取样_压价"):
        rows = [plain(BlockContract.from_dict(json.loads(l)["q"]), 号="叶") for f in sorted(glob.glob(str(RUN / f"lbbd-双线攻坚-20261229/Claude-v4/下切/{where}/*.叶子.jsonl"))) for l in open(f)]; print(where, len(rows), "判死", sum(bool(dead(d)) for d in rows), "C08", sum(bool(c8(d)) for d in rows))
