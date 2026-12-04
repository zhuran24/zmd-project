"""对逐格枚举送出的矩形集逐组调用原精确块。角色、朝向、端口、桩、带与桥均自由。"""

import argparse
import hashlib
from itertools import combinations
import json
from collections import Counter, defaultdict
from pathlib import Path
from time import monotonic
import sys

sys.dont_write_bytecode = True
from geometry import Instance, shape, rect_cells
from config import read, output, external_work
from model import Block
from stage import timed_solve
from ledger import parse_lines


def power_bound(inst, rects):
    """Even overlapping poles may all supply power in this upper bound."""
    occupied = {c for rect in rects for c in rect_cells(rect)}
    free = inst.cells - occupied
    anchors = [(x, y) for x, y in sorted(free) if rect_cells((x, y, 2, 2)) <= free]
    unreachable = [
        r
        for r in rects
        if not any(
            r[0] - 6 <= x <= r[0] + r[2] + 4 and r[1] - 6 <= y <= r[1] + r[3] + 4
            for x, y in anchors
        )
    ]
    result = dict(
        可放桩左上角=anchors,
        供电并集台数=len(rects) - len(unreachable),
        必缺电机身=unreachable,
    )
    if len(anchors) <= 12:
        # Count for the tight-case report. The union bound itself needs no subset enumeration.
        result["不重叠非空桩组"] = sum(
            all(
                abs(x - a) >= 2 or abs(y - b) >= 2
                for (x, y), (a, b) in combinations(group, 2)
            )
            for k in range(1, len(anchors) + 1)
            for group in combinations(anchors, k)
        )
    return result


def recheck(folder, work, seconds):
    logs = parse_lines(folder / "first.jsonl")
    native = [row for row in logs if row["source"] == "全域逐格装箱"]
    if not native or native[-1]["status"] != "INFEASIBLE":
        raise ValueError("输入须含已穷尽的逐格装箱记录")
    leaves = [r["rects"] for r in native if r["status"] == "FEASIBLE"]
    canonical = sorted(tuple(sorted(map(tuple, rs))) for rs in leaves)
    if len(set(canonical)) != len(canonical):
        raise ValueError("有重复矩形集")
    digest = hashlib.sha256(
        json.dumps(canonical, separators=(",", ":")).encode()
    ).hexdigest()
    p = read(folder / "problem.json")
    inst = Instance(p)
    joint = Block(p, False)
    by_rect = defaultdict(list)
    for v, u, *_ in joint.places:
        by_rect[(u["x"], u["y"], *shape(u["kind"], u["d"]))].append(v)
    work.mkdir(parents=True, exist_ok=True)
    proof = work / "原模型逐组.json"
    prior = read(proof) if proof.exists() else []
    if [r["rects"] for r in prior] != leaves[: len(prior)]:
        raise ValueError("续算的矩形集不同")
    n = sum(v[0] for v in inst.roles.values())
    for i, tile in enumerate(leaves[len(prior) :], len(prior) + 1):
        allow = set(map(tuple, tile))
        if len(allow) != n:
            raise ValueError("机身数目不符")
        m = joint.m.clone()
        t = monotonic()
        other = []
        for rect, vs in by_rect.items():
            if rect in allow:
                m.add_exactly_one(vs)
            else:
                other.extend(vs)
        # Hard-pin absent poses only. The table retains every role/rotation at each site.
        m.add(sum(other) == 0)
        _, st, sec = timed_solve(m, monotonic() + seconds, 1)
        prior.append(
            dict(
                branch=i,
                rects=tile,
                status=st,
                cp=sec,
                seconds=round(monotonic() - t, 4),
            )
        )
        output(proof, prior)
        if st in ("OPTIMAL", "FEASIBLE"):
            raise AssertionError(f"原模型在第 {i} 个矩形集给出反例")
    explanation = [
        dict(branch=i, **power_bound(inst, tile)) for i, tile in enumerate(leaves, 1)
    ]
    output(work / "供电证明.json", explanation)
    tally = Counter(r["status"] for r in prior)
    output(
        work / "结算.json",
        dict(
            groups=len(prior),
            供电并集已排除=sum(bool(row["必缺电机身"]) for row in explanation),
            sha256=digest,
            counts=dict(tally),
            seconds=sum(r["seconds"] for r in prior),
        ),
    )
    print(len(prior), dict(tally), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("work", type=Path)
    ap.add_argument("--seconds", type=float, default=30)
    a = ap.parse_args()
    recheck(a.folder, external_work(a.work), a.seconds)
