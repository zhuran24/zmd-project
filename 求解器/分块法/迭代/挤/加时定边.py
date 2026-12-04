"""把终点每一刀仍未判的放格叶单独加时；仅实际得到的 CP 结论回填诊断。"""

import argparse
import json
from leaf import RUN, output, read, run
from contracts import external_work
from plans import cuts
from fit import same


def extend(root, n, seconds):
    base = root / n / "基本"
    last = json.loads((base / "接受.jsonl").read_text().splitlines()[-1])
    p = read(base / last["目录"] / "分法.json")
    d = root / n / "终局诊断" / last["目录"]
    results = []
    for label, t in cuts(p):
        leaf = []
        for k, q in t["叶"].items():
            if same(p, t, k):
                continue
            r, _ = run(root, d / "加时叶调用.jsonl", k, q, seconds)
            leaf.append(dict(叶=k, 结果=r["状态"], CP=r["CP"], 证据=r["记录"]))
            if r["状态"] == "证无解":
                break
        results.append(dict(动作=label, 宽高=t["父"]["框"][2:], 叶结论=leaf))
        output(d / "加时定边.json", results)
        print(n, label, [(v["叶"], v["结果"]) for v in leaf], flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=500)
    a = ap.parse_args()
    extend(a.root, a.name, a.seconds)
