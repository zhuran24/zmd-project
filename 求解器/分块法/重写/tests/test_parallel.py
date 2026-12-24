"""异构 P/E 核弹性并发、S4 零饥饿全兄弟调度 + Booster 增援、墓碑见证池与无秒数锁 PID/会话租约单元测试。"""

from __future__ import annotations

import ast
import copy
from dataclasses import dataclass, field
import json
import multiprocessing
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

from 重写.accept import run_simulator_check, safe_tmpdir
from 重写.cuts import (
    CutLibrary,
    append_jsonl_durable,
    atomic_write_bytes,
    atomic_write_json,
    canonical_digest,
    cold_reverify_rule,
    validate_external_cut_record,
)
from 重写.leaf import (
    LeafResult,
    LeafWitness,
    prove_relaxation_infeasible,
    solve_leaf,
    verify_leaf_contract_in_memory,
)
from 重写.parallel import (
    GlobalBestSync,
    HardwareProfile,
    SharedWitnessHub,
    WitnessHub,
    WorkLeaseBook,
    detect_available_cores,
    detect_available_mem_gib,
    composite_frontier_core_demand,
    detect_physical_p_e_cores,
    estimate_composite_leaf_count,
    execute_subblock_batch,
    is_atomic_leaf,
    luby_multiplier,
    measure_process_rss_gib,
    count_online_hub_sessions,
    make_root_work_unit,
    plan_root_work_units,
)
from 重写.spec import (
    F_MIN_HONEST,
    compute_true_net_free,
    FacilityPolicy,
    StoragePolicy,
    WallPolicy,
    make_problem,
    normalize_contract,
)


def _make_subblock(
    frame: list[int],
    specs: dict[str, int] | None = None,
    *,
    pins: list[dict] | None = None,
    boxes: list[dict] | None = None,
    walls: list[dict] | None = None,
    core: dict | None = None,
    empty: list[list[int]] | None = None,
    power_mode: str = "relaxed_shared_pool",
    direct_mode: str = "both",
    allow_boundary_bridge: bool = True,
    allow_product_merge: bool = True,
    half_leaf_three_way: bool = True,
    forbid_mouth_cells: list[list] | None = None,
) -> dict:
    doc: dict = {
        "根框": [70, 70],
        "框": list(frame),
        "规格": dict(specs or {}),
        "成品箱": list(boxes or []),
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
            "allow_product_merge": allow_product_merge,
            "half_leaf_three_way": half_leaf_three_way,
            "forbid_mouth_cells": list(forbid_mouth_cells or []),
        },
    }
    if core is not None:
        doc["核心"] = copy.deepcopy(core)
    return normalize_contract(doc)


@dataclass
class _ProcProbeResult:
    status: str
    witnesses: list = field(default_factory=list)
    proven_infeasible: bool = False
    power_mode: str = "relaxed_ignore"
    direct_mode: str = "both"
    allow_boundary_bridge: bool = True
    elapsed_s: float = 0.0
    engine: str = "mp_probe"
    stats: dict = field(default_factory=dict)


def _top_level_composite_wave_probe_worker(
    q: dict,
    budget_s: float,
    max_witnesses: int = 1,
    workers: int = 1,
    *,
    core_ids: list[int] | None = None,
) -> _ProcProbeResult:
    t0 = monotonic()
    # 最紧块（规格含 32 台）耗时 0.12s 返回 FEASIBLE；次紧块（规格含 30 台）返回 UNKNOWN 触发 AND 早停
    m_cnt = sum(int(v) for v in (q.get("规格") or {}).values())
    sleep(0.10)
    if m_cnt >= 32:
        return _ProcProbeResult(
            status="FEASIBLE",
            witnesses=["dummy_wit"],
            proven_infeasible=False,
            elapsed_s=round(monotonic() - t0, 4),
            stats={
                "workers": int(workers),
                "core_count": len(core_ids) if core_ids is not None else int(workers),
                "received_budget_s": round(float(budget_s), 4),
                "machines": m_cnt,
            },
        )
    return _ProcProbeResult(
        status="UNKNOWN",
        witnesses=[],
        proven_infeasible=False,
        elapsed_s=round(monotonic() - t0, 4),
        stats={
            "workers": int(workers),
            "core_count": len(core_ids) if core_ids is not None else int(workers),
            "received_budget_s": round(float(budget_s), 4),
            "machines": m_cnt,
        },
    )


def _top_level_timed_worker(
    q: dict,
    budget_s: float,
    max_witnesses: int = 1,
    workers: int = 1,
) -> _ProcProbeResult:
    t0 = monotonic()
    sleep(0.24)
    return _ProcProbeResult(
        status="UNKNOWN",
        proven_infeasible=False,
        elapsed_s=round(monotonic() - t0, 4),
        stats={
            "pid": os.getpid(),
            "received_budget_s": round(float(budget_s), 4),
            "workers": int(workers),
            "frame": list(q["框"]),
        },
    )


