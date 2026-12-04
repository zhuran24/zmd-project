"""检查被点名叶的现框是否面积最小。找到一个更小见证即可排除“已到最小”。"""

import argparse
import json
from collections import Counter
from leaf import RUN, area_account, model_key, output, read, rect_cells, run
from contracts import external_work, geometry
from 诊断 import raw_boxes


def scan(root, name, seconds):
    base = root / name / "基本"
    last = json.loads((base / "接受.jsonl").read_text().splitlines()[-1])
    diag = root / name / "终局诊断" / last["目录"]
    rows = read(diag / "逐刀.json")
    p = read(base / last["目录"] / "分法.json")
    byshape = {}
    res = {}
    for k in dict.fromkeys(z["挡叶"] for z in rows if z["挡叶"]):
        q = p["叶"][k]
        x, y, W, H = q["框"]
        a0 = W * H
        sig = str(model_key(q))
        if sig in byshape:
            res[k] = dict(res[byshape[sig]], 同题=byshape[sig])
            continue
        byshape[sig] = k
        accounting = area_account(q)
        floor = accounting["机身"] + accounting["固定及预留"] + 4 * bool(q["规格"])
        sides = Counter(r["边"] for r in q["过界带"])

        def frame(w, h):
            return [
                0 if x == 0 else 70 - w if x + W == 70 else (70 - w) // 2,
                0 if y == 0 else 70 - h if y + H == 70 else (70 - h) // 2,
                w,
                h,
            ]

        history = []
        dim = []
        for w in range(1, 71):
            for h in range(1, min(70, (a0 - 1) // w) + 1):
                f = frame(w, h)
                u, v = f[:2]
                if (u == 0, v == 0, u + w == 70, v + h == 70) != (
                    x == 0,
                    y == 0,
                    x + W == 70,
                    y + H == 70,
                ):
                    continue
                if w * h < floor or any(
                    (h if s in "左右" else w) < n for s, n in sides.items()
                ):
                    continue
                test = dict(q, 框=f)
                if any(not rect_cells(r) <= rect_cells(f) for _, r in geometry(test)):
                    continue
                dim.append((w, h, test))
        # Try plausible near-square witnesses first. Only a completed complete scan
        # with every retained size proven infeasible can certify a global minimum.
        dim.sort(key=lambda e: (abs(e[0] - e[1]), -e[0] * e[1]))
        found = None
        for w, h, test in dim:
            naked = raw_boxes(test)
            if naked == "INFEASIBLE":
                history.append(dict(宽高=[w, h], 结论="裸机身证无解"))
                continue
            r, _ = run(root, diag / "宽高叶调用.jsonl", k, test, seconds)
            history.append(dict(宽高=[w, h], 结论=r["状态"], 证据=r["记录"]))
            if r["状态"] == "摆出":
                found = [w, h]
                break
        counts = Counter(z["结论"] for z in history)
        res[k] = dict(
            现框=[W, H],
            候选尺寸=len(dim),
            初筛面积下界=floor,
            已验=dict(counts),
            较小见证=found,
            结论=(
                "有较小框"
                if found
                else "现框已证面积最小" if counts["没结论"] == 0 else "最小性未判"
            ),
            逐宽高=history,
        )
        output(diag / "最小框.json", res)
        print(name, k, res[k]["结论"], found, dict(counts), flush=True)
    output(diag / "最小框.json", res)


def reconcile(root, name):
    """把后来取得的较小尺寸证词合并回审计表，不把早期 UNKNOWN 当成最终否定。"""
    last = json.loads((root / name / "基本/接受.jsonl").read_text().splitlines()[-1])
    file = root / name / "终局诊断" / last["目录"] / "最小框.json"
    data = read(file)
    for k, entry in data.items():
        found = entry.get("较小见证")
        for outcome in entry["逐宽高"]:
            if outcome["结论"] != "没结论":
                continue
            idx = (root / outcome["证据"]).parent / "结论.json"
            if not idx.exists():
                continue
            v = read(idx)
            outcome.update(结论=v["状态"], 证据=v["记录"])
            if v["状态"] == "摆出":
                found = outcome["宽高"]
        counts = Counter(r["结论"] for r in entry["逐宽高"])
        entry.update(已验=dict(counts), 较小见证=found)
        if found:
            entry["结论"] = "有较小框"
        elif not counts["没结论"] and len(entry["逐宽高"]) == entry["候选尺寸"]:
            entry["结论"] = "现框已证面积最小"
    output(file, data)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name", nargs="+")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=5)
    ap.add_argument("--merge-cache", action="store_true", help="并入加时实物或否证")
    a = ap.parse_args()
    for n in a.name:
        if a.merge_cache:
            reconcile(a.root, n)
        else:
            scan(a.root, n, a.seconds)
