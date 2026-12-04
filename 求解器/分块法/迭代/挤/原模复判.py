"""只用原精确块模型冷复判新增的无格否证，不读取叶缓存结论。"""

import argparse
import json
from leaf import RUN, read, output
from contracts import external_work
from model import Block, cp


def verify(root, name, seconds):
    base = root / name / "基本"
    last = json.loads((base / "接受.jsonl").read_text().splitlines()[-1])
    target = root / name / "终局诊断" / last["目录"]
    for z in read(target / "加时定边.json"):
        for r in z["叶结论"]:
            d = root / r["证据"]
            result = read(d / "结果.json")
            if not result.get("逐货补强") or r["结果"] != "证无解":
                continue
            q = read(d / "题目.json")
            b = Block(q, False, True, False, False)
            s = cp.CpSolver()
            s.parameters.num_workers = 1
            s.parameters.max_time_in_seconds = seconds
            st = s.solve(b.m)
            assert st not in (cp.FEASIBLE, cp.OPTIMAL)
            output(
                target / "原模复判" / d.name / "结果.json",
                dict(
                    动作=z["动作"],
                    叶=r["叶"],
                    题面=r["证据"],
                    CP=s.status_name(st),
                    时限=seconds,
                    求解秒=s.wall_time,
                ),
            )
            print(name, r["叶"], s.status_name(st), s.wall_time, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=600)
    a = ap.parse_args()
    verify(a.root, a.name, a.seconds)
