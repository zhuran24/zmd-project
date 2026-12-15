"""cuts.py / seam.py / accept.py / solver.py 完备性、跨缝消解与递归滑块主循环单测。"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unittest

from 重写.accept import (
    can_prune_by_bound,
    compute_max_valid_empty_rect,
    rect_score,
    safe_tmpdir,
    validate_ip_check_report,
    validate_joint_probe_report,
)
from 重写.cuts import CutLibrary, cold_reverify_rule, rigid_shape_counts
from 重写.seam import (
    _FallbackWitness,
    detect_cross_block_transport_cycles,
    detect_dual_nontransport_mouth_conflicts,
    detect_unexpected_seam_contacts,
    extract_internal_links,
    min_cost_bipartite_assign,
    resolve_shared_poles_or_conflicts,
    solve_and_join_children,
)
from 重写.solver import (
    SolverConfig,
    optimize_219_empty_rect,
    solve_contract,
)
from 重写.spec import (
    FacilityPolicy,
    InterfacePolicy,
    PowerPolicy,
    StoragePolicy,
    WallPolicy,
    make_problem,
    normalize_contract,
)
from 重写.upper import propose_partition


@dataclass
class _FakeLeafResult:
    status: str
    witnesses: list[_FallbackWitness] = field(default_factory=list)
    proven_infeasible: bool = False
    power_mode: str = "relaxed_shared_pool"
    direct_mode: str = "both"
    allow_boundary_bridge: bool = True
    elapsed_s: float = 0.01
    engine: str = "test_engine"
    stats: dict = field(default_factory=dict)


def _base_q(
    frame: list[int],
    specs: dict[str, int] | None = None,
    *,
    boxes: list[dict] | None = None,
    walls: list[dict] | None = None,
    core: dict | None = None,
    reserves: list[list[int]] | None = None,
    pins: list[dict] | None = None,
    power_mode: str = "relaxed_shared_pool",
    direct_mode: str = "both",
    allow_boundary_bridge: bool = True,
) -> dict:
    q = {
        "根框": [70, 70],
        "框": list(frame),
        "规格": dict(specs or {}),
        "成品箱": list(boxes or []),
        "墙口": list(walls or []),
        "空地": list(reserves or []),
        "过界带": list(pins or []),
        "供电": {
            "mode": power_mode,
            "fixed_poles": [],
            "forbidden_poles": [],
        },
        "边界规则": {
            "direct_mode": direct_mode,
            "allow_boundary_bridge": allow_boundary_bridge,
            "allow_product_merge": True,
            "half_leaf_three_way": True,
            "forbid_mouth_cells": [],
        },
    }
    if core is not None:
        q["核心"] = copy.deepcopy(core)
    return normalize_contract(q)


class TestCutLibraryZeroFalseKillAndSoundness(unittest.TestCase):
    def test_rejects_unknown_heuristic_and_dynamic_cuts(self) -> None:
        lib = CutLibrary()
        sample_rule = {
            "kind": "L1",
            "static_only": True,
            "w": 4,
            "h": 4,
            "fixture": {"walls": [], "core": None, "reserves": []},
            "shapes": [2, 0, 0],
        }
        with self.assertRaises(ValueError):
            lib.publish(sample_rule, {"engine": "CP-SAT", "status": "UNKNOWN"})
        with self.assertRaises(ValueError):
            lib.publish(sample_rule, {"engine": "摆块", "status": "INFEASIBLE"})
        with self.assertRaises(ValueError):
            lib.publish(
                dict(sample_rule, static_only=False),
                {"engine": "CP-SAT", "status": "INFEASIBLE"},
            )
        self.assertEqual(len(lib), 0)

    def test_zero_false_kill_on_unlocked_true_rules(self) -> None:
        lib = CutLibrary()
        # 1) 3x3 制造机刚好装入 3x3 子块框（direct_mode="both" + 跨界共享桩）
        q_3x3 = _base_q(
            [10, 10, 3, 3],
            {"炼蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 12], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 12], "格": None},
            ],
        )
        st1, r1 = lib.l1_screen(q_3x3)
        self.assertEqual(st1, "FEASIBLE")
        self.assertIsNone(r1)

        # 2) w=1 左墙口直出窄条 [0, 0, 1, 3]（验证彻底废除 wall_landings 虚占）
        q_w1 = _base_q(
            [0, 0, 1, 3],
            {},
            walls=[{"边": "左", "起": 0, "矿": "蓝铁矿"}],
            pins=[
                {"id": 0, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [0, 2], "格": 1}
            ],
        )
        st2, r2 = lib.l1_screen(q_w1)
        self.assertEqual(st2, "FEASIBLE")
        self.assertIsNone(r2)

        # 3) 核心存货边贴基地上墙 Y=0（取货轴="左右"）+ 同块混装 3x3 机器
        q_top_core = _base_q(
            [10, 0, 12, 9],
            {"炼蓝铁块": 3},
            core={
                "左上": [10, 0],
                "取货轴": "左右",
                "出矿": [{"矿": "蓝铁矿", "数": 3}],
                "收货": [],
            },
            pins=[
                {"id": i, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 8], "格": None}
                for i in range(3)
            ],
        )
        st3, r3 = lib.l1_screen(q_top_core)
        self.assertEqual(st3, "FEASIBLE")
        self.assertIsNone(r3)
        self.assertEqual(len(lib), 0)

        # 4) 3x3 协议储存箱精确计入 L1 刚体下界：5x3 框装不下 1 台 3x3 机器 + 1 座 3x3 成品箱
        q_box_tight = _base_q(
            [10, 10, 5, 3],
            {"炼蓝铁块": 1},
            boxes=[{"品": "高容谷地电池", "带": [("高容谷地电池", 4)]}],
        )
        self.assertEqual(rigid_shape_counts(q_box_tight), [2, 0, 0])
        st4, r4 = lib.l1_screen(q_box_tight)
        self.assertEqual(st4, "INFEASIBLE")
        self.assertIsNotNone(r4)
        self.assertTrue(cold_reverify_rule(r4))

    def test_l1_ablation_diagonal_symmetry_fixture_guard_and_sqlite(self) -> None:
        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            db_file = Path(td) / "test_cuts.sqlite"
            lib = CutLibrary(db_file)

            q_flat = _base_q([5, 5, 7, 2], {"炼蓝铁块": 1})
            st, rule = lib.l1_screen(q_flat)
            self.assertEqual(st, "INFEASIBLE")
            self.assertIsNotNone(rule)
            self.assertIsNone(rule["w"])
            self.assertEqual(rule["h"], 2)
            self.assertTrue(cold_reverify_rule(rule))

            # 主对角转置应自动拦截任意高度的 2x15 竖窄条
            q_tall = _base_q([12, 4, 2, 15], {"碎蓝铁块": 1})
            self.assertTrue(len(lib.violated_by(q_tall)) >= 1)

            # 含左墙口固定物时严禁做主对角转置误杀无墙块！
            q_wall_infeas = _base_q(
                [0, 0, 3, 3],
                {"炼蓝铁块": 1},
                walls=[{"边": "左", "起": 0, "矿": "蓝铁矿"}],
            )
            st_w, r_w = lib.l1_screen(q_wall_infeas)
            self.assertEqual(st_w, "INFEASIBLE")
            self.assertIsNotNone(r_w)
            q_clean_3x3 = _base_q([10, 10, 3, 3], {"炼蓝铁块": 1})
            self.assertEqual(lib.violated_by(q_clean_3x3), [])

            lib.close()

            lib2 = CutLibrary(db_file)
            self.assertGreaterEqual(len(lib2), 2)
            self.assertTrue(len(lib2.violated_by(q_tall)) >= 1)
            self.assertEqual(lib2.violated_by(q_clean_3x3), [])
            lib2.close()

    def test_exact_relaxed_assumption_lattice_and_seam_forbid_guard(self) -> None:
        lib = CutLibrary()
        q_narrow = _base_q(
            [10, 10, 4, 4],
            {"炼蓝铁块": 1},
            power_mode="self_contained",
            direct_mode="out_only",
            allow_boundary_bridge=False,
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 13], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 13], "格": None},
            ],
        )
        q_with_forbid = copy.deepcopy(q_narrow)
        q_with_forbid["边界规则"]["forbid_mouth_cells"] = [[10, 11, "左"]]
        rec_blocked = lib.record_infeasible(
            q_with_forbid,
            already_proven_relaxed=True,
            prove_fn=lambda *a, **kw: False,
            power_scope="relaxed_ignore",
        )
        self.assertIsNone(rec_blocked)
        self.assertEqual(len(lib), 0)

        rec = lib.record_infeasible(
            q_narrow,
            already_proven_relaxed=True,
            prove_fn=None,
            power_scope="self_contained",
        )
        self.assertIsNotNone(rec)
        self.assertEqual(len(lib.violated_by(q_narrow)), 1)

        q_both = copy.deepcopy(q_narrow)
        q_both["边界规则"]["direct_mode"] = "both"
        self.assertEqual(lib.violated_by(q_both), [])

        q_bridge = copy.deepcopy(q_narrow)
        q_bridge["边界规则"]["allow_boundary_bridge"] = True
        self.assertEqual(lib.violated_by(q_bridge), [])

        q_shared_pwr = copy.deepcopy(q_narrow)
        q_shared_pwr["供电"]["mode"] = "relaxed_shared_pool"
        self.assertEqual(lib.violated_by(q_shared_pwr), [])

    def test_self_contained_pole_starved_tight_block_never_mislabeled_relaxed_ignore(self) -> None:
        """回归验证 #26：仅因缺 2x2 桩空间在 self_contained 下无解、但在共享桩/无桩下可解的 15 台紧框块，绝不录为 relaxed_ignore 宽割！"""
        # [10, 10, 47, 3] 放 15 台 3x3 精炼炉（面积 141 >= 139 通过契约与 L1 快筛，total_units=15 精准命中 solver.py:651 relax_probe；框内余 2x3 最多容 1 根桩无法覆盖 47 列宽）：
        # - 在 self_contained 下因框内 0 空余格摆不下 2x2 供电桩而严格无解；
        # - 在 SHARED_RELAXED_CUT (relaxed_shared_pool) 下靠框外共享桩 100% 可解！
        pins_15 = [
            {"id": i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 56], "格": None}
            for i in range(15)
        ] + [
            {"id": 15 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 56], "格": None}
            for i in range(15)
        ]
        q_self = _base_q(
            [10, 10, 47, 3],
            {"炼蓝铁块": 15},
            pins=pins_15,
            power_mode="self_contained",
            direct_mode="both",
        )
        q_shared = _base_q(
            [10, 10, 47, 3],
            {"炼蓝铁块": 15},
            pins=pins_15,
            power_mode="relaxed_shared_pool",
            direct_mode="both",
        )

        lib = CutLibrary()
        # 情况 A：根契约显式带 power_mode="self_contained"，但策略为 SHARED_RELAXED_CUT
        res_root_self = solve_contract(
            q_self,
            config=SolverConfig(
                power_policy=PowerPolicy.SHARED_RELAXED_CUT,
                max_recursion_depth=0,
                workers=2,
            ),
            cut_library=lib,
            budget_s=6.0,
        )
        self.assertEqual(res_root_self.status, "INFEASIBLE")
        # 割库中严禁出现任何 power_scope == "relaxed_ignore" 的假宽割！
        for cid, rule in lib.rules.items():
            self.assertNotEqual(
                rule.get("power_scope"),
                "relaxed_ignore",
                msg=f"self_contained 缺桩无解被错标为 relaxed_ignore: {rule}",
            )
        self.assertEqual(lib.violated_by(q_shared), [])

        # 情况 B：在 PowerPolicy.SELF_CONTAINED 下求解，只允许录 power_scope == "self_contained" 割，绝不误杀 q_shared！
        res_policy_self = solve_contract(
            q_self,
            config=SolverConfig(
                power_policy=PowerPolicy.SELF_CONTAINED,
                max_recursion_depth=0,
                workers=2,
            ),
            cut_library=lib,
            budget_s=6.0,
        )
        self.assertEqual(res_policy_self.status, "INFEASIBLE")
        for cid, rule in lib.rules.items():
            self.assertEqual(rule.get("power_scope"), "self_contained")
        self.assertEqual(lib.violated_by(q_shared), [])

        # 情况 C：纵使外部误传 already_proven_relaxed=True + q_self，CutLibrary 防御门禁也必须强制重验无桩松弛并拒绝错标！
        wrong_rec = lib.record_infeasible(
            q_self,
            already_proven_relaxed=True,
            power_scope="relaxed_ignore",
            budget_s=3.0,
        )
        self.assertIsNone(wrong_rec)
        self.assertEqual(lib.violated_by(q_shared), [])

        # 最终真解核验：共享同一个 CutLibrary 求解 q_shared，必须 100% FEASIBLE 并通过真实 endfield-sim！
        res_shared_ok = solve_contract(
            q_shared,
            config=SolverConfig(
                power_policy=PowerPolicy.SHARED_RELAXED_CUT,
                max_recursion_depth=0,
                workers=2,
            ),
            cut_library=lib,
            budget_s=8.0,
        )
        self.assertEqual(res_shared_ok.status, "FEASIBLE")
        self.assertTrue(res_shared_ok.certified)

    def test_partitioner_lazy_cut_separation_integration(self) -> None:
        lib = CutLibrary()
        q_bad = _base_q([0, 0, 10, 2], {"炼蓝铁块": 1})
        lib.l1_screen(q_bad)
        self.assertGreaterEqual(len(lib), 1)

        q18 = make_problem("18")
        plan = propose_partition(q18, m=2, max_machines=12, cut_library=lib, budget_s=4.0, workers=2)
        self.assertEqual(plan.status, "FEASIBLE")
        self.assertEqual(lib.find_violations(plan.blocks), [])


