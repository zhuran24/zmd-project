"""旧分块都许借外桩。C16 要起作用，至少得有一台机器离左右开边都有 5 格，而且那一列叠得下的台数超过上下两端白送的台数。
只看框和墙，不看别的，所以数出来的是“有可能用到一根桩”的块，偏多。再看这些块的空格够不够放那根桩。"""
import pickle, sys; from collections import Counter; from pathlib import Path
B = Path(__file__).resolve().parents[2]; sys.path[:0] = [str(B / "00-Claude-检查方案与门禁")]; from 咬合 import 题; from blocks.catalog import size
A = pickle.load(open(B / "00-Claude-检查方案与门禁/底账/分块.pkl", "rb")); n = Counter()
for d in A:
    c = 题(d); hit = False; sh = {s for k in c.规格 for s in (size(k), size(k)[::-1])}; n[c.供电] += 1
    for W, H, L, Rr, T, D in ((c.W, c.H, c.墙["左"], c.墙["右"], c.墙["上"], c.墙["下"]), (c.H, c.W, c.墙["上"], c.墙["下"], c.墙["左"], c.墙["右"])):
        room = (W if Rr else W - 5) - (0 if L else 5); beta = 2 - T - D; hs = {h for w, h in sh if w <= room}
        for h in hs: hit |= h * ((1 + 5 // h) * beta + 1) <= H
    n["可能逼出一根桩"] += hit; n["其中压扁没判死"] += hit and d["压"] <= 1 + 1e-7; n["其中空格连 4 格都没有"] += hit and c.面积 - c.机格 - 9 * d.get("箱", 0) < 4
print(len(A), dict(n))