def _top_level_starvation_trap_worker(
    q: dict,
    budget_s: float,
    max_witnesses: int = 1,
    workers: int = 1,
) -> _ProcProbeResult:
    """模拟排队饥饿病理：最紧两块 (x in {0, 10}) 需 4.0s，而较松第 3 块 (x == 20) 在 0.04s 立即证死！"""
    t0 = monotonic()
    if int(q["框"][0]) == 20:
        sleep(0.04)
        return _ProcProbeResult(
            status="INFEASIBLE",
            proven_infeasible=True,
            power_mode="relaxed_ignore",
            elapsed_s=round(monotonic() - t0, 4),
            stats={"pid": os.getpid()},
        )
    child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(4.0)"])
    try:
        child.wait(timeout=4.0)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    return _ProcProbeResult(
        status="UNKNOWN",
        proven_infeasible=False,
        elapsed_s=round(monotonic() - t0, 4),
        stats={"pid": os.getpid()},
    )


def _top_level_booster_race_worker(
    q: dict,
    budget_s: float,
    max_witnesses: int = 1,
    workers: int = 1,
) -> _ProcProbeResult:
    """模拟弹性增援：快块 (x > 0) 在 0.05s 解出 FEASIBLE 释放核；慢块 (x == 0) 在 1 核下需 3.0s，但在 >=2 核 Booster 下 0.08s 解出！"""
    t0 = monotonic()
    fake_wit = LeafWitness(
        manifest={"版本": 1, "施工": [], "开局": []},
        pins=[],
        poles=[],
        new_poles=[],
        occupied_cells=set(),
        exposed_ports=[],
        nets=[],
    )
    if int(q["框"][0]) > 0:
        sleep(0.05)
        return _ProcProbeResult(
            status="FEASIBLE",
            witnesses=[fake_wit],
            elapsed_s=round(monotonic() - t0, 4),
            stats={"pid": os.getpid(), "workers": int(workers)},
        )
    if int(workers) >= 2:
        sleep(0.08)
        return _ProcProbeResult(
            status="FEASIBLE",
            witnesses=[fake_wit],
            elapsed_s=round(monotonic() - t0, 4),
            stats={"pid": os.getpid(), "workers": int(workers), "boosted": True},
        )
    sleep(3.0)
    return _ProcProbeResult(
        status="FEASIBLE",
        witnesses=[fake_wit],
        elapsed_s=round(monotonic() - t0, 4),
        stats={"pid": os.getpid(), "workers": int(workers), "boosted": False},
    )


def _top_level_escalating_booster_after_unknown_worker(
    q: dict,
    budget_s: float,
    max_witnesses: int = 1,
    workers: int = 1,
) -> _ProcProbeResult:
    """模拟根因 2：前序兄弟块全部返回 UNKNOWN（feasible_obs_times 为空！）分两批释放核：
    第 1 批 (x in {10, 20}) 在 0.04s 返回 UNKNOWN 释放 2 核触发 2 核小 Booster；
    第 2 批 (x >= 30) 在 0.10s 返回 UNKNOWN 再释放 3 核；
    末位慢块 (x == 0) 唯有拿到 >= 4 核升级版大 Booster 时才在 0.06s 解出 FEASIBLE！"""
    t0 = monotonic()
    x0 = int(q["框"][0])
    if x0 in (10, 20):
        sleep(0.04)
        return _ProcProbeResult(
            status="UNKNOWN",
            elapsed_s=round(monotonic() - t0, 4),
            stats={"pid": os.getpid(), "workers": int(workers)},
        )
    if x0 >= 30:
        sleep(0.10)
        return _ProcProbeResult(
            status="UNKNOWN",
            elapsed_s=round(monotonic() - t0, 4),
            stats={"pid": os.getpid(), "workers": int(workers)},
        )
    if int(workers) >= 4:
        fake_wit = LeafWitness(
            manifest={"版本": 1, "施工": [], "开局": []},
            pins=[],
            poles=[],
            new_poles=[],
            occupied_cells=set(),
            exposed_ports=[],
            nets=[],
        )
        sleep(0.06)
        return _ProcProbeResult(
            status="FEASIBLE",
            witnesses=[fake_wit],
            elapsed_s=round(monotonic() - t0, 4),
            stats={"pid": os.getpid(), "workers": int(workers), "escalated": True},
        )
    sleep(3.5)
    return _ProcProbeResult(
        status="UNKNOWN",
        elapsed_s=round(monotonic() - t0, 4),
        stats={"pid": os.getpid(), "workers": int(workers), "escalated": False},
    )


