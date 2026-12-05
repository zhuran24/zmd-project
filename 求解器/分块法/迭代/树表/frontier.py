"""精确宽高键的三态表。子表合并时同一条带的短边实际补齐后再查。"""

from collections import Counter
import math
from geometry import plan, rectangles, route
from grouping import body_area
from contracts import SIZES, SPECS


def signature(q):
    x, y, w, h = q["框"]
    return (
        tuple(sorted(q["规格"].items())),
        tuple(
            sorted(
                Counter(
                    (r["边"], r["向"], r["货"], r["速"]) for r in q["过界带"]
                ).items()
            )
        ),
        tuple(sorted((r["起"], r["矿"]) for r in q.get("墙口", []))),
        x == 0,
        y == 0,
        x + w == 70,
        y + h == 70,
    )


def add_shape(axis, u, v):
    return (
        (u[0] + v[0], max(u[1], v[1])) if axis == 0 else (max(u[0], v[0]), u[1] + v[1])
    )


def combine(start, stop, axis, tables, stack):
    if stop == start + 1:
        return tables[start]
    mid = (start + stop) // 2
    a = combine(start, mid, axis, tables, stack)
    b = combine(mid, stop, axis, tables, stack)
    merged = {}
    for u, (su, du) in a.items():
        for v, (sv, dv) in b.items():
            # Fill the bounding rectangle. A shorter side is looked up at
            # its actual extended size through a separate entry of the leaf table.
            if u[1 - axis] != v[1 - axis]:
                continue
            shape = add_shape(axis, u, v)
            if max(shape) > 64:
                continue
            s = su + sv
            if shape not in merged or s < merged[shape][0]:
                merged[shape] = (s, du + dv if not stack else du)
    return merged


class Context:
    def __init__(self, group, layout, span, i, broad=False):
        self.layout, self.span, self.idx = layout, span, i
        self.group = group
        self.axis = axis = layout["轴"]
        self.bands = bands = layout["带"]
        wall = bool(group["父"].get("墙口"))
        dummy = [6] * len(bands)
        frames = rectangles(bands, axis, span, dummy, wall)
        self.flows, self.transit, self.routes = route(group, frames)
        p = plan(group, layout, span, dummy, self.flows)
        self.tables = []
        self.context_bans = set()
        for band in bands:
            per_leaf = []
            for k in band:
                q = p["叶"][k]
                sig = signature(q)
                area = body_area(q)
                lanes = len(q["过界带"])
                transit = self.transit.get(k, 0)
                cross = q["框"][3 - axis]
                dims = Counter()
                for s, n in q["规格"].items():
                    dims[tuple(sorted(SIZES[SPECS[s]["机型"]]))] += n
                walls = len(q.get("墙口", []))
                sides = Counter(r["边"] for r in q["过界带"])
                # Ranking only. Exact false is installed solely by the solver.
                target = (
                    area * 1.43
                    + 4
                    + walls * 4
                    + lanes * 0.8
                    + transit * (4 + 0.18 * cross)
                )
                if broad:
                    target = (
                        area * 1.95
                        + 10
                        + walls * 5
                        + lanes * 1.5
                        + transit * (7 + 0.25 * cross)
                    )
                rows = []
                for d in range(3, min(43, 64 - 3 * (len(bands) - 1)) + 1):
                    w, h = (d, cross) if axis == 0 else (cross, d)
                    if (
                        w * h < area + 3 * walls + 4
                        or any(
                            min(w, h) < a
                            or max(w, h) < b
                            or (a == b and (w // a) * (h // a) < n)
                            for (a, b), n in dims.items()
                        )
                        or any(sides[s] > (h if s in "左右" else w) for s in sides)
                    ):
                        continue
                    deficit = max(0, target - w * h)
                    extra = 2.4 * deficit + max(0, max(w, h) / min(w, h) - 4) * 2
                    rows.append(((w, h), sig, extra, d))
                per_leaf.append((k, rows))
            self.tables.append(per_leaf)
        self.adjacency = sum(
            n for a, b, it, n in self.flows if a in frames and b in frames
        )

    def best(self, observations, epoch, retry_cost, skip):
        band_tables = []
        for band in self.tables:
            leaves = []
            for k, entries in band:
                table = {}
                for shape, sig, penalty, d in entries:
                    if (k, d) in self.context_bans:
                        continue
                    record = observations.get((sig, *shape))
                    if record and (
                        record["状态"] == "证无解"
                        or (record["状态"] == "没结论" and record["档"] >= epoch)
                    ):
                        continue
                    value = penalty
                    if record:
                        if record["状态"] == "摆出":
                            value = 0
                        else:
                            value += retry_cost
                    table[shape] = (value, (d,))
                leaves.append(table)
            bt = combine(0, len(leaves), 1 - self.axis, leaves, True)
            if not bt:
                return None
            band_tables.append(bt)
        root = combine(0, len(band_tables), self.axis, band_tables, False)
        ranks = []
        for (w, h), (penalty, ds) in root.items():
            if ds in skip:
                continue
            area = w * h
            rank = area + penalty + 5 * self.adjacency + 1.35 * abs(w - h)
            ranks.append((rank, area, ds, (w, h)))
        return min(ranks, default=None)

    def materialize(self, ds):
        return plan(self.group, self.layout, self.span, ds, self.flows)


def contexts(g, layouts, broad=False):
    area = sum(body_area(dict(规格=s)) for s in g["规格"].values())
    wall = bool(g["父"].get("墙口"))
    target = round(math.sqrt(area * 1.8))
    result = []
    for i, layout in enumerate(layouts):
        m = max(map(len, layout["带"]))
        spans = (
            {36}
            if wall
            else (
                {m * v for v in (5, 6, 7, 8, 9, 10, 12)}
                | set(range(max(9, target - 8), min(42, target + 10) + 1, 2))
            )
        )
        for span in sorted(spans):
            if 6 <= span <= 54 and span // m >= 3:
                c = Context(g, layout, span, i, broad)
                if all(all(entries for k, entries in b) for b in c.tables):
                    result.append(c)
    return result
