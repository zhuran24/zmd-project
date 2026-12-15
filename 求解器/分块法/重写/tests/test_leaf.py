"""`重写/leaf.py` 与底层 `精确块`、`下层` 新能力及完备性单元测试。"""

from __future__ import annotations

import unittest

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from 重写.accept import run_simulator_check, safe_tmpdir
from 重写.leaf import (
    LeafResult,
    LeafWitness,
    _build_leaf_witness,
    _check_entry_arith_l1_plus_infeasible,
    _clean_raw_nets_bfs,
    _relocate_exterior_poles_to_free_interior,
    _try_heuristic_lower,
    prove_relaxation_infeasible,
    q_to_block_problem,
    solve_leaf,
    verify_leaf_contract_in_memory,
)
from 重写.cuts import CutLibrary, cold_reverify_rule
from 重写.seam import solve_and_join_children
from 重写.spec import (
    FacilityPolicy,
    InterfacePolicy,
    PowerPolicy,
    default_boundary_rules,
    default_power_spec,
    make_problem,
    normalize_contract,
)


def _base_q(
    frame: list[int],
    specs: dict[str, int],
    pins: list[dict],
    *,
    boxes: list[dict] | None = None,
    walls: list[dict] | None = None,
    core: dict | None = None,
    empty: list[list[int]] | None = None,
    power_mode: str = "relaxed_shared_pool",
    fixed_poles: list[list[int]] | None = None,
    forbidden_poles: list[list[int]] | None = None,
    direct_mode: str = "both",
    allow_boundary_bridge: bool = True,
    allow_product_merge: bool = False,
    half_leaf_three_way: bool = True,
    forbid_mouth_cells: list[list] | None = None,
) -> dict:
    return {
        "根框": [70, 70],
        "框": frame,
        "规格": specs,
        "成品箱": boxes or [],
        "墙口": walls or [],
        **({"核心": core} if core is not None else {}),
        "空地": empty or [],
        "过界带": pins,
        "供电": {
            "mode": power_mode,
            "fixed_poles": fixed_poles or [],
            "forbidden_poles": forbidden_poles or [],
        },
        "边界规则": {
            "direct_mode": direct_mode,
            "allow_boundary_bridge": allow_boundary_bridge,
            "allow_product_merge": allow_product_merge,
            "half_leaf_three_way": half_leaf_three_way,
            "forbid_mouth_cells": forbid_mouth_cells or [],
        },
    }