def _dead_lease_child_holder(hub_str: str, unit_id: str) -> None:
    book = WorkLeaseBook(Path(hub_str))
    ok = book.try_acquire(unit_id, "crashed-local-worker")
    os._exit(0 if ok else 2)


class TestHardwareProfilePEAndElasticMemory(unittest.TestCase):
    def test_pe_core_detection_and_zero_oversubscription(self) -> None:
        ordered, p_cores, e_cores = detect_physical_p_e_cores()
        self.assertGreaterEqual(len(ordered), 1)
        self.assertEqual(len(ordered), len(p_cores) + len(e_cores))
        self.assertGreaterEqual(len(p_cores), 1)
        self.assertGreaterEqual(detect_available_cores(), 1)
        self.assertGreater(detect_available_mem_gib(), 0.2)
        self.assertGreaterEqual(measure_process_rss_gib(), 0.0)
        self.assertEqual([luby_multiplier(k) for k in range(1, 8)], [1, 1, 2, 1, 1, 2, 4])

        for cores, mem in ((1, 4.0), (2, 4.0), (3, 6.0), (4, 6.0), (8, 50.0), (12, 64.0)):
            hw = HardwareProfile.detect(total_workers=cores, mem_gib=mem)
            self.assertEqual(hw.portfolio_lanes, 1)
            self.assertLessEqual(
                hw.portfolio_lanes * hw.subblock_pool_workers * hw.threads_per_leaf,
                hw.total_cores,
            )

        # v6e1 (44 核 / 173 GiB) 与 G4/H100 (48 核 / 176 GiB) 零魔数派生 2 / 3 车道
        hw_v6e = HardwareProfile.detect(
            total_workers=44, affinity_cores=range(44), mem_gib=173.0
        )
        self.assertEqual(hw_v6e.portfolio_lanes, 2)
        self.assertEqual(hw_v6e.plan_batch(8)[2], 1)

        hw_48 = HardwareProfile.detect(
            total_workers=48, affinity_cores=range(48), mem_gib=176.0
        )
        self.assertEqual(hw_48.portfolio_lanes, 3)
        self.assertEqual(hw_48.plan_batch(8)[2], 1)
        self.assertEqual(hw_48.plan_batch(2), (2, 8, 1))
        single_lane = hw_48.for_single_lane()
        self.assertEqual(single_lane.portfolio_lanes, 1)
        self.assertEqual(single_lane.total_cores, 16)

        with self.assertRaises(ValueError):
            HardwareProfile(
                total_cores=12,
                mem_gib=64.0,
                portfolio_lanes=2,
                subblock_pool_workers=4,
                threads_per_leaf=2,
            )