class TestSeamConflictResolutionAndSimulatorAssembly(unittest.TestCase):
    def test_min_cost_bipartite_assign(self) -> None:
        costs = [
            [10.0, 1.0, 9.0, 8.0],
            [2.0, 1.5, 9.0, 9.0],
            [8.0, 9.0, 7.0, 0.5],
        ]
        assign = min_cost_bipartite_assign(costs)
        self.assertEqual(assign, [1, 0, 3])
        self.assertIsNone(min_cost_bipartite_assign([[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]]))

    def test_near_border_seam_real_endfield_sim_zero_step_without_test_boxes(self) -> None:
        """在 x=69（距基地右墙仅 1 格，旧 3x3 试箱必炸之处）做跨缝对口 + 共享桩去重 + 真实 endfield-sim --走 0 核验！"""
        core_spec = {
            "左上": [55, 13],
            "取货轴": "左右",
            "出矿": [],
            "收货": [{"货": "蓝铁块", "速": 20, "数": 1}],
        }
        wall_spec = {"边": "左", "起": 11, "矿": "蓝铁矿"}
        parent_q = _base_q(
            [0, 10, 70, 14],
            {"炼蓝铁块": 1},
            walls=[wall_spec],
            core=core_spec,
            power_mode="self_contained",
        )
        q_left = _base_q(
            [0, 10, 69, 14],
            {"炼蓝铁块": 1},
            walls=[wall_spec],
            core=core_spec,
            pins=[
                {"id": 10, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [12, 12], "格": None},
                {"id": 11, "边": "右", "向": "进", "货": "蓝铁块", "速": 20, "段": [22, 22], "格": None},
            ],
        )
        q_right = _base_q(
            [69, 10, 1, 14],
            {},
            pins=[
                {"id": 10, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "段": [12, 12], "格": None},
                {"id": 11, "边": "左", "向": "出", "货": "蓝铁块", "速": 20, "段": [22, 22], "格": None},
            ],
        )

        # 核心占 x=55..63, y=13..21；去程带在 y=12 从核心上方绕过进 x=69，回程带在 y=22 从核心下方进入底存货口 (61,21)！
        left_units = [
            {"种类": ["仓库取货口", "右"], "名": "矿0", "位置": [0, 11]},
            *[{"种类": ["传送带", "左", "右"], "位置": [x, 12]} for x in range(1, 4)],
            {"种类": ["制造", "精炼炉", "右"], "名": "炉0", "位置": [4, 11]},
            *[{"种类": ["传送带", "左", "右"], "位置": [x, 12]} for x in range(7, 69)],
            {"种类": ["协议核心", "左右"], "名": "核心", "位置": [55, 13]},
            *[{"种类": ["传送带", "右", "左"], "位置": [x, 22]} for x in range(62, 69)],
            {"种类": ["传送带", "右", "上"], "位置": [61, 22]},
            {"种类": ["供电桩"], "名": "炉桩", "位置": [4, 15]},
            {"种类": ["供电桩"], "名": "跨缝共享桩", "位置": [67, 14]},
        ]
        right_units = [
            {"种类": ["传送带", "左", "下"], "位置": [69, 12]},
            *[{"种类": ["传送带", "上", "下"], "位置": [69, y]} for y in range(13, 22)],
            {"种类": ["传送带", "上", "左"], "位置": [69, 22]},
            {"种类": ["供电桩"], "名": "右声明同桩", "位置": [67, 14]},
        ]

        def _occ_from_units(units: list[dict]) -> set[tuple[int, int]]:
            s: set[tuple[int, int]] = set()
            for u in units:
                k0 = u["种类"][0]
                px, py = u["位置"]
                if k0 == "仓库取货口":
                    dims = (1, 3)
                elif k0 == "制造":
                    dims = (3, 3)
                elif k0 == "协议核心":
                    dims = (9, 9)
                elif k0 == "供电桩":
                    dims = (2, 2)
                else:
                    dims = (1, 1)
                for gx in range(px, px + dims[0]):
                    for gy in range(py, py + dims[1]):
                        s.add((gx, gy))
            return s

        wit_left = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": left_units,
                "开局": [["指向", "矿0", "右", "蓝铁矿"]],
            },
            pins=[
                {
                    "id": 10,
                    "index": 0,
                    "边": "右",
                    "向": "出",
                    "货": "蓝铁块",
                    "速": 20,
                    "口坐标": 12,
                    "位置": [68, 12],
                    "外邻格": [69, 12],
                    "本侧件": "传送带",
                    "非运输顶线": False,
                    "桥顶线": False,
                },
                {
                    "id": 11,
                    "index": 1,
                    "边": "右",
                    "向": "进",
                    "货": "蓝铁块",
                    "速": 20,
                    "口坐标": 22,
                    "位置": [68, 22],
                    "外邻格": [69, 22],
                    "本侧件": "传送带",
                    "非运输顶线": False,
                    "桥顶线": False,
                },
            ],
            poles=[(4, 15), (67, 14)],
            new_poles=[(4, 15), (67, 14)],
            occupied_cells=_occ_from_units(left_units),
            exposed_ports=[
                {"格": [68, 12], "边": "右", "出": True, "外邻格": [69, 12], "种类": "传送带"},
                {"格": [68, 22], "边": "右", "出": False, "外邻格": [69, 22], "种类": "传送带"},
            ],
            nets=[],
            bodies=[],
        )
        wit_right = _FallbackWitness(
            manifest={"版本": 1, "施工": right_units, "开局": []},
            pins=[
                {
                    "id": 10,
                    "index": 0,
                    "边": "左",
                    "向": "进",
                    "货": "蓝铁块",
                    "速": 20,
                    "口坐标": 12,
                    "位置": [69, 12],
                    "外邻格": [68, 12],
                    "本侧件": "传送带",
                    "非运输顶线": False,
                    "桥顶线": False,
                },
                {
                    "id": 11,
                    "index": 1,
                    "边": "左",
                    "向": "出",
                    "货": "蓝铁块",
                    "速": 20,
                    "口坐标": 22,
                    "位置": [69, 22],
                    "外邻格": [68, 22],
                    "本侧件": "传送带",
                    "非运输顶线": False,
                    "桥顶线": False,
                },
            ],
            poles=[(67, 14)],
            new_poles=[(67, 14)],
            occupied_cells=_occ_from_units(right_units),
            exposed_ports=[
                {"格": [69, 12], "边": "左", "出": False, "外邻格": [68, 12], "种类": "传送带"},
                {"格": [69, 22], "边": "左", "出": True, "外邻格": [68, 22], "种类": "传送带"},
            ],
            nets=[],
            bodies=[],
        )

        lib = CutLibrary()
        res = solve_and_join_children(
            parent_q,
            [q_left, q_right],
            cut_library=lib,
            solve_leaf_fn=lambda q_in, *a, **kw: _FakeLeafResult(
                "FEASIBLE", [wit_left if q_in["框"][0] == 0 else wit_right]
            ),
            budget_s=5.0,
        )
        self.assertEqual(res.status, "FEASIBLE", msg=f"notes={res.notes}")
        self.assertIsNotNone(res.report)
        self.assertTrue(res.report.passed)
        self.assertTrue(res.report.powered_ok)
        pole_positions = [
            tuple(r["位置"])
            for r in res.witness.manifest["施工"]
            if r["种类"][0] == "供电桩"
        ]
        self.assertEqual(sorted(pole_positions), [(4, 15), (67, 14)])

    def test_dual_nontransport_mouth_conflict_resolved_by_forbid_mouth_cells(self) -> None:
        """相邻两块在同一跨缝格同时把精炼炉与粉碎机端口顶到分界线 -> 自动发 forbid_mouth_cells 重解并通过模拟器！"""
        parent_q = _base_q(
            [0, 10, 10, 6],
            {"炼蓝铁块": 1, "碎蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [11, 11], "格": 11},
            ],
            power_mode="self_contained",
        )
        q_a = _base_q(
            [0, 10, 4, 6],
            {"炼蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                {"id": 99, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [11, 11], "格": None},
            ],
        )
        q_b = _base_q(
            [4, 10, 6, 6],
            {"碎蓝铁块": 1},
            pins=[
                {"id": 99, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "段": [11, 11], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [11, 11], "格": 11},
            ],
        )

        wit_a = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    {"种类": ["传送带", "左", "右"], "位置": [0, 11]},
                    {"种类": ["制造", "精炼炉", "右"], "名": "炉A", "位置": [1, 10]},
                    {"种类": ["供电桩"], "名": "桩A", "位置": [1, 14]},
                ],
                "开局": [],
            },
            pins=[
                {"id": 0, "index": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "口坐标": 11, "位置": [0, 11], "外邻格": [-1, 11], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
                {"id": 99, "index": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 11, "位置": [3, 11], "外邻格": [4, 11], "本侧件": "精炼炉", "非运输顶线": True, "桥顶线": False},
            ],
            poles=[(1, 14)],
            new_poles=[(1, 14)],
            occupied_cells={(0, 11)} | {(gx, gy) for gx in range(1, 4) for gy in range(10, 13)} | {(1, 14), (2, 14), (1, 15), (2, 15)},
            exposed_ports=[
                {"格": [0, 11], "边": "左", "出": False, "外邻格": [-1, 11], "种类": "传送带"},
                {"格": [3, 11], "边": "右", "出": True, "外邻格": [4, 11], "种类": "精炼炉"},
            ],
            nets=[],
            bodies=[],
        )

        wit_b_bad = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    {"种类": ["制造", "粉碎机", "右"], "名": "碎B", "位置": [4, 10]},
                    *[{"种类": ["传送带", "左", "右"], "位置": [x, 11]} for x in range(7, 10)],
                ],
                "开局": [],
            },
            pins=[
                {"id": 99, "index": 0, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "口坐标": 11, "位置": [4, 11], "外邻格": [3, 11], "本侧件": "粉碎机", "非运输顶线": True, "桥顶线": False},
                {"id": 1, "index": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "口坐标": 11, "位置": [9, 11], "外邻格": [10, 11], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
            ],
            poles=[],
            new_poles=[],
            occupied_cells={(gx, gy) for gx in range(4, 7) for gy in range(10, 13)} | {(7, 11), (8, 11), (9, 11)},
            exposed_ports=[
                {"格": [4, 11], "边": "左", "出": False, "外邻格": [3, 11], "种类": "粉碎机"},
                {"格": [9, 11], "边": "右", "出": True, "外邻格": [10, 11], "种类": "传送带"},
            ],
            nets=[],
            bodies=[],
        )
        wit_b_fixed = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    {"种类": ["传送带", "左", "右"], "位置": [4, 11]},
                    {"种类": ["制造", "粉碎机", "右"], "名": "碎B", "位置": [5, 10]},
                    {"种类": ["传送带", "左", "右"], "位置": [8, 11]},
                    {"种类": ["传送带", "左", "右"], "位置": [9, 11]},
                    {"种类": ["供电桩"], "名": "桩B", "位置": [6, 14]},
                ],
                "开局": [],
            },
            pins=[
                {"id": 99, "index": 0, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "口坐标": 11, "位置": [4, 11], "外邻格": [3, 11], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
                {"id": 1, "index": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "口坐标": 11, "位置": [9, 11], "外邻格": [10, 11], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
            ],
            poles=[(6, 14)],
            new_poles=[(6, 14)],
            occupied_cells={(4, 11), (8, 11), (9, 11)} | {(gx, gy) for gx in range(5, 8) for gy in range(10, 13)} | {(6, 14), (7, 14), (6, 15), (7, 15)},
            exposed_ports=[
                {"格": [4, 11], "边": "左", "出": False, "外邻格": [3, 11], "种类": "传送带"},
                {"格": [9, 11], "边": "右", "出": True, "外邻格": [10, 11], "种类": "传送带"},
            ],
            nets=[],
            bodies=[],
        )

        links, _ = extract_internal_links([q_a, q_b])
        self.assertEqual(len(detect_dual_nontransport_mouth_conflicts([q_a, q_b], [wit_a, wit_b_bad], links)), 1)

        def _fake_leaf(q_sub: dict, *a, **kw) -> _FakeLeafResult:
            if q_sub["框"][0] == 0:
                if [3, 11, "右"] in q_sub["边界规则"].get("forbid_mouth_cells", []):
                    return _FakeLeafResult("INFEASIBLE", [], proven_infeasible=True)
                return _FakeLeafResult("FEASIBLE", [wit_a])
            if [4, 11, "左"] in q_sub["边界规则"].get("forbid_mouth_cells", []):
                return _FakeLeafResult("FEASIBLE", [wit_b_fixed])
            return _FakeLeafResult("FEASIBLE", [wit_b_bad])

        lib = CutLibrary()
        res = solve_and_join_children(
            parent_q,
            [q_a, q_b],
            cut_library=lib,
            solve_leaf_fn=_fake_leaf,
            budget_s=5.0,
        )
        self.assertEqual(res.status, "FEASIBLE", msg=f"notes={res.notes}")
        self.assertEqual(len(lib), 0)
        self.assertTrue(any("消解双侧非运输口顶脸" in n for n in res.notes))

    def test_unexpected_contact_cycle_and_pole_conflict_detectors(self) -> None:
        q_a = _base_q(
            [0, 0, 5, 5],
            {"炼蓝铁块": 1},
            pins=[
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [1, 1], "格": 1},
                {"id": 2, "边": "右", "向": "进", "货": "蓝铁块", "速": 20, "段": [3, 3], "格": 3},
            ],
        )
        q_b = _base_q(
            [5, 0, 5, 5],
            {},
            pins=[
                {"id": 1, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "段": [1, 1], "格": 1},
                {"id": 2, "边": "左", "向": "出", "货": "蓝铁块", "速": 20, "段": [3, 3], "格": 3},
            ],
        )
        links, _ = extract_internal_links([q_a, q_b])

        w_a = _FallbackWitness(
            manifest={"版本": 1, "施工": [{"种类": ["制造", "精炼炉", "右"], "名": "炉", "位置": [0, 0]}], "开局": []},
            pins=[
                {"id": 1, "index": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 1, "位置": [4, 1], "外邻格": [5, 1]},
                {"id": 2, "index": 1, "边": "右", "向": "进", "货": "蓝铁块", "速": 20, "口坐标": 3, "位置": [4, 3], "外邻格": [5, 3]},
            ],
            poles=[(2, 3), (4, 1)],
            new_poles=[(2, 3), (4, 1)],
            occupied_cells={(0, 0), (2, 3), (3, 3), (2, 4), (3, 4), (4, 1), (5, 1), (4, 2), (5, 2)},
            exposed_ports=[
                {"格": [4, 2], "边": "右", "出": True, "外邻格": [5, 2], "种类": "桥接器"},
            ],
            nets=[{"路径": [[5, 3], [4, 3], [4, 1], [5, 1]]}],
            bodies=[],
        )
        w_b = _FallbackWitness(
            manifest={"版本": 1, "施工": [], "开局": []},
            pins=[
                {"id": 1, "index": 0, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "口坐标": 1, "位置": [5, 1], "外邻格": [4, 1]},
                {"id": 2, "index": 1, "边": "左", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 3, "位置": [5, 3], "外邻格": [4, 3]},
            ],
            poles=[],
            new_poles=[],
            occupied_cells={(5, 1), (5, 2), (5, 3)},
            exposed_ports=[
                {"格": [5, 2], "边": "左", "出": False, "外邻格": [4, 2], "种类": "粉碎机"},
            ],
            nets=[{"路径": [[4, 1], [5, 1], [5, 3], [4, 3]]}],
            bodies=[],
        )

        unexp = detect_unexpected_seam_contacts([q_a, q_b], [w_a, w_b], links)
        self.assertEqual(len(unexp), 1)
        self.assertEqual(unexp[0]["kind"], "unexpected_seam_contact")

        cycles = detect_cross_block_transport_cycles([q_a, q_b], [w_a, w_b], links)
        self.assertGreaterEqual(len(cycles), 1)

        parent_q = _base_q([0, 0, 10, 5], {"炼蓝铁块": 1})
        surviving, p_conf = resolve_shared_poles_or_conflicts(parent_q, [q_a, q_b], [w_a, w_b])
        self.assertEqual(surviving, [(2, 3)])
        self.assertEqual(p_conf, [])


