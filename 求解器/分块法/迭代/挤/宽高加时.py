"""只领取较小宽高初扫中尚未判定的题。异形正例已经足以排除现框最小的叶停止领新题。"""

import argparse
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from leaf import RUN, read, run
from contracts import external_work


def refine(root, cases, seconds, jobs):
    targets = []
    for name, k in cases:
        last = json.loads(
            (root / name / "基本/接受.jsonl").read_text().splitlines()[-1]
        )
        d = root / name / "终局诊断" / last["目录"]
        history = [
            json.loads(z) for z in (d / "宽高叶调用.jsonl").read_text().splitlines()
        ]
        waiting = {}
        for h in history:
            if h.get("叶") != k:
                continue
            if h["结果"] == "没结论":
                q = read(root / h["记录"] / "题目.json")
                waiting[h["题号"]] = q
            else:
                waiting.pop(h["题号"], None)
        targets.extend((name, k, d, h, q) for h, q in waiting.items())
    done = set()
    guard = threading.Lock()

    def one(t):
        name, k, d, h, q = t
        with guard:
            if (name, k) in done:
                return
        r, _ = run(root, d / "宽高加时叶调用.jsonl", k, q, seconds)
        if r["状态"] == "摆出":
            with guard:
                done.add((name, k))
        print(name, k, q["框"][2:], r["状态"], flush=True)

    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(one, targets))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("case", nargs="+", help="案例/叶名")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--jobs", type=int, default=3)
    a = ap.parse_args()
    if not 1 <= a.jobs <= 12:
        ap.error("并行题数须在 1 至 12 之间")
    refine(a.root, [x.split("/", 1) for x in a.case], a.seconds, a.jobs)
