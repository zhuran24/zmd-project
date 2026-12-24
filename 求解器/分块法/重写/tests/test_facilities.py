"""分配仍有自由度时，原位姿失败不能排除同一套框。"""

import unittest
from time import monotonic

from 重写 import cuts, leaf, parallel, seam, solver, spec, upper, observation as obs
from 重写.accept import safe_tmpdir
from tempfile import TemporaryDirectory
from 重写.facilities import Mobility
from 重写.tests.test_replay import block


class RetryScope(unittest.TestCase):
    def test_native_can_slide_reserve_without_restarting_the_node(self):
        q = block(7, 6, {}, [("上", "进", "砂叶", 20, 10), ("下", "出", "砂叶", 20, 10)],
                  empty=[[10, 10, 6, 6]])
        scope = Mobility.from_request(dict(q, 空地=[[6, 6]]))
        with TemporaryDirectory(dir=safe_tmpdir()) as work:
            with obs.recording(work):
                r = leaf.solve_leaf(q, 2, workers=1, constructive_only=True, mobility=scope)
            native = next(e for e in obs.read_events(work) if e["event"] == "native")
        self.assertEqual(r.status, "FEASIBLE")
        self.assertEqual(native["trials"], 1)
        self.assertGreater(native["facility_moves"], 0)
        self.assertEqual(r.witnesses[0].placement.reserve, (11, 10, 6, 6))

    def test_native_can_rotate_core_with_all_its_ports(self):
        q = block(9, 9, {}, [("上", "出", "蓝铁矿", 20, 11)],
                  core={"左上":[10,10], "取货轴":"左右",
                        "出矿":[{"矿":"蓝铁矿","数":1}], "收货":[]})
        result = leaf.solve_leaf(q, 2, workers=1, mobility=Mobility(core=True))
        self.assertEqual(result.status, "FEASIBLE")
        witness = result.witnesses[0]
        self.assertEqual(witness.placement.core, (10, 10, "上下"))
        self.assertTrue(leaf.verify_leaf_contract_in_memory(witness.placement.apply(q), witness)["通过"])

    def test_partition_decides_child_frames_core_axis_and_reserve_together(self):
        core = {"左上":[10, 13], "取货轴":"左右",
                "出矿":[{"矿":"源矿","数":1}], "收货":[]}
        parent = block(
            26, 18, {"炼蓝铁块":2},
            [("上","进","蓝铁矿",20,11), ("下","出","蓝铁块",20,11),
             ("上","进","蓝铁矿",20,33), ("下","出","蓝铁块",20,33),
             ("上","出","源矿",20,24)],
            core=core, empty=[[26,19,6,6]],
        )
        scope = Mobility.from_request(dict(parent, 核心=dict(core, 左上=None), 空地=[[6,6]]))
        p = upper.FreeRectPartitioner(parent, m=2, optional_slots=False, max_machines=1,
                                      root_decide_facilities=False, mobility=scope)
        for slot, rect in enumerate(((0,0,12,18), (12,0,26,18))):
            for var, value in zip(p.rects[slot], rect):
                p.model.add(var == value)
        # 这是同一个模型中的约束。两项设施都必须换到原来对面的子块。
        p.model.add(p.cx_var == 23)
        p.model.add(p.cy_var == 10)
        p.model.add(p.axis_ud_var == 1)
        p.model.add(p.rx_var == 13)
        p.model.add(p.ry_var == 16)
        result = p.solve(budget_s=3, workers=1)
        self.assertEqual(result.status, "FEASIBLE")
        self.assertEqual(result.parent_q["核心"], dict(core, 左上=[23,10], 取货轴="上下"))
        self.assertEqual(result.blocks[1]["核心"], result.parent_q["核心"])
        self.assertEqual(result.parent_q["空地"], [[13,16,6,6]])
        self.assertEqual(result.blocks[0]["空地"], result.parent_q["空地"])
        self.assertEqual(parent["核心"]["左上"], [10,13])
        self.assertEqual(parent["过界带"], result.parent_q["过界带"])
        for q in result.blocks:
            spec.validate_subblock_contract(q)

    def test_a_cutoff_during_model_build_is_not_a_proof(self):
        result = upper.propose_partition(spec.make_problem("219"), m=12,
                                         max_machines=22, workers=1, budget_s=0.0)
        self.assertEqual(result.status, "UNKNOWN")
        self.assertFalse(result.proven_infeasible)
        curve = result.stats["curve"]
        self.assertFalse(curve["model_complete"])
        self.assertEqual(curve["raw_count"], 0)
        self.assertEqual(curve["stop_reason"], "budget_exhausted")

    def test_root_rejects_a_change_to_user_supplied_coordinates(self):
        q = spec.make_problem("219", core_pos=[30, 30], empty_rect=[12, 12, 6, 6])
        self.assertFalse(Mobility.from_request(q).active)
        for change in ("core", "reserve"):
            p = upper.FreeRectPartitioner(q, m=8, optimize_empty_rect=True)
            p.model.add(p.cx_var != 30 if change == "core" else p.rx_var != 12)
            result = p.solve(budget_s=2, workers=1)
            self.assertEqual(result.status, "INFEASIBLE")
            self.assertFalse(result.proven_infeasible)

    def test_join_uses_the_chosen_core_for_pins_cache_and_parent(self):
        core = {"左上": [10, 10], "取货轴": "左右",
                "出矿": [{"矿": "蓝铁矿", "数": 1}], "收货": []}
        edges = [("上", "出", "蓝铁矿", 20, 12)]
        parent = block(11, 9, {}, edges, core=core)
        left = block(10, 9, {}, edges, core=core)
        right = block(1, 9, {}, [], x=20)
        # 只有横移一格并把出矿轴转为上下，x=12 才会对准核心口。
        free = Mobility.from_request(dict(parent, 核心=dict(core, 左上=None)))
        hub, lib = parallel.WitnessHub(), cuts.CutLibrary()

        def solve_child(q, budget, **kw):
            answer = solver.solve_node(
                q, mobility=free.for_block(q), config=solver.SolverConfig(workers=1),
                cut_library=lib, witness_hub=hub, deadline=monotonic()+budget,
                solve_leaf_fn=leaf.solve_leaf, prove_relaxed_fn=leaf.prove_relaxation_infeasible)
            return leaf.LeafResult(answer.status, [answer.witness] if answer.witness else [])

        joined = seam.solve_and_join_children(
            parent, [left, right], cut_library=lib, witness_hub=hub,
            solve_leaf_fn=solve_child, mobility=free, budget_s=4, workers=1,
        )
        self.assertEqual(joined.status, "FEASIBLE", joined.notes)
        actual = joined.resolved_q
        self.assertEqual(actual["核心"], dict(core, 左上=[11, 10], 取货轴="上下"))
        self.assertEqual(actual["过界带"], parent["过界带"])
        self.assertTrue(leaf.verify_leaf_contract_in_memory(actual, joined.witness)["通过"])
        self.assertFalse(hub.lookup_witnesses(parent, max_witnesses=1))
        self.assertTrue(hub.lookup_witnesses(actual, max_witnesses=1))

    def test_only_a_complete_free_reserve_can_change_its_origin(self):
        q = block(7, 6, {}, [("上","进","砂叶",20,10), ("下","出","砂叶",20,10)],
                  empty=[[10, 10, 6, 6]])
        # 钉在 x=10 的上下口要求挪出一列。原题指定位置时不能挪。
        fixed = Mobility.from_request(q)
        free = Mobility.from_request(dict(q, 空地=[[6, 6]]))
        self.assertFalse(fixed.for_block(q).active)
        self.assertFalse(free.for_block(dict(q, 空地=[[10, 10, 3, 6]])).active)
        self.assertTrue(free.for_block(q).active)
        lib = cuts.CutLibrary()
        with TemporaryDirectory(dir=safe_tmpdir()) as work:
            with obs.recording(work):
                result = solver.solve_node(
                    q, config=solver.SolverConfig(workers=1), cut_library=lib,
                    deadline=monotonic()+3, solve_leaf_fn=leaf.solve_leaf,
                    prove_relaxed_fn=leaf.prove_relaxation_infeasible, mobility=free)
            nodes = [e for e in obs.read_events(work) if e["event"] == "node_start"]
        self.assertEqual(len(nodes), 1)
        self.assertEqual(result.status, "FEASIBLE")
        self.assertEqual(result.resolved_q["空地"], [[11, 10, 6, 6]])
        self.assertEqual(q["空地"], [[10, 10, 6, 6]])
        self.assertTrue(leaf.verify_leaf_contract_in_memory(result.resolved_q, result.witness)["通过"])
        self.assertFalse(lib.violated_by(result.resolved_q))

    def test_same_frames_can_change_external_flows(self):
        parent = block(8, 4, {"炼蓝铁块": 2}, [
            (side, io, item, 20)
            for side in ("上", "下")
            for io, item in (("进", "蓝铁矿"), ("出", "蓝铁块"))
        ])

        def propose(flipped, excluded=()):
            p = upper.FreeRectPartitioner(parent, m=2, max_machines=1, optional_slots=False)
            for i, frame in enumerate(((0, 0, 4, 4), (4, 0, 8, 4))):
                for z, v in zip(p.rects[i], frame):
                    p.model.add(z == v)
            p.model.add(p.cross_expr == 0)
            for j, g in enumerate(p.outer_groups):
                to_left = (g["side"] == "上") == (g["io"] == "进")
                p.model.add(p.outer_flows[0, j] == int(to_left != flipped))
            return p.solve(avoid_plans=excluded, budget_s=2, workers=1)

        first = propose(False)
        self.assertEqual(first.status, "FEASIBLE")
        prior = [{"blocks": first.blocks}]
        other = propose(True, prior)
        self.assertEqual(other.status, "FEASIBLE")
        same = propose(False, prior)
        self.assertNotEqual(same.status, "FEASIBLE")
        self.assertFalse(same.proven_infeasible)
