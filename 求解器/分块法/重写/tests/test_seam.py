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