class TestS4ElasticAllSiblingsAndDynamicBooster(unittest.TestCase):
    def test_s4_zero_starvation_fast_kill_and_zero_loss_booster(self) -> None:
        hw4 = HardwareProfile.detect(
            total_workers=4, mem_gib=6.0, enable_portfolio=False
        )
        # 1) m=4 全兄弟 t=0 同时上核（1 波拿满 100% 预算）
        qs4 = [_make_subblock([10 * i, 0, 8, 8], {"炼蓝铁块": 1}) for i in range(4)]
        t0 = monotonic()
        out_par = execute_subblock_batch(
            [0, 1, 2, 3],
            qs4,
            stage_budget_s=12.0,
            deadline=t0 + 12.0,
            hw=hw4,
            solve_leaf_fn=_top_level_timed_worker,
            max_witnesses=1,
        )
        dt_par = monotonic() - t0
        self.assertTrue(out_par.used_multiprocess)
        self.assertEqual(out_par.waves, 1)
        self.assertAlmostEqual(out_par.per_block_budget_s, 12.0, places=2)
        self.assertLess(dt_par, 0.90)
        self.assertEqual(len({r.stats["pid"] for r in out_par.results.values()}), 4)

        # 2) 排队饥饿病理消除：块 0, 1 极紧且慢 (4.0s)，块 2 较松但 0.04s 即证死 -> S4 全兄弟同启秒杀止损！
        q_tight0 = _make_subblock([0, 0, 4, 4], {"炼蓝铁块": 1})
        q_tight1 = _make_subblock([10, 0, 4, 4], {"炼蓝铁块": 1})
        q_loose_dead = _make_subblock([20, 0, 10, 10], {"炼蓝铁块": 1})
        q_other = _make_subblock([40, 0, 12, 12], {"炼蓝铁块": 1})
        t1 = monotonic()
        out_kill = execute_subblock_batch(
            [0, 1, 2, 3],
            [q_tight0, q_tight1, q_loose_dead, q_other],
            stage_budget_s=10.0,
            deadline=t1 + 10.0,
            hw=hw4,
            solve_leaf_fn=_top_level_starvation_trap_worker,
            max_witnesses=1,
            cancel_on_infeasible=True,
        )
        dt_kill = monotonic() - t1
        self.assertTrue(out_kill.cancelled_early)
        self.assertEqual(out_kill.trigger_infeasible_idx, 2)
        self.assertLess(dt_kill, 0.80)

        # 3) 零进度损失 Dynamic Booster：3 个快块 0.05s 解出释放 3 核 -> 自动为最紧慢块 0 派生 3 核 Booster 0.08s 极速解出！
        qs_boost = [
            _make_subblock([0, 0, 4, 4], {"炼蓝铁块": 1}),
            _make_subblock([10, 0, 8, 8], {"炼蓝铁块": 1}),
            _make_subblock([20, 0, 9, 9], {"炼蓝铁块": 1}),
            _make_subblock([30, 0, 10, 10], {"炼蓝铁块": 1}),
        ]
        t2 = monotonic()
        out_bst = execute_subblock_batch(
            [0, 1, 2, 3],
            qs_boost,
            stage_budget_s=8.0,
            deadline=t2 + 8.0,
            hw=hw4,
            solve_leaf_fn=_top_level_booster_race_worker,
            max_witnesses=1,
            enable_boosters=True,
        )
        dt_bst = monotonic() - t2
        self.assertGreaterEqual(out_bst.boosters_launched, 1)
        self.assertLess(dt_bst, 1.2, f"Booster 未加速慢块: dt={dt_bst:.3f}s")
        self.assertTrue(out_bst.results[0].stats.get("boosted"))

        # 4) 回归 #195-2：前 5 个快块全部返回 UNKNOWN（feasible_obs_times 为空！）分两波释放核，
        #    慢块 0 先获 2 核 Booster，随后更多核释放凑满 >=4 核时自动终止旧 2 核 Booster 升级为 5 核大 Booster 极速解出！
        hw6 = HardwareProfile.detect(
            total_workers=6, mem_gib=12.0, enable_portfolio=False
        )
        qs_esc = [
            _make_subblock([0, 0, 4, 4], {"炼蓝铁块": 1}),
            _make_subblock([10, 0, 8, 8], {"炼蓝铁块": 1}),
            _make_subblock([20, 0, 8, 8], {"炼蓝铁块": 1}),
            _make_subblock([30, 0, 9, 9], {"炼蓝铁块": 1}),
            _make_subblock([40, 0, 10, 10], {"炼蓝铁块": 1}),
            _make_subblock([50, 0, 11, 11], {"炼蓝铁块": 1}),
        ]
        t3 = monotonic()
        out_esc = execute_subblock_batch(
            [0, 1, 2, 3, 4, 5],
            qs_esc,
            stage_budget_s=8.0,
            deadline=t3 + 8.0,
            hw=hw6,
            solve_leaf_fn=_top_level_escalating_booster_after_unknown_worker,
            max_witnesses=1,
            enable_boosters=True,
        )
        dt_esc = monotonic() - t3
        self.assertEqual(out_esc.results[0].status, "FEASIBLE")
        self.assertTrue(out_esc.results[0].stats.get("escalated"))
        self.assertGreaterEqual(int(out_esc.results[0].stats.get("workers", 0)), 4)
        self.assertGreaterEqual(out_esc.boosters_launched, 2)
        self.assertLess(dt_esc, 1.20)


