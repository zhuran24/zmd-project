"""可冷重建的匿名矩形放宽。证书保留本次真正送给放宽模型的物理参数。"""

from collections import Counter
from time import monotonic
from macro_common import (
    SIZES3,
    SIDES,
    cp,
    edge,
    geometry,
    rect_cells,
    shape_counts,
    solve,
    step,
    demand_rows,
    OK,
)


def signature(q, segments):
    x, y, w, h = q["框"]
    counts = Counter()
    for r in segments:
        counts[r["side"], r["io"], tuple(r["slots"]), r["peer"]] += r["n"]
    walls = []
    for r in q.get("墙口", []):
        walls.extend((r["边"], r["起"] + 3 * j) for j in range(r["数"]))
    c = q.get("核心")
    core = (
        None
        if c is None
        else [
            c["位置"][0] - x,
            c["位置"][1] - y,
            c.get("出矿轴"),
            sum(row["数"] for row in c["出矿"]),
            len(demand_rows(c["收货"])),
        ]
    )
    return dict(
        size=[w, h],
        shape=shape_counts(q),
        walls=sorted(walls),
        core=core,
        reserve=[q["空地"][0] - x, q["空地"][1] - y] if "空地" in q else None,
        boxes=len(q.get("成品箱", [])),
        segments=[
            [s, io, list(slots), peer, n] for (s, io, slots, peer), n in counts.items()
        ],
        frame=q["框"],
        restrict_direct=False,
    )


def bare(c):
    return dict(c, walls=[], core=None, reserve=None, boxes=0, segments=[], frame=None)


