"""共享题面、计时、分段与正式验收接口。"""

import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path
from time import monotonic

HERE = Path(__file__).resolve().parent
ITER = HERE.parent
BASE = ITER.parent
ROOT = BASE.parents[1]
RUN = Path.home() / "zmd-work/runs/分块迭代-大块先摆后连"
BUILD = Path.home() / "zmd-work/build/大块先摆后连"
sys.path[:0] = [str(ITER / "上层定法"), str(ITER), str(BASE / "精确块")]
from layout import Layout, partition
from allocation import Allocation
from data import walls
from contracts import (
    roles,
    cases,
    read,
    output,
    rect_cells,
    step,
    edge,
    SIZES,
    SPECS,
    SIDES,
    SHAPE,
    SIZES3,
    demand_rows,
    shape_counts,
    area_account,
    validate_contract,
    geometry,
    key,
)
from model import Block, cp
from problem import core_options
from common import SIM, InvalidCandidate, FixtureFailure
from exact import decode
from certify import certify
from fixture_retry import mixed_fixture

sys.path.append(str(ITER / "树表"))
from fixture_budget import bounded

sys.path.insert(0, str(HERE))

OK = {"OPTIMAL", "FEASIBLE"}


def solve(model, end, seed=317, workers=1, first=False):
    s = cp.CpSolver()
    s.parameters.num_workers = workers
    s.parameters.random_seed = seed
    s.parameters.stop_after_first_solution = first
    left = end - monotonic()
    if left <= 0:
        return s, "UNKNOWN"
    s.parameters.max_time_in_seconds = left
    code = s.solve(model)
    if code == cp.MODEL_INVALID:
        raise ValueError(model.validate())
    return s, s.status_name(code)


def log(path, **entry):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def face(rect, d):
    return [(edge(rect, SIDES[d], t), d) for t in range(rect[3 if d % 2 else 2])]


def pose_rect(book, pose):
    name, x, y, d = pose
    a, b = SIZES[book[name][3]["kind"]]
    return (x, y, b, a) if d % 2 else (x, y, a, b)


def rolebook(q):
    return {k: (n, ins, outs, fields) for k, n, ins, outs, fields in roles(q)}


def sections(q, seg=None):
    if seg is not None:
        return seg
    counts = Counter(
        (r["边"], r["向"], r["货"], r["速"], r.get("格")) for r in q["过界带"]
    )
    return [
        dict(
            side=s,
            io=io,
            item=t,
            rate=v,
            n=n,
            slots=(
                [k] if k is not None else list(range(q["框"][3 if s in "左右" else 2]))
            ),
            peer=None,
        )
        for (s, io, t, v, k), n in counts.items()
    ]


def trace_segments(q, seg, seen):
    for r in seg:
        n = sum(
            (p["边"], p["向"], p["货"], p["速"])
            == (r["side"], r["io"], r["item"], r["rate"])
            and p["格"] in r["slots"]
            for p in seen["实际格位"]
        )
        if n != r["n"]:
            raise ValueError("见证越过了合同指定段")


def seal(q, seg, bodies, nets, dest, end):
    dest.mkdir(parents=True, exist_ok=True)
    direct = {bodies[b]["pin"] for a, b, _, _, path in nets if len(path) == 2}
    seconds = max(0.01, min(3, end - monotonic()))
    seen = certify(
        q,
        False,
        bodies,
        nets,
        dest,
        seconds,
        317,
        allow_fixture_corners=True,
        make_fixture=lambda p, pins, seed: bounded(mixed_fixture, seconds)(
            p, pins, direct
        ),
    )
    trace_segments(q, seg, seen)
    output(dest / "见证.json", seen)
    return seen
