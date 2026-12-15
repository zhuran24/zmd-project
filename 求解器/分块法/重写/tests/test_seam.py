"""`重写/seam.py` 零魔数 `A_SingleClean_K1` 跨缝合拢器、精确微型 CP-SAT 选口/选桩与源码门禁单元测试。"""

from __future__ import annotations

import ast
import copy
from dataclasses import dataclass, field
from pathlib import Path
import re
import unittest

from 重写.cuts import CutLibrary
from 重写.leaf import prove_relaxation_infeasible, solve_leaf
from 重写.seam import (
    _FallbackWitness,
    _witness_satisfies_slot_forbids,
    extract_internal_links,
    find_direct_pool_match,
    luby_multiplier,
    propose_slots_micro_cpsat,
    resolve_poles_min_cover_cpsat,
    solve_and_join_children,
)
from 重写.spec import InterfacePolicy, PowerPolicy, normalize_contract


@dataclass
class _StubLeafRes:
    status: str
    witnesses: list[_FallbackWitness] = field(default_factory=list)
    proven_infeasible: bool = False
    power_mode: str = "relaxed_shared_pool"
    direct_mode: str = "both"
    allow_boundary_bridge: bool = True
    elapsed_s: float = 0.01
    engine: str = "exact"
    stats: dict = field(default_factory=dict)


