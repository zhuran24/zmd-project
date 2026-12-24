"""用真实的分法、跨缝和小题验证任务制的停止条件。"""

import os
import unittest
from tempfile import TemporaryDirectory
from time import monotonic

from 重写 import spec, upper, leaf, solver, cuts, observation as obs, parallel
from 重写.accept import safe_tmpdir


class WorkLimits(unittest.TestCase):
    def test_a_short_exact_task_does_not_reserve_all_fast_cores_for_one_thread(self):
        # 输入按硬件速度排好，后两个是能效核。三个单线程任务各占一个可用快核。
        exact, native, relaxed = leaf._race_cores([4, 5, 6, 7, 16, 17], True, by_work=True)
        self.assertEqual((exact, native, relaxed), ([4], [5], [6]))
        self.assertEqual(leaf._race_cores([4], True, by_work=True), ([4], [4], [4]))
        self.assertEqual(leaf._race_cores([4, 5], False, by_work=True), ([4], [5], []))
        self.assertEqual(leaf._race_cores([4, 5, 16, 17], True, by_work=False), ([4, 5], [17], [16]))

    def test_profile_counts_a_finished_child_when_parent_has_not_started_its_join(self):
        from pathlib import Path
        from 重写.profile_run import profile
        from 重写.tests.test_replay import block

        q = block(6, 3, {"炼蓝铁块": 2}, [("上", "进", "蓝铁矿", 20), ("下", "出", "蓝铁块", 20)] * 2)
        cfg = solver.SolverConfig(workers=2, search_mode="tasks", task_limit=5)
        with TemporaryDirectory(dir=safe_tmpdir()) as directory:
            with obs.recording(directory):
                result = solver.solve_node(
                    q,
                    config=cfg,
                    cut_library=cuts.CutLibrary(),
                    root_k=2,
                    deadline=monotonic() + 10,
                    solve_leaf_fn=leaf.solve_leaf,
                    prove_relaxed_fn=leaf.prove_relaxation_infeasible,
                )
            report = profile(Path(directory))
        self.assertEqual(result.status, "UNKNOWN")
        level = report["levels"][0]
        self.assertEqual(level["joined"], 0)
        self.assertEqual(level["max_solved_production"], 1)
        self.assertEqual(level["max_solved_machines"], 1)
        self.assertEqual(report["levels"][1]["tasks"], {"screen": 2, "layout": 1})

    def test_closing_a_seam_requests_only_the_misaligned_block(self):
        from 重写.tests.test_replay import block
        from 重写 import seam
        from 重写.work import Work

        parent = block(
            12,
            6,
            {"炼蓝铁块": 1, "碎蓝铁块": 1},
            [("左", "进", "蓝铁矿", 20), ("右", "出", "蓝铁粉末", 20)],
        )
        a = block(6, 6, {"炼蓝铁块": 1}, [("左", "进", "蓝铁矿", 20), ("右", "出", "蓝铁块", 20)])
        b = block(
            6, 6, {"碎蓝铁块": 1}, [("左", "进", "蓝铁块", 20), ("右", "出", "蓝铁粉末", 20)], x=16
        )
        a["过界带"][1]["id"] = b["过界带"][0]["id"] = 88
        pools = {}
        for i, (q, y) in enumerate(((a, 11), (b, 14))):
            pinned = seam.apply_pinned_slots(q, {88: y})
            placed = leaf.solve_leaf(pinned, workers=1, budget_s=4)
            self.assertEqual(placed.status, "FEASIBLE")
            pools[i] = placed.witnesses
        state = seam.JoinSession()
        result = seam.solve_and_join_children(
            parent,
            [a, b],
            initial_pools=pools,
            initial_obs_s={0: 1, 1: 3},
            session=state,
            work=Work(2),
            budget_s=4,
        )
        self.assertEqual(result.status, "NEED_REPAIR")
        self.assertEqual(list(state.pending), [0])
        self.assertEqual(state.pending[0]["过界带"][1]["格"], 14)
        self.assertIsNone(a["过界带"][1]["格"])
        from 重写.task_search import Proposal, Region, TaskSearch, FIXED

        cfg = solver.SolverConfig(workers=2, search_mode="tasks")
        runner = TaskSearch(
            cfg,
            cuts.CutLibrary(),
            None,
            cfg.build_hardware_profile(enable_portfolio=False),
            None,
            monotonic() + 10,
            leaf.solve_leaf,
            None,
            None,
            None,
        )
        root = Region(parent, "r", 0)
        original = [Region(a, "r.a1.b0", 1), Region(b, "r.a1.b1", 1)]
        plan = upper.PartitionPlan("FEASIBLE", parent_q=parent, blocks=[a, b], m=2)
        proposal = Proposal(plan, 1, FIXED, original, session=state)
        proposal.request_repair(root)
        # 仅排除第一组对口。第二组仍应在同一次合拢里继续尝试。
        self.assertFalse(runner.reject_repair(root, proposal, proposal.children[0]))
        self.assertTrue(state.forbidden)
        self.assertFalse(state.pending)
        self.assertIs(proposal.children, original)
        retry = seam.solve_and_join_children(
            parent,
            [a, b],
            initial_pools=pools,
            initial_obs_s={0: 1, 1: 3},
            session=state,
            work=Work(2),
            budget_s=4,
        )
        self.assertEqual(retry.status, "NEED_REPAIR")
        self.assertNotIn(state.slots, state.forbidden)

    def test_repeatable_22_machine_half_gets_past_preprocessing(self):
        q = spec.make_problem("44", width=28, height=36)
        half = dict(
            q,
            框=[0, 0, 28, 18],
            规格={s: n // 2 for s, n in q["规格"].items()},
            墙口=q["墙口"][:6],
            过界带=[dict(p, 段=[0, 17]) for p in q["过界带"][:3]],
        )
        start = monotonic()
        trial = leaf._solve_leaf_exact_inproc(
            half,
            leaf.q_to_block_problem(half),
            start + 15,
            start,
            workers=6,
            max_witnesses=1,
            work_limit=2,
        )
        if trial.status == "UNKNOWN":
            self.assertGreater(trial.stats["branches"], 0, trial.stats)

    def test_identical_lines_can_start_separately_and_still_be_repartitioned(self):
        q = spec.make_problem("44", width=28, height=36)
        args = dict(
            m=2, optional_slots=False, max_machines=43, workers=3, seed=330, budget_s=6, work_limit=10
        )
        first = upper.propose_partition(q, **args)
        self.assertEqual(first.status, "FEASIBLE")
        self.assertIn("repeat", [t[0] for t in first.stats["curve"]["work_calls"]])
        self.assertEqual(first.cross_belts, 0)
        self.assertEqual(first.blocks[0]["规格"], first.blocks[1]["规格"])
        other = upper.propose_partition(q, avoid_plans=[{"blocks": first.blocks}], **args)
        self.assertEqual(other.status, "FEASIBLE")
        self.assertNotEqual(obs.assignment_id(first.blocks), obs.assignment_id(other.blocks))

    def test_direct_choice_depends_on_model_size_and_not_just_machine_count(self):
        # 原样回放 24 台四种配方。这里不要求在指定种子下找到图。
        cfg = solver.SolverConfig(workers=3, search_mode="tasks", task_limit=2)
        with TemporaryDirectory(dir=safe_tmpdir()) as work:
            with obs.recording(work) as run:
                solver.solve_node(
                    spec.make_problem("24"),
                    config=cfg,
                    cut_library=cuts.CutLibrary(),
                    deadline=monotonic() + 15,
                    solve_leaf_fn=leaf.solve_leaf,
                    prove_relaxed_fn=leaf.prove_relaxation_infeasible,
                )
                rows = list(run.rows())
        self.assertEqual([e["kind"] for e in rows if e["event"] == "task_done"], ["screen", "layout"])
        native = next(e for e in rows if e["event"] == "native")
        self.assertEqual(native["seed"], cfg.seed)
        self.assertGreater(native["phase_s"], 0)
        self.assertLessEqual(native["phase_s"], cfg.leaf_work / 3)

    def test_a_terminal_leaf_with_no_answer_does_not_repeat_the_same_work(self):
        from 重写.tests.test_replay import block

        q = block(6, 6, {"炼蓝铁块": 1}, [("上", "进", "蓝铁矿", 20), ("下", "出", "蓝铁块", 20)])
        cfg = solver.SolverConfig(workers=1, search_mode="tasks", task_limit=3, leaf_work=0.00001)
        with TemporaryDirectory(dir=safe_tmpdir()) as work:
            with obs.recording(work) as run:
                result = solver.solve_node(
                    q,
                    config=cfg,
                    cut_library=cuts.CutLibrary(),
                    core_ids=[min(os.sched_getaffinity(0))],
                    deadline=monotonic() + 10,
                    solve_leaf_fn=leaf.solve_leaf,
                    prove_relaxed_fn=leaf.prove_relaxation_infeasible,
                )
                rows = list(run.rows())
        limits = [
            e["work_limit"] for e in rows if e["event"] == "task_done" and e["kind"] == "layout"
        ]
        self.assertEqual(result.status, "UNKNOWN")
        self.assertEqual(len(limits), 2)
        self.assertGreater(limits[1], limits[0])

    def test_small_exact_task_reaches_search_even_with_many_cores_available(self):
        from 重写.tests.test_replay import block

        # 44 台实跑中的 13×7 子题。分给十个线程各 0.2 会在串行预处理退出。
        ends = (
            [("下", "出", "砂叶粉末", 20), ("下", "进", "砂叶", 20)]
            + [("左", "进", "蓝铁粉末", 20)] * 4
            + [("右", "出", "致密蓝铁粉末", 20)] * 2
        )
        q = block(13, 7, {"砂叶满载粉碎": 1, "研致密蓝铁": 2}, ends, x=10, y=0)
        q["供电"]["mode"] = "relaxed_shared_pool"
        result = leaf.solve_leaf(q, workers=12, seed=318, budget_s=15, work_limit=2)
        self.assertTrue(result.proven_infeasible, result.stats)

    def test_the_task_tree_keeps_each_child_drawing_until_the_actual_join(self):
        from 重写.tests.test_replay import block

        q = block(6, 3, {"炼蓝铁块": 2}, [("上", "进", "蓝铁矿", 20), ("下", "出", "蓝铁块", 20)] * 2)
        cfg = solver.SolverConfig(workers=2, search_mode="tasks", task_limit=15)
        hub = parallel.WitnessHub()
        with TemporaryDirectory(dir=safe_tmpdir()) as work:
            with obs.recording(work) as run:
                out = solver.solve_node(
                    q,
                    config=cfg,
                    cut_library=cuts.CutLibrary(),
                    root_k=2,
                    witness_hub=hub,
                    deadline=monotonic() + 10,
                    solve_leaf_fn=leaf.solve_leaf,
                    prove_relaxed_fn=leaf.prove_relaxation_infeasible,
                )
                rows = list(run.rows())
        self.assertEqual(out.status, "FEASIBLE")
        self.assertTrue(leaf.verify_leaf_contract_in_memory(q, out.witness)["通过"])
        self.assertEqual(len(out.leaf_bundle), 2)
        self.assertGreater(hub.stats["lookup_hits"], 0)
        self.assertTrue(any(r["event"] == "join" and r["solved_machines"] == 2 for r in rows))

    def test_a_failed_generation_spends_one_task_not_a_fraction_of_remaining_time(self):
        with TemporaryDirectory(dir=safe_tmpdir()) as work:
            cfg = solver.SolverConfig(workers=1, search_mode="tasks", task_limit=2, plan_work=0.0001)
            with obs.recording(work) as run:
                out = solver.solve_node(
                    spec.make_problem("219", empty_rect=[6, 6]),
                    config=cfg,
                    deadline=monotonic() + 30,
                    cut_library=cuts.CutLibrary(),
                    solve_leaf_fn=leaf.solve_leaf,
                    prove_relaxed_fn=leaf.prove_relaxation_infeasible,
                )
                rows = list(run.rows())
        self.assertEqual(out.status, "UNKNOWN")
        self.assertFalse(out.proven_infeasible)
        jobs = [r for r in rows if r["event"] == "task_done"]
        self.assertEqual([r["kind"] for r in jobs], ["plan", "plan"])
        self.assertTrue(all(r["cost"] > 0 for r in jobs))
        self.assertEqual([r["work_limit"] for r in jobs], [cfg.plan_work] * 2)
        self.assertEqual(len([r for r in rows if r["event"] == "partition"]), 2)

    def test_an_exhausted_exact_leaf_is_undecided_and_stops_its_race(self):
        from 重写.tests.test_replay import block

        q = block(
            10, 10, {"炼蓝铁块": 5}, [("左", "进", "蓝铁矿", 20), ("右", "出", "蓝铁块", 20)] * 5
        )
        # 不许可把工作额度不足写成无解。原生引擎若碰巧找到图，必须验过才算。
        r = leaf.solve_leaf(q, workers=3, budget_s=15, work_limit=0)
        self.assertEqual(r.status, "UNKNOWN")
        self.assertFalse(r.proven_infeasible)
        self.assertEqual(r.stats["work_used"], 0)
        self.assertLess(r.elapsed_s, 2)

    def test_one_proposal_shares_work_across_startup_and_free_search(self):
        q = spec.make_problem("219", empty_rect=[6, 6])
        p = upper.propose_partition(q, m=6, workers=1, budget_s=10, work_limit=0.04)
        curve = p.stats["curve"]
        self.assertFalse(p.proven_infeasible)
        self.assertEqual(curve["work_limit"], 0.04)
        self.assertGreater(len(curve["work_calls"]), 1)
        spent = 0
        for phase, given, used in curve["work_calls"]:
            self.assertLessEqual(given, 0.04 - spent + 1e-9)
            spent += used
        self.assertAlmostEqual(curve["work_used"], spent)
        self.assertLess(p.elapsed_s, 10)
        if not p.blocks:
            self.assertEqual(curve["stop_reason"], "work_limit")
