"""在比精确块宽松的题上另求 INFEASIBLE，只返回实际获得的推广证明。"""

from collections import Counter, defaultdict
from functools import lru_cache
from math import factorial

from ortools.sat.python import cp_model as cp
from contracts import SIDES, SIZES3, edge, normalized, step
from model import Block


def side_counts(p):
    c = Counter((r["边"], r["向"]) for r in p["过界带"])
    return tuple(c[s, d] for s in SIDES for d in ("进", "出"))


@lru_cache(maxsize=10000)
def anonymous(w, h, counts, edges, seconds):
    """去掉设施、货名、线路和电覆盖，只保留一座桩、机身与可用口面。"""
    m = cp.CpModel()
    cells = [(x, y) for y in range(h) for x in range(w)]
    occupants = defaultdict(list)
    mouths = defaultdict(list)
    vacant = {c: m.new_bool_var("") for c in cells}
    frame = (0, 0, w, h)
    for (a, b), count in zip(SIZES3, counts):
        if not count:
            continue
        places = []
        for d, s in enumerate(SIDES):
            A, B = (a, b) if d % 2 == 0 else (b, a)
            for x in range(w - A + 1):
                for y in range(h - B + 1):
                    shape = (x, y, A, B)
                    valid = True
                    access = []
                    outface = []
                    for outgoing, side in ((True, s), (False, SIDES[(d + 2) % 4])):
                        outer = False
                        opts = []
                        for j in range(B if side in "左右" else A):
                            c = edge(shape, side, j)
                            n = step(c, SIDES.index(side))
                            if n in vacant:
                                opts.append(vacant[n])
                            elif outgoing:
                                outface.append(c)
                                outer = True
                        if not outer:
                            access.append(opts)
                        if not opts and not outer:
                            valid = False
                    if not valid:
                        continue
                    v = m.new_bool_var("")
                    places.append(v)
                    for opts in access:
                        m.add_bool_or(opts).only_enforce_if(v)
                    for c in outface:
                        mouths[c, s].append(v)
                    for i in range(x, x + A):
                        for j in range(y, y + B):
                            occupants[i, j].append(v)
        m.add(sum(places) == count)
    if sum(counts):
        poles = []
        for x in range(w - 1):
            for y in range(h - 1):
                z = m.new_bool_var("")
                poles.append(z)
                for dx in (0, 1):
                    for dy in (0, 1):
                        occupants[x + dx, y + dy].append(z)
        m.add(sum(poles) == 1)
    for c in cells:
        m.add(sum(occupants[c]) + vacant[c] == 1)
    by_face = defaultdict(list)
    by_direction = defaultdict(list)
    for j, s in enumerate(SIDES):
        for direction, n in enumerate(edges[2 * j : 2 * j + 2]):
            if not n:
                continue
            opts = []
            for t in range(h if s in "左右" else w):
                c = edge(frame, s, t)
                z = m.new_bool_var("")
                m.add(z <= vacant[c] + (sum(mouths[c, s]) if direction else 0))
                by_face[c, s].append(z)
                by_direction[c, direction].append(z)
                opts.append(z)
            m.add(sum(opts) == n)
    for vs in (*by_face.values(), *by_direction.values()):
        m.add_at_most_one(vs)
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    return solver.status_name(solver.solve(m))


def pin_core(p, seconds):
    """在放格模型上假定指定的接口布尔量，取得足够导致冲突的格位子集。"""
    q = normalized(p, True)
    b = Block(q, False, True)
    wanted = {
        (r["边"], r["向"], r["货"], r["速"], r["格"]) for r in p["过界带"] if "格" in r
    }
    assumptions = {}
    for ids, c, d, io, tag, v in b.pins:
        r = q["过界带"][ids[0]]
        axis = int(r["边"] in "左右")
        label = (r["边"], io, r["货"], r["速"], c[axis] - q["框"][axis])
        if label in wanted:
            assumptions[v.index] = label
            b.m.add_assumption(v)
    if set(assumptions.values()) != wanted:
        return None
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    st = solver.solve(b.m)
    if st != cp.INFEASIBLE:
        return None
    core = {assumptions[i] for i in solver.sufficient_assumptions_for_infeasibility()}
    if len(core) >= len(wanted):
        return None
    pins = []
    for r in p["过界带"]:
        label = tuple(r.get(k) for k in ("边", "向", "货", "速", "格"))
        pins.append(r if label in core else {k: v for k, v in r.items() if k != "格"})
    return normalized(dict(p, 过界带=pins))


def variants(p):
    """固定该局部的其余字段，格位合同数上界（忽略角共享与设施）。"""
    total = 1
    for side in SIDES:
        length = p["框"][3 if side in "左右" else 2]
        rows = [r for r in p["过界带"] if r["边"] == side]
        fixed = sum("格" in r for r in rows)
        free = Counter((r["向"], r["货"], r["速"]) for r in rows if "格" not in r)
        left = length - fixed
        if left < sum(free.values()):
            return 0
        t = factorial(left) // factorial(left - sum(free.values()))
        for n in free.values():
            t //= factorial(n)
        total *= t
    return total


def orientations(width, height, counts):
    """八个刚性对称。每个方向的两项一直是进、出。"""
    by_side = {side: counts[2 * j : 2 * j + 2] for j, side in enumerate(SIDES)}
    seen = set()
    for mirror in (1, -1):
        for rot in range(4):
            edges = [0] * 8
            for j, side in enumerate(SIDES):
                k = (rot + j * mirror) % 4
                edges[2 * k : 2 * k + 2] = by_side[side]
            entry = (
                (height, width, tuple(edges))
                if rot % 2
                else (width, height, tuple(edges))
            )
            if entry not in seen:
                seen.add(entry)
                yield entry


def shrink_counts(w, h, counts, edges, seconds):
    """在已证否的匿名合同中尝试删条件。每次删除都需得到新的 CP 否定。"""
    import time

    end = time.monotonic() + seconds
    limits = [*counts, *edges]
    for group in ([*range(3, 11)], *([j] for j in range(11))):
        if time.monotonic() >= end:
            break
        looser = limits.copy()
        for j in group:
            looser[j] = 0
        if looser == limits:
            continue
        budget = min(0.25, max(0.01, end - time.monotonic()))
        if (
            anonymous(w, h, tuple(looser[:3]), tuple(looser[3:]), budget)
            == "INFEASIBLE"
        ):
            limits = looser
    return tuple(limits[:3]), tuple(limits[3:])
