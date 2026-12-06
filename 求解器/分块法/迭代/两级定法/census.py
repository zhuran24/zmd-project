"""对整个方案冷建每一叶的原生与精确模型，按真实邻叶和货速约束接口。"""

import argparse
import os
import subprocess
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import monotonic
from base import (
    HERE,
    RUN,
    OK,
    SIDES,
    problem,
    read,
    write,
    rect_cells,
    body_area,
    geometry,
    edge,
    verify,
    packing,
    validate_contract,
    solve,
)
from contracts import shape_counts
from model import Block, roles
from exact import decode
from certify import certify
from fixture_retry import mixed_fixture
from common import InvalidCandidate, FixtureFailure, SearchMiss, SIM
from network import network, save_state, solution
from placement import positions
from checks import flatten, segment_rows, check

sys.path.insert(0, str(HERE.parent / "树表"))
from fixture_budget import bounded


def ports(block, segments):
    q = block.p
    for r in segments:
        d = SIDES.index(r["side"])
        tag = block.tags[(r["item"], r["rate"])]
        allowed = set(r["slots"])
        vs = [
            v
            for _, c, side, io, label, v in block.pins
            if (side, io, label) == (d, r["io"], tag)
            and c[d % 2] - q["框"][d % 2] in allowed
        ]
        block.m.add(sum(vs) == r["n"])


def measured(q, seen, bodies, nets):
    types = Counter(p["种类"][0] for p in seen["施工清单"]["施工"])
    fixed = Counter()
    for k, (_, _, w, h) in geometry(q):
        fixed[k] += w * h
    through, other = set(), set()
    for a, b, it, rate, path in nets:
        dest = through if all(bodies[i].get("virtual") for i in (a, b)) else other
        dest.update(map(tuple, path[1:-1]))
    area = q["框"][2] * q["框"][3]
    r = dict(
        框面积=area,
        机身=body_area(q),
        墙口=fixed["仓库取货口"],
        核心=fixed["协议核心"],
        空地=fixed["禁放区"],
        带=types["传送带"],
        桥=types["桥接器"],
        分汇=types["分流器"] + types["汇流器"],
        桩=4 * types["供电桩"],
    )
    r["碎空"] = area - sum(r.values()) + area
    r["只供路过"] = len(through - other)
    check(
        r["碎空"] >= 0
        and r["只供路过"] <= r["带"] + r["桥"]
        and seen["静态检查"]["占用格"] == area - r["碎空"] - r["空地"],
        "实物占格与正式模拟器不合",
    )
    return r


def certify_one(q, segments, bodies, nets, d):
    d.mkdir(parents=True, exist_ok=True)
    direct = {bodies[b]["pin"] for a, b, _, _, path in nets if len(path) == 2}
    seen = certify(
        q,
        False,
        bodies,
        nets,
        d,
        10,
        317,
        allow_fixture_corners=True,
        make_fixture=lambda p, pins, seed: bounded(mixed_fixture, 2)(p, pins, direct),
    )
    for r in segments:
        hits = sum(
            (pin["边"], pin["向"], pin["货"], pin["速"])
            == (r["side"], r["io"], r["item"], r["rate"])
            and pin["格"] in r["slots"]
            for pin in seen["实际格位"]
        )
        check(hits == r["n"], "见证货速实段不合")
    sim = subprocess.run(
        [SIM, d / "sealed.json", "--走", "0"],
        capture_output=True,
        check=True,
        timeout=10,
    )
    import json

    data = json.loads(sim.stdout)
    check(len(data["摆件"]) == len(read(d / "sealed.json")["施工"]), "复验摆件数")
    write(d / "模拟器零步.json", data)
    write(d / "见证.json", seen)
    write(d / "候选.json", dict(bodies=bodies, nets=nets))
    return measured(q, seen, bodies, nets)


def sampled(q, segments):
    from scipy.optimize import linear_sum_assignment

    requests = [r for r in segments for _ in range(r["n"])]
    rows = []
    if requests:
        opts = [{edge(q["框"], r["side"], t): t for t in r["slots"]} for r in requests]
        cells = sorted(set().union(*opts))
        costs = [
            [
                (
                    abs(
                        options[c]
                        - (requests[i]["slots"][0] + requests[i]["slots"][-1]) / 2
                    )
                    if c in options
                    else float("inf")
                )
                for c in cells
            ]
            for i, options in enumerate(opts)
        ]
        try:
            ix, js = linear_sum_assignment(costs)
        except ValueError as err:
            raise SearchMiss("临时钉格无法各占一格") from err
        if len(ix) != len(requests):
            raise SearchMiss("临时钉格容量")
        for i, j in zip(ix, js):
            r = requests[i]
            rows.append(
                dict(
                    边=r["side"],
                    向=r["io"],
                    货=r["item"],
                    速=r["rate"],
                    格=opts[i][cells[j]],
                )
            )
    return dict(q, 过界带=rows)


