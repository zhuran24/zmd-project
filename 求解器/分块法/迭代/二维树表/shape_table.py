"""Bounded two-dimensional guillotine joins over geometric leaf estimates.

No entry here establishes that a leaf contract can be built. Exact observations
belong to the realized contract, after its actual neighbours have been routed.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache
from heapq import nsmallest
from itertools import combinations
from random import Random

from grouping import SIZES, SPECS


KEEP = 6
TOPOLOGIES = (24, 30, 36)
PROPOSALS = 960


@dataclass(frozen=True, slots=True)
class Entry:
    score: float
    split: int = 0
    left: Entry | None = None
    right: Entry | None = None


class ShapeTable:
    """Lazy tables indexed by (subtree, width, height, touches_left_wall)."""

    def __init__(self, group, tier=0, keep=KEEP):
        self.keep = keep
        lanes = Counter(
            endpoint
            for a, b, _ in group["组间及外线"]
            for endpoint in (a, b)
            if endpoint != "墙"
        )
        self.bodies = {}
        self.area = {}
        self.target = {}
        for leaf, specs in group["规格"].items():
            bodies = Counter()
            for spec, count in specs.items():
                bodies[tuple(sorted(SIZES[SPECS[spec]["机型"]]))] += count
            self.bodies[leaf] = bodies
            self.area[leaf] = area = sum(a * b * n for (a, b), n in bodies.items())
            self.target[leaf] = area * (1.53 + 0.15 * tier) + 5 + 1.4 * lanes[leaf]
        self._bounds = cache(self._calculate_bounds)
        self._entries = cache(self._calculate_entries)

    def best(self, tree, width, height, wall=False):
        """Return up to six entries, preferring distinct immediate size pairs."""
        return self._entries(_frozen(tree), width, height, wall)

    def _calculate_bounds(self, tree, wall):
        if isinstance(tree, str):
            least = max(a for a, _ in self.bodies[tree])
            return least + int(wall), least, self.area[tree] + 4
        axis, left, right = tree
        a = self._bounds(left, wall)
        b = self._bounds(right, wall and axis == 1)
        if axis == 0:
            return a[0] + b[0], max(a[1], b[1]), a[2] + b[2]
        return max(a[0], b[0]), a[1] + b[1], a[2] + b[2]

    def _calculate_entries(self, tree, width, height, wall):
        low_w, low_h, area = self._bounds(tree, wall)
        if (
            width < low_w
            or height < low_h
            or (width - int(wall)) * height < area
            or (wall and height % 3)
        ):
            return ()
        if isinstance(tree, str):
            return self._leaf(tree, width - int(wall), height)
        axis, left, right = tree
        other_wall = wall and axis == 1
        left_bound = self._bounds(left, wall)[axis]
        right_bound = self._bounds(right, other_wall)[axis]
        side = (width, height)[axis]
        step = 3 if other_wall else 1
        start = ((left_bound + step - 1) // step) * step
        splits = []
        for split in range(start, side - right_bound + 1, step):
            if axis == 0:
                a = self._entries(left, split, height, wall)
                b = self._entries(right, width - split, height, other_wall) if a else ()
            else:
                a = self._entries(left, width, split, wall)
                b = self._entries(right, width, height - split, other_wall) if a else ()
            if b:
                splits.append((split, a, b))

        first = [Entry(a[0].score + b[0].score, cut, a[0], b[0]) for cut, a, b in splits]

        def ranking(entry):
            return entry.score, entry.split

        selected = nsmallest(self.keep, first, key=ranking)
        if 0 < len(selected) < self.keep:
            # A node with only one feasible split still has alternatives when
            # either child has different dimensions further down its own tree.
            others = (
                Entry(u.score + v.score, cut, u, v)
                for cut, a, b in splits
                for i, u in enumerate(a)
                for j, v in enumerate(b)
                if i or j
            )
            selected += nsmallest(self.keep - len(selected), others, key=ranking)
            selected.sort(key=ranking)
        return tuple(selected)

    def _leaf(self, leaf, width, height):
        short, long = sorted((width, height))
        for (a, b), count in self.bodies[leaf].items():
            if short < a or long < b or (a == b and (width // a) * (height // a) < count):
                return ()
        excess = width * height - self.target[leaf]
        score = 0.034 * min(0, excess) ** 2 + 0.004 * max(0, excess) ** 2
        score += 2.0 * max(0, long / short - 2.4) ** 2
        return (Entry(score),)


def _frozen(tree):
    if isinstance(tree, str):
        return tree
    axis, left, right = tree
    return axis, _frozen(left), _frozen(right)


def _listed(tree):
    if isinstance(tree, str):
        return tree
    axis, left, right = tree
    return [axis, _listed(left), _listed(right)]


def frames_for(tree, width, height, entry):
    """Materialize selected child choices as local [x, y, width, height]."""
    frames = {}

    def walk(node, row, x, y, w, h):
        if isinstance(node, str):
            frames[node] = [x, y, w, h]
            return
        axis, left, right = node
        cut = row.split
        if axis == 0:
            walk(left, row.left, x, y, cut, h)
            walk(right, row.right, x + cut, y, w - cut, h)
        else:
            walk(left, row.left, x, y, w, cut)
            walk(right, row.right, x, y + cut, w, h - cut)

    walk(tree, entry, 0, 0, width, height)
    return frames


def _stack(parts, axis):
    if len(parts) == 1:
        return parts[0]
    cut = len(parts) // 2
    return axis, _stack(parts[:cut], axis), _stack(parts[cut:], axis)


def _bands(counts, axis):
    return _stack([_stack([None] * n, 1 - axis) for n in counts], axis)


@cache
def _leaf_count(tree):
    if tree is None:
        return 1
    _, left, right = tree
    return _leaf_count(left) + _leaf_count(right)


def _pattern(tree):
    if tree is None:
        return tree
    axis, left, right = tree
    a = _pattern(left)
    b = _pattern(right)
    return axis, tuple(
        part
        for child in (a, b)
        for part in (child[1] if child is not None and child[0] == axis else (child,))
    )


def _general_shapes(n, seed):
    """Construct column, row and mixed patterns from the leaf count alone."""
    middle = n // 2
    splits = dict.fromkeys((middle, middle + 1, middle - 1, n - 2, 2, n - 3, 3, 1))
    result = [_stack([None] * n, 1)]
    for cut in splits:
        if not 0 < cut < n:
            continue
        result.extend((_bands((cut, n - cut), 0), _bands((cut, n - cut), 1)))
        if n - cut >= 3:
            left = _stack([None] * cut, 1)
            right = _bands((1, n - cut - 1), 1)
            result.extend(((0, left, right), (0, left, (1, right[2], right[1]))))
        if min(cut, n - cut) >= 3:
            top = _bands((cut // 2, (cut + 1) // 2), 0)
            bottom = _bands(((n - cut) // 2, (n - cut + 1) // 2), 0)
            result.append((1, top, bottom))
    if n >= 6:
        a, b = n // 3, (n + 1) // 3
        result.extend((_bands((a, b, n - a - b), 0), _bands((a, b, n - a - b), 1)))

    rng = Random(seed)

    def draw(count, depth):
        if count == 1:
            return None
        # Leave enough room for all leaves at the four levels below the root.
        max_side = 1 << (depth - 1)
        cut = rng.randint(max(1, count - max_side), min(count - 1, max_side))
        return rng.randrange(2), draw(cut, depth - 1), draw(count - cut, depth - 1)

    result.extend(draw(n, 5) for _ in range(48))
    unique = {}
    for shape in result:
        unique.setdefault(_pattern(shape), shape)
    return list(unique.values())


def _rough_slots(tree, width, height):
    """Real-valued areas for ranking label assignments. No routes are made."""
    slots = []

    def walk(node, x, y, w, h):
        if node is None:
            slots.append((x, y, w, h))
            return
        axis, left, right = node
        ratio = _leaf_count(left) / _leaf_count(node)
        if axis == 0:
            walk(left, x, y, w * ratio, h)
            walk(right, x + w * ratio, y, w * (1 - ratio), h)
        else:
            walk(left, x, y, w, h * ratio)
            walk(right, x, y + h * ratio, w, h * (1 - ratio))

    walk(tree, 0.0, 0.0, width, height)
    return slots


def _components(leaves, links):
    unseen = set(leaves)
    parts = []
    while unseen:
        queue = [min(unseen)]
        unseen.remove(queue[0])
        for leaf in queue:
            for neighbour in links[leaf]:
                if neighbour in unseen:
                    unseen.remove(neighbour)
                    queue.append(neighbour)
        parts.append(sorted(queue))
    return parts


def _layouts(group, table, tier):
    keys = sorted(group["规格"])
    wall = bool(group["父"].get("墙口"))
    sides = defaultdict(Counter)
    links = defaultdict(Counter)
    for a, b, _ in group["组间及外线"]:
        if a in group["规格"] and b in group["规格"]:
            links[a][b] += 1
            links[b][a] += 1
        elif a in group["规格"]:
            sides[a][b] += 1
        else:
            sides[b][a] += 1
    total = sum(table.area.values())
    h = group["父"]["框"][3] if wall else (total * 1.85) ** 0.5
    w = max(total * 1.85 / h, h * 0.72)
    seed = group.get("种子", 17) + 31 * tier
    rng = Random(seed)
    pairs = list(combinations(range(len(keys)), 2))
    components = _components(keys, links)
    placements = []

    for index, shape in enumerate(_general_shapes(len(keys), seed)):
        slots = _rough_slots(shape, w, h)
        centres = [(x + a / 2, y + b / 2) for x, y, a, b in slots]
        distance = [
            [0.70 * (abs(x - u) + abs(y - v)) for u, v in centres]
            for x, y in centres
        ]
        costs = defaultdict(list)
        for leaf in keys:
            for x, y, a, b in slots:
                gaps = (x, y, max(0, w - x - a), max(0, h - y - b))
                cost = sum(sides[leaf][s] * d for s, d in zip("左上右下", gaps))
                if wall:
                    demand = sides[leaf]["墙"]
                    slot_supply = b / 3 if x <= 1e-7 else 0
                    cost += 1.2 * demand * x + 5 * max(0, slot_supply - demand)
                major = max(b for _, b in table.bodies[leaf])
                minor = max(a for a, _ in table.bodies[leaf])
                cost += 6 * max(0, minor - min(a, b)) + 3 * max(0, major - max(a, b))
                costs[leaf].append(cost)

        def optimize(order, swaps):
            position = {leaf: i for i, leaf in enumerate(order)}
            for _ in range(4):
                changed = False
                for i, j in rng.sample(swaps, len(swaps)):
                    a, b = order[i], order[j]
                    delta = costs[a][j] - costs[a][i] + costs[b][i] - costs[b][j]
                    for leaf, dest, source, skip in ((a, j, i, b), (b, i, j, a)):
                        delta += sum(
                            m * (distance[dest][position[k]] - distance[source][position[k]])
                            for k, m in links[leaf].items()
                            if k != skip
                        )
                    if delta < -1e-7:
                        order[i], order[j] = b, a
                        position[a], position[b] = j, i
                        changed = True
                if not changed:
                    break
            score = sum(costs[leaf][i] for i, leaf in enumerate(order))
            score += 0.5 * sum(
                m * distance[i][position[k]]
                for i, leaf in enumerate(order) for k, m in links[leaf].items()
            )
            return score, order

        options = [optimize(keys[:], pairs), optimize(rng.sample(keys, len(keys)), pairs)]
        if len(components) == 2 and shape is not None:
            split = _leaf_count(shape[1])
            a, b = components
            if len(a) != split:
                a, b = b, a
            if len(a) == split:
                constrained = [(i, j) for i, j in pairs if j < split or i >= split]
                options.append(optimize(a + b, constrained))

        def label(node, order):
            if node is None:
                return next(order)
            axis, left, right = node
            return axis, label(left, order), label(right, order)

        score, order = min(options)
        placements.append((index, score, label(shape, iter(order))))

    # Coverage of constructed structural patterns precedes the ranked sample.
    # The tall regression stack occupies the first position on non-wall cases.
    by_index = dict((index, (score, tree)) for index, score, tree in placements)
    first = min(10 if wall else 1, len(placements))
    fixed = [by_index[i][1] for i in range(first)]
    ranked = [tree for i, _, tree in sorted(placements, key=lambda v: (v[1], v[0])) if i >= first]
    return (fixed + ranked)[:TOPOLOGIES[tier]]


def _root_shapes(group, table, tier):
    parent = group["父"]
    wall = bool(parent.get("墙口"))
    n = len(group["规格"])
    area = sum(table.area.values())
    if wall:
        height = parent["框"][3]
        # Start each tranche with breathing room, then test smaller and wider
        # dimensions at that same fixed wall height.
        middle = round((area * (1.78 + 0.16 * tier) + 36 + 4 * n) / height)
        offsets = (0, 2, -2, 4, -1, 6, -3, 8, 1, -4, 10, -5, 3, 5, 7, 9, -6)
        return [(middle + d, height) for d in offsets if 6 <= middle + d <= 54]

    middle = round((area * (1.72 + 0.16 * tier)) ** 0.5)
    row_width = round((area * (1.67 + 0.18 * tier)) / (6 * n))
    regression = [(row_width + d, 6 * n) for d in (0, -1, 1, 2, -2, 3, 4, 5)]
    compact = [
        (middle + a, middle + b)
        for a, b in ((0, 0), (2, 0), (0, 2), (-2, 2), (2, -2), (-1, -1),
                     (3, 1), (1, 3), (-3, 4), (4, -3), (0, 4), (4, 0), (2, 3))
    ]
    return list(dict.fromkeys(regression + compact))


def proposals(group, *, tier=0):
    """Yield (tree, local frames) as preliminary candidates for actual routing."""
    tier = min(2, max(0, tier))
    table = ShapeTable(group, tier=tier)
    wall = bool(group["父"].get("墙口"))
    shapes = _root_shapes(group, table, tier)
    layouts = _layouts(group, table, tier)
    if wall:
        # Explore other trees before consuming more neighbouring widths of a
        # single tree. Leave the single full-height stack for last.
        configs = [(tree, w, h) for w, h in shapes for tree in layouts]
        if len(layouts) > 1:
            configs.sort(key=lambda item: item[0] == layouts[0])
    else:
        configs = [(tree, w, h) for tree in layouts for w, h in shapes]
    yielded = set()
    for tree, w, h in configs:
        for entry in table.best(tree, w, h, wall):
            frames = frames_for(tree, w, h, entry)
            identity = tuple(sorted((k, *box) for k, box in frames.items()))
            if identity in yielded:
                continue
            yielded.add(identity)
            yield _listed(tree), frames
            if len(yielded) >= PROPOSALS:
                return
