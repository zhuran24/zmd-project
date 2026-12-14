"""单机多核自适应并发、真多进程波次稀释消除、中型块多起点启发式、无锁 CRDT 热共享与多机分片单元测试。"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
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
    canonical_digest,
    cold_reverify_rule,
    validate_external_cut_record,
)
from 重写.leaf import (
    LeafResult,
    compute_leaf_heuristic_budget,
    prove_relaxation_infeasible,
    solve_leaf,
    verify_leaf_contract_in_memory,
)
from 重写.parallel import (
    GlobalBestSync,
    HardwareProfile,
    WitnessHub,
    WorkLeaseBook,
    detect_available_cores,
    detect_available_mem_gib,
    execute_subblock_batch,
    plan_root_work_units,
)
from 重写.solver import (
    SolverConfig,
    _direct_leaf_budget,
    _execute_parallel_unknown_children,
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


def _mp_slow_leaf_for_rec_cancel(
    q_sub: dict, budget_s: float, max_witnesses: int = 1, workers: int = 1
) -> LeafResult:
    sleep(min(2.4, max(0.05, float(budget_s))))
    return LeafResult(status="UNKNOWN", proven_infeasible=False)


def _mp_false_relax_probe(*_args, **_kwargs) -> bool:
    return False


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
    allow_product_merge: bool = False,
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


def _top_level_timed_worker(
    q: dict,
    budget_s: float,
    max_witnesses: int = 1,
    workers: int = 1,
) -> _ProcProbeResult:
    """顶层可跨进程函数：用于实测真多进程并发波次预算与 PID 隔离（严格控制在 <= 4 核）。"""
    t0 = monotonic()
    sleep(0.28)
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


def _top_level_early_infeasible_or_heavy_worker(
    q: dict,
    budget_s: float,
    max_witnesses: int = 1,
    workers: int = 1,
) -> _ProcProbeResult:
    """顶层可跨进程函数：块 x==0 在 0.04s 严格返回 INFEASIBLE，其余重块派生嵌套子进程睡眠 4.0s 以检验整进程组毫秒级取消。"""
    t0 = monotonic()
    if int(q["框"][0]) == 0:
        sleep(0.04)
        return _ProcProbeResult(
            status="INFEASIBLE",
            proven_infeasible=True,
            power_mode="relaxed_ignore",
            elapsed_s=round(monotonic() - t0, 4),
            stats={"pid": os.getpid()},
        )
    # 模拟重子块内部正在跑长耗时 C++ 子进程，验证 os.killpg 整组立即回收无孤儿残留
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


class TestHardwareProfileAndThreeTierBudgeting(unittest.TestCase):
    def test_hardware_profile_real_specs_and_zero_oversubscription(self) -> None:
        """核验本机 1~4 核及 Colab 四类大内存实例（8/12/44/48 核）三级配核零超卖且彻底消除 m=6..8 波次稀释。"""
        # 1) 本机小核单测 (1, 2, 4 核 / 4~6 GiB)：保持 portfolio_lanes == 1
        for cores, mem in ((1, 4.0), (2, 4.0), (3, 6.0), (4, 6.0)):
            hw = HardwareProfile.detect(total_workers=cores, mem_gib=mem)
            self.assertEqual(hw.portfolio_lanes, 1)
            self.assertLessEqual(
                hw.portfolio_lanes * hw.subblock_pool_workers * hw.threads_per_leaf,
                hw.total_cores,
            )

        # 2) High-RAM CPU (8 核 / 50 GiB)：1 路 × 8 子块进程 × 1 线程，m=8 仅 1 波
        hw_8 = HardwareProfile.detect(total_workers=8, mem_gib=50.0)
        self.assertEqual(hw_8.portfolio_lanes, 1)
        self.assertEqual(hw_8.subblock_pool_workers, 8)
        self.assertEqual(hw_8.threads_per_leaf, 1)
        self.assertEqual(hw_8.plan_batch(8), (8, 1, 1))

        # 3) A100-hm (12 核 / 167 GiB)：2 路 × 6 子块进程 × 1 线程 = 12 <= 12，m=6 仅 1 波
        hw_a100 = HardwareProfile.detect(total_workers=12, mem_gib=167.0)
        self.assertIn(hw_a100.portfolio_lanes, (1, 2))
        self.assertEqual(hw_a100.portfolio_lanes, 2)
        self.assertEqual(hw_a100.subblock_pool_workers, 6)
        self.assertEqual(hw_a100.threads_per_leaf, 1)
        self.assertLessEqual(
            hw_a100.portfolio_lanes * hw_a100.subblock_pool_workers * hw_a100.threads_per_leaf,
            12,
        )

        # 4) TPU v6e1 (44 核 / 173 GiB)：2 路 × 11 子块进程 × 2 线程 = 44 <= 44，m=8..10 仅 1 波！
        hw_v6e = HardwareProfile.detect(total_workers=44, mem_gib=173.0)
        self.assertIn(hw_v6e.portfolio_lanes, (2, 3))
        self.assertGreaterEqual(hw_v6e.subblock_pool_workers, 8)
        self.assertGreaterEqual(hw_v6e.threads_per_leaf, 2)
        self.assertLessEqual(
            hw_v6e.portfolio_lanes * hw_v6e.subblock_pool_workers * hw_v6e.threads_per_leaf,
            44,
        )
        _, leaf_th_8, waves_8 = hw_v6e.plan_batch(8)
        self.assertEqual(waves_8, 1)
        self.assertGreaterEqual(leaf_th_8, 2)

        # 5) G4 / H100 (48 核 / 176~177 GiB)：3 路 × 8 子块进程 × 2 线程 = 48 <= 48，m=8 仅 1 波！
        hw_48 = HardwareProfile.detect(total_workers=48, mem_gib=176.0)
        self.assertEqual(hw_48.portfolio_lanes, 3)
        self.assertEqual(hw_48.subblock_pool_workers, 8)
        self.assertEqual(hw_48.threads_per_leaf, 2)
        self.assertEqual(
            hw_48.portfolio_lanes * hw_48.subblock_pool_workers * hw_48.threads_per_leaf,
            48,
        )
        self.assertEqual(hw_48.plan_batch(8)[2], 1)

        # 闲置槽位自动捐献线程但绝不超卖（如 48 核 3 车道跑 m=2 子块：每车道 16 核 -> 2 进程 × 8 线程 = 16，3*2*8 = 48）
        par_2, th_2, w_2 = hw_48.plan_batch(2)
        self.assertEqual((par_2, th_2, w_2), (2, 8, 1))
        self.assertLessEqual(hw_48.portfolio_lanes * par_2 * th_2, 48)

        # 显式构造超卖配置必须立即抛 ValueError
        with self.assertRaises(ValueError):
            HardwareProfile(
                total_cores=12,
                mem_gib=64.0,
                portfolio_lanes=2,
                subblock_pool_workers=4,
                threads_per_leaf=2,
            )

        # 真实环境探测函数正常工作
        self.assertGreaterEqual(detect_available_cores(), 1)
        self.assertGreater(detect_available_mem_gib(), 0.5)


class TestMultiprocessWaveEliminationAndFastCancel(unittest.TestCase):
    def test_true_multiprocess_eliminates_wave_dilution_and_cancels_on_infeasible(self) -> None:
        """实测 4 核真多进程池（并发 <= 4）：m=4 子块 1 波拿满 100% 阶段预算，任一证死 <0.6s 立即强杀其余重子块。"""
        hw4 = HardwareProfile.detect(
            total_workers=4, mem_gib=6.0, enable_portfolio=False
        )
        self.assertEqual((hw4.portfolio_lanes, hw4.subblock_pool_workers, hw4.threads_per_leaf), (1, 4, 1))

        qs = [_make_subblock([10 * i, 0, 8, 8], {"炼蓝铁块": 1}) for i in range(4)]

        # A. 验证波次预算稀释消除：stage_budget_s = 12.0s 下 4 个子块同时开跑，每块实得完整 ~12.0s 预算，总墙钟 < 1.1s
        t0 = monotonic()
        out_par = execute_subblock_batch(
            [0, 1, 2, 3],
            qs,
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
        self.assertEqual(len(out_par.results), 4)
        # 4 个 0.28s 子块真并行总耗时显著小于串行 4 * 0.28 = 1.12s
        self.assertLess(dt_par, 0.95)
        child_pids = {res.stats["pid"] for res in out_par.results.values()}
        self.assertNotIn(os.getpid(), child_pids)
        self.assertEqual(len(child_pids), 4)
        for res in out_par.results.values():
            self.assertGreater(res.stats["received_budget_s"], 11.5)

        # B. 验证任一子块严格证死 (proven_infeasible=True) 时立即取消同层其余 4.0s 重块（总墙钟 < 0.7s）
        t1 = monotonic()
        out_cancel = execute_subblock_batch(
            [0, 1, 2, 3],
            qs,
            stage_budget_s=10.0,
            deadline=t1 + 10.0,
            hw=hw4,
            solve_leaf_fn=_top_level_early_infeasible_or_heavy_worker,
            max_witnesses=1,
            cancel_on_infeasible=True,
        )
        dt_cancel = monotonic() - t1
        self.assertTrue(out_cancel.cancelled_early)
        self.assertEqual(out_cancel.trigger_infeasible_idx, 0)
        self.assertTrue(len(out_cancel.cancelled_indices) >= 1)
        self.assertLess(dt_cancel, 0.80)


class TestMediumBlockLeafUnshacklingAndCompleteness(unittest.TestCase):
    def test_medium_block_dynamic_heuristic_budget_and_multicore_completeness(self) -> None:
        """核验 12~40 台中型块解除 2.5s 硬截断、多核多起点摆块正常产出真图，且超时/摆块依然 0 假割。"""
        # 1) 12~40 台中型块在 20s~40s 预算下动态获得 10s~25.6s 正例搜索预算（彻底打破旧 2.5s 硬上限），且保底留足 CP-SAT 预算
        hb_20, cap_20 = compute_leaf_heuristic_budget(
            n_units=22, total_budget=25.0, area=504, body_area=336
        )
        self.assertGreater(hb_20, 12.0)
        self.assertLess(hb_20, 25.0 * 0.70)
        self.assertGreater(cap_20, 8.0)

        hb_32, cap_32 = compute_leaf_heuristic_budget(
            n_units=32, total_budget=30.0, area=720, body_area=480
        )
        self.assertGreater(hb_32, 15.0)
        self.assertGreater(cap_32, 12.0)

        # 极紧框 (area / body_area == 1.00 < 1.15) 仍直走精确 CP-SAT，零浪费启发式时间
        self.assertEqual(compute_leaf_heuristic_budget(15, 20.0, 135, 135), (0.0, 0.0))

        # 2) 多核 (workers=3 <= 4) 并发多随机种子跑真实 18 台松框：搜出真见证并过内存核验与模拟器
        q18 = make_problem("18", width=26, height=18, power_mode="self_contained")
        res18 = solve_leaf(q18, budget_s=6.0, max_witnesses=2, workers=3)
        self.assertEqual(res18.status, "FEASIBLE")
        self.assertFalse(res18.proven_infeasible)
        self.assertGreaterEqual(len(res18.witnesses), 1)
        for wit in res18.witnesses:
            self.assertTrue(verify_leaf_contract_in_memory(q18, wit)["通过"])
        sim_rep = run_simulator_check(
            res18.witnesses[0].manifest,
            zero_step=False,
            frame=q18["框"],
            allow_outer_poles=False,
        )
        self.assertTrue(sim_rep.passed, sim_rep.reasons)

        # 3) 完备性红线：多核 workers=3 下超时必为 UNKNOWN (proven_infeasible=False)
        q24_tight = make_problem("24", width=20, height=16, power_mode="relaxed_shared_pool")
        res_unk = solve_leaf(q24_tight, budget_s=0.03, max_witnesses=1, workers=3)
        if res_unk.status != "FEASIBLE":
            self.assertEqual(res_unk.status, "UNKNOWN")
            self.assertFalse(res_unk.proven_infeasible)

        # 4) 12 台带供电中型无解紧框（12 台 3x3 精炼炉放 12x9=108 框但 out_only 强制 12 条进带占格，总刚体+进带 120 > 108）：
        #    Stage 2a relaxed_ignore 快速探针严格证死并返回 power_mode="relaxed_ignore"，入永久割库并通过单核冷重解！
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
        res12_inf = solve_leaf(q12_infeas, budget_s=6.0, max_witnesses=1, workers=2)
        self.assertEqual(res12_inf.status, "INFEASIBLE")
        self.assertTrue(res12_inf.proven_infeasible)
        self.assertEqual(res12_inf.power_mode, "relaxed_ignore")

        lib = CutLibrary()
        rec_cut = lib.record_infeasible(
            q12_infeas,
            already_proven_relaxed=(res12_inf.power_mode == "relaxed_ignore"),
            prove_fn=prove_relaxation_infeasible,
            power_scope="relaxed_ignore",
            budget_s=4.0,
        )
        self.assertIsNotNone(rec_cut)
        self.assertTrue(cold_reverify_rule(rec_cut, prove_fn=prove_relaxation_infeasible, timeout_s=5.0))


class TestLockFreeCRDTHotSharingAndZeroFalseKill(unittest.TestCase):
    def test_shared_cuts_incremental_cursor_premise_validation_and_zero_cross_scope_kill(self) -> None:
        """核验 shared_cuts.jsonl 字节游标增量热导入、残行与 rsync 原子替换兼容、伪割/残缺前提强拦截及异策略混跑 0 误杀。"""
        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            tdir = Path(td)
            hub_dir = tdir / "hub"
            shard0_dir = tdir / "shard0"
            shard1_dir = tdir / "shard1"

            # Shard 0 运行于窄策略 (SELF_CONTAINED + out_only + 禁桥)，证出 [10,10,3,3] 1 台炉无解割并自动推入 hub
            lib_s0 = CutLibrary.from_run_dir(
                shard0_dir, resume=False, shared_hub_dir=hub_dir, shard_id=0
            )
            lib_s1 = CutLibrary.from_run_dir(
                shard1_dir, resume=False, shared_hub_dir=hub_dir, shard_id=1
            )
            lib_s1.sync_interval_s = 0.0

            pins_3x3 = [
                {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 12], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [10, 12], "格": None},
            ]
            q_narrow_s0 = _make_subblock(
                [10, 10, 3, 3],
                {"炼蓝铁块": 1},
                pins=pins_3x3,
                power_mode="self_contained",
                direct_mode="out_only",
                allow_boundary_bridge=False,
            )
            cut_s0 = lib_s0.record_infeasible(
                q_narrow_s0,
                already_proven_relaxed=False,
                prove_fn=prove_relaxation_infeasible,
                power_scope="self_contained",
                budget_s=3.0,
            )
            self.assertIsNotNone(cut_s0)
            shared_cuts_file = hub_dir / "shared_cuts.jsonl"
            self.assertTrue(shared_cuts_file.is_file())

            # Shard 1 增量热读取：立即获知该自供电/out_only 永久割
            st_imp = lib_s1.import_external_cuts(force=True)
            self.assertEqual(st_imp["imported"], 1)
            self.assertEqual(st_imp["rejected"], 0)
            self.assertEqual(len(lib_s1.violated_by(q_narrow_s0)), 1)

            # 关键异策略零误杀校验：Shard 1 在宽策略 (relaxed_shared_pool + direct_mode="both") 下查同一 3x3 块必须 0 误杀！
            q_wide_s1 = _make_subblock(
                [10, 10, 3, 3],
                {"炼蓝铁块": 1},
                pins=pins_3x3,
                power_mode="relaxed_shared_pool",
                direct_mode="both",
                allow_boundary_bridge=True,
            )
            self.assertEqual(lib_s1.violated_by(q_wide_s1), [])

            # 注入 6 类恶意/残缺外部记录（摆块引擎、UNKNOWN 超时、篡改摘要、缺 direct_mode、缺 power_scope、static_only=False）
            valid_rule = copy.deepcopy({k: v for k, v in cut_s0.items() if k != "id"})
            bad_records = [
                # 1. 摆块启发式假割
                {
                    "id": canonical_digest(valid_rule),
                    "kind": "exact_relaxed",
                    "rule": valid_rule,
                    "evidence": {"engine": "摆块", "status": "INFEASIBLE"},
                },
                # 2. UNKNOWN 超时假割
                {
                    "id": canonical_digest(valid_rule),
                    "kind": "exact_relaxed",
                    "rule": valid_rule,
                    "evidence": {"engine": "CP-SAT", "status": "UNKNOWN"},
                },
                # 3. 摘要被篡改（企图把 direct_mode 偷改成 both）
                {
                    "id": canonical_digest(valid_rule),
                    "kind": "exact_relaxed",
                    "rule": dict(valid_rule, direct_mode="both"),
                    "evidence": {"engine": "CP-SAT", "status": "INFEASIBLE"},
                },
                # 4. 漏掉 direct_mode 前提字段（企图触发默认 both 越权杀宽策略）
                (lambda r_no_dm: {
                    "id": canonical_digest(r_no_dm),
                    "kind": "exact_relaxed",
                    "rule": r_no_dm,
                    "evidence": {"engine": "CP-SAT", "status": "INFEASIBLE"},
                })({k: v for k, v in valid_rule.items() if k != "direct_mode"}),
                # 5. 漏掉 power_scope 前提字段
                (lambda r_no_ps: {
                    "id": canonical_digest(r_no_ps),
                    "kind": "exact_relaxed",
                    "rule": r_no_ps,
                    "evidence": {"engine": "CP-SAT", "status": "INFEASIBLE"},
                })({k: v for k, v in valid_rule.items() if k != "power_scope"}),
                # 6. static_only=False 动态判据
                (lambda r_dyn: {
                    "id": canonical_digest(r_dyn),
                    "kind": "exact_relaxed",
                    "rule": r_dyn,
                    "evidence": {"engine": "CP-SAT", "status": "INFEASIBLE"},
                })(dict(valid_rule, static_only=False)),
            ]
            for br in bad_records:
                with self.assertRaises(ValueError):
                    validate_external_cut_record(br)
                append_jsonl_durable(shared_cuts_file, br)

            st_bad = lib_s1.import_external_cuts(force=True)
            self.assertEqual(st_bad["imported"], 0)
            self.assertEqual(st_bad["rejected"], len(bad_records))
            self.assertEqual(lib_s1.violated_by(q_wide_s1), [])

            # 测试并发半截写入（末尾无 '\n'）+ 补齐换行 + rsync 原子替换 inode
            l1_rule = {
                "kind": "L1",
                "static_only": True,
                "w": None,
                "h": 2,
                "fixture": {"walls": [], "core": None, "reserves": []},
                "shapes": [1, 0, 0],
            }
            l1_rec = {
                "id": canonical_digest(l1_rule),
                "kind": "L1",
                "rule": l1_rule,
                "evidence": {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "L1"},
                "source": {"engine": "CP-SAT", "shard_id": 2},
            }
            raw_line = json.dumps(l1_rec, ensure_ascii=False, sort_keys=True).encode("utf-8")
            with open(shared_cuts_file, "ab") as fh:
                fh.write(raw_line[:25])
                fh.flush()
            # 半截未落 '\n' 时游标绝不消费残行
            self.assertEqual(lib_s1.import_external_cuts(force=True)["imported"], 0)
            with open(shared_cuts_file, "ab") as fh:
                fh.write(raw_line[25:] + b"\n")
                fh.flush()
            # 写完 '\n' 后增量精确读入该条 L1 宽割
            self.assertEqual(lib_s1.import_external_cuts(force=True)["imported"], 1)
            self.assertTrue(len(lib_s1.violated_by(_make_subblock([5, 5, 10, 2], {"炼蓝铁块": 1}))) >= 1)

            # 模拟 rsync 原子重命名替换整个 shared_cuts.jsonl（产生新 inode）
            existing_bytes = shared_cuts_file.read_bytes()
            l1_rule_2 = {
                "kind": "L1",
                "static_only": True,
                "w": 3,
                "h": 4,
                "fixture": {"walls": [], "core": None, "reserves": []},
                "shapes": [0, 1, 0],
            }
            l1_rec_2 = {
                "id": canonical_digest(l1_rule_2),
                "kind": "L1",
                "rule": l1_rule_2,
                "evidence": {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "L1"},
                "source": {"engine": "CP-SAT", "shard_id": 3},
            }
            new_line = (json.dumps(l1_rec_2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
            atomic_write_bytes(shared_cuts_file, existing_bytes + new_line)
            st_rsync = lib_s1.import_external_cuts(force=True)
            self.assertEqual(st_rsync["imported"], 1)
            self.assertGreaterEqual(st_rsync["duplicates"], 2)

            lib_s0.close()
            lib_s1.close()

    def test_witness_hub_cross_machine_translation_reuse_and_speedup(self) -> None:
        """核验 WitnessHub 跨分片平移复用：在 [10,10,8,6] 验通的双机子块平移至 [34,42,8,6] 直接 O(1) 命中并过 endfield-sim！"""
        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            tdir = Path(td)
            hub_dir = tdir / "hub"
            s0_dir = tdir / "s0"
            s1_dir = tdir / "s1"

            hub_s0 = WitnessHub.from_dirs(s0_dir, hub_dir, resume=False, shard_id=0)
            hub_s1 = WitnessHub.from_dirs(s1_dir, hub_dir, resume=False, shard_id=1)

            q_orig = _make_subblock(
                [10, 10, 8, 6],
                {"炼蓝铁块": 1, "碎蓝铁块": 1},
                pins=[
                    {"id": 1, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 15], "格": None},
                    {"id": 2, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [10, 15], "格": None},
                ],
                power_mode="self_contained",
            )
            leaf_res = solve_leaf(q_orig, budget_s=8.0, max_witnesses=2, workers=2)
            self.assertEqual(leaf_res.status, "FEASIBLE")
            wid = hub_s0.publish_witness(q_orig, leaf_res.witnesses[0])
            self.assertIsNotNone(wid)
            self.assertTrue((hub_dir / "shared_witnesses.jsonl").is_file())

            # Shard 1 遇到平移到 [34, 42, 8, 6] 且过界带 id 与顺序完全不同的同规格子块：直接 O(1) 平移命中！
            q_shifted = _make_subblock(
                [34, 42, 8, 6],
                {"炼蓝铁块": 1, "碎蓝铁块": 1},
                pins=[
                    {"id": 902, "边": "右", "向": "出", "货": "蓝铁粉末", "速": 20, "段": [42, 47], "格": None},
                    {"id": 901, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [42, 47], "格": None},
                ],
                power_mode="relaxed_shared_pool",
            )
            t_hit = monotonic()
            reused = hub_s1.lookup_witnesses(q_shifted, max_witnesses=1, force_sync=True)
            dt_hit = monotonic() - t_hit
            self.assertEqual(len(reused), 1)
            self.assertLess(dt_hit, 0.15)
            self.assertEqual(reused[0].engine, "witness_hub")
            self.assertEqual([p["id"] for p in reused[0].pins], [902, 901])
            self.assertTrue(verify_leaf_contract_in_memory(q_shifted, reused[0])["通过"])
            sim_rep = run_simulator_check(
                reused[0].manifest,
                zero_step=False,
                frame=q_shifted["框"],
                allow_outer_poles=True,
            )
            self.assertTrue(sim_rep.passed, sim_rep.reasons)

            # 若目标位置含冲突空地覆盖了已占用机器格，平移校验必须安全拒绝（0 非法复用）
            any_occ = next(iter(reused[0].occupied_cells))
            q_blocked = copy.deepcopy(q_shifted)
            q_blocked["空地"] = [[any_occ[0], any_occ[1], 1, 1]]
            self.assertEqual(hub_s1.lookup_witnesses(q_blocked, max_witnesses=1), [])

            # 端到端测试：Shard 1 调 solve_contract 解 q_shifted，即使传入必然报 UNKNOWN 的假 leaf 求解器，
            # 也能直接靠 shared_witnesses.jsonl 热命中 0 秒合拢并通过 endfield-sim！
            res_fast = solve_contract(
                q_shifted,
                config=SolverConfig(
                    shared_hub_dir=hub_dir,
                    shard_id=1,
                    num_shards=2,
                    workers=2,
                ),
                budget_s=4.0,
                solve_leaf_fn=lambda *a, **kw: LeafResult(status="UNKNOWN"),
            )
            self.assertEqual(res_fast.status, "FEASIBLE")
            self.assertTrue(res_fast.certified)
            self.assertGreaterEqual(res_fast.stats.get("witness_hub_hits", 0), 1)

    def test_global_best_hot_sync_strict_lexicographic_pruning(self) -> None:
        """核验 global_best.json 热同步：严格要求 certified==True，且按《分层求解思考》§1.4 严格字典序剪枝。"""
        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            hub_dir = Path(td) / "hub"
            sync_a = GlobalBestSync(hub_dir, shard_id=0)
            sync_b = GlobalBestSync(hub_dir, shard_id=1)

            # 1) 未经动态权威认证 (certified=False) 严禁写入 global_best.json
            self.assertFalse(
                sync_a.publish_global_best((256, 16), [50, 0, 16, 16], certified=False)
            )
            self.assertEqual(sync_b.read_global_best_L(force=True), (0, 0))

            # 2) Shard 0 发布已认证 L = (196, 10)（如 19.6 -> 28x7=196, short=7）：
            self.assertTrue(
                sync_a.publish_global_best((196, 7), [42, 0, 28, 7], certified=True)
            )
            self.assertEqual(sync_b.read_global_best_L(force=True), (196, 7))

            # §1.4 严格字典序核验：同面积 14x14 (196, 14) 因短边 14 > 7 绝不可被误剪！而 28x7 (196, 7) 与 12x16 (192, 12) 必被剪枝！
            pruned_14x14, _ = sync_b.should_prune_rect([56, 0, 14, 14])
            self.assertFalse(pruned_14x14)
            pruned_28x7, _ = sync_b.should_prune_rect([42, 0, 28, 7])
            self.assertTrue(pruned_28x7)
            pruned_12x16, _ = sync_b.should_prune_rect([58, 0, 12, 16])
            self.assertTrue(pruned_12x16)

            # 3) optimize_219_empty_rect 热读取 global_best.json 自动跳过低上限候选空矩形
            cfg = SolverConfig(
                shared_hub_dir=hub_dir,
                verify_full_dynamic=False,
                root_decide_facilities=False,
                facility_policy=FacilityPolicy(
                    storage_policy=StoragePolicy.CORE_DIRECT_0,
                    wall_policy=WallPolicy.FIXED_SPEC,
                ),
            )
            best_L, _, trace = optimize_219_empty_rect(
                candidate_rects=[[56, 0, 14, 14], [42, 0, 28, 7], [60, 0, 10, 10]],
                config=cfg,
                per_candidate_budget_s=0.25,
                solve_leaf_fn=lambda *a, **kw: LeafResult(status="UNKNOWN"),
                prove_relaxed_fn=lambda *a, **kw: False,
            )
            self.assertEqual(best_L, (196, 7))
            # 第 1 个 14x14 (196,14) > (196,7) 不剪枝实际执行；后两个 (196,7) 与 (100,10) 直接被热同步 L 剪枝！
            self.assertNotEqual(trace[0].get("action"), "pruned_by_L")
            self.assertEqual(trace[1].get("action"), "pruned_by_L")
            self.assertEqual(trace[2].get("action"), "pruned_by_L")


class TestDeterministicMultiMachineShardingPortfolioAndCLI(unittest.TestCase):
    def test_four_shards_219_zero_overlap_and_atomic_work_leases(self) -> None:
        """核验 4 台大内存实例 (--num-shards 4 --shard-id 0..3) 跑 219 台时根切分工作单元 100% 互不重叠，租约簿原子互斥。"""
        q219 = make_problem("219", empty_rect=[60, 60, 6, 6])
        fp = FacilityPolicy(
            storage_policy=StoragePolicy.FREE_0_TO_6,
            wall_policy=WallPolicy.FREE_47_GAP_FREE_ORE,
            allow_product_merge=True,
            half_leaf_three_way=True,
        )
        per_shard_units = [
            plan_root_work_units(
                q219,
                candidate_empty_rects=[[56, 0, 14, 14], [60, 60, 6, 6]],
                facility_policy=fp,
                num_shards=4,
                shard_id=sid,
                max_units_per_rect=16,
            )
            for sid in range(4)
        ]
        seen_ids: set[str] = set()
        seen_tuples: set[tuple] = set()
        for sid, units in enumerate(per_shard_units):
            self.assertGreaterEqual(len(units), 8)
            for u in units:
                self.assertEqual(u.ordinal % 4, sid)
                self.assertNotIn(u.unit_id, seen_ids)
                seen_ids.add(u.unit_id)
                combo = (
                    u.empty_rect_candidate,
                    u.root_k,
                    u.storage_policy_hint,
                    u.allow_product_merge_hint,
                    u.wall_gap_hint,
                    u.seed_stride,
                )
                self.assertNotIn(combo, seen_tuples)
                seen_tuples.add(combo)

        # 非法 shard_id 必须抛 ValueError
        with self.assertRaises(ValueError):
            plan_root_work_units(q219, num_shards=4, shard_id=4)

        # WorkLeaseBook O_CREAT | O_EXCL 原子互斥与过期回收测试
        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            hub_dir = Path(td) / "lease_hub"
            book1 = WorkLeaseBook(hub_dir, ttl_s=60.0)
            book2 = WorkLeaseBook(hub_dir, ttl_s=60.0)
            # 换新 base_seed 必须生成完全互不重叠的 unit_id
            units_seed_a = plan_root_work_units(q219, num_shards=2, shard_id=0, max_units_per_rect=8, base_seed=317)
            units_seed_b = plan_root_work_units(q219, num_shards=2, shard_id=0, max_units_per_rect=8, base_seed=1326)
            self.assertTrue({u.unit_id for u in units_seed_a}.isdisjoint({u.unit_id for u in units_seed_b}))

            self.assertTrue(book1.try_acquire("unit_alpha", "shard0-lane0"))
            self.assertFalse(book2.try_acquire("unit_alpha", "shard0-lane1"))
            # UNKNOWN 超时不得永久锁死租约，释放后允许后续轮次结合新割重探
            book1.mark_completed("unit_alpha", "shard0-lane0", "UNKNOWN", proven_infeasible=False)
            self.assertTrue(book2.try_acquire("unit_alpha", "shard1-lane0"))
            # 严格证死 (proven_infeasible=True) 或 FEASIBLE 才永久标 completed
            book2.mark_completed("unit_alpha", "shard1-lane0", "INFEASIBLE", proven_infeasible=True)
            self.assertFalse(book1.try_acquire("unit_alpha", "shard0-lane0"))

    def test_two_lane_portfolio_and_cli_sharded_shared_hub_end_to_end(self) -> None:
        """在 <=4 核预算下实测 2 路 Portfolio 真多进程合拢（2*2*1=4 核）与 CLI 新增全部参数端到端运行！"""
        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            tdir = Path(td)
            hub_dir = tdir / "e2e_hub"
            run0 = tdir / "run_s0"
            run1 = tdir / "run_s1"

            # 1) 18 台标准题 (26x18, root_k=2)：开启 2 路 Portfolio (lanes=2, subblock_pool=2, leaf_threads=1 -> 2*2*1 = 4 <= 4 核)
            q18 = make_problem("18", width=26, height=18)
            cfg_port = SolverConfig(
                total_workers=4,
                mem_gib=6.0,
                portfolio_lanes=2,
                subblock_pool_workers=2,
                threads_per_leaf=1,
                max_recursion_depth=2,
                shared_hub_dir=hub_dir,
                run_dir=run0,
            )
            res_port = solve_contract(q18, config=cfg_port, budget_s=22.0, root_k=2)
            self.assertEqual(res_port.status, "FEASIBLE", res_port.history)
            self.assertTrue(res_port.certified)
            self.assertEqual(res_port.stats["hardware"]["portfolio_lanes"], 2)
            self.assertGreaterEqual(len(res_port.stats["portfolio_pids"]), 1)
            self.assertTrue((hub_dir / "shared_witnesses.jsonl").is_file())

            # 2) Shard 1 通过 ./求解器/分块法/重写/运行 子进程实测新增 CLI 参数
            #    (--total-workers, --mem-gib, --shard-id, --num-shards, --shared-hub-dir)，并实时复用 hub 内的子块见证！
            repo_root = Path(__file__).resolve().parents[4]
            wrapper = repo_root / "求解器" / "分块法" / "重写" / "运行"
            c_file = tdir / "cli_q18.json"
            c_file.write_text(json.dumps(q18, ensure_ascii=False), encoding="utf-8")

            proc = subprocess.run(
                [
                    str(wrapper),
                    "--contract",
                    str(c_file),
                    "--run-dir",
                    str(run1),
                    "--shared-hub-dir",
                    str(hub_dir),
                    "--root-k",
                    "2",
                    "--total-workers",
                    "3",
                    "--mem-gib",
                    "5.0",
                    "--shard-id",
                    "1",
                    "--num-shards",
                    "2",
                    "--budget",
                    "20",
                    "--json",
                ],
                capture_output=True,
                text=True,
                timeout=45.0,
                check=False,
                env=dict(os.environ, MEM="6G", PYTHONDONTWRITEBYTECODE="1"),
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"CLI failed rc={proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            out_doc = json.loads(proc.stdout)
            self.assertNotIn("[solver", proc.stdout)
            self.assertIn("[solver", proc.stderr)
            self.assertIn("unit-start", proc.stderr)
            self.assertIn("contract-done", proc.stderr)
            self.assertEqual(out_doc["status"], "FEASIBLE")
            self.assertTrue(out_doc["certified"])
            self.assertEqual(out_doc["shard_id"], 1)
            self.assertEqual(out_doc["num_shards"], 2)
            self.assertEqual(out_doc["hardware"]["total_cores"], 3)

    def test_multi_round_resume_with_new_seed_reexplores_unknown_units_and_candidates(self) -> None:
        """回归核验 #68：单轮 UNKNOWN 超时后换新 --seed 并带 --resume 与同一 shared_hub_dir 续跑绝不 0.01s 空转跳过。"""
        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            tdir = Path(td)
            hub_dir = tdir / "multi_round_hub"
            run_contract = tdir / "run_sharded_contract"
            run_opt219 = tdir / "run_opt219"

            # (A) 分片根层工作单元 + WorkLeaseBook 跨轮续跑：第 1 轮 UNKNOWN 退出不得在 leases/ 留下 completed 死锁
            q18 = make_problem("18", width=26, height=18)
            round_calls: list[int] = []

            def _stub_unknown_leaf(q_sub: dict, *a, **kw) -> LeafResult:
                round_calls.append(sum(int(v) for v in q_sub.get("规格", {}).values()))
                return LeafResult(status="UNKNOWN", proven_infeasible=False)

            res_r1 = solve_contract(
                q18,
                config=SolverConfig(
                    run_dir=run_contract,
                    shared_hub_dir=hub_dir,
                    shard_id=0,
                    num_shards=2,
                    seed=317,
                    resume=False,
                    max_recursion_depth=0,
                    workers=2,
                ),
                budget_s=0.35,
                root_k=2,
                solve_leaf_fn=_stub_unknown_leaf,
                prove_relaxed_fn=lambda *a, **kw: False,
            )
            self.assertEqual(res_r1.status, "UNKNOWN")
            self.assertGreaterEqual(len(round_calls), 1)
            leases_dir = hub_dir / "leases"
            if leases_dir.is_dir():
                self.assertEqual(list(leases_dir.glob("*.json")), [])

            # 第 2 轮换新 seed=1326 + resume=True + 同一 hub_dir：必须真实重探而非空转跳过
            round_calls.clear()
            res_r2 = solve_contract(
                q18,
                config=SolverConfig(
                    run_dir=run_contract,
                    shared_hub_dir=hub_dir,
                    shard_id=0,
                    num_shards=2,
                    seed=1326,
                    resume=True,
                    max_recursion_depth=0,
                    workers=2,
                ),
                budget_s=0.35,
                root_k=2,
                solve_leaf_fn=_stub_unknown_leaf,
                prove_relaxed_fn=lambda *a, **kw: False,
            )
            self.assertEqual(res_r2.status, "UNKNOWN")
            self.assertGreaterEqual(len(round_calls), 1)

            # (B) optimize_219_empty_rect 多候选框跨轮续跑：同 seed 崩溃恢复跳过，换新 seed 复用割库真实重解！
            opt_calls: list[list[int]] = []

            def _stub_219_leaf(q_sub: dict, *a, **kw) -> LeafResult:
                opt_calls.append(list(q_sub["框"]))
                return LeafResult(status="UNKNOWN", proven_infeasible=False)

            cands = [[64, 0, 6, 6], [62, 0, 8, 8]]
            base_fp = FacilityPolicy(
                storage_policy=StoragePolicy.CORE_DIRECT_0,
                wall_policy=WallPolicy.FIXED_SPEC,
            )

            # 第 1 轮 (seed=317) -> 两个候选均 UNKNOWN，落盘一条永久割验证跨轮保留
            lib_r1 = CutLibrary.from_run_dir(run_opt219, resume=False, shared_hub_dir=hub_dir, shard_id=0)
            q_dead = _make_subblock([0, 0, 8, 2], {"炼蓝铁块": 1})
            st_cut, _ = lib_r1.l1_screen(q_dead)
            self.assertEqual(st_cut, "INFEASIBLE")
            cuts_r1 = len(lib_r1)
            lib_r1.close()

            _, _, trace_r1 = optimize_219_empty_rect(
                candidate_rects=cands,
                config=SolverConfig(
                    run_dir=run_opt219,
                    shared_hub_dir=hub_dir,
                    resume=True,
                    seed=317,
                    max_recursion_depth=0,
                    verify_full_dynamic=False,
                    root_decide_facilities=False,
                    facility_policy=base_fp,
                ),
                per_candidate_budget_s=0.25,
                solve_leaf_fn=_stub_219_leaf,
                prove_relaxed_fn=lambda *a, **kw: False,
            )
            self.assertEqual(len(opt_calls), 2)
            self.assertTrue(all(t.get("action") != "resumed_skip" for t in trace_r1))

            # 同 seed=317 + 同预算 0.25s 崩溃恢复：保持 resumed_skip 兼容
            opt_calls.clear()
            _, _, trace_same_seed = optimize_219_empty_rect(
                candidate_rects=cands,
                config=SolverConfig(
                    run_dir=run_opt219,
                    shared_hub_dir=hub_dir,
                    resume=True,
                    seed=317,
                    max_recursion_depth=0,
                    verify_full_dynamic=False,
                    root_decide_facilities=False,
                    facility_policy=base_fp,
                ),
                per_candidate_budget_s=0.25,
                solve_leaf_fn=_stub_219_leaf,
                prove_relaxed_fn=lambda *a, **kw: False,
            )
            self.assertEqual(len(opt_calls), 0)
            self.assertEqual([t.get("action") for t in trace_same_seed], ["resumed_skip", "resumed_skip"])

            # 换新 seed=1326 + 同预算 0.25s + resume=True（对应 colab_fleet auto_relaunch_on_unknown）：
            # 两个 UNKNOWN 候选框均不得被跳过，必须携带已落盘永久割真实重探！
            opt_calls.clear()
            lib_r2 = CutLibrary.from_run_dir(run_opt219, resume=True, shared_hub_dir=hub_dir, shard_id=0)
            self.assertGreaterEqual(len(lib_r2), cuts_r1)
            _, _, trace_new_seed = optimize_219_empty_rect(
                candidate_rects=cands,
                config=SolverConfig(
                    run_dir=run_opt219,
                    shared_hub_dir=hub_dir,
                    resume=True,
                    seed=1326,
                    max_recursion_depth=0,
                    verify_full_dynamic=False,
                    root_decide_facilities=False,
                    facility_policy=base_fp,
                ),
                cut_library=lib_r2,
                per_candidate_budget_s=0.25,
                solve_leaf_fn=_stub_219_leaf,
                prove_relaxed_fn=lambda *a, **kw: False,
            )
            lib_r2.close()
            self.assertEqual(len(opt_calls), 2)
            self.assertTrue(all(t.get("action") != "resumed_skip" for t in trace_new_seed))

    def test_heavy_stage_a_cap_parallel_unknown_recursion_and_parent_cut_reload(self) -> None:
        """回归核验 #84 A/B/C：大区 Stage-A 快探预算封顶、CHILD_UNKNOWN 多进程零超卖并行递归+证死早停、以及子进程新割增量回传父进程。"""
        # 1) 问题 A：可继续细分的大区 (>16 台) 直解预算严格封顶（把 95%+ 预算留给 depth+1 切分），不可细分原子叶拿满预算
        self.assertLessEqual(_direct_leaf_budget(35, 700.0, can_subdivide=True), 4.0)
        self.assertLessEqual(_direct_leaf_budget(22, 500.0, can_subdivide=True), 6.0)
        self.assertAlmostEqual(_direct_leaf_budget(8, 50.0, can_subdivide=False), 50.0)
        self.assertAlmostEqual(_direct_leaf_budget(4, 50.0, can_subdivide=True), 50.0)

        observed_heavy_budgets: list[tuple[int, float]] = []

        def _budget_recorder_leaf(
            q_sub: dict, budget_s: float, max_witnesses: int = 1, workers: int = 1
        ) -> LeafResult:
            nu = sum(int(v) for v in (q_sub.get("规格") or {}).values())
            observed_heavy_budgets.append((nu, float(budget_s)))
            return LeafResult(status="UNKNOWN", proven_infeasible=False)

        q44 = make_problem("44", width=34, height=36)
        solve_contract(
            q44,
            config=SolverConfig(
                workers=2,
                max_recursion_depth=2,
                max_plans_per_stage=1,
            ),
            budget_s=80.0,
            root_k=2,
            solve_leaf_fn=_budget_recorder_leaf,
            prove_relaxed_fn=lambda *a, **kw: False,
        )
        heavy_calls = [b for nu, b in observed_heavy_budgets if nu >= 17]
        self.assertGreaterEqual(len(heavy_calls), 2)
        for hb in heavy_calls:
            self.assertLessEqual(hb, 6.05)

        # 2) 问题 B：CHILD_UNKNOWN 大区跨 hw_lane 真多进程并行递归（总核 <= cores_per_lane 零超卖、任一证死早停、子进程新割回传父进程内存+磁盘）
        tmp_root = safe_tmpdir()
        with TemporaryDirectory(dir=str(tmp_root)) as td:
            tdir = Path(td)
            run_dir = tdir / "rec_run"
            hub_dir = tdir / "rec_hub"

            # 构造 3 个大区：块 0 在 depth=1 L1 刚体快筛即被 CP-SAT 严格证死产永久割 (6 台 3x3 塞进 6x6=36 < 54 格)；
            # 块 1、块 2 为慢速可分子块 (各睡 2.4s)。4 核 lane 分配 slot_cores=[2,1,1] (和=4 <= 4)，1 波并行开跑！
            b_dead = _make_subblock([0, 0, 6, 6], {"炼蓝铁块": 6})
            b_slow1 = _make_subblock([10, 0, 18, 18], {"炼蓝铁块": 4, "碎蓝铁块": 4})
            b_slow2 = _make_subblock([30, 0, 18, 18], {"炼蓝铁块": 4, "碎蓝铁块": 4})
            blocks = [b_dead, b_slow1, b_slow2]

            hw4 = HardwareProfile(
                total_cores=4,
                mem_gib=6.0,
                portfolio_lanes=1,
                subblock_pool_workers=4,
                threads_per_leaf=1,
            )
            cfg_rec = SolverConfig(
                total_workers=4,
                mem_gib=6.0,
                run_dir=run_dir,
                shared_hub_dir=hub_dir,
                max_recursion_depth=2,
                log_progress=True,
            )
            parent_lib = CutLibrary.from_run_dir(
                run_dir, resume=False, shared_hub_dir=hub_dir, shard_id=0
            )
            parent_hub = WitnessHub.from_dirs(
                run_dir=run_dir, shared_hub_dir=hub_dir, resume=False, shard_id=0
            )
            self.assertEqual(len(parent_lib), 0)

            t0 = monotonic()
            rec_outs, rec_meta = _execute_parallel_unknown_children(
                [0, 1],
                blocks,
                config=cfg_rec,
                hw_lane=hw4,
                cut_library=parent_lib,
                witness_hub=parent_hub,
                global_best_sync=None,
                stage_budget_s=6.0,
                deadline=t0 + 8.0,
                depth_next=1,
                solve_leaf_fn=_mp_slow_leaf_for_rec_cancel,
                prove_relaxed_fn=_mp_false_relax_probe,
                history=[],
            )
            dt = monotonic() - t0
            parent_lib.close()

            self.assertTrue(rec_meta["used_multiprocess"])
            self.assertEqual(rec_meta["waves"], 1)
            self.assertEqual(sum(rec_meta["slot_cores"]), 4)
            self.assertLessEqual(rec_meta["peak_concurrent_cores"], 4)
            self.assertTrue(rec_meta["cancelled_early"])
            self.assertLess(dt, 1.2, f"证死早停未及时取消慢速兄弟大区: dt={dt:.3f}s")
            self.assertTrue(rec_outs[0].proven_infeasible)

            # fork 子进程在 depth=1 新证出的永久割必须已增量重载进父进程 parent_lib 内存且落盘至 cuts.jsonl / shared_cuts.jsonl！
            self.assertGreaterEqual(len(parent_lib), 1)
            self.assertGreaterEqual(len(parent_lib.violated_by(b_dead)), 1)
            self.assertTrue((run_dir / "cuts.jsonl").is_file())
            self.assertTrue((hub_dir / "shared_cuts.jsonl").is_file())
            for rule in parent_lib.rules.values():
                self.assertTrue(cold_reverify_rule(rule))

            # 纯内存 CutLibrary()（无 run_dir / 无 shared_hub_dir）同样通过批次临时 JSONL 回传子进程新割
            mem_lib = CutLibrary()
            _, mem_meta = _execute_parallel_unknown_children(
                [0, 1],
                [b_dead, b_slow1],
                config=SolverConfig(total_workers=4, mem_gib=4.0, max_recursion_depth=2),
                hw_lane=HardwareProfile(4, 4.0, 1, 4, 1),
                cut_library=mem_lib,
                witness_hub=None,
                global_best_sync=None,
                stage_budget_s=4.0,
                deadline=monotonic() + 5.0,
                depth_next=1,
                solve_leaf_fn=_mp_slow_leaf_for_rec_cancel,
                prove_relaxed_fn=_mp_false_relax_probe,
                history=[],
            )
            self.assertTrue(mem_meta["used_multiprocess"])
            self.assertGreaterEqual(len(mem_lib), 1)
            self.assertGreaterEqual(len(mem_lib.violated_by(b_dead)), 1)

    def test_owned_files_source_hygiene_and_zero_bytecode_gate(self) -> None:
        """AST + 正则脱敏门禁：确保本模块负责的 5 份文件 0 违禁词、0 历史耦合、0 临时/主目录/用户名泄露、0 字节码残留。"""
        import ast
        import re

        rewrite_dir = Path(__file__).resolve().parents[1]
        solver_dir = rewrite_dir.parent
        owned_files = [
            rewrite_dir / "parallel.py",
            rewrite_dir / "cuts.py",
            rewrite_dir / "leaf.py",
            rewrite_dir / "solver.py",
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

        for sub in (rewrite_dir, solver_dir / "精确块", solver_dir / "下层", solver_dir / "先摆后连"):
            if sub.is_dir():
                for p in sub.rglob("*"):
                    self.assertNotEqual(p.name, "__pycache__")
                    self.assertNotIn(p.suffix, {".pyc", ".pyo"})


if __name__ == "__main__":
    unittest.main()
