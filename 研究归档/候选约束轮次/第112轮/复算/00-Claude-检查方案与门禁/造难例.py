"""极端小图库：在 3×3 到 13×9 的小地上随机定墙、配方、供电口径和一个线性目标，让求解器顶到头，存下来当“难例”。
真图库来自我们自己的求解器，偏松、偏规矩；这批图专门往边角上顶：桥一进一出、整行占满、机器直顶外口、一格混走几种货、桩骑缝。
每张都过 自核。用法 造难例.py 进程 秒数 种子"""
import pickle, random, sys, time; from collections import Counter; from multiprocessing import get_context; from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); from 小格 import *; from 扫 import BOOK
NAMES = [n for n in RECIPE]
def one(seed):
    g = random.Random(seed); W, Ht = g.randint(3, 13), g.randint(3, 9); big = W * Ht
    if g.random() < .5: W, Ht = Ht, W
    wall = "".join(s for s in "上右下左" if g.random() < .3); types = {n: g.randint(1, 4) for n in g.sample(NAMES, g.randint(1, 3))}
    if g.random() < .4: types = {n: 3 for n in g.choice((["种植机:砂叶", "采种机:砂叶种子"], ["精炼炉:蓝铁块", "粉碎机:蓝铁粉末"], ["研磨机:致密蓝铁粉末", "精炼炉:钢块"], ["粉碎机:砂叶粉末", "研磨机:致密源石粉末"], ["精炼炉:钢块", "塑形机:钢质瓶"]))}
    z = 小格(W, Ht, 墙=wall, 型=types, 供=g.choice(("自供", "借桩", "借桩")), 专带=g.random() < .7, 满载=g.random() < .5); w = lambda lo, hi: g.randint(lo, hi)
    goal = w(0, 9) * z.机格 - w(-3, 6) * z.运格 - w(-2, 6) * z.桩格
    for s in "上右下左":
        if s not in z.墙:
            for io in "进出": goal += g.choice((0, 0, 3, 9, -3)) * z.过(s, io) + g.choice((0, 0, 1)) * z.过量(s, io)
    for o in "上右下左": goal += g.choice((0, 0, 6, -6)) * z.台(出边=o)
    if z.place: z.m.add(z.台() >= 1)
    z.m.maximize(goal); r = z.解(6, 1, 种=seed % 1000); 
    if isinstance(r, str): return r
    bad = 自核(r); return "自核不过 " + bad[0][:60] if bad else dict(r, src=f"难例:{seed}")
if __name__ == "__main__":
    n, limit, seed = int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3]); t0 = time.monotonic(); got = []; fail = Counter(); f = BOOK / "难例.pkl"; old = pickle.load(open(f, "rb")) if f.exists() else []; done = {r["src"] for r in old}
    with get_context("fork").Pool(n, maxtasksperchild=50) as p:
        for r in p.imap_unordered(one, (s for s in range(seed, seed + 10**6) if f"难例:{s}" not in done)):
            fail.update([r]) if isinstance(r, str) else got.append(r)
            if time.monotonic() - t0 > limit: p.terminate(); break
    pickle.dump(old + got, open(f, "wb")); print("新", len(got), "共", len(old) + len(got), "没出", dict(fail.most_common(5)), "机器", Counter(len(r["机"]) for r in got), "秒", round(time.monotonic() - t0))
