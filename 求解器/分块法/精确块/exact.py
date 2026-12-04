#!/usr/bin/env python3
import argparse
from collections import defaultdict
from time import monotonic
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from config import external_work, output, read
from irregular import validate, occupancy, FIELDS
from model import Block, cp
from common import step, direction
from seal import certify_exact
from hint import hint


def decode(b, solver):
    val = solver.value
    bodies, nets, starts, ends = [], [], {}, {}
    labels = {v: k for k, v in b.tags.items()}

    def body(row):
        bodies.append(dict(row, active=True))
        return len(bodies) - 1

    for v, row, src, dst in b.places:
        if not val(v):
            continue
        i = body(row)
        for group, target in ((src, starts), (dst, ends)):
            for (c, d), z in group:
                if val(z):
                    target[c, step(c, d)] = i
    for (x, y), v in b.poles.items():
        if val(v):
            body(dict(kind="供电桩", name=f"桩{x},{y}", x=x, y=y, d=0))
    counts = defaultdict(int)
    for ids, c, d, io, label, v in b.pins:
        if val(v):
            key = tuple(ids)
            i = ids[counts[key]]
            counts[key] += 1
            n = step(c, d)
            idx = body(
                dict(
                    kind="边口", name=f"界{i}", x=n[0], y=n[1], d=d, pin=i, virtual=True
                )
            )
            if io == "进":
                starts[n, c] = idx
            else:
                ends[c, n] = idx
    used = set()
    for (a, c), idx in starts.items():
        path = [a, c]
        d = direction(a, c)
        if (a, c) in ends:
            item, q = labels[val(b.layers[a, d % 2])]
            nets.append((idx, ends[a, c], item, q, path))
            continue
        item, q = labels[val(b.layers[c, d % 2])]
        while True:
            layer = d % 2 if val(b.bridge[c]) else 2
            assert (c, layer) not in used
            used.add((c, layer))
            if not val(b.bridge[c]):
                (d,) = [e for e in range(4) if val(b.arc[c, e])]
            n = step(c, d)
            path.append(n)
            if (c, n) in ends:
                nets.append((idx, ends[c, n], item, q, path))
                break
            c = n
    assert len(nets) == len(ends)
    removed = sum(val(b.belt[c]) + 2 * val(b.bridge[c]) for c in b.grid) - len(used)
    return bodies, nets, removed


def solve(
    p,
    work,
    seconds,
    order,
    direct=False,
    outside=False,
    minimize=False,
    witness=None,
    pin=False,
    workers=8,
):
    validate(p)
    t = monotonic()
    b = Block(p, order, direct, outside, minimize)
    if witness is not None:
        hint(b, read(witness))
    res = dict(
        变量数=len(b.m.proto.variables),
        约束数=len(b.m.proto.constraints),
        建模秒=round(monotonic() - t, 4),
        时限秒=seconds,
        线程=workers,
        机器顶线=direct,
        框外供电=b.outside,
        最少占格=minimize,
        处理圈="次序" if order else "删圈",
    )
    if pin:
        res["钉原摆法"] = True
    output(work / "model.json", res)
    s = cp.CpSolver()
    s.parameters.fix_variables_to_their_hinted_value = pin
    s.parameters.num_workers = workers
    s.parameters.max_time_in_seconds = seconds
    t = monotonic()
    st = s.solve(b.m)
    res.update(求解秒=round(monotonic() - t, 4), CP=s.status_name(st))
    if st in (cp.OPTIMAL, cp.FEASIBLE):
        bodies, nets, removed = decode(b, s)
        output(work / "candidate.json", dict(bodies=bodies, nets=nets))
        res.update(删除运输轴数=removed)
        if FIELDS.intersection(p):
            res["静态检查"] = occupancy(p, bodies, nets)
        else:
            res.update(certify_exact(p, bodies, nets, work, direct, outside))
        if minimize:
            transport = {c for *_, path in nets for c in path[1:-1]}
            cost = len(transport) + 4 * sum(
                u["active"] and u["kind"] == "供电桩" and not b.outside for u in bodies
            )
            res.update(附加占格上界=cost, 占格上界=res["静态检查"]["占用格"])

        res["状态"] = "摆出"
    elif st == cp.INFEASIBLE:
        res["状态"] = "钉位不符" if pin else "证无解"
    elif st == cp.UNKNOWN:
        res["状态"] = "超时"
    else:
        raise RuntimeError(res)
    if minimize and st in (cp.OPTIMAL, cp.FEASIBLE, cp.UNKNOWN):
        from math import ceil

        res["CP下界"] = ceil(s.best_objective_bound)
        res["计数下界"] = b.cost_floor
        res["附加占格下界"] = max(res["CP下界"], b.cost_floor)
        if "附加占格上界" in res:
            assert res["附加占格下界"] <= res["附加占格上界"]
    output(work / "exact.json", res)
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("problem", type=Path)
    ap.add_argument("work", type=Path)
    ap.add_argument("--seconds", type=float, default=600)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--order", action="store_true")
    ap.add_argument("--direct", action="store_true")
    ap.add_argument("--outside", action="store_true")
    ap.add_argument("--minimize", action="store_true")
    witness = ap.add_mutually_exclusive_group()
    witness.add_argument("--hint", type=Path)
    witness.add_argument("--pin", type=Path, help="将见证钉死做阳性自检")
    a = ap.parse_args()
    a.work = external_work(a.work)
    if a.seconds <= 0 or a.workers < 1:
        ap.error("求解时限与线程数必须为正数")
    a.work.mkdir(parents=True, exist_ok=True)
    r = solve(
        read(a.problem),
        a.work,
        a.seconds,
        a.order,
        a.direct,
        a.outside,
        a.minimize,
        a.pin or a.hint,
        bool(a.pin),
        a.workers,
    )
    print(*(r[k] for k in ("状态", "变量数", "约束数", "建模秒", "求解秒")))