class TestLeafEngines(unittest.TestCase):
    def test_dual_direct_3x3_machine_in_3x3_frame(self) -> None:
        """双侧顶线：3x3 精炼炉直接摆进 3x3 框（0 运输带格，框外共享供电桩覆盖）。"""
        pins = [
            {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [20, 22], "格": None},
            {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [20, 22], "格": None},
        ]
        # 1) direct_mode="out_only" 时接货侧必占带，3x3 装不下，严格证无解
        q_out_only = _base_q(
            [20, 20, 3, 3],
            {"炼蓝铁块": 1},
            pins,
            power_mode="relaxed_ignore",
            direct_mode="out_only",
        )
        res_bad = solve_leaf(q_out_only, budget_s=5.0, max_witnesses=1, workers=2)
        self.assertEqual(res_bad.status, "INFEASIBLE")
        self.assertTrue(res_bad.proven_infeasible)

        # 2) direct_mode="both" + relaxed_shared_pool 时可摆出且选框外 12x12 桩
        q_both = _base_q(
            [20, 20, 3, 3],
            {"炼蓝铁块": 1},
            pins,
            power_mode="relaxed_shared_pool",
            direct_mode="both",
        )
        res_ok = solve_leaf(q_both, budget_s=5.0, max_witnesses=3, workers=2)
        self.assertEqual(res_ok.status, "FEASIBLE")
        self.assertFalse(res_ok.proven_infeasible)
        self.assertGreaterEqual(len(res_ok.witnesses), 2)
        w0 = res_ok.witnesses[0]
        chk = verify_leaf_contract_in_memory(q_both, w0)
        self.assertTrue(chk["通过"])
        self.assertEqual(chk["运输格"], 0)
        self.assertTrue(all(p["非运输顶线"] for p in w0.pins))
        self.assertFalse(prove_relaxation_infeasible(q_both, budget_s=3.0))

    def test_w1_wall_port_strip_and_y0_top_wall_core(self) -> None:
        """w=1 左墙取货口直出窄条，以及 Y=0 贴上墙核心 + gap=0 跨缝直出直收。"""
        q_wall = _base_q(
            [0, 15, 1, 3],
            {},
            [{"id": 0, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [15, 17], "格": None}],
            walls=[{"边": "左", "起": 15, "矿": "蓝铁矿"}],
            power_mode="self_contained",
            direct_mode="both",
        )
        res_w = solve_leaf(q_wall, budget_s=5.0, max_witnesses=1, workers=1)
        self.assertEqual(res_w.status, "FEASIBLE")
        self.assertEqual(res_w.witnesses[0].pins[0]["口坐标"], 16)
        self.assertTrue(res_w.witnesses[0].pins[0]["非运输顶线"])

        # 9x9 核心在 [20, 0] 贴基地上墙（取货轴="左右"，上边存货边贴外墙不用，下边存货边跨缝直收成品，左右边跨缝直出矿）
        q_core = _base_q(
            [20, 0, 9, 9],
            {},
            [
                {"id": 0, "边": "左", "向": "出", "货": "源矿", "速": 20, "段": [0, 8], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [0, 8], "格": None},
                {"id": 2, "边": "下", "向": "进", "货": "高容谷地电池", "速": 4, "段": [20, 28], "格": None},
            ],
            core={
                "左上": [20, 0],
                "取货轴": "左右",
                "出矿": [{"边": "左", "矿": "源矿", "数": 1}, {"边": "右", "矿": "蓝铁矿", "数": 1}],
                "收货": [{"货": "高容谷地电池", "速": 4, "数": 1}],
            },
            power_mode="self_contained",
            direct_mode="both",
        )
        res_c = solve_leaf(q_core, budget_s=5.0, max_witnesses=2, workers=2)
        self.assertEqual(res_c.status, "FEASIBLE")
        self.assertEqual(verify_leaf_contract_in_memory(q_core, res_c.witnesses[0])["运输格"], 0)

    def test_forbid_mouth_cells_and_straddling_fixed_pole(self) -> None:
        """forbid_mouth_cells 禁顶格 + fixed_shared 骑分界线 2x2 桩 + forbidden_poles。"""
        # 4x3 框，左边 3 个格位全部禁非运输口顶线 -> 机器必须退到 x=21..23，左边 x=20 放 1 格传送带
        forbids = [[20, 20, "左"], [20, 21, "左"], [20, 22, "左"]]
        # 同时在右上角放一颗骑线固定桩 [23, 19]（占框内 (23, 20)？不，机器在 21..23,20..22，所以骑线桩放 [19, 19] 占框内 (20, 20)）
        q = _base_q(
            [20, 20, 4, 3],
            {"炼蓝铁块": 1},
            [
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [21, 22], "格": 21},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [20, 22], "格": None},
            ],
            power_mode="fixed_shared",
            fixed_poles=[[19, 19]],  # 骑线桩占 (19,19),(20,19),(19,20),(20,20)，其中 (20,20) 在框内！
            direct_mode="both",
            forbid_mouth_cells=forbids,
        )
        res = solve_leaf(q, budget_s=5.0, max_witnesses=1, workers=2)
        self.assertEqual(res.status, "FEASIBLE")
        w0 = res.witnesses[0]
        self.assertFalse(w0.pins[0]["非运输顶线"])
        self.assertEqual(w0.pins[0]["本侧件"], "传送带")
        self.assertIn((20, 20), w0.occupied_cells)
        self.assertIn((19, 19), w0.poles)

    def test_boundary_bridge_toggle(self) -> None:
        """公共边双轴桥开关：2x3 纯走廊块十字交叉且左边界必架桥。"""
        # 1x3 框 [20, 20, 1, 3]：上->下 源矿，左->右 蓝铁矿，必须在 (20, 21) 边界格架双轴桥！
        pins = [
            {"id": 0, "边": "上", "向": "进", "货": "源矿", "速": 20, "段": [20, 20], "格": 20},
            {"id": 1, "边": "下", "向": "出", "货": "源矿", "速": 20, "段": [20, 20], "格": 20},
            {"id": 2, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [21, 21], "格": 21},
            {"id": 3, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [21, 21], "格": 21},
        ]
        q_no_br = _base_q([20, 20, 1, 3], {}, pins, allow_boundary_bridge=False)
        r_no = solve_leaf(q_no_br, budget_s=5.0, workers=1)
        self.assertEqual(r_no.status, "INFEASIBLE")
        self.assertTrue(r_no.proven_infeasible)

        q_br = _base_q([20, 20, 1, 3], {}, pins, allow_boundary_bridge=True)
        r_yes = solve_leaf(q_br, budget_s=5.0, workers=1)
        self.assertEqual(r_yes.status, "FEASIBLE")
        w0 = r_yes.witnesses[0]
        self.assertTrue(w0.pins[2]["桥顶线"])
        self.assertTrue(any(ep["种类"] == "桥接器" and not ep["已申报"] for ep in w0.exposed_ports))

    def test_multi_empty_rects_storage_box_three_way_and_junctions(self) -> None:
        """多空矩形、无线协议储存箱、砂叶半载粉碎三口 [10,10,10] 与块内 1x1 分流/汇流器。"""
        # 1) 砂叶半载粉碎 [10,10,10] + 跨块进 20 砂叶经 1x1 分流器供半载采种(10) + 半载粉碎(10)
        q_split = _base_q(
            [15, 15, 10, 9],
            {"砂叶半载采种": 1, "砂叶半载粉碎": 1},
            [
                {"id": 0, "边": "左", "向": "进", "货": "砂叶", "速": 20, "段": [15, 23], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "砂叶种子", "速": 20, "段": [15, 23], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "砂叶粉末", "速": 10, "段": [15, 23], "格": None},
                {"id": 3, "边": "右", "向": "出", "货": "砂叶粉末", "速": 10, "段": [15, 23], "格": None},
                {"id": 4, "边": "下", "向": "出", "货": "砂叶粉末", "速": 10, "段": [15, 24], "格": None},
            ],
            empty=[[15, 15, 2, 2], [23, 22, 2, 2]],
            power_mode="self_contained",
            half_leaf_three_way=True,
        )
        res_s = solve_leaf(q_split, budget_s=10.0, max_witnesses=1, workers=2)
        self.assertEqual(res_s.status, "FEASIBLE")
        w_s = res_s.witnesses[0]
        self.assertTrue(
            any(u["种类"][0] == "分流器" for u in w_s.manifest["施工"])
        )
        verify_leaf_contract_in_memory(q_split, w_s)

        # 2) 协议储存箱无线入库 + allow_product_merge 汇流
        q_box = _base_q(
            [20, 20, 7, 7],
            {},
            [
                {"id": 0, "边": "左", "向": "进", "货": "高容谷地电池", "速": 4, "段": [20, 26], "格": None},
                {"id": 1, "边": "左", "向": "进", "货": "高容谷地电池", "速": 4, "段": [20, 26], "格": None},
                {"id": 2, "边": "左", "向": "进", "货": "高容谷地电池", "速": 4, "段": [20, 26], "格": None},
            ],
            boxes=[{"品": "高容谷地电池", "带": [("高容谷地电池", 12)]}],
            power_mode="self_contained",
            allow_product_merge=True,
        )
        res_b = solve_leaf(q_box, budget_s=10.0, max_witnesses=1, workers=2)
        self.assertEqual(res_b.status, "FEASIBLE")
        w_b = res_b.witnesses[0]
        self.assertTrue(
            any(u["种类"][0] == "汇流器" for u in w_b.manifest["施工"])
        )
        self.assertTrue(
            any(u["种类"][0] == "协议储存箱" for u in w_b.manifest["施工"])
        )


    def test_n_gt_10_no_handcuff_exact_and_heuristic_18(self) -> None:
        """彻底废除 n > 10 手铐：11 台紧框直走 CP-SAT exact，18 台标准题走原生启发式并过 endfield-sim。"""
        # 1) 11 台 3x3 精炼炉装入 3x33=99 紧框（面积倍率 99/99 = 1.00 < 1.35，强制直走 CP-SAT exact）
        pins_11 = [
            {"id": i, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 42], "格": None}
            for i in range(11)
        ] + [
            {"id": 11 + i, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 42], "格": None}
            for i in range(11)
        ]
        q_11 = _base_q(
            [10, 10, 3, 33],
            {"炼蓝铁块": 11},
            pins_11,
            power_mode="relaxed_shared_pool",
            direct_mode="both",
        )
        res_11 = solve_leaf(q_11, budget_s=10.0, max_witnesses=1, workers=2)
        self.assertEqual(res_11.status, "FEASIBLE")
        self.assertEqual(res_11.engine, "exact")
        self.assertTrue(verify_leaf_contract_in_memory(q_11, res_11.witnesses[0])["通过"])

        # 2) 18 台标准题（make_problem("18")，26x18 松框）快速出多见证并过 endfield-sim 静态图面核验
        q_18 = make_problem("18", width=26, height=18, power_mode="self_contained")
        res_18 = solve_leaf(q_18, budget_s=6.0, max_witnesses=2, workers=2)
        self.assertEqual(res_18.status, "FEASIBLE")
        self.assertFalse(res_18.proven_infeasible)
        self.assertGreaterEqual(len(res_18.witnesses), 1)
        for wit in res_18.witnesses:
            self.assertTrue(verify_leaf_contract_in_memory(q_18, wit)["通过"])
        sim_rep = run_simulator_check(
            res_18.witnesses[0].manifest,
            zero_step=False,
            frame=q_18["框"],
            allow_outer_poles=False,
        )
        self.assertTrue(sim_rep.passed, sim_rep.reasons)
        self.assertTrue(sim_rep.powered_ok)

    def test_completeness_unknown_never_proven_infeasible_and_cut_reverify(self) -> None:
        """完备性红线：紧时限未解出必须返回 UNKNOWN (proven_infeasible=False)；真无解割通过单核冷重解。"""
        # 24 台标准题设紧框 20x16=320（面积倍率 320/264 = 1.21 < 1.35，直走 CP-SAT），极短预算必返回 UNKNOWN 而非假 INFEASIBLE
        q_tight_24 = make_problem("24", width=20, height=16, power_mode="relaxed_ignore")
        res_unk = solve_leaf(q_tight_24, budget_s=0.02, max_witnesses=1, workers=1)
        if res_unk.status != "FEASIBLE":
            self.assertEqual(res_unk.status, "UNKNOWN")
            self.assertFalse(res_unk.proven_infeasible)

        # 真无解子块写入 CutLibrary 并用 prove_relaxation_infeasible 冷重解复核通过
        lib = CutLibrary()
        q_infeas = _base_q(
            [10, 10, 3, 3],
            {"炼蓝铁块": 1},
            [
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 12], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 12], "格": None},
            ],
            power_mode="relaxed_shared_pool",
            direct_mode="out_only",
        )
        res_inf = solve_leaf(q_infeas, budget_s=3.0, max_witnesses=1, workers=1)
        self.assertEqual(res_inf.status, "INFEASIBLE")
        self.assertTrue(res_inf.proven_infeasible)
        rule = lib.record_infeasible(
            q_infeas,
            already_proven_relaxed=False,
            prove_fn=prove_relaxation_infeasible,
            power_scope="relaxed_ignore",
            budget_s=3.0,
        )
        self.assertIsNotNone(rule)
        self.assertTrue(cold_reverify_rule(rule, prove_fn=prove_relaxation_infeasible, timeout_s=3.0))

    def test_seam_join_dual_direct_and_shared_pole_endfield_sim_zero_step(self) -> None:
        """跨缝联调：双块双侧机器顶线 + 跨缝共享供电桩，自动发冲突割消解并通过 endfield-sim --走 0！"""
        # 闭合整厂父框 [0, 10, 17, 9]：
        # 左块 [0, 10, 4, 9]：左墙口@(0,10..12) 出蓝铁矿 -> 3x3 精炼炉（必在 x=1..3 顶右边界 x=3！）+ 跨缝共享供电桩
        # 右块 [4, 10, 13, 9]：接蓝铁块 -> 3x3 粉碎机 -> 9x9 协议核心@(8,10) 收蓝铁粉末
        wall_spec = [{"边": "左", "起": 10, "矿": "蓝铁矿"}]
        core_spec = {
            "左上": [8, 10],
            "取货轴": "上下",
            "出矿": [],
            "收货": [{"货": "蓝铁粉末", "速": 20, "数": 1}],
        }
        parent_q = _base_q(
            [0, 10, 17, 9],
            {"炼蓝铁块": 1, "碎蓝铁块": 1},
            [],
            walls=wall_spec,
            core=core_spec,
            power_mode="self_contained",
            direct_mode="both",
        )
        q_left = _base_q(
            [0, 10, 4, 9],
            {"炼蓝铁块": 1},
            [{"id": 7, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 18], "格": None}],
            walls=wall_spec,
            power_mode="relaxed_shared_pool",
            direct_mode="both",
        )
        q_right = _base_q(
            [4, 10, 13, 9],
            {"碎蓝铁块": 1},
            [{"id": 7, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "段": [10, 18], "格": None}],
            core=core_spec,
            power_mode="relaxed_shared_pool",
            direct_mode="both",
        )
        lib = CutLibrary()
        joined = solve_and_join_children(
            parent_q,
            [q_left, q_right],
            cut_library=lib,
            solve_leaf_fn=solve_leaf,
            prove_relaxed_fn=prove_relaxation_infeasible,
            interface_policy=InterfacePolicy.PARALLEL_POOL_JOIN,
            power_policy=PowerPolicy.SHARED_RELAXED_CUT,
            budget_s=15.0,
            max_witnesses=3,
            workers=2,
        )
        self.assertEqual(joined.status, "FEASIBLE", joined.notes)
        self.assertIsNotNone(joined.report)
        self.assertTrue(joined.report.passed, joined.report.reasons)
        self.assertTrue(joined.report.static_zero_ok)
        self.assertTrue(joined.report.powered_ok)

    def test_malformed_contracts_raise_value_error_never_fake_infeasible(self) -> None:
        """脏契约拦截：物料不守恒、单箱混收异种成品、外墙过界带一律抛 ValueError，绝不产假无解！"""
        q_unbalanced = _base_q(
            [10, 10, 3, 3],
            {"炼蓝铁块": 1},
            [{"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 12], "格": None}],
            direct_mode="out_only",
        )
        with self.assertRaises(ValueError):
            solve_leaf(q_unbalanced, budget_s=1.0)
        self.assertFalse(prove_relaxation_infeasible(q_unbalanced, budget_s=1.0))

        q_mixed_box = _base_q(
            [10, 10, 6, 6],
            {},
            [
                {"id": 0, "边": "左", "向": "进", "货": "高容谷地电池", "速": 4, "段": [10, 15], "格": None},
                {"id": 1, "边": "左", "向": "进", "货": "精选荞愈胶囊", "速": 4, "段": [10, 15], "格": None},
            ],
            boxes=[{"品": "高容谷地电池", "带": [("高容谷地电池", 4), ("精选荞愈胶囊", 4)]}],
        )
        with self.assertRaises(ValueError):
            solve_leaf(q_mixed_box, budget_s=1.0)

        q_outer_pin = _base_q(
            [0, 10, 5, 5],
            {},
            [
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 14], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [10, 14], "格": None},
            ],
        )
        with self.assertRaises(ValueError):
            solve_leaf(q_outer_pin, budget_s=1.0)


    def test_cpp_router_direct_l2_and_boundary_bridge_and_exact_cli(self) -> None:
        """原生下层 C++ router (l==2 双侧顶线 + 公共边双轴桥) 与 精确块 CLI 新开关回归。"""
        # 1) C++ router.cpp: 3x3 框装 3x3 精炼炉 (l==2 进出双侧顶线, 0 运输格)
        q3 = normalize_contract(
            _base_q(
                [20, 20, 3, 3],
                {"炼蓝铁块": 1},
                [
                    {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [20, 22], "格": None},
                    {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [20, 22], "格": None},
                ],
                power_mode="relaxed_ignore",
                direct_mode="both",
            )
        )
        w3 = _try_heuristic_lower(q3, q_to_block_problem(q3), budget_s=2.5, max_witnesses=1)
        self.assertEqual(len(w3), 1)
        self.assertEqual(verify_leaf_contract_in_memory(q3, w3[0])["运输格"], 0)

        # 2) C++ router.cpp: 1x3 公共边双轴桥 (REAL_BOUNDARY_BRIDGE=1 可解, =0 无解)
        pins_br = [
            {"id": 0, "边": "上", "向": "进", "货": "源矿", "速": 20, "段": [20, 20], "格": 20},
            {"id": 1, "边": "下", "向": "出", "货": "源矿", "速": 20, "段": [20, 20], "格": 20},
            {"id": 2, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [21, 21], "格": 21},
            {"id": 3, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [21, 21], "格": 21},
        ]
        q_br_on = normalize_contract(_base_q([20, 20, 1, 3], {}, pins_br, allow_boundary_bridge=True))
        w_br_on = _try_heuristic_lower(q_br_on, q_to_block_problem(q_br_on), budget_s=2.0, max_witnesses=1)
        self.assertEqual(len(w_br_on), 1)
        self.assertTrue(verify_leaf_contract_in_memory(q_br_on, w_br_on[0])["通过"])

        q_br_off = normalize_contract(_base_q([20, 20, 1, 3], {}, pins_br, allow_boundary_bridge=False))
        w_br_off = _try_heuristic_lower(q_br_off, q_to_block_problem(q_br_off), budget_s=0.4, max_witnesses=1)
        self.assertEqual(w_br_off, [])

        # 3) 精确块 CLI 新开关 (--direct-mode both --power-mode relaxed_shared_pool --certify memory)
        exact_cli = Path(__file__).resolve().parents[2] / "精确块" / "cli.py"
        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            tdir = Path(td)
            prob_path = tdir / "prob.json"
            work_dir = tdir / "work"
            prob_path.write_text(
                json.dumps(q_to_block_problem(q3), ensure_ascii=False),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(exact_cli),
                    str(prob_path),
                    str(work_dir),
                    "--seconds",
                    "5",
                    "--workers",
                    "1",
                    "--direct-mode",
                    "both",
                    "--power-mode",
                    "relaxed_shared_pool",
                    "--certify",
                    "memory",
                ],
                capture_output=True,
                text=True,
                env=dict(os.environ, TMPDIR=str(tmp_root)),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            summary = json.loads((work_dir / "exact.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["状态"], "摆出")
            self.assertEqual(summary["静态检查"]["占用格"], 9)


    def test_blocked_face_half_plant_and_half_crusher_fallback_to_splitter(self) -> None:
        """完备性回归 (#26)：出货面部分受阻时自动选单口/双口 + 1x1 分流器，绝不强绑多口产假 INFEASIBLE！"""
        # 1) #26 真规则反例：5x7 框 + 空地 [[10,15,4,2]] 挡住 5x5 砂叶半圈种植下出货面 4 口，仅留 (14,14)->(14,15) 单口接 1x1 分流器
        q_plant_blocked = _base_q(
            [10, 10, 5, 7],
            {"砂叶半圈种植": 1},
            [
                {"id": 0, "边": "上", "向": "进", "货": "砂叶种子", "速": 20, "段": [10, 14], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [15, 16], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [15, 16], "格": None},
            ],
            empty=[[10, 15, 4, 2]],
            power_mode="relaxed_ignore",
            direct_mode="both",
        )
        res_pb = solve_leaf(q_plant_blocked, budget_s=5.0, max_witnesses=1, workers=2)
        self.assertEqual(res_pb.status, "FEASIBLE")
        self.assertFalse(res_pb.proven_infeasible)
        w_pb = res_pb.witnesses[0]
        self.assertTrue(any(u["种类"][0] == "分流器" for u in w_pb.manifest["施工"]))
        self.assertTrue(verify_leaf_contract_in_memory(q_plant_blocked, w_pb)["通过"])
        self.assertFalse(prove_relaxation_infeasible(q_plant_blocked, budget_s=3.0))

        # 对偶验证：5x5 紧框无空地装 5x5 砂叶半圈种植（0 余格放分流器）-> 必须选双口直出 [10,10] 同样 FEASIBLE
        q_plant_tight = _base_q(
            [10, 10, 5, 5],
            {"砂叶半圈种植": 1},
            [
                {"id": 0, "边": "左", "向": "进", "货": "砂叶种子", "速": 20, "段": [10, 14], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [10, 14], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [10, 14], "格": None},
            ],
            power_mode="relaxed_ignore",
            direct_mode="both",
        )
        res_pt = solve_leaf(q_plant_tight, budget_s=5.0, max_witnesses=1, workers=1)
        self.assertEqual(res_pt.status, "FEASIBLE")
        self.assertFalse(any(u["种类"][0] == "分流器" for u in res_pt.witnesses[0].manifest["施工"]))

        # 2) 砂叶半载粉碎 (half_leaf_three_way=True) 出货面被空地挡住 1 口（仅剩 2 口可用）-> 自动选 [20,10] 双口 + 1x1 分流器
        q_crush_blocked = _base_q(
            [10, 10, 3, 5],
            {"砂叶半载粉碎": 1},
            [
                {"id": 0, "边": "上", "向": "进", "货": "砂叶", "速": 10, "段": [10, 12], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "砂叶粉末", "速": 10, "段": [13, 14], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "砂叶粉末", "速": 10, "段": [13, 14], "格": None},
                {"id": 3, "边": "下", "向": "出", "货": "砂叶粉末", "速": 10, "段": [11, 12], "格": None},
            ],
            empty=[[10, 13, 1, 2]],
            power_mode="relaxed_ignore",
            direct_mode="both",
            half_leaf_three_way=True,
        )
        res_cb = solve_leaf(q_crush_blocked, budget_s=5.0, max_witnesses=1, workers=2)
        self.assertEqual(res_cb.status, "FEASIBLE")
        self.assertFalse(res_cb.proven_infeasible)
        self.assertTrue(any(u["种类"][0] == "分流器" for u in res_cb.witnesses[0].manifest["施工"]))
        self.assertTrue(verify_leaf_contract_in_memory(q_crush_blocked, res_cb.witnesses[0])["通过"])
        self.assertFalse(prove_relaxation_infeasible(q_crush_blocked, budget_s=3.0))

        # 3) 1x1 单格分流器块 [10,10,1,1] 在 direct_mode="out_only" 与 "none" 下均真可解（分流器本身为运输件）
        for dmode in ("out_only", "none"):
            q_1x1_split = _base_q(
                [10, 10, 1, 1],
                {},
                [
                    {"id": 0, "边": "左", "向": "进", "货": "砂叶", "速": 20, "段": [10, 10], "格": 10},
                    {"id": 1, "边": "上", "向": "出", "货": "砂叶", "速": 10, "段": [10, 10], "格": 10},
                    {"id": 2, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [10, 10], "格": 10},
                ],
                power_mode="relaxed_ignore",
                direct_mode=dmode,
            )
            res_1x1 = solve_leaf(q_1x1_split, budget_s=3.0, max_witnesses=1, workers=1)
            self.assertEqual(res_1x1.status, "FEASIBLE")
            self.assertFalse(prove_relaxation_infeasible(q_1x1_split, budget_s=2.0))


    def test_e3_hybrid_race_and_cpp_router_forbid_filters(self) -> None:
        """Stage B: E3_HybridRace (>=3 核) 并发竞速及 C++ router 对 forbidden_poles / forbid_mouth_cells 的过滤支持。"""
        # 1) C++ _try_heuristic_lower 在含 forbidden_poles 与 forbid_mouth_cells 时不再罢工，自动内迁/退带出合法见证
        q_heur_forbid = normalize_contract(
            _base_q(
                [10, 10, 8, 6],
                {"炼蓝铁块": 1},
                [
                    {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 15], "格": None},
                    {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 15], "格": None},
                ],
                power_mode="self_contained",
                forbidden_poles=[[10, 10], [11, 10]],
                forbid_mouth_cells=[[10, 10, "左"], [10, 11, "左"]],
            )
        )
        w_hf = _try_heuristic_lower(
            q_heur_forbid,
            q_to_block_problem(q_heur_forbid),
            budget_s=3.0,
            max_witnesses=1,
            workers=1,
        )
        self.assertEqual(len(w_hf), 1)
        self.assertTrue(verify_leaf_contract_in_memory(q_heur_forbid, w_hf[0])["通过"])
        self.assertNotIn((10, 10), w_hf[0].poles)
        self.assertNotIn((11, 10), w_hf[0].poles)

        # 2) E3_HybridRace (workers=3) 在可行块与无解紧块上零假割精确判定
        res_race_ok = solve_leaf(q_heur_forbid, budget_s=4.0, max_witnesses=1, workers=3)
        self.assertEqual(res_race_ok.status, "FEASIBLE")
        self.assertTrue(verify_leaf_contract_in_memory(q_heur_forbid, res_race_ok.witnesses[0])["通过"])

        q_race_dead = _base_q(
            [10, 10, 12, 9],
            {"炼蓝铁块": 12},
            [
                {"id": i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 21], "格": None}
                for i in range(12)
            ]
            + [
                {"id": 12 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 21], "格": None}
                for i in range(12)
            ],
            power_mode="relaxed_shared_pool",
            direct_mode="out_only",
        )
        res_race_dead = solve_leaf(q_race_dead, budget_s=3.0, max_witnesses=1, workers=3)
        self.assertEqual(res_race_dead.status, "INFEASIBLE")
        self.assertTrue(res_race_dead.proven_infeasible)
        self.assertEqual(res_race_dead.power_mode, "relaxed_ignore")

    def test_wall_ore_quota_free_slot_assignment_exact_and_heuristic(self) -> None:
        """Stage B: 块级 `墙口配额` 在 3 个候选几何槽位中自由选 1 铁 + 1 源 + 1 闲置并过模拟器。"""
        q_quota = _base_q(
            [0, 10, 9, 10],
            {"炼蓝铁块": 1, "碎源矿": 1},
            [
                {"id": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 19], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "源石粉末", "速": 20, "段": [10, 19], "格": None},
            ],
            walls=[
                {"边": "左", "起": 10, "矿": None},
                {"边": "左", "起": 13, "矿": None},
                {"边": "左", "起": 16, "矿": None},
            ],
            power_mode="self_contained",
            direct_mode="both",
        )
        q_quota["墙口配额"] = {"蓝铁矿": 1, "源矿": 1}
        q_quota["边界规则"]["墙口配额"] = {"蓝铁矿": 1, "源矿": 1}

        res_ex = solve_leaf(q_quota, budget_s=6.0, max_witnesses=1, workers=2)
        self.assertEqual(res_ex.status, "FEASIBLE")
        w_ex = res_ex.witnesses[0]
        self.assertTrue(verify_leaf_contract_in_memory(q_quota, w_ex)["通过"])
        wall_units = [u for u in w_ex.manifest["施工"] if u["种类"][0] == "仓库取货口"]
        self.assertEqual(len(wall_units), 2)
        sim_rep = run_simulator_check(
            w_ex.manifest, zero_step=False, frame=q_quota["框"], allow_outer_poles=False
        )
        self.assertTrue(sim_rep.passed, sim_rep.reasons)

        qn_q = normalize_contract(q_quota)
        w_heur = _try_heuristic_lower(
            qn_q, q_to_block_problem(qn_q), budget_s=3.0, max_witnesses=1, workers=1
        )
        self.assertEqual(len(w_heur), 1)
        self.assertTrue(verify_leaf_contract_in_memory(qn_q, w_heur[0])["通过"])

    def test_local_forbid_bridge_cells_without_disabling_other_boundary_bridges(self) -> None:
        """Stage B: 局部 `forbid_bridge_cells` 仅禁指定格架桥，保留同块其余边界格合法双轴桥。"""
        # 1x4 走廊块 [20, 20, 1, 4]：上(20,20)->下(20,23) 源矿，左->右 蓝铁矿 段 [21, 22]。
        # 禁掉 (20, 21) 架桥后，水平线自动移至 (20, 22) 架边界双轴桥，绝不误判整块无解！
        pins = [
            {"id": 0, "边": "上", "向": "进", "货": "源矿", "速": 20, "段": [20, 20], "格": 20},
            {"id": 1, "边": "下", "向": "出", "货": "源矿", "速": 20, "段": [20, 20], "格": 20},
            {"id": 2, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [21, 22], "格": None},
            {"id": 3, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [21, 22], "格": None},
        ]
        q_local_fb = _base_q([20, 20, 1, 4], {}, pins, allow_boundary_bridge=True)
        q_local_fb["边界规则"]["forbid_bridge_cells"] = [[20, 21]]
        res = solve_leaf(q_local_fb, budget_s=4.0, max_witnesses=1, workers=1)
        self.assertEqual(res.status, "FEASIBLE")
        w0 = res.witnesses[0]
        self.assertTrue(verify_leaf_contract_in_memory(q_local_fb, w0)["通过"])
        bridges = [tuple(u["位置"]) for u in w0.manifest["施工"] if u["种类"][0] == "桥接器"]
        self.assertEqual(bridges, [(20, 22)])

    def test_decode_bfs_net_straightening_and_exterior_pole_lex_relocation(self) -> None:
        """Stage B: 解码期 BFS 最短路拉直蛇形绕圈带 + 框外桩精确词典序零重解迁回框内空闲 2x2 格。"""
        qn = normalize_contract(
            _base_q(
                [10, 10, 6, 6],
                {"炼蓝铁块": 1},
                [
                    {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                    {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [11, 11], "格": 11},
                ],
                power_mode="relaxed_shared_pool",
                direct_mode="both",
            )
        )
        p_blk = q_to_block_problem(qn)
        bodies = [
            {"kind": "精炼炉", "spec": "炼蓝铁块", "name": "炉1", "x": 11, "y": 10, "d": 1, "active": True},
            {"kind": "供电桩", "name": "外桩", "x": 7, "y": 10, "d": 0, "active": True},
            {"kind": "边口", "name": "界0", "x": 9, "y": 11, "d": 3, "pin": 0, "virtual": True, "active": True},
            {"kind": "边口", "name": "界1", "x": 16, "y": 11, "d": 1, "pin": 1, "virtual": True, "active": True},
        ]
        # 故意构造绕行底部的蛇形出货路线：(13,11)->(14,11)->(14,12)->(14,13)->(15,13)->(15,12)->(15,11)->(16,11)
        snaking_nets = [
            (2, 0, "蓝铁矿", 20, [(9, 11), (10, 11), (11, 11)]),
            (0, 3, "蓝铁块", 20, [(13, 11), (14, 11), (14, 12), (14, 13), (15, 13), (15, 12), (15, 11), (16, 11)]),
        ]
        straight_nets = _clean_raw_nets_bfs(qn, p_blk, bodies, snaking_nets)
        self.assertEqual(len(straight_nets[1][4]), 4)  # [(13,11), (14,11), (15,11), (16,11)]

        wit_ext = _build_leaf_witness(qn, p_blk, bodies, straight_nets, engine="exact")
        self.assertEqual(wit_ext.poles, [(7, 10)])
        wit_in = _relocate_exterior_poles_to_free_interior(qn, wit_ext)
        self.assertEqual(len(wit_in.poles), 1)
        px, py = wit_in.poles[0]
        self.assertTrue(10 <= px <= 14 and 10 <= py <= 14, f"桩未内迁入框: {(px, py)}")
        self.assertTrue(verify_leaf_contract_in_memory(qn, wit_in)["通过"])


    def test_large_district_l1_plus_prove_relaxation_and_single_core_race(self) -> None:
        """回归 #168：28 台大区 L1+ 二维障碍不可装块在 prove_relaxation_infeasible / cold_reverify_rule 下毫秒级证死；n_workers=1 在 >=3 刚体块上启用分时双路竞速解出 18 台题。"""
        from time import monotonic

        # 1) 28 台大区（14 台 5x5 砂叶半载采种 + 14 台 3x3 炼蓝铁块 = 476 格）：
        #    框 [10, 10, 30, 19] (570 格) 含中部横隔空地 [10, 18, 30, 2] (60 格)，净余 34 格 >= 0。
        #    0ms 算术/裸框筛放行，但上下两段高度 8 与 9 最多各摆 30//5 = 6 台 5x5（合计 12 < 14），L1+ CP-SAT 毫秒级证死！
        pins_28 = (
            [{"id": i, "边": "上", "向": "进", "货": "砂叶", "速": 10, "段": [10, 39], "格": None} for i in range(14)]
            + [{"id": 14 + i, "边": "下", "向": "出", "货": "砂叶种子", "速": 20, "段": [10, 39], "格": None} for i in range(14)]
            + [{"id": 28 + i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 39], "格": None} for i in range(14)]
            + [{"id": 42 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 39], "格": None} for i in range(14)]
        )
        q_28_l1p = normalize_contract(
            _base_q(
                [10, 10, 30, 19],
                {"砂叶半载采种": 14, "炼蓝铁块": 14},
                pins_28,
                empty=[[10, 18, 30, 2]],
                power_mode="relaxed_shared_pool",
                direct_mode="both",
            )
        )
        self.assertFalse(_check_entry_arith_l1_plus_infeasible(q_28_l1p))
        t0 = monotonic()
        self.assertTrue(prove_relaxation_infeasible(q_28_l1p, budget_s=2.0, workers=1))
        dt_rel = monotonic() - t0
        self.assertLess(dt_rel, 0.8, f"28 台大区 L1+ 放宽证死过慢: {dt_rel:.3f}s")

        lib = CutLibrary()
        rec_28 = lib.record_infeasible(
            q_28_l1p,
            already_proven_relaxed=True,
            prove_fn=prove_relaxation_infeasible,
            power_scope="relaxed_ignore",
            budget_s=1.0,
        )
        self.assertIsNotNone(rec_28)
        t_cold = monotonic()
        self.assertTrue(cold_reverify_rule(rec_28, prove_fn=prove_relaxation_infeasible, timeout_s=2.0))
        self.assertLess(monotonic() - t_cold, 1.0)

        # 2) n_workers=1 且仅绑单核 core_ids 时，>=3 刚体块（18 台题）启用单核分时双路竞速解通
        aff = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else [0]
        one_core = [aff[0]]
        q_18 = make_problem("18", width=26, height=18, power_mode="self_contained")
        res_18_1c = solve_leaf(q_18, budget_s=6.0, max_witnesses=1, workers=1, core_ids=one_core)
        self.assertEqual(res_18_1c.status, "FEASIBLE")
        self.assertTrue(verify_leaf_contract_in_memory(q_18, res_18_1c.witnesses[0])["通过"])


    def test_two_core_and_one_core_slot_keep_relax_fast_prover_active(self) -> None:
        """2 核槽与 1 核槽 (>=3 刚体) 在 pmode != relaxed_ignore 下必须保留纯无桩 relax 证死器，且严禁将仅因无桩位失败的 self_contained 块误标为 relaxed_ignore。"""
        import multiprocessing
        from time import monotonic
        from 重写.bare_table import solve_l1_plus_cpsat
        from 重写.leaf import _racer_relax_prover_entry
        from 重写.parallel import detect_physical_p_e_cores

        ordered_aff, _, _ = detect_physical_p_e_cores()
        two_cores = list(ordered_aff[:2]) if len(ordered_aff) >= 2 else [0]
        one_core = [ordered_aff[0]] if ordered_aff else [0]

        # 1) 框 [10, 10, 30, 19] 含 1,160 个外桩候选位 + 28 台机器（入口算术快筛放行，单跑 exact >3s 超时）：
        #    无论 relaxed_shared_pool 还是 self_contained，在 2 核槽与 1 核槽下 relax 均必须 100% 在场并毫秒级产出 relaxed_ignore 宽割证据！
        pins_28 = (
            [{"id": i, "边": "上", "向": "进", "货": "砂叶", "速": 10, "段": [10, 39], "格": None} for i in range(14)]
            + [{"id": 14 + i, "边": "下", "向": "出", "货": "砂叶种子", "速": 20, "段": [10, 39], "格": None} for i in range(14)]
            + [{"id": 28 + i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 39], "格": None} for i in range(14)]
            + [{"id": 42 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 39], "格": None} for i in range(14)]
        )
        for pmode in ("relaxed_shared_pool", "self_contained"):
            q_28 = normalize_contract(
                _base_q(
                    [10, 10, 30, 19],
                    {"砂叶半载采种": 14, "炼蓝铁块": 14},
                    pins_28,
                    empty=[[10, 18, 30, 2]],
                    power_mode=pmode,
                    direct_mode="both",
                )
            )
            self.assertFalse(_check_entry_arith_l1_plus_infeasible(q_28))
            for n_w, c_ids in ((2, two_cores), (1, one_core)):
                t_st = monotonic()
                res = solve_leaf(q_28, budget_s=4.0, max_witnesses=1, workers=n_w, core_ids=c_ids)
                self.assertEqual(res.status, "INFEASIBLE")
                self.assertTrue(res.proven_infeasible)
                self.assertEqual(res.power_mode, "relaxed_ignore")
                self.assertEqual((res.stats or {}).get("winner"), "relax_L1_plus")
                self.assertLess(monotonic() - t_st, 1.5)

        # 2) 验证 _racer_relax_prover_entry 第二步（L1+ 可行、_skip_l1_plus=True 逐格纯无桩证死）：
        #    即便原契约为 self_contained，副本也显式切为纯无桩 relaxed_ignore 证死并返回 ("INFEASIBLE", "relaxed_ignore")。
        pins_step2 = (
            [{"id": i, "边": "左", "向": "进", "货": "砂叶", "速": 10, "段": [15, 24], "格": 15 + i} for i in range(2)]
            + [{"id": 10 + i, "边": "右", "向": "出", "货": "砂叶种子", "速": 20, "段": [15, 24], "格": 24 - i} for i in range(2)]
            + [{"id": 20 + i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [15, 25], "格": 15 + i} for i in range(5)]
            + [{"id": 30 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [15, 25], "格": 25 - i} for i in range(5)]
        )
        q_step2_sc = normalize_contract(
            _base_q(
                [15, 15, 11, 10],
                {"砂叶半载采种": 2, "炼蓝铁块": 5},
                pins_step2,
                power_mode="self_contained",
                direct_mode="none",
                allow_boundary_bridge=False,
            )
        )
        self.assertFalse(_check_entry_arith_l1_plus_infeasible(q_step2_sc))
        self.assertEqual(solve_l1_plus_cpsat(q_step2_sc, budget_s=1.0, workers=1)[0], "FEASIBLE")
        ctx = multiprocessing.get_context("fork")
        r_s2, w_s2 = ctx.Pipe(duplex=False)
        p_s2 = ctx.Process(
            target=_racer_relax_prover_entry,
            args=(w_s2, os.getpid(), one_core, 1, q_step2_sc, 3.0),
        )
        p_s2.start()
        w_s2.close()
        msg_s2 = r_s2.recv()
        r_s2.close()
        p_s2.join(timeout=1.0)
        self.assertEqual(msg_s2, ("INFEASIBLE", "relaxed_ignore"))

        # 3) 完备性红线：3x3 框放 1 台 3x3 精炼炉（双侧顶线）在无桩 relaxed_ignore 下完全可行，仅在 self_contained 下因放不下 2x2 框内桩才无解；
        #    _racer_relax_prover_entry 绝不能将其误判为无桩无解，solve_leaf 必须保留窄域 power_mode="self_contained"（0 假宽割）！
        q_3x3_sc = normalize_contract(
            _base_q(
                [20, 20, 3, 3],
                {"炼蓝铁块": 1},
                [
                    {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [20, 22], "格": None},
                    {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [20, 22], "格": None},
                ],
                power_mode="self_contained",
                direct_mode="both",
            )
        )
        r_sc, w_sc = ctx.Pipe(duplex=False)
        p_sc = ctx.Process(
            target=_racer_relax_prover_entry,
            args=(w_sc, os.getpid(), one_core, 1, q_3x3_sc, 2.0),
        )
        p_sc.start()
        w_sc.close()
        msg_sc = r_sc.recv()
        r_sc.close()
        p_sc.join(timeout=1.0)
        self.assertEqual(msg_sc[0], "UNDETERMINED")
        res_3x3_sc = solve_leaf(q_3x3_sc, budget_s=3.0, max_witnesses=1, workers=2, core_ids=two_cores)
        self.assertEqual(res_3x3_sc.status, "INFEASIBLE")
        self.assertEqual(res_3x3_sc.power_mode, "self_contained")


if __name__ == "__main__":
    unittest.main()
