"""主体可装入，但运输截面或边口不足的真实合同。"""

import json
from pathlib import Path
import unittest
from time import monotonic, sleep
from 重写 import sections, spec, cuts, bare_table


class SectionTests(unittest.TestCase):
    def test_two_short_blocks_each_contribute_to_the_objective(self):
        from 重写 import upper
        from 重写.tests.test_replay import block
        q = block(15, 4, {"炼蓝铁块": 3},
                  [("上", "进", "蓝铁矿", 20), ("下", "出", "蓝铁块", 20)] * 3)
        p = upper.FreeRectPartitioner(q, m=3, optional_slots=False, max_machines=1)
        for i, width in enumerate((3, 3, 9)):
            p.model.add(p.widths[i] == width)
            p.model.add(p.heights[i] == 4)
        s = upper.cp.CpSolver()
        s.parameters.num_workers = 1
        self.assertEqual(s.solve(p.model), upper.cp.OPTIMAL)
        self.assertEqual([s.value(x) for x in p.starve_vars], [6, 6, 0])
        self.assertEqual(s.value(p.max_starve_var), 6)
        coeffs = dict(zip(p.model.proto.objective.vars, p.model.proto.objective.coeffs))
        self.assertTrue(all(coeffs.get(x.index, 0) > 0 for x in p.starve_vars))

    def test_fixed_window_counts_must_cross_a_hole_even_on_the_same_side(self):
        # 上方两邻块只能分别从 1..21 和 50..69 交接，中间 28 列不能消失。
        boxes = [(0, 12, 34, 33), (34, 12, 70, 33), (0, 33, 70, 48)]
        hole = {(x, y) for x in range(22, 50) for y in range(22, 52)}
        bands = sections.fixed_bands(boxes, hole)
        self.assertIn((28, 0, (0,), (1,)), bands[2, 0])
        # 同样的上边口，留出底部 4 行，允许四条带从中间穿过。
        partial = {(x, y) for x, y in hole if y < 44}
        self.assertIn((28, 4, (0,), (1,)), sections.fixed_bands(boxes, partial)[2, 0])

    def test_internal_ports_and_a_shared_edge_compete_for_the_same_tile_faces(self):
        from 重写 import upper
        from 重写.tests.test_replay import block
        q = block(24,12,{"炼蓝铁块":6, "碎蓝铁块":6},
                  [("上","进","蓝铁矿",20), ("下","出","蓝铁粉末",20)]*6)
        p = upper.FreeRectPartitioner(q, m=2, optional_slots=False, max_machines=6)
        p.model.add(p.widths[0] == 12)
        p.model.add(p.heights[0] == 12)
        p.model.add(p.counts[0]["炼蓝铁块"] == 4)
        p.model.add(p.cross_expr == 2)
        p.model.minimize(sum(p.transport_vars))
        s = upper.cp.CpSolver()
        s.parameters.num_workers = 1
        self.assertEqual(s.solve(p.model), upper.cp.OPTIMAL)
        # 六台炉与六台粉碎机之间有十二个蓝铁块端点。两条跨缝带不消除接触面。
        self.assertGreaterEqual(s.objective_value, 3)

    def test_a_shared_edge_cannot_take_direct_credit_at_both_ends(self):
        from 重写 import upper
        from 重写.tests.test_replay import block
        q = block(14, 8, {"炼蓝铁块":2, "碎蓝铁块":2},
                  [("上","进","蓝铁矿",20), ("下","出","蓝铁粉末",20)]*2)
        p = upper.FreeRectPartitioner(q, m=2, optional_slots=False, max_machines=2)
        p.model.add(p.widths[0] == 7)
        p.model.add(p.heights[0] == 8)
        p.model.add(p.counts[0]["炼蓝铁块"] == 2)
        p.model.add(p.cross_expr == 2)
        p.model.minimize(sum(p.transport_vars))
        s = upper.cp.CpSolver()
        s.parameters.num_workers = 1
        self.assertEqual(s.solve(p.model), upper.cp.OPTIMAL)
        # 通道至少有一方是运输单位。同一条边上的两处交接格不能共用。
        self.assertEqual(s.objective_value, 2)

    def test_first_rejection_returns_before_the_optional_second_proof(self):
        from 重写 import refinement
        q = self.cases["5"]
        other = sections.without_transit(q)
        lib = cuts.CutLibrary()
        until = monotonic() + 5
        with refinement.background(lib, until) as work:
            initial = lib.record_sections(q, deadline=until)
            self.assertEqual([r["kind"] for r in initial], ["L2"])
            self.assertTrue(lib.violated_by(q))
            self.assertFalse(lib.violated_by(other))
            while not lib.violated_by(other) and monotonic() < until:
                work.collect()
                sleep(0.01)
        self.assertTrue(lib.violated_by(other))
        self.assertTrue(all(cuts.cold_reverify_rule(r, timeout_s=2) for r in lib.rules.values()))

    def test_adjacent_turns_have_boundary_footprint_even_without_a_full_traverse(self):
        from 重写.tests.test_replay import block
        pins = [("上","进","源矿",20), ("右","出","源矿",20)]*5
        q = block(12, 12, {}, pins)
        # 两面各触及五个不同的端点，只有右上角可以兼作进出。
        self.assertGreaterEqual(spec.compute_exact_t_min(q), 9)

    def test_adjacent_direct_handoffs_have_no_per_belt_price(self):
        from 重写 import upper
        from 重写.tests.test_replay import block
        # 两个同样大小的框，每框两件 3×3。混装与分工只改变接线。
        q = block(14, 8, {"炼蓝铁块": 2, "碎蓝铁块": 2},
                  [("上","进","蓝铁矿",20), ("下","出","蓝铁粉末",20)]*2)

        def plan(iron):
            p = upper.FreeRectPartitioner(q, m=2, optional_slots=False, max_machines=2,
                                          is_to_leaf=False)
            p.model.add(p.widths[0] == 7)
            p.model.add(p.heights[0] == 8)
            p.model.add(p.counts[0]["炼蓝铁块"] == iron)
            p.model.add(p.cross_expr == (0 if iron == 1 else 2))
            r = p.solve(budget_s=2, workers=1)
            self.assertEqual(r.status, "FEASIBLE")
            return r

        mixed, separate = plan(1), plan(2)
        self.assertEqual((mixed.cross_belts, separate.cross_belts), (0, 2))
        self.assertLessEqual(separate.stats["objective"], mixed.stats["objective"])

    def test_upper_stops_a_block_that_forces_a_blocked_boundary(self):
        from 重写 import upper

        q = self.cases["19"]
        extra = [
            dict(id=230, 边="上", 向="进", 货="源矿", 速=20, 段=[52,56], 格=None),
            dict(id=231, 边="下", 向="出", 货="源石粉末", 速=20, 段=[52,56], 格=None),
        ]
        parent = dict(q, 框=[37,33,20,6], 规格=dict(q["规格"], 碎源矿=1),
                      过界带=q["过界带"] + extra)
        p = upper.FreeRectPartitioner(parent, m=2, optional_slots=False)
        for i, box in enumerate(((0,0,15,6),(15,0,20,6))):
            for v, value in zip(p.rects[i], box):
                p.model.add(v == value)
        p.model.add(p.cross_expr == 0)
        plan = p.solve(budget_s=2, workers=1)
        self.assertNotEqual(plan.status, "FEASIBLE")
        self.assertEqual(plan.stats["curve"]["rejections"]["section_capacity"], 1)

    def test_full_span_section_cut_is_usable_in_parent(self):
        from 重写 import upper
        rule = sections.reduce_failure(sections.project(self.cases["5"]), monotonic() + 2)
        self.assertTrue(any(x[0] == "y" for x in rule["limits"]))
        p = upper.FreeRectPartitioner(spec.make_problem("44"), m=2)
        self.assertTrue(p.install_cut_variant(rule))
        self.assertFalse(p.model.validate())

    def test_partition_charges_net_transit_to_the_correct_region(self):
        from 重写 import upper
        from 重写.tests.test_replay import block
        pins = [("左", "进", "蓝铁矿", 20, y) for y in range(10, 17)]
        pins += [("右", "出", "蓝铁矿", 20, y) for y in range(10, 16)]
        pins += [("上", "出", "蓝铁块", 20, 17), ("左", "进", "蓝铁矿", 20, 22),
                 ("下", "出", "蓝铁块", 20, 14)]
        q = block(14, 18, {"炼蓝铁块": 2}, pins)
        p = upper.FreeRectPartitioner(q, m=2, optional_slots=False, max_machines=1)
        for i in range(2):
            for z, value in zip(p.rects[i], (0, 9*i, 14, 9*i+9)):
                p.model.add(z == value)
        p.model.maximize(p.net_free_vars[0])
        solver = upper.cp.CpSolver()
        solver.parameters.num_workers = 1
        self.assertEqual(solver.solve(p.model), upper.cp.OPTIMAL)
        self.assertEqual(solver.value(p.net_free_vars[0]), 126 - 9 - 6*14)

    def test_other_goods_cannot_pay_for_internal_device_ports(self):
        from 重写.tests.test_replay import block
        pins = [("上", "进", "蓝铁矿", 20), ("下", "出", "蓝铁粉末", 20)] * 4
        q = block(18, 18, {"炼蓝铁块": 4, "碎蓝铁块": 4}, pins)
        before = spec.compute_exact_t_min(q)
        self.assertGreaterEqual(before, 2)
        bypass = [("左", "进", "源矿", 20), ("左", "出", "源矿", 20)] * 4
        extra = block(18, 18, q["规格"], pins + bypass)
        spec.validate_subblock_contract(extra)
        self.assertGreaterEqual(spec.compute_exact_t_min(extra), before)

    def test_local_consumption_only_absorbs_one_of_seven_ore_belts(self):
        from 重写.tests.test_replay import block
        pins = [("左", "进", "蓝铁矿", 20)] * 7 + [("右", "出", "蓝铁矿", 20)] * 6
        q = block(14, 9, {"炼蓝铁块": 1}, pins + [("上", "出", "蓝铁块", 20)])
        spec.validate_subblock_contract(q)
        self.assertIn(["x", 0, 13, 6], sections.project(q)["limits"])
        self.assertIsNone(sections.without_transit(q))
        self.assertEqual(spec.compute_true_net_free(q)["t_min"], 84)

    @classmethod
    def setUpClass(cls):
        cls.cases = json.loads((Path(__file__).parent / "fixtures/sections.json").read_text())

    def test_three_different_bottlenecks(self):
        for key, q in self.cases.items():
            with self.subTest(round=key):
                spec.validate_subblock_contract(q)
                self.assertEqual(bare_table.solve_l1_plus_cpsat(q, 1)[0], "FEASIBLE")
                facts = sections.project(q)
                self.assertTrue(sections.conflict(facts))
                self.assertEqual(sections.prove(facts, 1), "INFEASIBLE")
                plain = sections.without_transit(q)
                self.assertIsNotNone(plain)
                self.assertFalse(spec.check_material_balance(plain))
                self.assertLess(len(plain["过界带"]), len(q["过界带"]))

    def test_turning_through_a_window_needs_horizontal_space(self):
        facts = sections.project(self.cases["14"])
        self.assertTrue(
            any(
                side == "x" and start == 6 and count >= 1
                for side, start, stop, count in facts["limits"]
            )
        )
        wide = spec.relaxed_contract(self.cases["14"], drop_pin_slots=True)
        self.assertFalse(sections.conflict(sections.project(wide)))
        self.assertEqual(sections.prove(sections.project(wide), 2), "FEASIBLE")

    def test_renaming_does_not_move_through_contract_into_a_consumer(self):
        q = self.cases["5"]
        projected = sections.project(q)
        self.assertIn(["y", 0, 11, 4], projected["limits"])
        clipped = sections.without_transit(q)
        self.assertFalse(sections.matches(projected, clipped))

    def test_two_axis_bridge_can_support_both_directions(self):
        def pin(i, side, io, cargo):
            return dict(id=i, 边=side, 向=io, 货=cargo, 速=20, 段=[2, 2], 格=None)

        q = {
            "框": [2, 2, 1, 1],
            "规格": {},
            "过界带": [
                pin(0, "左", "进", "蓝铁矿"),
                pin(1, "右", "出", "蓝铁矿"),
                pin(2, "上", "进", "源矿"),
                pin(3, "下", "出", "源矿"),
            ],
        }
        p = sections.project(q)
        self.assertIn(["x", 0, 0, 1], p["limits"])
        self.assertIn(["y", 0, 0, 1], p["limits"])
        self.assertFalse(sections.conflict(p))
        self.assertEqual(sections.prove(p, 1), "FEASIBLE")
        self.assertEqual(spec.compute_true_net_free(q)["t_min"], 1)

    def test_frontier_and_independent_proof(self):
        q = self.cases["5"]
        lib = cuts.CutLibrary()
        rules = lib.record_sections(q, deadline=monotonic() + 5)
        self.assertIn("L2", {r["kind"] for r in rules})
        self.assertTrue(any(r["kind"] != "L2" for r in rules))
        self.assertTrue(any(r["kind"] == "L2" for r in lib.violated_by(q)))
        self.assertTrue(lib.violated_by(sections.without_transit(q)))
        for r in rules:
            self.assertTrue(cuts.cold_reverify_rule(r, timeout_s=3))

    def test_face_count_rule_can_reach_upper_without_freezing_items(self):
        from 重写 import upper

        q = self.cases["19"]
        rule = sections.reduce_failure(sections.project(q), monotonic() + 1)
        self.assertIsNotNone(rule)
        self.assertTrue(sections.full_edge_rule(rule))
        p = upper.FreeRectPartitioner(spec.make_problem("44"), m=2)
        self.assertTrue(p.install_cut_variant(rule))
        self.assertFalse(p.model.validate())
        widened = spec.relaxed_contract(self.cases["14"], drop_pin_slots=True)
        local = sections.reduce_failure(sections.project(self.cases["14"]), monotonic() + 1)
        self.assertFalse(p.install_cut_variant(local))
        self.assertFalse(sections.matches(local, widened))

    def test_projection_does_not_retain_pure_flow_after_a_local_supplier_appears(self):
        q = self.cases["5"]
        # 即使还看得到相同过界带数量，块内供需发生变化也必须重新计算。
        p = sections.project(q)
        touched = dict(q, 规格={**q["规格"], "炼蓝铁块": 1})
        self.assertFalse(sections.matches(p, touched))
        self.assertFalse(any(a[0] == "y" for a in sections.project(touched)["limits"]))
