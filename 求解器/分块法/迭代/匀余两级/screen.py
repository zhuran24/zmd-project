"""快筛放宽边段、供电距离和路径，但保留双方机口所需的相邻运输格。"""

from collections import defaultdict
from time import monotonic
from allocation_a import (
    SIZE,
    INS,
    OUT,
    cp,
    rect_cells,
    edge,
    step,
    SIDES,
    walls,
    geometry,
)


def screen(q, minimal=False):
    start = monotonic()
    x, y, w, h = q["框"]
    grid = rect_cells(q["框"])
    if not q["规格"]:
        return dict(status="专用叶", seconds=0)
    fixed = {c for _, f in geometry(q) for c in rect_cells(f)}
    fronts = {
        step(edge(q["框"], s, t + 1), (SIDES.index(s) + 2) % 4) for s, t, _ in walls(q)
    }
    m = cp.CpModel()
    clear = {c: m.new_bool_var("") for c in grid}
    occ = defaultdict(list)
    groups = defaultdict(int)
    for k, n in q["规格"].items():
        groups[
            SIZE[k],
            1 if minimal else sum(INS[k].values()),
            1 if minimal else sum(OUT[k].values()),
        ] += n
    for ((a, b), ni, no), n in [*groups.items(), (((2, 2), 0, 0), 1)]:
        choices = []
        for d in (range(4) if ni or no else (0,)):
            W, H = (b, a) if d % 2 else (a, b)
            for X in range(x, x + w - W + 1):
                for Y in range(y, y + h - H + 1):
                    f = (X, Y, W, H)
                    cells = rect_cells(f)
                    if cells & (fixed | fronts):
                        continue
                    tests = []
                    for direction, num, out in [
                        (d, no, True),
                        ((d + 2) % 4, ni, False),
                    ]:
                        if not num:
                            continue
                        face = [
                            step(edge(f, SIDES[direction], t), direction)
                            for t in range(H if direction % 2 else W)
                        ]
                        # 允许任意货速的机器顶线。后续换路不会使这条库存割失效。
                        direct = (
                            sum(
                                c not in grid and all(0 <= v < 70 for v in c)
                                for c in face
                            )
                            if out
                            else 0
                        )
                        opts = [clear[c] for c in face if c in grid and c not in fixed]
                        if len(opts) + direct < num:
                            break
                        if num > direct:
                            tests.append((opts, num - direct))
                    else:
                        z = m.new_bool_var("")
                        choices.append(z)
                        for c in cells:
                            occ[c].append(z)
                        for vs, need in tests:
                            m.add(sum(vs) >= need).only_enforce_if(z)
                if monotonic() - start > 0.32:
                    return dict(
                        status="UNKNOWN", stage="建模时限", seconds=monotonic() - start
                    )
        m.add(sum(choices) == n)
    for c in grid:
        m.add(clear[c] + sum(occ[c]) == int(c not in fixed))
    for c in fronts:
        m.add(clear[c] == 1)
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = max(0.001, 0.43 - (monotonic() - start))
    status = s.status_name(s.solve(m))
    return dict(status=status, seconds=monotonic() - start)


def rule(q):
    return dict(frame=q["框"], specs=q["规格"], reason="接触格必要条件证否")
