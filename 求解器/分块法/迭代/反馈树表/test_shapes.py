"""裸装否证、形状反馈与统一拓扑的定向回归。"""

from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from shared import RUN, group_for, lines, model_key, output
from shapes import BarePacking, Engine, KEEP, ShapeTable, _general_shapes, _rough_slots, bare_result
from shapes import frozen, middle_area, render


def tiny_group(leaves=2):
    specs = {chr(ord("A") + i): {"炼蓝铁块": 1} for i in range(leaves)}
    return dict(父={"框": [20, 20, 20, 20]}, 规格=specs, 组间及外线=[], 种子=17)


def box(frames):
    return max(x+w for x, y, w, h in frames.values()), max(y+h for x, y, w, h in frames.values())


def turns(tree, before=None):
    if tree is None:
        return 0
    axis, low, high = tree
    return int(before is not None and before != axis) + max(turns(low, axis), turns(high, axis))


class ShapeTests(TestCase):
    def setUp(self):
        RUN.mkdir(parents=True, exist_ok=True)
        work = TemporaryDirectory(dir=RUN, prefix="形状测试-")
        self.addCleanup(work.cleanup)
        self.path = Path(work.name)

    def test_narrow_wall_and_pole_collision(self):
        self.assertIn(bare_result(((3, 3, 4),), 5, 15, True), ("FEASIBLE", "OPTIMAL"))
        self.assertEqual(bare_result(((4, 6, 1),), 4, 7, False), "INFEASIBLE")
        self.assertEqual(bare_result(((5, 5, 3),), 12, 9, False), "INFEASIBLE")
        self.assertIn(bare_result(((4, 6, 1),), 6, 6, False), ("FEASIBLE", "OPTIMAL"))

    def test_unknown_is_forwarded_and_disk_cache_shares_rotation(self):
        journal = self.path / "裸装表.jsonl"
        with patch("shapes.bare_result", return_value="UNKNOWN") as solve:
            self.assertTrue(BarePacking(journal).packable(((3, 3, 1),), 11, 5, False))
            self.assertTrue(BarePacking(journal).packable(((3, 3, 1),), 5, 11, False))
        self.assertEqual(solve.call_count, 1)
        row, = lines(journal)
        self.assertEqual(row["CP"], "UNKNOWN")
        self.assertEqual(row["宽高"], [5, 11])

    def test_equal_area_has_no_aspect_penalty(self):
        packing = BarePacking(self.path / "裸装表.jsonl")
        table = ShapeTable({"L": ((3, 3, 2),)}, Counter(), packing, {})
        tall, = table.best("L", 4, 15)
        square, = table.best("L", 6, 10)
        self.assertEqual(tall.score, square.score)

    def test_feedback_reopens_same_parent_with_changed_split(self):
        group = tiny_group()
        engine = Engine(group, self.path)
        tree = [0, "A", "B"]
        choices = engine.table.best(tree, 24, 10)
        self.assertEqual(len(choices), KEEP)
        self.assertEqual(len({x.cut for x in choices}), KEEP)
        first = choices[0].cut
        wrong = [20, 20, first, 10]
        status = [("A", dict(框=wrong, 过界带=[]), "没结论")] * 10
        engine.configs = [(frozen(tree), 24, 10)]
        engine.update(status, tree=tree, parent_size=(24, 10))
        self.assertNotEqual(engine.table.best(tree, 24, 10)[0].cut, first)
        picked, frames, _ = next(engine.proposals())
        self.assertEqual(picked, tree)
        self.assertNotEqual(frames["A"][2], first)
        self.assertEqual(Engine(group, self.path).shape_stats["A", first, 10, False].missed, 10)
        for _ in range(3):
            engine.update(status, tree=tree, parent_size=(24, 10))
            list(engine.proposals())
        self.assertEqual(engine.revisit_counts[frozen(tree), 24, 10], 2)
        engine.update(status, tree=tree, parent_size=(10, 24))
        self.assertTrue(all(box(frames) == (24, 10) for _, frames, _ in engine.proposals()))

    def test_shape_negative_requires_complete_original_no_lane_proof(self):
        group = tiny_group()
        engine = Engine(group, self.path)
        q = dict(版本=1, 框=[20, 20, 9, 10], 规格=group["规格"]["A"], 过界带=[])
        fixed = dict(记录="证据", CP="INFEASIBLE")
        engine.update([("A", q, "证无解", fixed)])
        self.assertFalse(engine.blocks("A", q))
        self.assertTrue(engine.table.best("A", 9, 10))

        proof = self.path / fixed["记录"]
        output(proof / "题目.json", q)
        output(proof / "条件.json", model_key(q, [("右", "进", "蓝铁矿", 0, 5, 0)]))
        output(proof / "结果.json", dict(状态="证无解", CP="INFEASIBLE", 工作线程=1))
        engine.update([("A", q, "证无解", fixed)])
        self.assertFalse(engine.blocks("A", q))
        self.assertTrue(engine.table.best("A", 9, 10))

        output(proof / "条件.json", model_key(q))
        engine.update([("A", q, "证无解", fixed)])
        moved = dict(q, 框=[21, 19, 9, 10])
        self.assertTrue(engine.blocks("A", moved))
        self.assertFalse(engine.table.best("A", 9, 10))
        flowed = dict(q, 过界带=[dict(边="左", 向="进", 货="蓝铁矿", 速=20)])
        self.assertFalse(engine.blocks("A", flowed))
        reopened = Engine(group, self.path)
        self.assertTrue(reopened.blocks("A", q))
        self.assertFalse(reopened.table.best("A", 9, 10))

    def test_templates_cover_columns_and_alternating_nested_depth(self):
        forms = list(_general_shapes(9, 17))
        self.assertTrue({"2列", "3列", "4列", "多层"} <= {name for name, _ in forms})
        self.assertTrue(any(name == "多层" and turns(tree) >= 2 for name, tree in forms))
        slots = _rough_slots((0, "small", (1, "big0", "big1")), {"small": 20, "big0": 45, "big1": 35}, 30, 20)
        self.assertAlmostEqual(slots["small"][2], 6.0)
        self.assertAlmostEqual(slots["big0"][3], 11.25)

    def test_regression_and_strict_parent_area_filter(self):
        for n, dims in ((18, (18, 18)), (24, (19, 24))):
            group = group_for(n, "甲")
            engine = Engine(group, self.path / str(n))
            roots = [(w, h) for _, w, h in engine.configs]
            mid = middle_area(group, sum(engine.table.areas.values()))
            distances = [abs(w*h - mid) for w, h in roots]
            self.assertEqual(distances, sorted(distances))
            trees = [tree for kind, tree in engine.layouts if kind == "纵叠"]
            self.assertTrue(any(all(h == 6 for _, _, _, h in frames.values())
                                for tree in trees for entry in engine.table.best(tree, *dims)
                                for _, frames in [render(tree, entry, *dims)]))
            self.assertIn(dims, roots)
            reduced = engine.proposals(dims[0] * dims[1])
            self.assertTrue(all(box(f)[0] * box(f)[1] < dims[0] * dims[1] for _, f, _ in reduced))
            by_area = sorted((v for v in engine.configs if v[1] * v[2] < dims[0]*dims[1]),
                             key=lambda v: -v[1]*v[2])
            self.assertEqual(engine.active, by_area)
            self.assertGreaterEqual(engine.page_info["pages"], 1)



