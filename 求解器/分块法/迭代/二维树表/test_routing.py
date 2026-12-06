from collections import Counter
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest

from routing import _read_members, group_for, materialize
from plans import neighbours, rebuild, segments


def letter_group(pairs):
    members = dict(A=["a"], B=["b"], C=["c"], D=["d"])
    return dict(
        父=dict(版本=1, 框=[0, 0, 8, 8], 过界带=[]),
        成员=members,
        规格={k: {} for k in members},
        逐口=pairs,
    )


class RoutingTests(unittest.TestCase):
    def test_old_members_and_finer_cap(self):
        for n, size, cut in [(18, 3, 0), (24, 4, 0), (44, 8, 6)]:
            g = group_for(n, "甲")
            self.assertEqual(len(g["成员"]), size)
            self.assertEqual(g["组间切断"], cut)
            self.assertEqual(g["分组状态"], "OPTIMAL")
            for unit_group in g["规格"].values():
                self.assertIn(sum(unit_group.values()), (4, 6) if n == 44 else (6,))
        g = group_for(44, "甲细")
        self.assertEqual(g["叶上限"], 5)
        self.assertGreater(len(g["成员"]), 8)
        self.assertLessEqual(max(map(len, g["成员"].values())), 5)

    def test_members_projection_discards_original_leaf_order(self):
        members = group_for(44, "甲细")["成员"]
        self.assertGreaterEqual(len(members), 10)
        units = sorted(u for group in members.values() for u in group)
        expected = sorted(units[i::10] for i in range(10))

        def load(mapping, extra):
            assignments = {}
            for old_leaf, group in mapping:
                for unit in group:
                    spec, number = unit.rsplit("/", 1)
                    assignments[f"无关名字/{spec}.{number}"] = old_leaf
            doc = {"机器归属": assignments, "切树": extra, "逐线": extra}
            return _read_members(SimpleNamespace(read_text=lambda: json.dumps(doc)), units)

        self.assertEqual(load(enumerate(expected), "旧图甲"), expected)
        self.assertEqual(load(enumerate(reversed(expected)), "旧图乙"), expected)

    def test_wall_counts_follow_true_frame_geometry(self):
        g = group_for(44, "甲")
        right = ("L00", "L01", "L06", "L07")
        left = ("L02", "L03", "L04", "L05")

        def frames(heights):
            f = {k: (0, sum(heights[:i]), 16, h) for i, (k, h) in enumerate(zip(left, heights))}
            r = [10, 10, 8, 8]
            f.update({k: (16, sum(r[:i]), 12, h) for i, (k, h) in enumerate(zip(right, r))})
            return f

        for heights in ([9, 9, 9, 9], [6, 12, 9, 9]):
            plan, routes, transits = materialize(g, frames(heights))
            self.assertEqual(rebuild(deepcopy(plan)), plan)
            self.assertEqual(plan["父"]["框"], [0, 0, 28, 36])
            for k, h in zip(left, heights):
                self.assertEqual(len(plan["叶"][k]["墙口"]), h // 3)
                self.assertEqual([r["起"] for r in plan["叶"][k]["墙口"]], list(range(0, h, 3)))
            self.assertTrue(all("墙口" not in plan["叶"][k] for k in right))
            capacity = {
                (k, other): len(slots)
                for k in plan["叶"]
                for (other, _), slots in neighbours(plan, k).items()
            }
            used = Counter()
            for a, b, _, n in plan["线路"]:
                used[tuple(sorted((a, b)))] += n
            for (a, b), n in used.items():
                self.assertLessEqual(n, capacity.get((a, b), capacity.get((b, a))))
            self.assertEqual(sum(transits.values()), sum(max(0, len(path) - 2) for _, path in routes))
        with self.assertRaisesRegex(ValueError, "切断取货口"):
            materialize(g, frames([8, 10, 9, 9]))

    def test_t_junction_limits_direct_use_and_allows_detour(self):
        frames = dict(A=[0, 0, 4, 4], B=[0, 4, 4, 4], C=[4, 0, 4, 3], D=[4, 3, 4, 5])
        g = letter_group([["a", "d", "货", i, i] for i in range(4)])
        plan, routes, transits = materialize(g, frames)
        self.assertIn(["A", "D", "货", 1], plan["线路"])
        self.assertEqual(len(routes), 4)
        self.assertEqual(sum(transits.values()), 3)
        self.assertIn(("右", "出", "货", 3, 3, 1), segments(plan, "A"))
        self.assertEqual(rebuild(deepcopy(plan)), plan)

    def test_opposite_directions_share_capacity(self):
        g = letter_group([["a", "b", "去", i, i] for i in range(2)] +
                         [["b", "a", "回", i, i] for i in range(2)])
        for key in ("成员", "规格"):
            g[key].pop("C")
            g[key].pop("D")
        fs = dict(A=[0, 0, 4, 3], B=[4, 0, 4, 3])
        with self.assertRaisesRegex(ValueError, "共边容量"):
            materialize(g, fs)
        fs["A"][3] = fs["B"][3] = 4
        self.assertEqual(
            materialize(g, fs)[0]["线路"], [["A", "B", "去", 2], ["B", "A", "回", 2]]
        )

    def test_reject_balanced_areas_with_overlap_and_hole(self):
        g = letter_group([])
        with self.assertRaisesRegex(ValueError, "重叠"):
            materialize(
                g, dict(A=[0, 0, 4, 4], B=[0, 4, 4, 4], C=[3, 0, 4, 4], D=[4, 4, 4, 4])
            )


if __name__ == "__main__":
    unittest.main()
