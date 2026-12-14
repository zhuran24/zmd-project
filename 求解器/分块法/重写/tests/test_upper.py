"""`重写/bare_table.py` 与 `重写/upper.py` 单元测试：零误杀裸刚体包络与全层级同构自由切分器。"""

from __future__ import annotations

import ast
from collections import defaultdict
import os
from pathlib import Path
import unittest

from 重写 import bare_table, cuts, spec, upper


def _assert_flows_strictly_acyclic(
    k_blocks: int, flows: list[dict]
) -> None:
    """断言每个 (item, rate) 标签的块间有向流图 100% 无环（严格 DAG）。"""
    by_tag: dict[tuple[str, int], dict[int, list[int]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for f in flows:
        src, dst = f.get("src"), f.get("dst")
        if src is not None and dst is not None and int(f["n"]) > 0:
            by_tag[str(f["item"]), int(f["rate"])][int(src)].append(int(dst))

    for tag, adj in by_tag.items():
        color = [0] * k_blocks

        def dfs(u: int) -> bool:
            color[u] = 1
            for v in adj.get(u, ()):
                if color[v] == 1:
                    return True
                if color[v] == 0 and dfs(v):
                    return True
            color[u] = 2
            return False

        for node in range(k_blocks):
            if color[node] == 0 and node in adj:
                if dfs(node):
                    raise AssertionError(f"标签 {tag} 存在有向环流: {dict(adj)}")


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

    def test_slider_schedule_unlocked_m_above_5(self) -> None:
        sched_219 = upper.slider_schedule(219)
        self.assertGreaterEqual(len(sched_219), 3)
        all_ms = [m for _, ms in sched_219 for m in ms]
        self.assertTrue(any(m > 5 for m in all_ms))
        sched_k7 = upper.slider_schedule(219, root_k=7)
        self.assertEqual(sched_k7[0][1], [7])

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
        plan = upper.propose_partition(
            q_7x3, m=3, max_machines=1, budget_s=2.5, workers=2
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
                    {"id": 0, "边": "左", "向": "进", "货": "砂叶", "速": 10, "段": [10, 12], "格": None},
                    {"id": 1, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 12], "格": None},
                    {"id": 2, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 12], "格": None},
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

        # L=3: 5x3 父块含 1 台 3x3 制造机（在 out_only/none 下至少需 9+1=10 格即 w>=4, h==3），
        # 迫使 m=2 唯一竖切为 [10,10,1,3] (1x3 双轴桥走廊：3 格承载 4 进 + 4 出) + [11,10,4,3]！
        for dmode in ("out_only", "none"):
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
            self.assertEqual(proof_L3.status, "FEASIBLE")
            self.assertFalse(proof_L3.proven_infeasible)
            self.assertEqual(
                [b["框"] for b in proof_L3.blocks],
                [[10, 10, 1, 3], [11, 10, 4, 3]],
            )
            self.assertEqual(len(proof_L3.blocks[0]["过界带"]), 8)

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
    def test_benchmarks_18_24_44_and_strict_dag_flows(self) -> None:
        for case, m_val, cap_val in (("18", 3, 8), ("24", 4, 8), ("44", 5, 12)):
            q = spec.make_problem(case)
            plan = upper.propose_partition(
                q, m=m_val, max_machines=cap_val, budget_s=3.5, workers=2
            )
            self.assertEqual(plan.status, "FEASIBLE")
            self.assertEqual(len(plan.blocks), m_val)
            self.assertEqual(
                sum(b["框"][2] * b["框"][3] for b in plan.blocks),
                q["框"][2] * q["框"][3],
            )
            _assert_flows_strictly_acyclic(m_val, plan.flows)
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
        self.assertEqual(len(plan8.blocks), 8)
        _assert_flows_strictly_acyclic(8, plan8.flows)
        spec.validate_subblock_contract(plan8.parent_q)
        for b in plan8.blocks:
            self.assertLessEqual(sum(b["规格"].values()), 36)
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
        # 21x52 (1092, 21) <= best_lower_bound (1092, 21) -> 合法剪枝，且绝不标 proven_infeasible=True
        pruned = upper.propose_partition(
            q219,
            m=4,
            max_machines=80,
            target_empty_rect=[21, 52],
            best_lower_bound=(1092, 21),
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
            "allow_product_merge": False,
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


class TestOwnedFilesHygieneAndZeroLegacyCoupling(unittest.TestCase):
    def test_public_exports_and_zero_banned_strings(self) -> None:
        for sym in (
            "SIZES3",
            "rigid_counts",
            "bare_impossible_bounds",
            "is_bare_impossible",
            "pack_rigid_2d",
            "frontier_clauses_for_totals",
        ):
            self.assertTrue(hasattr(bare_table, sym), sym)
        for sym in (
            "PartitionPlan",
            "FreeRectPartitioner",
            "propose_partition",
            "slider_schedule",
            "merge_adjacent_pair",
            "classify_tiling",
        ):
            self.assertTrue(hasattr(upper, sym), sym)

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
