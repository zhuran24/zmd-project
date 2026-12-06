"""44 丁反馈补试。由机器成员与尺寸估计生成三列切树，重新问叶合同。"""

import argparse
from collections import Counter
from heapq import nsmallest
from itertools import permutations, product

import driver
from grouping import SIZES, SPECS
from shape_table import ShapeTable, frames_for


ROOT_WIDTHS = ((42, 44, 46), (40, 48, 50), (38, 52, 54))
ROOT_KEEP = 36
SHAPE_KEEP = 8


def stack(axis, leaves):
    if len(leaves) == 1:
        return leaves[0]
    middle = len(leaves) // 2
    return axis, stack(axis, leaves[:middle]), stack(axis, leaves[middle:])


def ends(group):
    lines = group["组间及外线"]
    return (
        Counter(b for a, b, _ in lines if a == "墙"),
        Counter(a for a, b, _ in lines if b == "右"),
    )


def layouts(group, wall_load, right_load):
    """墙口送矿、组间加工、钢块出界分别构成三列。"""
    mine = {k for k, load in wall_load.items() if load >= 2}
    for extra in sorted(wall_load.keys() - mine):
        left = mine | {extra}
        inside = group["成员"].keys() - left - right_load.keys()
        for a, b, c in product(*(permutations(sorted(keys)) for keys in (left, inside, right_load))):
            # 按墙列首尾叶字典序保留一半上下顺序。这里只裁搜索样本。
            if a[0] < a[-1]:
                yield 0, stack(1, a), (0, stack(1, b), stack(1, c))


def handling_limits(group, right_load):
    """按大机身数和终钢出线给高度偏好，用于筛选本批宽框。"""
    limits = {}
    for leaf, specs in group["规格"].items():
        sizes = Counter()
        for spec, count in specs.items():
            sizes[tuple(sorted(SIZES[SPECS[spec]["机型"]]))] += count
        squares = sizes[5, 5]
        mills = sizes[4, 6]
        if squares >= 2:
            limits[leaf] = (10, 11 + bool(mills))
        elif squares and right_load[leaf]:
            limits[leaf] = (8, 9)
        elif squares or mills:
            limits[leaf] = (7, 8)
        else:
            limits[leaf] = (6, 6)
    return limits


def root_frames(table, trees, width, height, limits):
    for tree in trees:
        for row in table.best(tree, width, height, True):
            frames = frames_for(tree, width, height, row)
            if all(h >= limits[k][0] for k, (_, _, _, h) in frames.items()):
                yield tree, frames


def pressure(candidate, limits, wall_load):
    total = 0.0
    for leaf, q in candidate.plan["叶"].items():
        w, h = q["框"][2:]
        lanes = len(q["过界带"])
        wall = len(q.get("墙口", ()))
        transits = candidate.transits.get(leaf, 0)
        total += (lanes**2 + 4 * transits**2) / ((w - bool(wall)) * h)
        total += 2 * max(0, limits[leaf][1] - min(w, h))
        if wall:
            total += 2 * abs(wall - wall_load[leaf])
    return 75 * total


def candidate_pool(group, tier, _wide=False):
    wall_load, right_load = ends(group)
    trees = list(layouts(group, wall_load, right_load))
    limits = handling_limits(group, right_load)
    height = group["父"]["框"][3]
    candidates = {}
    for width in ROOT_WIDTHS[tier]:
        table = ShapeTable(group, tier=2, keep=SHAPE_KEEP)
        possible = {}
        stream = root_frames(table, trees, width, height, limits)
        for candidate in driver.prepare(group, stream):
            if candidate.geom in possible:
                continue
            candidate.prior += pressure(candidate, limits, wall_load)
            possible[candidate.geom] = candidate
        best = nsmallest(ROOT_KEEP, possible.values(), key=lambda c: c.prior)
        candidates.update((c.geom, c) for c in best)
    return list(candidates.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", default="反馈补试")
    parser.add_argument("--tiers", type=int, nargs="+", choices=(0, 1, 2), default=[0, 1, 2])
    parser.add_argument("--rounds", type=int, default=22)
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--budget", type=float, default=900)
    args = parser.parse_args()
    if min(args.rounds, args.seconds, args.budget) <= 0:
        parser.error("轮数与时限须为正")
    driver.install()
    import construct
    import fixture_retry
    import transfer

    construct.mixed_fixture = transfer.mixed_fixture = fixture_retry.mixed_fixture
    from runspace import batch_path
    driver.find(
        batch_path(driver.RUN / args.batch), 44, "丁", args.tiers, args.rounds,
        args.seconds, args.budget, False, pool_builder=candidate_pool,
    )


if __name__ == "__main__":
    main()
