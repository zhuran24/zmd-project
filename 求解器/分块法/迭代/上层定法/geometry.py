"""几何特征在联合模型中为表达式，在固定覆盖中为常数。"""

from itertools import combinations
from ortools.sat.python import cp_model as cp
from data import SIZES3


class Arithmetic:
    def __init__(self, m, linear=False):
        self.m, self.linear = m, linear

    def var(self, lo, hi):
        return self.m.new_int_var(lo, hi, "")

    def flag(self):
        return self.m.new_bool_var("")

    def ge(self, a, b):
        if isinstance(a, int) and isinstance(b, int):
            return int(a >= b)
        z = self.flag()
        self.m.add(a >= b).only_enforce_if(z)
        self.m.add(a < b).only_enforce_if(~z)
        return z

    def extreme(self, vals, high):
        vals = list(vals)
        op = max if high else min
        if all(isinstance(x, int) for x in vals):
            return op(vals)
        v = self.var(-140, 140)
        if not self.linear:
            (self.m.add_max_equality if high else self.m.add_min_equality)(v, vals)
        else:
            choices = [self.flag() for _ in vals]
            self.m.add_bool_or(choices)
            for x, z in zip(vals, choices):
                self.m.add(v >= x if high else v <= x)
                self.m.add(v == x).only_enforce_if(z)
        return v

    def product(self, a, b, ub):
        if isinstance(a, int) or isinstance(b, int):
            return a * b
        if self.linear:
            raise ValueError("内层出现了非常量乘积")
        v = self.var(0, ub)
        self.m.add_multiplication_equality(v, [a, b])
        return v


class Features(Arithmetic):
    def __init__(self, layout, m, cuts=None):
        super().__init__(m, cuts is not None)
        self.layout = layout
        self.bounds = [layout.bounds(ids, cuts) for ids in layout.leaves]
        self.cache = {}

    def get(self, key):
        if key not in self.cache:
            self.cache[key] = self.compute(*key)
        return self.cache[key]

    def compute(self, kind, i, *rest):
        x, y, u, v = self.bounds[i]
        w, h = u - x, v - y
        if kind == "rect":
            return (x, y, u, v)
        if kind == "area":
            return self.product(w, h, 4900)
        if kind == "distance":
            return self.extreme([0, (w, h)[rest[0]] - 2], True)
        if kind == "opposite":
            ax = rest[0]
            # Opposite faces can share cells only in a one-cell-wide corridor.
            return self.product(self.ge(1, (w, h)[ax]), (h, w)[ax], 70)
        if kind == "fit":
            a, b = SIZES3[rest[0]]
            return self.extreme(
                [
                    self.extreme([self.ge(w, a), self.ge(h, b + 1)], False),
                    self.extreme([self.ge(h, a), self.ge(w, b + 1)], False),
                ],
                True,
            )
        if kind == "grid":
            d = rest[0]

            def div(x):
                if isinstance(x, int):
                    return x // d
                n = self.var(0, 70 // d)
                self.m.add(n * d <= x)
                self.m.add(x < n * d + d)
                return n

            return self.product(div(w), div(h), 4900 // (d * d))
        if kind == "wall":
            side = rest[0]
            starts = self.layout.wall_starts[side]
            ids = self.layout.leaves[i]
            if not starts or (ids[0] != -1 if side == "左" else ids[3] != -4):
                return 0
            ax = int(side == "左")

            def rank(t):
                if isinstance(t, int):
                    return sum(e + 3 <= t for e in starts)
                n = self.var(0, len(starts))
                self.m.add_allowed_assignments(
                    [t, n], [(k, sum(e + 3 <= k for e in starts)) for k in self.layout.allowed[ax]]
                )
                return n

            return rank((u, v)[ax]) - rank((x, y)[ax])
        if kind in ("segment", "seam"):
            j, ax = rest
            other = self.bounds[j]
            tang = 1 - ax
            # Legal wall ownership forbids a parallel interior seam at a wall mouth.
            # Perpendicular seams lose the outermost wall-body cell on either side.
            lo = [(x, y)[tang], other[tang]]
            hi = [(u, v)[tang], other[tang + 2]]
            if ax == 1 and self.layout.wall_starts["左"]:
                lo.append(1)
            if ax == 0 and self.layout.wall_starts["下"]:
                hi.append(self.layout.h - 1)
            if kind == "segment":
                return ((u, v)[ax], self.extreme(lo, True), self.extreme(hi, False))
            _, s, t = self.get(("segment", i, j, ax))
            return self.extreme([0, t - s], True)
        if kind == "exit":
            return h if self.layout.leaves[i][2] == -3 else 0
        raise KeyError(kind)


def fixture_capacity(ar, segment, axis, objects, raw):
    """扣除两侧固定件投影的并集。两件在接缝对面可遮住同一段。"""
    if not objects:
        return raw
    line, lo, hi = segment
    spans = []
    for X, Y, size in objects:
        normal, tangent = (X, Y)[axis], (Y, X)[axis]
        spans.append((tangent, tangent + size, [ar.ge(line, normal), ar.ge(normal + size, line)]))

    def intersection(group):
        r = ar.extreme([hi, *(b for a, b, z in group)], False)
        l = ar.extreme([lo, *(a for a, b, z in group)], True)
        overlap = ar.extreme([0, r - l], True)
        flags = [f for a, b, z in group for f in z]
        val = ar.var(0, 70)
        ar.m.add(val == overlap).only_enforce_if(flags)
        for z in flags:
            if isinstance(z, int):
                if not z:
                    ar.m.add(val == 0)
            else:
                ar.m.add(val == 0).only_enforce_if(~z)
        return val

    return (
        raw
        - sum(intersection([s]) for s in spans)
        + sum(intersection(pair) for pair in combinations(spans, 2))
    )