def native(q, seg, d, seed, variant=0):
    trial = sampled(q, seg)
    d.mkdir(parents=True, exist_ok=True)
    write(d / "试题.json", trial)
    units, nets, fixed = network(trial, False, seed, variant)
    x, y, w, h = q["框"]
    positions(dict(plot=[x, y, x + w - 1, y + h - 1]), units, nets, fixed, seed, 0.25)
    mats = save_state(d / "起点", trial, units, nets)
    router = (
        Path(os.environ.get("LOWER_BUILD_DIR", Path.home() / "zmd-work/build/下层"))
        / "bin/router"
    )
    run = subprocess.run(
        [
            router,
            d / "起点",
            d / "route",
            str(seed),
            "0.55",
            "8",
            "0.25",
            "0",
            "0",
            "fit",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=2,
        env=dict(os.environ, REAL_REPAIR="1"),
    )
    if run.returncode:
        raise RuntimeError("原生 router 退出 " + str(run.returncode))
    state = d / "route.best.state"
    if not state.exists():
        raise SearchMiss("原生未取得候选")
    bodies, nets = solution(state, trial, units, mats)
    return certify_one(trial, seg, bodies, nets, d)


def one(args):
    i, row, seg, folder, sec = args
    d = folder / f"叶{i:02d}"
    q = row["合同"]
    validate_contract(q)
    write(d / "题目.json", q)
    write(d / "segments.json", seg)
    start = monotonic()
    r = dict(
        i=i,
        frame=q["框"],
        machines=sum(q["规格"].values()),
        shapes=shape_counts(q),
        facilities=[name for name in ("核心", "空地") if name in q],
        ports=len(q["过界带"]),
    )
    ins = Counter((p["货"], p["速"]) for p in q["过界带"] if p["向"] == "进")
    demand = Counter()
    for _, n, labels, _, _ in roles(q):
        for tag in labels:
            demand[tag] += n
    from base import demand_rows

    demand.update(demand_rows(q.get("核心", {}).get("收货", [])))
    r["transit"] = sum((ins - demand).values())
    r["net_space"] = (
        q["框"][2] * q["框"][3]
        - body_area(q)
        - sum(f[2] * f[3] for _, f in geometry(q))
        - 4 * row["电桩"]
    )
    try:
        area = bounded(native, 3)(q, seg, d / "原生", 317 + i)
        r.update(native="零步通过", area=area, witness="原生")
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
    t = monotonic()
    block = Block(q, False, True)
    ports(block, seg)
    r["build"] = monotonic() - t
    s, cp = solve(block.m, sec, 1, 317 + i)
    r["exact"] = cp
    if cp["status"] in OK:
        bodies, nets, _ = decode(block, s)
        try:
            area = certify_one(q, seg, bodies, nets, d / "精确")
            r.update(witness="精确", area=area)
        except (InvalidCandidate, FixtureFailure) as err:
            r["certification"] = str(err)
    r["result"] = (
        "零步通过"
        if "witness" in r
        else "验收未过" if cp["status"] in OK else cp["status"]
    )
    if "area" not in r:
        r["packing"] = packing(*q["框"][2:], r["shapes"], row["电桩"], 0.25)
    r["total"] = monotonic() - start
    write(d / "结果.json", r)
    return r


def census(flat, cap, folder, sec=22, jobs=6):
    verify(problem(70), flat, cap, len(flat["块"]))
    seg = segment_rows(flat)
    if "segments" in flat:
        check(seg == flat["segments"], "持久分段与实边不符")
    args = [(i, q, seg[i], folder, sec) for i, q in enumerate(flat["块"])]
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        rows = list(pool.map(one, args))
    area = sum((Counter(r["area"]) for r in rows if "area" in r), Counter())
    summary = dict(
        count=len(rows),
        status=Counter(r["result"] for r in rows),
        area=area,
        leaves=rows,
    )
    if all("witness" in r for r in rows):
        from assemble import join, Rejected

        parent = problem(70)
        contracts = [row["合同"] for row in flat["块"]]
        for name in ("核心", "空地"):
            parent[name] = next(q[name] for q in contracts if name in q)
        seen = [
            read(folder / f"叶{r['i']:02d}" / r["witness"] / "见证.json") for r in rows
        ]
        try:
            join(parent, contracts, seen, folder / "拼图")
        except (AssertionError, StopIteration, Rejected, FixtureFailure) as err:
            summary["join"] = dict(
                passed=False, reason=str(err) or "自由实物的接缝格位未对齐"
            )
        else:
            summary["join"] = dict(passed=True)
    write(folder / "汇总.json", summary)
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("plan")
    ap.add_argument("--jobs", type=int, choices=range(1, 13), default=6)
    ap.add_argument("--seconds", type=int, choices=range(20, 31), default=22)
    ap.add_argument("--cap", type=int, choices=(6, 8), required=True)
    a = ap.parse_args()
    path = (RUN / a.plan).resolve()
    check(path.is_relative_to(RUN.resolve()), "路径")
    if path.name == "层级.json":
        bundle = read(path)
        check(a.cap == bundle["cap"], "叶上限")
        flat, _ = flatten(bundle)
    else:
        flat = read(path)
    print(census(flat, a.cap, path.parent / "普查", a.seconds, a.jobs)["status"])