class TestAcceptStrictGateAndLexicographicBound(unittest.TestCase):
    def test_lexicographic_pruning_section_1_4(self) -> None:
        incumbent = (1092, 21)
        self.assertFalse(can_prune_by_bound(1092, 28, incumbent))
        self.assertTrue(can_prune_by_bound(1092, 21, incumbent))
        self.assertTrue(can_prune_by_bound(1091, 33, incumbent))
        self.assertFalse(can_prune_by_bound(500, 10, (0, 0)))

        er = compute_max_valid_empty_rect([[0, 0, 70, 50], [0, 50, 40, 20]], 70, 70)
        self.assertEqual(er, [40, 50, 30, 20])
        self.assertEqual(rect_score(er), (600, 20))

    def test_strict_ip_check_and_joint_probe_rejection(self) -> None:
        good_ip = {
            "组装": "通过(10件)",
            "缺电单位": [],
            "开局后零干预": {"达标": True},
            "堵满后放开": [
                {"堵法": m, "堵住": {"堵住步数": s}, "放开后": {"达标": True}}
                for m in ("仓库满", "储存箱仓储模式")
                for s in (4000, 40000)
            ],
            "离线重建": [
                {"先后": order, "结果": {"达标": True}}
                for order in ("原序", "倒序", "随机", "随机", "随机", "随机")
            ],
        }
        ok, reasons = validate_ip_check_report(good_ip, "电池")
        self.assertTrue(ok, msg=str(reasons))

        bad_jam_ip = copy.deepcopy(good_ip)
        bad_jam_ip["堵满后放开"][3]["放开后"]["达标"] = False
        ok_jam, reasons_jam = validate_ip_check_report(bad_jam_ip, "电池")
        self.assertFalse(ok_jam)
        self.assertTrue(any("堵满后放开" in r for r in reasons_jam))

        bad_reb_ip = copy.deepcopy(good_ip)
        bad_reb_ip["离线重建"][5]["结果"]["达标"] = False
        ok_reb, reasons_reb = validate_ip_check_report(bad_reb_ip, "胶囊")
        self.assertFalse(ok_reb)
        self.assertTrue(any("离线重建" in r for r in reasons_reb))

        good_joint = {
            "首测": {"通过": True},
            "堵仓": [
                {"堵仓": b, "步": s, "放开后": {"通过": True}}
                for b in ([True, True], [True, False], [False, True])
                for s in (4000, 40000)
            ],
            "通过": True,
        }
        ok_j, _ = validate_joint_probe_report(good_joint)
        self.assertTrue(ok_j)

        bad_joint = copy.deepcopy(good_joint)
        bad_joint["堵仓"][3]["放开后"]["通过"] = False
        ok_jb, r_jb = validate_joint_probe_report(bad_joint)
        self.assertFalse(ok_jb)
        self.assertTrue(len(r_jb) >= 1)

    def test_219_skip_dynamic_never_sets_certified_lower_bound(self) -> None:
        cfg = SolverConfig(
            verify_full_dynamic=False,
            root_decide_facilities=False,
            facility_policy=FacilityPolicy(
                storage_policy=StoragePolicy.CORE_DIRECT_0,
                wall_policy=WallPolicy.FIXED_SPEC,
            ),
        )
        best_L, best_res, trace = optimize_219_empty_rect(
            candidate_rects=[[56, 0, 14, 14], [60, 0, 10, 10]],
            config=cfg,
            per_candidate_budget_s=0.3,
            initial_lower_bound=(144, 12),
            solve_leaf_fn=lambda *a, **kw: _FakeLeafResult("UNKNOWN"),
            prove_relaxed_fn=lambda *a, **kw: False,
        )
        self.assertEqual(best_L, (144, 12))
        self.assertIsNone(best_res)
        self.assertIn("status", trace[1])
        self.assertFalse(trace[1]["certified"])