class Packing:
    def __init__(self, c):
        self.m = m = cp.CpModel()
        self.w, self.h = w, h = c["size"]
        self.xs, self.ys, self.rects = [], [], []
        self.tests = {}
        bodies = []
        ordered = {}
        for role, ((a, b), n) in enumerate(
            zip([*SIZES3, (3, 3)], [*c["shape"], c["boxes"]])
        ):
            for _ in range(n):
                turn = m.new_bool_var("") if a != b else 0
                x, y = self.coord(), self.coord()
                u, v = a + (b - a) * turn, b + (a - b) * turn
                self.rect(x, y, u, v)
                # Identical rectangles can be renumbered even across box/3x3 in this relaxation.
                order = x * h + y
                if role in ordered:
                    m.add(order > ordered[role])
                ordered[role] = order
                bodies.append((x, y, u, v))
        self.powered = len(bodies)
        for side, t in c["walls"]:
            x, y = edge((0, 0, w, h), side, t)
            self.rect(x, y, 1 if side == "左" else 3, 3 if side == "左" else 1)
        if c["reserve"]:
            self.rect(*c["reserve"], 6, 6)
        if c["core"]:
            self.rect(*c["core"][:2], 9, 9)
        # Existentially retain at most one witness pole per powered body.
        # Coincident witnesses use the same selected rectangle.
        poles = []
        # In the quick projection retain just the pole serving the first body.
        # Other actual poles and their coverage constraints are jointly forgotten.
        # No upper bound on the number of poles in the original problem follows.
        witnesses = bodies[:1] if c.get("one_witness") else bodies
        for j in range(len(witnesses)):
            x, y = self.coord(), self.coord()
            on = m.new_bool_var("")
            if j:
                m.add_implication(on, poles[-1][2])
                m.add(poles[-1][0] * h + poles[-1][1] < x * h + y).only_enforce_if(on)
            self.rect(x, y, 2, 2, on)
            poles.append((x, y, on))
        for x, y, a, b in witnesses:
            supply = []
            for px, py, on in poles:
                z = m.new_bool_var("")
                m.add_implication(z, on)
                for expr in (
                    px >= x - 6,
                    px <= x + a + 4,
                    py >= y - 6,
                    py <= y + b + 4,
                ):
                    m.add(expr).only_enforce_if(z)
                supply.append(z)
            m.add_bool_or(supply)
        m.add_no_overlap_2d(self.xs, self.ys)
        # Forget recipe and cargo. Every manufacturing role needs at least one
        # inward and one opposite outward landing. A direct sender can land outside.
        for i, (x, y, a, b) in enumerate(bodies):
            d = [m.new_bool_var("") for _ in range(4)]
            m.add_exactly_one(d)
            for incoming in ([True, False] if i < sum(c["shape"]) else []):
                px = m.new_int_var(-1, w, "")
                py = m.new_int_var(-1, h, "")
                if incoming:
                    m.add_linear_constraint(px, 0, w - 1)
                    m.add_linear_constraint(py, 0, h - 1)
                for k, on in enumerate(d):
                    side = (k + 2 * incoming) % 4
                    coords = (x, y)
                    dims = (a, b)
                    locations = (px, py)
                    ax = 1 - side % 2
                    other = 1 - ax
                    m.add(
                        locations[ax]
                        == coords[ax] + (dims[ax] if side in (1, 2) else -1)
                    ).only_enforce_if(on)
                    m.add(locations[other] >= coords[other]).only_enforce_if(on)
                    m.add(
                        locations[other] < coords[other] + dims[other]
                    ).only_enforce_if(on)
                    if not incoming:
                        sends = {
                            t
                            for s, io, slots, _, n in c["segments"]
                            if s == SIDES[side] and io == "出"
                            for t in slots
                        }
                        # In the bare projection all outer faces allow direct send.
                        if c.get("restrict_direct", True) and c["frame"] is not None:
                            bound = (w, h)[ax] if side in (1, 2) else -1
                            direct = m.new_bool_var("")
                            m.add(locations[ax] != bound).only_enforce_if(~direct)
                            if sends:
                                m.add_allowed_assignments(
                                    [locations[other]], [(t,) for t in sends]
                                ).only_enforce_if([on, direct])
                            else:
                                m.add_bool_or([~on, ~direct])
                ix = m.new_fixed_size_interval_var(px, 1, "")
                iy = m.new_fixed_size_interval_var(py, 1, "")
                m.add_no_overlap_2d([*self.xs, ix], [*self.ys, iy])
        for side, t in c["walls"]:
            mouth = edge((0, 0, w, h), side, t + 1)
            m.add(self.free(step(mouth, (SIDES.index(side) + 2) % 4)) == 1)
        if c["core"]:
            x, y, axis, sources, sinks = c["core"]
            if axis:
                for out, n in ((True, sources), (False, sinks)):
                    cells = [
                        step(edge((x, y, 9, 9), s, t), SIDES.index(s))
                        for s in SIDES
                        if (s in axis) == out
                        for t in ((1, 4, 7) if out else range(1, 8))
                    ]
                    m.add(sum(self.free(z) for z in cells) >= n)
        # Input pins must be transport. For output pins allow a direct contact on
        # any manufacturing footprint (even wrong cargo or direction is relaxed).
        for side, io, slots, _, n in c["segments"]:
            opts = [edge((0, 0, w, h), side, t) for t in slots]
            m.add(sum(self.free(z, direct=io == "出") for z in opts) >= n)
        for side, slots in {(r[0], tuple(r[2])) for r in c["segments"]}:
            n = sum(
                r[-1] for r in c["segments"] if r[0] == side and tuple(r[2]) == slots
            )
            m.add(sum(self.free(edge((0, 0, w, h), side, t), True) for t in slots) >= n)
        fixed = 3 * len(c["walls"]) + 36 * bool(c["reserve"]) + 81 * bool(c["core"])
        incoming = sum(r[-1] for r in c["segments"] if r[1] == "进")
        used = (
            sum(a * b * n for (a, b), n in zip(SIZES3, c["shape"]))
            + 9 * c["boxes"]
            + fixed
        )
        # Each manufacturing input needs a transport landing. Two axes per cell.
        m.add(
            w * h - used - 4 * sum(z for _, _, z in poles)
            >= max((incoming + 1) // 2, (sum(c["shape"]) + 1) // 2)
        )

    def coord(self):
        return self.m.new_int_var(0, max(self.w, self.h), "")

    def rect(self, x, y, a, b, on=None):
        m = self.m
        for pos, width, bound, intervals in (
            (x, a, self.w, self.xs),
            (y, b, self.h, self.ys),
        ):
            end = m.new_int_var(0, bound, "")
            iv = (
                m.new_interval_var(pos, width, end, "")
                if on is None
                else m.new_optional_interval_var(pos, width, end, on, "")
            )
            intervals.append(iv)
        self.rects.append((x, y, a, b, on))

    def free(self, cell, direct=False):
        x, y = cell
        if not (0 <= x < self.w and 0 <= y < self.h):
            return 0
        k = (cell, direct)
        if k in self.tests:
            return self.tests[k]
        m = self.m
        free = self.tests[k] = m.new_bool_var("")
        for a, b, w, h, on in self.rects[self.powered if direct else 0 :]:
            flags = []
            for expr in (a > x, b > y, a + w <= x, b + h <= y):
                if type(expr) is bool:
                    flags.append(int(expr))
                else:
                    f = m.new_bool_var("")
                    m.add(expr).only_enforce_if(f)
                    flags.append(f)
            m.add_bool_or(flags).only_enforce_if([free] if on is None else [free, on])
        return free


def screen(q, seg, end, seed):
    c = dict(signature(q, seg), one_witness=True)
    start = monotonic()
    from physical_seed import pack

    for j in range(4):
        if monotonic() >= end:
            break
        if pack(c, seed + j) is not None:
            return "FEASIBLE", None, monotonic() - start
    if monotonic() >= end:
        return "UNKNOWN", None, monotonic() - start
    m = Packing(c)
    _, st = solve(m.m, end, seed, first=True)
    proof = None
    if st == "INFEASIBLE":
        proof = c
        for probe in [bare(c), dict(c, segments=[], restrict_direct=False)]:
            if monotonic() >= end:
                break
            _, st2 = solve(Packing(probe).m, end, seed, first=True)
            if st2 == "INFEASIBLE":
                proof = probe
                break
    return st, proof, monotonic() - start


def upper_guard(a, i, c):
    """守卫只比较物理数量。保留段时比较本块、邻块刀位与该段总进/出。"""
    x, y, u, v = a.g.bounds[i]
    ox, oy = a.parent["框"][:2]

    def eq(z, n):
        return [a.ge(z, n), a.ge(n, z)]

    flags = [*eq(u - x, c["size"][0]), *eq(v - y, c["size"][1])]
    flags.extend(a.ge(z, n) for z, n in zip(a.shape[i], c["shape"]) if n)
    if c["frame"] is None:
        return flags
    X, Y = c["frame"][:2]
    flags += eq(x, X - ox) + eq(y, Y - oy)
    # Wall slots at a given absolute frame are prescribed by the parent problem.
    for name, pos in (("核心", c["core"]), ("空地", c["reserve"])):
        if pos:
            fx, fy, axis, owners = a.fixtures[name]
            flags += [owners[i], *eq(fx, x + pos[0]), *eq(fy, y + pos[1])]
            if name == "核心" and pos[2]:
                flags += eq(axis, int(pos[2] == "上下"))
    if c["boxes"]:
        flags.append(a.ge(sum(row[i] for row in a.boxes), c["boxes"]))
    for side, io, slots, j, n in c["segments"]:
        d = SIDES.index(side)
        if j is None:
            total = sum(
                z
                for (k, s, kind, *_), z in a.boundary.items()
                if (k, s, kind) == (i, d, io)
            )
        else:
            if a.spans.get((i, j)) != d:
                return [0]
            src, dst = (i, j) if io == "出" else (j, i)
            total = sum(z for aa, bb, t, z in a.arcs if (aa, bb) == (src, dst))
            ax = d % 2
            bounds = a.g.bounds[j]
            # Adjacent overlap must lie inside the certified slot set.
            if slots[0]:
                flags.append(a.ge(bounds[ax], (x, y)[ax] + slots[0]))
            if slots[-1] + 1 < c["size"][ax]:
                flags.append(a.ge((x, y)[ax] + slots[-1] + 1, bounds[ax + 2]))
        flags.append(a.ge(total, n))
    return flags
