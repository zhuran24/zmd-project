"""从历史误判提取的小题，对照直解、分块、拼接、回割和验收结果。"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from 重写 import bare_table, cuts, leaf, seam, solver, spec, upper
from 重写.accept import safe_tmpdir
from 重写.tests.test_seam import _mk_q


def block(w, h, specs, ends, *, x=10, y=10, **kw):
    pins = []
    for i, (side, direction, name, rate, *pos) in enumerate(ends):
        lo, length = (x, w) if side in ("上", "下") else (y, h)
        pins.append(
            {
                "id": i,
                "边": side,
                "向": direction,
                "货": name,
                "速": rate,
                "段": [lo, lo + length - 1],
                "格": pos[0] if pos else None,
            }
        )
    return _mk_q([x, y, w, h], specs, pins=pins, **kw)


BAT = "高容谷地电池"
CAP = "精选荞愈胶囊"


class ExternalVerification(unittest.TestCase):
    def test_mixed_pins_on_one_side_get_distinct_boxes(self):
        from 重写 import audit_rewrite, accept

        for side in ("上", "下", "左", "右"):
            with self.subTest(side=side):
                horizontal = side in ("上", "下")
                w, h = (8, 3) if horizontal else (3, 8)
                q = block(
                    w, h, {}, [(side, "进", "蓝铁矿", 20, 11), (side, "出", "蓝铁矿", 20, 16)]
                )
                spec.validate_subblock_contract(q)
                path = []
                for pos in range(11, 17):
                    x, y = (
                        (pos, 10 if side == "上" else 12)
                        if horizontal
                        else (10 if side == "左" else 12, pos)
                    )
                    incoming = side if pos == 11 else ("左" if horizontal else "上")
                    outgoing = side if pos == 16 else ("右" if horizontal else "下")
                    path.append(dict(种类=["传送带", incoming, outgoing], 位置=[x, y]))
                manifest = dict(版本=1, 施工=path, 开局=[])
                original = deepcopy(manifest)
                sealed = audit_rewrite._seal_open_subblock_for_zero_step(manifest, q)
                self.assertEqual(manifest, original)
                self.assertEqual(sealed["施工"][: len(path)], path)
                report = accept.run_simulator_check(
                    sealed, zero_step=True, frame=[0, 0, 70, 70]
                )
                self.assertTrue(report.passed and report.powered_ok, report.reasons)


class Mergers(unittest.TestCase):
    def test_three_sources_can_use_two_mergers(self):
        for item, a, b, c in [(BAT, 4, 4, 4), (CAP, 3, 4, 4), (CAP, 4, 4, 3)]:
            with self.subTest(item=item, a=a):
                q = block(
                    3,
                    4,
                    {"炼蓝铁块": 1},
                    [
                        ("左", "进", item, a),
                        ("上", "进", item, b, 10),
                        ("上", "进", item, c, 12),
                        ("右", "出", item, a + b + c),
                        ("左", "进", "蓝铁矿", 20),
                        ("右", "出", "蓝铁块", 20),
                    ],
                )
                spec.validate_subblock_contract(q)
                r = leaf.solve_leaf(q, workers=1, budget_s=4)
                self.assertEqual(r.status, "FEASIBLE")
                wit = r.witnesses[0]
                self.assertTrue(leaf.verify_leaf_contract_in_memory(q, wit)["通过"])
                self.assertEqual(sum(u["种类"][0] == "汇流器" for u in wit.manifest["施工"]), 2)
                self.assertFalse(leaf.prove_relaxation_infeasible(q, 4, workers=1))

    def test_no_merge_rejects_incompatible_pinned_flow(self):
        q = block(4, 3, {}, [("左", "进", BAT, 4, 10), ("上", "进", BAT, 4, 10)])
        q["成品箱"] = [{"品": BAT, "带": [(BAT, 8)]}]
        r = leaf.solve_leaf(q, workers=1, budget_s=3)
        self.assertEqual(r.status, "FEASIBLE")
        q["边界规则"]["allow_product_merge"] = False
        self.assertNotEqual(leaf.solve_leaf(q, workers=1, budget_s=3).status, "FEASIBLE")
        with self.assertRaises(ValueError):
            leaf.verify_leaf_contract_in_memory(q, r.witnesses[0])

    def test_single_cell_merge_in_tight_parent(self):
        q = block(
            10,
            3,
            {"碎源矿": 1, "炼蓝铁块": 1},
            [
                ("上", "进", "源矿", 20, 11),
                ("下", "出", "源石粉末", 20, 11),
                ("上", "进", "蓝铁矿", 20, 14),
                ("下", "出", "蓝铁块", 20, 14),
                ("上", "进", BAT, 4, 19),
                ("右", "进", BAT, 4, 10),
            ],
            empty=[[19, 11, 1, 2]],
        )
        q["成品箱"] = [{"品": BAT, "带": [(BAT, 8)]}]
        spec.validate_subblock_contract(q)
        plan = upper.propose_partition(
            q, m=2, optional_slots=True, max_machines=2, workers=1, budget_s=3
        )
        self.assertEqual(plan.status, "FEASIBLE")
        res = seam.solve_and_join_children(q, plan.blocks, workers=1, budget_s=4)
        self.assertEqual(res.status, "FEASIBLE", res.notes)


class UpperCuts(unittest.TestCase):
    def test_same_transfer_can_leave_on_a_different_side(self):
        q = block(
            10,
            10,
            {"砂叶整圈种植": 1, "炼蓝铁块": 1, "砂叶满载粉碎": 1, "碎源矿": 1},
            [
                ("左", "进", "砂叶种子", 20),
                ("上", "进", "蓝铁矿", 20),
                ("右", "出", "蓝铁块", 20),
                ("下", "进", "源矿", 20),
                ("下", "出", "源石粉末", 20),
            ]
            + [("下", "出", "砂叶粉末", 20)] * 3,
        )
        good = [(0, 0, 5, 5), (5, 0, 10, 3), (5, 3, 10, 10), (0, 5, 5, 10)]
        bad = [(0, 0, 5, 5), (5, 0, 10, 5), (0, 5, 5, 10), (5, 5, 10, 10)]
        for proof in (False, True):
            part = upper.FreeRectPartitioner(
                q, m=4, optional_slots=False, max_machines=1, proof_mode=proof
            )
            choice = part.model.new_bool_var("choose_bad")
            for i, (s, ga, ba) in enumerate(
                zip(("砂叶整圈种植", "炼蓝铁块", "砂叶满载粉碎", "碎源矿"), good, bad)
            ):
                for k, var in part.counts[i].items():
                    part.model.add(var == int(k == s))
                for v, g, b in zip(part.rects[i], ga, ba):
                    part.model.add(v == g + (b - g) * choice)
            for k, v in part.pair_flows.items():
                part.model.add(v == int(k == (0, 2, ("砂叶", 20))))
            plan = part.solve(workers=1, budget_s=3)
            self.assertEqual(plan.status, "FEASIBLE")
            self.assertEqual(plan.blocks[2]["框"], [15, 13, 5, 7])

    def test_hot_cut_observes_fixed_ores(self):
        def parent(swap):
            ores = ("源矿", "蓝铁矿") if swap else ("蓝铁矿", "源矿")
            walls = [{"边": "左", "起": 10 + 3 * i, "矿": o} for i, o in enumerate(ores)]
            return block(
                7,
                6,
                {"碎蓝铁块": 1},
                [
                    ("下", "出", "源矿", 20, 1),
                    ("上", "出", "蓝铁矿", 20, 1),
                    ("上", "进", "蓝铁块", 20, 3),
                    ("下", "出", "蓝铁粉末", 20, 3),
                ],
                x=0,
                walls=walls,
            )

        def partition(q):
            part = upper.FreeRectPartitioner(q, m=2, optional_slots=False, max_machines=1)
            for i, r in enumerate([(0, 0, 2, 6), (2, 0, 7, 6)]):
                for var, val in zip(part.rects[i], r):
                    part.model.add(var == val)
                part.model.add(part.counts[i]["碎蓝铁块"] == i)
            for v in part.pair_flows.values():
                part.model.add(v == 0)
            return part

        upper.clear_warm_cut_cache()
        self.addCleanup(upper.clear_warm_cut_cache)
        lib = cuts.CutLibrary()
        bad = block(
            2,
            6,
            {},
            [("下", "出", "源矿", 20), ("上", "出", "蓝铁矿", 20)],
            x=0,
            walls=parent(True)["墙口"],
        )
        self.assertIsNotNone(lib.record_infeasible(bad, budget_s=2))
        for swap, expected in [(False, "FEASIBLE"), (True, "INFEASIBLE"), (False, "FEASIBLE")]:
            plan = partition(parent(swap)).solve(workers=1, budget_s=2, cut_library=lib)
            self.assertEqual(plan.status, expected)

    def test_wall_gaps_are_still_available_for_belts(self):
        q = block(
            6,
            5,
            {"砂叶整圈种植": 1},
            [("上", "进", "砂叶种子", 20), ("右", "出", "砂叶", 20)],
            x=0,
            walls=[{"边": "左", "起": 11, "矿": None}],
        )
        q["墙口配额"] = {"蓝铁矿": 0, "源矿": 0}
        q = spec.normalize_contract(q)
        spec.validate_subblock_contract(q)
        self.assertFalse(bare_table.check_arith_l1_plus_infeasible(q)[0])
        self.assertEqual(leaf.solve_leaf(q, workers=1, budget_s=4).status, "FEASIBLE")

    def test_sparse_bottom_wall_does_not_deduct_left(self):
        q = block(
            6,
            8,
            {"炼蓝铁块": 2},
            [("上", "出", "蓝铁块", 20, i) for i in [2, 5]],
            x=0,
            y=62,
            walls=[{"边": "下", "起": i, "矿": "蓝铁矿"} for i in (0, 3)],
            power_mode="self_contained",
        )
        part = upper.FreeRectPartitioner(q, m=2, optional_slots=False)
        for i in range(2):
            part.model.add(part.widths[i] == 3)
            part.model.add(part.heights[i] == 8)
            part.model.add(part.counts[i]["炼蓝铁块"] == 1)
        self.assertEqual(part.solve(workers=1, budget_s=2).status, "FEASIBLE")


class Seams(unittest.TestCase):
    def test_direct_crossing_into_box_is_one_net(self):
        p = block(
            3,
            4,
            {},
            [("左", "进", BAT, 4, 10), ("上", "进", BAT, 4, 10), ("上", "进", BAT, 4, 12)],
        )
        p["成品箱"] = [{"品": BAT, "带": [(BAT, 12)]}]

        def pin(i, s, d, r, c):
            return {"id": i, "边": s, "向": d, "货": BAT, "速": r, "段": [c, c], "格": None}

        a, b, c = [
            pin(i, s, "进", 4, v)
            for i, (s, v) in enumerate([("左", 10), ("上", 10), ("上", 12)])
        ]
        qs = [
            dict(p, 框=[10, 10, 2, 1], 成品箱=[], 过界带=[a, b, pin(3, "右", "出", 8, 10)]),
            dict(
                p,
                框=[12, 10, 1, 1],
                成品箱=[],
                过界带=[pin(3, "左", "进", 8, 10), c, pin(4, "下", "出", 12, 12)],
            ),
            dict(p, 框=[10, 11, 3, 3], 过界带=[pin(4, "上", "进", 12, 12)]),
        ]
        joined = seam.solve_and_join_children(p, qs, workers=1, budget_s=4)
        self.assertEqual(joined.status, "FEASIBLE", joined.notes)
        self.assertTrue(leaf.verify_leaf_contract_in_memory(p, joined.witness)["通过"])

    def test_cache_hit_does_not_set_resolve_deadline(self):
        from 重写.parallel import WitnessHub

        def pin(i, b, d, item, loc):
            return {
                "id": i,
                "边": b,
                "向": d,
                "货": item,
                "速": 20,
                "段": ([11, 12] if loc is None else [loc, loc]),
                "格": loc,
            }

        ore = pin(1, "左", "进", "蓝铁矿", 11)
        prod = pin(2, "右", "出", "蓝铁粉末", 12)
        kw = dict(power_mode="self_contained", direct_mode="none", allow_boundary_bridge=False)
        qs = [
            _mk_q(
                [10, 10, 7, 6],
                {"炼蓝铁块": 1},
                pins=[ore, pin(3, "右", "出", "蓝铁块", None)],
                **kw,
            ),
            _mk_q(
                [17, 10, 7, 6],
                {"碎蓝铁块": 1},
                pins=[pin(3, "左", "进", "蓝铁块", None), prod],
                **kw,
            ),
        ]
        p = _mk_q([10, 10, 14, 6], {"炼蓝铁块": 1, "碎蓝铁块": 1}, pins=[ore, prod], **kw)
        hub = WitnessHub()
        for i, q in enumerate(qs):
            w = leaf.solve_leaf(seam.apply_pinned_slots(q, {3: 11 + i}), budget_s=3, workers=1)
            hub.publish_witness(q, w.witnesses[0])
        out = seam.solve_and_join_children(
            p,
            qs,
            witness_hub=hub,
            workers=1,
            budget_s=4,
            power_policy=spec.PowerPolicy.SELF_CONTAINED,
        )
        self.assertEqual(out.status, "FEASIBLE", out.notes)


def report_threads(q, budget_s, workers=1, **kwargs):
    from 重写.tests.test_parallel import _ProcProbeResult

    return _ProcProbeResult(status="UNKNOWN", stats={"workers": workers})


class Scheduling(unittest.TestCase):
    def test_explicit_pool_and_per_leaf_limit(self):
        from time import monotonic
        from 重写.parallel import HardwareProfile, execute_subblock_batch

        hw = HardwareProfile.detect(
            total_workers=4, portfolio_lanes=1, subblock_pool_workers=1, threads_per_leaf=1
        )
        for count in (1, 4):
            batch = execute_subblock_batch(
                list(range(count)),
                [block(3, 3, {}, [])] * count,
                stage_budget_s=4,
                deadline=monotonic() + 4,
                hw=hw,
                solve_leaf_fn=report_threads,
            )
            self.assertEqual(batch.parallel_slots, 1)
            self.assertEqual(len(batch.results), count)
            self.assertEqual({r.stats["workers"] for r in batch.results.values()}, {1})

    def test_expired_budget_never_spawns(self):
        from time import monotonic
        from 重写.parallel import HardwareProfile, execute_subblock_batch

        batch = execute_subblock_batch(
            [0],
            [block(3, 3, {}, [])],
            stage_budget_s=2,
            deadline=monotonic() - 1,
            hw=HardwareProfile.detect(total_workers=2),
            solve_leaf_fn=report_threads,
        )
        self.assertFalse(batch.worker_pids)


class Acceptance(unittest.TestCase):
    def test_empty_score_uses_the_frame_and_all_available_cells(self):
        from 重写.accept import run_simulator_check

        manifest = {"版本": 1, "施工": [], "开局": []}
        fixed = run_simulator_check(
            manifest, frame=(5, 2, 10, 10), target_empty_rect=[5, 2, 6, 6]
        )
        self.assertEqual(fixed.score, (100, 10))
        self.assertEqual(fixed.verified_empty_rect, [5, 2, 10, 10])
        small = run_simulator_check(manifest, frame=(2, 5, 5, 5), target_empty_rect=[6, 6])
        self.assertFalse(small.passed)
        self.assertIsNone(small.max_empty_rect)

    def test_checkpoint_is_keyed_by_requested_contract(self):
        with TemporaryDirectory(dir=safe_tmpdir()) as td:
            a = block(9, 9, {}, [], x=0, y=0, power_mode="self_contained")
            a["供电"]["fixed_poles"] = [[0, 0]]
            b = deepcopy(a)
            b["框"] = [0, 0, 10, 10]
            b["供电"]["fixed_poles"] = [[8, 8]]
            for q, resume in [(a, False), (b, True), (a, True)]:
                cfg = solver.SolverConfig(workers=1, run_dir=Path(td), resume=resume)
                result = solver.solve_contract(q, config=cfg, budget_s=3)
                self.assertEqual(result.status, "FEASIBLE")
                self.assertEqual(result.resolved_q["框"], q["框"])
                self.assertEqual(
                    result.manifest["施工"][0]["位置"], q["供电"]["fixed_poles"][0]
                )

    def test_reserved_rect_is_not_an_upper_bound(self):
        q = spec.make_problem("219", empty_rect=[25, 25])
        part = upper.FreeRectPartitioner(
            q, best_lower_bound=(625, 25), target_empty_rect=[6, 6]
        )
        self.assertFalse(part.pruned_by_bound)


class Evidence(unittest.TestCase):
    def test_superseded_proofs_are_not_indexed_or_propagated(self):
        saved = Path(__file__).with_name("fixtures") / "superseded.jsonl"
        for key in ("jsonl_path", "shared_jsonl_path"):
            with TemporaryDirectory(dir=safe_tmpdir()) as td:
                src = Path(td) / "old.jsonl"
                src.write_bytes(saved.read_bytes())
                lib = cuts.CutLibrary(**{key: src})
                self.addCleanup(lib.close)
                self.assertEqual(len(lib), 0)
                self.assertEqual(len(lib.active_variants()), 0)
                self.assertEqual(src.read_bytes(), saved.read_bytes())

    def test_gate_does_not_pass_with_missing_data(self):
        from 重写.audit_rewrite import run_stage_a_28_and_ablation_gate

        with TemporaryDirectory(dir=safe_tmpdir()) as td:
            report = run_stage_a_28_and_ablation_gate(Path(td))
            self.assertFalse(report["passed"])
            self.assertEqual(report["truth_set_count"], 3)

    def test_witness_roundtrip_preserves_source_resources(self):
        from 重写 import parallel, audit_rewrite

        q = block(
            3,
            8,
            {"炼蓝铁块": 1},
            [("上", "出", "蓝铁块", 20, 5)],
            x=3,
            y=62,
            walls=[{"边": "下", "起": 3, "矿": "蓝铁矿"}],
            power_mode="self_contained",
        )
        w = leaf.solve_leaf(q, workers=1, budget_s=3).witnesses[0]
        hub = parallel.WitnessHub()
        wid = hub.publish_witness(q, w)
        saved = hub.records_by_id[wid]
        recovered = audit_rewrite.reconstruct_witness_contract(saved)
        spec.validate_subblock_contract(recovered)
        self.assertEqual(recovered["墙口"], q["墙口"])
        self.assertTrue(hub.lookup_witnesses(recovered))


class LocalConstraints(unittest.TestCase):
    def test_bridge_ban_survives_node_but_cannot_become_a_cut(self):
        from time import monotonic

        cross = block(
            1,
            1,
            {},
            [
                ("上", "进", "源矿", 20),
                ("下", "出", "源矿", 20),
                ("左", "进", "蓝铁矿", 20),
                ("右", "出", "蓝铁矿", 20),
            ],
        )
        restricted = deepcopy(cross)
        restricted["边界规则"]["forbid_bridge_cells"] = [[10, 10]]
        lib = cuts.CutLibrary()

        def check(q):
            return solver.solve_node(
                q,
                config=solver.SolverConfig(workers=1),
                cut_library=lib,
                deadline=monotonic() + 3,
                solve_leaf_fn=leaf.solve_leaf,
                prove_relaxed_fn=leaf.prove_relaxation_infeasible,
            )

        self.assertEqual(check(restricted).status, "INFEASIBLE")
        self.assertFalse(lib.violated_by(cross))
        self.assertEqual(check(cross).status, "FEASIBLE")

    def test_repartition_keeps_the_bridge_ban_with_its_cell(self):
        p = block(
            15,
            8,
            {"炼蓝铁块": 2},
            [
                ("左", "进", "蓝铁矿", 20),
                ("左", "进", "蓝铁矿", 20),
                ("右", "出", "蓝铁块", 20),
                ("右", "出", "蓝铁块", 20),
            ],
        )
        p["边界规则"]["forbid_bridge_cells"] = [[15, 13]]
        plan = upper.propose_partition(
            p, m=2, optional_slots=False, max_machines=1, workers=1, budget_s=3
        )
        self.assertEqual(plan.status, "FEASIBLE")
        self.assertEqual(
            [c for q in plan.blocks for c in q["边界规则"].get("forbid_bridge_cells", ())],
            [[15, 13]],
        )
        merged = upper.merge_adjacent_pair(plan.blocks, 0, 1, parent_q=p)
        self.assertEqual(merged["边界规则"]["forbid_bridge_cells"], [[15, 13]])


class Recovery(unittest.TestCase):
    def test_corrupt_state_cannot_promote_subblock_or_mixed_bundle(self):
        with TemporaryDirectory(dir=safe_tmpdir()) as td:
            path = Path(td)
            q = block(10, 10, {}, [], x=0, y=0, power_mode="self_contained")
            res = solver.solve_contract(
                q, config=solver.SolverConfig(workers=1, run_dir=path), budget_s=3
            )
            self.assertEqual(res.status, "FEASIBLE")
            self.assertEqual(res.best_score, (100, 10))
            (path / "state.json").write_text("{")
            state = solver.RunCheckpoint(path, resume=True)
            self.assertFalse(state.state["incumbent_certified"])
            meta = json.loads((path / "best" / "meta.json").read_text())
            self.assertEqual(meta["verification_scope"], "static")
            self.assertFalse(meta["proof_complete"])
            (path / "best" / "认证报告.json").write_text('{"passed":false}')
            self.assertIsNone(state.load_best_result())

    def test_scan_resumes_only_for_the_same_height(self):
        with TemporaryDirectory(dir=safe_tmpdir()) as td:
            for height, resume, expect in [
                (36, False, False),
                (36, True, True),
                (37, True, False),
            ]:
                cfg = solver.SolverConfig(workers=1, run_dir=Path(td), resume=resume)
                result = solver.scan_44_widths(
                    start_w=36, min_w=36, height=height, config=cfg, per_width_budget_s=0
                )
                self.assertEqual(result["records"][0]["resumed"], expect)

    def test_sampled_score_cannot_prune_a_reserved_area(self):
        from 重写.parallel import GlobalBestSync

        with TemporaryDirectory(dir=safe_tmpdir()) as td:
            hub = GlobalBestSync(td)
            self.assertTrue(hub.publish_global_best((100, 10), [0, 0, 10, 10], certified=True))
            self.assertFalse(hub.should_prune_rect([6, 6])[0])
            saved = json.loads((Path(td) / "global_best.json").read_text())
            self.assertEqual(saved["verification_scope"], "sampled_cycles")
            self.assertFalse(saved["proof_complete"])


class RecursiveScheduling(unittest.TestCase):
    def test_inferred_average_is_not_a_limit_on_grandchildren(self):
        from 重写 import parallel

        q = spec.make_problem("219")
        unit = parallel.make_root_work_unit(q, ordinal=0)
        for explicit, expect in [(None, 3), (1, 1)]:
            cfg = solver.SolverConfig(workers=6, portfolio_lanes=1, threads_per_leaf=explicit)
            hw = parallel.HardwareProfile.detect(
                total_workers=6,
                portfolio_lanes=1,
                affinity_cores=range(6),
                threads_per_leaf=explicit,
            )
            self.assertEqual(hw.threads_per_leaf, 1)
            child = solver._apply_work_unit_to_config(cfg, unit, hw.for_single_lane())
            budget = parallel.HardwareProfile.detect(
                total_workers=child.workers,
                portfolio_lanes=1,
                subblock_pool_workers=child.subblock_pool_workers,
                threads_per_leaf=child.threads_per_leaf,
                affinity_cores=range(6),
            )
            self.assertEqual(budget.plan_batch(2), (2, expect, 1))

    def test_available_core_set_bounds_explicit_request(self):
        from 重写.parallel import HardwareProfile

        hw = HardwareProfile.detect(total_workers=4, affinity_cores=(4,))
        self.assertEqual(hw.total_cores, 1)
        self.assertEqual(hw.allowed_cores, (4,))

    def test_budget_callback_runs_once_per_job(self):
        from time import monotonic
        from 重写.parallel import HardwareProfile, execute_subblock_batch

        seen = []

        def budget(i, q, estimate):
            seen.append(i)
            return estimate if i else 0

        batch = execute_subblock_batch(
            [0, 1],
            [block(4, 4, {}, [])] * 2,
            stage_budget_s=3,
            deadline=monotonic() + 3,
            hw=HardwareProfile.detect(total_workers=2),
            solve_leaf_fn=report_threads,
            per_block_budget_fn=budget,
        )
        self.assertCountEqual(seen, [0, 1])
        self.assertEqual(set(batch.results), {0, 1})

    def test_direct_leaf_honors_limit(self):
        from time import monotonic

        seen = []

        def run(q, budget_s, workers, **kw):
            seen.append(workers)
            return report_threads(q, budget_s, workers)

        q = block(
            3, 3, {"炼蓝铁块": 1}, [("左", "进", "蓝铁矿", 20), ("右", "出", "蓝铁块", 20)]
        )
        solver.solve_node(
            q,
            config=solver.SolverConfig(workers=4, threads_per_leaf=1),
            cut_library=cuts.CutLibrary(),
            deadline=monotonic() + 3,
            solve_leaf_fn=run,
            prove_relaxed_fn=None,
        )
        self.assertEqual(seen, [1])

    def test_uneven_cpu_types_do_not_lose_the_last_core(self):
        from 重写.parallel import HardwareProfile

        hw = HardwareProfile(8, 8, 2, 4, 1, tuple(range(8)), (0, 1, 2), (3, 4, 5, 6, 7))
        lanes = hw.lane_core_slices()
        self.assertEqual([len(l) for l in lanes], [4, 4])
        self.assertCountEqual([c for lane in lanes for c in lane], range(8))


class ContractParity(unittest.TestCase):
    def test_default_facility_policy_does_not_reopen_product_merge(self):
        p = block(
            10,
            3,
            {"碎源矿": 1, "炼蓝铁块": 1},
            [
                ("上", "进", "源矿", 20, 11),
                ("下", "出", "源石粉末", 20, 11),
                ("上", "进", "蓝铁矿", 20, 14),
                ("下", "出", "蓝铁块", 20, 14),
                ("上", "进", BAT, 4, 19),
                ("右", "进", BAT, 4, 10),
            ],
            empty=[[19, 11, 1, 2]],
        )
        p["成品箱"] = [{"品": BAT, "带": [(BAT, 8)]}]
        p["边界规则"]["allow_product_merge"] = False
        plan = upper.propose_partition(
            p,
            facility_policy=spec.FacilityPolicy(),
            m=2,
            optional_slots=True,
            max_machines=2,
            workers=1,
            budget_s=3,
        )
        self.assertEqual(plan.status, "INFEASIBLE")

    def test_leaf_validates_boundary_even_with_wall_quota(self):
        q = block(
            3,
            8,
            {"炼蓝铁块": 1},
            [("上", "出", "蓝铁块", 20, 5)],
            x=3,
            y=62,
            walls=[{"边": "下", "起": 3, "矿": "蓝铁矿"}],
            power_mode="self_contained",
        )
        q["墙口配额"] = {"蓝铁矿": 1}
        q["边界规则"]["forbid_bridge_cells"] = [[70, 70]]
        with self.assertRaisesRegex(ValueError, "forbid_bridge_cells"):
            leaf.solve_leaf(q, workers=1, budget_s=2)

    def test_invalid_top_and_inner_quotas_do_not_normalize_silently(self):
        q = block(
            3,
            8,
            {"炼蓝铁块": 1},
            [("上", "出", "蓝铁块", 20, 5)],
            x=3,
            y=62,
            walls=[{"边": "下", "起": 3, "矿": "蓝铁矿"}],
            power_mode="self_contained",
        )
        q["墙口配额"] = {"蓝铁矿": 1}
        q["边界规则"]["墙口配额"] = {"源矿": 1}
        with self.assertRaisesRegex(ValueError, "墙口配额"):
            spec.normalize_contract(q)

    def test_native_retries_can_choose_both_half_rate_connections(self):
        leaf._load_exact_engine()
        from network import network

        q = block(
            8,
            8,
            {"砂叶半圈种植": 1},
            [("左", "进", "砂叶种子", 20), ("右", "出", "砂叶", 10), ("下", "出", "砂叶", 10)],
        )
        p = leaf.q_to_block_problem(q)
        uses_splitter = []
        for seed in (17, 118):
            units, _, _ = network(p, False, seed)
            uses_splitter.append(any(u["kind"] == "分流器" for u in units))
        self.assertCountEqual(uses_splitter, [False, True])


class ProbeCoverage(unittest.TestCase):
    def test_same_jam_cannot_fill_all_six_slots(self):
        from 重写.accept import validate_joint_probe_report

        jam = {"堵仓": [True, True], "步": 4000, "放开后": {"通过": True}}
        incomplete = {"首测": {"通过": True}, "堵仓": [jam] * 6, "通过": True}
        self.assertFalse(validate_joint_probe_report(incomplete)[0])

    def test_missing_long_jam_or_original_order(self):
        from 重写.accept import validate_ip_check_report

        complete = {
            "组装": "通过",
            "开局后零干预": {"达标": True},
            "缺电单位": [],
            "堵满后放开": [
                {"堵法": mode, "堵住": {"堵住步数": span}, "放开后": {"达标": True}}
                for span in (4000, 40000)
                for mode in ("仓库满", "储存箱仓储模式")
            ],
            "离线重建": [
                {"先后": name, "结果": {"达标": True}}
                for name in ("原序", "倒序", *(["随机"] * 4))
            ],
        }
        self.assertTrue(validate_ip_check_report(complete)[0])
        for key in ("堵满后放开", "离线重建"):
            incomplete = deepcopy(complete)
            incomplete[key][0] = incomplete[key][-1]
            self.assertFalse(validate_ip_check_report(incomplete)[0], key)


class ProofHistory(unittest.TestCase):
    def test_combined_audit_never_promotes_old_cuts(self):
        from 重写.audit_rewrite import collect_all_permanent_cuts

        saved = Path(__file__).with_name("fixtures") / "superseded.jsonl"
        with TemporaryDirectory(dir=safe_tmpdir()) as td:
            root = Path(td)
            (root / "cuts.jsonl").write_bytes(saved.read_bytes())
            lib, summary, rules = collect_all_permanent_cuts(root)
            self.addCleanup(lib.close)
            self.assertEqual(rules, [])
            self.assertEqual(len(lib), 0)
            self.assertEqual(summary["superseded_cuts"], 2)

    def test_fresh_external_proof_survives_sqlite_reopen(self):
        from contextlib import closing

        historical = Path(__file__).with_name("fixtures") / "superseded.jsonl"
        entry = json.loads(historical.read_text().splitlines()[0])
        entry["rule"]["w"] = 3
        entry["id"] = cuts.canonical_digest(entry["rule"])
        self.assertTrue(cuts.cold_reverify_rule(entry["rule"], timeout_s=3))
        with TemporaryDirectory(dir=safe_tmpdir()) as td:
            db = Path(td) / "cache.sqlite"
            with closing(cuts.CutLibrary(db_path=db)) as old:
                with old.db:
                    old.db.execute(
                        "INSERT INTO cuts VALUES(?,?,?,?,?)",
                        (
                            entry["id"],
                            entry["kind"],
                            json.dumps(entry["rule"]),
                            json.dumps(entry["evidence"]),
                            json.dumps(entry["source"]),
                        ),
                    )
            shared = Path(td) / "shared_cuts.jsonl"
            entry["evidence"]["proof_version"] = cuts.PROOF_VERSION
            shared.write_text(json.dumps(entry) + "\n")
            with closing(cuts.CutLibrary(db_path=db)) as lib:
                self.assertEqual(len(lib), 0)
                lib.import_external_cuts(shared, force=True, persist_to_local=True)
                self.assertIn(entry["id"], lib.rules)
            with closing(cuts.CutLibrary(db_path=db)) as reopened:
                self.assertIn(entry["id"], reopened.rules)


class CoreOutletAllocation(unittest.TestCase):
    def test_exposed_core_side_needs_matching_ore_not_just_enough_belts(self):
        # 核心占下块，朝上的三个口必须直接出矿。外来蓝铁矿不能代替核心出源矿。
        for source_above in (0, 1, 2, 3):
            with self.subTest(source_above=source_above):
                q = block(
                    15,
                    18,
                    {},
                    [("左", "进", "蓝铁矿", 20, y) for y in range(18, 22)]
                    + [("上", "出", "蓝铁矿", 20)] * (5 - source_above)
                    + [("上", "出", "源矿", 20)] * source_above
                    + [("下", "出", "蓝铁矿", 20)] * source_above
                    + [("下", "出", "源矿", 20)] * (5 - source_above),
                )
                q["核心"] = {
                    "左上": [13, 16],
                    "取货轴": "上下",
                    "出矿": [{"矿": "蓝铁矿", "数": 1}, {"矿": "源矿", "数": 5}],
                    "收货": [],
                }
                spec.validate_subblock_contract(q)
                part = upper.FreeRectPartitioner(q, m=2, proof_mode=True)
                # 只考察向上直出的这组流，不让证伪模型额外补一条反向循环带。
                part.model.add(part.pair_flows[0, 1, ("源矿", 20)] == 0)
                for rect, pos in zip(part.rects, [(0, 0, 15, 6), (0, 6, 15, 18)]):
                    for z, v in zip(rect, pos):
                        part.model.add(z == v)
                sat = upper.cp.CpSolver()
                sat.parameters.num_workers = 1
                status = sat.status_name(sat.solve(part.model))
                if source_above < 2:
                    self.assertEqual(status, "INFEASIBLE")
                else:
                    self.assertIn(status, upper.OK_STATUS)
                    for child in part.decode(sat)[1]:
                        self.assertTrue(spec.core_bound_valid(child))


class CoreCorridors(unittest.TestCase):
    def test_distant_wall_port_leaves_the_cores_corridor_open(self):
        for side, frame, core_pos, export, wall_export in (
            ("左", [0, 10, 12, 14], [1, 10], ("上", 0), ("右", 22)),
            ("下", [10, 58, 14, 12], [10, 60], ("左", 69), ("上", 22)),
        ):
            for active in (True, False):
                with self.subTest(side=side, active=active):
                    x, y, w, h = frame
                    pins = [(export[0], "出", "蓝铁矿", 20, export[1])]
                    if active:
                        pins.append((wall_export[0], "出", "源矿", 20, wall_export[1]))
                    q = block(
                        w,
                        h,
                        {},
                        pins,
                        x=x,
                        y=y,
                        core={
                            "左上": core_pos,
                            "取货轴": "左右" if side == "左" else "上下",
                            "出矿": [{"边": side, "矿": "蓝铁矿", "数": 1}],
                            "收货": [],
                        },
                        walls=[{"边": side, "起": 21, "矿": "源矿"}],
                        power_mode="relaxed_ignore",
                    )
                    if not active:
                        q["墙口配额"] = {"源矿": 0, "蓝铁矿": 0}
                    q = spec.normalize_contract(q)
                    leaf_result = leaf.solve_leaf(q, workers=1, budget_s=3)
                    self.assertEqual(leaf_result.status, "FEASIBLE")
                    self.assertTrue(
                        leaf.verify_leaf_contract_in_memory(q, leaf_result.witnesses[0])["通过"]
                    )
                    self.assertTrue(spec.core_bound_valid(q))
                    spec.validate_subblock_contract(q)


class TransferableProofs(unittest.TestCase):
    def test_no_product_merge_does_not_forbid_half_rate_materials(self):
        from time import monotonic

        def stream(item, rate):
            q = block(
                2,
                1,
                {},
                [
                    ("左", "进", item, rate),
                    ("上", "进", item, rate),
                    ("右", "出", item, 2 * rate),
                ],
                power_mode="relaxed_ignore",
            )
            q["边界规则"]["allow_product_merge"] = False
            spec.validate_subblock_contract(q)
            return q

        forbidden = stream(BAT, 4)
        legal = stream("砂叶", 10)
        self.assertEqual(leaf.solve_leaf(legal, workers=1, budget_s=2).status, "FEASIBLE")
        self.assertTrue(leaf.prove_relaxation_infeasible(forbidden, 2))
        lib = cuts.CutLibrary()
        rule = lib._contract_to_probe_rule(forbidden)
        lib.publish(rule, {"engine": "CP-SAT", "status": "INFEASIBLE"})
        self.assertTrue(lib.violated_by(forbidden))
        self.assertFalse(lib.violated_by(legal))
        answer = solver.solve_node(
            legal,
            config=solver.SolverConfig(workers=1),
            cut_library=lib,
            deadline=monotonic() + 3,
            solve_leaf_fn=leaf.solve_leaf,
            prove_relaxed_fn=None,
        )
        self.assertEqual(answer.status, "FEASIBLE")

    def test_flexible_merge_includes_the_intermediate_lane_in_the_role_graph(self):
        q = block(
            3,
            1,
            {},
            [
                ("左", "进", CAP, 3),
                ("上", "进", CAP, 4),
                ("上", "进", CAP, 4),
                ("右", "出", CAP, 11),
            ],
        )
        rule = cuts.CutLibrary._contract_to_probe_rule(q)
        roles = cuts.extract_colored_hypergraph(rule)
        self.assertEqual(
            set(cuts._collect_tags_in_hg(roles)), {(CAP, i) for i in (3, 4, 7, 8, 11)}
        )


class SiblingReuse(unittest.TestCase):
    def test_new_sibling_layout_is_available_before_returning_unknown(self):
        result, hub, parent = self.join_one_layout("relaxed_shared_pool")
        self.assertEqual(result.status, "FEASIBLE", result.notes)
        self.assertTrue(leaf.verify_leaf_contract_in_memory(parent, result.witness)["通过"])
        self.assertEqual(hub.stats["lookup_hits"], 1)

    def test_reuse_without_power_is_not_an_assembled_layout(self):
        result, hub, _ = self.join_one_layout("relaxed_ignore")
        self.assertEqual(hub.stats["lookup_hits"], 1)
        self.assertEqual(result.status, "SEAM_CONFLICT", result.notes)
        self.assertIsNone(result.witness)
        self.assertEqual(result.cuts_added, 0)

    def join_one_layout(self, power_mode):
        from 重写.parallel import WitnessHub
        from 重写.tests.test_seam import _StubLeafRes

        def smelters(x, count):
            q = block(
                3 * count,
                3,
                {"炼蓝铁块": count},
                [("上", "进", "蓝铁矿", 20)] * count + [("下", "出", "蓝铁块", 20)] * count,
                x=x,
                power_mode=power_mode,
            )
            return q

        parent = smelters(10, 2)
        siblings = [smelters(10, 1), smelters(13, 1)]
        for child, indices in zip(siblings, ((0, 2), (1, 3))):
            for pin, index in zip(child["过界带"], indices):
                pin["id"] = index
        solved = leaf.solve_leaf(siblings[0], budget_s=2, workers=1)
        self.assertEqual(solved.status, "FEASIBLE")

        def solve_one(q, budget_s, **kwargs):
            return solved if q["框"][0] == 10 else _StubLeafRes("UNKNOWN")

        hub = WitnessHub()
        result = seam.solve_and_join_children(
            parent,
            siblings,
            budget_s=5,
            workers=1,
            solve_leaf_fn=solve_one,
            witness_hub=hub,
        )
        return result, hub, parent


class WallPacking(unittest.TestCase):
    def test_only_mandatory_ore_landings_reduce_body_span(self):
        walls = [{"边": "左", "起": y, "矿": "蓝铁矿"} for y in (10, 13, 16)]

        def with_active(n):
            return block(
                7,
                9,
                {"炼蓝铁块": 4},
                [("上", "进", "蓝铁矿", 20)] * (4 - n) + [("右", "出", "蓝铁块", 20)] * 4,
                x=0,
                walls=walls,
            )

        self.assertFalse(bare_table.check_arith_l1_plus_infeasible(with_active(2))[0])
        self.assertTrue(bare_table.check_arith_l1_plus_infeasible(with_active(3))[0])

    def test_three_free_cells_allow_a_small_body_but_not_a_wide_grinder(self):
        ends = [("右", "出", "蓝铁块", 20)] * 3 + [
            ("上", "进", "荞花粉末", 20),
            ("上", "进", "荞花粉末", 20),
            ("上", "进", "砂叶粉末", 20),
            ("下", "出", "细磨荞花粉末", 20),
        ]
        q = block(
            7,
            10,
            {"炼蓝铁块": 3, "研细荞满载": 1},
            ends,
            x=0,
            walls=[{"边": "左", "起": y, "矿": "蓝铁矿"} for y in (10, 13, 17)],
        )
        spec.validate_subblock_contract(q)
        self.assertEqual(
            bare_table.check_arith_l1_plus_infeasible(q), (True, "mandatory_wall_front_packing")
        )

    def test_wall_load_is_visible_before_the_first_lower_call(self):
        from ortools.sat.python import cp_model

        ends = [("下", "出", "蓝铁块", 20)] * 4 + [
            ("上", "进", "蓝铁矿", 20),
            ("上", "进", "荞花粉末", 20),
            ("上", "进", "荞花粉末", 20),
            ("上", "进", "砂叶粉末", 20),
            ("下", "出", "细磨荞花粉末", 20),
        ]
        parent = block(
            14,
            10,
            {"炼蓝铁块": 4, "研细荞满载": 1},
            ends,
            x=0,
            walls=[{"边": "左", "起": y, "矿": "蓝铁矿"} for y in (10, 13, 17)],
        )
        for left_count, expected in ((2, cp_model.OPTIMAL), (3, cp_model.INFEASIBLE)):
            part = upper.FreeRectPartitioner(parent, m=2, max_machines=4, proof_mode=True)
            for i in range(2):
                part.model.add(part.widths[i] == 7)
                part.model.add(part.heights[i] == 10)
            part.model.add(part.rects[0][0] == 0)
            part.model.add(part.counts[0]["研细荞满载"] == 1)
            part.model.add(part.counts[0]["炼蓝铁块"] == left_count)
            engine = cp_model.CpSolver()
            engine.parameters.num_workers = 1
            engine.parameters.max_time_in_seconds = 2
            self.assertEqual(engine.solve(part.model), expected, left_count)


class ProjectionScope(unittest.TestCase):
    def test_body_only_export_does_not_infer_ore_from_placeholder_recipe(self):
        # 同一块，若口闲置，右边三列恰好可放 3×3。
        rule = {
            "kind": "L1",
            "static_only": True,
            "w": 4,
            "h": 3,
            "fixture": {"walls": [["左", 0, "上"]], "core": None, "reserves": []},
            "shapes": [1, 0, 0],
        }
        self.assertFalse(cuts.is_rule_covered_by_static_arith(rule))
        self.assertTrue(cuts.is_rule_covered_by_static_arith(dict(rule, w=3)))


class DepthSelection(unittest.TestCase):
    def test_depth_controls_how_many_levels_are_partitioned(self):
        parser = solver.build_arg_parser()
        self.assertIsNone(parser.parse_args(["--case", "219"]).max_recursion_depth)
        for depth in (0, 1):
            cfg = parser.parse_args(["--case", "24", "--max-recursion-depth", str(depth)])
            self.assertEqual(cfg.max_recursion_depth, depth)
        with self.assertRaises(ValueError):
            solver.SolverConfig(max_recursion_depth=-1)


class WallProjectionAtRoot(unittest.TestCase):
    def test_one_report_enables_both_wall_directions_once(self):
        part = upper.FreeRectPartitioner(spec.make_problem("219"), m=8)
        before = len(part.model.proto.constraints)
        part.install_lazy_arith_cut({}, "mandatory_wall_front_packing")
        installed = len(part.model.proto.constraints)
        self.assertGreaterEqual(installed - before, 2 * 2 * part.K)
        self.assertFalse(part.model.validate())
        part.install_lazy_arith_cut({}, "mandatory_wall_front_packing")
        self.assertEqual(len(part.model.proto.constraints), installed)

    def test_blocked_assignment_is_not_reused_as_a_complete_hint(self):
        class Rejected:
            calls = 0

            def find_violations(self, blocks):
                self.calls += 1
                return [(0, {})]

        library = Rejected()
        part = upper.FreeRectPartitioner(spec.make_problem("219"), m=8)
        part._populate_warm_hints(317, 8, workers=2, cut_library=library)
        self.assertGreater(library.calls, 0)
        proto = part.model.proto
        self.assertLess(len(proto.solution_hint.vars), len(proto.variables))
