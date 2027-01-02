"""C01、C02 的拦截力拆开看：切线那一项换成不同精细程度，对 4,169 个旧分块各判死几块。合同里没朝向，沿用候选 solve_contract 的放松（朝向任选，能满足就放行），只换切线函数。
全  16 个侧边分支（原式）    常  只留“侧边出的不算、侧边进的全扣”一支，它和切在哪一列无关，就是现有过路账里已有的那个每列条数（按件数）    无  不要切线项，只剩端口握手
用法 拦多少.py 进程"""
import sys, pickle, time; from collections import Counter; from multiprocessing import get_context; from pathlib import Path
B = Path(__file__).resolve().parents[2]; sys.path[:0] = [str(B / "00-Claude-检查方案与门禁"), str(B / "候选/scripts")]
import c01_check as C; from 咬合 import 题
A = pickle.load(open(B / "00-Claude-检查方案与门禁/底账/分块.pkl", "rb")); full = C.best_subset_cut_20
def const(span, c, items, fo, fi, o1, o2, i1, i2, ded): return max(0, sum(max(0, fo.get(g, 0) - fi.get(g, 0) - ded.get(g, 0) - i1.get(g, 0) - i2.get(g, 0)) for g in items))
WAY = {"全": full, "常": const, "无": lambda *a: 0}
def one(job):
    i, way, mode = job; C.best_subset_cut_20 = WAY[way]; t = time.time(); return i, way, mode, C.solve_contract(题(A[i]), mode) < 0, time.time() - t
if __name__ == "__main__":
    jobs = [(i, w, m) for m in ("c01", "c02", "both") for w in WAY for i in range(len(A))]; hit = {}; sec = Counter()
    with get_context("fork").Pool(int(sys.argv[1])) as p:
        for i, w, m, dead, s in p.imap_unordered(one, jobs, chunksize=64): hit.setdefault((m, w), set()).update([i] if dead else []); sec[m, w] += s
    press = {i for i, d in enumerate(A) if d["压"] > 1 + 1e-7}; dense = {i for i, d in enumerate(A) if d["占"] >= .88} & press
    for k in sorted(hit): print(*k, "判死", len(hit[k]), "；现行压扁没判死的里", len(hit[k] - press), "；高密死块里", len(hit[k] & dense), "/", len(dense), f"；每块 {1000 * sec[k] / len(A):.1f} 毫秒")
    print("原式比常数式多拦的", len(hit["both", "全"] - hit["both", "常"])); small = sorted(hit["both", "全"], key=lambda i: A[i]["W"] * A[i]["H"]); print("判死的块短边", sorted(Counter(min(A[i]["W"], A[i]["H"]) for i in hit["both", "全"]).items())); dist = Counter(min(d["W"], d["H"]) for i, d in enumerate(A) if i in press); print("全体死块短边", sorted(dist.items()))