class TestE3HybridLeafAndLockFreeCRDTSharing(unittest.TestCase):
    def test_e3_hybrid_race_18_and_zero_false_kill_completeness(self) -> None:
        q18 = make_problem("18", width=26, height=18, power_mode="self_contained")
        res18 = solve_leaf(q18, budget_s=6.0, max_witnesses=1, workers=3)
        self.assertEqual(res18.status, "FEASIBLE")
        self.assertFalse(res18.proven_infeasible)
        self.assertTrue(verify_leaf_contract_in_memory(q18, res18.witnesses[0])["通过"])
        sim_rep = run_simulator_check(
            res18.witnesses[0].manifest,
            zero_step=False,
            frame=q18["框"],
            allow_outer_poles=False,
        )
        self.assertTrue(sim_rep.passed, sim_rep.reasons)

        q24_tight = make_problem("24", width=20, height=16, power_mode="relaxed_shared_pool")
        res_unk = solve_leaf(q24_tight, budget_s=0.03, max_witnesses=1, workers=3)
        if res_unk.status != "FEASIBLE":
            self.assertEqual(res_unk.status, "UNKNOWN")
            self.assertFalse(res_unk.proven_infeasible)

        pins_12 = [
            {"id": i, "边": "上", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 21], "格": None}
            for i in range(12)
        ] + [
            {"id": 12 + i, "边": "下", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 21], "格": None}
            for i in range(12)
        ]
        q12_infeas = _make_subblock(
            [10, 10, 12, 9],
            {"炼蓝铁块": 12},
            pins=pins_12,
            power_mode="relaxed_shared_pool",
            direct_mode="out_only",
        )
        res12_inf = solve_leaf(q12_infeas, budget_s=4.0, max_witnesses=1, workers=2)
        self.assertEqual(res12_inf.status, "INFEASIBLE")
        self.assertTrue(res12_inf.proven_infeasible)
        self.assertEqual(res12_inf.power_mode, "relaxed_ignore")

        lib = CutLibrary()
        rec_cut = lib.record_infeasible(
            q12_infeas,
            already_proven_relaxed=True,
            prove_fn=prove_relaxation_infeasible,
            power_scope="relaxed_ignore",
            budget_s=4.0,
        )
        self.assertIsNotNone(rec_cut)
        self.assertTrue(cold_reverify_rule(rec_cut, prove_fn=prove_relaxation_infeasible, timeout_s=4.0))

    def test_witness_hub_translation_tombstone_eviction_empty_filter_and_prod_hub(self) -> None:
        self.assertIs(SharedWitnessHub, WitnessHub)
        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            tdir = Path(td)
            hub_dir = tdir / "hub"
            s0_dir = tdir / "s0"
            s1_dir = tdir / "s1"

            hub_s0 = WitnessHub.from_dirs(s0_dir, hub_dir, resume=False, shard_id=0)
            hub_s1 = WitnessHub.from_dirs(s1_dir, hub_dir, resume=False, shard_id=1)

            # 1) 0 实体纯过路空废见证自动过滤，绝不污染 shared_witnesses.jsonl 且不计入 rejected
            q_corridor = _make_subblock(
                [10, 10, 2, 2],
                {},
                pins=[
                    {"id": 1, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 11], "格": 10},
                    {"id": 2, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [10, 11], "格": 10},
                ],
            )
            res_corr = solve_leaf(q_corridor, budget_s=3.0, max_witnesses=1, workers=1)
            self.assertEqual(res_corr.status, "FEASIBLE")
            self.assertIsNone(hub_s0.publish_witness(q_corridor, res_corr.witnesses[0]))
            self.assertEqual(hub_s0.stats["filtered_empty"], 1)
            self.assertEqual(hub_s0.stats["rejected"], 0)

            # 2) 真机器子块跨机平移复用 + tombstone 墓碑跨分片实时驱逐
            q_orig = _make_subblock(
                [10, 10, 8, 6],
                {"炼蓝铁块": 1, "碎蓝铁块": 1},
                pins=[
                    {"id": 1, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 15], "格": None},
                    {"id": 2, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [10, 15], "格": None},
                ],
                power_mode="self_contained",
            )
            leaf_res = solve_leaf(q_orig, budget_s=8.0, max_witnesses=1, workers=2)
            self.assertEqual(leaf_res.status, "FEASIBLE")
            wid = hub_s0.publish_witness(q_orig, leaf_res.witnesses[0])
            self.assertIsNotNone(wid)

            q_shifted = _make_subblock(
                [34, 42, 8, 6],
                {"炼蓝铁块": 1, "碎蓝铁块": 1},
                pins=[
                    {"id": 902, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [42, 47], "格": None},
                    {"id": 901, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [42, 47], "格": None},
                ],
                power_mode="relaxed_shared_pool",
            )
            reused = hub_s1.lookup_witnesses(q_shifted, max_witnesses=1, force_sync=True)
            self.assertEqual(len(reused), 1)
            self.assertEqual(reused[0].witness_id, wid)
            self.assertTrue(verify_leaf_contract_in_memory(q_shifted, reused[0])["通过"])

            # Shard 1 在动态验收中发现该叶见证导致堵塞，调用 evict_matching_witness 双写墓碑！
            ev_id = hub_s1.evict_matching_witness(
                q_shifted, reused[0], reason="dynamic_jam_test", coords=[[35, 43]]
            )
            self.assertEqual(ev_id, wid)
            self.assertEqual(hub_s1.lookup_witnesses(q_shifted, max_witnesses=1), [])

            # Shard 0 增量同步后立即驱逐该坏见证，新冷启动 Shard 2 加载亦 0 命中！
            hub_s0.sync_from_disk()
            self.assertNotIn(wid, hub_s0.records_by_id)
            self.assertEqual(hub_s0.lookup_witnesses(q_orig, max_witnesses=1), [])
            hub_s2 = WitnessHub.from_dirs(tdir / "s2", hub_dir, resume=True, shard_id=2)
            self.assertNotIn(wid, hub_s2.records_by_id)
            self.assertEqual(hub_s2.lookup_witnesses(q_shifted, max_witnesses=1), [])

        # 3) 若本机存在生产运行攒下的 3,617 条唯一见证文件，核验 0 rejected 加载与 0 实体走廊过滤
        prod_wits = (
            Path.home()
            / "zmd-work"
            / "runs"
            / "colab-fleet"
            / "zmd-219-prod"
            / "hub"
            / "shared_witnesses.jsonl"
        )
        if prod_wits.is_file():
            prod_hub = WitnessHub(shared_jsonl_path=prod_wits, load_existing=True)
            self.assertEqual(prod_hub.stats["rejected"], 0)
            self.assertGreater(len(prod_hub), 2000)
            self.assertGreaterEqual(prod_hub.stats["filtered_empty"], 0)
            self.assertTrue(
                all(
                    sum(int(v) for v in (r.get("specs") or {}).values()) > 0
                    or len(r.get("boxes") or []) > 0
                    or any(
                        u["种类"][0] in ("仓库取货口", "协议核心")
                        for u in r["witness"]["manifest"]["施工"]
                    )
                    for r in prod_hub.records_by_id.values()
                )
            )