class TestRecursiveSliderLoopAndHygiene(unittest.TestCase):
    def test_real_full_stack_slider_partition_leaf_seam_and_endfield_sim(self) -> None:
        """全栈真引擎联调：upper.propose_partition + leaf.solve_leaf + seam.solve_and_join_children + CutLibrary + endfield-sim！"""
        # 构造一个 8x6 含 2 台串联机器的子块基准题，显式指定 root_k=2 走真实两块切分、
        # 真实 leaf.solve_leaf（含 SHARED_RELAXED_CUT 骑线共享供电桩）、真实 seam 对口与真实 endfield-sim 核验！
        q_two = _base_q(
            [10, 10, 8, 6],
            {"炼蓝铁块": 1, "碎蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 15], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [10, 15], "格": None},
            ],
            power_mode="self_contained",
        )
        lib = CutLibrary()
        res = solve_contract(
            q_two,
            config=SolverConfig(
                power_policy=PowerPolicy.SHARED_RELAXED_CUT,
                interface_policy=InterfacePolicy.PARALLEL_POOL_JOIN,
                workers=2,
            ),
            cut_library=lib,
            budget_s=10.0,
            root_k=2,
        )
        self.assertEqual(res.status, "FEASIBLE", msg=f"history={res.history}")
        self.assertTrue(res.certified)
        self.assertIsNotNone(res.report)
        self.assertTrue(res.report.passed)
        self.assertTrue(res.report.powered_ok)

        # 同时验证：当单块直解故意返回 UNKNOWN 时，自动下拨滑块 C 切分并用真实 leaf.solve_leaf 解出子块合拢！
        from 重写.leaf import solve_leaf as real_solve_leaf

        def _timeout_on_2_else_real(q_sub: dict, budget_s: float, **kw):
            if sum(q_sub.get("规格", {}).values()) >= 2:
                return _FakeLeafResult("UNKNOWN")
            return real_solve_leaf(q_sub, budget_s, **kw)

        lib_unk = CutLibrary()
        res_slider = solve_contract(
            q_two,
            config=SolverConfig(
                power_policy=PowerPolicy.SHARED_RELAXED_CUT,
                interface_policy=InterfacePolicy.PARALLEL_POOL_JOIN,
                workers=2,
            ),
            cut_library=lib_unk,
            budget_s=10.0,
            solve_leaf_fn=_timeout_on_2_else_real,
            prove_relaxed_fn=lambda *a, **kw: False,
        )
        self.assertEqual(res_slider.status, "FEASIBLE", msg=f"history={res_slider.history}")
        self.assertTrue(res_slider.certified)
        for cid, rule in lib_unk.rules.items():
            self.assertTrue(cold_reverify_rule(rule), msg=f"cut {cid} failed cold reverify")

    def test_wrapper_cli_and_owned_files_hygiene_zero_forbidden_strings(self) -> None:
        repo_root = Path(__file__).resolve().parents[4]
        wrapper = repo_root / "求解器" / "分块法" / "重写" / "运行"
        self.assertTrue(os.access(wrapper, os.X_OK))

        proc = subprocess.run(
            [str(wrapper), "--help"],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=True,
        )
        self.assertIn("--power-policy", proc.stdout)
        self.assertIn("--interface-policy", proc.stdout)
        self.assertIn("--storage-policy", proc.stdout)

        owned_rel = [
            "运行",
            "cuts.py",
            "seam.py",
            "accept.py",
            "solver.py",
            "用法.md",
            "tests/test_loop.py",
        ]
        rewrite_dir = repo_root / "求解器" / "分块法" / "重写"
        username = Path.home().name
        sys_tmp_re = re.compile(r"(?<![A-Za-z0-9_\u4e00-\u9fff])/" + "tmp" + r"(?![A-Za-z0-9_])")
        forbidden_tokens = [
            "/" + "home" + "/",
            username,
            "unittest." + "mock",
            "mock." + "patch",
            "SIG" + "ALRM",
            "from " + "迭代",
            "import " + "迭代",
            "滑块" + "多块",
            "松绑" + "两级",
            "消融" + "宽割",
            "预表" + "合拢",
        ]
        for rel in owned_rel:
            p = rewrite_dir / rel
            self.assertTrue(p.is_file(), msg=f"缺少交付文件: {p}")
            text = p.read_text(encoding="utf-8")
            self.assertIsNone(sys_tmp_re.search(text), msg=f"文件 {rel} 命中系统临时根字面量")
            for tok in forbidden_tokens:
                self.assertNotIn(tok, text, msg=f"文件 {rel} 命中禁用词 {tok!r}")


