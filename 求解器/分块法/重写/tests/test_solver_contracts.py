"""已知可行的小图必须能穿过找图、判死、复用和拼接边界。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

from 重写 import cuts, leaf, observation, parallel, seam, solver, spec, upper
from 重写.accept import safe_tmpdir
from 重写.tests.test_replay import block


def slow_first_task(q, budget_s, *, workers, **kw):
    if workers > 1:
        sleep(.01)
        return leaf.LeafResult(status="UNKNOWN")
    sleep(.45 if q["框"][0] == 0 else .025)
    return leaf.LeafResult(status="FEASIBLE")


class ContractInput(unittest.TestCase):
    def test_normalization_does_not_truncate_or_erase_invalid_quantities(self):
        q = block(4, 4, {"炼蓝铁块": 1}, [("上", "进", "蓝铁矿", 20), ("下", "出", "蓝铁块", 20)])
        q["规格"]["炼钢块"] = -1
        with self.assertRaises(ValueError):
            spec.normalize_contract(q)
        del q["规格"]["炼钢块"]
        q["过界带"][0]["速"] = 20.5
        with self.assertRaises(ValueError):
            spec.normalize_contract(q)


class HistoryHandoff(unittest.TestCase):
    def test_unchanged_booster_is_not_relaunched_after_unknown(self):
        tasks = [block(5, 5, {"炼蓝铁块": 1}, [], x=i * 6) for i in range(4)]
        hw = parallel.HardwareProfile(4, 8, 1, 4, 1)
        batch = parallel.execute_subblock_batch(
            range(4), tasks, stage_budget_s=2, deadline=monotonic()+2,
            hw=hw, solve_leaf_fn=slow_first_task, force_multiprocess=True,
        )
        self.assertEqual(batch.results[0].status, "FEASIBLE")
        # 最多有 2 核、3 核两种不同的增援，不允许反复重启同一组。
        self.assertLessEqual(batch.boosters_launched, 2)

    def test_shared_prefix_is_not_reread_and_foreign_appends_are_kept(self):
        with TemporaryDirectory(dir=safe_tmpdir()) as work:
            a, b = Path(work) / "a.jsonl", Path(work) / "b.jsonl"
            shared = cuts.CutLibrary(jsonl_path=a)
            def impossible(width):
                return block(width, 1, {"炼蓝铁块": 1},
                             [("左", "进", "蓝铁矿", 20), ("右", "出", "蓝铁块", 20)])
            self.assertIsNotNone(shared.record_infeasible(impossible(2), budget_s=1))
            child = cuts.CutLibrary(jsonl_path=b, shared_jsonl_path=a)
            self.assertTrue(child.violated_by(impossible(2)))
            self.assertEqual(child.sync_from_disk(), 0)
            self.assertEqual(child.external_stats["duplicates"], 0)
            # 另一写者先追加一条，后来的本进程写入不得越过它。
            peer = cuts.CutLibrary(jsonl_path=b)
            q = block(3, 3, {"炼蓝铁块": 1},
                      [("上", "进", "蓝铁矿", 20), ("左", "出", "蓝铁块", 20)])
            self.assertIsNotNone(peer.record_infeasible(q, budget_s=1))
            child.sync_from_disk()
            self.assertTrue(child.violated_by(q))


class PoleProjection(unittest.TestCase):
    def test_fixed_poles_are_kept_without_power_demand(self):
        q = block(3, 3, {}, [])
        q["供电"]["fixed_poles"] = [[4, 10]]
        res = solver.solve_node(q, config=solver.SolverConfig(workers=1),
                                cut_library=cuts.CutLibrary(), deadline=monotonic()+1,
                                solve_leaf_fn=leaf.solve_leaf, prove_relaxed_fn=None)
        self.assertTrue(leaf.verify_leaf_contract_in_memory(q, res.witness)["通过"])
        self.assertEqual(seam.resolve_poles_min_cover_cpsat(q, [q], [res.witness]),
                         ([(4, 10)], []))

    def test_clipped_reserve_does_not_become_the_factory_target(self):
        q = block(2, 2, {}, [("左", "进", "砂叶", 20, 10), ("右", "出", "砂叶", 20, 10)],
                  empty=[[10, 11, 1, 1]])
        r = solver.solve_contract(q, config=solver.SolverConfig(workers=1), budget_s=2)
        self.assertEqual(r.status, "FEASIBLE")
        self.assertTrue(r.report.passed)

    def test_fixed_pole_is_retained_across_a_one_cell_overlap(self):
        parent = block(
            6, 3, {"炼蓝铁块": 2},
            [("上", "进", "蓝铁矿", 20, 11), ("下", "出", "蓝铁块", 20, 11),
             ("上", "进", "蓝铁矿", 20, 14), ("下", "出", "蓝铁块", 20, 14)],
        )
        parent["供电"]["fixed_poles"] = [[4, 10], [16, 10]]
        plan = upper.propose_partition(
            parent, m=2, optional_slots=False, max_machines=1, workers=1, budget_s=2)
        self.assertEqual(plan.status, "FEASIBLE")
        left, right = sorted(plan.blocks, key=lambda b: b["框"][0])
        self.assertIn([4, 10], left["供电"]["fixed_poles"])
        self.assertNotIn([4, 10], right["供电"]["fixed_poles"])
        combined = upper.merge_adjacent_pair(plan.blocks, 0, 1, parent_q=parent)
        self.assertIn([4, 10], combined["供电"]["fixed_poles"])


class NativeConstruction(unittest.TestCase):
    def test_failed_initial_placement_is_not_a_router_launch(self):
        # 4×4 的中心格被保留，3×3 机身无处落脚。
        q = block(4, 4, {"炼蓝铁块": 1},
                  [("上", "进", "蓝铁矿", 20), ("下", "出", "蓝铁块", 20)],
                  empty=[[11, 11, 1, 1]], power_mode="relaxed_ignore")
        with TemporaryDirectory(dir=safe_tmpdir()) as work:
            with observation.recording(work):
                result = leaf.solve_leaf(q, .15, workers=1, constructive_only=True)
                self.assertEqual(result.status, "UNKNOWN")
            event = next(e for e in observation.read_events(work) if e["event"] == "native")
        self.assertEqual(event["trials"], 0)
        self.assertGreater(event["seeds_attempted"], 0)

    def test_junctions_touch_the_seam_and_machine_without_padding(self):
        self.assert_native(block(
            1, 1, {}, [("上", "进", "砂叶", 10), ("下", "进", "砂叶", 10),
                       ("右", "出", "砂叶", 20)],
            power_mode="relaxed_ignore", direct_mode="none",
        ))
        self.assert_native(block(
            3, 4, {"炼蓝铁块": 1},
            [("上", "进", "蓝铁矿", 20, 11), ("下", "出", "蓝铁块", 10, 11),
             ("左", "出", "蓝铁块", 10, 13)],
            power_mode="relaxed_ignore",
        ))

    def assert_native(self, q):
        result = leaf.solve_leaf(q, workers=1, budget_s=1.0, constructive_only=True)
        self.assertEqual(result.status, "FEASIBLE", result.stats)
        self.assertTrue(leaf.verify_leaf_contract_in_memory(q, result.witnesses[0])["通过"])

    def test_pinned_and_singleton_span_allow_same_direct_machine(self):
        for pos in (None, 11):
            with self.subTest(pos=pos):
                q = block(
                    3, 3, {"炼蓝铁块": 1},
                    [("上", "进", "蓝铁矿", 20, pos), ("下", "出", "蓝铁块", 20, pos)],
                    power_mode="relaxed_ignore",
                )
                for pin in q["过界带"]:
                    pin["段"] = [11, 11]
                self.assert_native(q)


class JunctionProofs(unittest.TestCase):
    def test_old_proofs_for_single_slow_stream_are_still_reusable(self):
        rows = Path(__file__).with_name("fixtures") / "single-stream.jsonl"
        lib = cuts.CutLibrary(shared_jsonl_path=rows)
        self.assertEqual(len(lib), 2)
        for record in map(json.loads, rows.read_text().splitlines()):
            q = cuts.reconstruct_contract_from_rule(record["rule"])
            self.assertFalse(spec.junction_review(q))
            self.assertTrue(lib.violated_by(q))

    def test_an_old_generalized_false_cut_cannot_be_reused(self):
        fixture = Path(__file__).with_name("fixtures") / "superseded-junction.jsonl"
        rec = json.loads(fixture.read_text())
        lib = cuts.CutLibrary(shared_jsonl_path=fixture)
        self.assertIn(rec["id"], lib.superseded_ids)
        self.assertFalse(lib.rules)
        self.assertFalse(cuts.cold_reverify_rule(rec["rule"], timeout_s=1))

    def test_idle_wall_reserves_cells_without_connecting_a_port(self):
        q = block(
            2, 3, {},
            [("上", "进", "砂叶", 10, 1), ("下", "进", "砂叶", 10, 1),
             ("右", "出", "砂叶", 20, 2)],
            x=0, y=1,
        )
        q["墙口"] = [{"边": "左", "起": 1, "矿": None}]
        q["墙口配额"] = {"蓝铁矿": 0, "源矿": 0}
        self.assert_constructible(spec.normalize_contract(q))

    def test_equally_balanced_products_can_travel_together_and_split_again(self):
        item = "精选荞愈胶囊"
        q = block(
            2, 1, {},
            [("左", "进", item, 4, 10), ("上", "进", item, 3, 10),
             ("上", "出", item, 3, 11), ("右", "出", item, 4, 10)],
        )
        self.assert_constructible(q)

    def assert_constructible(self, q):
        spec.validate_subblock_contract(q)
        result = leaf.solve_leaf(q, workers=1, budget_s=2)
        self.assertEqual(result.status, "FEASIBLE", result.stats)
        self.assertTrue(leaf.verify_leaf_contract_in_memory(q, result.witnesses[0])["通过"])
        self.assertFalse(leaf.prove_relaxation_infeasible(q, budget_s=2))
        lib = cuts.CutLibrary()
        self.assertIsNone(lib.record_infeasible(q, budget_s=2))
        self.assertFalse(lib.violated_by(q))

    def test_two_cells_can_split_and_rejoin_despite_balanced_labels(self):
        q = block(
            2, 1, {},
            [("左", "进", "砂叶", 20, 10), ("上", "出", "砂叶", 10, 10),
             ("上", "进", "砂叶", 10, 11), ("右", "出", "砂叶", 20, 10)],
        )
        self.assert_constructible(q)

    def test_two_mergers_can_each_take_four_plus_three(self):
        item = "精选荞愈胶囊"
        q = block(
            2, 1, {},
            [("上", "进", item, 4, 10), ("上", "进", item, 4, 11),
             ("下", "进", item, 3, 10), ("下", "进", item, 3, 11),
             ("左", "出", item, 7, 10), ("右", "出", item, 7, 10)],
        )
        self.assert_constructible(q)
