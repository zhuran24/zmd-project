"""切分树叶使用稳定编号。叶间可能接缝由共同祖先的刀唯一确定。"""

from dataclasses import dataclass
from random import Random
from ortools.sat.python import cp_model as cp
from data import walls


def partition(nodes, axis):
    if len(nodes) == 1:
        return nodes[0]
    m = len(nodes) // 2
    return axis, partition(nodes[:m], axis), partition(nodes[m:], axis)


def topology(k, method):
    if method == "A2":

        def nest(n, axis):
            if n == 1:
                return None
            return axis, nest(n // 2, 1 - axis), nest(n - n // 2, 1 - axis)

        return nest(k, 0)
    cols = max(1, round(k**0.5))
    return partition(
        [partition([None] * (k // cols + int(i >= cols - k % cols)), 1) for i in range(cols)], 0
    )


def lengths(t):
    if t is None:
        return 1, 1, 1
    ax, l, r = t
    a, b, n = lengths(l)
    c, d, m = lengths(r)
    return (a + c if ax == 0 else max(a, c), b + d if ax == 1 else max(b, d), n + m)


class Layout:
    def __init__(self, p, k, method):
        self.p = p
        self.w, self.h = p["框"][2:]
        self.model = cp.CpModel()
        self.tree = topology(k, method)
        self.cuts = []
        self.leaves = []
        self.wall_starts = {s: [t for side, t, _ in walls(p) if side == s] for s in ("左", "下")}
        self.allowed = {}
        for axis, side, end in [(0, "下", self.w), (1, "左", self.h)]:
            self.allowed[axis] = [
                v for v in range(end + 1) if not any(t < v < t + 3 for t in self.wall_starts[side])
            ]
        self.visit(self.tree, (-1, -2, -3, -4))
        self.seams = [
            (i, j, axis)
            for i, a in enumerate(self.leaves)
            for j, b in enumerate(self.leaves)
            for axis in (0, 1)
            if a[axis + 2] == b[axis]
        ]
        self.facts = {}

    def visit(self, t, ids):
        v = self.bounds(ids)
        if t is None:
            self.leaves.append(ids)
            for ax in (0, 1):
                self.model.add(v[ax + 2] > v[ax])
            if ids[0] == -1 and self.wall_starts["左"]:
                # Only the final one-cell gap of a partly covered wall can lack a port.
                self.model.add(v[2] >= 2).only_enforce_if(
                    self.ge(self.wall_starts["左"][-1] + 2, v[1])
                )
            if ids[3] == -4 and self.wall_starts["下"]:
                self.model.add(v[3] - v[1] >= 2).only_enforce_if(self.ge(v[2], 2))
            return
        ax, l, r = t
        idx = len(self.cuts)
        legal = (ax == 1 and ids[0] == -1) or (ax == 0 and ids[3] == -4)
        domain = self.allowed[ax] if legal else list(range((self.w, self.h)[ax] + 1))
        pos = self.model.new_int_var_from_domain(cp.Domain.from_values(domain), "cut")
        self.cuts.append(pos)
        a, b = list(ids), list(ids)
        a[ax + 2] = b[ax] = idx
        self.visit(l, tuple(a))
        self.visit(r, tuple(b))

    def ge(self, a, b):
        if isinstance(a, int) and isinstance(b, int):
            return a >= b
        flag = self.model.new_bool_var("")
        self.model.add(a >= b).only_enforce_if(flag)
        self.model.add(a < b).only_enforce_if(~flag)
        return flag

    def bounds(self, ids, values=None):
        v = self.cuts if values is None else values
        ends = {-1: 0, -2: 0, -3: self.w, -4: self.h}
        return tuple(ends[i] if i < 0 else v[i] for i in ids)

    def sample(self, seed, even):
        rng = Random(seed)

        def rec(t, box, values):
            if t is None:
                x, y, u, v = box
                return not (
                    (x == 0 and y < 3 * len(self.wall_starts["左"]) and u < 2)
                    or (v == self.h and self.wall_starts["下"] and u > 1 and v - y < 2)
                )
            ax, l, r = t
            left, right = lengths(l), lengths(r)
            lo, hi = box[ax] + left[ax], box[ax + 2] - right[ax]
            legal = (ax == 1 and box[0] == 0) or (ax == 0 and box[3] == self.h)
            opts = [i for i in (self.allowed[ax] if legal else range(lo, hi + 1)) if lo <= i <= hi]
            if even:
                # Equal-width columns and equal-height rows, or balanced subtree leaves.
                proportion = left[ax] / (left[ax] + right[ax])
                opts.sort(key=lambda i: abs(i - (box[ax] + (box[ax + 2] - box[ax]) * proportion)))
            else:
                rng.shuffle(opts)
            for i in opts:
                a, b = list(box), list(box)
                a[ax + 2] = b[ax] = i
                out = [i]
                if rec(l, a, out) and rec(r, b, out):
                    values.extend(out)
                    return True
            return False

        cuts = []
        if not rec(self.tree, [0, 0, self.w, self.h], cuts):
            raise ValueError("拓扑没有合法切法")
        return cuts
