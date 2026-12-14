#!/usr/bin/env python3
from collections import defaultdict
from time import monotonic
import sys

sys.dont_write_bytecode = True
from config import output, read
from irregular import validate, occupancy, FIELDS
from model import Block, cp
from common import step, direction, cells
from seal import certify_exact
from hint import hint


def _prune_redundant_poles(b, active_poles, active_bodies):
    """Prune redundant new poles not needed to power any active machine or box."""
    if not active_poles:
        return set()
    need_rects = []
    for u in active_bodies:
        if "spec" in u or "box" in u:
            cs = list(cells(u))
            xs = [pt[0] for pt in cs]
            ys = [pt[1] for pt in cs]
            rx, ry = min(xs), min(ys)
            rw, rh = max(xs) - rx + 1, max(ys) - ry + 1
            if any(
                rx - 6 <= px <= rx + rw + 4 and ry - 6 <= py <= ry + rh + 4
                for px, py in b.existing
            ):
                continue
            need_rects.append((rx, ry, rw, rh))
    if not need_rects:
        return set()
    frame_cells = set(b.grid)

    def covers(pole, rect):
        px, py = pole
        rx, ry, rw, rh = rect
        return rx - 6 <= px <= rx + rw + 4 and ry - 6 <= py <= ry + rh + 4

    uncovered = set(range(len(need_rects)))
    chosen = set()
    remaining = list(active_poles)
    while uncovered and remaining:
        # Prefer interior poles over straddling/exterior poles on ties, then max coverage.
        best = max(
            remaining,
            key=lambda pt: (
                sum(1 for idx in uncovered if covers(pt, need_rects[idx])),
                sum(
                    (pt[0] + dx, pt[1] + dy) in frame_cells
                    for dx in (0, 1)
                    for dy in (0, 1)
                ),
            ),
        )
        hit = {idx for idx in uncovered if covers(best, need_rects[idx])}
        if not hit:
            break
        chosen.add(best)
        uncovered -= hit
        remaining.remove(best)
    return chosen


def decode(b, solver, *, prune_poles=True):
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
    raw_poles = [(x, y) for (x, y), v in b.poles.items() if val(v)]
    keep_poles = (
        _prune_redundant_poles(b, raw_poles, bodies)
        if prune_poles and b.power_mode in ("relaxed_shared_pool", "fixed_shared")
        else set(raw_poles)
    )
    for x, y in raw_poles:
        if (x, y) in keep_poles:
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

    arc_colors = {}
    for (a_key, tag), z in b.color.items():
        if val(z):
            arc_colors[a_key] = labels[tag]

    used = set()
    for (a, c), idx in starts.items():
        path = [a, c]
        d = direction(a, c)
        if (a, c) in ends:
            if (a, d) in arc_colors:
                item, q = arc_colors[a, d]
            elif (a, d % 2) in b.layers:
                item, q = labels[val(b.layers[a, d % 2])]
            else:
                item, q = labels[val(b.layers[c, d % 2])]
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
    order=False,
    direct=False,
    outside=False,
    minimize=False,
    witness=None,
    pin=False,
    workers=8,
    *,
    direct_mode=None,
    allow_boundary_bridge=None,
    power_mode=None,
    certify_mode="auto",
):
    validate(p)
    t = monotonic()
    b = Block(
        p,
        order,
        direct,
        outside,
        minimize,
        direct_mode=direct_mode,
        allow_boundary_bridge=allow_boundary_bridge,
        power_mode=power_mode,
    )
    if witness is not None:
        hint(b, read(witness))
    res = dict(
        变量数=len(b.m.proto.variables),
        约束数=len(b.m.proto.constraints),
        建模秒=round(monotonic() - t, 4),
        时限秒=seconds,
        线程=workers,
        机器顶线=b.direct_out,
        直连模式=b.direct_mode,
        公共边桥=b.allow_boundary_bridge,
        供电模式=b.power_mode,
        框外供电=b.outside,
        最少占格=minimize,
        处理圈="次序" if order else "删圈",
    )
    if pin:
        res["钉原摆法"] = True
    if work is not None:
        output(work / "model.json", res)
    s = cp.CpSolver()
    s.parameters.fix_variables_to_their_hinted_value = pin
    s.parameters.num_workers = workers
    s.parameters.max_time_in_seconds = seconds
    t = monotonic()
    st = s.solve(b.m)
    res.update(求解秒=round(monotonic() - t, 4), CP=s.status_name(st))
    if st in (cp.OPTIMAL, cp.FEASIBLE):
        bodies, nets, removed = decode(b, s, prune_poles=not pin)
        if work is not None:
            output(work / "candidate.json", dict(bodies=bodies, nets=nets))
        res.update(删除运输轴数=removed)
        use_memory = (
            certify_mode == "memory"
            or work is None
            or FIELDS.intersection(p)
            or b.power_mode in ("relaxed_ignore", "relaxed_shared_pool")
        )
        if use_memory and certify_mode != "sim":
            res["静态检查"] = occupancy(
                p,
                bodies,
                nets,
                power_mode=b.power_mode,
                direct_mode=b.direct_mode,
                allow_boundary_bridge=b.allow_boundary_bridge,
            )
        else:
            res.update(
                certify_exact(
                    p,
                    bodies,
                    nets,
                    work,
                    b.direct_out,
                    b.outside,
                    direct_mode=b.direct_mode,
                    power_mode=b.power_mode,
                    allow_boundary_bridge=b.allow_boundary_bridge,
                )
            )
        if minimize:
            transport = {c for *_, path in nets for c in path[1:-1]}
            juncs = sum(
                u["active"] and u["kind"] in ("分流器", "汇流器") for u in bodies
            )
            pole_cost = (
                4
                * sum(
                    u["active"] and u["kind"] == "供电桩"
                    for u in bodies
                )
                if b.power_mode in ("self_contained", "fixed_shared")
                else 0
            )
            cost = len(transport) + juncs + pole_cost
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
    if work is not None:
        output(work / "exact.json", res)
    return res


if __name__ == "__main__":
    from cli import main

    main()
