"""`重写/bare_table.py` 与 `重写/upper.py` 单元测试：零误杀裸刚体包络与全层级同构自由切分器。"""

from __future__ import annotations

import ast
import copy
from collections import Counter
import os
from pathlib import Path
import unittest

from 重写 import bare_table, cuts, seam, spec, upper


def _check_flow_delivery(case, plan):
    """按有向边逐条核对提案和下发的两端。净收支相同不足以替代逐条核对。"""
    links, outer = seam.extract_internal_links(plan.blocks)
    delivered = Counter(
        (edge.src_block, edge.dst_block, edge.item, edge.rate) for edge in links
    )
    for i, _, pin in outer:
        src, dst = (i, None) if pin["向"] == "出" else (None, i)
        delivered[src, dst, pin["货"], pin["速"]] += 1
    expected = Counter()
    for f in plan.flows:
        expected[f["src"], f["dst"], f["item"], f["rate"]] += f["n"]
    case.assertEqual(expected, delivered)
    case.assertEqual(2 * len(links) + len(outer), sum(len(b["过界带"]) for b in plan.blocks))


class TestBareTableZeroFalsePositiveAndExactness(unittest.TestCase):
    def test_164_triples_symmetry_monotonicity_and_boundary_exactness(self) -> None:
        expected_triples = {
            (n0, n1, n2)
            for n0 in range(9)
            for n1 in range(9 - n0)
            for n2 in range(9 - n0 - n1)
            if 1 <= n0 + n1 + n2 <= 8
        }
        self.assertEqual(len(expected_triples), 164)
        self.assertEqual(set(bare_table.IMPOSSIBLE_ENVELOPES.keys()), expected_triples)

        # 抽样用 CP-SAT pack_rigid_2d 实算复核 Pareto 不可行上界紧度（放大 1 格即转为可行）
        samples = [
            (1, 0, 0),
            (0, 1, 0),
            (0, 0, 1),
            (2, 0, 0),
            (0, 0, 2),
            (3, 0, 0),
            (1, 1, 1),
            (4, 1, 1),
            (2, 2, 2),
        ]
        for inv in samples:
            bounds = bare_table.bare_impossible_bounds(inv)
            self.assertTrue(bounds)
            # 对称性：(w, h) 不可行当且仅当 (h, w) 不可行
            bound_set = set(bounds)
            for bw, bh in bounds:
                self.assertIn((bh, bw), bound_set)
                if bw > 0 and bh > 0:
                    self.assertEqual(
                        bare_table.pack_rigid_2d(bw, bh, inv),
                        "INFEASIBLE",
                        f"{inv} 在 {bw}x{bh} 应不可装箱",
                    )
                if bw + 1 <= 70 and bh >= 1:
                    if not any(bw + 1 <= mw and bh <= mh for mw, mh in bounds):
                        self.assertEqual(
                            bare_table.pack_rigid_2d(bw + 1, bh, inv),
                            "FEASIBLE",
                            f"{inv} 在 {bw+1}x{bh} 应可装箱",
                        )

    def test_zero_false_positives_on_unlocked_true_rule_contracts(self) -> None:
        base = {
            "根框": [70, 70],
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [],
            "供电": spec.default_power_spec(),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        # 1) 3x3 制造机摆进 3x3 紧框（双侧顶线，旧 edge_enum margin=1 误杀重灾区）
        q_3x3 = dict(base, 框=[10, 10, 3, 3], 规格={"碎源矿": 1})
        self.assertFalse(bare_table.is_bare_impossible(q_3x3))
        self.assertTrue(
            bare_table.is_bare_impossible(dict(q_3x3, 框=[10, 10, 3, 2]))
        )

        # 2) 5x5 种植机进 5x5 紧框；6x4 研磨机进 6x4 与 4x6 旋转紧框
        self.assertFalse(
            bare_table.is_bare_impossible(
                dict(base, 框=[0, 0, 5, 5], 规格={"砂叶整圈种植": 1})
            )
        )
        self.assertTrue(
            bare_table.is_bare_impossible(
                dict(base, 框=[0, 0, 5, 4], 规格={"砂叶整圈种植": 1})
            )
        )
        self.assertFalse(
            bare_table.is_bare_impossible(
                dict(base, 框=[0, 0, 6, 4], 规格={"研致密源石": 1})
            )
        )
        self.assertFalse(
            bare_table.is_bare_impossible(
                dict(base, 框=[0, 0, 4, 6], 规格={"研致密源石": 1})
            )
        )
        self.assertTrue(
            bare_table.is_bare_impossible(
                dict(base, 框=[0, 0, 5, 5], 规格={"研致密源石": 1})
            )
        )

        # 3) w=1 左墙口直出窄条（0 机器，旧 wall_landings 误杀）
        q_w1 = dict(
            base,
            框=[0, 0, 1, 6],
            规格={},
            墙口=[{"边": "左", "起": 0, "矿": "源矿"}],
        )
        self.assertFalse(bare_table.is_bare_impossible(q_w1))

        # 4) 3x3 专用协议储存箱计入刚体第 0 维：1 台 3x3 机 + 1 座 3x3 箱放不进 3x5，放得进 3x6
        box = {"品": "高容谷地电池", "带": [("高容谷地电池", 4)] * 3}
        q_box_tight = dict(
            base, 框=[0, 0, 3, 5], 规格={"碎源矿": 1}, 成品箱=[box]
        )
        q_box_ok = dict(
            base, 框=[0, 0, 3, 6], 规格={"碎源矿": 1}, 成品箱=[box]
        )
        self.assertEqual(bare_table.rigid_counts(q_box_ok), (2, 0, 0))
        self.assertTrue(bare_table.is_bare_impossible(q_box_tight))
        self.assertFalse(bare_table.is_bare_impossible(q_box_ok))

        # 5) >8 台刚体回退 pack_rigid_2d：9 台 3x3 装得进 9x9，装不进 9x8
        q_nine_ok = dict(base, 框=[0, 0, 9, 9], 规格={"碎源矿": 9})
        q_nine_bad = dict(base, 框=[0, 0, 9, 8], 规格={"碎源矿": 9})
        self.assertFalse(bare_table.is_bare_impossible(q_nine_ok))
        self.assertTrue(bare_table.is_bare_impossible(q_nine_bad))

        # 6) span==6 / span==7 区间完美着色与对偶列权零误杀紧界 + L1+ 算术与 CP-SAT 筛
        self.assertTrue(bare_table.is_bare_impossible((3, 0, 1), 6, 9))
        self.assertFalse(bare_table.is_bare_impossible((1, 0, 1), 6, 7))
        self.assertTrue(bare_table.is_bare_impossible((2, 0, 1), 7, 5))
        self.assertFalse(bare_table.is_bare_impossible((2, 0, 1), 7, 6))

        # w=1 左墙直出条与 h=1 底墙直出条在 direct_mode in ('both','out_only') 下 0 误杀
        q_w1_pin = dict(
            q_w1,
            框=[0, 15, 1, 3],
            墙口=[{"边": "左", "起": 15, "矿": "源矿"}],
            过界带=[{"id": 0, "边": "右", "向": "出", "货": "源矿", "速": 20, "段": [15, 17], "格": None}],
        )
        self.assertEqual(bare_table.check_arith_l1_plus_infeasible(q_w1_pin)[0], False)
        self.assertEqual(bare_table.solve_l1_plus_cpsat(q_w1_pin, budget_s=0.2)[0], "FEASIBLE")

        # 贴左墙扣 1 格后净宽 3 塞不进 6x4
        q_wall_6x4_bad = dict(
            base,
            框=[0, 0, 4, 6],
            规格={"研致密源石": 1},
            墙口=[{"边": "左", "起": 0, "矿": "源矿"}, {"边": "左", "起": 3, "矿": "源矿"}],
        )
        self.assertTrue(bare_table.check_arith_l1_plus_infeasible(q_wall_6x4_bad)[0])
        self.assertEqual(bare_table.solve_l1_plus_cpsat(q_wall_6x4_bad, budget_s=0.2)[0], "INFEASIBLE")


class TestTilingClassificationSliderAndMerge(unittest.TestCase):
    def test_classify_tiling_all_five_categories(self) -> None:
        self.assertEqual(
            upper.classify_tiling([0, 0, 10, 10], [[0, 0, 10, 10]]), "单块"
        )
        self.assertEqual(
            upper.classify_tiling(
                [0, 0, 10, 10], [[0, 0, 4, 10], [4, 0, 3, 10], [7, 0, 3, 10]]
            ),
            "直条",
        )
        self.assertEqual(
            upper.classify_tiling(
                [0, 0, 10, 10],
                [[0, 0, 4, 5], [4, 0, 6, 5], [0, 5, 4, 5], [4, 5, 6, 5]],
            ),
            "通切网格",
        )
        self.assertEqual(
            upper.classify_tiling(
                [0, 0, 10, 10],
                [[0, 0, 4, 10], [4, 0, 6, 5], [4, 5, 6, 5]],
            ),
            "错缝",
        )
        # 经典 5 块风车核（无任何贯通刀）
        pinwheel = [
            [0, 0, 6, 4],
            [6, 0, 4, 6],
            [4, 4, 2, 2],
            [0, 4, 4, 6],
            [4, 6, 6, 4],
        ]
        self.assertEqual(upper.classify_tiling([0, 0, 10, 10], pinwheel), "风车")

    def test_zero_magic_optional_slots_wall_quota_and_no_slider_schedule(self) -> None:
        self.assertFalse(hasattr(upper, "slider_schedule"))
        self.assertFalse(hasattr(upper, "_IncumbentPolishCallback"))
        upper.clear_warm_cut_cache()

        # 默认 m=8 内生可选槽位：18 台自动选 2..8 个非空激活块且单块 <= C_LEAF_MAX (16)，0 空走廊废块
        q18 = spec.make_problem("18")
        plan18 = upper.propose_partition(q18, budget_s=2.5, workers=2)
        self.assertEqual(plan18.status, "FEASIBLE")
        self.assertTrue(2 <= len(plan18.blocks) <= 8)
        self.assertEqual(plan18.m, len(plan18.blocks))
        for b in plan18.blocks:
            n_m = sum(b["规格"].values())
            self.assertTrue(1 <= n_m <= spec.C_LEAF_MAX)
            spec.validate_subblock_contract(b)

        # 带块级墙口配额的父块二次切分：配额在子块间无损守恒流转，绝不提前锁死单口矿种
        q_wall_parent = {
            "根框": [70, 70],
            "框": [0, 0, 14, 12],
            "规格": {"炼蓝铁块": 2, "碎源矿": 2},
            "成品箱": [],
            "墙口": [
                {"边": "左", "起": 0},
                {"边": "左", "起": 3},
                {"边": "左", "起": 6},
                {"边": "左", "起": 9},
            ],
            "墙口配额": {"蓝铁矿": 2, "源矿": 2},
            "空地": [],
            "过界带": [
                {"id": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 11], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 11], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "源石粉末", "速": 20, "段": [0, 11], "格": None},
                {"id": 3, "边": "右", "向": "出", "货": "源石粉末", "速": 20, "段": [0, 11], "格": None},
            ],
            "供电": spec.default_power_spec(),
            "边界规则": spec.default_boundary_rules(),
        }
        plan_wq = upper.propose_partition(q_wall_parent, m=4, max_machines=2, budget_s=2.5, workers=2)
        self.assertEqual(plan_wq.status, "FEASIBLE")
        tot_ir = tot_sr = 0
        for b in plan_wq.blocks:
            spec.validate_subblock_contract(b)
            if b["墙口"]:
                qt = spec.extract_wall_ore_quota(b)
                self.assertIsNotNone(qt)
                assert qt is not None
                tot_ir += qt["蓝铁矿"]
                tot_sr += qt["源矿"]
        self.assertEqual((tot_ir, tot_sr), (2, 2))

    def test_merge_adjacent_pair_and_local_repartition(self) -> None:
        q24 = spec.make_problem("24")
        plan = upper.propose_partition(q24, m=3, max_machines=10, budget_s=3.0, workers=2)
        self.assertEqual(plan.status, "FEASIBLE")

        merged_pair = None
        pair_indices = None
        for i in range(len(plan.blocks)):
            for j in range(i + 1, len(plan.blocks)):
                cand = upper.merge_adjacent_pair(plan.blocks, i, j, plan.parent_q)
                if cand is not None:
                    merged_pair = cand
                    pair_indices = (i, j)
                    break
            if merged_pair is not None:
                break

        self.assertIsNotNone(merged_pair)
        assert merged_pair is not None and pair_indices is not None
        spec.validate_subblock_contract(merged_pair)

        qa, qb = plan.blocks[pair_indices[0]], plan.blocks[pair_indices[1]]
        shared_ids = {p["id"] for p in qa["过界带"]} & {p["id"] for p in qb["过界带"]}
        merged_ids = {p["id"] for p in merged_pair["过界带"]}
        self.assertTrue(merged_ids.isdisjoint(shared_ids))

        # 对二合一局部父块再次自由重分
        sub_plan = upper.propose_partition(
            merged_pair, m=2, max_machines=12, budget_s=2.5, workers=2
        )
        self.assertEqual(sub_plan.status, "FEASIBLE")
        for sb in sub_plan.blocks:
            spec.validate_subblock_contract(sb)