class TestGlobalBestWorkUnitsAndPIDLeaseBook(unittest.TestCase):
    def test_global_best_free_rect_work_units_and_pid_session_lease_reclaim(self) -> None:
        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            tdir = Path(td)
            hub_dir = tdir / "hub"

            # 1) 只有另给全图上界才可剪枝，预留框是最小要求。
            sync_a = GlobalBestSync(hub_dir, shard_id=0)
            sync_b = GlobalBestSync(hub_dir, shard_id=1)
            self.assertFalse(sync_a.publish_global_best((256, 16), [16, 16], certified=False))
            self.assertTrue(sync_a.publish_global_best((196, 7), [42, 0, 28, 7], certified=True))
            for rect, bound, prunable in (
                ([14, 14], (196, 14), False),
                ([28, 7], (196, 7), True),
                ([58, 0, 12, 16], (192, 12), True),
            ):
                self.assertFalse(sync_b.should_prune_rect(rect)[0])
                self.assertEqual(
                    sync_b.should_prune_rect(rect, score_upper_bound=bound)[0], prunable
                )

            # 2) plan_root_work_units 保留完整合法策略空间（0 TWO_BOXES / merge=False 肢解，支持 [6, 6] 自由空地）
            q219 = make_problem("219")
            units = plan_root_work_units(q219, max_units_per_rect=8, base_seed=317)
            self.assertEqual(len(units), 8)
            self.assertEqual(len({u.unit_id for u in units}), 8)
            self.assertEqual(len({u.seed_stride for u in units}), 8)
            for u in units:
                self.assertIsNone(u.root_k)
                self.assertEqual(u.storage_policy_hint, StoragePolicy.FREE_0_TO_6.value)
                self.assertTrue(u.allow_product_merge_hint)
                self.assertEqual(u.empty_rect_candidate, (6, 6))
                self.assertFalse(hasattr(u, "wall_gap_hint"))

            # 2b) 回归 #168：无写死 16 上限！当 active_sessions.json 有 10 个在线分片 × 每分片 3 车道时自动扩展至 30 单元，且 make_root_work_unit 支持无上限动态续造
            big_hub = tdir / "big_cluster_hub"
            big_hub.mkdir(parents=True, exist_ok=True)
            atomic_write_json(big_hub / "active_sessions.json", {"online_shards": list(range(10))})
            self.assertEqual(count_online_hub_sessions(big_hub), 10)
            cluster_units = plan_root_work_units(
                q219,
                hub_dir=big_hub,
                min_units_per_shard=3,
                base_seed=317,
            )
            self.assertEqual(len(cluster_units), 30)
            self.assertEqual(cluster_units[0], make_root_work_unit(q219, ordinal=0, base_seed=317))
            self.assertEqual(cluster_units[29], make_root_work_unit(q219, ordinal=29, base_seed=317))
            u_overflow = make_root_work_unit(q219, ordinal=30, base_seed=317)
            self.assertEqual(u_overflow.ordinal, 30)
            self.assertEqual(u_overflow.empty_rect_candidate, (6, 6))
            self.assertNotIn(u_overflow.unit_id, {u.unit_id for u in cluster_units})

            # 3) WorkLeaseBook：存活互斥、UNKNOWN 释放、死 PID 0 秒原子回收、远端掉线会话 0 秒回收
            lease_hub = tdir / "lease_hub"
            book1 = WorkLeaseBook(lease_hub)
            book2 = WorkLeaseBook(lease_hub)
            self.assertTrue(book1.try_acquire("u_live", "shard0-lane0"))
            self.assertFalse(book2.try_acquire("u_live", "shard1-lane0"))
            book1.mark_completed("u_live", "shard0-lane0", "UNKNOWN", proven_infeasible=False)
            self.assertTrue(book2.try_acquire("u_live", "shard1-lane0"))
            book2.mark_completed("u_live", "shard1-lane0", "INFEASIBLE", proven_infeasible=True)
            self.assertFalse(book1.try_acquire("u_live", "shard0-lane0"))

            # 子进程获取租约后不释放直接退出（模拟崩溃/被杀）：主进程必须凭 os.kill(pid, 0) 立即秒级接管！
            if "fork" in multiprocessing.get_all_start_methods():
                ctx = multiprocessing.get_context("fork")
                p_crash = ctx.Process(target=_dead_lease_child_holder, args=(str(lease_hub), "u_crashed"))
                p_crash.start()
                p_crash.join(timeout=3.0)
                self.assertEqual(p_crash.exitcode, 0)
                self.assertTrue((lease_hub / "leases" / "u_crashed.json").is_file())
                t_rec = monotonic()
                self.assertTrue(book1.try_acquire("u_crashed", "shard0-reclaimer"))
                self.assertLess(monotonic() - t_rec, 0.2)

            # 模拟远端异机租约：当 active_sessions.json 标记 shard3 掉线时立即原子回收
            remote_lease = lease_hub / "leases" / "u_remote.json"
            atomic_write_json(
                remote_lease,
                {
                    "unit_id": "u_remote",
                    "owner": "shard3-main",
                    "host_id": "remote_host_digest",
                    "pid": 99999,
                    "proc_start_ticks": 12345,
                    "status": "leased",
                },
            )
            atomic_write_json(lease_hub / "active_sessions.json", {"online_shards": [0, 3]})
            self.assertFalse(book1.try_acquire("u_remote", "shard0-main"))
            atomic_write_json(lease_hub / "active_sessions.json", {"online_shards": [0]})
            self.assertTrue(book1.try_acquire("u_remote", "shard0-main"))


