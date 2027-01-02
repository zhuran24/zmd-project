"""候选式有没有用：只看题面（框、台数、四边货流、设施），它能多拦下多少旧分块。
候选文件里写  合同式(c)，c 是下面的 题；返回余量，负的就是判死；不适用返回 None；几条一起返回 dict。
要先过 扫.py 和反例机才有意义：错的式子咬合力都很高。拦旧题多不等于出新题变好（C1 已经吃过这个亏），这里只当“有没有增量”的初筛。
用法 咬合.py 候选文件.py"""
import pickle, sys, time; from collections import Counter; from functools import cached_property; from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); from 扫 import BOOK, read, OPP
sys.path.insert(0, "~/zmd-work/约束与任务制-20261230/求解器/分块法"); from blocks.catalog import SPECS, size
class 题:
    def __init__(c, d): c.d = d; c.W, c.H, c.规格, c.过, c.号, c.供电 = d["W"], d["H"], d["规格"], d["过"], d["号"], d["供电"]; c.面积 = c.W * c.H
    @cached_property
    def 型数(c): return sum((Counter({SPECS[n]["机型"]: k}) for n, k in c.规格.items()), Counter())
    @property
    def 台(c): return sum(c.规格.values())
    @cached_property
    def 机格(c): return sum(size(n)[0] * size(n)[1] * k for n, k in c.规格.items())
    @cached_property
    def 墙(c): (x, y), (W, H) = c.d["xy"], c.d["root"]; return {"左": x == 0, "上": y == 0, "右": x + c.W == W, "下": y + c.H == H}
    def 条(c, 边, 向, 货=None): return sum(1 for s, io, g, v, *_ in c.过 if s in 边 and io == 向 and v and 货 in (None, g))
    def 量(c, 边, 向, 货=None): return sum(v for s, io, g, v, *_ in c.过 if s in 边 and io == 向 and 货 in (None, g))
def main(path):
    f, A, B = read(path).合同式, pickle.load(open(BOOK / "分块.pkl", "rb")), pickle.load(open(BOOK / "死题.pkl", "rb")); t = time.time(); tab = {}
    for d in A + B:
        v = f(题(d)); [tab.setdefault(n, {}).setdefault(d["号"], s) for n, s in (v.items() if isinstance(v, dict) else [("式", v)]) if s is not None]
    for n, got in tab.items():
        hit = [d for d in A if got.get(d["号"], 0) < -1e-9]; new = [d for d in hit if d["压"] <= 1 + 1e-7]
        print(f"{n}：旧分块适用 {sum(d['号'] in got for d in A)}/{len(A)}，判死 {len(hit)}，其中现行压扁没判死的 {len(new)}（没判死的共 {sum(d['压'] <= 1 + 1e-7 for d in A)}）", [d["号"] for d in new[:6]])
        row = {k: [] for k in "死活未"}
        for d in B: row[d["真"]].append((got.get(d["号"]), d["号"], d["拦"]))
        print("   已知死题拦下", sum(s is not None and s < 0 for s, *_ in row["死"]), "/", len(row["死"]), "；V7 漏的里拦下", [h for s, h, v in row["死"] if s is not None and s < 0 and not v], "；误拦活题", [h for s, h, _ in row["活"] if s is not None and s < 0])
    print("秒", round(time.time() - t))
if __name__ == "__main__": main(sys.argv[1])
