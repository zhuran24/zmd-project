"""866 张整卷，每块都当成全靠自己那几个桩格供电（借不到隔壁，收紧的影响放到最大），算旧系数 23／54 和 C07 系数下各要几个桩格。
用候选脚本的 _pole_cap_local 取系数（常数表已由 单桩核表.py 另外核过）。"""
import sys, pickle; from collections import defaultdict, Counter; from pathlib import Path
B = Path(__file__).resolve().parents[2]; sys.path[:0] = [str(B / "候选/scripts"), str(B / "00-Claude-检查方案与门禁"), "~/zmd-work/约束与任务制-20261230/求解器/分块法"]
import verify_c07 as C; from blocks.catalog import size
A = pickle.load(open(B / "00-Claude-检查方案与门禁/底账/分块.pkl", "rb")); J = defaultdict(list); WALL = {s: True for s in "左右上下"}
for d in A: J[d["号"].split("/")[0]].append(d)
more, tight, kinds = [], 0, Counter()
for a, ds in J.items():
    hole = {(d["xy"][0] + x + i, d["xy"][1] + y + j) for d in ds for x, y, w, h in d["空地"] for i in range(w) for j in range(h)}; L, D = (set(), set()), (set(), set()); ban = set(hole)
    for d in ds:
        for s, z, _ in d["墙口"]:
            T = L if s == "左" else D; T[0].update(range(z, z + 3)); T[1].add(z + 1); ban |= {(0, z + i) for i in range(3)} | {(1, z + 1)} if s == "左" else {(z + i, 69) for i in range(3)} | {(z + 1, 68)}
        if d["核"] and d["核"][0]: x, y = d["核"][0]; ban |= {(x + i, y + j) for i in range(9) for j in range(9)}
    cap = {}
    for x in range(69):
        for y in range(69):
            if not ({(x, y), (x + 1, y), (x, y + 1), (x + 1, y + 1)} & ban): cap[x, y] = C._pole_cap_local(70, 70, WALL, hole, x, y, L, D)[:2]
    old = new = 0
    for d in ds:
        (x, y), W, H = d["xy"], d["W"], d["H"]; near = [v for p, v in cap.items() if x - 1 <= p[0] < x + W and y - 1 <= p[1] < y + H]; n = sum(d["规格"].values()); w = sum(c * (2 if size(s) == (3, 3) else 3) for s, c in d["规格"].items())
        if not near: continue
        c, q = max(v[0] for v in near), max(v[1] for v in near); old += max(4 * n / 23, 4 * w / 54); new += max(4 * n / c, 4 * w / q); tight += (c, q) != (23, 54); kinds[c, q] += 1
    more.append((new - old, a, round(old, 1), round(new, 1)))
more.sort(reverse=True); print("卷", len(more), "收紧的块", tight, kinds.most_common(8)); print("桩格多要：最多", more[:3], "中位", more[len(more) // 2][0], "多 1 格以上的卷", sum(m[0] >= 1 for m in more))
