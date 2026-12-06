"""Additional guillotine trees seeded by balanced, repeated left-wall rows."""

from collections import Counter
from dataclasses import dataclass
from itertools import combinations, permutations, product, zip_longest
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "树表"))

from shape_table import (
    Entry,
    ShapeTable,
    _general_shapes,
    _layouts,
    _listed,
    _root_shapes,
    _rough_slots,
    frames_for,
)
from grouping import body_area


MAX_ROW_LEAVES = 16
ROW_LAYOUTS = 20
ROOT_CHOICES = 6
PROPOSAL_LIMIT = 480


@dataclass(frozen=True)
class Rows:
    top: tuple
    bottom: tuple
    height: int
    net_mismatch: int
    spec_mismatch: int
    original_crossings: int


def _net_ports(group):
    owner = {member: k for k, members in group["成员"].items() for member in members}
    net = {k: Counter() for k in group["成员"]}
    for src, dst, item, _, _ in group["逐口"]:
        if src in owner:
            net[owner[src]][item] += 1
        if dst in owner:
            net[owner[dst]][item] -= 1
    return net


def find_rows(group):
    """Preserve every member group while looking for a half-height production repeat."""
    parent = group["父"]
    walls = parent.get("墙口", [])
    h = parent["框"][3]
    keys = tuple(sorted(group["成员"]))
    if (
        not walls or h % 6 or not 2 <= len(keys) <= MAX_ROW_LEAVES
        or any(r["边"] != "左" for r in walls)
        or any(r["边"] not in ("左", "右") or "格" in r for r in parent["过界带"])
    ):
        return None
    mouths = sorted((r["起"] + 3 * i, r["矿"]) for r in walls for i in range(r["数"]))
    if [start for start, _ in mouths] != list(range(0, h, 3)):
        return None
    wall_halves = tuple(
        Counter(item for start, item in mouths if start // (h // 2) == i) for i in range(2)
    )
    outer = Counter((r["边"], r["向"], r["货"], r["速"]) for r in parent["过界带"])
    specs = parent["规格"]
    if wall_halves[0] != wall_halves[1] or any(n % 2 for n in (*outer.values(), *specs.values())):
        return None

    target_net = Counter({item: -n for item, n in wall_halves[0].items()})
    for (_, direction, item, rate), n in outer.items():
        if rate != 20:
            return None
        target_net[item] += (n // 2) * (1 if direction == "出" else -1)
    net = _net_ports(group)
    cargo = sorted(set(target_net).union(*(c.keys() for c in net.values())))
    spec_keys = sorted(specs)
    spec_vectors = {leaf: tuple(group["规格"][leaf].get(s, 0) for s in spec_keys) for leaf in keys}
    net_vectors = {leaf: tuple(net[leaf][item] for item in cargo) for leaf in keys}
    target_specs = tuple(specs[s] // 2 for s in spec_keys)
    target_ports = tuple(target_net[item] for item in cargo)
    links = Counter((a, b) for a, b, _ in group["组间及外线"] if a in net and b in net)

    def mismatch(selected, vectors, target):
        return sum(abs(sum(vectors[key][i] for key in selected) - n) for i, n in enumerate(target))

    def priority(top):
        selected = set(top)
        crossings = sum(n for (a, b), n in links.items() if (a in selected) != (b in selected))
        return (
            mismatch(top, net_vectors, target_ports),
            mismatch(top, spec_vectors, target_specs),
            crossings,
            abs(2 * len(top) - len(keys)),
            top,
        )

    # The two wall halves have identical supply, so put the first leaf in the top half.
    choices = ((keys[0], *more) for count in range(len(keys) - 1)
               for more in combinations(keys[1:], count))
    net_mismatch, spec_mismatch, crossings, _, top = min(map(priority, choices))
    bottom = tuple(k for k in keys if k not in top)
    return Rows(top, bottom, h // 2, net_mismatch, spec_mismatch, crossings)


def _local_group(group, keys, height):
    keys = set(keys)
    members = group["规格"]
    parent = group["父"]
    edges = [
        (a, b, item) for a, b, item in group["组间及外线"]
        if (a in keys or b in keys) and all(k in keys or k not in members for k in (a, b))
    ]
    return {
        "父": dict(parent, 框=[0, 0, parent["框"][2], height]),
        "规格": {k: members[k] for k in sorted(keys)},
        "组间及外线": edges,
        "种子": group.get("种子", 17),
    }


def _symmetric_mapping(top, bottom):
    def kinds(row, k):
        return tuple(sorted(row["规格"][k].items()))

    a, b = tuple(top["规格"]), tuple(bottom["规格"])
    if Counter(kinds(top, k) for k in a) != Counter(kinds(bottom, k) for k in b):
        return None
    choices = [[v for v in b if kinds(top, u) == kinds(bottom, v)] for u in a]
    edges = Counter(bottom["组间及外线"])
    for ordered in product(*choices):
        if len(set(ordered)) != len(b):
            continue
        rename = dict(zip(a, ordered, strict=True))
        if Counter((rename.get(u, u), rename.get(v, v), item)
                   for u, v, item in top["组间及外线"]) == edges:
            return rename
    return None


def _row_trees(group, height, table, width, tier):
    keys = tuple(group["规格"])
    if len(keys) > 5:
        return _layouts(group, table, tier)[:ROW_LAYOUTS]
    edges = group["组间及外线"]
    ranked = []

    def label(node, names):
        if node is None:
            return next(names)
        axis, left, right = node
        return axis, label(left, names), label(right, names)

    for tree in _general_shapes(len(keys), group["种子"]):
        slots = _rough_slots(tree, width, height)
        centres = [(x + w / 2, y + h / 2) for x, y, w, h in slots]

        def priority(order):
            pos = dict(zip(order, range(len(order)), strict=True))
            score = 0
            for a, b, _ in edges:
                if a in pos and b in pos:
                    x, y = centres[pos[a]]
                    u, v = centres[pos[b]]
                    score += abs(x - u) + abs(y - v)
                else:
                    leaf, side = (a, b) if a in pos else (b, a)
                    x, _, w, _ = slots[pos[leaf]]
                    score += x if side in ("墙", "左") else max(0, width - x - w)
            for k, (_, _, w, h) in zip(order, slots, strict=True):
                score += 0.15 * max(0, table.target[k] - w * h)
                score += 12 * max(0, max(a for a, _ in table.bodies[k]) - min(w, h))
            return score, order

        score, order = min(map(priority, permutations(keys)))
        ranked.append((score, len(ranked), label(tree, iter(order))))
    return [tree for _, _, tree in sorted(ranked)[:ROW_LAYOUTS]]


def _rename(tree, names):
    if isinstance(tree, str):
        return names[tree]
    axis, left, right = tree
    return axis, _rename(left, names), _rename(right, names)


def _cuts(entry):
    if entry.left is None:
        return ()
    return entry.split, _cuts(entry.left), _cuts(entry.right)


def _root_entries(table, row_pair, width, height, symmetric):
    ta, tb = row_pair
    top = table.best(ta, width, height, wall=True)
    bottom = table.best(tb, width, height, wall=True)
    if not top or not bottom:
        return ()
    ranked = sorted(
        (a.score + b.score, i, j)
        for i, a in enumerate(top) for j, b in enumerate(bottom)
    )
    if symmetric:
        # Keep both matched rows and boards of the same width with different row cuts.
        top_cuts, bottom_cuts = list(map(_cuts, top)), list(map(_cuts, bottom))
        matching, differing = [], []
        for item in ranked:
            _, i, j = item
            same_cuts = top_cuts[i] == bottom_cuts[j]
            (matching if same_cuts else differing).append(item)
        ranked = [item for pair in zip_longest(matching, differing) for item in pair if item is not None]
    return tuple(
        Entry(score, height, top[i], bottom[j]) for score, i, j in ranked[:ROOT_CHOICES]
    )


def proposals(group, *, tier=0, widths=None):
    """Generate alternatives with a quota-derived horizontal seam and exact child shapes."""
    rows = find_rows(group)
    if rows is None:
        return
    tier = min(2, max(0, tier))
    table = ShapeTable(group, tier=tier)
    shapes = (
        _root_shapes(group, table, tier) if widths is None
        else [(w, rows.height * 2) for w in dict.fromkeys(widths) if 6 <= w <= 54]
    )
    if not shapes:
        return
    top = _local_group(group, rows.top, rows.height)
    bottom = _local_group(group, rows.bottom, rows.height)
    a = _row_trees(top, rows.height, table, shapes[0][0], tier)
    rename = _symmetric_mapping(top, bottom)
    if rename:
        pairs = [(tree, _rename(tree, rename)) for tree in a]
    else:
        b = _row_trees(bottom, rows.height, table, shapes[0][0], tier)
        pairs = [(ta, b[i % len(b)]) for i, ta in enumerate(a)]
        pairs.extend((a[(i + 1) % len(a)], tb) for i, tb in enumerate(b))

    seen = set()
    per_width = PROPOSAL_LIMIT // len(shapes)
    for width, height in shapes:
        entries = [_root_entries(table, pair, width, rows.height, bool(rename)) for pair in pairs]
        count = 0
        # Explore each topology before asking for the next set of child sizes.
        for choices in zip_longest(*entries):
            for (ta, tb), entry in zip(pairs, choices, strict=True):
                if entry is None:
                    continue
                tree = (1, ta, tb)
                frames = frames_for(tree, width, height, entry)
                identity = tuple(sorted((leaf, *frame) for leaf, frame in frames.items()))
                if identity in seen:
                    continue
                seen.add(identity)
                yield _listed(tree), frames
                count += 1
                if count >= per_width:
                    break
            if count >= per_width:
                break


def independent_pool(group, tier, *, prepare, estimate):
    """Wider repeat-only tranche. Candidates still use the standard routed plan."""
    rows = find_rows(group)
    if rows is None or rows.net_mismatch:
        return []
    top = set(rows.top)
    leaf_cap = group["叶上限"]
    parent = group["父"]
    # Start near twice the machine footprint plus the continuous wall column.
    width = 1 + round(2 * body_area(parent) / parent["框"][3])
    widths = range(width, width + rows.height + 1)
    result = []
    for candidate in prepare(group, proposals(group, tier=tier, widths=widths)):
        leaves = candidate.plan["叶"]
        if any(
            a in leaves and b in leaves and (a in top) != (b in top)
            for a, b, _, _ in candidate.plan["线路"]
        ):
            continue
        if any(
            min(q["框"][2:]) < 8
            for q in leaves.values() if sum(q["规格"].values()) == leaf_cap
        ):
            continue
        candidate.prior = estimate(candidate)
        result.append(candidate)
    return result


def main():
    from driver import broad_estimate, main as run, prepare

    def pool(group, tier, wide=False):
        return independent_pool(group, tier, prepare=prepare, estimate=broad_estimate)

    run(pool_builder=pool)


if __name__ == "__main__":
    main()