class LayoutDiversityTests(TestCase):
    def test_wall_score_ranks_multimachine_columns_before_cramped_or_full_width_slots(self):
        from shapes import _bands, _layouts
        group = tiny_group(8)
        group["组间及外线"] = [("墙", k, "矿") for k in group["规格"] for _ in range(2)]
        balanced = _bands((4, 4), 0)
        skewed = _bands((6, 2), 0)
        full_width = _bands((8,), 0)
        def unlabel(t):
            return None if isinstance(t, str) else (t[0], unlabel(t[1]), unlabel(t[2]))
        # 三种树全收，名次只受实际 score 影响，保底名额无法让测试通过。
        for side, count, height in ((3, 6, 36), (5, 3, 42)):
            group["父"].update(框=[0, 0, 40, height], 墙口=[{"数": height//3}])
            bodies = {k: ((side, side, count),) for k in group["规格"]}
            areas = dict.fromkeys(bodies, side * side * count)
            with patch("shapes._general_shapes", return_value=[
                ("候选", t) for t in (full_width, skewed, balanced)
            ]):
                layouts = _layouts(group, areas, bodies)
            self.assertEqual([unlabel(tree) for _, tree in layouts], [balanced, skewed, full_width])

    def test_wall_catalogue_keeps_balanced_columns_and_category_reserves(self):
        from shapes import _bands, _layouts, _parts, _pattern, body_shapes, TOPOLOGIES
        group = tiny_group(8)
        group["父"].update(框=[0, 0, 30, 36], 墙口=[{"数": 12}])
        for i, k in enumerate(group["规格"]):
            group["规格"][k] = {"炼蓝铁块": 6} if i < 6 else {"砂叶整圈种植": 3}
            if i < 6:
                group["组间及外线"].extend([("墙", k, "矿")] * 2 + [(k, "右", "货")])
        bodies = {k: body_shapes(v) for k, v in group["规格"].items()}
        areas = {k: sum(a*b*n for a,b,n in v) for k,v in bodies.items()}
        layouts = _layouts(group, areas, bodies)
        def unlabel(t):
            return None if isinstance(t, str) else (t[0], unlabel(t[1]), unlabel(t[2]))
        trees = {_pattern(unlabel(t)) for _, t in layouts}
        self.assertEqual(len(trees), TOPOLOGIES)
        counts = Counter(kind for kind,_ in layouts)
        for count in (2, 3):
            even = next(iter(_parts(len(bodies), count)))
            balanced = {_pattern(_bands(even[i:]+even[:i], 0)) for i in range(count)}
            self.assertTrue(trees & balanced, (count, counts))
        for name in ("2列", "3列", "多层"):
            self.assertGreaterEqual(counts[name], 3)
        self.assertEqual((counts["纵叠"], counts["横排"]), (1, 1))


if __name__ == "__main__":
    main()
