"""互验：自核器 验全部真图（应零错）；小格 把小真图的摆法钉死去解（应全有解）；再把真图弄坏一处，自核器应当报错。"""
import sys, random, copy; from pathlib import Path; from collections import Counter; from multiprocessing import get_context
sys.path.insert(0, str(Path(__file__).resolve().parent)); from 小格 import *; from 扫 import load
sys.path.insert(0, "~/zmd-work/约束与任务制-20261230/求解器/分块法"); from blocks.catalog import SPECS
def recipe(spec):
    if spec not in SPECS: return next(n for n, (i, o) in RECIPE.items() if n.split(":")[0] == spec.split(":")[0] and set(o) == set(spec.split(":")[1].split("＋")))
    a, b = {r[0] for r in SPECS[spec]["进货"]}, {r[0] for r in SPECS[spec]["出货"]}; return next(n for n, (i, o) in RECIPE.items() if set(i) == a and set(o) == b and n.split(":")[0] == SPECS[spec]["机型"])
def norm(r):
    r = dict(r); r["机"] = [(m[0], recipe(m[1]), *m[2:]) for m in r["机"]]; r["流"] = [f for f in r["流"] if f[4]]; return r
def check(r):
    """带核心、取货口、箱子的图自核器不认那些设施，只验没有它们的。"""
    if r["定"]: return "有设施，跳过"
    bad = 自核(norm(r)); return bad[0].split(" ")[0] + " " + str(r["供电"]) if bad else "零错"
def fits(i):
    r = norm(R[i]); k = 块(r); wall = "".join(s for s, v in k.墙.items() if v); z = 小格(r["W"], r["H"], 墙=wall, 型=dict(Counter(m.规格 for m in k.机)), 供="不管", 专带=True); z.m.add(z.台() == len(k.机)); at = {(m.规格, m.x, m.y, m.出边) for m in k.机}
    for b, n, _, x, y, _, _, o in z.place:
        if (n, x, y, o) in at: z.m.add(b == 1)
    for c, v in k.运.items():
        io = {t[1]: t[0] for t in v[2]}; key = "桥接器" if v[1] == "桥接器" else ("传送带", io["进"], io["出"]) if v[1] in ("传送带", "物品准入口") else (v[1], io["进"]) if v[1] == "分流器" else (v[1], io["出"]); z.m.add(z.tile[c][key] == 1)
    for c in k.桩格: z.m.add(z.T[c] == 0)
    got = z.解(10, 1, 省=False); return "钉死有解" if not isinstance(got, str) and not [b for b in 自核(got)] else "钉死 " + str(got if isinstance(got, str) else 自核(got)[0]) + " " + r["src"][:60]
def spoil(r, rng):
    r = copy.deepcopy(norm(r)); how = rng.choice(("流加倍", "删一格带", "桩挪走", "机器挪一格", "流换货"))
    if how == "流加倍": j = rng.randrange(len(r["流"])); f = list(r["流"][j]); f[4] += 1; r["流"][j] = tuple(f)
    elif how == "删一格带" and r["运"]: del r["运"][rng.choice(sorted(r["运"]))]
    elif how == "桩挪走" and r["供电"] == "自供": r["桩"] = []
    elif how == "机器挪一格": m = list(r["机"][0]); m[3] += rng.choice((-1, 1)); r["机"][0] = tuple(m)
    elif how == "流换货": j = rng.randrange(len(r["流"])); f = list(r["流"][j]); f[3] = "钢块" if f[3] != "钢块" else "砂叶"; r["流"][j] = tuple(f)
    else: return None
    return how, bool(自核(r))
if __name__ == "__main__":
    R = load(("A1", "角格", "大图", "密图")); rng = random.Random(3)
    with get_context("fork").Pool(11) as p:
        print("自核器验真图", dict(Counter(p.map(check, R, chunksize=64))))
        small = [i for i, r in enumerate(R) if not r["定"] and r["机"] and r["W"] * r["H"] <= 90]; pick = rng.sample(small, 600); print("小格收真图", Counter(p.map(fits, pick, chunksize=8)).most_common(8))
    live = [r for r in R if not r["定"] and r["机"] and r["流"]]; out = Counter(x for x in (spoil(rng.choice(live), rng) for _ in range(3000)) if x); print("弄坏一处", {h: f"{out[h, True]}/{out[h, True] + out[h, False]} 报出" for h in sorted({k[0] for k in out})})
