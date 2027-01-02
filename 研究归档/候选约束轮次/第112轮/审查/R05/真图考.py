"""一、真图和真图窗里每台机器的实际位置，用 逐货单机 的同一算法问，必须全部走得通。二、C08 新判死的四块：现行 poses 怎么答，所在那张卷别的块死没死。
用法 真图考.py 进程 图数 每图窗数"""
import sys, random; from 逐货单机 import *; import 扫
def rec(k):
    """块 → 逐货单机 认的记录。窗里没开的取货口槽没有信息，按真图里实有的取货口写。"""
    r = k.r; (x, y), (rw, rh) = r["xy"], r["root"]; f = (x + k.x0, y + k.y0); ore = {}
    for t in k.流:
        if t.起 == "定" and t.速: ore[t.x, t.y] = t.货
    walls, solid = [], []
    for s in k.定:
        if s.类 == "仓库取货口":
            left = s.w == 1; c = (s.x, s.y + 1) if left else (s.x + 1, s.y); g = ore.get(c)
            if g in ("源矿", "蓝铁矿"): walls.append(("左" if left else "下", (s.y + f[1]) if left else (s.x + f[0]), g)); continue
        solid.append((s.x, s.y, s.w, s.h))
    return dict(W=k.W, H=k.H, xy=f, root=(rw, rh), 规格={}, 箱=0, 供电="", 过=[(t.边, t.向, t.货, t.速, t.格, t.格) for t in k.过 if t.速], 墙口=walls, 配额={}, 核=None, 空地=[(a - k.x0, b - k.y0, w, h) for a, b, w, h in r["空地"]]), solid
def one(job):
    r, per, seed = job; out = []
    for w in 扫.windows(r, per, random.Random(seed)):
        k = 扫.块(r, w)
        if k.W < 3 or k.H < 3 or not k.机: continue
        d, solid = rec(k); g = 地(d); g.loose = g.loose or any(w == 9 for _, _, w, _ in solid)      # 有核心的窗：核心也出矿，矿当到处都有
        inn, outt = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: defaultdict(int)); cell = {(m.x + a, m.y + b): m for m in k.机 for a in range(m.w) for b in range(m.h)}
        for t in k.流:
            q = (t.x + STEP[t.向][0], t.y + STEP[t.向][1])
            if t.起 == "机": outt[cell[t.x, t.y].号][t.货] += t.速
            if t.止 == "机": inn[cell[q].号][t.货] += t.速
        for t in k.过:
            if t.里 == "机" and t.速: c = {"左": (0, t.格), "右": (k.W - 1, t.格), "上": (t.格, 0), "下": (t.格, k.H - 1)}[t.边]; (inn if t.向 == "进" else outt)[cell[c].号][t.货] += t.速
        for m in k.机:
            body = g.ok(m.x, m.y, m.w, m.h)
            if body is None: out.append((k.源, w, m.号, "放不下")); continue
            hub = g.hub(body)
            for side, io, a in ((m.进边, "进", inn[m.号]), (m.出边, "出", outt[m.号])):
                a = {x: v for x, v in a.items() if v}
                for n in range(1, len(a) + 1):
                    for S in combinations(a, n):
                        for p in ((False, True) if io == "出" and not {"源矿", "蓝铁矿"} & set(inn[m.号]) else (False,)):
                            v = reach(g, body, hub, side_cells(m.x, m.y, m.w, m.h, side), side, io, {x: a[x] for x in S}, p); out.append(None if v >= 0 else (k.源, w, m.号, io, S, p, v)); 
    return len(out), [x for x in out if x]
if __name__ == "__main__":
    P = 扫.load(); random.Random(5).shuffle(P)
    with get_context("fork").Pool(int(sys.argv[1])) as p: got = p.map(one, [(r, int(sys.argv[3]), i) for i, r in enumerate(P[:int(sys.argv[2])])], chunksize=8)
    bad = [x for _, b in got for x in b]; print("真图", len(got), "问", sum(n for n, _ in got), "误拒", len(bad), bad[:6])
    sys.path[:0] = ["~/zmd-work/runs/约束与任务制-20261230/C1/密块诊断"]; from 普查 import R as 卷
    import verify_c08 as C8; from 咬合 import 题; from blocks.poses import Search
    A = pickle.load(open(B / "00-Claude-检查方案与门禁/底账/分块.pkl", "rb"))
    def now(d):
        a, i = d["号"].split("/"); s = Search(卷[int(a)]["分法"].children[int(i)]); s.run(); return s.lost
    def c8(d): v = C8.合同式(题(d)); v = v if isinstance(v, dict) else {"式": v}; return any(x is not None and x < 0 for x in v.values())
    small = [d for d in A if min(d["W"], d["H"]) <= 8]
    with get_context("fork").Pool(int(sys.argv[1])) as p: lost = dict(zip([d["号"] for d in small], p.map(now, small, chunksize=4))); mine = {d["号"]: m for d, m in zip(A, p.map(dead, A, chunksize=8))}; c = {d["号"] for d, x in zip(A, p.map(c8, A, chunksize=32)) if x}
    flat = {d["号"] for d in A if d["压"] > 1 + 1e-7}; P = {n for n, x in lost.items() if x}; M = {n for n, x in mine.items() if x}
    print("短边不超过 8 的块", len(small), "现行 poses 判死", len(P), "｜C08", len(c), "其中短边超过 8", len(c - set(lost)), "｜逐货单机", len(M)); print("C08 判死、压扁没判、poses 也没判", sorted(c - flat - P)); print("C08 判死、poses 没判（不管压扁）", len(c - P), sorted(c - P)); print("逐货单机判死、poses 没判", len(M - P), sorted(M - P)); print("逐货单机判死、压扁和 poses 都没判", sorted(M - flat - P)); print("poses 判死、C08 没判", len(P - c))
    for n in sorted(c - flat): a = n.split("/")[0]; print(n, "同卷已有死块", [d["号"] for d in A if d["号"].split("/")[0] == a and d["压"] > 1 + 1e-7])
