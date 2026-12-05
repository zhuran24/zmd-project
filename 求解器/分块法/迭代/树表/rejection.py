"""从失败轮的净施工反查当时实际用的逐叶见证，数接缝串出的运输闭环。"""

import argparse
from collections import defaultdict
import subprocess
from grouping import read, output
from contracts import external_work
from leaf import translate
from measure import rows, trace_whole
from common import SIM


def recover(root, name, index):
    base = root / name
    d = base / f"轮-{index:05d}"
    p = read(d / "提案.json")
    physical = read(d / "施工.json")["施工"]
    choices = defaultdict(set)
    for f in ("叶调用.jsonl", "查表.jsonl"):
        for r in rows(d / f):
            if r.get("结果", r.get("状态")) == "摆出":
                choices[r["叶"]].add(r["记录"])
    matched = {}
    references = {}
    for k, q in p["叶"].items():
        x, y, w, h = q["框"]
        pieces = [
            u
            for u in physical
            if x <= u["位置"][0] < x + w and y <= u["位置"][1] < y + h
        ]
        for ref in sorted(choices[k]):
            rq = read(root / ref / "题目.json")
            s = translate(read(root / ref / "见证.json"), rq["框"], q["框"])
            if s["施工清单"]["施工"] == pieces:
                matched[k] = s
                references[k] = ref
                break
    return p, matched, references


def inspect(root, name, index):
    base = root / name
    d = base / f"轮-{index:05d}"
    p, matched, references = recover(root, name, index)
    result = dict(轮=index, 框=p["父"]["框"], 匹配叶=references)
    if len(matched) == len(p["叶"]):
        trace = trace_whole(p, matched)
        result.update(整段线路数=len(trace["整段线路"]), 孤立运输环=trace["孤立运输环"])
    for source in ("施工", "封口"):
        check = subprocess.run(
            [SIM, d / (source + ".json"), "--走", "0"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        result[source + "零步"] = dict(
            返回码=check.returncode, 错误=check.stderr.decode().strip()
        )
    dest = base / "退回重放" / f"{index:05d}.json"
    output(dest, result)
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=external_work)
    ap.add_argument("case")
    ap.add_argument("round", type=int)
    a = ap.parse_args()
    print(inspect(a.root, a.case, a.round))