class TestPreemptibleCheckpointAndResume(unittest.TestCase):
    def test_pruned_colliding_pole_not_readded_in_merged_manifest(self) -> None:
        """回归验证 #21：Step P1 剔除的冗余跨界冲突桩绝不在 merge_witnesses_to_parent 中死灰复燃！"""
        parent_q = _base_q(
            [0, 10, 10, 6],
            {"炼蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [11, 11], "格": 11},
            ],
            power_mode="self_contained",
        )
        q_left = _base_q(
            [0, 10, 6, 6],
            {"炼蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                {"id": 50, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [11, 11], "格": 11},
            ],
        )
        q_right = _base_q(
            [6, 10, 4, 6],
            {},
            pins=[
                {"id": 50, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "段": [11, 11], "格": 11},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [11, 11], "格": 11},
            ],
        )

        # 左块同时挂了安全桩 (1, 14) 与撞上右块 (6, 11) 传送带的冗余跨界桩 (5, 11)！
        wit_l = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    {"种类": ["传送带", "左", "右"], "位置": [0, 11]},
                    {"种类": ["制造", "精炼炉", "右"], "名": "炉", "位置": [1, 10]},
                    {"种类": ["传送带", "左", "右"], "位置": [4, 11]},
                    {"种类": ["传送带", "左", "右"], "位置": [5, 11]},
                    {"种类": ["供电桩"], "名": "好桩", "位置": [1, 14]},
                    {"种类": ["供电桩"], "名": "冗余撞带坏桩", "位置": [5, 11]},
                ],
                "开局": [],
            },
            pins=[
                {"id": 0, "index": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "口坐标": 11, "位置": [0, 11], "外邻格": [-1, 11], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
                {"id": 50, "index": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 11, "位置": [5, 11], "外邻格": [6, 11], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
            ],
            poles=[(1, 14), (5, 11)],
            new_poles=[(1, 14), (5, 11)],
            occupied_cells={(0, 11), (4, 11), (5, 11)}
            | {(gx, gy) for gx in range(1, 4) for gy in range(10, 13)}
            | {(1, 14), (2, 14), (1, 15), (2, 15)}
            | {(5, 11), (6, 11), (5, 12), (6, 12)},
            exposed_ports=[
                {"格": [0, 11], "边": "左", "出": False, "外邻格": [-1, 11], "种类": "传送带"},
                {"格": [5, 11], "边": "右", "出": True, "外邻格": [6, 11], "种类": "传送带"},
            ],
            nets=[],
            bodies=[],
        )
        wit_r = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    *[{"种类": ["传送带", "左", "右"], "位置": [x, 11]} for x in range(6, 10)],
                ],
                "开局": [],
            },
            pins=[
                {"id": 50, "index": 0, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "口坐标": 11, "位置": [6, 11], "外邻格": [5, 11], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
                {"id": 1, "index": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 11, "位置": [9, 11], "外邻格": [10, 11], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
            ],
            poles=[],
            new_poles=[],
            occupied_cells={(6, 11), (7, 11), (8, 11), (9, 11)},
            exposed_ports=[
                {"格": [6, 11], "边": "左", "出": False, "外邻格": [5, 11], "种类": "传送带"},
                {"格": [9, 11], "边": "右", "出": True, "外邻格": [10, 11], "种类": "传送带"},
            ],
            nets=[],
            bodies=[],
        )

        lib = CutLibrary()
        res = solve_and_join_children(
            parent_q,
            [q_left, q_right],
            cut_library=lib,
            solve_leaf_fn=lambda q_in, *a, **kw: _FakeLeafResult(
                "FEASIBLE", [wit_l if q_in["框"][0] == 0 else wit_r]
            ),
            budget_s=4.0,
        )
        self.assertEqual(res.status, "FEASIBLE", msg=f"notes={res.notes}")
        poles_in_manifest = [
            tuple(r["位置"])
            for r in res.witness.manifest["施工"]
            if r["种类"][0] == "供电桩"
        ]
        self.assertEqual(poles_in_manifest, [(1, 14)])
        self.assertNotIn((6, 12), res.witness.occupied_cells)

    def test_torn_jsonl_crash_self_healing_and_scan_44_resume(self) -> None:
        """验证强杀导致的半截 cuts.jsonl / progress.jsonl 残尾自动原子修复，且 --resume 跳过已完成外轮并复用割库！"""
        from 重写.solver import scan_44_widths

        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            run_dir = Path(td) / "ckpt_run"
            lib1 = CutLibrary.from_run_dir(run_dir, resume=False)
            # 写入一条真实 L1 宽割
            q_dead = _base_q([0, 0, 8, 2], {"炼蓝铁块": 1})
            st, rule = lib1.l1_screen(q_dead)
            self.assertEqual(st, "INFEASIBLE")
            self.assertIsNotNone(rule)
            n_cuts_initial = len(lib1)
            lib1.close()

            # 模拟进程在写下一条 JSONL 半途被 SIGKILL 强杀（文件末尾留下无换行符的残缺 JSON 碎片）
            cuts_jsonl = run_dir / "cuts.jsonl"
            with open(cuts_jsonl, "ab") as f:
                f.write(b'{"id":"torn_crash_fragment","kind":"L1","rule":{"w":')

            # 用 resume=True 重新加载：必须 100% 恢复已提交宽割、剥离残尾并以换行符干净收尾，且后续新割正常追加！
            lib2 = CutLibrary.from_run_dir(run_dir, resume=True)
            self.assertEqual(len(lib2), n_cuts_initial)
            self.assertTrue(cuts_jsonl.read_bytes().endswith(b"\n"))
            self.assertTrue(len(lib2.violated_by(_base_q([4, 4, 2, 12], {"碎蓝铁块": 1}))) >= 1)
            lib2.close()

            # 测试 scan_44_widths 中途断点续跑：第 1 次先跑 36:35，第 2 次 --resume 扩展跑 36:34，验证 36/35 零重复求解！
            called_widths: list[int] = []

            def _fast_stub_leaf(q_sub: dict, *a, **kw) -> _FakeLeafResult:
                called_widths.append(int(q_sub["框"][2]))
                return _FakeLeafResult("UNKNOWN")

            cfg_first = SolverConfig(
                run_dir=run_dir,
                resume=True,  # 保留上面已落盘的 cuts.jsonl
                max_recursion_depth=0,
            )
            out1 = scan_44_widths(
                start_w=36,
                min_w=35,
                config=cfg_first,
                per_width_budget_s=0.2,
                solve_leaf_fn=_fast_stub_leaf,
                prove_relaxed_fn=lambda *a, **kw: False,
            )
            self.assertEqual([r["width"] for r in out1["records"]], [36, 35])
            self.assertEqual(called_widths, [36, 35])
            self.assertTrue((run_dir / "state.json").is_file())
            self.assertTrue((run_dir / "progress.jsonl").is_file())

            # 模拟 progress.jsonl 末尾同样遭遇强杀残行
            with open(run_dir / "progress.jsonl", "ab") as f:
                f.write(b'{"phase":"scan_44_width","width":34')

            called_widths.clear()
            cfg_resume = SolverConfig(
                run_dir=run_dir,
                resume=True,
                max_recursion_depth=0,
            )
            out2 = scan_44_widths(
                start_w=36,
                min_w=34,
                config=cfg_resume,
                per_width_budget_s=0.2,
                solve_leaf_fn=_fast_stub_leaf,
                prove_relaxed_fn=lambda *a, **kw: False,
            )
            # 36 与 35 必须直接从检查点跳过（resumed=True），仅实际求解新增的 w=34！
            self.assertEqual(called_widths, [34])
            self.assertTrue(out2["records"][0]["resumed"])
            self.assertTrue(out2["records"][1]["resumed"])
            self.assertFalse(out2["records"][2]["resumed"])
            self.assertGreaterEqual(out2["total_cuts"], n_cuts_initial)

    def test_cli_run_dir_and_resume_roundtrip(self) -> None:
        """真实子进程调用 ./求解器/分块法/重写/运行 测试 --contract + --run-dir 落盘与 --resume 瞬时恢复！"""
        import json

        repo_root = Path(__file__).resolve().parents[4]
        wrapper = repo_root / "求解器" / "分块法" / "重写" / "运行"
        tmp_root = safe_tmpdir()

        with TemporaryDirectory(dir=str(tmp_root)) as td:
            td_path = Path(td)
            contract_file = td_path / "mini_contract.json"
            ckpt_dir = td_path / "cli_ckpt"

            # 单台精炼炉小契约：走真实 leaf.py + 真实 endfield-sim 验收 + best/ 原子落盘！
            q_mini = _base_q(
                [10, 10, 6, 6],
                {"炼蓝铁块": 1},
                pins=[
                    {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 15], "格": None},
                    {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 15], "格": None},
                ],
                power_mode="self_contained",
            )
            contract_file.write_text(json.dumps(q_mini, ensure_ascii=False), encoding="utf-8")

            p1 = subprocess.run(
                [
                    str(wrapper),
                    "--contract",
                    str(contract_file),
                    "--run-dir",
                    str(ckpt_dir),
                    "--budget",
                    "8",
                    "--workers",
                    "2",
                    "--json",
                ],
                capture_output=True,
                text=True,
                timeout=30.0,
                check=True,
            )
            d1 = json.loads(p1.stdout)
            self.assertEqual(d1["status"], "FEASIBLE")
            self.assertTrue(d1["certified"])
            self.assertFalse(d1["resumed"])
            self.assertTrue((ckpt_dir / "best" / "清单.json").is_file())
            self.assertTrue((ckpt_dir / "best" / "meta.json").is_file())
            self.assertTrue((ckpt_dir / "state.json").is_file())

            # 第二次加 --resume：应直接从 ckpt_dir/best 恢复（resumed=True）！
            p2 = subprocess.run(
                [
                    str(wrapper),
                    "--contract",
                    str(contract_file),
                    "--run-dir",
                    str(ckpt_dir),
                    "--resume",
                    "--budget",
                    "8",
                    "--workers",
                    "2",
                    "--json",
                ],
                capture_output=True,
                text=True,
                timeout=20.0,
                check=True,
            )
            d2 = json.loads(p2.stdout)
            self.assertEqual(d2["status"], "FEASIBLE")
            self.assertTrue(d2["certified"])
            self.assertTrue(d2["resumed"])


if __name__ == "__main__":
    unittest.main()