def _mk_q(
    frame: list[int],
    specs: dict[str, int] | None = None,
    *,
    pins: list[dict] | None = None,
    walls: list[dict] | None = None,
    core: dict | None = None,
    empty: list[list[int]] | None = None,
    power_mode: str = "relaxed_shared_pool",
    direct_mode: str = "both",
    allow_boundary_bridge: bool = True,
) -> dict:
    doc: dict = {
        "根框": [70, 70],
        "框": list(frame),
        "规格": dict(specs or {}),
        "成品箱": [],
        "墙口": list(walls or []),
        "空地": list(empty or []),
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
        doc["核心"] = copy.deepcopy(core)
    return normalize_contract(doc)


class TestZeroMagicSeamJoinPipeline(unittest.TestCase):
    def test_luby_sequence_and_propose_slots_micro_cpsat_exact_big_m(self) -> None:
        """核验无参数 Luby 序列与精确 `big_M = 1 + sum(seg_hi - seg_lo)` 慢块多口联合兼容选口。"""
        seq = [luby_multiplier(k) for k in range(1, 16)]
        self.assertEqual(seq, [1, 1, 2, 1, 1, 2, 4, 1, 1, 2, 1, 1, 2, 4, 8])

        q_slow = _mk_q(
            [0, 0, 10, 10],
            {"炼蓝铁块": 2},
            pins=[
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 9], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 9], "格": None},
            ],
            empty=[[9, 0, 1, 2]],  # 堵住右边界 y=0, 1
        )
        q_fast = _mk_q(
            [10, 0, 10, 10],
            {"碎蓝铁块": 2},
            pins=[
                {"id": 1, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "段": [0, 9], "格": None},
                {"id": 2, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "段": [0, 9], "格": None},
            ],
        )
        links, _ = extract_internal_links([q_slow, q_fast])

        w_slow = _FallbackWitness(
            manifest={"版本": 1, "施工": [], "开局": []},
            pins=[
                {"id": 1, "index": 0, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 8, "位置": [9, 8], "外邻格": [10, 8]},
                {"id": 2, "index": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 9, "位置": [9, 9], "外邻格": [10, 9]},
            ],
            poles=[],
            new_poles=[],
            occupied_cells=set(),
            exposed_ports=[],
            nets=[],
            bodies=[],
        )
        w_fast = _FallbackWitness(
            manifest={"版本": 1, "施工": [], "开局": []},
            pins=[
                {"id": 1, "index": 0, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "口坐标": 2, "位置": [10, 2], "外邻格": [9, 2]},
                {"id": 2, "index": 1, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "口坐标": 3, "位置": [10, 3], "外邻格": [9, 3]},
            ],
            poles=[],
            new_poles=[],
            occupied_cells=set(),
            exposed_ports=[],
            nets=[],
            bodies=[],
        )
        pools = {0: [w_slow], 1: [w_fast]}
        forbid_sets: set[tuple[tuple[int, int], ...]] = set()

        # 慢块耗时 3200ms > 快块 150ms：精确词典序必 100% 完整命中慢块双口 (8, 9)，且绝不选被空地覆盖的 y=0, 1
        slots1 = propose_slots_micro_cpsat(
            [q_slow, q_fast], links, pools, forbid_sets, block_obs_ms={0: 3200, 1: 150}
        )
        self.assertEqual(slots1, {1: 8, 2: 9})

        # 封禁 (8, 9) 后自动切换到快块现成见证双口 (2, 3)
        forbid_sets.add(tuple(sorted(slots1.items())))
        slots2 = propose_slots_micro_cpsat(
            [q_slow, q_fast], links, pools, forbid_sets, block_obs_ms={0: 3200, 1: 150}
        )
        self.assertEqual(slots2, {1: 2, 2: 3})

    def test_min_cover_shared_poles_and_dual_mouth_flip_fallback(self) -> None:
        """核验最小集合覆盖选桩（1 根共享桩替代 2 根重叠桩）及双侧顶脸在松侧无解时自动翻转紧侧消解。"""
        parent_q = _mk_q(
            [0, 10, 10, 6],
            {"炼蓝铁块": 1, "碎蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [11, 11], "格": 11},
            ],
            power_mode="self_contained",
        )
        # 故意让右块 q_b 面积更大（rho 更松），但右块禁顶 [4,11,"左"] 时返回 INFEASIBLE，而左块 q_a 禁顶 [3,11,"右"] 可解！
        q_a = _mk_q(
            [0, 10, 4, 6],
            {"炼蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                {"id": 77, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [11, 11], "格": None},
            ],
        )
        q_b = _mk_q(
            [4, 10, 6, 6],
            {"碎蓝铁块": 1},
            pins=[
                {"id": 77, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "段": [11, 11], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [11, 11], "格": 11},
            ],
        )

        # 左块初解顶右边界 x=3，右块顶左边界 x=4，且两块分别放了重叠桩 (3,14) 与 (4,14)，其中共享骑线桩 (3,14) 一颗即可同时覆盖两台机器！
        wit_a_bad = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    {"种类": ["传送带", "左", "右"], "位置": [0, 11]},
                    {"种类": ["制造", "精炼炉", "右"], "名": "炉A", "位置": [1, 10]},
                    {"种类": ["供电桩"], "名": "骑线桩", "位置": [3, 14]},
                ],
                "开局": [],
            },
            pins=[
                {"id": 0, "index": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "口坐标": 11, "位置": [0, 11], "外邻格": [-1, 11], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
                {"id": 77, "index": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 11, "位置": [3, 11], "外邻格": [4, 11], "本侧件": "精炼炉", "非运输顶线": True, "桥顶线": False},
            ],
            poles=[(3, 14)],
            new_poles=[(3, 14)],
            occupied_cells={(0, 11)} | {(gx, gy) for gx in range(1, 4) for gy in range(10, 13)} | {(3, 14), (3, 15)},
            exposed_ports=[
                {"格": [0, 11], "边": "左", "出": False, "外邻格": [-1, 11], "种类": "传送带"},
                {"格": [3, 11], "边": "右", "出": True, "外邻格": [4, 11], "种类": "精炼炉"},
            ],
            nets=[],
            bodies=[],
        )
        wit_a_fixed = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    {"种类": ["制造", "精炼炉", "右"], "名": "炉A", "位置": [0, 10]},
                    {"种类": ["传送带", "左", "右"], "位置": [3, 11]},
                    {"种类": ["供电桩"], "名": "骑线桩", "位置": [3, 14]},
                ],
                "开局": [],
            },
            pins=[
                {"id": 0, "index": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "口坐标": 11, "位置": [0, 11], "外邻格": [-1, 11], "本侧件": "精炼炉", "非运输顶线": True, "桥顶线": False},
                {"id": 77, "index": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 11, "位置": [3, 11], "外邻格": [4, 11], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
            ],
            poles=[(3, 14)],
            new_poles=[(3, 14)],
            occupied_cells={(3, 11)} | {(gx, gy) for gx in range(0, 3) for gy in range(10, 13)} | {(3, 14), (3, 15)},
            exposed_ports=[
                {"格": [0, 11], "边": "左", "出": False, "外邻格": [-1, 11], "种类": "精炼炉"},
                {"格": [3, 11], "边": "右", "出": True, "外邻格": [4, 11], "种类": "传送带"},
            ],
            nets=[],
            bodies=[],
        )
        wit_b = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    {"种类": ["制造", "粉碎机", "右"], "名": "碎B", "位置": [4, 10]},
                    *[{"种类": ["传送带", "左", "右"], "位置": [x, 11]} for x in range(7, 10)],
                    {"种类": ["供电桩"], "名": "重叠冗余桩", "位置": [4, 14]},
                ],
                "开局": [],
            },
            pins=[
                {"id": 77, "index": 0, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "口坐标": 11, "位置": [4, 11], "外邻格": [3, 11], "本侧件": "粉碎机", "非运输顶线": True, "桥顶线": False},
                {"id": 1, "index": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "口坐标": 11, "位置": [9, 11], "外邻格": [10, 11], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
            ],
            poles=[(4, 14)],
            new_poles=[(4, 14)],
            occupied_cells={(gx, gy) for gx in range(4, 7) for gy in range(10, 13)} | {(7, 11), (8, 11), (9, 11)} | {(4, 14), (5, 14), (4, 15), (5, 15)},
            exposed_ports=[
                {"格": [4, 11], "边": "左", "出": False, "外邻格": [3, 11], "种类": "粉碎机"},
                {"格": [9, 11], "边": "右", "出": True, "外邻格": [10, 11], "种类": "传送带"},
            ],
            nets=[],
            bodies=[],
        )

        # 验证微型最小集合覆盖选桩：从重叠候选 {(3,14), (4,14)} 中精确选出 1 颗共享桩覆盖双块
        min_poles, confs = resolve_poles_min_cover_cpsat(parent_q, [q_a, q_b], [wit_a_fixed, wit_b])
        self.assertIsNotNone(min_poles)
        self.assertEqual(len(min_poles), 1)
        self.assertEqual(confs, [])

        def _flip_stub(q_sub: dict, *a, **kw) -> _StubLeafRes:
            if q_sub["框"][0] == 4:
                if [4, 11, "左"] in q_sub["边界规则"].get("forbid_mouth_cells", []):
                    return _StubLeafRes("INFEASIBLE", [], proven_infeasible=True)
                return _StubLeafRes("FEASIBLE", [wit_b])
            if [3, 11, "右"] in q_sub["边界规则"].get("forbid_mouth_cells", []):
                return _StubLeafRes("FEASIBLE", [wit_a_fixed])
            return _StubLeafRes("FEASIBLE", [wit_a_bad])

        res = solve_and_join_children(
            parent_q,
            [q_a, q_b],
            cut_library=CutLibrary(),
            solve_leaf_fn=_flip_stub,
            budget_s=5.0,
            workers=2,
        )
        self.assertEqual(res.status, "FEASIBLE", res.notes)
        self.assertTrue(res.report.passed)
        poles_final = [tuple(u["位置"]) for u in res.witness.manifest["施工"] if u["种类"][0] == "供电桩"]
        self.assertEqual(len(poles_final), 1)

    def test_real_3_block_a_single_clean_k1_join_endfield_sim_zero_step(self) -> None:
        """真实 3 块闭合整厂走 `A_SingleClean_K1` + `S4` + `E3_HybridRace` 并通过 `endfield-sim --走 0`。"""
        walls = [{"边": "左", "起": 10, "矿": "蓝铁矿"}]
        core = {
            "左上": [14, 10],
            "取货轴": "上下",
            "出矿": [],
            "收货": [{"货": "蓝铁粉末", "速": 20, "数": 1}],
        }
        parent_q = _mk_q(
            [0, 10, 23, 9],
            {"炼蓝铁块": 1, "碎蓝铁块": 1},
            walls=walls,
            core=core,
            power_mode="self_contained",
        )
        q0 = _mk_q(
            [0, 10, 6, 9],
            {"炼蓝铁块": 1},
            walls=walls,
            pins=[{"id": 101, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 18], "格": None}],
        )
        q1 = _mk_q(
            [6, 10, 6, 9],
            {"碎蓝铁块": 1},
            pins=[
                {"id": 101, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "段": [10, 18], "格": None},
                {"id": 102, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [10, 18], "格": None},
            ],
        )
        q2 = _mk_q(
            [12, 10, 11, 9],
            {},
            core=core,
            pins=[{"id": 102, "边": "左", "向": "进", "货": "蓝铁粉末", "速": 20, "段": [10, 18], "格": None}],
        )
        res = solve_and_join_children(
            parent_q,
            [q0, q1, q2],
            cut_library=CutLibrary(),
            solve_leaf_fn=solve_leaf,
            prove_relaxed_fn=prove_relaxation_infeasible,
            interface_policy=InterfacePolicy.PARALLEL_POOL_JOIN,
            power_policy=PowerPolicy.SHARED_RELAXED_CUT,
            budget_s=15.0,
            workers=3,
        )
        self.assertEqual(res.status, "FEASIBLE", res.notes)
        self.assertIsNotNone(res.report)
        self.assertTrue(res.report.passed, res.report.reasons)
        self.assertTrue(res.report.static_zero_ok)
        self.assertTrue(res.report.powered_ok)
        self.assertGreater(res.verified_time_s, 0.0)

    def test_k1_dead_slot_escape_and_forbid_bridge_exposed_ports_eviction(self) -> None:
        """回归 #154：K=1 初解对齐在死口位 y=11（双侧退格均无解）时必跳出 forbidden_slot_sets 切到 y=12 合拢，且 kept_old 严格筛除禁桥格与未申报暴露机器口。"""
        parent_q = _mk_q(
            [0, 10, 10, 6],
            {"炼蓝铁块": 1, "碎蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 12], "格": 11},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [11, 12], "格": 12},
            ],
            power_mode="self_contained",
        )
        q_a = _mk_q(
            [0, 10, 4, 6],
            {"炼蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                {"id": 88, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [11, 12], "格": None},
            ],
        )
        q_b = _mk_q(
            [4, 10, 6, 6],
            {"碎蓝铁块": 1},
            pins=[
                {"id": 88, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "段": [11, 12], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [12, 12], "格": 12},
            ],
        )

        # Stage A (K=1): 左右块唯一初解同时对齐在死口位 y=11（双侧机器顶脸，且在 y=11 下左右任何一侧退格均无解）
        wit_a_y11 = _FallbackWitness(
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
                {"id": 88, "index": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 11, "位置": [3, 11], "外邻格": [4, 11], "本侧件": "精炼炉", "非运输顶线": True, "桥顶线": False},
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
        wit_b_y11 = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    {"种类": ["制造", "粉碎机", "右"], "名": "碎B", "位置": [4, 10]},
                    {"种类": ["传送带", "左", "右"], "位置": [7, 12]},
                    {"种类": ["传送带", "左", "右"], "位置": [8, 12]},
                    {"种类": ["传送带", "左", "右"], "位置": [9, 12]},
                    {"种类": ["供电桩"], "名": "桩B", "位置": [5, 14]},
                ],
                "开局": [],
            },
            pins=[
                {"id": 88, "index": 0, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "口坐标": 11, "位置": [4, 11], "外邻格": [3, 11], "本侧件": "粉碎机", "非运输顶线": True, "桥顶线": False},
                {"id": 1, "index": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "口坐标": 12, "位置": [9, 12], "外邻格": [10, 12], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
            ],
            poles=[(5, 14)],
            new_poles=[(5, 14)],
            occupied_cells={(gx, gy) for gx in range(4, 7) for gy in range(10, 13)} | {(7, 12), (8, 12), (9, 12)} | {(5, 14), (6, 14), (5, 15), (6, 15)},
            exposed_ports=[
                {"格": [4, 11], "边": "左", "出": False, "外邻格": [3, 11], "种类": "粉碎机"},
                {"格": [9, 12], "边": "右", "出": True, "外邻格": [10, 12], "种类": "传送带"},
            ],
            nets=[],
            bodies=[],
        )

        # 直接验证 find_direct_pool_match 严格尊重 forbidden_slot_sets
        links, _ = extract_internal_links([q_a, q_b])
        self.assertIsNotNone(find_direct_pool_match([q_a, q_b], links, {0: [wit_a_y11], 1: [wit_b_y11]}))
        self.assertIsNone(
            find_direct_pool_match(
                [q_a, q_b],
                links,
                {0: [wit_a_y11], 1: [wit_b_y11]},
                forbidden_slot_sets={((88, 11),)},
            )
        )

        # 切到 y=12 时：故意让左块第 1 次在 (3,13) 放未申报边界桥正对右块粉碎机闲置进口 (4,13)，触发局部 forbid_bridge_cells 重解与旧见证驱逐
        wit_a_y12_bad_bridge = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    {"种类": ["制造", "精炼炉", "右"], "名": "炉A", "位置": [0, 10]},
                    {"种类": ["传送带", "左", "右"], "位置": [3, 12]},
                    {"种类": ["桥接器", "上"], "位置": [3, 13]},
                    {"种类": ["供电桩"], "名": "桩A", "位置": [1, 14]},
                ],
                "开局": [],
            },
            pins=[
                {"id": 0, "index": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "口坐标": 11, "位置": [0, 11], "外邻格": [-1, 11], "本侧件": "精炼炉", "非运输顶线": True, "桥顶线": False},
                {"id": 88, "index": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 12, "位置": [3, 12], "外邻格": [4, 12], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
            ],
            poles=[(1, 14)],
            new_poles=[(1, 14)],
            occupied_cells={(gx, gy) for gx in range(0, 3) for gy in range(10, 13)} | {(3, 12), (3, 13)} | {(1, 14), (2, 14), (1, 15), (2, 15)},
            exposed_ports=[
                {"格": [0, 11], "边": "左", "出": False, "外邻格": [-1, 11], "种类": "精炼炉"},
                {"格": [3, 12], "边": "右", "出": True, "外邻格": [4, 12], "种类": "传送带"},
                {"格": [3, 13], "边": "右", "出": True, "外邻格": [4, 13], "种类": "桥接器"},
            ],
            nets=[],
            bodies=[],
        )
        wit_a_y12_clean = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    {"种类": ["制造", "精炼炉", "右"], "名": "炉A", "位置": [0, 10]},
                    {"种类": ["传送带", "左", "右"], "位置": [3, 12]},
                    {"种类": ["供电桩"], "名": "桩A", "位置": [1, 14]},
                ],
                "开局": [],
            },
            pins=[
                {"id": 0, "index": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "口坐标": 11, "位置": [0, 11], "外邻格": [-1, 11], "本侧件": "精炼炉", "非运输顶线": True, "桥顶线": False},
                {"id": 88, "index": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "口坐标": 12, "位置": [3, 12], "外邻格": [4, 12], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
            ],
            poles=[(1, 14)],
            new_poles=[(1, 14)],
            occupied_cells={(gx, gy) for gx in range(0, 3) for gy in range(10, 13)} | {(3, 12)} | {(1, 14), (2, 14), (1, 15), (2, 15)},
            exposed_ports=[
                {"格": [0, 11], "边": "左", "出": False, "外邻格": [-1, 11], "种类": "精炼炉"},
                {"格": [3, 12], "边": "右", "出": True, "外邻格": [4, 12], "种类": "传送带"},
            ],
            nets=[],
            bodies=[],
        )
        wit_b_y12 = _FallbackWitness(
            manifest={
                "版本": 1,
                "施工": [
                    {"种类": ["制造", "粉碎机", "右"], "名": "碎B", "位置": [4, 11]},
                    {"种类": ["传送带", "左", "右"], "位置": [7, 12]},
                    {"种类": ["传送带", "左", "右"], "位置": [8, 12]},
                    {"种类": ["传送带", "左", "右"], "位置": [9, 12]},
                    {"种类": ["供电桩"], "名": "桩B", "位置": [7, 14]},
                ],
                "开局": [],
            },
            pins=[
                {"id": 88, "index": 0, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "口坐标": 12, "位置": [4, 12], "外邻格": [3, 12], "本侧件": "粉碎机", "非运输顶线": True, "桥顶线": False},
                {"id": 1, "index": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "口坐标": 12, "位置": [9, 12], "外邻格": [10, 12], "本侧件": "传送带", "非运输顶线": False, "桥顶线": False},
            ],
            poles=[(7, 14)],
            new_poles=[(7, 14)],
            occupied_cells={(gx, gy) for gx in range(4, 7) for gy in range(11, 14)} | {(7, 12), (8, 12), (9, 12)} | {(7, 14), (8, 14), (7, 15), (8, 15)},
            exposed_ports=[
                {"格": [4, 12], "边": "左", "出": False, "外邻格": [3, 12], "种类": "粉碎机"},
                {"格": [4, 13], "边": "左", "出": False, "外邻格": [3, 13], "种类": "粉碎机"},
                {"格": [9, 12], "边": "右", "出": True, "外邻格": [10, 12], "种类": "传送带"},
            ],
            nets=[],
            bodies=[],
        )

        # 同时单测 _witness_satisfies_slot_forbids 对 forbid_bridge_cells 与未申报 exposed_ports 非运输口均严密拦截
        q_a_fb = copy.deepcopy(q_a)
        q_a_fb["边界规则"]["forbid_bridge_cells"] = [[3, 13]]
        self.assertFalse(_witness_satisfies_slot_forbids(wit_a_y12_bad_bridge, q_a_fb))
        self.assertTrue(_witness_satisfies_slot_forbids(wit_a_y12_clean, q_a_fb))

        q_b_fm = copy.deepcopy(q_b)
        q_b_fm["边界规则"]["forbid_mouth_cells"] = [[4, 13, "左"]]
        self.assertFalse(_witness_satisfies_slot_forbids(wit_b_y12, q_b_fm))

        def _k1_escape_stub(q_sub: dict, *a, **kw) -> _StubLeafRes:
            pin88 = next(p for p in q_sub["过界带"] if p["id"] == 88)
            slot88 = pin88.get("格")
            is_left = q_sub["框"][0] == 0
            if slot88 is None:
                return _StubLeafRes("FEASIBLE", [wit_a_y11 if is_left else wit_b_y11])
            if slot88 == 11:
                return _StubLeafRes("INFEASIBLE", [], proven_infeasible=True)
            # slot88 == 12
            if is_left:
                if [3, 13] in (q_sub["边界规则"].get("forbid_bridge_cells") or []):
                    return _StubLeafRes("FEASIBLE", [wit_a_y12_clean])
                return _StubLeafRes("FEASIBLE", [wit_a_y12_bad_bridge])
            return _StubLeafRes("FEASIBLE", [wit_b_y12])

        res = solve_and_join_children(
            parent_q,
            [q_a, q_b],
            cut_library=CutLibrary(),
            solve_leaf_fn=_k1_escape_stub,
            budget_s=6.0,
            workers=2,
        )
        self.assertEqual(res.status, "FEASIBLE", res.notes)
        self.assertIsNotNone(res.report)
        self.assertTrue(res.report.passed, res.report.reasons)
        self.assertLessEqual(res.conflict_rounds, 5)
        self.assertLess(res.elapsed_s, 2.0)
        # 确认左块池中带禁桥 (3,13) 的旧见证已被 kept_old 彻底驱逐
        for w_kept in res.pools[0]:
            self.assertTrue(_witness_satisfies_slot_forbids(w_kept, q_a_fb))

    def test_composite_pre_wave_all_siblings_l1_plus_screen_kills_late_district_in_ms(self) -> None:
        """复合 AND 兄弟前置全员 Exact L1+ 快筛：第 6 号大区 L1+ 无解时在 ~0.05s 当场证死记宽割，绝不在 0 号大区上浪费求解！"""
        from 重写.bare_table import check_arith_l1_plus_infeasible
        from 重写.parallel import is_atomic_leaf

        parent_q = _mk_q([0, 0, 70, 70], {"炼蓝铁块": 182, "砂叶半载采种": 14})
        # 大区 0..5 与 7 均为 L1+ 可行的 24~28 台复合大区（大区 0 含 28 台最紧，按 rho 原本排第 1 波）
        districts: list[dict] = []
        for idx in range(8):
            if idx == 6:
                # 第 6 号复合大区：28 台 (14 台 5x5 + 14 台 3x3) 在 [10, 10, 30, 19] 含中部横隔空地 [10, 18, 30, 2]，
                # 0ms 算术检查放行，但二维刚体 L1+ (solve_l1_plus_cpsat) 几毫秒即严格证死！
                pins_6 = (
                    [{"id": 600 + i, "边": "上", "向": "进", "货": "砂叶", "速": 10, "段": [10, 39], "格": None} for i in range(14)]
                    + [{"id": 620 + i, "边": "下", "向": "出", "货": "砂叶种子", "速": 20, "段": [10, 39], "格": None} for i in range(14)]
                    + [{"id": 640 + i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 39], "格": None} for i in range(14)]
                    + [{"id": 660 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 39], "格": None} for i in range(14)]
                )
                q6 = _mk_q(
                    [10, 10, 30, 19],
                    {"砂叶半载采种": 14, "炼蓝铁块": 14},
                    pins=pins_6,
                    empty=[[10, 18, 30, 2]],
                )
                self.assertFalse(check_arith_l1_plus_infeasible(q6)[0])
                districts.append(q6)
            else:
                mc = 28 if idx == 0 else 24
                pins_ok = (
                    [{"id": idx * 100 + i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [0, 29], "格": None} for i in range(mc)]
                    + [{"id": idx * 100 + 40 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 29], "格": None} for i in range(mc)]
                )
                q_ok = _mk_q([0, 0, 30, 18], {"炼蓝铁块": mc}, pins=pins_ok)
                districts.append(q_ok)
            self.assertFalse(is_atomic_leaf(districts[-1]))

        called_frames: list[list[int]] = []

        def _forbid_heavy_solve(q_sub: dict, *_a, **_kw) -> _StubLeafRes:
            called_frames.append(list(q_sub["框"]))
            raise AssertionError("前置全员 Exact L1+ 快筛应在启动 0 号大区前直接拦住 6 号死区！")

        cut_lib = CutLibrary()
        res = solve_and_join_children(
            parent_q,
            districts,
            cut_library=cut_lib,
            solve_leaf_fn=_forbid_heavy_solve,
            budget_s=20.0,
            workers=8,
        )
        self.assertEqual(res.status, "CHILD_INFEASIBLE")
        self.assertEqual(res.failed_indices, [6])
        self.assertEqual(called_frames, [])
        self.assertGreaterEqual(len(cut_lib), 1)
        self.assertTrue(cut_lib.violated_by(districts[6]))
        self.assertLess(res.elapsed_s, 1.0)

    def test_composite_unknown_early_stop_persists_feasible_witness_hub_and_zero_fake_cuts(self) -> None:
        """复合 AND 批次单区 UNKNOWN 立即止损：后续波次 0 执行、0 假割，且已解 FEASIBLE 大区已落盘 WitnessHub 供后续 0ms 命中！"""
        from tempfile import TemporaryDirectory
        from 重写.accept import safe_tmpdir
        from 重写.leaf import verify_leaf_contract_in_memory
        from 重写.parallel import WitnessHub, is_atomic_leaf

        # 构造 17 台 (> C_LEAF_MAX=16，属真复合大区！) 炼蓝铁块大区 d0 ([10, 5, 51, 3]，顶进底出双侧直连)
        n_m = 17
        pins_d0 = (
            [{"id": i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 60], "格": None} for i in range(n_m)]
            + [{"id": 100 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 60], "格": None} for i in range(n_m)]
        )
        d0 = _mk_q([10, 5, 51, 3], {"炼蓝铁块": n_m}, pins=pins_d0, power_mode="relaxed_ignore")
        self.assertFalse(is_atomic_leaf(d0))
        lr_d0 = solve_leaf(d0, budget_s=6.0, max_witnesses=1, workers=2)
        self.assertEqual(lr_d0.status, "FEASIBLE")
        wit_d0 = lr_d0.witnesses[0]
        self.assertTrue(verify_leaf_contract_in_memory(d0, wit_d0)["通过"])

        # d1, d2, d3 依次更松 (rho 递增)：d0 最紧第 1 波 -> FEASIBLE；d1 次紧第 2 波 -> UNKNOWN；d2, d3 必须被早停跳过！
        def _mk_loose_comp(tag_base: int, width_box: int) -> dict:
            p_l = (
                [{"id": tag_base + i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 10 + width_box - 1], "格": None} for i in range(n_m)]
                + [{"id": tag_base + 50 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 10 + width_box - 1], "格": None} for i in range(n_m)]
            )
            return _mk_q([10, 20, width_box, 12], {"炼蓝铁块": n_m}, pins=p_l, power_mode="relaxed_ignore")

        d1 = _mk_loose_comp(200, 22)
        d2 = _mk_loose_comp(300, 26)
        d3 = _mk_loose_comp(400, 30)
        parent_q = _mk_q([0, 0, 70, 70], {"炼蓝铁块": n_m * 4}, power_mode="relaxed_ignore")

        executed_widths: list[int] = []

        def _wave_spy(q_sub: dict, *_a, **_kw):
            w_box = int(q_sub["框"][2])
            executed_widths.append(w_box)
            if w_box == 51:
                return lr_d0
            return _StubLeafRes("UNKNOWN", [], proven_infeasible=False)

        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            hub = WitnessHub.from_dirs(run_dir=Path(td) / "run", shared_hub_dir=Path(td) / "hub", resume=False)
            cut_lib = CutLibrary()
            res1 = solve_and_join_children(
                parent_q,
                [d0, d1, d2, d3],
                cut_library=cut_lib,
                witness_hub=hub,
                solve_leaf_fn=_wave_spy,
                budget_s=15.0,
                per_child_budget_s=2.0,
                workers=8,
            )
            self.assertEqual(res1.status, "CHILD_UNKNOWN")
            # d0 (w=51) 解出 FEASIBLE，d1 (w=22) 返回 UNKNOWN 后当场早停，d2 (w=26) 与 d3 (w=30) 0 次执行！
            self.assertEqual(executed_widths, [51, 22])
            # 严守完备性铁律：UNKNOWN 早停绝不产任何假割！
            self.assertEqual(len(cut_lib), 0)
            # d0 的复合大区正例见证已持久化落盘至 WitnessHub！
            self.assertEqual(len(hub), 1)
            self.assertEqual(len(hub.lookup_witnesses(d0, max_witnesses=1)), 1)

            # 第 2 轮重入时：d0 直接 0ms 命中 WitnessHub 跳过重算，仅启动 d1 (w=22)！
            executed_widths.clear()
            res2 = solve_and_join_children(
                parent_q,
                [d0, d1, d2, d3],
                cut_library=cut_lib,
                witness_hub=hub,
                solve_leaf_fn=_wave_spy,
                budget_s=15.0,
                per_child_budget_s=2.0,
                workers=8,
            )
            self.assertEqual(res2.status, "CHILD_UNKNOWN")
            self.assertEqual(executed_widths, [22])
            self.assertEqual(len(cut_lib), 0)

    def test_track2_source_hygiene_and_zero_magic_gate(self) -> None:
        """Track 2 负责的 6 份源码与单测文件零违禁词、零旧魔数符号、零字节码门禁。"""
        rewrite_dir = Path(__file__).resolve().parents[1]
        owned = [
            rewrite_dir / "leaf.py",
            rewrite_dir / "seam.py",
            rewrite_dir / "parallel.py",
            rewrite_dir / "tests" / "test_leaf.py",
            rewrite_dir / "tests" / "test_seam.py",
            rewrite_dir / "tests" / "test_parallel.py",
        ]
        tok_tmp = "/" + "t" + "mp"
        tok_home = "/" + "h" + "ome" + "/"
        cur_user = Path.home().name
        re_sys_tmp = re.compile(r"(?<![/\w-])" + re.escape(tok_tmp) + r"(?=$|[^\w-])")
        banned_all = (
            "unittest" + "." + "mock",
            "mock" + "." + "patch",
            "SIG" + "ALRM",
        )
        banned_impl = (
            "compute_leaf" + "_heuristic_budget",
            "_build_interface" + "_cut",
            "_block_slack" + "_weight",
            "ttl" + "_s",
            "wall_gap" + "_hint",
        )
        legacy_mods = {
            "迭代", "common_u", "upper_u", "split_u", "adaptive",
            "district", "exterior", "screens", "library", "join2d",
        }
        for fp in owned:
            self.assertTrue(fp.is_file(), f"缺少文件: {fp}")
            txt = fp.read_text(encoding="utf-8")
            self.assertIsNone(re_sys_tmp.search(txt), f"{fp.name} 含系统临时根路径")
            self.assertNotIn(tok_home, txt, f"{fp.name} 含主目录路径")
            if len(cur_user) >= 3:
                self.assertNotIn(cur_user, txt, f"{fp.name} 含本机用户名")
            for btok in banned_all:
                self.assertNotIn(btok, txt, f"{fp.name} 含禁用符号 {btok}")
            if fp.parent == rewrite_dir:
                for mtok in banned_impl:
                    self.assertNotIn(mtok, txt, f"{fp.name} 残留已废除旧魔数符号 {mtok}")
            tree = ast.parse(txt, filename=fp.name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(set(alias.name.split(".")) & legacy_mods)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(set(node.module.split(".")) & legacy_mods)


if __name__ == "__main__":
    unittest.main()