class TestCompositeSubtreeFrontierConcentrationAndUnknownEarlyStop(unittest.TestCase):
    def test_composite_vs_atomic_core_quantum_and_unknown_and_early_stop(self) -> None:
        """复合大区按 D_i = 3 * k_i 集中喂满车道核（消除除以 8 稀释），每波独立享有 per_block_budget_s 且单波 UNKNOWN 立即止损。"""
        q_atomic = _make_subblock([0, 0, 14, 14], {"炼蓝铁块": 6})
        self.assertTrue(is_atomic_leaf(q_atomic))
        self.assertEqual(estimate_composite_leaf_count(q_atomic), 1)
        self.assertEqual(composite_frontier_core_demand(q_atomic), 3)

        # 7..16 台先直探，未定后仍能继续下切，需要为可能的子树留出资源。
        for m_tight, box_wh in ((8, [0, 0, 12, 9]), (12, [0, 0, 15, 10]), (16, [0, 0, 16, 12])):
            q_tight = _make_subblock(box_wh, {"炼蓝铁块": m_tight})
            self.assertLess(
                compute_true_net_free(q_tight)["net_free"],
                F_MIN_HONEST[m_tight],
            )
            self.assertFalse(is_atomic_leaf(q_tight))
            expected = (m_tight + 5) // 6
            self.assertEqual(estimate_composite_leaf_count(q_tight), expected)
            self.assertEqual(composite_frontier_core_demand(q_tight), 3 * expected)

        # 构造 8 个典型 d=0 复合大区（26~32 台制造机，框约 25x22 = 550 格）
        # idx=5 放 32 台最紧 (rho 最小 -> 第 1 波)，idx=2 放 30 台次紧 (-> 第 2 波返回 UNKNOWN)，其余 6 个放 26~28 台应被早停跳过！
        machine_counts = [26, 27, 30, 26, 28, 32, 27, 26]
        districts = [
            _make_subblock([0, 0, 25, 22], {"炼蓝铁块": mc})
            for mc in machine_counts
        ]
        for qd in districts:
            self.assertFalse(is_atomic_leaf(qd))
            self.assertGreaterEqual(estimate_composite_leaf_count(qd), 4)
            self.assertGreaterEqual(composite_frontier_core_demand(qd), 12)

        # 12 核与 16 核车道：单波集中全车道核攻坚 1 个大区 (par=1, threads=12/16, waves=8)
        hw_12 = HardwareProfile.detect(
            total_workers=12, affinity_cores=range(12), mem_gib=32.0, enable_portfolio=False
        )
        self.assertEqual(hw_12.plan_batch(8, q_list=districts), (1, 12, 8))
        hw_16 = HardwareProfile.detect(
            total_workers=16, affinity_cores=range(16), mem_gib=64.0, enable_portfolio=False
        )
        self.assertEqual(hw_16.plan_batch(8, q_list=districts), (1, 16, 8))
        # 24 核大车道：并发 <= 2 个大区，每个在跑大区均分得 >= 12 核
        hw_24 = HardwareProfile.detect(
            total_workers=24, affinity_cores=range(24), mem_gib=80.0, enable_portfolio=False
        )
        par_24, th_24, _ = hw_24.plan_batch(8, q_list=districts)
        self.assertLessEqual(par_24, 2)
        self.assertGreaterEqual(th_24, 12)
        # 原子叶层保持 S4 8 兄弟同时铺满
        atomic_8 = [copy.deepcopy(q_atomic) for _ in range(8)]
        self.assertEqual(hw_16.plan_batch(8, q_list=atomic_8), (8, 2, 1))

        # 实跑 16 核车道（模拟核令牌 0..15）：
        # 第 1 波（idx=5, 32 台）拿到满 16 核与 1.5s 窗口解出 FEASIBLE（耗时 ~0.1s）；
        # 第 2 波（idx=2, 30 台）同样拿到满 16 核与独立完整的 1.5s 窗口（绝不被第 1 波扣减！），返回 UNKNOWN 后立即早停剩余 6 波！
        now0 = monotonic()
        outcome = execute_subblock_batch(
            list(range(8)),
            districts,
            stage_budget_s=120.0,
            per_block_budget_s=1.5,
            deadline=now0 + 120.0,
            hw=hw_16,
            solve_leaf_fn=_top_level_composite_wave_probe_worker,
            cancel_on_infeasible=True,
            cancel_on_unknown=True,
            lane_cores=list(range(16)),
        )
        self.assertEqual(outcome.parallel_workers, 1)
        self.assertEqual(outcome.threads_per_leaf, 16)
        self.assertTrue(outcome.cancelled_early)
        self.assertIsNone(outcome.trigger_infeasible_idx)
        self.assertEqual(outcome.trigger_unknown_idx, 2)
        self.assertEqual(set(outcome.results.keys()), {5, 2})
        self.assertEqual(len(outcome.cancelled_indices), 6)
        self.assertEqual(outcome.results[5].status, "FEASIBLE")
        self.assertEqual(outcome.results[5].stats["workers"], 16)
        self.assertAlmostEqual(outcome.results[5].stats["received_budget_s"], 1.5, delta=0.05)
        self.assertEqual(outcome.results[2].status, "UNKNOWN")
        self.assertEqual(outcome.results[2].stats["workers"], 16)
        self.assertAlmostEqual(outcome.results[2].stats["received_budget_s"], 1.5, delta=0.05)


