"""候选切割树：沿一轴分带，各带沿另一轴分叶。实体路线只在共边间行走。"""

from collections import Counter, defaultdict
from itertools import combinations
import math
import random
from scipy.optimize import linear_sum_assignment
from grouping import body_area, SPECS, SIZES
from plans import rebuild


def tree(seq, axis):
    if len(seq) == 1:
        return seq[0]
    m = len(seq) // 2
    return [axis, tree(seq[:m], axis), tree(seq[m:], axis)]


def parts(groups, span, step):
    # Balanced integer partitions keep strip-adjacency independent of thickness.
    units = span // step
    if units < len(groups) or span % step:
        return []
    return [
        step * ((i + 1) * units // len(groups) - i * units // len(groups))
        for i in range(len(groups))
    ]


def rectangles(bands, axis, span, thick, wall):
    places = {}
    a = 0
    for band, size in zip(bands, thick):
        b = 0
        lengths = parts(band, span, 3 if wall and axis == 0 else 1)
        if not lengths:
            raise ValueError("跨度不能整分")
        for k, length in zip(band, lengths):
            places[k] = [a, b, size, length] if axis == 0 else [b, a, length, size]
            b += length
        a += size
    return places


def graph(frames):
    edges = defaultdict(dict)
    sides = defaultdict(list)
    w = max(x + a for x, y, a, b in frames.values())
    h = max(y + b for x, y, a, b in frames.values())
    for k, (x, y, a, b) in frames.items():
        for touching, side in (
            (x == 0, "左"),
            (y == 0, "上"),
            (x + a == w, "右"),
            (y + b == h, "下"),
        ):
            if touching:
                sides[side].append(k)
        for j, (u, v, c, d) in frames.items():
            if x + a == u and min(y + b, v + d) > max(y, v):
                edges[k][j] = edges[j][k] = min(y + b, v + d) - max(y, v)
            if y + b == v and min(x + a, u + c) > max(x, u):
                edges[k][j] = edges[j][k] = min(x + a, u + c) - max(x, u)
    return edges, sides


def route(g, frames):
    adj, side = graph(frames)
    # Distances and predecessor lists depend only on relative neighbours.
    paths = {}
    for src in frames:
        queue = [(src,)]
        visited = {src}
        for path in queue:
            paths[src, path[-1]] = path
            for b in sorted(adj[path[-1]], key=lambda k: (-adj[path[-1]][k], k)):
                if b not in visited:
                    visited.add(b)
                    queue.append((*path, b))
    edges = g["组间及外线"]
    wall = []
    for k in side["左"]:
        _, y, _, h = frames[k]
        if g["父"].get("墙口"):
            if y % 3 or h % 3:
                raise ValueError("切断取货口")
            wall.extend([k] * (h // 3))
    demand = [b for a, b, it in edges if a == "墙"]
    supply = []
    if demand:
        cost = [[len(paths[k, b]) - 1 for b in demand] for k in wall]
        aa, bb = linear_sum_assignment(cost)
        assert len(aa) == len(demand) == len(wall)
        supply = [None] * len(wall)
        for i, j in zip(aa, bb):
            supply[j] = wall[i]
    streams = Counter()
    routes = []
    transits = Counter()
    for a, b, it in edges:
        if a == "墙":
            path = paths[supply.pop(0), b]
            # The wall mouth lies inside the first tile, including its first hop.
            active = path[1:-1]
        elif a not in frames:
            path = min(((a, *paths[k, b]) for k in side[a]), key=lambda p: (len(p), p))
            active = path[1:-1]
        elif b not in frames:
            path = min(((*paths[a, k], b) for k in side[b]), key=lambda p: (len(p), p))
            active = path[1:-1]
        else:
            path = paths[a, b]
            active = path[1:-1]
        for src, dst in zip(path, path[1:]):
            streams[src, dst, it] += 1
        transits.update(active)
        routes.append([it, list(path)])
    return [[*ab, n] for ab, n in sorted(streams.items())], dict(transits), routes


def templates(g, seed, count=18, broad=False):
    rng = random.Random(seed)
    units = list(g["成员"])
    n = len(units)
    wall = bool(g["父"].get("墙口"))
    areas = {k: body_area(dict(规格=spec)) for k, spec in g["规格"].items()}
    shapes = {(n,), (1,) * n}
    for k in range(2, min(n, 5) + 1):
        if n <= 12:
            stop_sets = combinations(range(1, n), k - 1)
        else:
            stop_sets = [tuple(n * j // k for j in range(1, k))]
            stop_sets.extend(
                tuple(sorted(rng.sample(range(1, n), k - 1))) for _ in range(48)
            )
        for cut in stop_sets:
            p = tuple(y - x for x, y in zip((0, *cut), (*cut, n)))
            shapes.add(p)
    grouped = Counter((a, b) for a, b, it in g["组间及外线"])
    order = {}
    base_span = 36 if wall else round(math.sqrt(sum(areas.values()) * 1.85))
    axes = [0] if wall else [0, 1]

    def score(ordering, lengths, axis):
        pos = {}
        offset = 0
        for i, size in enumerate(lengths):
            for j, k in enumerate(ordering[offset : offset + size]):
                pos[k] = (i, (j + 0.5) / size) if axis == 0 else ((j + 0.5) / size, i)
            offset += size
        sx, sy = (1, max(lengths)) if axis == 0 else (max(lengths), 1)
        max_x = len(lengths) - 1 if axis == 0 else 1

        def dist(a, b):
            if a in pos and b in pos:
                x, y = pos[a]
                u, v = pos[b]
                return abs(x - u) * sx + abs(y - v) * sy
            k = a if a in pos else b
            ext = b if a in pos else a
            x, y = pos[k]
            if ext in ("墙", "左"):
                return x * sx
            if ext == "上":
                return y * sy
            return (max_x - x) * sx

        cost = sum(n * dist(a, b) for (a, b), n in grouped.items())
        if broad and wall:
            # Charge for the fixed supply at every wall mouth whose own
            # tile cannot use it, even if other wall tiles demand ore.
            first = ordering[: lengths[0]]
            cost += 4 * sum(max(0, 12 / len(first) - grouped["墙", k]) for k in first)
        return cost

    for lengths in sorted(shapes):
        if min(base_span // k for k in lengths) < 3:
            continue
        for axis in axes:
            # Deterministic restarts, local swaps minimize an endpoint-distance proxy.
            best = None
            for rep in range(2):
                o = units[:]
                if rep:
                    rng.shuffle(o)
                s = score(o, lengths, axis)
                for _ in range(4):
                    changed = False
                    for i, j in rng.sample(
                        list(combinations(range(n), 2)),
                        min(n * (n - 1) // 2, max(64, 3 * n)),
                    ):
                        o[i], o[j] = o[j], o[i]
                        v = score(o, lengths, axis)
                        if v < s - 1e-7:
                            s = v
                            changed = True
                        else:
                            o[i], o[j] = o[j], o[i]
                    if not changed:
                        break
                if best is None or s < best[0]:
                    best = s, o
            o = best[1]
            bands = []
            t = 0
            for size in lengths:
                bands.append(o[t : t + size])
                t += size
            ds = [
                max(4, round(max(areas[k] for k in bs) * 1.75 * len(bs) / base_span))
                for bs in bands
            ]
            frames = rectangles(bands, axis, base_span, ds, wall)
            flows, transit, routes = route(g, frames)
            mx = max(transit.values(), default=0)
            hops = sum(n for a, b, it, n in flows if a in areas and b in areas)
            overload = 0
            adj, _ = graph(frames)
            crossing = Counter()
            for a, b, it, nl in flows:
                if a in areas and b in areas:
                    crossing[tuple(sorted((a, b)))] += nl
            for (a, b), nl in crossing.items():
                overload += max(0, nl - adj[a][b])
            # Penalize both small shared faces and cross-traffic in a single leaf.
            pred = hops + 0.8 * mx + 4 * overload + 0.018 * sum(ds) * base_span
            if broad:
                pred += 2 * sum(v**1.25 for v in transit.values())
                for k, (_, _, w, h) in frames.items():
                    min_side = max(min(SIZES[SPECS[s]["机型"]]) for s in g["规格"][k])
                    if min(w, h) < min_side:
                        pred += 6 * (min_side - min(w, h))
            sig = (axis, tuple(tuple(b) for b in bands))
            order[sig] = dict(
                轴=axis,
                带=bands,
                树=tree([tree(b, 1 - axis) for b in bands], axis),
                初评分=round(pred, 3),
                预计路过=sum(transit.values()),
            )
    return sorted(order.values(), key=lambda r: r["初评分"])[:count]


def plan(g, layout, span, thickness, flows=None):
    wall = bool(g["父"].get("墙口"))
    ax, bands = layout["轴"], layout["带"]
    frames = rectangles(bands, ax, span, thickness, wall)
    w, h = (sum(thickness), span) if ax == 0 else (span, sum(thickness))
    x, y = (0, 0) if wall else ((70 - w) // 2, (70 - h) // 2)
    if flows is None:
        flows, _, _ = route(g, frames)
    leaves = {
        k: dict(版本=1, 框=[x + u, y + v, a, b], 规格=g["规格"][k])
        for k, (u, v, a, b) in frames.items()
    }
    return rebuild(dict(父=dict(g["父"], 框=[x, y, w, h]), 叶=leaves, 线路=flows))


def tree_for(leaves):
    def walk(keys):
        if len(keys) == 1:
            return keys[0]
        choices = []
        for axis in (0, 1):
            for split in sorted({leaves[k]["框"][axis] for k in keys}):
                low = [
                    k
                    for k in keys
                    if leaves[k]["框"][axis] + leaves[k]["框"][axis + 2] <= split
                ]
                high = [k for k in keys if leaves[k]["框"][axis] >= split]
                if low and high and len(low) + len(high) == len(keys):
                    choices.append((abs(len(low) - len(high)), axis, low, high))
        for _, axis, low, high in sorted(choices):
            a, b = walk(low), walk(high)
            if a is not None and b is not None:
                return [axis, a, b]
        return None

    return walk(list(leaves))
