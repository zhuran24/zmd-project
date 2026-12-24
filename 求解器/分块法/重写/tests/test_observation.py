"""节点、停机、证否和并行事件归因。"""

from __future__ import annotations
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

from 重写 import cuts, leaf, parallel, solver, spec, upper, observation as obs
from 重写.accept import safe_tmpdir
from 重写.tests.test_replay import block


def simple(n=1):
    return block(
        3 * n,
        3,
        {"炼蓝铁块": n},
        [("上", "进", "蓝铁矿", 20)] * n + [("下", "出", "蓝铁块", 20)] * n,
    )


def no_answer(q, budget_s, **kwargs):
    return leaf.LeafResult(status="UNKNOWN")


def first_dies(q, budget_s, **kwargs):
    if q["框"][2] == 3:
        sleep(0.03)
        return leaf.LeafResult(status="INFEASIBLE", proven_infeasible=True)
    sleep(0.45)
    return no_answer(q, budget_s)


def crash(q, budget_s, **kwargs):
    raise ArithmeticError("diagnostic example")


def fail_worker(*args, **kw):
    raise RuntimeError("intentional racer failure")


def drop_pipe(*args, **kw):
    os._exit(37)


class ObservationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=safe_tmpdir())
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)

    def batch(self, fn, seconds=2):
        return parallel.execute_subblock_batch(
            [0, 1, 2],
            [simple(), simple(2), simple(3)],
            deadline=monotonic() + seconds,
            stage_budget_s=seconds,
            hw=parallel.HardwareProfile.detect(total_workers=2),
            solve_leaf_fn=fn,
            force_multiprocess=True,
            enable_boosters=False,
        )

    def test_cancellation_does_not_turn_into_timeout(self):
        b = self.batch(first_dies)
        self.assertEqual(
            b.terminals, {0: "PROVEN_INFEASIBLE", 1: "CANCELLED_BY_SIBLING", 2: "NOT_STARTED"}
        )
        self.assertEqual(b.trigger_infeasible_idx, 0)
        self.assertLess(b.elapsed_s, 0.42)
        self.assertTrue(
            all(x == "NOT_STARTED" for x in self.batch(first_dies, 0).terminals.values())
        )

    def test_early_unknown_is_not_a_budget_sample(self):
        b = self.batch(no_answer)
        self.assertEqual(set(b.terminals.values()), {"UNDETERMINED"})

    def test_process_errors_are_not_timeouts(self):
        for fn in (crash, drop_pipe):
            with self.subTest(fn=fn.__name__), obs.recording(self.path) as run:
                with self.assertRaisesRegex(RuntimeError, "diagnostic example|37"):
                    self.batch(fn)
                errors = [e for e in run.rows() if e["event"] == "error"]
                self.assertTrue(errors)
                self.assertIn("CRASH_ERROR", [r["terminal"] for r in errors])
                if fn is crash:
                    self.assertIn("Traceback", str(errors))

    def test_race_error_propagates_with_traceback(self):
        saved = (
            leaf._try_heuristic_lower,
            leaf._solve_leaf_exact_inproc,
            leaf.prove_relaxation_infeasible,
        )
        try:
            leaf._try_heuristic_lower = leaf._solve_leaf_exact_inproc = (
                leaf.prove_relaxation_infeasible
            ) = fail_worker
            with obs.recording(self.path) as run:
                with self.assertRaisesRegex(RuntimeError, "intentional racer failure"):
                    leaf.solve_leaf(simple(), 10, workers=2)
                errors = [r for r in run.rows() if r["event"] == "error"]
                self.assertIn("Traceback", str(errors))
        finally:
            (
                leaf._try_heuristic_lower,
                leaf._solve_leaf_exact_inproc,
                leaf.prove_relaxation_infeasible,
            ) = saved

    def test_upper_reports_first_and_improvements_once(self):
        with obs.recording(self.path) as run:
            plan = upper.propose_partition(spec.make_problem("18"), m=3, workers=2, budget_s=4)
            self.assertEqual(plan.status, "FEASIBLE")
            rows = [r for r in run.rows() if r["event"] == "partition"]
            self.assertEqual(len(rows), 1)
            point = rows[0]
            self.assertLessEqual(point["t_model_built"], point["t_first_raw_sol"])
            self.assertLessEqual(point["t_first_raw_sol"], point["t_first_valid_sol"])
            self.assertGreater(len(point["improvements"]), 0)
            self.assertEqual(point["cross_belts"], point["improvements"][-1]["cross_belts"])
            self.assertIn(
                point["stop_reason"],
                ("optimal", "stagnation", "tier_cap", "budget_exhausted", "solution"),
            )

    def test_before_first_zero_deficit_use_the_time_to_a_real_candidate(self):
        part = upper.FreeRectPartitioner(spec.make_problem("219"), m=8)
        self.assertTrue(part.root_decide)
        start = part.t_build_start
        part.curve.first_valid = 0.51
        callback = upper._StagnationWatchdogCallback(
            part,
            None,
            start,
            None,
            start + 90,
            t_base_build=0.19,
            prior_best_primary_sig=(45, 395),
            prior_last_improve_t=start + 0.97,
        )
        self.assertFalse(callback._should_stop_locked(start + 2.67))
        self.assertTrue(callback._should_stop_locked(start + 12))

    def test_first_zero_deficit_does_not_end_cold_start_while_parity_is_poor(self):
        part = upper.FreeRectPartitioner(spec.make_problem("219"), m=7)
        start = part.t_build_start
        part.curve.first_valid = 0.475
        cb = upper._StagnationWatchdogCallback(
            part,
            None,
            start,
            0.495,
            start + 90,
            prior_floor_calibrated=True,
            prior_best_primary_sig=(0, 260),
            prior_last_improve_t=start + 0.495,
            t_base_build=0.2,
        )
        self.assertFalse(cb._should_stop_locked(start + 1.01))
        cb.best_primary_sig = (0, 64)
        self.assertTrue(cb._should_stop_locked(start + 1.01))
        self.assertTrue(cb._should_stop_locked(start + 90))

    def test_restart_keeps_the_hard_deadline_and_uses_live_improvements(self):
        # 完成一轮真实求解，再让它经过与惰性回割相同的重启路径。
        original = upper.cp.CpSolver.solve
        limits = []
        restarted = False

        def solve(engine, model, cb=None):
            nonlocal restarted
            if isinstance(cb, upper._StagnationWatchdogCallback):
                limits.append(
                    (engine.parameters.max_time_in_seconds, cb.hard_deadline - monotonic())
                )
            status = original(engine, model, cb)
            if (
                isinstance(cb, upper._StagnationWatchdogCallback)
                and cb.best_valid_decoded
                and not restarted
            ):
                restarted = True
                cb.violation_payload = dict(
                    bare_bad=[], arith_bad=[], excl_terms_list=[], cut_hits=[]
                )
            return status

        upper.cp.CpSolver.solve = solve
        try:
            plan = upper.propose_partition(
                simple(2), m=2, budget_s=8, workers=1, est_verify_s=1
            )
        finally:
            upper.cp.CpSolver.solve = original
        self.assertEqual(plan.status, "FEASIBLE")
        self.assertTrue(restarted)
        self.assertGreaterEqual(len(limits), 2)
        for cp_budget, remaining in limits:
            self.assertAlmostEqual(cp_budget, remaining, delta=0.1)

    def test_trace_connects_accepted_nodes_and_attempts(self):
        cfg = solver.SolverConfig(workers=2, run_dir=self.path)
        r = solver.solve_contract(simple(2), config=cfg, root_k=2, budget_s=6)
        self.assertEqual(r.status, "FEASIBLE")
        events = list(obs.read_events(self.path, r.stats["run_id"]))
        starts = [x for x in events if x["event"] == "node_start"]
        self.assertGreaterEqual(len(starts), 3)
        paths = {e["node_path"] for e in starts}
        self.assertEqual(len(starts), len(paths))
        for e in starts:
            self.assertEqual(e["contract"]["框"], e["frame"])
            spec.validate_subblock_contract(e["contract"])
            if e["depth"]:
                self.assertIn(e["parent_path"], paths)
        self.assertTrue(any(e["event"] == "join" for e in events))
        finishes = [e for e in events if e["event"] == "node_end"]
        self.assertEqual([e["terminal"] for e in finishes if e["depth"] == 0], ["FEASIBLE"])
        for e in finishes:
            if e["status"] == "FEASIBLE":
                self.assertEqual(e["terminal"], "FEASIBLE")
            if e["terminal"] == obs.EXHAUSTED:
                start = next(a for a in starts if a["node_path"] == e["node_path"])
                self.assertGreaterEqual(e["elapsed_s"], start["budget_s"])


