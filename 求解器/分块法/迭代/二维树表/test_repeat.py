from collections import Counter
from copy import deepcopy
from itertools import islice
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "树表"))

from repeat2d import find_rows, proposals
from routing import group_for, materialize


def kinds(group, keys):
    return Counter(tuple(sorted(group["规格"][k].items())) for k in keys)


class RepeatedRowsTest(unittest.TestCase):
    def test_partition_preserves_members_and_balances_two_independent_rows(self):
        for mode in ("甲", "甲细"):
            with self.subTest(mode=mode):
                group = group_for(44, mode)
                before = deepcopy(group)
                rows = find_rows(group)
                self.assertEqual(group, before)
                self.assertEqual(rows.height * 2, group["父"]["框"][3])
                self.assertEqual(set(rows.top) | set(rows.bottom), set(group["成员"]))
                self.assertFalse(set(rows.top) & set(rows.bottom))
                mismatches = rows.net_mismatch, rows.spec_mismatch, rows.original_crossings
                self.assertEqual(mismatches, (0, 0, 0))
        self.assertIsNone(find_rows(group_for(24, "甲")))

    def test_generated_repeat_uses_real_row_geometry_and_wall_port_ownership(self):
        group = group_for(44, "甲")
        rows = find_rows(group)
        self.assertEqual(kinds(group, rows.top), kinds(group, rows.bottom))
        independent_repeats = []
        different_children = False
        for tree, frames in islice(proposals(group), 90):
            self.assertEqual(tree[0], 1)
            self.assertTrue(all(frames[k][1] + frames[k][3] <= rows.height for k in rows.top))
            self.assertTrue(all(frames[k][1] >= rows.height for k in rows.bottom))
            plan, _, _ = materialize(group, frames)
            crossings = sum(
                n for a, b, _, n in plan["线路"]
                if a in frames and b in frames and (a in rows.top) != (b in rows.top)
            )
            for members in (rows.top, rows.bottom):
                self.assertEqual(sum(len(plan["叶"][k].get("墙口", [])) for k in members), 6)
            top_dims = Counter(tuple(frames[k][2:]) for k in rows.top)
            bottom_dims = Counter(tuple(frames[k][2:]) for k in rows.bottom)
            different_children |= top_dims != bottom_dims
            if crossings == 0 and top_dims == bottom_dims:
                independent_repeats.append(frames)
        self.assertTrue(different_children)
        self.assertTrue(independent_repeats)
        self.assertTrue(any(
            len({tuple(frames[k][2:]) for k in rows.top}) > 1 for frames in independent_repeats
        ))


if __name__ == "__main__":
    unittest.main()