class TestUnlockedHandcuffsAndCorridors(unittest.TestCase):
    def test_zero_pole_and_belt_area_tax_in_6x3_shared_vs_self_contained(self) -> None:
        """direct_mode='both' + 共享供电下 6x3 恰装两台 3x3（0 桩税、0 进带税）；自供电无固定桩则严格证死。"""
        q_6x3_shared = {
            "根框": [70, 70],
            "框": [10, 10, 6, 3],
            "规格": {"炼蓝铁块": 1, "碎蓝铁块": 1},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 12], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [10, 12], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        spec.validate_subblock_contract(q_6x3_shared)
        # 原例的内部交接两端都是机身，框内连一格带都放不下。
        between = upper.propose_partition(
            q_6x3_shared, m=2, max_machines=1, budget_s=2.0, workers=2
        )
        self.assertEqual(between.status, "INFEASIBLE")
        # 改用两台各自向外接带的炉，才能单独检查零桩占格。
        from 重写.tests.test_replay import block
        q_6x3_shared = block(6, 3, {"炼蓝铁块":2},
                             [("上","进","蓝铁矿",20), ("下","出","蓝铁块",20)]*2)
        plan_ok = upper.propose_partition(
            q_6x3_shared, m=2, max_machines=1, budget_s=2.0, workers=2
        )
        self.assertEqual(plan_ok.status, "FEASIBLE")
        self.assertEqual([b["框"] for b in plan_ok.blocks], [[10, 10, 3, 3], [13, 10, 3, 3]])
        for b in plan_ok.blocks:
            spec.validate_subblock_contract(b)

        # 自供电模式下每块非空刚体至少占 4 格供电桩，3x3+4=13 > 9 严格无解
        part_self = upper.FreeRectPartitioner(
            q_6x3_shared,
            m=2,
            power_policy=spec.PowerPolicy.SELF_CONTAINED,
            proof_mode=True,
        )
        plan_infeas = part_self.solve(budget_s=2.0, workers=2)
        self.assertEqual(plan_infeas.status, "INFEASIBLE")
        self.assertTrue(plan_infeas.proven_infeasible)

    def test_1xL_single_cell_single_belt_corridor_unlocked(self) -> None:
        """7x3 画布切 m=3, max_machines=1：必须自然产出一块 w=1 的 1x3 单带纯过道块（0 机器，2 个过界口）。"""
        q_7x3 = {
            "根框": [70, 70],
            "框": [10, 10, 7, 3],
            "规格": {"炼蓝铁块": 1, "碎蓝铁块": 1},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 12], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [10, 12], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        # 默认 PARALLEL_POOL_JOIN + 可选槽位自动消去 0 机器纯走线走廊废块（直切 2 块）
        plan_clean = upper.propose_partition(
            q_7x3, m=3, max_machines=1, budget_s=2.5, workers=2
        )
        self.assertEqual(plan_clean.status, "FEASIBLE")
        self.assertEqual(len(plan_clean.blocks), 2)
        self.assertTrue(all(bool(b["规格"]) for b in plan_clean.blocks))

        # 显式开启 CORRIDOR_BUFFER + 固定 3 槽时仍完备支持 1x3 单格单带缓冲走廊
        plan = upper.propose_partition(
            q_7x3,
            m=3,
            optional_slots=False,
            max_machines=1,
            interface_policy=spec.InterfacePolicy.CORRIDOR_BUFFER,
            budget_s=2.5,
            workers=2,
        )
        self.assertEqual(plan.status, "FEASIBLE")
        corridors = [b for b in plan.blocks if not b["规格"]]
        self.assertEqual(len(corridors), 1)
        self.assertEqual(corridors[0]["框"][2], 1)
        self.assertEqual(corridors[0]["框"][3], 3)
        self.assertEqual(len(corridors[0]["过界带"]), 2)
        for b in plan.blocks:
            spec.validate_subblock_contract(b)



    def test_1x1_splitter_and_merger_completeness_and_1cell_area(self) -> None:
        """无半圈种植时块内 1x1 分流器 (20->10+10) 与汇流器 (10+10->20) 完备支持，且精确计入 1 格占格。"""
        q_split_merge = {
            "根框": [70, 70],
            "框": [10, 10, 8, 4],
            "规格": {"砂叶半载粉碎": 2},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "左", "向": "进", "货": "砂叶", "速": 20, "段": [10, 13], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "砂叶粉末", "速": 20, "段": [10, 13], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "砂叶粉末", "速": 20, "段": [10, 13], "格": None},
                {"id": 3, "边": "右", "向": "出", "货": "砂叶粉末", "速": 20, "段": [10, 13], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        spec.validate_subblock_contract(q_split_merge)
        plan = upper.propose_partition(
            q_split_merge, m=2, max_machines=1, budget_s=2.5, workers=2
        )
        # 8×4 时靠右的 3×3 旁只剩一行，左机的 30 速粉末需要两行。
        self.assertEqual(plan.status, "INFEASIBLE")
        q_taller = dict(q_split_merge, 框=[10,10,8,5],
                        过界带=[dict(pin, 段=[10,14]) for pin in q_split_merge["过界带"]])
        plan = upper.propose_partition(q_taller, m=2, max_machines=1, budget_s=2.5, workers=2)
        self.assertEqual(plan.status, "FEASIBLE")
        for b in plan.blocks:
            spec.validate_subblock_contract(b)

        # half_leaf_three_way=True 时 3x3 块可零分流器三口直出 [10,10,10]；
        # half_leaf_three_way=False 时需 1x1 分流器 (+1 格)，故 6x3 (两块 3x3) 无解、7x3 (4x3+3x3) 可解！
        def make_three_way_box(w: int, three_way: bool) -> dict:
            fp = spec.FacilityPolicy(half_leaf_three_way=three_way)
            return {
                "根框": [70, 70],
                "框": [10, 10, w, 3],
                "规格": {"砂叶半载粉碎": 1, "炼蓝铁块": 1},
                "成品箱": [],
                "墙口": [],
                "空地": [],
                "过界带": [
                    {"id": 0, "边": "下", "向": "进", "货": "砂叶", "速": 10, "段": [10, 10 + w - 1], "格": None},
                    {"id": 1, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 10 + w - 1], "格": None},
                    {"id": 2, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 10 + w - 1], "格": None},
                    {"id": 3, "边": "上", "向": "出", "货": "砂叶粉末", "速": 10, "段": [10, 10 + w - 1], "格": None},
                    {"id": 4, "边": "上", "向": "出", "货": "砂叶粉末", "速": 10, "段": [10, 10 + w - 1], "格": None},
                    {"id": 5, "边": "上", "向": "出", "货": "砂叶粉末", "速": 10, "段": [10, 10 + w - 1], "格": None},
                ],
                "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
                "边界规则": spec.default_boundary_rules(fp, direct_mode="both"),
            }

        p_true_6x3 = upper.propose_partition(
            make_three_way_box(6, True), m=2, max_machines=1, budget_s=2.0, workers=2
        )
        self.assertEqual(p_true_6x3.status, "FEASIBLE")

        fp_false = spec.FacilityPolicy(half_leaf_three_way=False)
        p_false_6x3 = upper.FreeRectPartitioner(
            make_three_way_box(6, False),
            m=2,
            max_machines=1,
            facility_policy=fp_false,
            proof_mode=True,
        ).solve(budget_s=2.0, workers=2)
        # proof_mode 下 cap 放开到 2 时仍可把 1 台放 3x3、另 1 台+分流器放 3x3? 不：2 台放一块需 18 格，分两块则含粉碎机的块至少需 9+1=10 格，另一块至少 9 格，总面积至少 19 > 18！
        self.assertEqual(p_false_6x3.status, "INFEASIBLE")
        self.assertTrue(p_false_6x3.proven_infeasible)

        p_false_7x3 = upper.propose_partition(
            make_three_way_box(7, False),
            m=2,
            max_machines=1,
            facility_policy=fp_false,
            budget_s=2.0,
            workers=2,
        )
        self.assertEqual(p_false_7x3.status, "FEASIBLE")



    def test_boundary_1x1_splitter_and_1xL_dual_axis_bridge_not_falsely_killed(self) -> None:
        """回归验证 #29：out_only / none 下边界 1x1 分流器块与 1xL 双轴桥走廊块绝不被 proof_mode=True 误杀。"""
        # 1) 2x1 父块唯一定位切成 [10,10,1,1] (1x1 边界分流器：左进20、上出10、右出10) + [11,10,1,1] (1x1 传送带)
        for dmode in ("out_only", "none"):
            for allow_br in (False, True):
                q_2x1_splitter = {
                    "根框": [70, 70],
                    "框": [10, 10, 2, 1],
                    "规格": {},
                    "成品箱": [],
                    "墙口": [],
                    "空地": [],
                    "过界带": [
                        {"id": 0, "边": "左", "向": "进", "货": "砂叶", "速": 20, "段": [10, 10], "格": 10},
                        {"id": 1, "边": "上", "向": "出", "货": "砂叶", "速": 10, "段": [10, 10], "格": 10},
                        {"id": 2, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [10, 10], "格": 10},
                    ],
                    "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
                    "边界规则": spec.default_boundary_rules(
                        direct_mode=dmode, allow_boundary_bridge=allow_br
                    ),
                }
                proof_plan = upper.FreeRectPartitioner(
                    q_2x1_splitter, m=2, proof_mode=True
                ).solve(budget_s=2.0, workers=2)
                self.assertEqual(
                    proof_plan.status,
                    "FEASIBLE",
                    f"1x1 边界分流器在 direct_mode={dmode}, bridge={allow_br} 被误杀",
                )
                self.assertFalse(proof_plan.proven_infeasible)
                self.assertEqual(
                    [b["框"] for b in proof_plan.blocks],
                    [[10, 10, 1, 1], [11, 10, 1, 1]],
                )

                prop_plan = upper.propose_partition(
                    q_2x1_splitter, m=2, budget_s=2.0, workers=2
                )
                self.assertEqual(prop_plan.status, "FEASIBLE")

        # 2a) L=1: 2x1 父块唯一定位切成两块 1x1 双轴桥块（每块 1 格承载 2 进 + 2 出）
        # 2b) L=3: 4x3 父块含 1 台 3x3 制造机（禁横切），唯一定位竖切出 [10,10,1,3] (1x3 双轴桥走廊，3 格承载 4 进 + 4 出) + [11,10,3,3]
        for dmode in ("out_only", "none"):
            q_2x1_bridge = {
                "根框": [70, 70],
                "框": [10, 10, 2, 1],
                "规格": {},
                "成品箱": [],
                "墙口": [],
                "空地": [],
                "过界带": [
                    {"id": 0, "边": "左", "向": "进", "货": "源矿", "速": 20, "段": [10, 10], "格": 10},
                    {"id": 1, "边": "右", "向": "出", "货": "源矿", "速": 20, "段": [10, 10], "格": 10},
                    {"id": 2, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 10], "格": 10},
                    {"id": 3, "边": "下", "向": "出", "货": "蓝铁矿", "速": 20, "段": [10, 10], "格": 10},
                    {"id": 4, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                    {"id": 5, "边": "下", "向": "出", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                ],
                "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
                "边界规则": spec.default_boundary_rules(
                    direct_mode=dmode, allow_boundary_bridge=True
                ),
            }
            proof_1x1 = upper.FreeRectPartitioner(
                q_2x1_bridge, m=2, proof_mode=True
            ).solve(budget_s=2.0, workers=2)
            self.assertEqual(proof_1x1.status, "FEASIBLE")
            self.assertFalse(proof_1x1.proven_infeasible)
            self.assertEqual(
                [b["框"] for b in proof_1x1.blocks],
                [[10, 10, 1, 1], [11, 10, 1, 1]],
            )

            # 对照：禁边界桥时 1x1 无汇流器块无法承接 2 个进口，必须严格证死
            proof_1x1_nobr = upper.FreeRectPartitioner(
                dict(
                    q_2x1_bridge,
                    边界规则=spec.default_boundary_rules(
                        direct_mode=dmode, allow_boundary_bridge=False
                    ),
                ),
                m=2,
                proof_mode=True,
            ).solve(budget_s=2.0, workers=2)
            self.assertEqual(proof_1x1_nobr.status, "INFEASIBLE")
            self.assertTrue(proof_1x1_nobr.proven_infeasible)

        # 两个 1×3 走廊各有三横一纵，检验边界桥。两侧都能实际留出三格运输区。
        for dmode in ("out_only", "none"):
            from 重写.tests.test_replay import block
            pins = []
            for y in (10, 11, 12):
                pins.extend([("左", "进", "源矿", 20, y), ("右", "出", "源矿", 20, y)])
            for x in (10, 11):
                pins.extend([("上", "进", "蓝铁矿", 20, x), ("下", "出", "蓝铁矿", 20, x)])
            corridors = block(2, 3, {}, pins)
            for bridge in (True, False):
                corridors["边界规则"].update(direct_mode=dmode, allow_boundary_bridge=bridge)
                p = upper.FreeRectPartitioner(corridors, m=2, proof_mode=True)
                p.model.add(p.widths[0] == 1)
                p.model.add(p.heights[0] == 3)
                r = p.solve(budget_s=2, workers=2)
                if bridge:
                    self.assertEqual(r.status, "FEASIBLE")
                    self.assertEqual([b["框"] for b in r.blocks], [[10,10,1,3],[11,10,1,3]])
                    self.assertEqual([len(b["过界带"]) for b in r.blocks], [8,8])
                else:
                    self.assertEqual(r.status, "INFEASIBLE")

            # 原 5×3 案例左侧桥本身可行，但两条源矿都需横穿整个父框。
            # 机身 9 格加横穿 10 格超过 15 格，允许双轴桥也消不掉这个矛盾。
            q_5x3_L3 = {
                "根框": [70, 70],
                "框": [10, 10, 5, 3],
                "规格": {"炼蓝铁块": 1},
                "成品箱": [],
                "墙口": [],
                "空地": [],
                "过界带": [
                    {"id": r, "边": "左", "向": "进", "货": "源矿", "速": 20, "段": [10 + r, 10 + r], "格": 10 + r}
                    for r in range(2)
                ]
                + [
                    {"id": 2, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [12, 12], "格": 12},
                    {"id": 3, "边": "右", "向": "出", "货": "源矿", "速": 20, "段": [10, 12], "格": None},
                    {"id": 4, "边": "右", "向": "出", "货": "源矿", "速": 20, "段": [10, 12], "格": None},
                    {"id": 5, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 12], "格": None},
                    {"id": 6, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 10], "格": 10},
                    {"id": 7, "边": "下", "向": "出", "货": "蓝铁矿", "速": 20, "段": [10, 10], "格": 10},
                ],
                "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
                "边界规则": spec.default_boundary_rules(
                    direct_mode=dmode, allow_boundary_bridge=True
                ),
            }
            proof_L3 = upper.FreeRectPartitioner(
                q_5x3_L3, m=2, proof_mode=True
            ).solve(budget_s=2.0, workers=2)
            self.assertEqual(proof_L3.status, "INFEASIBLE")
            self.assertTrue(proof_L3.proven_infeasible)

            proof_L3_nobr = upper.FreeRectPartitioner(
                dict(
                    q_5x3_L3,
                    边界规则=spec.default_boundary_rules(
                        direct_mode=dmode, allow_boundary_bridge=False
                    ),
                ),
                m=2,
                proof_mode=True,
            ).solve(budget_s=2.0, workers=2)
            self.assertEqual(proof_L3_nobr.status, "INFEASIBLE")
            self.assertTrue(proof_L3_nobr.proven_infeasible)