def slow_proof(q, budget_s, **kwargs):
    @obs.observe_node
    def probe(q, **kw):
        obs.deny("unconditional")
        sleep(2)
        return solver._NodeOutcome(status="INFEASIBLE", proven_infeasible=True)

    return probe(
        q, config=solver.SolverConfig(workers=1), deadline=monotonic() + budget_s, depth=1
    )


class EvidenceLifetime(unittest.TestCase):
    def test_cut_refinement_timeout_cannot_erase_proof(self):
        result = parallel.execute_subblock_batch(
            [0],
            [simple()],
            stage_budget_s=0.4,
            deadline=monotonic() + 0.4,
            hw=parallel.HardwareProfile.detect(total_workers=1),
            solve_leaf_fn=slow_proof,
            force_multiprocess=True,
        )
        self.assertEqual(result.terminals, {0: obs.PROVEN})
        self.assertTrue(result.results[0].proven_infeasible)
        self.assertLess(result.first_proof_s, result.elapsed_s)

    def test_only_covered_proof_clears_temporary_restrictions(self):
        q = simple()
        q["供电"]["forbidden_poles"] = [[10, 11]]

        def reject(q, budget_s, **kw):
            return leaf.LeafResult(status="INFEASIBLE", proven_infeasible=True)

        for verified in (False, True):
            out = solver.solve_node(
                q,
                config=solver.SolverConfig(workers=1),
                cut_library=cuts.CutLibrary(),
                deadline=monotonic() + 2,
                solve_leaf_fn=reject,
                prove_relaxed_fn=lambda *a, **k: verified,
            )
            self.assertEqual(out.proven_infeasible, verified)
            self.assertEqual(out.terminal, obs.PROVEN if verified else obs.UNDECIDED)

    def test_early_stop_between_writing_a_proof_and_logging_it(self):
        # 子进程有可能刚持久化就被同批兄弟取消。父进程再读入时仍按来源算本轮产出。
        with TemporaryDirectory(dir=safe_tmpdir()) as td, obs.recording(td) as run:
            lib = cuts.CutLibrary()
            obs.initial_library(lib)
            obs.imported(["previous"], recovered=["same_run"])
            obs.imported([], recovered=["same_run"])
            stats = run.summarize()
            self.assertEqual(stats["self_generated_cuts"], 1)
            self.assertEqual(stats["imported_cuts"], 1)

    def test_import_count_is_distinct_from_production(self):
        with TemporaryDirectory(dir=safe_tmpdir()) as td, obs.recording(td) as run:
            lib = cuts.CutLibrary()
            obs.initial_library(lib)
            obs.emit("cut", id="a")
            obs.imported(["a", "b"])
            obs.imported(["b"])
            obs.emit("witness_hit", ids=["x"])
            summary = run.summarize()
            self.assertEqual(summary["self_generated_cuts"], 1)
            self.assertEqual(summary["imported_cuts"], 1)
            self.assertEqual(summary["witness_hub_hits"], 1)


