"""等分首轮的延长观测，区分每轮 5 秒截断与固定几何内层的首解速度。"""

import argparse
import json
from pathlib import Path
from allocation import Allocation
from data import RUN, problem
from experiment import SUCCESS, accept, now, solve
from layout import Layout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cap", type=int, choices=[6, 8])
    ap.add_argument("--batch", default="等分长测")
    a = ap.parse_args()
    if Path(a.batch).name != a.batch or a.batch in ("", ".", ".."):
        ap.error("需要批次名")
    p = problem(70)
    start = now()
    g = Layout(p, 38, "A1")
    coords = g.sample(317, True)
    allocation = Allocation(g, a.cap, coords)
    build = now() - start
    s, st, record = solve(allocation.m, 60, True)
    record.update(
        cuts=coords,
        build=build,
        solve_end=now() - start,
        args=dict(width=70, k=38, cap=a.cap, mode="first"),
    )
    if st in SUCCESS:
        record.update(accept(allocation, s))
    record["total"] = now() - start
    path = RUN / a.batch / f"38-{a.cap}.json"
    path.parent.mkdir(exist_ok=True)
    with path.open("x") as out:
        json.dump(record, out, ensure_ascii=False)
    print(path.name, record["status"], flush=True)


if __name__ == "__main__":
    main()