class TestIsomorphicPartitionerAndRoot219Policies(unittest.TestCase):
    def setUp(self) -> None:
        upper.clear_warm_cut_cache()

    def test_benchmarks_18_24_44_and_flow_delivery(self) -> None:
        for case, m_val, cap_val in (("18", 3, 8), ("24", 4, 8), ("44", 5, 12)):
            q = spec.make_problem(case)
            plan = upper.propose_partition(
                q, m=m_val, max_machines=cap_val, budget_s=3.5, workers=2
            )
            self.assertEqual(plan.status, "FEASIBLE")
            self.assertTrue(2 <= len(plan.blocks) <= m_val)
            self.assertEqual(plan.m, len(plan.blocks))
            self.assertEqual(
                sum(b["框"][2] * b["框"][3] for b in plan.blocks),
                q["框"][2] * q["框"][3],
            )
            _check_flow_delivery(self, plan)
            for b in plan.blocks:
                self.assertLessEqual(sum(b["规格"].values()), cap_val)
                spec.validate_subblock_contract(b)

    def test_219_root_joint_decisions_policies_and_cross_seam_empty_rect(self) -> None:
        q219 = spec.make_problem("219")
        # 1) 默认 FREE_0_TO_6 + FREE_47_GAP_FREE_ORE 在 m=8, cap=36 下快速收敛
        plan8 = upper.propose_partition(
            q219, m=8, max_machines=36, budget_s=4.5, workers=2
        )
        self.assertEqual(plan8.status, "FEASIBLE")
        self.assertTrue(2 <= len(plan8.blocks) <= 8)
        _check_flow_delivery(self, plan8)
        spec.validate_subblock_contract(plan8.parent_q)
        self.assertIsNotNone(plan8.empty_rect)
        for b in plan8.blocks:
            self.assertLessEqual(sum(b["规格"].values()), 36)
            if b["墙口"]:
                self.assertIsNotNone(spec.extract_wall_ore_quota(b))
            spec.validate_subblock_contract(b)

        # 2) CORE_DIRECT_0 (0 箱) 与 TWO_BOXES + allow_product_merge=True (2 箱)
        fp_zero = spec.FacilityPolicy(storage_policy="CORE_DIRECT_0")
        plan_zero = upper.propose_partition(
            spec.make_problem("219", facility_policy=fp_zero),
            m=6,
            max_machines=48,
            facility_policy=fp_zero,
            budget_s=4.0,
            workers=2,
        )
        self.assertEqual(plan_zero.status, "FEASIBLE")
        self.assertEqual(len(plan_zero.parent_q["成品箱"]), 0)

        fp_merge = spec.FacilityPolicy(
            storage_policy="TWO_BOXES", allow_product_merge=True
        )
        plan_merge = upper.propose_partition(
            spec.make_problem("219", facility_policy=fp_merge),
            m=6,
            max_machines=48,
            facility_policy=fp_merge,
            budget_s=4.0,
            workers=2,
        )
        self.assertEqual(plan_merge.status, "FEASIBLE")
        self.assertEqual(len(plan_merge.parent_q["成品箱"]), 2)

        # 3) 跨分界线大空矩形 [22, 22, 28, 30] 截交到 >=2 个子块
        plan_er = upper.propose_partition(
            q219,
            m=6,
            max_machines=55,
            target_empty_rect=[22, 22, 28, 30],
            budget_s=4.0,
            workers=2,
        )
        self.assertEqual(plan_er.status, "FEASIBLE")
        clipped_pieces = [r for b in plan_er.blocks for r in b["空地"]]
        self.assertGreaterEqual(len(clipped_pieces), 2)
        self.assertEqual(sum(r[2] * r[3] for r in clipped_pieces), 28 * 30)
        for b in plan_er.blocks:
            spec.validate_subblock_contract(b)

    def test_single_ore_core_child_subblock_repartition_no_key_error(self) -> None:
        """回归验证 #42：含核子块仅输出单一矿种（无源矿或无蓝铁矿）在子层二次切分时绝不抛 KeyError。"""
        # 1) 核心仅出 6 路蓝铁矿（全块无任何源矿流，('源矿', 20) 不在 self.tags 中）
        sub_iron_only = {
            "根框": [70, 70],
            "框": [10, 10, 24, 18],
            "规格": {"炼蓝铁块": 6},
            "成品箱": [],
            "墙口": [],
            "核心": {
                "左上": [14, 14],
                "取货轴": "上下",
                "出矿": [{"矿": "蓝铁矿", "数": 6}],
                "收货": [{"货": "高容谷地电池", "速": 4, "数": 2}],
            },
            "空地": [],
            "过界带": [
                {"id": i, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 25], "格": None}
                for i in range(6)
            ]
            + [
                {"id": 6 + i, "边": "下", "向": "进", "货": "高容谷地电池", "速": 4, "段": [10, 33], "格": None}
                for i in range(2)
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        spec.validate_subblock_contract(sub_iron_only)
        plan_iron = upper.propose_partition(
            sub_iron_only, m=2, max_machines=6, budget_s=2.5, workers=2
        )
        self.assertEqual(plan_iron.status, "FEASIBLE")
        for b in plan_iron.blocks:
            spec.validate_subblock_contract(b)

        proof_iron = upper.FreeRectPartitioner(
            sub_iron_only, m=2, proof_mode=True
        ).solve(budget_s=2.0, workers=2)
        self.assertEqual(proof_iron.status, "FEASIBLE")

        # 2) 对称：核心仅出 6 路源矿（全块无任何蓝铁矿流，('蓝铁矿', 20) 不在 self.tags 中）
        sub_src_only = {
            "根框": [70, 70],
            "框": [10, 10, 24, 18],
            "规格": {"碎源矿": 6},
            "成品箱": [],
            "墙口": [],
            "核心": {
                "左上": [14, 14],
                "取货轴": "左右",
                "出矿": [{"矿": "源矿", "数": 6}],
                "收货": [],
            },
            "空地": [],
            "过界带": [
                {"id": i, "边": "右", "向": "出", "货": "源石粉末", "速": 20, "段": [10, 25], "格": None}
                for i in range(6)
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        spec.validate_subblock_contract(sub_src_only)
        plan_src = upper.propose_partition(
            sub_src_only, m=2, max_machines=6, budget_s=2.5, workers=2
        )
        self.assertEqual(plan_src.status, "FEASIBLE")
        for b in plan_src.blocks:
            spec.validate_subblock_contract(b)

    def test_lexicographic_bound_pruning_and_optimize_empty_rect(self) -> None:
        q219 = spec.make_problem("219")
        # 保留一块 21×52 的空地不排除图中同时存在更好的空地。
        part = upper.FreeRectPartitioner(
            q219,
            m=4,
            max_machines=80,
            target_empty_rect=[21, 52],
            best_lower_bound=(1092, 21),
        )
        self.assertFalse(part.pruned_by_bound)
        pruned = upper.propose_partition(
            q219,
            m=4,
            max_machines=80,
            target_empty_rect=[21, 52],
            best_lower_bound=spec.empty_score_upper_bound(q219),
            budget_s=1.0,
            workers=2,
        )
        self.assertEqual(pruned.status, "INFEASIBLE")
        self.assertFalse(pruned.proven_infeasible)
        self.assertTrue(pruned.stats.get("pruned_by_bound"))

        # 28x39 (1092, 28) > (1092, 21) -> 严禁被面积误剪！
        part_keep = upper.FreeRectPartitioner(
            q219,
            m=4,
            max_machines=80,
            target_empty_rect=[28, 39],
            best_lower_bound=(1092, 21),
        )
        self.assertFalse(part_keep.pruned_by_bound)

        # optimize_empty_rect=True 搜索字典序严格优于 best_lower_bound 的大空地
        opt_plan = upper.propose_partition(
            q219,
            m=4,
            max_machines=80,
            optimize_empty_rect=True,
            best_lower_bound=(600, 20),
            budget_s=2.5,
            workers=2,
        )
        self.assertEqual(opt_plan.status, "FEASIBLE")
        self.assertGreater(opt_plan.score, (600, 20))


class TestLazyCutSeparationAndCompleteness(unittest.TestCase):
    def setUp(self) -> None:
        upper.clear_warm_cut_cache()

    def test_lazy_l1_and_exact_relaxed_cut_separation_with_assumption_guard(self) -> None:
        lib = cuts.CutLibrary()
        q18 = spec.make_problem("18")
        p0 = upper.propose_partition(
            q18, m=3, max_machines=8, cut_library=lib, budget_s=2.5, workers=2
        )
        self.assertEqual(p0.status, "FEASIBLE")
        victim = next(b for b in p0.blocks if b["规格"])
        vx, vy, vw, vh = victim["框"]

        # 1) 发布一条针对 victim 几何+刚体数的 L1 割（连同对角转置变体）
        l1_rule = {
            "kind": "L1",
            "static_only": True,
            "w": vw,
            "h": vh,
            "fixture": cuts.extract_fixture(victim, geometry_only=True),
            "shapes": cuts.rigid_shape_counts(victim),
        }
        lib.publish(
            l1_rule,
            {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "unit_test_L1"},
        )
        self.assertTrue(lib.find_violations(p0.blocks))

        p1 = upper.propose_partition(
            q18, m=3, max_machines=8, cut_library=lib, budget_s=2.5, workers=2
        )
        self.assertEqual(p1.status, "FEASIBLE")
        self.assertEqual(lib.find_violations(p1.blocks), [])

        # 2) 发布一条仅在 power_scope="self_contained" 下成立的 exact_relaxed 割：
        #    在共享供电 q18 下 assumptions_imply_query 为 False，绝不误杀 p1！
        victim2 = next(b for b in p1.blocks if b["规格"])
        er_self_only = {
            "kind": "exact_relaxed",
            "static_only": True,
            "w": victim2["框"][2],
            "h": victim2["框"][3],
            "fixture": cuts.extract_fixture(victim2, geometry_only=False),
            "specs": dict(victim2["规格"]),
            "boxes": cuts.normalize_boxes(victim2),
            "face": cuts.extract_face(victim2),
            "pinned_segments": None,
            "power_scope": "self_contained",
            "direct_mode": "both",
            "allow_boundary_bridge": True,
            "allow_product_merge": True,
            "half_leaf_three_way": True,
        }
        lib.publish(
            er_self_only,
            {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "unit_test_ER"},
        )
        self.assertEqual(lib.find_violations(p1.blocks), [])

        # 而在 power_scope="any_power" 下该 exact_relaxed 割生效，惰性分离自动避开！
        er_any_power = dict(er_self_only, power_scope="relaxed_ignore")
        lib.publish(
            er_any_power,
            {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "unit_test_ER_any"},
        )
        self.assertTrue(lib.find_violations(p1.blocks))
        p2 = upper.propose_partition(
            q18, m=3, max_machines=8, cut_library=lib, budget_s=2.5, workers=2
        )
        self.assertEqual(p2.status, "FEASIBLE")
        self.assertEqual(lib.find_violations(p2.blocks), [])

    def test_monotone_3tuple_wall_cuts_and_fixed_ore_guard(self) -> None:
        """验证左下角 3 元组单调墙口割（anchor='下'/'左下' + wall_ore_quota）与 fixed_wall_ores 防误杀守卫。"""
        q_bl = {
            "根框": [70, 70],
            "框": [0, 58, 16, 12],
            "规格": {"炼蓝铁块": 1, "碎源矿": 1},
            "成品箱": [],
            "墙口": [
                {"边": "左", "起": 63, "矿": "蓝铁矿"},
                {"边": "下", "起": 3, "矿": "源矿"},
            ],
            "墙口配额": {"蓝铁矿": 1, "源矿": 1},
            "空地": [],
            "过界带": [
                {"id": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [58, 69], "格": None},
                {"id": 1, "边": "上", "向": "出", "货": "源石粉末", "速": 20, "段": [0, 15], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(
                spec.FacilityPolicy(wall_policy=spec.WallPolicy.FREE_47_GAP_FREE_ORE.value),
                direct_mode="both",
            ),
        }
        spec.validate_subblock_contract(q_bl)

        # 1) fixed_wall_ores=True 的割在自由矿种（fixed_wall_ores=False）分区器上必须返回 0（严禁跨墙策误杀）
        part_free = upper.FreeRectPartitioner(
            q_bl,
            m=2,
            max_machines=1,
            facility_policy=spec.FacilityPolicy(wall_policy=spec.WallPolicy.FREE_47_GAP_FREE_ORE.value),
        )
        rule_fixed_only = {
            "kind": "exact_relaxed",
            "static_only": True,
            "w": 10,
            "h": 12,
            "fixture": {
                "core": None,
                "walls": [["左", 6, "左下"], ["下", 3, "下"]],
                "wall_ore_quota": {"蓝铁矿": 1, "源矿": 1},
                "fixed_wall_ores": True,
                "reserves": [],
            },
            "specs": {"炼蓝铁块": 1},
            "boxes": [],
            "face": [],
            "pinned_segments": None,
            "power_scope": "relaxed_ignore",
            "direct_mode": "both",
            "allow_boundary_bridge": True,
            "allow_product_merge": True,
            "half_leaf_three_way": True,
        }
        self.assertEqual(part_free.install_cut_variant(rule_fixed_only), 0)

        # 2) fixed_wall_ores=False 的 3 元组左下角 L1 单调宽割（w<=10, h<=12）可精确编译挂载并避开违规子块
        rule_free_3tuple = {
            "kind": "L1",
            "static_only": True,
            "w": 10,
            "h": 12,
            "fixture": {
                "core": None,
                "walls": [["左", 6, "左下"], ["下", 3, "下"]],
                "wall_ore_quota": {"蓝铁矿": 1, "源矿": 1},
                "fixed_wall_ores": False,
                "reserves": [],
            },
            "shapes": [1, 0, 0],
        }
        self.assertGreater(part_free.install_cut_variant(rule_free_3tuple), 0)
        lib = cuts.CutLibrary()
        lib.publish(
            rule_free_3tuple,
            {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "unit_test_3tuple_L1"},
        )
        plan = upper.propose_partition(
            q_bl,
            m=2,
            max_machines=1,
            facility_policy=spec.FacilityPolicy(wall_policy=spec.WallPolicy.FREE_47_GAP_FREE_ORE.value),
            cut_library=lib,
            budget_s=2.5,
            workers=2,
        )
        self.assertEqual(plan.status, "FEASIBLE")
        self.assertEqual(lib.find_violations(plan.blocks), [])
        for b in plan.blocks:
            spec.validate_subblock_contract(b)

    def test_contract_bad_full_assignment_exclusion_never_bans_valid_frame(self) -> None:
        """回归验证 #168-1：同一合法长方形先因超量机器/过界流触发 check_arith_l1_plus_infeasible 排除后，绝不封杀该框的正常台数可行解。"""
        # 12x6 画布含 2 台 6x4 (组装机) + 2 台 3x3：
        # 唯一合法横切是上下两个 12x3？不：6x4 高至少 4，故若横切为 [0,0,12,6] 不可；
        # 考察 12x8 画布唯一横切为 [0,0,12,4] + [0,4,12,4]（上边进 2 条带、下边出 2 条带，每半装 1 台 6x4 + 1 台 3x3）。
        # 若先用假定探针让 slot 0 在框 [0,0,12,4] 塞入 2 台 6x4 + 1 台 3x3（或塞满过界流）触发 contract_bad 排除，
        # exclude_exact_block_assignment 必须绑齐机器 counts 与流，绝不能把框 [0,0,12,4] 本身封死！
        q_box = {
            "根框": [70, 70],
            "框": [10, 10, 12, 8],
            "规格": {"炼蓝铁块": 2},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 21], "格": None},
                {"id": 1, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 21], "格": None},
                {"id": 2, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 21], "格": None},
                {"id": 3, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 21], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        part = upper.FreeRectPartitioner(
            q_box, m=2, optional_slots=False, max_machines=2, proof_mode=True
        )

        # 构造伪造探针读数：slot 0 取合法框 (0, 0, 12, 4)，但塞入 2 台机器且 0 跨缝流（物料/流与过多负载赋值），
        # 调用 exclude_exact_block_assignment(fake_reader, 0) 后，同一框 (0, 0, 12, 4) 配 1 台机器必须仍然 FEASIBLE！
        class _FakeReader:
            def __init__(self, mapping: dict[int, int]) -> None:
                self._m = mapping

            def value(self, expr: object) -> int:
                idx = getattr(expr, "index", None)
                if idx is not None and idx in self._m:
                    return self._m[idx]
                return 0

        fake_map: dict[int, int] = {}
        for var, val in zip(part.rects[0], (0, 0, 12, 4)):
            fake_map[var.index] = val
        for var, val in zip(part.rects[1], (0, 4, 12, 8)):
            fake_map[var.index] = val
        fake_map[part.counts[0]["炼蓝铁块"].index] = 2
        part.exclude_exact_block_assignment(_FakeReader(fake_map), 0)

        # 强制锁死框正是 (0,0,12,4) + (0,4,12,8)，验证该合法框绝未被误封杀！
        for var, val in zip(part.rects[0], (0, 0, 12, 4)):
            part.model.add(var == val)
        for var, val in zip(part.rects[1], (0, 4, 12, 8)):
            part.model.add(var == val)
        part.model.add(part.counts[0]["炼蓝铁块"] == 1)
        part.model.add(part.counts[1]["炼蓝铁块"] == 1)
        plan = part.solve(budget_s=2.0, workers=2)
        self.assertEqual(plan.status, "FEASIBLE")
        self.assertEqual([b["框"] for b in plan.blocks], [[10, 10, 12, 4], [10, 14, 12, 4]])

        # 同时在 case 18 上连续多轮 avoid_plans 切分，绝不因 L1+ 惰性排除提前误判 INFEASIBLE
        q18 = spec.make_problem("18")
        avoid18: list[dict[str, object]] = []
        for r_idx in range(4):
            p18 = upper.propose_partition(
                q18, avoid_plans=avoid18, budget_s=2.5, seed=317 + r_idx, workers=2
            )
            self.assertEqual(p18.status, "FEASIBLE", f"case 18 round {r_idx} falsely killed")
            avoid18.append({"blocks": p18.blocks})

    def test_219_large_budget_watchdog_self_calibration_and_dict_wall_quota(self) -> None:
        """90 秒档及无验证样本时的停机、交接统计、运输占地与字典配额。"""
        q219 = spec.make_problem("219")
        part_def = upper.FreeRectPartitioner(q219, m=8)
        self.assertTrue(part_def.optional_slots)

        plan = upper.propose_partition(
            q219, m=8, budget_s=90.0, est_verify_s=None, seed=519, workers=8
        )
        self.assertEqual(plan.status, "FEASIBLE")
        self.assertLess(
            plan.elapsed_s,
            55.0,
            f"Watchdog failed to self-calibrate; ate {plan.elapsed_s:.2f}s of 90s budget!",
        )
        # 同一张图换分界线会改变交接数。它需要可核对，不能替代空间或时间。
        self.assertEqual(plan.cross_belts, sum(
            f["n"] for f in plan.flows if f["src"] is not None and f["dst"] is not None
        ))
        self.assertEqual(plan.stats["curve"]["cross_belts"], plan.cross_belts)
        self.assertLessEqual(plan.stats["curve"]["t_first_usable_s"], plan.elapsed_s)
        self.assertEqual(sum(sum(b["规格"].values()) for b in plan.blocks), 219)
        self.assertTrue(2 <= len(plan.blocks) <= 8)
        for b in plan.blocks:
            spec.validate_subblock_contract(b)
            self.assertGreaterEqual(spec.compute_true_net_free(b)["net_free"], 0)

        # 未归一化 dict wall_ore_quota + fixed_wall_ores=False 直接传入 install_cut_variant 绝不抛 ValueError
        q_bl = {
            "根框": [70, 70],
            "框": [0, 58, 16, 12],
            "规格": {"炼蓝铁块": 1, "碎源矿": 1},
            "成品箱": [],
            "墙口": [
                {"边": "左", "起": 63, "矿": "蓝铁矿"},
                {"边": "下", "起": 3, "矿": "源矿"},
            ],
            "墙口配额": {"蓝铁矿": 1, "源矿": 1},
            "空地": [],
            "过界带": [
                {"id": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [58, 69], "格": None},
                {"id": 1, "边": "上", "向": "出", "货": "源石粉末", "速": 20, "段": [0, 15], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(
                spec.FacilityPolicy(wall_policy=spec.WallPolicy.FREE_47_GAP_FREE_ORE.value),
                direct_mode="both",
            ),
        }
        part_bl = upper.FreeRectPartitioner(
            q_bl,
            m=2,
            max_machines=1,
            facility_policy=spec.FacilityPolicy(wall_policy=spec.WallPolicy.FREE_47_GAP_FREE_ORE.value),
        )
        raw_dict_quota_rule = {
            "kind": "exact_relaxed",
            "static_only": True,
            "w": 10,
            "h": 12,
            "fixture": {
                "core": None,
                "walls": [["左", 6, "左下"], ["下", 3, "下"]],
                "wall_ore_quota": {"蓝铁矿": 1, "源矿": 1},
                "fixed_wall_ores": False,
                "reserves": [],
            },
            "specs": {"炼蓝铁块": 1},
            "boxes": [],
            "face": [],
            "pinned_segments": None,
            "power_scope": "relaxed_ignore",
            "direct_mode": "both",
            "allow_boundary_bridge": True,
            "allow_product_merge": True,
            "half_leaf_three_way": True,
        }
        self.assertTrue(part_bl.install_cut_variant(raw_dict_quota_rule))

    def test_side_flow_expr_preserves_full_pair_flow_domain_on_face_cut(self) -> None:
        """回归验证 #174：安装含 face != [] 的 exact_relaxed 割时，_side_flow_expr 绝不因 pybind11 domain[-1]==0 将跨缝 pair_flows 锁死为 0。"""
        q_flow = {
            "根框": [70, 70],
            "框": [10, 10, 12, 4],
            "规格": {"炼蓝铁块": 2},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 13], "格": None},
                {"id": 1, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 13], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 13], "格": None},
                {"id": 3, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 13], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        # 挂载一条窄条 (w=3, h=4) 带右出蓝铁矿 face 的 exact_relaxed 割：
        # 正常切分 [10,10,6,4] + [16,10,6,4] 必须跨竖缝从左块向右块传 1 条蓝铁矿 + 1 条蓝铁块！
        er_narrow_face = {
            "kind": "exact_relaxed",
            "static_only": True,
            "w": 3,
            "h": 4,
            "fixture": {"core": None, "walls": [], "wall_ore_quota": None, "fixed_wall_ores": False, "reserves": []},
            "specs": {"炼蓝铁块": 1},
            "boxes": [],
            "face": [
                ["左", "进", "蓝铁矿", 20, 2],
                ["右", "出", "蓝铁矿", 20, 1],
                ["右", "出", "蓝铁块", 20, 1],
            ],
            "pinned_segments": None,
            "power_scope": "relaxed_ignore",
            "direct_mode": "both",
            "allow_boundary_bridge": True,
            "allow_product_merge": True,
            "half_leaf_three_way": True,
        }
        lib = cuts.CutLibrary()
        lib.publish(er_narrow_face, {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "unit_test_dom"})
        part = upper.FreeRectPartitioner(q_flow, m=2, optional_slots=False, max_machines=1)
        for _, vr in lib.active_variants():
            self.assertTrue(part.install_cut_variant(vr))
        plan = part.solve(cut_library=lib, budget_s=2.5, workers=2)
        self.assertEqual(plan.status, "FEASIBLE")
        self.assertGreaterEqual(plan.cross_belts, 2)

    def test_219_root_true_rule_edge_touching_core_not_handcuffed(self) -> None:
        """回归验证 #182：默认非 proof_mode 的 219 根层搜索绝不暗锁 Y=0 贴上墙核心 (cy=0, 左右) 与 X=61 贴右墙核心 (cx=61, 上下)。"""
        q219 = spec.make_problem("219")

        # 1) Y=0 贴上墙核心：cy_var == 0, axis_ud_var == 0 ('左右')
        part_top = upper.FreeRectPartitioner(q219, m=8)
        part_top.model.add(part_top.cy_var == 0)
        part_top.model.add(part_top.axis_ud_var == 0)
        plan_top = part_top.solve(budget_s=10.0, seed=317, workers=4)
        self.assertEqual(plan_top.status, "FEASIBLE")
        self.assertEqual(plan_top.parent_q["核心"]["左上"][1], 0)
        self.assertEqual(plan_top.parent_q["核心"]["取货轴"], "左右")
        spec.validate_subblock_contract(plan_top.parent_q)
        for b in plan_top.blocks:
            spec.validate_subblock_contract(b)

        # 2) X=61 贴右墙核心：cx_var == 61, axis_ud_var == 1 ('上下')
        part_right = upper.FreeRectPartitioner(q219, m=8)
        part_right.model.add(part_right.cx_var == 61)
        part_right.model.add(part_right.axis_ud_var == 1)
        plan_right = part_right.solve(budget_s=10.0, seed=317, workers=4)
        self.assertEqual(plan_right.status, "FEASIBLE")
        self.assertEqual(plan_right.parent_q["核心"]["左上"][0], 61)
        self.assertEqual(plan_right.parent_q["核心"]["取货轴"], "上下")
        spec.validate_subblock_contract(plan_right.parent_q)
        for b in plan_right.blocks:
            spec.validate_subblock_contract(b)

    def test_lazy_bare_envelope_cut_on_three_rigid_bodies(self) -> None:
        """9x5 画布放 3 台 3x3（总面积 27 <= 45，但 8x5 装不下 3 台 3x3，仅 9x3 + 9x2 横切可行）。"""
        q_9x5 = {
            "根框": [70, 70],
            "框": [10, 10, 9, 5],
            "规格": {"炼蓝铁块": 3},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 18], "格": None}
                for i in range(3)
            ]
            + [
                {"id": 3 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 18], "格": None}
                for i in range(3)
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        plan = upper.propose_partition(
            q_9x5, m=2, max_machines=3, budget_s=2.0, workers=2
        )
        self.assertEqual(plan.status, "FEASIBLE")
        for b in plan.blocks:
            self.assertFalse(bare_table.is_bare_impossible(b))
            spec.validate_subblock_contract(b)


