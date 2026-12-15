"""cuts.py 与 accept.py 零魔数重构专项单测：真自由面还原、底墙/左下锚定、配额归一、单调反链、三步沙盒消融与 L1 MIS。"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from typing import Any

from 重写.accept import (
    AcceptanceReport,
    _split_cpu_prefixes_3way,
    extract_culprit_units_from_reports,
    safe_tmpdir,
)
from 重写.cuts import (
    CutLibrary,
    canonical_digest,
    cold_reverify_rule,
    extract_fixture,
    extract_local_pin_Windows,
    extract_local_walls,
    extract_wall_ore_quota,
    fixed_obstacle_rects,
    is_rule_dim_monotone,
    normalize_cut_rule,
    reconstruct_contract_from_rule,
    rule_matches_contract,
    rule_subsumes,
    validate_external_cut_record,
)
from 重写.leaf import prove_relaxation_infeasible


def _make_q(
    frame: list[int],
    specs: dict[str, int] | None = None,
    *,
    boxes: list[dict[str, Any]] | None = None,
    walls: list[dict[str, Any]] | None = None,
    wall_ore_quota: dict[str, int] | list[int] | None = None,
    core: dict[str, Any] | None = None,
    reserves: list[list[int]] | None = None,
    pins: list[dict[str, Any]] | None = None,
    power_mode: str = "relaxed_ignore",
    direct_mode: str = "both",
    allow_boundary_bridge: bool = True,
    allow_product_merge: bool = True,
    half_leaf_three_way: bool = True,
    root_box: list[int] | None = None,
) -> dict[str, Any]:
    q: dict[str, Any] = {
        "根框": list(root_box or [70, 70]),
        "框": list(frame),
        "规格": dict(specs or {}),
        "成品箱": copy.deepcopy(boxes or []),
        "墙口": copy.deepcopy(walls or []),
        "空地": copy.deepcopy(reserves or []),
        "过界带": copy.deepcopy(pins or []),
        "供电": {
            "mode": power_mode,
            "fixed_poles": [],
            "forbidden_poles": [],
        },
        "边界规则": {
            "direct_mode": direct_mode,
            "allow_boundary_bridge": bool(allow_boundary_bridge),
            "allow_product_merge": bool(allow_product_merge),
            "half_leaf_three_way": bool(half_leaf_three_way),
            "forbid_mouth_cells": [],
        },
    }
    if wall_ore_quota is not None:
        q["墙口配额"] = copy.deepcopy(wall_ore_quota)
    if core is not None:
        q["核心"] = copy.deepcopy(core)
    return q


class TestTrueFreeFaceRestoration(unittest.TestCase):
    def test_left_wall_corner_restores_top_and_bottom_segments_to_none(self) -> None:
        # 左墙角 [0, 0, 1, 3] 占死 (0, 0..2)，顶边 [1, w-1] 已覆盖全部剩余合法格 -> pinned_segments=None
        q_top = _make_q(
            [0, 10, 6, 8],
            {"炼蓝铁块": 1},
            walls=[{"边": "左", "起": 10, "矿": "蓝铁矿"}],
            pins=[
                {
                    "id": 0,
                    "边": "上",
                    "向": "出",
                    "货": "蓝铁块",
                    "速": 20,
                    "段": [1, 5],
                    "格": None,
                }
            ],
        )
        self.assertIsNone(extract_local_pin_Windows(q_top))

        # 左墙贴底 [0, h-3, 1, 3] 占死底边 c=0，底边 [1, w-1] 亦自动还原为 None
        q_bot = _make_q(
            [0, 10, 6, 6],
            {"炼蓝铁块": 1},
            walls=[{"边": "左", "起": 13, "矿": "蓝铁矿"}],
            pins=[
                {
                    "id": 0,
                    "边": "下",
                    "向": "出",
                    "货": "蓝铁块",
                    "速": 20,
                    "段": [1, 5],
                    "格": None,
                }
            ],
        )
        self.assertIsNone(extract_local_pin_Windows(q_bot))

        # 若段仅覆盖 [2, 5]（漏掉合法格 c=1），则必须保留受限窄段！
        q_narrow = _make_q(
            [0, 10, 6, 8],
            {"炼蓝铁块": 1},
            walls=[{"边": "左", "起": 10, "矿": "蓝铁矿"}],
            pins=[
                {
                    "id": 0,
                    "边": "上",
                    "向": "出",
                    "货": "蓝铁块",
                    "速": 20,
                    "段": [2, 5],
                    "格": None,
                }
            ],
        )
        win = extract_local_pin_Windows(q_narrow)
        self.assertEqual(win, [["上", "出", "蓝铁块", 20, 2, 5]])

    def test_bottom_wall_reserves_and_core_touching_boundary_restoration(self) -> None:
        # 底墙 [0, h-1, 3, 1] 贴左边界 lx=0 时占死左边 c=h-1，左边 [0, h-2] 还原为 None
        q_bwall = _make_q(
            [10, 62, 7, 8],
            {"炼蓝铁块": 1},
            walls=[{"边": "下", "起": 10, "矿": "源矿"}],
            pins=[
                {
                    "id": 0,
                    "边": "左",
                    "向": "进",
                    "货": "蓝铁块",
                    "速": 20,
                    "段": [62, 68],
                    "格": None,
                }
            ],
        )
        self.assertIsNone(extract_local_pin_Windows(q_bwall))

        # 局部空地贴右边下半段 [13, 14, 2, 4] 占死右边 y=14..17，右边 [10, 13] 覆盖全部剩余合法格
        q_res = _make_q(
            [10, 10, 5, 8],
            {"炼蓝铁块": 1},
            reserves=[[13, 14, 2, 4]],
            pins=[
                {
                    "id": 0,
                    "边": "右",
                    "向": "出",
                    "货": "蓝铁块",
                    "速": 20,
                    "段": [10, 13],
                    "格": None,
                }
            ],
        )
        self.assertIsNone(extract_local_pin_Windows(q_res))

        # 核心贴左边界 [10, 10, 9, 9]（取货轴="左右"，出矿面仅偏移 1,4,7 合法）：段 [11, 17] 覆盖 1..7 全部出矿口 -> None
        q_core = _make_q(
            [10, 10, 12, 9],
            {},
            core={
                "左上": [10, 10],
                "取货轴": "左右",
                "出矿": [{"边": "左", "矿": "蓝铁矿", "数": 1}],
                "收货": [],
            },
            pins=[
                {
                    "id": 0,
                    "边": "左",
                    "向": "出",
                    "货": "蓝铁矿",
                    "速": 20,
                    "段": [11, 17],
                    "格": None,
                }
            ],
        )
        self.assertIsNone(extract_local_pin_Windows(q_core))


class TestBottomWallAnchoringQuotaAndLegacyCompatibility(unittest.TestCase):
    def test_bottom_and_bottom_left_anchoring_reuse_across_heights(self) -> None:
        # 1) 纯底墙块：不同高度 h=6 与 h=10 提取出的 walls 完全一致（不含写死的 h-1）
        q_h6 = _make_q(
            [10, 64, 4, 6],
            {"砂叶整圈种植": 1},
            walls=[{"边": "下", "起": 11, "矿": "蓝铁矿"}],
        )
        q_h10 = _make_q(
            [10, 60, 4, 10],
            {"砂叶整圈种植": 1},
            walls=[{"边": "下", "起": 11, "矿": "蓝铁矿"}],
        )
        self.assertEqual(extract_local_walls(q_h6), [["下", 1, "下"]])
        self.assertEqual(extract_local_walls(q_h10), [["下", 1, "下"]])
        self.assertEqual(
            fixed_obstacle_rects(extract_fixture(q_h6, geometry_only=True), h=6),
            [(1, 5, 3, 1)],
        )
        self.assertEqual(
            fixed_obstacle_rects(extract_fixture(q_h10, geometry_only=True), h=10),
            [(1, 9, 3, 1)],
        )

        lib = CutLibrary()
        st, rule = lib.l1_screen(q_h6)
        self.assertEqual(st, "INFEASIBLE")
        self.assertIsNotNone(rule)
        assert rule is not None
        # 底墙锚定解锁了高度方向单轴消融 (w=6, h=None)，可直接拦截 h=10 同底墙块！
        self.assertEqual(rule["w"], 4)
        self.assertIsNone(rule["h"])
        self.assertTrue(len(lib.violated_by(q_h10)) >= 1)

        # 2) 左+底双墙共享左下角锚点：全局左墙 y=64..66，底墙 x=1..3, y=69
        q_corner_h8 = _make_q(
            [0, 62, 5, 8],
            {"砂叶整圈种植": 1},
            walls=[
                {"边": "左", "起": 64, "矿": "蓝铁矿"},
                {"边": "下", "起": 1, "矿": "蓝铁矿"},
            ],
        )
        q_corner_h14 = _make_q(
            [0, 56, 5, 14],
            {"砂叶整圈种植": 1},
            walls=[
                {"边": "左", "起": 64, "矿": "蓝铁矿"},
                {"边": "下", "起": 1, "矿": "蓝铁矿"},
            ],
        )
        # h=8: local_y = 64 - 62 = 2 -> offset = (8 - 1) - 2 = 5
        # h=14: local_y = 64 - 56 = 8 -> offset = (14 - 1) - 8 = 5（完全平移不变！）
        self.assertEqual(
            extract_local_walls(q_corner_h8),
            [["下", 1, "下"], ["左", 5, "左下"]],
        )
        self.assertEqual(
            extract_local_walls(q_corner_h8),
            extract_local_walls(q_corner_h14),
        )
        self.assertEqual(
            fixed_obstacle_rects(extract_fixture(q_corner_h14, geometry_only=True), h=14),
            [(1, 13, 3, 1), (0, 8, 1, 3)],
        )

    def test_wall_ore_quota_and_legacy_mixed_fixed_ore_soundness(self) -> None:
        # 旧 4 元组单矿种割 -> 自动升级为无 fixed_wall_ores 的通用配额割
        legacy_single_rule = {
            "kind": "exact_relaxed",
            "static_only": True,
            "w": 4,
            "h": 6,
            "fixture": {
                "walls": [["左", 0, "蓝铁矿", 0], ["左", 3, "蓝铁矿", 0]],
                "core": None,
                "reserves": [],
            },
            "shapes": [2, 0, 0],
            "specs": {"炼蓝铁块": 2},
            "boxes": [],
            "face": [["右", "出", "蓝铁块", 20, 2]],
            "pinned_segments": [["右", "出", "蓝铁块", 20, 0, 5]],
            "power_scope": "relaxed_ignore",
            "direct_mode": "both",
            "allow_boundary_bridge": True,
            "allow_product_merge": True,
            "half_leaf_three_way": True,
        }
        rec_single = {
            "id": canonical_digest(legacy_single_rule),
            "kind": "exact_relaxed",
            "rule": legacy_single_rule,
            "evidence": {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "legacy"},
        }
        cid_s, norm_s, _, _ = validate_external_cut_record(rec_single)
        self.assertEqual(
            norm_s["fixture"]["walls"], [["左", 0, "左"], ["左", 3, "左"]]
        )
        self.assertEqual(norm_s["fixture"]["wall_ore_quota"], [2, 0])
        self.assertNotIn("fixed_wall_ores", norm_s["fixture"])
        self.assertIsNone(norm_s["pinned_segments"])

        # 旧 4 元组混合固定矿割 -> 保留 fixed_wall_ores，严禁误杀自由配额查询或矿种对调查询！
        legacy_mixed_rule = copy.deepcopy(legacy_single_rule)
        legacy_mixed_rule["fixture"]["walls"] = [
            ["下", 1, "源矿", 5],
            ["左", 0, "蓝铁矿", 0],
        ]
        legacy_mixed_rule["specs"] = {"炼蓝铁块": 1, "碎源矿": 1}
        legacy_mixed_rule["face"] = [
            ["右", "出", "源石粉末", 20, 1],
            ["右", "出", "蓝铁块", 20, 1],
        ]
        legacy_mixed_rule["pinned_segments"] = None
        rec_mixed = {
            "id": canonical_digest(legacy_mixed_rule),
            "kind": "exact_relaxed",
            "rule": legacy_mixed_rule,
            "evidence": {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "legacy"},
        }

        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            jl = Path(td) / "legacy.jsonl"
            jl.write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in (rec_single, rec_mixed))
                + "\n",
                encoding="utf-8",
            )
            lib = CutLibrary(shared_jsonl_path=jl)
            self.assertEqual(lib.external_stats["rejected"], 0)
            self.assertEqual(len(lib), 2)
            self.assertIn(cid_s, lib.rules)

            # 1) 完全相同单口固定矿查询 -> 命中
            q_same_fixed = _make_q(
                [0, 64, 4, 6],
                {"炼蓝铁块": 1, "碎源矿": 1},
                walls=[
                    {"边": "左", "起": 64, "矿": "蓝铁矿"},
                    {"边": "下", "起": 1, "矿": "源矿"},
                ],
                pins=[
                    {"id": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [64, 69], "格": None},
                    {"id": 1, "边": "右", "向": "出", "货": "源石粉末", "速": 20, "段": [64, 69], "格": None},
                ],
            )
            self.assertEqual(len(lib.violated_by(q_same_fixed)), 1)

            # 2) 自由 "墙口配额" 查询 -> 绝不误杀！
            q_free_quota = copy.deepcopy(q_same_fixed)
            q_free_quota["墙口"] = [{"边": "左", "起": 64}, {"边": "下", "起": 1}]
            q_free_quota["墙口配额"] = {"蓝铁矿": 1, "源矿": 1}
            self.assertEqual(extract_wall_ore_quota(q_free_quota), [1, 1])
            q_br_quota = {k: v for k, v in q_free_quota.items() if k != "墙口配额"}
            q_br_quota["边界规则"] = {"墙口配额": {"蓝铁矿": 1, "源矿": 1}}
            self.assertNotIn("fixed_wall_ores", extract_fixture(q_br_quota, geometry_only=False))
            from 重写.spec import make_problem
            q_root_219 = make_problem("219")
            self.assertEqual(lib.violated_by(q_root_219), [])
            self.assertEqual(lib.violated_by(q_free_quota), [])

            # 3) 单口矿种互换查询 -> 绝不误杀！
            q_swapped = copy.deepcopy(q_same_fixed)
            q_swapped["墙口"] = [
                {"边": "左", "起": 64, "矿": "源矿"},
                {"边": "下", "起": 1, "矿": "蓝铁矿"},
            ]
            self.assertEqual(lib.violated_by(q_swapped), [])

            # 4) record_infeasible 若固定混合矿在自由配额下亦由 prove_fn 证死，则自动升级为不带 fixed_wall_ores 的通用配额宽割
            lib_up = CutLibrary()
            up_rule = lib_up.record_infeasible(
                q_same_fixed,
                already_proven_relaxed=True,
                prove_fn=lambda q_cand, *_a, **_kw: q_cand["框"][2] <= 4 and q_cand["框"][3] <= 6,
                power_scope="relaxed_ignore",
            )
            self.assertIsNotNone(up_rule)
            assert up_rule is not None
            self.assertNotIn("fixed_wall_ores", up_rule["fixture"])
            self.assertEqual(len(lib_up.violated_by(q_free_quota)), 1)
            self.assertEqual(len(lib_up.violated_by(q_swapped)), 1)

    def test_production_shared_cuts_zero_rejection_and_zero_false_kill_if_present(
        self,
    ) -> None:
        prod_hub = (
            Path.home()
            / "zmd-work"
            / "runs"
            / "colab-fleet"
            / "zmd-219-prod"
            / "hub"
        )
        shared_cuts = prod_hub / "shared_cuts.jsonl"
        if not shared_cuts.is_file():
            return
        import shutil as _shutil
        with TemporaryDirectory(dir=str(safe_tmpdir())) as _td_snap:
            snap_cuts = Path(_td_snap) / "shared_cuts_snap.jsonl"
            _shutil.copy2(shared_cuts, snap_cuts)
            lib = CutLibrary(shared_jsonl_path=snap_cuts)
            self.assertEqual(lib.external_stats["rejected"], 0)
            self.assertGreater(len(lib), 0)

            # 验证增量重读 0 重复导入、0 拒收
            again = lib.import_external_cuts(snap_cuts, force=True)
            self.assertEqual(again["imported"], 0)
            self.assertEqual(again["rejected"], 0)

        shared_wits = prod_hub / "shared_witnesses.jsonl"
        if shared_wits.is_file():
            checked = 0
            with shared_wits.open("r", encoding="utf-8") as fh:
                for idx, line in enumerate(fh):
                    if idx % 20 != 0:
                        continue
                    line = line.strip()
                    if not line:
                        continue
                    rec = json.loads(line)
                    if rec.get("kind") == "tombstone":
                        continue
                    wit_units = rec.get("witness", {}).get("施工") or []
                    if any(
                        (
                            u.get("种类")[0]
                            if isinstance(u.get("种类"), list)
                            else u.get("种类")
                        )
                        in ("协议核心", "仓库取货口")
                        for u in wit_units
                        if isinstance(u, dict)
                    ):
                        continue
                    q_pos = _make_q(
                        [0, 0, int(rec["w"]), int(rec["h"])],
                        dict(rec.get("specs") or {}),
                        boxes=[
                            {"品": b[0], "带": b[1]}
                            for b in (rec.get("boxes") or [])
                        ],
                        power_mode=str(rec.get("power_mode", "relaxed_shared_pool")),
                        direct_mode=str(rec.get("direct_mode", "both")),
                        allow_boundary_bridge=bool(rec.get("allow_boundary_bridge", True)),
                        half_leaf_three_way=bool(rec.get("half_leaf_three_way", True)),
                    )
                    l1_hits = [
                        v for v in lib.violated_by(q_pos) if v["kind"] == "L1"
                    ]
                    self.assertEqual(l1_hits, [])
                    checked += 1
            self.assertGreater(checked, 50)


class TestMonotonicityAntichainThreeStepAblationAndL1Mis(unittest.TestCase):
    def test_is_rule_dim_monotone_guards_core_reserves_and_opposite_fixtures(
        self,
    ) -> None:
        base_exact = {
            "kind": "exact_relaxed",
            "static_only": True,
            "w": 8,
            "h": 8,
            "fixture": {"walls": [], "wall_ore_quota": [0, 0], "core": None, "reserves": []},
            "shapes": [2, 0, 0],
            "specs": {"炼蓝铁块": 2},
            "boxes": [],
            "face": [["右", "出", "蓝铁块", 20, 2], ["左", "进", "蓝铁矿", 20, 2]],
            "pinned_segments": None,
            "power_scope": "relaxed_ignore",
            "direct_mode": "both",
            "allow_boundary_bridge": True,
            "allow_product_merge": True,
            "half_leaf_three_way": True,
        }
        self.assertTrue(is_rule_dim_monotone(base_exact))

        # 含 core -> False，严格保等号
        with_core = copy.deepcopy(base_exact)
        with_core["w"], with_core["h"] = 12, 10
        with_core["fixture"]["core"] = {
            "rel_pos": [0, 0],
            "取货轴": "左右",
            "出矿": [],
            "收货": [],
        }
        self.assertFalse(is_rule_dim_monotone(with_core))
        q_smaller_core = _make_q(
            [10, 10, 11, 10],
            {"炼蓝铁块": 2},
            core={"左上": [10, 10], "取货轴": "左右", "出矿": [], "收货": []},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 19], "格": None},
                {"id": 1, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 19], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 19], "格": None},
                {"id": 3, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 19], "格": None},
            ],
        )
        self.assertFalse(rule_matches_contract(with_core, q_smaller_core))

        # 含 reserves -> False，严格保等号
        with_res = copy.deepcopy(base_exact)
        with_res["fixture"]["reserves"] = [[0, 0, 2, 2]]
        self.assertFalse(is_rule_dim_monotone(with_res))

        # self_contained 或 pinned_segments != None -> False
        with_self = dict(base_exact, power_scope="self_contained")
        self.assertFalse(is_rule_dim_monotone(with_self))
        with_pin = dict(
            base_exact, pinned_segments=[["左", "进", "蓝铁矿", 20, 0, 3]]
        )
        self.assertFalse(is_rule_dim_monotone(with_pin))

        # L1 同时含底墙与顶锚 reserves/core -> False；仅含底墙或仅含 core -> True
        l1_bot_only = {
            "kind": "L1",
            "static_only": True,
            "w": 6,
            "h": 6,
            "fixture": {"walls": [["下", 0, "下"]], "core": None, "reserves": []},
            "shapes": [0, 1, 0],
        }
        self.assertTrue(is_rule_dim_monotone(l1_bot_only))
        l1_opposite = copy.deepcopy(l1_bot_only)
        l1_opposite["fixture"]["reserves"] = [[0, 0, 2, 2]]
        self.assertFalse(is_rule_dim_monotone(l1_opposite))

        # 单调宽割反链吞并冗余窄割核验
        narrow_exact = dict(base_exact, w=6, h=7)
        self.assertTrue(rule_subsumes(base_exact, narrow_exact))
        self.assertFalse(rule_subsumes(narrow_exact, base_exact))
        lib = CutLibrary()
        ev = {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "test"}
        lib.publish(narrow_exact, ev)
        self.assertEqual(len(lib.active_variants()), 2)  # 6x7 与 7x6 转置变体
        lib.publish(base_exact, ev)
        # 8x8 的两个主对角转置变体应完全吞并 6x7 与 7x6 两个旧窄变体（总活跃变体保持 2 而非 4，且全部为 8x8）！
        self.assertEqual(len(lib.active_variants()), 2)
        self.assertTrue(all(v["w"] == 8 and v["h"] == 8 for _, v in lib.active_variants()))

    def test_3x3_fit_5x5_three_step_ablation_emits_two_orthogonal_single_axis_cuts_never_double_none(
        self,
    ) -> None:
        # 1) L1 三步消融格：3x3 框塞 1 台 5x5 种植机（带左墙固定物禁用对角转置，精确观测两条正交单轴割）
        q_3x3_wall = _make_q(
            [0, 0, 3, 3],
            {"砂叶整圈种植": 1},
            walls=[{"边": "左", "起": 0, "矿": "蓝铁矿"}],
        )
        lib = CutLibrary()
        st, _ = lib.l1_screen(q_3x3_wall)
        self.assertEqual(st, "INFEASIBLE")

        dims_in_lib = {(r["w"], r["h"]) for r in lib.rules.values()}
        self.assertIn((None, 3), dims_in_lib)
        self.assertIn((3, None), dims_in_lib)
        self.assertNotIn((None, None), dims_in_lib)
        for r in lib.rules.values():
            self.assertTrue(cold_reverify_rule(r))

        # 无墙纯静态 3x3 塞 5x5 同样绝不发 (None, None)，且同时拦截 60x3 与 3x60，不误杀 5x5！
        lib_bare = CutLibrary()
        st_b, _ = lib_bare.l1_screen(_make_q([10, 10, 3, 3], {"砂叶整圈种植": 1}))
        self.assertEqual(st_b, "INFEASIBLE")
        bare_dims = {(r["w"], r["h"]) for r in lib_bare.rules.values()}
        self.assertIn((None, 3), bare_dims)
        self.assertIn((3, None), bare_dims)
        self.assertNotIn((None, None), bare_dims)
        self.assertTrue(len(lib_bare.violated_by(_make_q([5, 5, 60, 3], {"砂叶整圈种植": 1}))) >= 1)
        self.assertTrue(len(lib_bare.violated_by(_make_q([5, 5, 3, 60], {"砂叶整圈种植": 1}))) >= 1)
        self.assertEqual(lib_bare.violated_by(_make_q([5, 5, 5, 5], {"砂叶整圈种植": 1})), [])

        # 2) exact_relaxed 虚拟外邻边沙盒三步消融（含 face != [] 扩至 70x70 不撞根框外边界！）
        # 构造 L1 可行（4x4 容得下 1 台 3x3）但假设在宽<=4 或 高<=4 下无解、在 70x70 下可解的正交测例
        q_er = _make_q(
            [0, 10, 4, 4],
            {"炼蓝铁块": 1},
            walls=[{"边": "左", "起": 10, "矿": "蓝铁矿"}],
            pins=[
                {"id": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 13], "格": None}
            ],
        )
        seen_sandbox_boxes: list[tuple[list[int], list[int]]] = []

        def orthogonal_prove_fn(q_cand: dict[str, Any], budget_s: float, **_kw: Any) -> bool:
            self.assertGreater(budget_s, 0.0)
            seen_sandbox_boxes.append((list(q_cand["根框"]), list(q_cand["框"])))
            _, _, cw, ch = q_cand["框"]
            return cw <= 4 or ch <= 4

        lib_er = CutLibrary()
        lib_er.record_infeasible(
            q_er,
            already_proven_relaxed=True,
            prove_fn=orthogonal_prove_fn,
            power_scope="relaxed_ignore",
            prove_elapsed_s=0.05,
        )
        er_dims = {(r["w"], r["h"]) for r in lib_er.rules.values()}
        self.assertIn((None, 4), er_dims)
        self.assertIn((4, None), er_dims)
        self.assertNotIn((None, None), er_dims)
        # 核验沙盒外扩：含左墙故 pad_left=0, pad_right=1, pad_top=1, pad_bottom=1 -> (70, 70) 对应根框 [71, 72]
        self.assertIn(([71, 72], [0, 1, 70, 70]), seen_sandbox_boxes)

        # 验证真实 prove_relaxation_infeasible 在虚拟沙盒重构契约（含 face != [] 且 w=None）上 0 边界异常直接证死：
        # 6x4 框放 1 台 6x4 研磨机（L1 可行），但在 h=4 下无法竖放为 4x6，水平放置时上下两长边紧贴框边无走带行，
        # 故在 direct_mode="out_only" 下对任意宽度 w<=70 均严格无解，自动提宽为 {w: None, h: 4}！
        q_real_6x4 = _make_q(
            [10, 10, 6, 4],
            {"研致密蓝铁": 1},
            direct_mode="out_only",
            pins=[
                {"id": 0, "边": "上", "向": "进", "货": "蓝铁粉末", "速": 20, "段": [10, 15], "格": None},
                {"id": 1, "边": "上", "向": "进", "货": "蓝铁粉末", "速": 20, "段": [10, 15], "格": None},
                {"id": 2, "边": "上", "向": "进", "货": "砂叶粉末", "速": 20, "段": [10, 15], "格": None},
                {"id": 3, "边": "下", "向": "出", "货": "致密蓝铁粉末", "速": 20, "段": [10, 15], "格": None},
            ],
        )
        lib_real = CutLibrary()
        r_real = lib_real.record_infeasible(
            q_real_6x4,
            already_proven_relaxed=False,
            prove_fn=prove_relaxation_infeasible,
            power_scope="relaxed_ignore",
        )
        self.assertIsNotNone(r_real)
        assert r_real is not None
        self.assertIsNone(r_real["w"])
        self.assertEqual(r_real["h"], 4)
        q_rebuilt = reconstruct_contract_from_rule(r_real)
        self.assertEqual(q_rebuilt["根框"], [72, 6])
        self.assertEqual(q_rebuilt["框"], [1, 1, 70, 4])
        self.assertTrue(cold_reverify_rule(r_real))

        # 回归 #176：当 q_real_6x4 在叶入口被 0.0001s 算术秒杀并以 already_proven_relaxed=True, prove_elapsed_s=0.0001 调 record_infeasible 时，
        # 入口护栏必须拦截 0ms 算术短路污染 t_prove，依然成功消融出 {w: None, h: 4}！
        q_real_6x4_clean = dict(
            q_real_6x4,
            供电={"mode": "relaxed_ignore", "fixed_poles": [], "forbidden_poles": []},
        )
        lib_real_fast = CutLibrary()
        r_real_fast = lib_real_fast.record_infeasible(
            q_real_6x4_clean,
            already_proven_relaxed=True,
            prove_fn=prove_relaxation_infeasible,
            power_scope="relaxed_ignore",
            prove_elapsed_s=0.0001,
        )
        self.assertIsNotNone(r_real_fast)
        assert r_real_fast is not None
        self.assertIsNone(r_real_fast["w"])
        self.assertEqual(r_real_fast["h"], 4)

    def test_l1_deletion_mis_and_secondary_bucket_index(self) -> None:
        lib = CutLibrary()
        # 4x4 框塞 3 台 3x3 + 1 台 5x5 + 1 台 6x4 -> 删除法 MIS 应精确剥离全部 3x3 与 6x4，提炼出单台 5x5 [0, 1, 0]（或单台 6x4）极小不可行集！
        q_bloated = _make_q(
            [10, 10, 4, 4],
            {"炼蓝铁块": 3, "砂叶整圈种植": 1},
        )
        st, r_mis = lib.l1_screen(q_bloated, ablate=False)
        self.assertEqual(st, "INFEASIBLE")
        self.assertIsNotNone(r_mis)
        assert r_mis is not None
        self.assertEqual(r_mis["shapes"], [0, 1, 0])

        # 5x5 框塞 4 台 3x3 -> 二分删除法应将 [4, 0, 0] 精确缩减至极小不可行 [2, 0, 0]！
        q_four_3x3 = _make_q([10, 10, 5, 5], {"炼蓝铁块": 4})
        st2, r_mis2 = lib.l1_screen(q_four_3x3, ablate=False)
        self.assertEqual(st2, "INFEASIBLE")
        self.assertIsNotNone(r_mis2)
        assert r_mis2 is not None
        self.assertEqual(r_mis2["shapes"], [2, 0, 0])

        # 验证二级桶索引：(kind, has_core) -> sum(shapes)
        self.assertIn(1, lib._buckets[("L1", False)])
        self.assertIn(2, lib._buckets[("L1", False)])
        # 仅含 1 台 3x3 的 5x5 块刚体总数为 1 < 2，不会误中 [2, 0, 0]，也不会误中 [0, 1, 0]
        self.assertEqual(lib.violated_by(_make_q([10, 10, 5, 5], {"炼蓝铁块": 1})), [])
        # 含 3 台 3x3 的 5x5 块刚体总数为 3 >= 2，命中 [2, 0, 0] MIS 宽割！
        self.assertEqual(len(lib.violated_by(_make_q([10, 10, 5, 5], {"炼蓝铁块": 3}))), 1)


class TestAcceptParallelSplitAndCulpritExtraction(unittest.TestCase):
    def test_culprit_extraction_prioritizes_jammed_units_and_traces_product_chain(
        self,
    ) -> None:
        drawing = {
            "版本": 1,
            "摆件": [
                {
                    "号": 10,
                    "名": "电池封装1",
                    "种类": "封装机",
                    "矩形": [4, 4, 6, 4],
                    "有电": True,
                    "端口": [{"格": [9, 5], "边": "右", "出": True, "接通": True}],
                },
                {
                    "号": 11,
                    "名": None,
                    "种类": "汇流器",
                    "矩形": [10, 5, 1, 1],
                    "有电": None,
                    "端口": [
                        {"格": [10, 5], "边": "左", "出": False, "接通": True},
                        {"格": [10, 5], "边": "右", "出": True, "接通": True},
                    ],
                },
                {
                    "号": 12,
                    "名": "电池箱",
                    "种类": "协议储存箱",
                    "矩形": [11, 4, 3, 3],
                    "有电": True,
                    "端口": [{"格": [11, 5], "边": "左", "出": False, "接通": True}],
                },
                {
                    "号": 20,
                    "名": "缺电炉",
                    "种类": "精炼炉",
                    "矩形": [30, 30, 3, 3],
                    "有电": True,
                    "端口": [],
                },
            ],
        }
        joint_doc = {
            "首测": {"入环步": 100, "周期": 40, "交付": [3, 3], "通过": True},
            "堵仓": [
                {
                    "堵仓": [True, False],
                    "步": 4000,
                    "放开后": {
                        "入环步": 200,
                        "周期": 40,
                        "交付": [1, 3],
                        "通过": False,
                        "异常摆件": [
                            {
                                "号": 31,
                                "名": "饥饿机",
                                "种类": "研磨机",
                                "矩形": [20, 20, 6, 4],
                                "堵塞": False,
                                "饥饿": True,
                            },
                            {
                                "号": 32,
                                "名": "死锁机",
                                "种类": "塑形机",
                                "矩形": [15, 15, 3, 3],
                                "堵塞": True,
                                "饥饿": False,
                            },
                        ],
                    },
                }
            ],
            "通过": False,
        }
        bat_doc = {"缺电单位": [20]}
        c_units, c_rects = extract_culprit_units_from_reports(
            drawing,
            joint_doc=joint_doc,
            battery_doc=bat_doc,
            joint_ok=False,
            battery_ok=False,
            capsule_ok=True,
        )
        # 堵塞机器 (号=32) 必须排在首位！且包含饥饿机 (31)、ip-check 缺电炉 (20)、电池链汇流器 (11) 与储存箱 (12)
        self.assertEqual(c_units[0]["号"], 32)
        self.assertTrue(c_units[0]["堵塞"])
        self.assertEqual(c_rects[0], [15, 15, 3, 3])
        found_ids = {u["号"] for u in c_units}
        self.assertTrue({32, 31, 20, 11, 12}.issubset(found_ids))

        rep_default = AcceptanceReport(passed=True)
        self.assertEqual(rep_default.culprit_units, [])
        self.assertEqual(rep_default.culprit_rects, [])
        prefs = _split_cpu_prefixes_3way(3)
        self.assertEqual(len(prefs), 3)



    def test_real_three_process_certify_full_factory_and_joint_probe_culprits(self) -> None:
        from 重写.accept import certify_full_factory

        manifest = {
            "版本": 1,
            "施工": [
                {"种类": ["协议核心", "上下"], "名": "核", "位置": [20, 0]},
                {"种类": ["供电桩"], "名": "桩1", "位置": [15, 0]},
                {"种类": ["制造", "精炼炉", "右"], "名": "饥饿炉", "位置": [10, 0]},
            ],
            "开局": [],
        }
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            wd = Path(td)
            rep = certify_full_factory(
                manifest,
                target_empty_rect=[6, 6],
                out_dir=wd,
                workers=3,
                timeout_per_stage_s=30.0,
            )
            self.assertTrue(rep.static_zero_ok, msg=str(rep.reasons))
            self.assertTrue(rep.powered_ok)
            self.assertTrue(rep.empty_rect_ok)
            self.assertIsNotNone(rep.verified_empty_rect)
            self.assertEqual(len(rep.verified_empty_rect or []), 4)
            self.assertFalse(rep.passed)
            self.assertTrue(any(u.get("名") == "饥饿炉" for u in rep.culprit_units))
            self.assertIn([10, 0, 3, 3], rep.culprit_rects)
            joint_doc = json.loads((wd / "双品验收.json").read_text(encoding="utf-8"))
            self.assertTrue(
                any(u.get("名") == "饥饿炉" for u in (joint_doc.get("首测", {}).get("异常摆件") or []))
            )
            summary_doc = json.loads((wd / "整厂认证汇总.json").read_text(encoding="utf-8"))
            self.assertIn([10, 0, 3, 3], summary_doc["culprit_rects"])



    def test_l1_empty_obstacle_wildcard_matching_and_unnormalized_4tuple_bottom_wall_guard(
        self,
    ) -> None:
        # 1) 未归一化 4 元组底墙规则 is_rule_dim_monotone 必须返回 False（对齐 upper.py:132）
        raw_4tuple_bottom = {
            "kind": "L1",
            "static_only": True,
            "w": 6,
            "h": 6,
            "fixture": {"walls": [["下", 1, "源矿", 5]], "core": None, "reserves": []},
            "shapes": [0, 1, 0],
        }
        self.assertFalse(is_rule_dim_monotone(raw_4tuple_bottom))

        # 2) 无障碍 L1 宽割（如 h <= 3 塞不下 5x5）必须通配命中含核、含墙、含空地的查询块！
        lib = CutLibrary()
        q_empty_3x3_5x5 = _make_q([1, 1, 3, 3], {"砂叶半圈种植": 1})
        st, _ = lib.l1_screen(q_empty_3x3_5x5, ablate=True)
        self.assertEqual(st, "INFEASIBLE")

        q_with_wall = _make_q(
            [0, 10, 20, 3],
            {"砂叶半圈种植": 1},
            walls=[{"边": "左", "起": 10, "矿": "源矿"}],
        )
        self.assertGreaterEqual(len(lib.violated_by(q_with_wall)), 1)

        q_with_reserve = _make_q(
            [5, 5, 20, 3],
            {"砂叶半圈种植": 1},
            reserves=[[20, 5, 2, 2]],
        )
        self.assertGreaterEqual(len(lib.violated_by(q_with_reserve)), 1)

        q_with_core = _make_q(
            [10, 10, 3, 20],
            {"砂叶半圈种植": 1},
            core={
                "左上": [10, 10],
                "取货轴": "左右",
                "出矿": [],
                "收货": [],
            },
        )
        self.assertGreaterEqual(len(lib.violated_by(q_with_core)), 1)

    def test_record_infeasible_calibrates_small_box_when_t_prove_missing_and_skips_70x70_if_unproven(
        self,
    ) -> None:
        from time import sleep as _sleep

        # 6x6 框放 2 台 3x3（L1 可行且非 0ms 算术秒杀），传 already_proven_relaxed=True, prove_elapsed_s=None, budget_s=2000.0
        q_small = _make_q(
            [10, 10, 6, 6],
            {"炼蓝铁块": 2},
            pins=[
                {"id": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 15], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 15], "格": None},
            ],
        )
        calls_cal: list[tuple[int, int, float]] = []

        def calibrating_prover(q_cand: dict[str, Any], budget_s: float, **_kw: Any) -> bool:
            _, _, cw, ch = (int(v) for v in q_cand["框"])
            calls_cal.append((cw, ch, float(budget_s)))
            if cw == 6 and ch == 6:
                _sleep(0.02)
                return True
            return False

        lib_cal = CutLibrary()
        r_cal = lib_cal.record_infeasible(
            q_small,
            already_proven_relaxed=True,
            prove_fn=calibrating_prover,
            power_scope="relaxed_ignore",
            budget_s=2000.0,
            prove_elapsed_s=None,
        )
        self.assertIsNotNone(r_cal)
        # 首调必须在原小框 (6, 6) 标定真实 t_prove，后续 (70, 6) / (6, 70) 预算必须严格被小框实测耗时封顶（<< 1.0s，绝非 2000s！）
        self.assertEqual(calls_cal[0][:2], (6, 6))
        big_calls = [b for cw, ch, b in calls_cal[1:] if cw >= 70 or ch >= 70]
        self.assertEqual(len(big_calls), 2)
        for b_big in big_calls:
            self.assertLess(b_big, 0.5)

        # 若原小框 (6, 6) 未在 prove_fn 下证死，直接返回 base_rule 绝不跑 70x70 大沙盒！
        calls_unproven: list[tuple[int, int]] = []

        def unproven_prover(q_cand: dict[str, Any], budget_s: float, **_kw: Any) -> bool:
            _, _, cw, ch = (int(v) for v in q_cand["框"])
            calls_unproven.append((cw, ch))
            return False

        lib_unp = CutLibrary()
        r_unp = lib_unp.record_infeasible(
            q_small,
            already_proven_relaxed=True,
            prove_fn=unproven_prover,
            power_scope="relaxed_ignore",
            budget_s=2000.0,
            prove_elapsed_s=None,
        )
        self.assertIsNotNone(r_unp)
        assert r_unp is not None
        self.assertEqual((r_unp["w"], r_unp["h"]), (6, 6))
        self.assertEqual(calls_unproven, [(6, 6)])


if __name__ == "__main__":
    unittest.main()
