"""从原叶、物料和边段重建每条冲突子句，再验证上层的全域穷尽。"""

import argparse
import json
from leaf import RUN, output, read
from contracts import external_work
from 格组 import Slots
from model import Block, cp
from plans import segments


def verify(root, n, seconds):
    base = root / n / "基本"
    rows = list(map(json.loads, (base / "尝试.jsonl").read_text().splitlines()))
    for row in rows:
        if row["结果"] != "公共边格组证无解":
            continue
        d = base / row["目录"]
        p = read(d / "提案.json")
        master = Slots(p, {})
        checked = []
        for a in row["对格"]:
            assert a["结果"] == "证无解"
            k = a["挡叶"]
            sig = a["回话"]
            q = master.contract(p["叶"][k], sig)
            b = Block(q, False, True, False, False)
            for side, io, it, lo, hi, nr in segments(p, k):
                flags = [
                    z
                    for ids, c, di, way, tag, z in b.pins
                    if b.p["过界带"][ids[0]]["货"] == it
                    and "上右下左"[di] == side
                    and way == io
                    and lo <= c[di % 2] - q["框"][di % 2] <= hi
                ]
                b.m.add(sum(flags) == nr)
            s = cp.CpSolver()
            s.parameters.max_time_in_seconds = seconds
            s.parameters.num_workers = 1
            st = s.solve(b.m)
            checked.append(dict(叶=k, CP=s.status_name(st), 格数=len(sig)))
            if st == cp.INFEASIBLE:
                master.cut(k, sig)
            elif st in (cp.FEASIBLE, cp.OPTIMAL):
                raise AssertionError((d, k, sig))
        status, _ = master.ask()
        output(
            d / "格组独立复证.json",
            dict(子句=checked, 主问题=status, 全部复证=status == "INFEASIBLE"),
        )
        print(n, row["目录"], len(checked), status, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name", nargs="+")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=15)
    a = ap.parse_args()
    for n in a.name:
        verify(a.root, n, a.seconds)