def delayed_cut(q, budget_s, **kwargs):
    @obs.observe_node
    def solve(q, **kw):
        if q["框"][2] == 3:
            sleep(0.04)
            obs.deny("test_proof")
            sleep(0.28)
            return solver._NodeOutcome(status="INFEASIBLE", proven_infeasible=True)
        sleep(0.20)
        obs.emit("sibling_continued")
        return solver._NodeOutcome(status="UNKNOWN")

    return solve(
        q, config=solver.SolverConfig(workers=1), deadline=monotonic() + budget_s, depth=1
    )


class ControlTests(unittest.TestCase):
    def test_siblings_stop_before_cut_generalization_finishes(self):
        with TemporaryDirectory(dir=safe_tmpdir()) as td, obs.recording(td) as run:
            b = parallel.execute_subblock_batch(
                [0, 1],
                [simple(), simple(2)],
                deadline=monotonic() + 2,
                stage_budget_s=2,
                hw=parallel.HardwareProfile.detect(total_workers=2),
                solve_leaf_fn=delayed_cut,
                force_multiprocess=True,
                enable_boosters=False,
            )
            self.assertEqual(b.trigger_infeasible_idx, 0)
            self.assertEqual(b.terminals, {0: obs.PROVEN, 1: obs.CANCELLED})
            kinds = [e["event"] for e in run.rows()]
            self.assertNotIn("sibling_continued", kinds)
            self.assertIn("sibling_stop", kinds)

    def test_early_negative_does_not_become_the_next_watchdog_time(self):
        from 重写.scheduling import SearchClock

        c = SearchClock()
        c.observe_verification(obs.PROVEN, 0.01)
        self.assertIsNone(c.verification)
        self.assertLessEqual(c.search_budget(180, 1), 90)
        c.observe_verification(obs.SUCCESS, 2)
        c.observe_verification(obs.PROVEN, 0.001)
        c.observe_verification(obs.EXHAUSTED, 30)
        self.assertEqual(c.verification, 2)
        self.assertLess(c.search_budget(2400, 1), 2400)
        c.observe_partition(
            {
                "improvements": [
                    dict(t_rel=t, cross_belts=b, max_starve=0, max_deficit=0)
                    for t, b in [(2, 100), (4, 51), (179, 50)]
                ]
            }
        )
        self.assertEqual(c.verification, 2)
        self.assertLess(c.search_budget(2400, 1), 179)
        cold = SearchClock()
        cold.observe_verification(obs.PROVEN, 12, 0.041)
        cold.observe_partition(
            {"improvements": [dict(t_rel=2, cross_belts=56, max_starve=6, max_deficit=0)]}
        )
        self.assertAlmostEqual(cold.denial, 0.041)
        self.assertIsNone(cold.verification)
        self.assertEqual(cold.watchdog, 2)
        self.assertEqual(cold.search_budget(2400, 1), 4)
