"""`重写/spec.py` 全量单元测试：真规则几何、47 种墙口空隙、0..6 专收储存箱、核心边界与契约校验。"""

from __future__ import annotations

import ast
import os
from pathlib import Path
import unittest

from 重写 import spec


class TestSpecAndRules(unittest.TestCase):
    def test_catalog_219_invariants(self) -> None:
        self.assertEqual(spec.RATE_UNIT, 20)
        self.assertEqual(spec.TARGETS, {"高容谷地电池": 12, "精选荞愈胶囊": 11})
        self.assertEqual(len(spec.SPECS), 26)
        self.assertEqual(len(spec.ITEMS), 19)
        self.assertEqual(sum(int(v["台数"]) for v in spec.SPECS.values()), 219)

        sand_half = spec.spec_io_variants("砂叶半圈种植", half_leaf_three_way=True)
        self.assertEqual(len(sand_half), 2)
        self.assertIn(([("砂叶种子", 20)], [("砂叶", 10), ("砂叶", 10)]), sand_half)

        crush_on = spec.spec_io_variants("砂叶半载粉碎", half_leaf_three_way=True)
        self.assertIn(
            ([("砂叶", 10)], [("砂叶粉末", 10), ("砂叶粉末", 10), ("砂叶粉末", 10)]),
            crush_on,
        )
        crush_off = spec.spec_io_variants("砂叶半载粉碎", half_leaf_three_way=False)
        self.assertEqual(len(crush_off), 1)

    def test_47_wall_gap_layouts_exact(self) -> None:
        layouts = spec.WALL_GAP_LAYOUTS
        self.assertEqual(len(layouts), 47)
        border_cells = {(0, y) for y in range(70)} | {(x, 69) for x in range(70)}
        self.assertEqual(len(border_cells), 139)

        seen_gaps = set()
        penalties = {0: 0, 2: 0, 9: 0}
        for idx, lay in enumerate(layouts):
            self.assertEqual(lay.index, idx)
            self.assertEqual(len(lay.left_starts), 23)
            self.assertEqual(len(lay.bottom_starts), 23)
            seen_gaps.add(lay.gap_cell)
            penalties[lay.h_penalty] += 1

            occ: set[tuple[int, int]] = set()
            for y0 in lay.left_starts:
                self.assertTrue(0 <= y0 <= 67)
                for dy in range(3):
                    cell = (0, y0 + dy)
                    self.assertNotIn(cell, occ)
                    occ.add(cell)
            for x0 in lay.bottom_starts:
                self.assertTrue(0 <= x0 <= 67)
                for dx in range(3):
                    cell = (x0 + dx, 69)
                    self.assertNotIn(cell, occ)
                    occ.add(cell)

            self.assertEqual(len(occ), 138)
            self.assertEqual(border_cells - occ, {lay.gap_cell})

            for cut_y in lay.allowed_left_cuts:
                self.assertFalse(any(t < cut_y < t + 3 for t in lay.left_starts))
            for cut_x in lay.allowed_bottom_cuts:
                self.assertFalse(any(t < cut_x < t + 3 for t in lay.bottom_starts))

        self.assertEqual(len(seen_gaps), 47)
        self.assertEqual(penalties, {9: 3, 2: 4, 0: 40})

    def test_ore_and_storage_policies(self) -> None:
        free_ores = spec.enumerate_ore_splits(spec.WallPolicy.FREE_47_GAP_FREE_ORE)
        fixed_ores = spec.enumerate_ore_splits(spec.WallPolicy.FIXED_SPEC)
        self.assertEqual(len(free_ores), 7)
        self.assertEqual(len(fixed_ores), 1)
        for row in free_ores:
            self.assertEqual(row["核心"]["源矿"] + row["墙口"]["源矿"], 18)
            self.assertEqual(row["核心"]["蓝铁矿"] + row["墙口"]["蓝铁矿"], 34)
            self.assertEqual(sum(row["核心"].values()), 6)
            self.assertEqual(sum(row["墙口"].values()), 46)

        self.assertTrue(spec.FacilityPolicy().allow_product_merge)
        a0_nomerge = spec.enumerate_storage_allocations(
            spec.FacilityPolicy(storage_policy="CORE_DIRECT_0", allow_product_merge=False)
        )
        self.assertEqual(len(a0_nomerge), 1)
        self.assertEqual(a0_nomerge[0]["成品箱"], [])

        a0_merge = spec.enumerate_storage_allocations(
            spec.FacilityPolicy(storage_policy="CORE_DIRECT_0")
        )
        self.assertEqual(len(a0_merge), 12)
        self.assertTrue(all(x["成品箱"] == [] for x in a0_merge))

        a2_nomerge = spec.enumerate_storage_allocations(
            spec.FacilityPolicy(storage_policy="TWO_BOXES", allow_product_merge=False)
        )
        self.assertEqual(len(a2_nomerge), 1)
        self.assertEqual(len(a2_nomerge[0]["成品箱"]), 2)
        self.assertEqual(a2_nomerge[0]["核心收货"], [])

        a2_merge = spec.enumerate_storage_allocations(
            spec.FacilityPolicy(storage_policy="TWO_BOXES")
        )
        self.assertEqual(len(a2_merge), 12)
        self.assertTrue(all(len(x["成品箱"]) == 2 and not x["核心收货"] for x in a2_merge))

        afree = spec.enumerate_storage_allocations(
            spec.FacilityPolicy(storage_policy="FREE_0_TO_6", allow_product_merge=False)
        )
        box_counts = {len(x["成品箱"]) for x in afree}
        self.assertEqual(box_counts, {0, 1, 2, 3, 4, 5, 6})
        for x in afree:
            tot = {"高容谷地电池": 0, "精选荞愈胶囊": 0}
            for b in x["成品箱"]:
                self.assertTrue(1 <= len(b["带"]) <= 3)
                for it, r in b["带"]:
                    self.assertEqual(it, b["品"])
                    tot[it] += r
            for r in x["核心收货"]:
                tot[r["货"]] += r["速"] * r["数"]
            self.assertEqual(tot, spec.TARGETS)

        amerge = spec.enumerate_storage_allocations(
            spec.FacilityPolicy(storage_policy="FREE_0_TO_6", allow_product_merge=True)
        )
        self.assertGreater(len(amerge), len(afree))
        self.assertTrue(
            any(
                len(x["成品箱"]) == 2
                and all(len(b["带"]) == 1 for b in x["成品箱"])
                and not x["核心收货"]
                for x in amerge
            )
        )

    def test_core_bound_true_rules(self) -> None:
        # 1) Y=0 存货边紧贴上外墙（取货轴="左右"）合法；取货轴="上下" 因丢 3 个取货口非法
        q_top_ok = spec.make_problem("219", core_pos=[30, 0], core_axis="左右")
        self.assertTrue(spec.core_bound_valid(q_top_ok))
        with self.assertRaises(ValueError):
            spec.make_problem("219", core_pos=[30, 0], core_axis="上下")

        # 2) X=61 存货边紧贴右外墙（取货轴="上下"）合法
        q_right_ok = spec.make_problem("219", core_pos=[61, 30], core_axis="上下")
        self.assertTrue(spec.core_bound_valid(q_right_ok))

        # 3) 核心近左墙窄走廊真界（《求解约束.txt》核心离带）：
        with self.assertRaises(ValueError):
            spec.make_problem("219", core_pos=[1, 10], core_axis="上下")
        with self.assertRaises(ValueError):
            spec.make_problem("219", gap_index=0, core_pos=[2, 1], core_axis="上下")
        q_x2_ok = spec.make_problem("219", gap_index=2, core_pos=[2, 2], core_axis="上下")
        self.assertTrue(spec.core_bound_valid(q_x2_ok))
        q_x3_ok = spec.make_problem("219", core_pos=[3, 10], core_axis="上下")
        self.assertTrue(spec.core_bound_valid(q_x3_ok))
        with self.assertRaises(ValueError):
            spec.make_problem("219", core_pos=[3, 10], core_axis="左右")

        # 4) gap == 0 纯 9x9 核心子块跨分界线直接出矿与直接进货
        pure_core = {
            "根框": [70, 70],
            "框": [20, 20, 9, 9],
            "规格": {},
            "成品箱": [],
            "墙口": [],
            "核心": {
                "左上": [20, 20],
                "取货轴": "左右",
                "出矿": [{"矿": "源矿", "数": 6}],
                "收货": [{"货": "高容谷地电池", "速": 4, "数": 3}],
            },
            "空地": [],
            "过界带": [
                {"id": i, "边": "左", "向": "出", "货": "源矿", "速": 20, "段": [20, 28], "格": None}
                for i in range(3)
            ]
            + [
                {"id": 3 + i, "边": "右", "向": "出", "货": "源矿", "速": 20, "段": [20, 28], "格": None}
                for i in range(3)
            ]
            + [
                {"id": 6 + i, "边": "下", "向": "进", "货": "高容谷地电池", "速": 4, "段": [20, 28], "格": None}
                for i in range(3)
            ],
            "供电": spec.default_power_spec(),
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        spec.validate_subblock_contract(pure_core)
        bad_in = dict(pure_core, 边界规则=spec.default_boundary_rules(direct_mode="out_only"))
        self.assertFalse(spec.core_bound_valid(bad_in))

    def test_empty_rect_and_clipping_and_pruning(self) -> None:
        self.assertTrue(spec.empty_rect_valid([64, 0, 6, 6]))
        self.assertTrue(spec.empty_rect_valid([2, 0, 10, 8]))
        self.assertTrue(spec.empty_rect_valid([10, 62, 8, 6]))
        self.assertTrue(spec.empty_rect_valid([2, 61, 6, 6]))
        self.assertFalse(spec.empty_rect_valid([1, 10, 6, 6]))
        self.assertFalse(spec.empty_rect_valid([10, 63, 6, 6]))
        self.assertFalse(spec.empty_rect_valid([2, 62, 6, 6]))
        self.assertFalse(spec.empty_rect_valid([10, 10, 5, 12]))

        g_rect = [20, 20, 15, 12]
        tiles = [[0, 0, 27, 25], [27, 0, 43, 25], [0, 25, 27, 45], [27, 25, 43, 45]]
        pieces = [p for t in tiles for p in spec.clip_empty_rect(g_rect, t)]
        self.assertEqual(len(pieces), 4)
        self.assertEqual(sum(p[2] * p[3] for p in pieces), 15 * 12)

        self.assertFalse(spec.can_prune_empty_rect_branch(1092, 28, (1092, 21)))
        self.assertTrue(spec.can_prune_empty_rect_branch(1092, 21, (1092, 21)))
        self.assertTrue(spec.can_prune_empty_rect_branch(1091, 33, (1092, 21)))

    def test_unlocked_subblock_contracts_and_benchmarks(self) -> None:
        # 1) 3x3 单机塞入 3x3 紧框（双侧顶线 + 框外 12x12 共享供电桩 [8, 10]）
        tight_3x3 = {
            "根框": [70, 70],
            "框": [10, 10, 3, 3],
            "规格": {"碎源矿": 1},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "左", "向": "进", "货": "源矿", "速": 20, "段": [10, 12], "格": 11},
                {"id": 1, "边": "右", "向": "出", "货": "源石粉末", "速": 20, "段": [10, 12], "格": 11},
            ],
            "供电": {"mode": "fixed_shared", "fixed_poles": [[8, 10]], "forbidden_poles": []},
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        spec.validate_subblock_contract(tight_3x3)

        # 2) 骑分界线 2x2 共享供电桩 [9, 10]（骑 x=10 分界线，占 (10,10) 与 (10,11)）
        straddle_pole_block = {
            "根框": [70, 70],
            "框": [10, 10, 4, 4],
            "规格": {"碎源矿": 1},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "左", "向": "进", "货": "源矿", "速": 20, "段": [10, 13], "格": 12},
                {"id": 1, "边": "右", "向": "出", "货": "源石粉末", "速": 20, "段": [10, 13], "格": 12},
            ],
            "供电": {"mode": "fixed_shared", "fixed_poles": [[9, 10]], "forbidden_poles": []},
            "边界规则": spec.default_boundary_rules(direct_mode="both"),
        }
        spec.validate_subblock_contract(straddle_pole_block)
        # 若过界带钉在被骑线桩占据的 (10, 11) 上，必须报错拦截
        clash_pin = dict(
            straddle_pole_block,
            过界带=[
                {"id": 0, "边": "左", "向": "进", "货": "源矿", "速": 20, "段": [10, 13], "格": 11},
                {"id": 1, "边": "右", "向": "出", "货": "源石粉末", "速": 20, "段": [10, 13], "格": 12},
            ],
        )
        with self.assertRaises(ValueError):
            spec.validate_subblock_contract(clash_pin)

        # 3) w=1 左墙取货口直出窄条
        wall_strip = {
            "根框": [70, 70],
            "框": [0, 0, 1, 6],
            "规格": {},
            "成品箱": [],
            "墙口": [
                {"边": "左", "起": 0, "矿": "蓝铁矿"},
                {"边": "左", "起": 3, "矿": "源矿"},
            ],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [0, 5], "格": 1},
                {"id": 1, "边": "右", "向": "出", "货": "源矿", "速": 20, "段": [0, 5], "格": 4},
            ],
            "供电": spec.default_power_spec(),
            "边界规则": spec.default_boundary_rules(direct_mode="out_only"),
        }
        spec.validate_subblock_contract(wall_strip)

        # 4) 单箱混收两种成品必须被拦截
        q219 = spec.make_problem("219")
        with self.assertRaises(ValueError):
            bad_box = dict(
                q219,
                成品箱=[{"品": "高容谷地电池", "带": [("高容谷地电池", 4), ("精选荞愈胶囊", 4)]}],
            )
            spec.validate_subblock_contract(bad_box)

        # 5) 四档基准题 18 / 24 / 44 / 219 全量通过校验
        for case in ("18", "24", "44", "219"):
            q = spec.make_problem(
                case,
                interface_policy=spec.InterfacePolicy.PARALLEL_POOL_JOIN,
            )
            spec.validate_subblock_contract(q)
        for gap_idx in (0, 1, 12, 23, 24, 35, 46):
            q_gap = spec.make_problem(
                "219",
                gap_index=gap_idx,
                core_source_ores=gap_idx % 7,
                boxes=[{"品": "高容谷地电池", "带": [("高容谷地电池", 4)] * 3}],
            )
            spec.validate_subblock_contract(q_gap)
            self.assertEqual(
                spec.shape_counts(q_gap, include_boxes=True)[0]
                - spec.shape_counts(q_gap, include_boxes=False)[0],
                1,
            )

    def test_narrow_strip_splitter_and_bridge_track_area_bounds(self) -> None:
        # 1) 1x5 纯传送带横穿窄条（direct_mode="none", allow_boundary_bridge=False）
        belt_strip_1x5 = {
            "根框": [70, 70],
            "框": [10, 10, 1, 5],
            "规格": {},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": i, "边": "左", "向": "进", "货": "源矿", "速": 20, "段": [10, 14], "格": 10 + i}
                for i in range(5)
            ]
            + [
                {"id": 5 + i, "边": "右", "向": "出", "货": "源矿", "速": 20, "段": [10, 14], "格": 10 + i}
                for i in range(5)
            ],
            "供电": spec.default_power_spec("relaxed_ignore"),
            "边界规则": spec.default_boundary_rules(
                direct_mode="none",
                allow_boundary_bridge=False,
            ),
        }
        spec.validate_subblock_contract(belt_strip_1x5)

        # 若缩成 1x4 而仍有 5 进 5 出且无分汇/禁边界桥，则确实装不下 5 条横穿带
        belt_strip_too_small = dict(
            belt_strip_1x5,
            框=[10, 10, 1, 4],
            过界带=[
                dict(p, 段=[10, 13], 格=None)
                for p in belt_strip_1x5["过界带"]
            ],
        )
        with self.assertRaises(ValueError):
            spec.validate_subblock_contract(belt_strip_too_small)

        # 2) [10, 10, 1, 1] 单格 1x1 分流器块与汇流器块（out_only / none，含禁边界桥）
        for dmode in ("out_only", "none"):
            for allow_br in (False, True):
                splitter_1x1 = {
                    "根框": [70, 70],
                    "框": [10, 10, 1, 1],
                    "规格": {},
                    "成品箱": [],
                    "墙口": [],
                    "空地": [],
                    "过界带": [
                        {"id": 0, "边": "左", "向": "进", "货": "砂叶", "速": 20, "段": [10, 10], "格": 10},
                        {"id": 1, "边": "上", "向": "出", "货": "砂叶", "速": 10, "段": [10, 10], "格": 10},
                        {"id": 2, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [10, 10], "格": 10},
                    ],
                    "供电": spec.default_power_spec("relaxed_ignore"),
                    "边界规则": spec.default_boundary_rules(
                        direct_mode=dmode,
                        allow_boundary_bridge=allow_br,
                    ),
                }
                spec.validate_subblock_contract(splitter_1x1)

                merger_1x1 = {
                    "根框": [70, 70],
                    "框": [10, 10, 1, 1],
                    "规格": {},
                    "成品箱": [],
                    "墙口": [],
                    "空地": [],
                    "过界带": [
                        {"id": 0, "边": "左", "向": "进", "货": "砂叶", "速": 10, "段": [10, 10], "格": 10},
                        {"id": 1, "边": "上", "向": "进", "货": "砂叶", "速": 10, "段": [10, 10], "格": 10},
                        {"id": 2, "边": "右", "向": "出", "货": "砂叶", "速": 20, "段": [10, 10], "格": 10},
                    ],
                    "供电": spec.default_power_spec("relaxed_ignore"),
                    "边界规则": spec.default_boundary_rules(
                        direct_mode=dmode,
                        allow_boundary_bridge=allow_br,
                    ),
                }
                spec.validate_subblock_contract(merger_1x1)

        # 3) [10, 10, 1, 1] 单格双轴桥（2进+2出）与 [10, 10, 1, 3] 1xL 双轴桥走廊（4进+4出）
        for dmode in ("out_only", "none"):
            bridge_1x1 = {
                "根框": [70, 70],
                "框": [10, 10, 1, 1],
                "规格": {},
                "成品箱": [],
                "墙口": [],
                "空地": [],
                "过界带": [
                    {"id": 0, "边": "左", "向": "进", "货": "源矿", "速": 20, "段": [10, 10], "格": 10},
                    {"id": 1, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 10], "格": 10},
                    {"id": 2, "边": "右", "向": "出", "货": "源矿", "速": 20, "段": [10, 10], "格": 10},
                    {"id": 3, "边": "下", "向": "出", "货": "蓝铁矿", "速": 20, "段": [10, 10], "格": 10},
                ],
                "供电": spec.default_power_spec("relaxed_ignore"),
                "边界规则": spec.default_boundary_rules(
                    direct_mode=dmode,
                    allow_boundary_bridge=True,
                ),
            }
            spec.validate_subblock_contract(bridge_1x1)
            with self.assertRaises(ValueError):
                spec.validate_subblock_contract(
                    dict(
                        bridge_1x1,
                        边界规则=spec.default_boundary_rules(
                            direct_mode=dmode,
                            allow_boundary_bridge=False,
                        ),
                    )
                )

            bridge_corridor_1x3 = {
                "根框": [70, 70],
                "框": [10, 10, 1, 3],
                "规格": {},
                "成品箱": [],
                "墙口": [],
                "空地": [],
                "过界带": [
                    {"id": i, "边": "左", "向": "进", "货": "源矿", "速": 20, "段": [10, 12], "格": 10 + i}
                    for i in range(3)
                ]
                + [
                    {"id": 3, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 10], "格": 10},
                ]
                + [
                    {"id": 4 + i, "边": "右", "向": "出", "货": "源矿", "速": 20, "段": [10, 12], "格": 10 + i}
                    for i in range(3)
                ]
                + [
                    {"id": 7, "边": "下", "向": "出", "货": "蓝铁矿", "速": 20, "段": [10, 10], "格": 10},
                ],
                "供电": spec.default_power_spec("relaxed_ignore"),
                "边界规则": spec.default_boundary_rules(
                    direct_mode=dmode,
                    allow_boundary_bridge=True,
                ),
            }
            spec.validate_subblock_contract(bridge_corridor_1x3)
            with self.assertRaises(ValueError):
                spec.validate_subblock_contract(
                    dict(
                        bridge_corridor_1x3,
                        边界规则=spec.default_boundary_rules(
                            direct_mode=dmode,
                            allow_boundary_bridge=False,
                        ),
                    )
                )

    def test_from_legacy_contract_and_hygiene(self) -> None:
        legacy = {
            "版本": 1,
            "框": [0, 18, 26, 18],
            "规格": {
                "炼蓝铁块": 6,
                "碎蓝铁块": 6,
                "研致密蓝铁": 3,
                "炼钢块": 3,
                "砂叶整圈种植": 2,
                "砂叶满载采种": 1,
                "砂叶满载粉碎": 1,
            },
            "墙口": [{"边": "左", "起": 0, "数": 6, "矿": "蓝铁矿"}],
            "过界带": [
                {"边": "右", "向": "出", "货": "钢块", "速": 20, "格": 2 * i}
                for i in range(3)
            ],
        }
        converted = spec.from_legacy_contract(legacy)
        self.assertEqual([w["起"] for w in converted["墙口"]], [18, 21, 24, 27, 30, 33])
        self.assertEqual([p["格"] for p in converted["过界带"]], [18, 20, 22])
        spec.validate_subblock_contract(converted)

        # AST 导入零历史耦合 + 源码脱敏零命中核查
        pkg_dir = Path(spec.__file__).resolve().parent
        banned_pkg = "迭" + "代"
        banned_patch = "mock." + "patch"
        banned_alarm = "SIG" + "ALRM"
        banned_tmp = "/" + "tmp"
        banned_home = "/" + "home" + "/"
        user = os.environ.get("USER", "")
        for rel in ("__init__.py", "spec.py", "tests/__init__.py", "tests/test_spec.py"):
            content = (pkg_dir / rel).read_text(encoding="utf-8")
            tree = ast.parse(content, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(banned_pkg, alias.name)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(banned_pkg, node.module)
            self.assertNotIn(banned_pkg, content)
            self.assertNotIn(banned_patch, content)
            self.assertNotIn(banned_alarm, content)
            self.assertNotIn(banned_tmp, content)
            self.assertNotIn(banned_home, content)
            if user:
                self.assertNotIn(user, content)



    def test_zero_magic_root_free_219_wall_ore_quota_and_physics_bounds(self) -> None:
        self.assertEqual(spec.C_LEAF_MAX, 16)
        self.assertEqual(
            spec.F_MIN_HONEST,
            (0, 0, 0, 0, 0, 0, 0, 104, 113, 113, 113, 113, 113, 113, 138, 138, 138),
        )
        q219 = spec.make_problem("219")
        self.assertEqual(q219["空地"], [[6, 6]])
        self.assertIsNone(q219["核心"]["左上"])
        self.assertTrue(q219["边界规则"]["allow_product_merge"])
        spec.validate_subblock_contract(q219)
        nf_root = spec.compute_true_net_free(q219)
        self.assertEqual(nf_root["area"], 4900)
        self.assertEqual(nf_root["fixed_area"], 46 * 3 + 81 + 36)
        self.assertGreater(nf_root["t_min"], 0)
        self.assertGreater(nf_root["net_free"], 0)

        # 块级墙口配额契约（几何槽位不含逐口绑定时按配额核算物料守恒与净余格）
        q_quota = {
            "根框": [70, 70],
            "框": [0, 0, 10, 9],
            "规格": {"炼蓝铁块": 1, "碎源矿": 1},
            "成品箱": [],
            "墙口": [
                {"边": "左", "起": 0},
                {"边": "左", "起": 3},
                {"边": "左", "起": 6},
            ],
            "墙口配额": {"蓝铁矿": 1, "源矿": 1},
            "空地": [],
            "过界带": [
                {"id": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 8], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "源石粉末", "速": 20, "段": [0, 8], "格": None},
            ],
            "供电": spec.default_power_spec("self_contained"),
            "边界规则": spec.default_boundary_rules(),
        }
        qn_quota = spec.normalize_contract(q_quota)
        self.assertEqual(qn_quota["墙口配额"], {"蓝铁矿": 1, "源矿": 1})
        self.assertEqual(qn_quota["边界规则"]["墙口配额"], {"蓝铁矿": 1, "源矿": 1})
        spec.validate_subblock_contract(qn_quota)
        nf_q = spec.compute_true_net_free(qn_quota)
        self.assertEqual(nf_q["pole_lb_area"], 4)
        self.assertEqual(nf_q["fixed_area"], 9)
        s_dev, r_dev, act_w, core_ch = spec.min_machine_io_channels(qn_quota)
        self.assertEqual((s_dev, r_dev, act_w, core_ch), (4, 2, 2, 0))


if __name__ == "__main__":
    unittest.main()
