"""Stage B 零魔数 solver.py 统一节点树、完备性红线、两层 Luby、冲突合并、L=(0,0) 保底爬坡与四步墓碑抢救单测。"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any
import unittest

from 重写.accept import AcceptanceReport, safe_tmpdir
from 重写.audit_rewrite import (
    scan_source_hygiene_and_zero_coupling,
    scan_zero_magic_and_banned_symbols,
)
from 重写.cuts import CutLibrary, cold_reverify_rule, load_jsonl_resilient
from 重写.parallel import GlobalBestSync, WitnessHub
from 重写.seam import _FallbackWitness
from 重写.solver import (
    SolverConfig,
    _attempt_dynamic_tombstone_rescue,
    build_arg_parser,
    solve_contract,
    solve_node,
)
from 重写.spec import (
    C_LEAF_MAX,
    F_MIN_HONEST,
    FacilityPolicy,
    InterfacePolicy,
    PowerPolicy,
    StoragePolicy,
    WallPolicy,
    compute_true_net_free,
    make_problem,
    normalize_contract,
)


@dataclass
class _StubLeafOut:
    status: str
    witnesses: list[Any] = field(default_factory=list)
    proven_infeasible: bool = False
    power_mode: str = "relaxed_ignore"
    direct_mode: str = "both"
    allow_boundary_bridge: bool = True
    elapsed_s: float = 0.01
    engine: str = "stub_leaf"
    stats: dict[str, Any] = field(default_factory=dict)


def _stub_overflow_leaf_ok(*_a: Any, **_kw: Any) -> _StubLeafOut:
    w_ok = _FallbackWitness(
        manifest={"版本": 1, "施工": [{"种类": ["协议核心", "上下"], "位置": [30, 30]}], "开局": []},
        pins=[],
        poles=[],
        new_poles=[],
        occupied_cells=set(),
        exposed_ports=[],
        nets=[],
        bodies=[],
    )
    return _StubLeafOut("FEASIBLE", [w_ok])


def _make_sub_q(
    frame: list[int],
    specs: dict[str, int] | None = None,
    *,
    pins: list[dict[str, Any]] | None = None,
    power_mode: str = "self_contained",
    allow_product_merge: bool = True,
) -> dict[str, Any]:
    return normalize_contract(
        {
            "根框": [70, 70],
            "框": list(frame),
            "规格": dict(specs or {}),
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": list(pins or []),
            "供电": {
                "mode": power_mode,
                "fixed_poles": [],
                "forbidden_poles": [],
            },
            "边界规则": {
                "direct_mode": "both",
                "allow_boundary_bridge": True,
                "allow_product_merge": allow_product_merge,
                "half_leaf_three_way": True,
                "forbid_mouth_cells": [],
            },
        }
    )


class TestUnifiedZeroMagicNodeTreeAndCompleteness(unittest.TestCase):

    def test_exact_l1_plus_gate_and_direct_probe_before_recursion(
        self,
    ) -> None:
        # 1) Exact L1+ 门禁：20 台精炼炉塞进 10x10 框 -> Step 1 直接证死产割，0 次调用叶求解器
        q_impossible_20 = _make_sub_q(
            [5, 5, 5, 58],
            {"炼蓝铁块": 20},
            pins=[
                {"id": i, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [5, 62], "格": None}
                for i in range(20)
            ]
            + [
                {"id": 20 + i, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [5, 62], "格": None}
                for i in range(20)
            ],
            power_mode="relaxed_shared_pool",
        )
        leaf_calls_1: list[int] = []

        def _counting_leaf_1(q_in: dict[str, Any], *_a: Any, **_kw: Any) -> _StubLeafOut:
            leaf_calls_1.append(sum(q_in.get("规格", {}).values()))
            return _StubLeafOut("UNKNOWN")

        lib1 = CutLibrary()
        res1 = solve_contract(
            q_impossible_20,
            config=SolverConfig(workers=2),
            cut_library=lib1,
            budget_s=5,
            solve_leaf_fn=_counting_leaf_1,
            prove_relaxed_fn=lambda *_a, **_kw: True,
        )
        self.assertEqual(res1.status, "INFEASIBLE")
        self.assertTrue(res1.proven_infeasible)
        self.assertEqual(leaf_calls_1, [])
        self.assertGreaterEqual(len(lib1), 1)

        # 2) 显式 hybrid 的 18 台父块保留一次联合试探。默认直接切分另有实机回归。
        q18 = make_problem("18")
        called_machine_counts: list[int] = []

        def _stop_at_leaf(q_in: dict[str, Any], *_a: Any, **_kw: Any) -> _StubLeafOut:
            m_cnt = sum(int(v) for v in (q_in.get("规格") or {}).values())
            called_machine_counts.append(m_cnt)
            return _StubLeafOut("UNKNOWN")

        lib2 = CutLibrary()
        hist2: list[dict[str, Any]] = []
        out2 = solve_node(
            q18,
            config=SolverConfig(workers=2, max_plans_per_stage=1, medium_probe="hybrid"),
            cut_library=lib2,
            deadline=9e12,  # 充裕截止时间，由 max_plans_per_stage=1 单轮收尾
            solve_leaf_fn=_stop_at_leaf,
            prove_relaxed_fn=lambda *_a, **_kw: False,
            history=hist2,
        )
        self.assertEqual(out2.status, "UNKNOWN")
        self.assertFalse(out2.proven_infeasible)
        self.assertTrue(any(e.get("event") == "partition_proposed" for e in hist2))
        self.assertEqual(called_machine_counts[0], 18)
        self.assertGreaterEqual(len(called_machine_counts), 2)
        self.assertTrue(all(c <= C_LEAF_MAX for c in called_machine_counts[1:]))

        # 3) <= 16 台但 net_free < F_MIN_HONEST[8] (113) 的紧块（8 台精炼炉装入 12x12，net_free < 113）：
        #    先按量子比 rem / ceil(8 / 6) = rem / 2 直探 solve_leaf，UNKNOWN 后才真下切至 <=6 台（绝无 8->7+1 假剥皮）！
        q_tight_8 = _make_sub_q(
            [10, 10, 12, 12],
            {"炼蓝铁块": 8},
            pins=[
                {"id": i, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 21], "格": None}
                for i in range(8)
            ]
            + [
                {"id": 8 + i, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 21], "格": None}
                for i in range(8)
            ],
            power_mode="relaxed_shared_pool",
        )
        nf_8 = compute_true_net_free(q_tight_8)["net_free"]
        self.assertLess(nf_8, F_MIN_HONEST[8])

        tight_leaf_counts: list[int] = []

        def _track_tight_leaf(q_in: dict[str, Any], *_a: Any, **_kw: Any) -> _StubLeafOut:
            tight_leaf_counts.append(sum(int(v) for v in (q_in.get("规格") or {}).values()))
            return _StubLeafOut("UNKNOWN")

        out_tight = solve_node(
            q_tight_8,
            config=SolverConfig(workers=2, max_plans_per_stage=1),
            cut_library=CutLibrary(),
            deadline=monotonic() + 12,
            solve_leaf_fn=_track_tight_leaf,
            prove_relaxed_fn=lambda *_a, **_kw: False,
        )
        self.assertEqual(out_tight.status, "UNKNOWN")
        self.assertGreaterEqual(len(tight_leaf_counts), 2)
        self.assertEqual(tight_leaf_counts[0], 8)
        self.assertTrue(all(c <= 6 for c in tight_leaf_counts[1:]))

    def test_tight_7_to_16_leaf_direct_probe_feasible_wide_cut_and_quantum_anti_peeling(
        self,
    ) -> None:
        from 重写.bare_table import check_arith_l1_plus_infeasible, solve_l1_plus_cpsat
        from 重写.leaf import prove_relaxation_infeasible, solve_leaf as real_solve_leaf
        import 重写.solver as solver_mod

        # 1) 8 台紧叶 (24x3, nf == 0 << F_MIN_HONEST[8] = 113) 直探 E3_HybridRace 秒出真解，0 次切分！
        q_feas_8 = _make_sub_q(
            [10, 10, 24, 3],
            {"炼蓝铁块": 8},
            pins=[
                {"id": i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 33], "格": None}
                for i in range(8)
            ]
            + [
                {"id": 8 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 33], "格": None}
                for i in range(8)
            ],
            power_mode="relaxed_shared_pool",
        )
        self.assertLess(compute_true_net_free(q_feas_8)["net_free"], F_MIN_HONEST[8])
        hist_f8: list[dict[str, Any]] = []
        out_f8 = solve_node(
            q_feas_8,
            config=SolverConfig(workers=2),
            cut_library=CutLibrary(),
            deadline=monotonic() + 10,
            solve_leaf_fn=real_solve_leaf,
            prove_relaxed_fn=prove_relaxation_infeasible,
            history=hist_f8,
        )
        self.assertEqual(out_f8.status, "FEASIBLE")
        self.assertIsNotNone(out_f8.witness)
        self.assertTrue(any(e.get("event") == "direct_leaf_feasible" for e in hist_f8))
        self.assertFalse(any(e.get("event") == "partition_proposed" for e in hist_f8))

        # 2) 7 台紧叶 (9x9, nf == 11 << F_MIN_HONEST[7] = 104, direct_mode="none")：
        #    过 Step 1 L1+ 筛后，在 Step 2 由 relax 直探秒证死并录入 7 台宽割，绝不压入 d=2 剁碎！
        q_inf_7 = normalize_contract(
            {
                "根框": [70, 70],
                "框": [10, 10, 9, 9],
                "规格": {"炼蓝铁块": 7},
                "成品箱": [],
                "墙口": [],
                "空地": [],
                "过界带": [
                    {"id": i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 18], "格": None}
                    for i in range(7)
                ]
                + [
                    {"id": 7 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 18], "格": None}
                    for i in range(7)
                ],
                "供电": {"mode": "relaxed_shared_pool", "fixed_poles": [], "forbidden_poles": []},
                "边界规则": {
                    "direct_mode": "none",
                    "allow_boundary_bridge": False,
                    "allow_product_merge": True,
                    "half_leaf_three_way": True,
                    "forbid_mouth_cells": [],
                },
            }
        )
        self.assertLess(compute_true_net_free(q_inf_7)["net_free"], F_MIN_HONEST[7])
        self.assertFalse(check_arith_l1_plus_infeasible(q_inf_7)[0])
        self.assertNotEqual(solve_l1_plus_cpsat(q_inf_7, budget_s=2, workers=1)[0], "INFEASIBLE")

        lib_inf7 = CutLibrary()
        hist_inf7: list[dict[str, Any]] = []
        out_inf7 = solve_node(
            q_inf_7,
            config=SolverConfig(workers=2),
            cut_library=lib_inf7,
            deadline=monotonic() + 12,
            solve_leaf_fn=real_solve_leaf,
            prove_relaxed_fn=prove_relaxation_infeasible,
            history=hist_inf7,
        )
        self.assertEqual(out_inf7.status, "INFEASIBLE")
        self.assertTrue(out_inf7.proven_infeasible)
        self.assertGreaterEqual(len(lib_inf7), 1)
        self.assertTrue(lib_inf7.violated_by(q_inf_7))
        self.assertTrue(
            any(
                e.get("event") == "direct_leaf_infeasible" and e.get("cut_recorded")
                for e in hist_inf7
            )
        )
        self.assertFalse(any(e.get("event") == "partition_proposed" for e in hist_inf7))

        # 3) 16 台紧叶 (14x16, nf < F_MIN_HONEST[16] = 138)：
        #    直摆按净余比例和小叶数分时，首轮切分仍须避免 16→15+1。
        q_tight_16 = _make_sub_q(
            [10, 10, 14, 16],
            {"炼蓝铁块": 16},
            pins=[
                {"id": i, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 25], "格": None}
                for i in range(16)
            ]
            + [
                {"id": 16 + i, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 25], "格": None}
                for i in range(16)
            ],
            power_mode="relaxed_shared_pool",
        )
        self.assertLess(compute_true_net_free(q_tight_16)["net_free"], F_MIN_HONEST[16])

        probe_calls_16: list[tuple[int, float]] = []
        seen_max_mach_16: list[int | None] = []
        split_children = []
        lib_16 = CutLibrary()
        orig_prop_16 = solver_mod.propose_partition

        def _spy_leaf_16(q_in: dict[str, Any], bud_s: float, **_kw: Any) -> _StubLeafOut:
            probe_calls_16.append(
                (sum(int(v) for v in (q_in.get("规格") or {}).values()), float(bud_s))
            )
            return _StubLeafOut("UNKNOWN")

        def _spy_prop_16(q_arg: dict[str, Any], **kw: Any) -> Any:
            seen_max_mach_16.append(kw.get("max_machines"))
            plan = orig_prop_16(q_arg, **kw)
            split_children.extend(plan.blocks)
            return plan

        try:
            solver_mod.propose_partition = _spy_prop_16  # type: ignore[assignment]
            out_16 = solve_node(
                q_tight_16,
                config=SolverConfig(workers=2, max_plans_per_stage=1, max_recursion_depth=1),
                cut_library=lib_16,
                deadline=monotonic() + 12,
                solve_leaf_fn=_spy_leaf_16,
                prove_relaxed_fn=lambda *_a, **_kw: False,
            )
        finally:
            solver_mod.propose_partition = orig_prop_16  # type: ignore[assignment]

        self.assertEqual(out_16.status, "UNKNOWN")
        self.assertGreaterEqual(len(split_children), 2)
        self.assertEqual(sum(sum(b["规格"].values()) for b in split_children), 16)
        self.assertTrue(all(sum(b["规格"].values()) <= 8 for b in split_children))
        # 过不了截面或装箱的子块可在逐格求解前证否，但须有可重证的割。
        if len(probe_calls_16) < 2:
            matches = [r for b in split_children for r in lib_16.violated_by(b)]
            self.assertTrue(matches)
            self.assertTrue(any(cold_reverify_rule(r, timeout_s=2) for r in matches))
        self.assertEqual(probe_calls_16[0][0], 16)
        slack16 = compute_true_net_free(q_tight_16)
        expected = 12 * max(1 / 3, slack16["net_free"] / slack16["area"])
        self.assertAlmostEqual(probe_calls_16[0][1], expected, delta=0.2)
        self.assertLessEqual(probe_calls_16[0][1], 6)
        self.assertEqual(seen_max_mach_16, [8])
        self.assertTrue(all(cnt <= 8 for cnt, _ in probe_calls_16[1:]))

    def test_partitioner_infeasible_never_marks_parent_proven_infeasible_and_single_child_attribution(
        self,
    ) -> None:
        # 1) 完备性红线：强制 root_k=8 (optional_slots=False) 切仅含 2 台机器的 8x6 块 ->
        #    非空实体律使 FreeRectPartitioner 返回 INFEASIBLE，但父块真有解，严禁标 proven_infeasible=True！
        q_two = _make_sub_q(
            [10, 10, 8, 6],
            {"炼蓝铁块": 1, "碎蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 15], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [10, 15], "格": None},
            ],
        )
        lib_comp = CutLibrary()
        res_comp = solve_contract(
            q_two,
            config=SolverConfig(workers=2),
            cut_library=lib_comp,
            budget_s=5,
            root_k=8,
            solve_leaf_fn=lambda *_a, **_kw: _StubLeafOut("UNKNOWN"),
            prove_relaxed_fn=lambda *_a, **_kw: False,
        )
        self.assertEqual(res_comp.status, "UNKNOWN")
        self.assertFalse(res_comp.proven_infeasible)
        self.assertEqual(len(lib_comp), 0)

        # 2) 单失败子块精准归因：root_k=2 切出两块，仅含 "碎蓝铁块" 的子块证死 ->
        #    CutLibrary 仅记录该失败子块的永久割，绝不误杀含 "炼蓝铁块" 的健康兄弟块或父块！
        sibling_seen: list[dict[str, Any]] = []

        def _fail_crusher_child(q_in: dict[str, Any], *_a: Any, **_kw: Any) -> _StubLeafOut:
            sibling_seen.append(copy.deepcopy(q_in))
            if q_in.get("规格", {}).get("碎蓝铁块", 0) > 0:
                return _StubLeafOut(
                    status="INFEASIBLE",
                    witnesses=[],
                    proven_infeasible=True,
                    power_mode="relaxed_ignore",
                )
            w_ok = _FallbackWitness(
                manifest={"版本": 1, "施工": [], "开局": []},
                pins=[],
                poles=[],
                new_poles=[],
                occupied_cells=set(),
                exposed_ports=[],
                nets=[],
                bodies=[],
            )
            return _StubLeafOut(status="FEASIBLE", witnesses=[w_ok])

        lib_attr = CutLibrary()
        hist_attr: list[dict[str, Any]] = []
        out_attr = solve_node(
            q_two,
            config=SolverConfig(
                power_policy=PowerPolicy.SHARED_RELAXED_CUT,
                workers=2,
                max_plans_per_stage=1,
            ),
            cut_library=lib_attr,
            deadline=9e12,
            root_k=2,
            solve_leaf_fn=_fail_crusher_child,
            prove_relaxed_fn=lambda q_c, *_a, **_kw: q_c.get("规格", {}).get("碎蓝铁块", 0) > 0,
            history=hist_attr,
        )
        self.assertEqual(out_attr.status, "UNKNOWN")
        self.assertFalse(out_attr.proven_infeasible)
        self.assertGreaterEqual(len(lib_attr), 1)
        self.assertEqual(lib_attr.violated_by(q_two), [])
        for r_item in lib_attr.rules.values():
            self.assertEqual(r_item.get("specs"), {"碎蓝铁块": 1})
        q_healthy_ref = _make_sub_q(
            [10, 10, 4, 6],
            {"炼蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 15], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 15], "格": None},
            ],
            power_mode="relaxed_shared_pool",
        )
        self.assertEqual(lib_attr.violated_by(q_healthy_ref), [])


class TestTwoLevelLubyAndConflictAdjacentMerge(unittest.TestCase):
    def test_luby_sequence_and_conflict_adjacent_pair_merge_solve_and_infeasible(
        self,
    ) -> None:
        from 重写.leaf import solve_leaf as real_solve_leaf

        # 1) 验证多轮切分尝试严格按 Luby 序列 (1, 1, 2, ...) 推进
        q_luby = _make_sub_q(
            [10, 10, 15, 6],
            {"炼蓝铁块": 2, "碎蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 15], "格": None},
                {"id": 1, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 15], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 15], "格": None},
                {"id": 3, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [10, 15], "格": None},
            ],
            power_mode="relaxed_shared_pool",
        )
        hist_luby: list[dict[str, Any]] = []
        solve_node(
            q_luby,
            config=SolverConfig(workers=2, max_plans_per_stage=3),
            cut_library=CutLibrary(),
            deadline=9e12,
            root_k=3,
            solve_leaf_fn=lambda *_a, **_kw: _StubLeafOut("UNKNOWN"),
            prove_relaxed_fn=lambda *_a, **_kw: False,
            history=hist_luby,
        )
        # 上层用完该轮的额定搜索量却没交卷时，也实际消耗了一次尝试。
        luby_seq = [e["luby"] for e in hist_luby if e.get("event") in
                    ("partition_proposed", "partition_unknown", "partition_infeasible")]
        self.assertTrue(any(e.get("event") == "partition_proposed" for e in hist_luby))
        self.assertEqual(luby_seq, [1, 1, 2])

        # 2) 冲突相邻块长方形合并整块求解：
        #    3 台串联机器（炼蓝铁块 -> 碎蓝铁块 -> 炼蓝铁块/输出）在 14x6 框 root_k=3 切三块；
        #    当单机子块故意制造跨缝死口位触发 SEAM_CONFLICT 时，相邻两块合并为 >=2 台长方形子块由真求解器一次解通并合拢！
        q_three = _make_sub_q(
            [10, 10, 15, 8],
            {"炼蓝铁块": 2, "碎蓝铁块": 1},
            pins=[
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                {"id": 1, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [15, 15], "格": 15},
                {"id": 2, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [11, 11], "格": 11},
                {"id": 3, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [15, 15], "格": 15},
            ],
            power_mode="self_contained",
        )

        def _conflict_on_1machine_real_on_merged(
            q_in: dict[str, Any], bud_s: float, **kw: Any
        ) -> Any:
            m_cnt = sum(int(v) for v in (q_in.get("规格") or {}).values())
            if m_cnt >= 2:
                return real_solve_leaf(q_in, max(bud_s, 4.0), max_witnesses=1, workers=2)
            # 全宽独立单机条（无内部串联带，仅 2 条外边界进出带）直接走真解以便与合并后的 2 机块合拢过模拟器！
            if int(q_in["框"][2]) == 15 or int(q_in["框"][3]) == 8:
                if len(q_in.get("过界带") or []) == 2:
                    lr = real_solve_leaf(q_in, max(bud_s, 3.0), max_witnesses=1, workers=2)
                    if lr.status == "FEASIBLE" and lr.witnesses:
                        return lr
            # 对半行串联单机块：若已被 Stage C 注入 forbid_mouth_cells 则返无解以逼出 SEAM_CONFLICT
            if (q_in.get("边界规则") or {}).get("forbid_mouth_cells"):
                return _StubLeafOut("INFEASIBLE", [], proven_infeasible=False)
            bx, by, bw, bh = (int(v) for v in q_in["框"])
            fake_pins = []
            for idx_p, band in enumerate(q_in.get("过界带") or []):
                sd = str(band["边"])
                c_val = int(band["格"]) if band.get("格") is not None else int(band["段"][0])
                if sd == "左":
                    pos_c, out_c = [bx, c_val], [bx - 1, c_val]
                elif sd == "右":
                    pos_c, out_c = [bx + bw - 1, c_val], [bx + bw, c_val]
                elif sd == "上":
                    pos_c, out_c = [c_val, by], [c_val, by - 1]
                else:
                    pos_c, out_c = [c_val, by + bh - 1], [c_val, by + bh]
                fake_pins.append(
                    {
                        "id": band.get("id", idx_p),
                        "index": idx_p,
                        "边": sd,
                        "向": band["向"],
                        "货": band["货"],
                        "速": int(band["速"]),
                        "口坐标": c_val,
                        "位置": pos_c,
                        "外邻格": out_c,
                        "本侧件": "精炼炉",
                        "非运输顶线": True,
                        "桥顶线": False,
                    }
                )
            w_fake = _FallbackWitness(
                manifest={"版本": 1, "施工": [], "开局": []},
                pins=fake_pins,
                poles=[],
                new_poles=[],
                occupied_cells={(bx, by)},
                exposed_ports=[
                    {
                        "格": p["位置"],
                        "边": p["边"],
                        "出": p["向"] == "出",
                        "外邻格": p["外邻格"],
                        "种类": "精炼炉",
                    }
                    for p in fake_pins
                ],
                nets=[],
                bodies=[],
            )
            return _StubLeafOut("FEASIBLE", [w_fake])

        # 场景 A：相邻冲突两单机块合并为 2 机长方形子块后真解摆通并与保留的第 3 块合拢成功！
        lib_merge_ok = CutLibrary()
        hist_merge_ok: list[dict[str, Any]] = []
        out_merge_ok = solve_node(
            q_three,
            config=SolverConfig(
                power_policy=PowerPolicy.SELF_CONTAINED,
                workers=2,
                max_conflict_rounds=2,
            ),
            cut_library=lib_merge_ok,
            deadline=monotonic() + 8,
            root_k=3,
            solve_leaf_fn=_conflict_on_1machine_real_on_merged,
            prove_relaxed_fn=lambda *_a, **_kw: False,
            history=hist_merge_ok,
        )
        self.assertEqual(out_merge_ok.status, "FEASIBLE", msg=f"hist={hist_merge_ok}")
        self.assertTrue(
            any(e.get("event") == "local_merge_resolved" for e in hist_merge_ok),
            msg=f"hist={hist_merge_ok}",
        )

        # 场景 B：当合并后的 >=2 机长方形子块被严格证死时，立即记录永久割并触发 local_merge_proven_infeasible
        def _conflict_then_merged_proven_infeasible(
            q_in: dict[str, Any], bud_s: float, **kw: Any
        ) -> Any:
            m_cnt = sum(int(v) for v in (q_in.get("规格") or {}).values())
            if m_cnt >= 2:
                return _StubLeafOut(
                    "INFEASIBLE",
                    [],
                    proven_infeasible=True,
                    power_mode="self_contained",
                )
            if (q_in.get("边界规则") or {}).get("forbid_mouth_cells"):
                return _StubLeafOut("INFEASIBLE", [], proven_infeasible=False)
            return _conflict_on_1machine_real_on_merged(q_in, bud_s, **kw)

        lib_merge_dead = CutLibrary()
        hist_merge_dead: list[dict[str, Any]] = []
        solve_node(
            q_three,
            config=SolverConfig(
                power_policy=PowerPolicy.SELF_CONTAINED,
                workers=2,
                max_plans_per_stage=4,
                max_conflict_rounds=1,
            ),
            cut_library=lib_merge_dead,
            deadline=monotonic() + 8,
            root_k=3,
            solve_leaf_fn=_conflict_then_merged_proven_infeasible,
            prove_relaxed_fn=lambda *_a, **_kw: True,
            history=hist_merge_dead,
        )
        self.assertTrue(
            any(e.get("event") == "local_merge_proven_infeasible" for e in hist_merge_dead),
            msg=f"hist={hist_merge_dead}",
        )
        self.assertGreaterEqual(len(lib_merge_dead), 1)


class TestCliFree6x6BaselineFirstClimbingAndTombstoneRescue(unittest.TestCase):
    def test_cli_6x6_allow_product_merge_default_and_l0_baseline_before_climbing(
        self,
    ) -> None:
        parser = build_arg_parser()
        args_def = parser.parse_args(["--case", "219", "--empty-rect", "6,6"])
        self.assertTrue(args_def.allow_product_merge)
        self.assertFalse(args_def.stop_on_first_certified)
        self.assertEqual(args_def.empty_rect, "6,6")

        args_nomerge = parser.parse_args(
            ["--case", "219", "--no-product-merge", "--stop-on-first-certified"]
        )
        self.assertFalse(args_nomerge.allow_product_merge)
        self.assertTrue(args_nomerge.stop_on_first_certified)

        # 验证 L=(0,0) 保底优先 -> 拿到首张 (36, 6) 全认证保底图后自动切换 optimize_empty_rect=True 注入 L=(36,6) 持续爬升！
        q219 = make_problem(
            "219",
            facility_policy=FacilityPolicy(
                storage_policy=StoragePolicy.CORE_DIRECT_0,
                wall_policy=WallPolicy.FIXED_SPEC,
            ),
            core_pos=[30, 30],
        )
        observed_opt_flags: list[tuple[bool, tuple[int, int]]] = []

        import 重写.solver as solver_mod

        orig_solve_node = solver_mod.solve_node
        scores_seq = [
            ([60, 60, 6, 6], (36, 6)),
            ([58, 58, 10, 10], (100, 10)),
        ]
        call_counter = {"n": 0}

        def _stub_certify(
            manifest: dict[str, Any],
            *,
            target_empty_rect: Any = None,
            out_dir: Any = None,
            workers: int = 0,
        ) -> AcceptanceReport:
            idx = min(call_counter["n"] - 1, len(scores_seq) - 1)
            er_v, sc_v = scores_seq[idx]
            return AcceptanceReport(
                passed=True,
                static_zero_ok=True,
                powered_ok=True,
                empty_rect_ok=True,
                verified_empty_rect=er_v,
                max_empty_rect=er_v,
                score=sc_v,
                joint_ok=True,
                battery_ok=True,
                capsule_ok=True,
            )

        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            hub_dir = base / "hub"
            run_dir = base / "run"

            # 使用 root_decide_facilities=False + max_recursion_depth=0 + portfolio_lanes=1 让 solve_node 直接调 fake_leaf，
            # 同时通过 solve_contract 外轮观察 round_cfg.optimize_empty_rect 与 eff_lb 的真实演进！
            def _fake_219_leaf(q_in: dict[str, Any], *_a: Any, **_kw: Any) -> _StubLeafOut:
                call_counter["n"] += 1
                if call_counter["n"] > 2:
                    return _StubLeafOut("UNKNOWN")
                w_ok = _FallbackWitness(
                    manifest={"版本": 1, "施工": [{"种类": ["协议核心", "上下"], "位置": [30, 30]}], "开局": []},
                    pins=[],
                    poles=[],
                    new_poles=[],
                    occupied_cells=set(),
                    exposed_ports=[],
                    nets=[],
                    bodies=[],
                )
                return _StubLeafOut("FEASIBLE", [w_ok])

            # 轻量包裹观察每次进 solve_node 时的 (config.optimize_empty_rect, best_lower_bound)
            try:
                def _spy_solve_node(q_arg: dict[str, Any], **kw: Any) -> Any:
                    cfg_arg = kw["config"]
                    lb_arg = kw.get("best_lower_bound", (0, 0))
                    observed_opt_flags.append((bool(cfg_arg.optimize_empty_rect), tuple(lb_arg)))
                    return orig_solve_node(q_arg, **kw)

                solver_mod.solve_node = _spy_solve_node  # type: ignore[assignment]
                cfg_climb = SolverConfig(
                    facility_policy=FacilityPolicy(
                        storage_policy=StoragePolicy.CORE_DIRECT_0,
                        wall_policy=WallPolicy.FIXED_SPEC,
                    ),
                    root_decide_facilities=False,
                    max_recursion_depth=0,
                    portfolio_lanes=1,
                    optimize_empty_rect=True,
                    stop_on_first_certified=False,
                    verify_full_dynamic=True,
                    run_dir=run_dir,
                    shared_hub_dir=hub_dir,
                    workers=1,
                )
                res_climb = solve_contract(
                    q219,
                    config=cfg_climb,
                    budget_s=10,
                    target_empty_rect=[6, 6],
                    solve_leaf_fn=_fake_219_leaf,
                    prove_relaxed_fn=lambda *_a, **_kw: False,
                    certify_factory_fn=_stub_certify,
                )
            finally:
                solver_mod.solve_node = orig_solve_node  # type: ignore[assignment]

            # 第 1 轮 L=(0,0) 强制 optimize_empty_rect=False 保底优先；
            # 第 2 轮拿到 (36,6) 后自动切换 optimize_empty_rect=True 并注入 L=(36,6) 抬升到 (100,10)！
            self.assertGreaterEqual(len(observed_opt_flags), 2)
            self.assertEqual(observed_opt_flags[0], (False, (0, 0)))
            self.assertEqual(observed_opt_flags[1], (True, (36, 6)))
            self.assertEqual(res_climb.status, "FEASIBLE")
            self.assertTrue(res_climb.certified)
            self.assertEqual(res_climb.best_score, (100, 10))
            self.assertEqual(
                GlobalBestSync(hub_dir).read_global_best_L(),
                (100, 10),
            )

    def test_dynamic_certification_four_step_tombstone_rescue_closed_loop(self) -> None:
        """验证动态验收失败四步墓碑抢救闭环：定位 culprit_rects -> WitnessHub 写墓碑且 CutLibrary 0 新增割 -> 钉口 + allow_product_merge=False 原地重解肇事叶 -> 重组复验通过。"""
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            hub_dir = base / "hub"
            run_dir = base / "run"
            hub_dir.mkdir(parents=True, exist_ok=True)

            whub = WitnessHub.from_dirs(run_dir=run_dir, shared_hub_dir=hub_dir, shard_id=0)
            clib = CutLibrary()

            # 构造左右相邻两叶：左叶健康 [0, 10, 5, 6] 在 y=12 出货 -> 右叶肇事 [5, 10, 6, 6] 在 y=12 进货且含堵塞汇流器@[7, 12]
            q_parent = _make_sub_q([0, 10, 11, 6], {"炼蓝铁块": 2})
            q_healthy = _make_sub_q(
                [0, 10, 5, 6],
                {"炼蓝铁块": 1},
                pins=[
                    {"id": 10, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 15], "格": None},
                ],
                power_mode="relaxed_shared_pool",
            )
            q_culprit = _make_sub_q(
                [5, 10, 6, 6],
                {"炼蓝铁块": 1},
                pins=[
                    {"id": 10, "边": "左", "向": "进", "货": "蓝铁块", "速": 20, "段": [10, 15], "格": None},
                ],
                power_mode="relaxed_shared_pool",
                allow_product_merge=True,
            )

            w_healthy = _FallbackWitness(
                manifest={
                    "版本": 1,
                    "施工": [
                        {"种类": ["制造", "精炼炉", "右"], "名": "健康炉", "位置": [1, 11]},
                        {"种类": ["传送带", "左", "右"], "位置": [4, 12]},
                        {"种类": ["供电桩"], "名": "健康桩", "位置": [1, 14]},
                    ],
                    "开局": [],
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
                        "位置": [4, 12],
                        "外邻格": [5, 12],
                    }
                ],
                poles=[(1, 14)],
                new_poles=[(1, 14)],
                occupied_cells={(4, 12)}
                | {(gx, gy) for gx in range(1, 4) for gy in range(11, 14)}
                | {(1, 14), (2, 14), (1, 15), (2, 15)},
                exposed_ports=[],
                nets=[],
                bodies=[],
            )
            w_culprit_bad = _FallbackWitness(
                manifest={
                    "版本": 1,
                    "施工": [
                        {"种类": ["传送带", "左", "右"], "位置": [5, 12]},
                        {"种类": ["汇流器", "右"], "名": "肇事汇流器", "位置": [6, 12]},
                        {"种类": ["制造", "精炼炉", "右"], "名": "右炉", "位置": [7, 11]},
                        {"种类": ["供电桩"], "名": "右桩", "位置": [7, 14]},
                    ],
                    "开局": [],
                },
                pins=[
                    {
                        "id": 10,
                        "index": 0,
                        "边": "左",
                        "向": "进",
                        "货": "蓝铁块",
                        "速": 20,
                        "口坐标": 12,
                        "位置": [5, 12],
                        "外邻格": [4, 12],
                    }
                ],
                poles=[(7, 14)],
                new_poles=[(7, 14)],
                occupied_cells={(5, 12), (6, 12)}
                | {(gx, gy) for gx in range(7, 10) for gy in range(11, 14)}
                | {(7, 14), (8, 14), (7, 15), (8, 15)},
                exposed_ports=[],
                nets=[],
                bodies=[],
            )
            # 先将坏见证预置进 WitnessHub 的内存桶与共享文件，验证墓碑精确命中驱逐！
            from 重写.parallel import _serialize_relative_witness

            q_culprit_pinned = copy.deepcopy(q_culprit)
            q_culprit_pinned["过界带"][0]["格"] = 12
            q_culprit_pinned["过界带"][0]["段"] = [12, 12]
            bad_wid, bad_bkey, bad_rec = _serialize_relative_witness(
                q_culprit_pinned, w_culprit_bad
            )
            whub.records_by_id[bad_wid] = bad_rec
            whub.buckets[bad_bkey].append(bad_rec)

            failed_rep = AcceptanceReport(
                passed=False,
                static_zero_ok=True,
                powered_ok=True,
                empty_rect_ok=True,
                verified_empty_rect=[50, 50, 6, 6],
                max_empty_rect=[50, 50, 6, 6],
                score=(0, 0),
                joint_ok=False,
                reasons=["[双品探针] 肇事汇流器堵塞"],
                culprit_units=[
                    {
                        "号": 5,
                        "名": "肇事汇流器",
                        "种类": "汇流器",
                        "矩形": [6, 12, 1, 1],
                        "堵塞": True,
                        "饥饿": False,
                    }
                ],
                culprit_rects=[[6, 12, 1, 1]],
            )

            releaf_queries: list[dict[str, Any]] = []

            def _rescue_leaf_solver(q_in: dict[str, Any], *_a: Any, **_kw: Any) -> _StubLeafOut:
                releaf_queries.append(copy.deepcopy(q_in))
                w_clean = _FallbackWitness(
                    manifest={
                        "版本": 1,
                        "施工": [
                            {"种类": ["传送带", "左", "右"], "位置": [5, 12]},
                            {"种类": ["传送带", "左", "右"], "位置": [6, 12]},
                            {"种类": ["制造", "精炼炉", "右"], "名": "右炉无合流", "位置": [7, 11]},
                            {"种类": ["供电桩"], "名": "右桩", "位置": [7, 14]},
                        ],
                        "开局": [],
                    },
                    pins=copy.deepcopy(w_culprit_bad.pins),
                    poles=[(7, 14)],
                    new_poles=[(7, 14)],
                    occupied_cells=set(w_culprit_bad.occupied_cells),
                    exposed_ports=[],
                    nets=[],
                    bodies=[],
                )
                return _StubLeafOut("FEASIBLE", [w_clean])

            def _certify_after_rescue(
                manifest: dict[str, Any], **_kw: Any
            ) -> AcceptanceReport:
                has_bad_merger = any(
                    (u["种类"][0] if isinstance(u.get("种类"), list) else u.get("种类")) == "汇流器"
                    for u in (manifest.get("施工") or [])
                )
                return AcceptanceReport(
                    passed=(not has_bad_merger),
                    static_zero_ok=True,
                    powered_ok=True,
                    empty_rect_ok=True,
                    verified_empty_rect=[50, 50, 8, 8],
                    max_empty_rect=[50, 50, 8, 8],
                    score=(64, 8) if not has_bad_merger else (0, 0),
                    joint_ok=(not has_bad_merger),
                    battery_ok=(not has_bad_merger),
                    capsule_ok=(not has_bad_merger),
                )

            cfg = SolverConfig(workers=2, shared_hub_dir=hub_dir, run_dir=run_dir)
            hw = cfg.build_hardware_profile(enable_portfolio=False)
            hist: list[dict[str, Any]] = []
            rescued_wit, rescued_rep = _attempt_dynamic_tombstone_rescue(
                resolved_q=q_parent,
                leaf_bundle=[(q_healthy, w_healthy), (q_culprit, w_culprit_bad)],
                failed_rep=failed_rep,
                resolved_er=[6, 6],
                verify_dir=base / "verify",
                cfg=cfg,
                hw=hw,
                witness_hub=whub,
                sl_fn=_rescue_leaf_solver,
                deadline=9e12,
                history=hist,
                certify_fn=_certify_after_rescue,
            )

            # 1) 永久割库 0 新增割（严禁将动态堵塞当作静态几何无解入 CutLibrary）
            self.assertEqual(len(clib), 0)
            # 2) WitnessHub 准确写入 tombstone 并从内存与 shared_witnesses.jsonl 双写驱逐坏见证
            self.assertIn(bad_wid, whub.tombstoned_ids)
            self.assertNotIn(bad_wid, whub.records_by_id)
            shared_rows = load_jsonl_resilient(hub_dir / "shared_witnesses.jsonl")
            self.assertTrue(
                any(
                    r.get("kind") == "tombstone" and r.get("target_id") == bad_wid
                    for r in shared_rows
                )
            )
            # 3) 健康左叶 0 次重解；肇事右叶被钉死口坐标 12、allow_product_merge=False、且屏蔽撞上左叶 (4,12) 传送带的跨界桩 (4,11)/(4,12)！
            self.assertEqual(len(releaf_queries), 1)
            rq = releaf_queries[0]
            self.assertEqual(rq["框"], [5, 10, 6, 6])
            self.assertEqual(rq["过界带"][0]["格"], 12)
            self.assertEqual(rq["过界带"][0]["段"], [12, 12])
            self.assertFalse(rq["边界规则"]["allow_product_merge"])
            self.assertIn([4, 12], rq["供电"]["forbidden_poles"])
            self.assertIn([4, 11], rq["供电"]["forbidden_poles"])
            # 4) 原地重解组装后复验一次通过！
            self.assertIsNotNone(rescued_wit)
            self.assertIsNotNone(rescued_rep)
            assert rescued_rep is not None and rescued_wit is not None
            self.assertTrue(rescued_rep.passed)
            self.assertEqual(rescued_rep.score, (64, 8))
            self.assertTrue(
                any(u.get("名") == "健康炉" for u in rescued_wit.manifest["施工"])
            )
            self.assertTrue(
                any(u.get("名") == "右炉无合流" for u in rescued_wit.manifest["施工"])
            )

    def test_28_machine_district_l1_plus_cpsat_kill_and_millisecond_single_axis_ablation(
        self,
    ) -> None:
        """检查刚体装箱和有流矿格装箱能否分别推出单轴割。"""

        from 重写.bare_table import check_arith_l1_plus_infeasible

        # 68×14 里的 35 台 5×5 机器即使放宽到 70 列也放不下。
        # 任意一列最多经过两台，每台需 5 列，35×5 > 70×2。
        pins_28 = (
            [
                {"id": i, "边": "上", "向": "进", "货": "砂叶种子", "速": 20, "段": [1, 68], "格": None}
                for i in range(35)
            ]
            + [
                {"id": 40 + i, "边": "下", "向": "出", "货": "砂叶", "速": 10, "段": [1, 68], "格": None}
                for i in range(58)
            ]
            + [
                {"id": 110 + i, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [10, 23], "格": None}
                for i in range(12)
            ]
        )
        q_28 = normalize_contract(
            {
                "根框": [70, 70],
                "框": [1, 10, 68, 14],
                "规格": {"砂叶半圈种植": 35},
                "成品箱": [],
                "墙口": [],
                "空地": [],
                "过界带": pins_28,
                "供电": {"mode": "relaxed_shared_pool", "fixed_poles": [], "forbidden_poles": []},
                "边界规则": {
                    "direct_mode": "both",
                    "allow_boundary_bridge": True,
                    "allow_product_merge": True,
                    "half_leaf_three_way": True,
                    "forbid_mouth_cells": [],
                },
            }
        )
        # 确认入口算术筛放行，装箱检查接续判定。
        arith_bad, _ = check_arith_l1_plus_infeasible(q_28)
        self.assertFalse(arith_bad)

        lib_28 = CutLibrary()
        hist_28: list[dict[str, Any]] = []
        leaf_called: list[bool] = []
        out_28 = solve_node(
            q_28,
            config=SolverConfig(workers=2),
            cut_library=lib_28,
            deadline=monotonic() + 5,
            solve_leaf_fn=lambda *_a, **_kw: (leaf_called.append(True) or _StubLeafOut("UNKNOWN")),
            prove_relaxed_fn=None,
            history=hist_28,
        )
        self.assertEqual(out_28.status, "INFEASIBLE")
        self.assertTrue(out_28.proven_infeasible)
        self.assertEqual(leaf_called, [])
        self.assertTrue(any(e.get("event") == "l1_plus_infeasible" for e in hist_28))
        self.assertGreaterEqual(len(lib_28), 1)
        self.assertTrue(
            any(r.get("w") is None and r.get("h") == 14 for r in lib_28.rules.values()),
            msg=f"expected single-axis {{w: None, h: 14}} cut, got {list(lib_28.rules.values())}",
        )

        # 同时测试当 L1 纯刚体可装下（[0, 0, 4, 69] 中 x=1..3 恰可竖排 23 台 3x3）、
        # 但因有流左墙口 [0, 0] 正对矿石格 (1, 1) 阻塞导致仅 L1+ 无解（且扩高至 H_sb=70 仍仅剩 68 行装不下 23 台）的 23 台大区：
        # prove_l1_plus_infeasible 必须在无 prove_relaxed_fn 时毫秒级消融出无配方依赖的 L1_plus 单轴宽割 {w: 4, h: None}！
        q_23_wall = normalize_contract(
            {
                "根框": [70, 70],
                "框": [0, 0, 4, 69],
                "规格": {"炼蓝铁块": 23},
                "成品箱": [],
                "墙口": [{"边": "左", "起": 0, "矿": "蓝铁矿"}],
                "空地": [],
                "过界带": [
                    {"id": i, "边": "右", "向": "进", "货": "蓝铁矿", "速": 20, "段": [0, 68], "格": None}
                    for i in range(22)
                ]
                + [
                    {"id": 30 + i, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 68], "格": None}
                    for i in range(23)
                ],
                "供电": {"mode": "relaxed_shared_pool", "fixed_poles": [], "forbidden_poles": []},
                "边界规则": {
                    "direct_mode": "both",
                    "allow_boundary_bridge": True,
                    "allow_product_merge": True,
                    "half_leaf_three_way": True,
                    "forbid_mouth_cells": [],
                },
            }
        )
        lib_23w = CutLibrary()
        hist_23w: list[dict[str, Any]] = []
        out_23w = solve_node(
            q_23_wall,
            config=SolverConfig(workers=2),
            cut_library=lib_23w,
            deadline=monotonic() + 5,
            solve_leaf_fn=lambda *_a, **_kw: _StubLeafOut("UNKNOWN"),
            prove_relaxed_fn=None,
            history=hist_23w,
        )
        self.assertEqual(out_23w.status, "INFEASIBLE")
        self.assertTrue(out_23w.proven_infeasible)
        self.assertTrue(
            any(
                r.get("kind") == "L1_plus"
                and "face" not in r
                and r["wall_cells"] == 1
                and cold_reverify_rule(r, timeout_s=1)
                and r.get("w") == 4
                and r.get("h") is None
                for r in lib_23w.rules.values()
            ),
            msg=f"expected L1_plus {{w: 4, h: None}}, got {list(lib_23w.rules.values())}",
        )

    def test_219_default_6x6_auto_climbs_and_hot_global_best_never_prunes_2tuple_6x6(
        self,
    ) -> None:
        """回归 #161-2：219 默认 [6,6] (optimize_empty_rect=False) 首轮保底后自动爬坡，且热读 global_best=(36,6) 绝不误剪 2 元组 [6,6] 而是原地切入 optimize_empty_rect=True！"""
        import 重写.solver as solver_mod

        q219 = make_problem(
            "219",
            facility_policy=FacilityPolicy(
                storage_policy=StoragePolicy.CORE_DIRECT_0,
                wall_policy=WallPolicy.FIXED_SPEC,
            ),
            core_pos=[30, 30],
        )

        # Part A: solve_node(depth=0) 热读到 global_best.json = (36, 6) 时，面对 2 元组 target_empty_rect=[6, 6] 绝不触发 pruned_by_hot_global_best，
        # 而是自动将传给 propose_partition 的 optimize_empty_rect 翻转为 True！
        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            base = Path(td)
            hub_dir = base / "hub_hot"
            gbs = GlobalBestSync(hub_dir, shard_id=1)
            gbs.publish_global_best((36, 6), [60, 60, 6, 6], certified=True, shard_id=1)

            seen_part_kwargs: list[dict[str, Any]] = []
            orig_propose = solver_mod.propose_partition

            def _spy_propose(q_arg: dict[str, Any], **kw: Any) -> Any:
                seen_part_kwargs.append(
                    {
                        "optimize_empty_rect": kw.get("optimize_empty_rect"),
                        "best_lower_bound": kw.get("best_lower_bound"),
                        "target_empty_rect": kw.get("target_empty_rect"),
                    }
                )
                from 重写.upper import PartitionPlan

                return PartitionPlan(status="UNKNOWN")

            try:
                solver_mod.propose_partition = _spy_propose  # type: ignore[assignment]
                hist_hot: list[dict[str, Any]] = []
                out_hot = solve_node(
                    q219,
                    config=SolverConfig(
                        optimize_empty_rect=False,
                        stop_on_first_certified=False,
                        verify_full_dynamic=True,
                        root_decide_facilities=True,
                        max_plans_per_stage=1,
                        workers=2,
                    ),
                    cut_library=CutLibrary(),
                    deadline=monotonic() + 5,
                    target_empty_rect=[6, 6],
                    solve_leaf_fn=lambda *_a, **_kw: _StubLeafOut("UNKNOWN"),
                    prove_relaxed_fn=None,
                    history=hist_hot,
                    global_best_sync=gbs,
                )
            finally:
                solver_mod.propose_partition = orig_propose  # type: ignore[assignment]

            self.assertEqual(out_hot.status, "UNKNOWN")
            self.assertFalse(
                any(e.get("event") == "pruned_by_hot_global_best" for e in hist_hot),
                msg=f"2 元组 [6,6] 被误剪: {hist_hot}",
            )
            self.assertEqual(len(seen_part_kwargs), 1)
            self.assertTrue(seen_part_kwargs[0]["optimize_empty_rect"])
            self.assertEqual(seen_part_kwargs[0]["best_lower_bound"], (36, 6))

            # Part B: solve_contract 在默认 optimize_empty_rect=False, stop_on_first_certified=False + [6, 6] 下亦自动完成保底 -> 爬坡两轮！
            orig_sn = solver_mod.solve_node
            obs_rounds: list[tuple[bool, tuple[int, int]]] = []
            c_cnt = {"n": 0}
            sc_seq = [([60, 60, 6, 6], (36, 6)), ([56, 56, 12, 12], (144, 12))]

            def _fake_leaf_b(*_a: Any, **_kw: Any) -> _StubLeafOut:
                c_cnt["n"] += 1
                if c_cnt["n"] > 2:
                    return _StubLeafOut("UNKNOWN")
                w_ok = _FallbackWitness(
                    manifest={"版本": 1, "施工": [{"种类": ["协议核心", "上下"], "位置": [30, 30]}], "开局": []},
                    pins=[],
                    poles=[],
                    new_poles=[],
                    occupied_cells=set(),
                    exposed_ports=[],
                    nets=[],
                    bodies=[],
                )
                return _StubLeafOut("FEASIBLE", [w_ok])

            def _cert_b(manifest: dict[str, Any], **_kw: Any) -> AcceptanceReport:
                er_v, sc_v = sc_seq[min(c_cnt["n"] - 1, 1)]
                return AcceptanceReport(
                    passed=True,
                    static_zero_ok=True,
                    powered_ok=True,
                    empty_rect_ok=True,
                    verified_empty_rect=er_v,
                    max_empty_rect=er_v,
                    score=sc_v,
                    joint_ok=True,
                    battery_ok=True,
                    capsule_ok=True,
                )

            try:
                def _spy_sn_b(q_arg: dict[str, Any], **kw: Any) -> Any:
                    obs_rounds.append(
                        (bool(kw["config"].optimize_empty_rect), tuple(kw.get("best_lower_bound", (0, 0))))
                    )
                    return orig_sn(q_arg, **kw)

                solver_mod.solve_node = _spy_sn_b  # type: ignore[assignment]
                res_b = solve_contract(
                    q219,
                    config=SolverConfig(
                        facility_policy=FacilityPolicy(
                            storage_policy=StoragePolicy.CORE_DIRECT_0,
                            wall_policy=WallPolicy.FIXED_SPEC,
                        ),
                        root_decide_facilities=False,
                        max_recursion_depth=0,
                        portfolio_lanes=1,
                        optimize_empty_rect=False,
                        stop_on_first_certified=False,
                        verify_full_dynamic=True,
                        workers=1,
                    ),
                    budget_s=10,
                    target_empty_rect=[6, 6],
                    solve_leaf_fn=_fake_leaf_b,
                    prove_relaxed_fn=None,
                    certify_factory_fn=_cert_b,
                )
            finally:
                solver_mod.solve_node = orig_sn  # type: ignore[assignment]

            self.assertGreaterEqual(len(obs_rounds), 2)
            self.assertEqual(obs_rounds[0], (False, (0, 0)))
            self.assertEqual(obs_rounds[1], (True, (36, 6)))
            self.assertEqual(res_b.best_score, (144, 12))

    def test_pep562_lazy_init_eliminates_runpy_solver_cli_runtime_warning(self) -> None:
        """回归 #170-1：python3 -B -W error -m 重写.solver --help 零警告 rc=0 且 stderr 为空，import 重写 按需导出正常。"""
        import subprocess
        import 重写 as rw_pkg

        for sym in (
            "RunCheckpoint",
            "SolveResult",
            "SolverConfig",
            "optimize_219_empty_rect",
            "scan_44_widths",
            "solve_contract",
            "solve_node",
        ):
            self.assertIn(sym, dir(rw_pkg))
            self.assertTrue(callable(getattr(rw_pkg, sym)) or isinstance(getattr(rw_pkg, sym), type))

        repo_root = Path(__file__).resolve().parents[4]
        wrapper = repo_root / "求解器" / "分块法" / "重写" / "运行"
        proc = subprocess.run(
            [str(wrapper), "python3", "-B", "-W", "error", "-m", "重写.solver", "--help"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr!r}")
        self.assertEqual(proc.stderr.strip(), "")
        self.assertIn("--empty-rect", proc.stdout)

    def test_luby_step3_post_partition_join_window_and_zero_tau_verify_pollution(
        self,
    ) -> None:
        """回归 #170-2：luby=1 慢切分后 rem_join > 0 不被 dt_part 吃光，且 CHILD_INFEASIBLE 秒杀绝不缩小 tau_verify！"""
        from time import sleep as _sleep
        import 重写.solver as solver_mod
        from 重写.seam import SeamJoinResult
        from 重写.upper import PartitionPlan

        q_parent = make_problem("18")
        b_left = normalize_contract(
            {
                "根框": [70, 70],
                "框": [0, 0, 35, 70],
                "规格": {"炼蓝铁块": 9},
                "成品箱": [],
                "墙口": [{"边": "左", "起": 0, "矿": "蓝铁矿"}],
                "空地": [],
                "过界带": [],
            }
        )
        b_right = normalize_contract(
            {
                "根框": [70, 70],
                "框": [35, 0, 35, 70],
                "规格": {"炼蓝铁块": 9},
                "成品箱": [],
                "墙口": [],
                "空地": [],
                "过界带": [],
            }
        )

        orig_propose = solver_mod.propose_partition
        orig_join = solver_mod.solve_and_join_children
        seen_est_verify: list[float | None] = []
        seen_join_budgets: list[float] = []
        call_idx = {"n": 0}

        w_dummy = _FallbackWitness(
            manifest={"版本": 1, "施工": [], "开局": []},
            pins=[],
            poles=[],
            new_poles=[],
            occupied_cells=set(),
            exposed_ports=[],
            nets=[],
            bodies=[],
        )

        def _fake_propose(q_arg: dict[str, Any], **kw: Any) -> PartitionPlan:
            seen_est_verify.append(kw.get("est_verify_s"))
            _sleep(0.08)
            return PartitionPlan(
                status="FEASIBLE",
                parent_q=q_arg,
                blocks=[copy.deepcopy(b_left), copy.deepcopy(b_right)],
                tiling_kind="mock_2",
                cross_belts=2,
                elapsed_s=0.40,
            )

        def _fake_join(parent_q_arg: dict[str, Any], blocks_arg: list[dict[str, Any]], **kw: Any) -> SeamJoinResult:
            call_idx["n"] += 1
            seen_join_budgets.append(float(kw["budget_s"]))
            if call_idx["n"] == 1:
                # k=1 (luby=1): 全部子块真实解出但跨缝冲突，建立真实完结样本 t_verify_hat = 0.60s
                return SeamJoinResult(
                    status="SEAM_CONFLICT",
                    verified_time_s=0.60,
                    conflict_pairs=[(0, 1)],
                )
            if call_idx["n"] == 2:
                # k=2 (luby=1): 发生 0.001s CHILD_INFEASIBLE 秒杀，绝不许污染/缩小 tau_verify！
                return SeamJoinResult(
                    status="CHILD_INFEASIBLE",
                    failed_indices=[0],
                    verified_time_s=0.001,
                    block_obs_s={0: 0.001},
                )
            # k=3 (luby=2): 此时 luby=2 * tau_verify 必须仍为 2 * 0.60 = 1.20s（绝不能被 0.001s 缩水）！
            return SeamJoinResult(
                status="FEASIBLE",
                witness=w_dummy,
                child_witnesses=[w_dummy, w_dummy],
                verified_time_s=0.50,
            )

        try:
            solver_mod.propose_partition = _fake_propose  # type: ignore[assignment]
            solver_mod.solve_and_join_children = _fake_join  # type: ignore[assignment]
            out = solve_node(
                q_parent,
                # 测试终末层的验证时间估计，显式禁止两个九台子块继续切分。
                config=SolverConfig(workers=2, max_recursion_depth=1),
                cut_library=CutLibrary(),
                deadline=monotonic() + 5,
                root_k=2,
                solve_leaf_fn=lambda *_a, **_kw: _StubLeafOut("UNKNOWN"),
                prove_relaxed_fn=None,
            )
        finally:
            solver_mod.propose_partition = orig_propose  # type: ignore[assignment]
            solver_mod.solve_and_join_children = orig_join  # type: ignore[assignment]

        self.assertEqual(out.status, "FEASIBLE")
        self.assertEqual(len(seen_join_budgets), 3)
        # k=1 慢切分后仍获得充裕正验证预算 (>= dt_part=0.40s)
        self.assertGreaterEqual(seen_join_budgets[0], 0.40)
        # k=2 (luby=1) 收到真实完结样本 0.60s
        self.assertAlmostEqual(seen_join_budgets[1], 0.60, places=2)
        self.assertEqual(seen_est_verify[1], 0.60)
        # k=3 (luby=2) 在 k=2 发生 0.001s CHILD_INFEASIBLE 秒杀后，est_verify_s 仍严格保持 0.60s，join 窗口为 2 * 0.60 = 1.20s！
        self.assertEqual(seen_est_verify[2], 0.60)
        self.assertAlmostEqual(seen_join_budgets[2], 1.20, places=2)

    def test_overflow_root_work_unit_dynamic_continuation_when_initial_units_leased(
        self,
    ) -> None:
        """回归 #170-3：预生成 work_units 全部被其他存活租约占满时，车道自动按递增 ordinal 动态续造新 RootWorkUnit 解出 FEASIBLE 绝不提前空退！"""
        from 重写.parallel import WorkLeaseBook, plan_root_work_units

        q_18 = make_problem(
            "18",
            facility_policy=FacilityPolicy(
                storage_policy=StoragePolicy.CORE_DIRECT_0,
                wall_policy=WallPolicy.FIXED_SPEC,
            ),
            core_pos=[30, 30],
        )

        with TemporaryDirectory(dir=str(safe_tmpdir())) as td:
            hub_dir = Path(td) / "shared_hub"
            hub_dir.mkdir(parents=True, exist_ok=True)
            # 模拟外部在线会话在 active_sessions.json 在线并预先抢占全部初始预生成单元租约
            (hub_dir / "active_sessions.json").write_text(
                json.dumps({"online_owners": ["remote-peer-alive"]}),
                encoding="utf-8",
            )
            cfg_dyn = SolverConfig(
                facility_policy=FacilityPolicy(
                    storage_policy=StoragePolicy.CORE_DIRECT_0,
                    wall_policy=WallPolicy.FIXED_SPEC,
                ),
                root_decide_facilities=False,
                shared_hub_dir=hub_dir,
                portfolio_lanes=2,
                workers=2,
                total_workers=2,
                max_recursion_depth=0,
                seed=317,
            )
            init_units = plan_root_work_units(
                q_18,
                facility_policy=cfg_dyn.facility_policy,
                num_shards=1,
                shard_id=0,
                hub_dir=hub_dir,
                base_seed=cfg_dyn.seed,
                min_units_per_shard=2,
            )
            book = WorkLeaseBook(hub_dir)
            init_ids = {u.unit_id for u in init_units}
            for u in init_units:
                self.assertTrue(book.try_acquire(u.unit_id, "remote-peer-alive"))

            res = solve_contract(
                q_18,
                config=cfg_dyn,
                budget_s=5,
                solve_leaf_fn=_stub_overflow_leaf_ok,
                prove_relaxed_fn=None,
            )
            self.assertEqual(res.status, "FEASIBLE")
            exec_units = res.stats.get("work_units") or []
            self.assertGreaterEqual(len(exec_units), 1)
            self.assertTrue(
                all(eu["unit_id"] not in init_ids for eu in exec_units),
                msg=f"expected overflow unit outside {init_ids}, got {exec_units}",
            )
            self.assertTrue(
                any(int(eu["ordinal"]) >= len(init_units) for eu in exec_units),
                msg=f"expected overflow ordinal >= {len(init_units)}, got {exec_units}",
            )

    def test_small_leaf_l1_plus_kill_never_falls_back_to_exact_block_or_global_cut_deadline(
        self,
    ) -> None:
        """回归 #195-1：<=16 台块被 check_arith_l1_plus 或 solve_l1_plus_cpsat 判死且 L1 可行时，严禁回退逐格 prove_relaxed_fn 或透支 2400s cut_deadline！"""
        # 1) <=16 台 (4 台 3x3 = 36 格) 在 [0, 0, 7, 7] (49 格)：L1 纯刚体完全可装下，
        #    但带 16 条非直连过界带 (direct_mode="none") 使算术净余量 49 - 36 - 16 = -3 < 0 -> check_arith_l1_plus 0ms 判死，而在 70x7 下 L1+ 可行！
        pins_arith = [
            {"id": i, "边": "右", "向": "进", "货": "蓝铁矿", "速": 20, "段": [0, 6], "格": None}
            for i in range(4)
        ] + [
            {"id": 10 + i, "边": "上" if i % 2 == 0 else "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 6], "格": None}
            for i in range(4)
        ]
        q_arith_leaf = normalize_contract(
            {
                "根框": [70, 70],
                "框": [10, 10, 8, 7],
                "规格": {"炼蓝铁块": 4},
                "成品箱": [],
                "墙口": [],
                "空地": [],
                "过界带": [
                    {"id": i, "边": "右", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 16], "格": None}
                    for i in range(4)
                ]
                + [
                    {"id": 10 + i, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 16], "格": None}
                    for i in range(4)
                ],
                "供电": {"mode": "relaxed_shared_pool", "fixed_poles": [], "forbidden_poles": []},
                "边界规则": {
                    "direct_mode": "both",
                    "allow_boundary_bridge": True,
                    "allow_product_merge": True,
                    "half_leaf_three_way": True,
                    "forbid_mouth_cells": [],
                },
            }
        )
        del pins_arith
        exact_fallback_calls: list[tuple[list[int], float]] = []

        def forbidden_exact_prover(q_c: dict[str, Any], b_s: float, **_kw: Any) -> bool:
            exact_fallback_calls.append((list(q_c["框"]), float(b_s)))
            raise AssertionError(f"L1+ kill must never fall back to prove_relaxed_fn: {q_c['框']}")

        t0 = monotonic()
        lib_a = CutLibrary()
        out_a = solve_node(
            q_arith_leaf,
            config=SolverConfig(workers=1),
            cut_library=lib_a,
            deadline=t0 + (1 / 2),
            cut_deadline=t0 + 2400,
            solve_leaf_fn=lambda *_a, **_kw: _StubLeafOut("UNKNOWN"),
            prove_relaxed_fn=forbidden_exact_prover,
        )
        self.assertEqual(out_a.status, "INFEASIBLE")
        self.assertTrue(out_a.proven_infeasible)
        self.assertEqual(exact_fallback_calls, [])
        self.assertLess(monotonic() - t0, 1)

        # 2) <=16 台 (5 台 3x3) 在 [0, 0, 4, 15]：L1 纯刚体在 x=1..3 恰可竖排 5 台 3x3 (15 行)，算术面积 60 >= 45 + 9 = 54 放行，
        #    但左墙口 [0, 0] 活跃出矿占据正对矿格 (1, 1) 令 solve_l1_plus_cpsat 几毫秒证死，且在 (70, 15) 大沙盒上 L1+ 可行！
        q_l1p_leaf = normalize_contract(
            {
                "根框": [70, 70],
                "框": [0, 0, 4, 15],
                "规格": {"炼蓝铁块": 5},
                "成品箱": [],
                "墙口": [{"边": "左", "起": 0, "矿": "蓝铁矿"}],
                "空地": [],
                "过界带": [
                    {"id": i, "边": "右", "向": "进", "货": "蓝铁矿", "速": 20, "段": [0, 14], "格": None}
                    for i in range(4)
                ]
                + [
                    {"id": 10 + i, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [0, 14], "格": None}
                    for i in range(5)
                ],
                "供电": {"mode": "relaxed_shared_pool", "fixed_poles": [], "forbidden_poles": []},
                "边界规则": {
                    "direct_mode": "both",
                    "allow_boundary_bridge": True,
                    "allow_product_merge": True,
                    "half_leaf_three_way": True,
                    "forbid_mouth_cells": [],
                },
            }
        )
        t1 = monotonic()
        lib_b = CutLibrary()
        out_b = solve_node(
            q_l1p_leaf,
            config=SolverConfig(workers=1),
            cut_library=lib_b,
            deadline=t1 + (1 / 2),
            cut_deadline=t1 + 2400,
            solve_leaf_fn=lambda *_a, **_kw: _StubLeafOut("UNKNOWN"),
            prove_relaxed_fn=forbidden_exact_prover,
        )
        self.assertEqual(out_b.status, "INFEASIBLE")
        self.assertTrue(out_b.proven_infeasible)
        self.assertEqual(exact_fallback_calls, [])
        self.assertLess(monotonic() - t1, 1)
        self.assertGreaterEqual(len(lib_b), 1)

        # 3) direct_leaf 证死时的 record_infeasible 预算也必须受当前节点 deadline 约束，绝不透支 2400s cut_deadline！
        seen_leaf_cut_budgets: list[float] = []

        def budget_probe_prover(q_c: dict[str, Any], b_s: float, **_kw: Any) -> bool:
            seen_leaf_cut_budgets.append(float(b_s))
            return False

        t2 = monotonic()
        q_leaf_ok_l1p = normalize_contract(
            {
                "根框": [70, 70],
                "框": [10, 10, 8, 8],
                "规格": {"炼蓝铁块": 2},
                "成品箱": [],
                "墙口": [],
                "空地": [],
                "过界带": [],
                "供电": {"mode": "relaxed_shared_pool", "fixed_poles": [], "forbidden_poles": []},
            }
        )
        out_c = solve_node(
            q_leaf_ok_l1p,
            config=SolverConfig(workers=1),
            cut_library=CutLibrary(),
            deadline=t2 + (1 / 2),
            cut_deadline=t2 + 2400,
            solve_leaf_fn=lambda *_a, **_kw: _StubLeafOut("INFEASIBLE", proven_infeasible=True),
            prove_relaxed_fn=budget_probe_prover,
        )
        self.assertEqual(out_c.status, "INFEASIBLE")
        self.assertGreaterEqual(len(seen_leaf_cut_budgets), 1)
        for b_seen in seen_leaf_cut_budgets:
            self.assertLessEqual(b_seen, 1)

    def test_composite_cold_wave_is_independent_of_upper_time_and_can_join_all_8(
        self,
    ) -> None:
        """上层计时不决定复合子树的首个窗口。好分法可用多个独立窗口合拢八波。"""
        from time import sleep as _sleep
        import 重写.solver as solver_mod
        from 重写.parallel import is_atomic_leaf
        from 重写.seam import SeamJoinResult
        from 重写.upper import PartitionPlan

        q_root = make_problem("219", empty_rect=[6, 6])
        # 构造 8 个 > C_LEAF_MAX (24 台) 的复合大区子块（无内部跨缝带以便聚焦波次调度与合拢）
        districts_p1 = [
            normalize_contract(
                {
                    "根框": [70, 70],
                    "框": [0, idx * 8, 70, 8],
                    "规格": {"炼蓝铁块": 24},
                    "成品箱": [],
                    "墙口": [],
                    "空地": [],
                    "过界带": [],
                }
            )
            for idx in range(8)
        ]
        districts_p2 = [
            normalize_contract(
                {
                    "根框": [70, 70],
                    "框": [idx * 8, 0, 8, 70],
                    "规格": {"炼蓝铁块": 24},
                    "成品箱": [],
                    "墙口": [],
                    "空地": [],
                    "过界带": [],
                }
            )
            for idx in range(8)
        ]
        for qd in districts_p1 + districts_p2:
            self.assertFalse(is_atomic_leaf(qd))

        orig_propose = solver_mod.propose_partition
        orig_join = solver_mod.solve_and_join_children
        seen_avoids: list[int] = []
        seen_per_child_budgets: list[float | None] = []
        seen_cancel_flags: list[bool | None] = []
        seen_total_budgets: list[float] = []
        part_calls = {"n": 0}

        w_ok = _FallbackWitness(
            manifest={"版本": 1, "施工": [], "开局": []},
            pins=[],
            poles=[],
            new_poles=[],
            occupied_cells=set(),
            exposed_ports=[],
            nets=[],
            bodies=[],
        )

        def _fake_comp_propose(q_arg: dict[str, Any], **kw: Any) -> PartitionPlan:
            part_calls["n"] += 1
            seen_avoids.append(len(kw.get("avoid_plans") or []))
            blks = districts_p1 if part_calls["n"] == 1 else districts_p2
            return PartitionPlan(
                status="FEASIBLE",
                parent_q=q_arg,
                blocks=[copy.deepcopy(b) for b in blks],
                tiling_kind=f"comp_{part_calls['n']}",
                cross_belts=0,
                elapsed_s=1 / 4,
            )

        def _fake_comp_join(
            parent_q_arg: dict[str, Any], blocks_arg: list[dict[str, Any]], **kw: Any
        ) -> SeamJoinResult:
            per_cb = kw.get("per_child_budget_s")
            seen_per_child_budgets.append(float(per_cb) if per_cb is not None else None)
            seen_cancel_flags.append(kw.get("cancel_on_unknown"))
            seen_total_budgets.append(float(kw["budget_s"]))
            if len(seen_per_child_budgets) == 1:
                # 第一轮模拟大区确实耗尽单波时间。
                return SeamJoinResult(
                    status="CHILD_UNKNOWN",
                    unknown_indices=list(range(8)),
                    verified_time_s=float(per_cb),
                    terminal="BUDGET_EXHAUSTED",
                    stats={"cancelled_early": True, "trigger_unknown_idx": 0},
                )
            # 每波 10 秒，合拢用 80 秒，超过单波 20 秒的预算。
            _sleep(1 / 10)
            return SeamJoinResult(
                status="FEASIBLE",
                witness=w_ok,
                child_witnesses=[w_ok for _ in range(8)],
                pools={i: [w_ok] for i in range(8)},
                block_obs_s={i: 10 for i in range(8)},
                verified_time_s=80,
            )

        cut_lib = CutLibrary()
        try:
            solver_mod.propose_partition = _fake_comp_propose  # type: ignore[assignment]
            solver_mod.solve_and_join_children = _fake_comp_join  # type: ignore[assignment]
            out = solve_node(
                q_root,
                config=SolverConfig(workers=16, total_workers=16, portfolio_lanes=1),
                cut_library=cut_lib,
                deadline=monotonic() + 320,
                root_k=8,
                solve_leaf_fn=lambda *_a, **_kw: _StubLeafOut("UNKNOWN"),
                prove_relaxed_fn=None,
            )
        finally:
            solver_mod.propose_partition = orig_propose  # type: ignore[assignment]
            solver_mod.solve_and_join_children = orig_join  # type: ignore[assignment]

        self.assertEqual(out.status, "FEASIBLE")
        self.assertEqual(len(cut_lib), 0)
        self.assertEqual(len(seen_per_child_budgets), 2)
        # 320 秒留下一半给重试，八波各 20 秒。即使上层瞬间找到分法也保留递归窗口。
        self.assertIsNotNone(seen_per_child_budgets[0])
        self.assertAlmostEqual(float(seen_per_child_budgets[0] or 0.0), 20, delta=0.2)
        self.assertEqual(seen_per_child_budgets[0], seen_per_child_budgets[1])
        self.assertEqual(seen_cancel_flags, [True, True])
        # 父级总封顶保持充裕 (> 300s)，保障好分法 8 波累计耗时 > 单波窗口时仍能一路 1/8 -> 8/8 合拢！
        self.assertGreater(seen_total_budgets[1], 300)
        # k=1 首波 UNKNOWN 后记入 timeout_avoid_plans，使同档 luby=1 的 k=2 自动避开坏分法旋转新分法！
        self.assertEqual(seen_avoids, [0, 1])

    def test_gate1_zero_magic_and_source_hygiene_audit(self) -> None:
        hygiene = scan_source_hygiene_and_zero_coupling()
        zero_magic = scan_zero_magic_and_banned_symbols()
        self.assertEqual(hygiene["bytecode_or_pycache_hits"], 0)
        self.assertEqual(hygiene["literal_tmp_home_user_hits"], 0)
        self.assertTrue(zero_magic["passed"])


if __name__ == "__main__":
    unittest.main()