class TestStrictLinearInequalitiesD0WallCutsAndColorProjection(unittest.TestCase):
    def test_three_strict_counterexamples_feasible_and_strict_violations_pruned(self) -> None:
        from 重写 import leaf

        # 1) A6_strict 边界可行反例：11x10 框，左中 [0,2,6,6] 空地 (ow_blk5=6)，右 5x10 叠放 2 台 5x5
        q_a6 = {
            "根框": [70, 70],
            "框": [10, 10, 11, 10],
            "规格": {"砂叶整圈种植": 2},
            "成品箱": [],
            "墙口": [],
            "空地": [[10, 12, 6, 6]],
            "过界带": [
                {"id": 0, "边": "上", "向": "进", "货": "砂叶种子", "速": 20, "段": [10, 20], "格": None},
                {"id": 1, "边": "下", "向": "进", "货": "砂叶种子", "速": 20, "段": [10, 20], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "砂叶", "速": 20, "段": [10, 19], "格": None},
                {"id": 3, "边": "右", "向": "出", "货": "砂叶", "速": 20, "段": [10, 19], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        # 2) B2_strict 边界可行反例：7x3 框，中部 [3,0,1,1] 1 格空地 (ow_blk3=1, ow_full3=0)，左右 2 台横向 3x3 串联
        q_b2 = {
            "根框": [70, 70],
            "框": [10, 10, 7, 3],
            "规格": {"炼蓝铁块": 1, "碎蓝铁块": 1},
            "成品箱": [],
            "墙口": [],
            "空地": [[13, 10, 1, 1]],
            "过界带": [
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 12], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [10, 12], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        # 3) D3_strict 边界可行反例：8x5 框，左 1 台横向 5x5 + 右上 1 台竖向 3x3（下方留 2 行走带缝，d_L=1, d_R=0）
        q_d3 = {
            "根框": [70, 70],
            "框": [10, 10, 8, 5],
            "规格": {"砂叶整圈种植": 1, "炼蓝铁块": 1},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "左", "向": "进", "货": "砂叶种子", "速": 20, "段": [10, 14], "格": None},
                {"id": 1, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 17], "格": None},
                {"id": 2, "边": "下", "向": "出", "货": "砂叶", "速": 20, "段": [10, 17], "格": None},
                {"id": 3, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 17], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }

        for lbl, q_ce in (("A6_strict", q_a6), ("B2_strict", q_b2), ("D3_strict", q_d3)):
            self.assertFalse(bare_table.check_arith_l1_plus_infeasible(q_ce)[0], lbl)
            res_ce = leaf.solve_leaf(q_ce, budget_s=10.0, workers=1)
            self.assertEqual(res_ce.status, "FEASIBLE", lbl)

            x0, y0, wc, hc = q_ce["框"]
            p_two = copy.deepcopy(q_ce)
            p_two["框"] = [x0, y0, wc + 5, hc]
            p_two["规格"]["炼蓝铁块"] = p_two["规格"].get("炼蓝铁块", 0) + 1
            nid = len(p_two["过界带"])
            p_two["过界带"].extend(
                [
                    {"id": nid, "边": "右", "向": "进", "货": "蓝铁矿", "速": 20, "段": [y0, y0 + hc - 1], "格": None},
                    {"id": nid + 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [y0, y0 + hc - 1], "格": None},
                ]
            )
            for pin in p_two["过界带"]:
                if pin["边"] in ("上", "下"):
                    pin["段"] = [x0, x0 + wc + 4]
            plan_two = upper.propose_partition(
                p_two, m=2, optional_slots=False, max_machines=10, is_to_leaf=True, budget_s=5.0, workers=2
            )
            self.assertEqual(plan_two.status, "FEASIBLE", lbl)

        # 真违例必须被 14 条线性不等式 0ms 源头秒杀：
        # (i) A6_strict 真违例：10x10 框 + [0,2,6,6] 空地 (ow_blk5=6) + 2 台 5x5 -> 5*ceil(2/2)+6 = 11 > 10
        q_a6_bad = copy.deepcopy(q_a6)
        q_a6_bad["框"] = [10, 10, 10, 10]
        for pin in q_a6_bad["过界带"]:
            if pin["边"] in ("上", "下"):
                pin["段"] = [10, 19]
        self.assertTrue(bare_table.check_arith_l1_plus_infeasible(q_a6_bad)[0])

        # (ii) B1 真违例：12x4 框 + 1 台 研致密蓝铁，但引脚全在左右边（上下 0 流）
        q_b1_bad = {
            "根框": [70, 70],
            "框": [10, 10, 12, 4],
            "规格": {"研致密蓝铁": 1},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁粉末", "速": 20, "段": [10, 13], "格": None},
                {"id": 1, "边": "左", "向": "进", "货": "蓝铁粉末", "速": 20, "段": [10, 13], "格": None},
                {"id": 2, "边": "左", "向": "进", "货": "砂叶粉末", "速": 20, "段": [10, 13], "格": None},
                {"id": 3, "边": "右", "向": "出", "货": "致密蓝铁粉末", "速": 20, "段": [10, 13], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        self.assertTrue(bare_table.check_arith_l1_plus_infeasible(q_b1_bad)[0])

        # 4) D4 4x6 / 6x4 含闲置墙口跨缝居中可行反例（self_contained + direct_mode="none"，严禁误杀！）
        q_d4_left = {
            "根框": [70, 70],
            "框": [0, 0, 4, 6],
            "规格": {"炼蓝铁块": 1},
            "成品箱": [],
            "空地": [],
            "墙口": [
                {"边": "左", "起": 0, "矿": "蓝铁矿"},
                {"边": "左", "起": 3, "矿": None},
            ],
            "墙口配额": {"蓝铁矿": 1, "源矿": 0},
            "过界带": [
                {"id": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 5], "格": None}
            ],
            "供电": {"mode": "self_contained", "fixed_poles": [], "forbidden_poles": []},
            "边界规则": {
                "direct_mode": "none",
                "allow_boundary_bridge": False,
                "allow_product_merge": False,
                "half_leaf_three_way": False,
                "墙口配额": {"蓝铁矿": 1, "源矿": 0},
            },
        }
        q_d4_bot = {
            "根框": [70, 70],
            "框": [0, 66, 6, 4],
            "规格": {"炼蓝铁块": 1},
            "成品箱": [],
            "空地": [],
            "墙口": [
                {"边": "下", "起": 0, "矿": "蓝铁矿"},
                {"边": "下", "起": 3, "矿": None},
            ],
            "墙口配额": {"蓝铁矿": 1, "源矿": 0},
            "过界带": [
                {"id": 0, "边": "上", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 5], "格": None}
            ],
            "供电": {"mode": "self_contained", "fixed_poles": [], "forbidden_poles": []},
            "边界规则": {
                "direct_mode": "none",
                "allow_boundary_bridge": False,
                "allow_product_merge": False,
                "half_leaf_three_way": False,
                "墙口配额": {"蓝铁矿": 1, "源矿": 0},
            },
        }
        for lbl_d4, q_d4_ok in (("D4_4x6_left", q_d4_left), ("D4_6x4_bot", q_d4_bot)):
            self.assertEqual(bare_table.check_arith_l1_plus_infeasible(q_d4_ok), (False, ""), lbl_d4)
            res_d4 = leaf.solve_leaf(q_d4_ok, budget_s=10.0, workers=1)
            self.assertEqual(res_d4.status, "FEASIBLE", lbl_d4)

        # (iii) C1 真违例：[0, 6, 4, 6] 贴满 2 座活跃左墙 + 1 台 3x3 -> 1 + 4 + 2 = 7 > 6
        q_c1_bad = {
            "根框": [70, 70],
            "框": [0, 6, 4, 6],
            "规格": {"炼蓝铁块": 1},
            "成品箱": [],
            "墙口": [{"边": "左", "起": 6, "矿": "蓝铁矿"}, {"边": "左", "起": 9, "矿": "蓝铁矿"}],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [6, 11], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [6, 11], "格": None},
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        self.assertTrue(bare_table.check_arith_l1_plus_infeasible(q_c1_bad)[0])

    def test_d0_root_decide_wall_cut_preinstallation_and_color_projection_translation_invariance(self) -> None:
        q219 = spec.make_problem("219")
        part_d0 = upper.FreeRectPartitioner(
            q219, m=4, optional_slots=False, max_machines=80, is_to_leaf=False, root_decide_facilities=True
        )
        # 1) d=0 根层必须放行并平移不变编译周期墙割、零墙隙大区割（含左<->底旋转变体）及左下双墙割
        macro_wall_rule = {
            "kind": "exact_relaxed",
            "static_only": True,
            "w": 15,
            "h": 12,
            "fixture": {
                "walls": [["左", 0, "左"], ["左", 3, "左"], ["左", 6, "左"], ["左", 9, "左"]],
                "wall_ore_quota": [2, 2],
                "core": None,
                "reserves": [],
            },
            "shapes": [20, 0, 0],
            "specs": {"炼蓝铁块": 2, "碎源矿": 2},
            "boxes": [],
            "face": [["右", "出", "蓝铁块", 20, 2], ["右", "出", "源石粉末", 20, 2]],
            "pinned_segments": None,
            "power_scope": "relaxed_ignore",
            "direct_mode": "both",
            "allow_boundary_bridge": True,
            "allow_product_merge": True,
            "half_leaf_three_way": True,
        }
        for mv in cuts.symmetric_variants(macro_wall_rule):
            self.assertTrue(part_d0._rule_reachable_on_parent(mv))
            self.assertTrue(part_d0.install_cut_variant(mv))

        per_wall_l1 = {
            "kind": "L1",
            "static_only": True,
            "w": 5,
            "h": None,
            "periodic_wall_axes": ["h"],
            "fixture": {
                "walls": [["左", 0, "左"], ["左", 3, "左"], ["左", 6, "左"]],
                "core": None,
                "reserves": [],
            },
            "shapes": [0, 1, 0],
        }
        for pv in cuts.symmetric_variants(per_wall_l1):
            self.assertTrue(part_d0._rule_reachable_on_parent(pv))
            self.assertTrue(part_d0.install_cut_variant(pv))

        # 2) 平移不变 + 颜色投影子集单调排除：在 Y=6 偏移父块 [0, 6, 14, 12] 上，含额外无关机器 (碎源矿) 与借道带的子块仍被周期/颜色投影割源头拦截！
        lib_er = cuts.CutLibrary()
        per_er_rule = {
            "kind": "exact_relaxed",
            "static_only": True,
            "w": 6,
            "h": None,
            "periodic_wall_axes": ["h"],
            "fixture": {
                "walls": [["左", 0, "左"], ["左", 3, "左"]],
                "wall_ore_quota": [2, 0],
                "core": None,
                "reserves": [],
            },
            "shapes": [0, 0, 1],
            "specs": {"研致密蓝铁": 1},
            "boxes": [],
            "face": [
                ["右", "出", "致密蓝铁粉末", 20, 1],
                ["右", "出", "蓝铁矿", 20, 2],
                ["右", "进", "砂叶粉末", 20, 1],
                ["右", "进", "蓝铁粉末", 20, 2],
            ],
            "pinned_segments": None,
            "power_scope": "relaxed_ignore",
            "direct_mode": "none",
            "allow_boundary_bridge": False,
            "allow_product_merge": False,
            "half_leaf_three_way": False,
        }
        lib_er.publish(per_er_rule, {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "unit_per_cp"})

        p_shifted = {
            "根框": [70, 70],
            "框": [0, 6, 14, 12],
            "规格": {"研致密蓝铁": 1, "碎源矿": 1},
            "成品箱": [],
            "墙口": [
                {"边": "左", "起": 6, "矿": "蓝铁矿"},
                {"边": "左", "起": 9, "矿": "蓝铁矿"},
                {"边": "左", "起": 12, "矿": "源矿"},
                {"边": "左", "起": 15, "矿": "源矿"},
            ],
            "墙口配额": {"蓝铁矿": 2, "源矿": 2},
            "空地": [],
            "过界带": [
                {"id": 0, "边": "右", "向": "进", "货": "蓝铁粉末", "速": 20, "段": [6, 17], "格": None},
                {"id": 1, "边": "右", "向": "进", "货": "蓝铁粉末", "速": 20, "段": [6, 17], "格": None},
                {"id": 2, "边": "右", "向": "进", "货": "砂叶粉末", "速": 20, "段": [6, 17], "格": None},
                {"id": 3, "边": "右", "向": "出", "货": "致密蓝铁粉末", "速": 20, "段": [6, 17], "格": None},
                {"id": 4, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [6, 17], "格": None},
                {"id": 5, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [6, 17], "格": None},
                {"id": 6, "边": "右", "向": "出", "货": "源石粉末", "速": 20, "段": [6, 17], "格": None},
                {"id": 7, "边": "右", "向": "出", "货": "源矿", "速": 20, "段": [6, 17], "格": None},
            ],
            "供电": {"mode": "relaxed_ignore", "fixed_poles": [], "forbidden_poles": []},
            "边界规则": {
                "direct_mode": "none",
                "allow_boundary_bridge": False,
                "allow_product_merge": False,
                "half_leaf_three_way": False,
                "forbid_mouth_cells": [],
            },
        }
        # 满流左墙提供四条矿带。机身无法使用最左两列，三格小机需要至少五列。
        for width, expected in ((4, upper.cp.INFEASIBLE), (5, upper.cp.OPTIMAL)):
            probe = upper.FreeRectPartitioner(p_shifted, m=2, proof_mode=True)
            probe.model.add(probe.rects[0][0] == 0)
            probe.model.add(probe.widths[0] == width)
            probe.model.add(probe.heights[0] == 12)
            probe.model.add(probe.counts[0]["碎源矿"] == 1)
            engine = upper.cp.CpSolver()
            engine.parameters.num_workers = 1
            self.assertEqual(engine.solve(probe.model), expected, width)

        plan_sh = upper.propose_partition(
            p_shifted,
            m=2,
            optional_slots=False,
            max_machines=2,
            is_to_leaf=True,
            cut_library=lib_er,
            budget_s=5.0,
            workers=2,
        )
        self.assertEqual(plan_sh.status, "FEASIBLE")
        self.assertEqual(plan_sh.lazy_rounds, 0)
        self.assertEqual(lib_er.find_violations(plan_sh.blocks), [])


class TestEndogenousSpaceParityAndUnifiedTheoremFloor(unittest.TestCase):
    def setUp(self) -> None:
        upper.clear_warm_cut_cache()

    def test_219_d0_endogenous_space_parity_no_starved_district_below_1_22x(self) -> None:
        """回归验证 219 (6,6) d=0 零魔数内生 1:1 格配平：精确计算 R_parent/NF_ref，消除 <1.22x 饿死大区与 >2.2x 囤空区。"""
        q219 = spec.make_problem("219", empty_rect=[6, 6])
        part = upper.FreeRectPartitioner(
            q219,
            m=8,
            optional_slots=True,
            power_policy=spec.PowerPolicy.SHARED_RELAXED_CUT,
            root_decide_facilities=True,
            target_empty_rect=[6, 6],
            optimize_empty_rect=False,
        )
        expected_r_parent = sum(
            spec.UNIT_SIZES[spec.SPECS[sp]["机型"]][0]
            * spec.UNIT_SIZES[spec.SPECS[sp]["机型"]][1]
            * int(cnt)
            for sp, cnt in q219["规格"].items()
        )
        expected_nf_ref = 70 * 70 - (81 + 3 * 46 + 36) - expected_r_parent - 219
        self.assertEqual(part.r_parent, expected_r_parent)
        self.assertEqual(part.nf_ref, expected_nf_ref)
        self.assertIsNotNone(part.max_starve_var)

        plan = part.solve(
            budget_s=45.0,
            est_verify_s=15.0,
            seed=317,
            workers=6,
        )
        self.assertEqual(plan.status, "FEASIBLE")
        self.assertEqual(len(plan.blocks), 8)
        for idx, blk in enumerate(plan.blocks):
            spec.validate_subblock_contract(blk)
            info = spec.compute_true_net_free(blk)
            usable = info["area"] - info["fixed_area"]
            req_non_fixed = max(1, usable - info["net_free"])
            density_ratio = usable / req_non_fixed
            self.assertGreaterEqual(
                density_ratio,
                1.22,
                f"District {idx} starved below 1.22x: ratio={density_ratio:.3f}, nf={info['net_free']}, mach={sum(blk['规格'].values())}",
            )

    def test_is_to_leaf_unified_theorem_floor_and_watchdog_prim_sig_parity(self) -> None:
        """回归验证 is_to_leaf 移除 F_MIN_HONEST 断崖并启用内生配平，且 optimize_empty_rect 与看门狗 prim_sig 严格保三级词典序。"""
        q_sub_16 = {
            "根框": [70, 70],
            "框": [10, 10, 14, 18],
            "规格": {"炼蓝铁块": 16},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": i, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 27], "格": None}
                for i in range(16)
            ]
            + [
                {"id": 16 + i, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 27], "格": None}
                for i in range(16)
            ],
            "供电": spec.default_power_spec(spec.PowerPolicy.SHARED_RELAXED_CUT),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        part_leaf = upper.FreeRectPartitioner(
            q_sub_16,
            m=2,
            optional_slots=False,
            max_machines=10,
            is_to_leaf=True,
        )
        cb_leaf = upper._StagnationWatchdogCallback(
            part_leaf,
            None,
            part_leaf.t_build_start,
            2.0,
            part_leaf.t_build_start + 4.0,
            workers=2,
        )
        solver_leaf = upper.cp.CpSolver()
        solver_leaf.parameters.num_workers = 2
        solver_leaf.parameters.max_time_in_seconds = 3.0
        code_l = solver_leaf.solve(part_leaf.model, cb_leaf)
        self.assertIn(solver_leaf.status_name(code_l), upper.OK_STATUS)
        # 8+8 子块每块 nf ~ 50 < F_MIN_HONEST[8] (113)，移除断崖后物理定理赤字 max_def_var 精确归 0！
        self.assertEqual(int(solver_leaf.value(part_leaf.max_def_var)), 0)
        self.assertIsNotNone(cb_leaf.best_primary_sig)
        assert cb_leaf.best_primary_sig is not None
        self.assertEqual(len(cb_leaf.best_primary_sig), 2)
        self.assertEqual(cb_leaf.best_primary_sig[0], 0)

        # optimize_empty_rect=True 时按 (-area, -short, mdef_v, mstarve_v) 比较。
        q219 = spec.make_problem("219")
        part_er = upper.FreeRectPartitioner(
            q219,
            m=4,
            max_machines=80,
            optimize_empty_rect=True,
            best_lower_bound=(600, 20),
        )
        part_er._populate_warm_hints(317, 5.0, workers=4, est_verify_s=3.0)
        cb_er = upper._StagnationWatchdogCallback(
            part_er,
            None,
            part_er.t_build_start,
            3.0,
            part_er.t_build_start + 5.0,
            workers=4,
            maximize_obj=True,
        )
        solver_er = upper.cp.CpSolver()
        solver_er.parameters.num_workers = 4
        solver_er.parameters.max_time_in_seconds = 4.0
        code_er = solver_er.solve(part_er.model, cb_er)
        self.assertIn(solver_er.status_name(code_er), upper.OK_STATUS)
        self.assertIsNotNone(cb_er.best_primary_sig)
        assert cb_er.best_primary_sig is not None
        self.assertEqual(len(cb_er.best_primary_sig), 4)
        self.assertLess((-cb_er.best_primary_sig[0], -cb_er.best_primary_sig[1]), (4900, 70))
        self.assertGreater((-cb_er.best_primary_sig[0], -cb_er.best_primary_sig[1]), (600, 20))


class TestOwnedFilesHygieneAndZeroLegacyCoupling(unittest.TestCase):
    def test_public_exports_and_zero_banned_strings(self) -> None:
        for sym in (
            "SIZES3",
            "rigid_counts",
            "bare_impossible_bounds",
            "is_bare_impossible",
            "pack_rigid_2d",
            "frontier_clauses_for_totals",
            "check_arith_l1_plus_infeasible",
            "solve_l1_plus_cpsat",
        ):
            self.assertTrue(hasattr(bare_table, sym), sym)
        for sym in (
            "PartitionPlan",
            "FreeRectPartitioner",
            "propose_partition",
            "merge_adjacent_pair",
            "classify_tiling",
            "clear_warm_cut_cache",
        ):
            self.assertTrue(hasattr(upper, sym), sym)
        self.assertFalse(hasattr(upper, "slider_schedule"))

        pkg_dir = Path(upper.__file__).resolve().parent
        banned_pkg = "迭" + "代"
        banned_patch = "mock." + "patch"
        banned_mock = "unittest." + "mock"
        banned_alarm = "SIG" + "ALRM"
        banned_tmp = "/" + "tmp"
        banned_home = "/" + "home" + "/"
        user = os.environ.get("USER", "")

        for rel in ("bare_table.py", "upper.py", "tests/test_upper.py"):
            content = (pkg_dir / rel).read_text(encoding="utf-8")
            tree = ast.parse(content, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(banned_pkg, alias.name)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(banned_pkg, node.module)
            self.assertNotIn(banned_pkg, content, rel)
            self.assertNotIn(banned_patch, content, rel)
            self.assertNotIn(banned_mock, content, rel)
            self.assertNotIn(banned_alarm, content, rel)
            self.assertNotIn(banned_tmp, content, rel)
            self.assertNotIn(banned_home, content, rel)
            if user:
                self.assertNotIn(user, content, rel)


if __name__ == "__main__":
    unittest.main()
