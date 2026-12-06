"""从核心轴、货速和实际邻接段匹配直通道，再用完整精确块验证。"""

from collections import Counter
from time import monotonic
from scipy.optimize import linear_sum_assignment
from shared import (
    Block,
    OK,
    SIDES,
    RUN,
    solve,
    problem,
    ports,
    edge,
    step,
    decode,
    certify_one,
    write,
    demand_rows,
)


def margins(q):
    x, y, w, h = q["框"]
    X, Y = q["核心"]["位置"]
    return X - x, Y - y, x + w - X - 9, y + h - Y - 9


def straight(q, segments, folder):
    start = monotonic()
    core = q["核心"]
    rect = [*core["位置"], 9, 9]
    block = Block(q, False, True)
    ports(block, segments)
    active = set()
    for side in SIDES:
        d = SIDES.index(side)
        output = side in core["出矿轴"]
        requests = [r for r in segments if r["side"] == side for _ in range(r["n"])]
        if not requests:
            continue
        axis = d % 2
        ts = [1, 4, 7] if output else [1, 2, 3, 4, 5, 6, 7]
        costs = []
        for r in requests:
            if (r["io"] == "出") != output:
                raise ValueError("核心端口轴冲突")
            costs.append(
                [
                    (
                        abs(t - 4)
                        if rect[axis] + t - q["框"][axis] in r["slots"]
                        else float("inf")
                    )
                    for t in ts
                ]
            )
        rows, cols = linear_sum_assignment(costs)
        if len(rows) != len(requests):
            raise ValueError("核心直道重用")
        for j, col in zip(rows, cols):
            t = ts[col]
            pin = rect[axis] + t - q["框"][axis]
            c = edge(rect, side, t)
            path = [c]
            while c != edge(q["框"], side, pin):
                c = step(c, d)
                path.append(c)
            path.append(step(c, d))
            if not output:
                path.reverse()
            direction = d if output else (d + 2) % 4
            active.update((cell, direction) for cell in path[:-1])
            tag = block.tags[requests[j]["item"], requests[j]["rate"]]
            for cell in path[1:-1]:
                block.m.add(block.layers[cell, axis] == tag)
    for arc, v in block.arc.items():
        block.m.add(v == int(arc in active))
    for v in block.poles.values():
        block.m.add(v == 0)
    solver, rec = solve(block.m, 1, 1)
    if rec["status"] not in OK:
        raise ValueError("核心直道精确块 " + rec["status"])
    bodies, nets, _ = decode(block, solver)
    area = certify_one(q, segments, bodies, nets, folder)
    return dict(seconds=monotonic() - start, exact=rec, area=area)


def sample(w, h, axis):
    core = dict(
        problem(70)["核心"], 位置=[20 + (w - 9) // 2, 20 + (h - 9) // 2], 出矿轴=axis
    )
    src = [(r["矿"], 20) for r in core["出矿"] for _ in range(r["数"])]
    sinks = list(demand_rows(core["收货"]))
    labels = []
    for terms, sides, io in [
        (src, axis, "出"),
        (sinks, "上下" if axis == "左右" else "左右", "进"),
    ]:
        for j, (it, rate) in enumerate(terms):
            labels.append((sides[j % 2], io, it, rate))
    q = dict(
        版本=1,
        框=[20, 20, w, h],
        核心=core,
        规格={},
        过界带=[dict(边=s, 向=io, 货=it, 速=rate) for s, io, it, rate in labels],
    )
    seg = [
        dict(
            side=s,
            io=io,
            item=it,
            rate=rate,
            n=n,
            slots=list(range(h if s in "左右" else w)),
        )
        for (s, io, it, rate), n in Counter(labels).items()
    ]
    return q, seg
