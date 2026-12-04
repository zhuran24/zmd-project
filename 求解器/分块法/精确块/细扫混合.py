"""混在一块的内容逐台量：一圈植物（4 台）加上炼钢链一台一台加，6 到 9 台。
口径同细扫，只是机器正被别的任务分用，所以每道给 900 秒，汇总里同时看 600 秒内和 900 秒内。
用法: EXACT_RUN=<本目录> python3 -B 混合.py
"""
import os, sys, json, subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
sys.dont_write_bytecode = True
EXACT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EXACT_DIR))
from config import RUN, SPECS, SIZES, validate, output, read
PLANT = ["砂叶满载采种", "砂叶整圈种植", "砂叶整圈种植", "砂叶满载粉碎"]
ADD = ["炼蓝铁块", "碎蓝铁块", "研致密蓝铁", "炼钢块", "炼蓝铁块"]     # 圈外按这个次序一台台加
RATIOS = (2.0, 1.6, 1.4, 1.25, 1.1)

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
        if c > 0: rows += [{"边": "右", "货": item, "向": "出", "速": q}] * c
        elif c < 0: rows += [{"边": "左" if item.endswith("矿") else "上", "货": item, "向": "进", "速": q}] * (-c)
    return rows

def cases():
    for n in (6, 7, 8, 9):
        ms = PLANT + ADD[: n - 4]
        area = sum(SIZES[SPECS[k]["机型"]][0] * SIZES[SPECS[k]["机型"]][1] for k in ms)
        for ratio in RATIOS:
            w = round((area * ratio) ** 0.5); h = round(area * ratio / w)
            p = {"版本": 1, "框": [(70 - w) // 2, (70 - h) // 2, w, h], "规格": dict(Counter(ms)), "过界带": [dict(r) for r in lanes(ms)]}
            validate(p)
            yield f"混{n}台-{ratio}", p, area

def one(row):
    name, p, area = row
    d = RUN / name; d.mkdir(parents=True, exist_ok=True)
    output(d / "problem.json", p)
    if not (d / "exact.json").exists():
        with (d / "exact.log").open("w") as log:
            subprocess.run([str(EXACT_DIR / "求解"), str(d / "problem.json"), str(d), "--seconds", "900"], stdout=log, stderr=subprocess.STDOUT)
    e = read(d / "exact.json") if (d / "exact.json").exists() else {}
    w, h = p["框"][2:]
    return {"题": name, "框": f"{w}x{h}", "倍率": round(w * h / area, 3), "带数": len(p["过界带"]), "求解器": e.get("状态"), "求解秒": e.get("求解秒")}

rows = list(cases())
with ThreadPoolExecutor(2) as pool:
    out = list(pool.map(one, rows))
(RUN / "混合-汇总.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
for r in out: print(r)
(RUN / "混合.done").write_text("done\n")
