"""切分策略、直摆和下层预算分开验证。"""

import unittest
from time import monotonic
from 重写 import cuts, parallel, spec, solver, upper, scheduling, leaf


class GranularityTests(unittest.TestCase):
    def test_slot_count_does_not_exclude_unequal_production_lines(self):
        q = spec.make_problem("44", width=28, height=36)
        for m in (2, 8):
            with self.subTest(slots=m):
                part = upper.FreeRectPartitioner(q, m=m)
                self.assertGreaterEqual(part.cap, 30)
                self.assertLess(part.cap, 44)
        self.assertEqual(upper.FreeRectPartitioner(q, m=2, max_machines=25).cap, 25)
        self.assertEqual(
            upper.FreeRectPartitioner(q, m=2, max_machines=25, proof_mode=True).cap, 44
        )

    def test_a_medium_district_does_not_start_a_standalone_native_search(self):
        from 重写 import observation
        from 重写.accept import safe_tmpdir
        from tempfile import TemporaryDirectory
        for count in (18, 24):
            with self.subTest(count=count), TemporaryDirectory(dir=safe_tmpdir()) as work:
                with observation.recording(work):
                    solver.solve_node(
                        spec.make_problem(str(count)), config=solver.SolverConfig(
                            workers=1, max_plans_per_stage=1, max_recursion_depth=1),
                        cut_library=cuts.CutLibrary(), deadline=monotonic()+4,
                        solve_leaf_fn=leaf.solve_leaf, prove_relaxed_fn=None)
                events = [e["event"] for e in observation.read_events(work) if e["depth"] == 0]
                self.assertIn("partition", events)
                self.assertNotIn("native", events)
                self.assertNotIn("leaf", events)

    def test_medium_probe_policy_is_independent_of_the_memory_limit(self):
        parser = solver.build_arg_parser()
        self.assertEqual(
            parser.parse_args(["--case", "24", "--mem-gib", "16"]).medium_probe, "split"
        )
        args = parser.parse_args(
            ["--case", "24", "--medium-probe", "hybrid", "--mem-gib", "16"]
        )
        hints = []

        def probe(q, budget_s, **kwargs):
            hints.append(kwargs.get("constructive_only", False))
            return leaf.LeafResult(status="UNKNOWN")

        config = solver.SolverConfig(
            workers=1,
            mem_gib=args.mem_gib,
            medium_probe=args.medium_probe,
            max_plans_per_stage=1,
            max_recursion_depth=1,
        )
        solver.solve_node(
            spec.make_problem("24"),
            config=config,
            cut_library=cuts.CutLibrary(),
            deadline=monotonic() + 4,
            solve_leaf_fn=probe,
            prove_relaxed_fn=None,
        )
        self.assertTrue(hints)
        self.assertFalse(any(hints))
        with self.assertRaises(ValueError):
            solver.SolverConfig(medium_probe="unknown")

    def test_failed_native_probe_does_not_load_exact_grid_or_issue_a_proof(self):
        saved = leaf._try_heuristic_lower, leaf._load_exact_engine
        calls = []

        def miss(*args, **kwargs):
            calls.append(kwargs["workers"])
            return []

        def unexpected():
            raise AssertionError("直摆试探不应建立逐格模型")

        try:
            leaf._try_heuristic_lower, leaf._load_exact_engine = miss, unexpected
            result = leaf.solve_leaf(
                spec.make_problem("24"), budget_s=10, workers=6, constructive_only=True
            )
        finally:
            leaf._try_heuristic_lower, leaf._load_exact_engine = saved
        self.assertEqual(calls, [6])
        self.assertEqual(result.status, "UNKNOWN")
        self.assertFalse(result.proven_infeasible)
        self.assertEqual(result.engine, "heuristic")

    def test_short_direct_probe_is_not_an_atomic_leaf(self):
        q = spec.make_problem("18")
        q["规格"] = {"炼蓝铁块": 10}
        self.assertFalse(parallel.is_atomic_leaf(q))
        self.assertEqual(parallel.estimate_composite_leaf_count(q), 2)
        self.assertEqual(parallel.composite_frontier_core_demand(q), 6)
        q["规格"] = {"炼蓝铁块": 6}
        self.assertTrue(parallel.is_atomic_leaf(q))

    def test_coarse_and_fine_are_reversible_search_choices(self):
        policy = scheduling.SplitPolicy(44)
        self.assertEqual(policy.current.slots, 2)
        self.assertGreaterEqual(policy.current.cap, 30)
        policy.feedback(scheduling.obs.UNDECIDED)
        self.assertEqual(policy.current.slots, 2)
        policy.feedback(scheduling.obs.EXHAUSTED)
        self.assertLessEqual(policy.current.cap, 8)
        policy.feedback(scheduling.obs.EXHAUSTED)
        self.assertGreaterEqual(policy.current.cap, 30)
        for stop in (scheduling.obs.PROVEN, scheduling.obs.UNDECIDED):
            trial = scheduling.SplitPolicy(44)
            trial.feedback(scheduling.obs.EXHAUSTED)
            trial.feedback(stop)
            self.assertEqual(trial.current.slots, 2)
        fixed = scheduling.SplitPolicy(44, 2)
        fixed.feedback(scheduling.obs.EXHAUSTED)
        self.assertEqual(fixed.current.slots, 2)
        self.assertFalse(fixed.current.optional)
        self.assertFalse(fixed.exhaust())
        self.assertTrue(policy.exhaust())
        self.assertFalse(
            any(tryout.cap and tryout.slots * tryout.cap < 44 for tryout in policy.options)
        )

    def test_alternative_does_not_recreate_an_almost_whole_factory(self):
        plan = scheduling.SplitPolicy(219)
        attempted = set()
        for _ in range(12):
            settings = plan.current
            attempted.add(settings.slots)
            self.assertIsNotNone(settings.cap)
            self.assertLess(settings.cap, 187)
            self.assertGreaterEqual(settings.slots * settings.cap, 219)
            plan.feedback(scheduling.obs.EXHAUSTED)
        self.assertGreater(len(attempted), 1)
        while plan.exhaust():
            pass
        self.assertEqual(plan.current.kind, "open")
        self.assertEqual(plan.current.cap, 218)
        q = spec.make_problem("219", empty_rect=[6, 6])
        self.assertEqual(upper.FreeRectPartitioner(q, m=8).cap, 32)
        self.assertEqual(
            upper.FreeRectPartitioner(q, m=8, max_machines=plan.current.cap).cap, 218
        )

    def test_new_grain_reuses_only_same_slot_search_timings(self):
        policy = scheduling.SplitPolicy(219)
        policy.feedback(scheduling.obs.EXHAUSTED)
        self.assertEqual(policy.current.slots, 8)
        clock = policy.clocks[policy.current]
        clock.observe_partition(
            {"improvements": [dict(t_rel=7, cross_belts=80, max_starve=5, max_deficit=0)]}
        )
        policy.feedback(scheduling.obs.EXHAUSTED)
        policy.feedback(scheduling.obs.EXHAUSTED)
        self.assertEqual(policy.current.kind, "alternate")
        self.assertEqual(policy.current.slots, 8)
        self.assertEqual(policy.search_budget(1686, 1), 14)
        self.assertIsNone(policy.clocks[policy.current].verification)
        other = scheduling.SplitPolicy(44)
        other.clocks[other.current].observe_partition(
            {"improvements": [dict(t_rel=0.03, cross_belts=0, max_starve=0, max_deficit=0)]}
        )
        other.feedback(scheduling.obs.EXHAUSTED)
        self.assertEqual(other.search_budget(60, 1), 30)

    def test_only_blocks_with_machines_count_as_production_progress(self):
        from 重写 import observation

        blocks = [{"规格": {"炼蓝铁块": n}} for n in (10, 0, 0, 0, 0, 0, 22, 187)]
        pools = {i: [object()] for i in range(1, 6)}
        self.assertEqual(observation.production_progress(blocks, pools), (3, 0, 0))
        pools[6] = [object()]
        self.assertEqual(observation.production_progress(blocks, pools), (3, 1, 22))
