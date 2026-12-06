"""Tests for shape alternatives and independent validation of the cut trees."""

from collections import Counter
from itertools import islice
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "树表"))
from grouping import make
from shape_table import KEEP, ShapeTable, frames_for, proposals


def read_tree(tree, frames):
    """Check a tree against rectangles without using the table's split data."""
    if isinstance(tree, str):
        return frames[tree]
    axis, left, right = tree
    x, y, w, h = read_tree(left, frames)
    u, v, a, b = read_tree(right, frames)
    if axis == 0:
        assert (u, v, b) == (x + w, y, h)
        return x, y, w + a, h
    assert (u, v, a) == (x, y + h, w)
    return x, y, w, h + b


def turns(tree, previous=None):
    if isinstance(tree, str):
        return 0
    axis, left, right = tree
    return int(previous is not None and axis != previous) + max(
        turns(left, axis), turns(right, axis)
    )


class ShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.steel = {n: make(n, "甲", 17) for n in (18, 24)}
        cls.wall = make(44, "甲", 17)

    def test_multiple_unequal_splits_at_same_parent_size(self):
        table = ShapeTable(self.steel[18])
        tree = [1, "L00", "L01"]
        entries = table.best(tree, 21, 18)
        self.assertEqual(len(entries), KEEP)
        self.assertEqual(len({entry.split for entry in entries}), KEEP)
        self.assertTrue(any(entry.split != 9 for entry in entries))
        for entry in entries:
            frames = frames_for(tree, 21, 18, entry)
            self.assertEqual(read_tree(tree, frames), (0, 0, 21, 18))

    def test_descendant_alternatives_survive_single_root_split(self):
        group = {"规格": {k: {"炼蓝铁块": 1} for k in "abcd"}, "组间及外线": []}
        tree = [0, [1, "a", "b"], [1, "c", "d"]]
        table = ShapeTable(group, tier=1)
        entries = table.best(tree, 7, 12, wall=True)
        frames = [frames_for(tree, 7, 12, entry) for entry in entries]
        self.assertEqual({entry.split for entry in entries}, {4})
        self.assertGreater(len(frames), 1)
        self.assertEqual(len({str(row) for row in frames}), len(frames))
        self.assertTrue(
            all((y % 3, h % 3) == (0, 0) for row in frames for x, y, _, h in row.values() if x == 0)
        )

    def test_wall_only_constrains_left_subtree_and_preserves_general_trees(self):
        seen = set()
        staggered = mixed = False
        for tree, frames in islice(proposals(self.wall), 500):
            x, y, _, height = read_tree(tree, frames)
            self.assertEqual((x, y, height), (0, 0, 36))
            self.assertEqual(frames.keys(), self.wall["规格"].keys())
            wall_leaves = [box for box in frames.values() if box[0] == 0]
            self.assertTrue(all(box[1] % 3 == box[3] % 3 == 0 for box in wall_leaves))
            self.assertEqual(sum(box[3] // 3 for box in wall_leaves), 12)
            staggered |= any(x and (y % 3 or h % 3) for x, y, _, h in frames.values())
            mixed |= turns(tree) >= 2
            identity = tuple(sorted((k, *box) for k, box in frames.items()))
            self.assertNotIn(identity, seen)
            seen.add(identity)
        self.assertTrue(staggered)
        self.assertTrue(mixed)

    def test_regression_stack_catalog_contains_compact_baselines(self):
        for n, expected in ((18, (18, 18)), (24, (19, 24))):
            group = self.steel[n]
            counts = Counter()
            for tree, frames in islice(proposals(group), 40):
                if all(x == 0 and h == 6 for x, _, _, h in frames.values()):
                    counts[tuple(read_tree(tree, frames)[2:])] += 1
            self.assertGreater(counts[expected], 0)


if __name__ == "__main__":
    unittest.main()