class TestTrack2HygieneAndZeroBytecodeGate(unittest.TestCase):
    def test_track2_files_hygiene_and_zero_bytecode(self) -> None:
        rewrite_dir = Path(__file__).resolve().parents[1]
        solver_dir = rewrite_dir.parent
        owned_files = [
            rewrite_dir / "leaf.py",
            rewrite_dir / "seam.py",
            rewrite_dir / "parallel.py",
            rewrite_dir / "tests" / "test_leaf.py",
            rewrite_dir / "tests" / "test_seam.py",
            rewrite_dir / "tests" / "test_parallel.py",
        ]
        tok_tmp = "/" + "t" + "mp"
        tok_home = "/" + "h" + "ome" + "/"
        tok_umock = "unittest" + "." + "mock"
        tok_mpatch = "mock" + "." + "patch"
        tok_alrm = "SIG" + "ALRM"
        cur_user = Path.home().name
        re_sys_tmp = re.compile(r"(?<![/\w-])" + re.escape(tok_tmp) + r"(?=$|[^\w-])")
        legacy_mods = {
            "迭代", "common_u", "upper_u", "split_u", "adaptive",
            "district", "exterior", "screens", "library", "join2d",
        }

        for fp in owned_files:
            self.assertTrue(fp.is_file(), f"缺少文件: {fp.name}")
            txt = fp.read_text(encoding="utf-8")
            self.assertIsNone(re_sys_tmp.search(txt), f"{fp.name} 含系统临时目录字面量")
            self.assertNotIn(tok_home, txt, f"{fp.name} 含主目录前缀")
            if len(cur_user) >= 3:
                self.assertNotIn(cur_user, txt, f"{fp.name} 含本机用户名")
            for btok in (tok_umock, tok_mpatch, tok_alrm):
                self.assertNotIn(btok, txt, f"{fp.name} 含禁用符号 {btok}")
            tree = ast.parse(txt, filename=fp.name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(set(alias.name.split(".")) & legacy_mods)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(set(node.module.split(".")) & legacy_mods)

        for sub in (rewrite_dir, solver_dir / "精确块", solver_dir / "下层"):
            if sub.is_dir():
                for p in sub.rglob("*"):
                    self.assertNotEqual(p.name, "__pycache__")
                    self.assertNotIn(p.suffix, {".pyc", ".pyo"})


if __name__ == "__main__":
    unittest.main()
