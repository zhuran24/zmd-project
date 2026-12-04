"""7 到 12 台之间逐台量：求解器把机器、桩、带子一起定，各种松紧下十分钟内有没有结论。
口径与第一轮相同（8 线程、600 秒、接近正方的框、五档松紧），只是内容按台数一台一台加。
用法: EXACT_RUN=<本目录> python3 -B 细扫.py 出题|求解|搜索|汇总
"""
import os, sys, json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
sys.dont_write_bytecode = True
EXACT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EXACT_DIR))
from config import RUN, SPECS, SIZES, validate, output, read

STEEL = ["炼蓝铁块", "炼蓝铁块", "碎蓝铁块", "碎蓝铁块", "研致密蓝铁", "炼钢块"]          # 一组炼钢
STEEL_ADD = ["炼蓝铁块", "碎蓝铁块", "炼蓝铁块", "碎蓝铁块", "研致密蓝铁", "炼钢块"]      # 第二组按这个次序一台台加
PLANT = ["砂叶满载采种", "砂叶整圈种植", "砂叶整圈种植", "砂叶满载粉碎"]                # 一圈植物（也是加的次序）
RATIOS = (2.0, 1.6, 1.4, 1.25, 1.1)

def content(kind, n):
    if kind == "炼钢":
        return STEEL + STEEL_ADD[: n - 6]
    if kind == "植物":
        return PLANT * (n // 4) + PLANT[: n % 4]
    if kind == "钢加植":                      # 一组炼钢加一圈植物，植物的粉末有一路直接供给研磨机
        return STEEL + PLANT
    raise ValueError(kind)

def lanes(machines):
    bal = Counter()
    for k in machines:
        r = SPECS[k]
        for item, _, rates in r["出货"]:
            for q in rates: bal[item, q] += 1
        for item, _, rates in r["进货"]:
            for q in rates: bal[item, q] -= 1
    rows = []
    for (item, q), c in sorted(bal.items()):
        if c > 0:
            rows += [{"边": "右", "货": item, "向": "出", "速": q}] * c
        elif c < 0:
            rows += [{"边": "左" if item.endswith("矿") else "上", "货": item, "向": "进", "速": q}] * (-c)
    return rows

def cases():
    plan = [("炼钢", n) for n in range(7, 12)] + [("植物", n) for n in range(9, 13)] + [("钢加植", 10)]
    for kind, n in plan:
        ms = content(kind, n)
        specs = dict(Counter(ms))
        area = sum(SIZES[SPECS[k]["机型"]][0] * SIZES[SPECS[k]["机型"]][1] for k in ms)
        for ratio in RATIOS:
            w = round((area * ratio) ** 0.5); h = round(area * ratio / w)
            p = {"版本": 1, "框": [(70 - w) // 2, (70 - h) // 2, w, h], "规格": specs,
                 "过界带": [dict(r) for r in lanes(ms)]}
            validate(p)
            yield f"{kind}{n}台-{ratio}", p, area

def main(phase):
    rows = list(cases())
    if phase == "出题":
        for name, p, area in rows:
            output(RUN / name / "problem.json", p)
            print(name, p["框"][2:], "机身", area, "倍率", round(p["框"][2] * p["框"][3] / area, 3),
                  "带", Counter((r["边"], r["向"], r["货"]) for r in p["过界带"]))
        return
    if phase == "求解":
        from batch import exact
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(exact, [(n, False) for n, _, _ in rows]))
    if phase == "搜索":
        from search import search
        search(RUN / rows[0][0], True)          # 先单跑一道，把搜索程序编好
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(lambda r: search(RUN / r[0], True), rows[1:]))
    if phase in ("求解", "搜索", "汇总"):
        out = []
        for name, p, area in rows:
            d = RUN / name
            e = read(d / "exact.json") if (d / "exact.json").exists() else {}
            s = read(d / "search.json") if (d / "search.json").exists() else {}
            w, h = p["框"][2:]
            out.append({"题": name, "框": f"{w}x{h}", "倍率": round(w * h / area, 3), "求解器": e.get("状态"),
                        "求解秒": e.get("求解秒"), "搜索": s.get("状态"), "搜索秒": s.get("秒") or s.get("总秒")})
        (RUN / "汇总.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
        for r in out: print(r)

main(sys.argv[1])
