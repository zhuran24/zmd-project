"""初解需要带完整分配并通过当前题面检查，切分粒度只限制指定的搜索。"""

from __future__ import annotations

import unittest
from time import monotonic
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from 重写 import upper, solver, spec, scheduling, cuts
from 重写.accept import safe_tmpdir


class FirstPlan(unittest.TestCase):
    def test_last_invalid_improvement_keeps_the_previous_usable_plan_and_hints(self):
        # 以两个微型模型复现同一轮优化中的两次回调。第二次跨带更少，但会碰到惰性割。
        m = upper.cp.CpModel()
        cost = m.new_int_var(0, 3, "cross")
        m.minimize(cost)
        part = SimpleNamespace(
            partition_objective=cost, max_def_var=0, max_starve_var=None,
            decode_with_slots=lambda r: ({}, [{"id":r.value(cost)}],
                                         [{"src":0, "dst":1, "n":r.value(cost)}], [0]),
            _partition_violations=lambda r, *_: {"cut_hits":[0]} if r.value(cost)==1 else None,
        )
        keeper = upper._FixedImprover(part, None, SimpleNamespace(objective=3))
        for value in (2, 1):
            model = m.clone()
            model.add(cost == value)
            s = upper.cp.CpSolver()
            s.parameters.num_workers = 1
            s.solve(model, keeper)
        self.assertEqual(keeper.best.values, [2])
        self.assertEqual(keeper.best.decoded[1], [{"id":2}])
        self.assertEqual(keeper.rejected, 1)

    def test_real_candidate_does_not_reset_the_clock_on_every_small_gain(self):
        p = upper.FreeRectPartitioner(spec.make_problem("219"), m=12)
        t = p.t_build_start
        p.curve.fixed_valid_s = 1.2
        p.curve.first_valid = 2.5
        cb = upper._StagnationWatchdogCallback(
            p, None, t, None, t + 90, t_base_build=1.2, workers=8,
            prior_best_primary_sig=(0, 194), prior_last_improve_t=t + 44.9,
            prior_floor_calibrated=True,
        )
        # 上一秒仍有细小改善也不能无限延长这张可用分法。
        self.assertTrue(cb._should_stop_locked(t + 45))
        self.assertIsNone(cb.est_verify_s)

    def test_cold_factory_reserves_a_district_attempt_without_charging_all_waves(self):
        policy = scheduling.SplitPolicy(219, 12, cap=22)
        budget = policy.search_budget(180, 1, factory=True)
        self.assertLessEqual(budget, 45)
        region = scheduling.initial_child_window(180-budget, 12, factory=True)
        self.assertGreaterEqual(region, 10)
        self.assertLessEqual(region, 20)
        self.assertLessEqual(scheduling.initial_child_window(2, 12, factory=True), 2)

    def test_next_lease_does_not_restart_an_unaffordable_root_build(self):
        with TemporaryDirectory(dir=safe_tmpdir()) as folder:
            cfg = solver.SolverConfig(workers=1, portfolio_lanes=1, shared_hub_dir=folder,
                                      split_caps=(22, 8))
            result = solver.solve_contract(spec.make_problem("219"), config=cfg,
                                           root_k=12, budget_s=0.4)
        self.assertEqual(result.status, "UNKNOWN")
        self.assertFalse(result.proven_infeasible)
        self.assertEqual(len(result.stats["work_units"]), 1)

    def test_root_keeps_a_validated_assignment_even_if_free_search_never_runs(self):
        p = upper.FreeRectPartitioner(
            spec.make_problem("219", empty_rect=[6, 6]),
            m=8,
            optional_slots=False,
            max_machines=32,
            target_empty_rect=[6, 6],
        )
        result = p.solve(budget_s=15, workers=4, seed=35116, max_lazy_rounds=0)
        self.assertEqual(result.status, "FEASIBLE")
        self.assertFalse(result.proven_infeasible)
        self.assertEqual(len(result.blocks), 8)
        curve = result.stats["curve"]
        self.assertEqual(curve["solution_source"], "fixed")
        self.assertIsNone(curve["t_first_raw_sol"])
        self.assertGreater(curve["t_first_usable_s"], 0)
        self.assertEqual(curve["fixed_attempts"][-1]["outcome"], "accepted")
        for q in result.blocks:
            spec.validate_subblock_contract(q)
            self.assertLessEqual(sum(q["规格"].values()), 32)
        self.assertEqual(sum(sum(b["规格"].values()) for b in result.blocks), 219)
        self.assertEqual(len(p.model.proto.solution_hint.vars), len(p.model.proto.variables))
        checker = upper.cp.CpSolver()
        checker.parameters.num_workers = 1
        checker.parameters.fix_variables_to_their_hinted_value = True
        checker.parameters.max_time_in_seconds = 3
        self.assertIn(checker.status_name(checker.solve(p.model)), upper.OK_STATUS)
        self.assertEqual(checker.objective_value, result.stats["objective"])

    def test_unusable_hints_do_not_allow_an_entire_cold_window_to_pass(self):
        p = upper.FreeRectPartitioner(spec.make_problem("219", empty_rect=[6, 6]), m=8)
        p.curve.fixed_attempts.append({"outcome": "rejected"})
        start = p.t_build_start
        cb = upper._StagnationWatchdogCallback(
            p, None, start, None, start + 800, t_base_build=0.5
        )
        self.assertFalse(cb._should_stop_locked(start + 2))
        self.assertTrue(cb._should_stop_locked(start + 6))
        self.assertEqual(p.curve.stop, "initial_stall")

    def test_bad_warm_assignment_cannot_return_a_plan_or_proof(self):
        class BlockAll:
            def find_violations(self, blocks):
                return [(0, {"kind": "L1", "id": "blocked"})]

        p = upper.FreeRectPartitioner(spec.make_problem("219", empty_rect=[6, 6]), m=8)
        res = p.solve(
            budget_s=8, workers=4, seed=35116, max_lazy_rounds=0, cut_library=BlockAll()
        )
        self.assertEqual(res.status, "UNKNOWN")
        self.assertFalse(res.proven_infeasible)
        curve = res.stats["curve"]
        self.assertIsNone(curve["t_first_usable_s"])
        self.assertTrue(any(a.get("cut_hits") for a in curve["fixed_attempts"]))
        self.assertLess(len(p.model.proto.solution_hint.vars), len(p.model.proto.variables))

    def test_a_rejected_first_attempt_does_not_poison_the_next_one(self):
        class BlockFirst:
            calls = 0

            def find_violations(self, blocks):
                self.calls += 1
                return [(0, {"kind": "L1", "id": "blocked"})] if self.calls == 1 else []

        p = upper.FreeRectPartitioner(
            spec.make_problem("219", empty_rect=[6, 6]), m=8, max_machines=32
        )
        res = p.solve(
            budget_s=20, workers=4, seed=35116, max_lazy_rounds=0, cut_library=BlockFirst()
        )
        self.assertEqual(res.status, "FEASIBLE")
        tries = res.stats["curve"]["fixed_attempts"]
        self.assertTrue(tries[0]["cut_hits"])
        self.assertEqual(tries[-1]["outcome"], "accepted")


