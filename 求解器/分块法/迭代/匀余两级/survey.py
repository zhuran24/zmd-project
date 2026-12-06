"""冷测或按完整合同与真实边段复用，保留候选与独立复验所需原件。"""

from concurrent.futures import ProcessPoolExecutor
from time import monotonic
from pathlib import Path
import subprocess
from shared import (
    Block,
    OK,
    RUN,
    certify_one,
    check,
    decode,
    demand_rows,
    ports,
    problem,
    read,
    solve,
    write,
)
from routes import account
from core_leaf import straight
from census import native, bounded
from common import FixtureFailure, InvalidCandidate, SearchMiss
from contracts import shape_counts, normalized, key
from base import packing
from validation import flatten
from collections import Counter


def same(q, s, other, t):
    return normalized(q, True) == normalized(other, True) and sorted(
        s, key=key
    ) == sorted(t, key=key)


def test_leaf(args):
    i, row, seg, folder, sec, seed = args
    d = folder / f"叶{i:02d}"
    q = row["合同"]
    start = monotonic()
    write(d / "题目.json", q)
    write(d / "segments.json", seg)
    r = dict(i=i, source=str(d.relative_to(RUN)), seed=seed, **account(row))
    try:
        area = bounded(native, 3)(q, seg, d / "原生", seed)
        r.update(witness="原生", area=area, native="零步通过")
    except (
        SearchMiss,
        InvalidCandidate,
        FixtureFailure,
        subprocess.TimeoutExpired,
        IndexError,
    ) as err:
        r["native"] = (
            type(err).__name__
            if isinstance(err, subprocess.TimeoutExpired)
            else str(err)
        )
    r["native_s"] = monotonic() - start
    if "核心" in q:
        v = straight(q, seg, d / "核心精确")
        r.update(
            witness="核心精确",
            area=v["area"],
            exact=v["exact"],
            core_seconds=v["seconds"],
        )
        if folder.parent.name == "最终冷核":
            from hint import hint

            free = Block(q, False, True)
            ports(free, seg)
            hint(free, read(d / "核心精确" / "见证.json"))
            s, rec = solve(free.m, sec, 1, seed)
            r["free_core"] = rec
            if rec["status"] in OK:
                bodies, nets, _ = decode(free, s)
                try:
                    r["free_core_area"] = certify_one(
                        q, seg, bodies, nets, d / "自由核心"
                    )
                except (InvalidCandidate, FixtureFailure) as err:
                    r["free_core_certification"] = str(err)
    else:
        t = monotonic()
        block = Block(q, False, True)
        ports(block, seg)
        r["build"] = monotonic() - t
        s, r["exact"] = solve(block.m, sec, 1, seed)
        if r["exact"]["status"] in OK:
            bodies, nets, _ = decode(block, s)
            try:
                area = certify_one(q, seg, bodies, nets, d / "精确")
                r.update(witness="精确", area=area)
            except (InvalidCandidate, FixtureFailure) as err:
                r["certification"] = str(err)
    r["result"] = (
        "零步通过"
        if "witness" in r
        else ("验收未过" if r["exact"]["status"] in OK else r["exact"]["status"])
    )
    r["seconds"] = monotonic() - start
    write(d / "结果.json", r)
    return r


def attempt_join(flat, rows, folder):
    from assemble import join, Rejected

    qs = [r["合同"] for r in flat["块"]]
    p = problem(70)
    for field in ("核心", "空地"):
        p[field] = next(q[field] for q in qs if field in q)
    seen = [read(RUN / r["source"] / r["witness"] / "见证.json") for r in rows]
    try:
        join(p, qs, seen, folder / "拼图")
    except (AssertionError, StopIteration, Rejected, FixtureFailure) as err:
        return dict(passed=False, reason=str(err) or "接缝未配对")
    return dict(passed=True)


def survey(bundle, folder, previous=(), jobs=9, seed=317):
    start = monotonic()
    flat, audit = flatten(bundle)
    write(folder / "层级.json", bundle)
    write(folder / "全厂.json", flat)
    write(folder / "核验.json", audit)
    rows = []
    args = []
    for i, (r, seg) in enumerate(zip(flat["块"], flat["segments"])):
        seen = previous[i] if previous else None
        if seen:
            d = RUN / seen["source"]
            if same(read(d / "题目.json"), read(d / "segments.json"), r["合同"], seg):
                rows.append(seen)
                continue
        rows.append(None)
        args.append((i, r, seg, folder / "普查", 25, seed + i))
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        for t in pool.map(test_leaf, args):
            rows[t["i"]] = t
    summary = summary_of(rows)
    summary.update(
        seconds=monotonic() - start, retested=[a[0] for a in args], leaves=rows
    )
    if summary["passed"] == len(rows):
        summary["join"] = attempt_join(flat, rows, folder)
    write(folder / "普查.json", summary)
    return summary


def summary_of(rows):
    passed = [r for r in rows if "witness" in r]
    return dict(
        count=len(rows),
        passed=len(passed),
        machines=sum(r["n"] for r in passed),
        status=dict(Counter(r["result"] for r in rows)),
        area=dict(sum((Counter(r["area"]) for r in passed), Counter())),
    )


def recheck(args):
    r, seg, q, d = args
    src = RUN / r["source"] / r["witness"]
    candidate = read(src / "候选.json")
    trial = (
        read(src / "试题.json")
        if (src / "试题.json").exists()
        else read(src.parent / "题目.json")
    )
    check(normalized(trial, True) == normalized(q, True), "试箱改变合同")
    nets = [
        (a, b, it, rt, list(map(tuple, path)))
        for a, b, it, rt, path in candidate["nets"]
    ]
    area = certify_one(trial, seg, candidate["bodies"], nets, d)
    check(area == r["area"], "复验面积")
    return area
