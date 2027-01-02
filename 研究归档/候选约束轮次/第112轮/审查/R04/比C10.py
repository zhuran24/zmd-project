"""一、真图窗上和候选逐个比；二、4,169 个旧分块上和候选逐个比；三、拿到下切叶子和低占比那 44 块上问。用法 比C10.py 进程 每图窗数 真图张数"""
import sys, json, pickle, glob, random; from collections import Counter; from pathlib import Path; from multiprocessing import get_context
B = Path(__file__).resolve().parents[2]; sys.path[:0] = [str(Path(__file__).parent), str(B / "候选/scripts"), str(B / "00-Claude-检查方案与门禁")]; sys.dont_write_bytecode = True
import 独立C10 as M, c10_check as C, 扫; from 咬合 import 题
from blocks.contract import BlockContract
RUN = Path("~/zmd-work/runs")
def plain(c, **more):
    f = c.frame; off = lambda p: f.y if p.side in "左右" else f.x
    return dict(W=f.w, H=f.h, xy=(f.x, f.y), root=tuple(c.root), 规格=dict(c.specs), 箱=len(c.boxes), 供电=c.power.mode, 过=[(p.side, p.io, p.item, p.rate, p.window[0] - off(p), p.window[1] - off(p)) for p in c.pins], 墙口=[(w.side, w.start, w.ore) for w in c.walls], 配额=dict(c.quota or ()), 核=None if not c.core else (c.core.xy, c.core.axis, [tuple(o) for o in c.core.outputs], [tuple(l) for l in c.core.inputs]), 空地=[(r.x - f.x, r.y - f.y, r.w, r.h) for r in c.reserves], **more)
def pic(job):
    r, n, seed = job; g = random.Random(seed); out = []
    for w in 扫.windows(r, n, g):
        k = 扫.块(r, w); a = M.式(k); out.append((a["C10"], C.式(k), a["强"]))
    return out
def old(d): return M.合同(d), C.合同式(题(d))
if __name__ == "__main__":
    n, per = int(sys.argv[1]), int(sys.argv[2]); P = 扫.load(); random.Random(4).shuffle(P); P = P[:int(sys.argv[3])]
    A = pickle.load(open(B / "00-Claude-检查方案与门禁/底账/分块.pkl", "rb"))
    with get_context("fork").Pool(n) as p: got = p.map(old, A, chunksize=32); win = [x for o in p.imap_unordered(pic, ((r, per, i) for i, r in enumerate(P)), chunksize=16) for x in o]
    print("真图窗", len(win), "和候选数不同", sum(a != b for a, b, _ in win), "最小", min(a for a, *_ in win), "贴边（余 0）", sum(a == 0 for a, *_ in win), "；强式最小", min(s for *_, s in win), "贴边", sum(s == 0 for *_, s in win))
    print("旧分块", len(got), "数不同", sum(a != b for a, b in got), "判得不同", sum((a < 0) != (b < 0) for a, b in got), "判死", sum(a < 0 for a, _ in got), "/", sum(b < 0 for _, b in got), [(A[i]["号"], a, b) for i, (a, b) in enumerate(got) if a != b][:5])
    low = [json.loads(l) for l in open(RUN / "约束与任务制-20261230/C2/低占比/题.jsonl")]; hit = Counter()
    for x in low:
        d = plain(BlockContract.from_dict(x["题"])); v = M.合同(d); hit[x["组"], v < 0] += 1
        if v < 0: print("低占比判死", x["组"], x["键"], x["框"], v)
    print("低占比", dict(hit))
    for where in ("取样_步长", "取样_顶点", "取样_现解", "取样_压价"):
        rows = [json.loads(l)["q"] for f in sorted(glob.glob(str(RUN / f"lbbd-双线攻坚-20261229/Claude-v4/下切/{where}/*.叶子.jsonl"))) for l in open(f)]; bad = []
        for q in rows:
            d = plain(BlockContract.from_dict(q), 号='叶'); v = M.合同(d); w = C.合同式(题(d))
            if v != w: print("不同", where, v, w)
            if v < 0: bad.append((q["框"], sum(q["规格"].values()), v))
        print(where, "叶子", len(rows), "判死", len(bad), bad)