class ShallowTrial(unittest.TestCase):
    def test_caps_bound_only_the_requested_levels(self):
        cfg = solver.SolverConfig(split_caps=(22, 8))
        self.assertEqual(cfg.max_recursion_depth, 2)
        root = scheduling.SplitPolicy(219, 12, cap=cfg.split_caps[0])
        self.assertEqual(
            (root.current.slots, root.current.cap, root.current.optional), (12, 22, False)
        )
        for n in (17, 22, 32):
            child = scheduling.SplitPolicy(n, cap=cfg.split_caps[1])
            self.assertEqual(child.current.cap, 8)
            self.assertGreaterEqual(child.current.slots * 8, n)
            self.assertFalse(child.exhaust())
        self.assertIsNone(solver.SolverConfig().max_recursion_depth)
        with self.assertRaises(ValueError):
            solver.SolverConfig(split_caps=(22, 0))
        with self.assertRaises(ValueError):
            solver.SolverConfig(split_caps=(22, 8), max_recursion_depth=3)

    def test_impossible_cap_does_not_disprove_the_parent(self):
        def no_leaf(*args, **kwargs):
            raise AssertionError("两块各八台不可能装完十八台")

        lib = cuts.CutLibrary()
        out = solver.solve_node(
            spec.make_problem("18"),
            config=solver.SolverConfig(workers=1, split_caps=(8, 4), max_plans_per_stage=1),
            root_k=2,
            deadline=monotonic() + 3,
            cut_library=lib,
            solve_leaf_fn=no_leaf,
            prove_relaxed_fn=None,
        )
        self.assertFalse(out.proven_infeasible)
        self.assertEqual(out.status, "UNKNOWN")
        self.assertEqual(len(lib), 0)

    def test_parameter_order(self):
        cfg = solver.build_arg_parser().parse_args(
            ["--case", "219", "--root-k", "12", "--split-caps", "22,8"]
        )
        self.assertEqual(cfg.split_caps, (22, 8))
