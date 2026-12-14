"""单机多核（8~48 核 / 50~176 GiB）三级自适应并发调度、真多进程子块池与跨机无锁 CRDT 热共享通道。

核心能力：
1. `HardwareProfile.detect()`：自动探测真实可用 CPU 核数（尊重 `sched_getaffinity` 与 cgroup CPU 配额）
   及可用内存 GiB（尊重 `/proc/meminfo`、cgroup 内存上限与 `MEM` 环境变量），按核数与内存自动规划：
   `portfolio_lanes * subblock_pool_workers * threads_per_leaf <= total_cores`（100% 零 CPU 超卖）；
2. `execute_subblock_batch()`：同层子块真多进程并行池，消除 `waves = ceil(m / 3)` 波次预算稀释；
   任一子块被严格证死（`proven_infeasible=True`）时立即向同层其余在途重块进程组发取消信号毫秒级止损；
3. `WitnessHub`（`shared_witnesses.jsonl`）：已验通原子叶与复合子树 `LeafWitness` 的平移不变规格签名落盘、
   按字节游标无锁增量热加载及 `O(1)` 平移 + `verify_leaf_contract_in_memory` 权威校验复用；
4. `GlobalBestSync`（`global_best.json`）：跨进程/跨机器已认证最优下界 `L = (area, short_side)` 热同步；
5. `plan_root_work_units()` + `WorkLeaseBook`：确定性多机分片（`--shard-id` / `--num-shards`）与无锁租约，
   确保多台大内存实例探索互不重叠的根切分组合，同时 100% 实时共享永久割与子块正例见证。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
import copy
import ctypes
from dataclasses import dataclass, field
import errno
import json
import multiprocessing
from multiprocessing.connection import Connection, wait as wait_connections
import os
from pathlib import Path
import re
import signal
import sys
import threading
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time
from typing import Any

from .accept import (
    can_prune_by_bound,
    is_strictly_better_score,
    safe_tmpdir,
)
from .cuts import (
    DIRECT_RANK,
    append_jsonl_durable,
    atomic_write_json,
    canonical_digest,
    extract_face,
    extract_local_core,
    extract_local_walls,
    normalize_boxes,
    read_jsonl_incremental,
)
from .leaf import (
    LeafWitness,
    _rect_cells_set,
    _unit_footprint_and_ports,
    solve_leaf as _default_solve_leaf,
    verify_leaf_contract_in_memory,
)
from .seam import min_cost_bipartite_assign
from .spec import (
    FacilityPolicy,
    SIDES,
    StoragePolicy,
    WallPolicy,
    boundary_cell,
    normalize_contract,
    step_cell,
)


def _read_text_if_exists(path: Path) -> str | None:
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None
    return None


def _self_cgroup_v2_dir() -> Path | None:
    cg_root = Path("/sys/fs/cgroup")
    proc_cg = _read_text_if_exists(Path("/proc/self/cgroup"))
    if not proc_cg or not cg_root.is_dir():
        return None
    for line in proc_cg.splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3 and parts[0] == "0":
            rel = parts[2].lstrip("/")
            cand = (cg_root / rel) if rel else cg_root
            if cand.is_dir():
                return cand
    return None


def detect_available_cores() -> int:
    """探测当前进程真实可用逻辑核数（同时尊重 `os.sched_getaffinity` 与 cgroup v1/v2 CPU 配额）。"""
    affinity_cores = os.cpu_count() or 1
    if hasattr(os, "sched_getaffinity"):
        try:
            aff = os.sched_getaffinity(0)
            if aff:
                affinity_cores = len(aff)
        except OSError:
            pass

    quota_cores: int | None = None
    cg_dirs: list[Path] = []
    self_cg = _self_cgroup_v2_dir()
    if self_cg is not None:
        cur = self_cg
        cg_root = Path("/sys/fs/cgroup").resolve()
        while True:
            cg_dirs.append(cur)
            if cur.resolve() == cg_root or cur.parent == cur:
                break
            cur = cur.parent
    else:
        cg_dirs.append(Path("/sys/fs/cgroup"))

    for d in cg_dirs:
        cpu_max = _read_text_if_exists(d / "cpu.max")
        if cpu_max:
            toks = cpu_max.split()
            if len(toks) == 2 and toks[0] != "max":
                try:
                    q_val, p_val = int(toks[0]), int(toks[1])
                    if q_val > 0 and p_val > 0:
                        c_lim = max(1, (q_val + p_val - 1) // p_val)
                        quota_cores = c_lim if quota_cores is None else min(quota_cores, c_lim)
                except ValueError:
                    pass

    v1_q = _read_text_if_exists(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"))
    v1_p = _read_text_if_exists(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us"))
    if v1_q and v1_p:
        try:
            qv, pv = int(v1_q), int(v1_p)
            if qv > 0 and pv > 0:
                c_lim = max(1, (qv + pv - 1) // pv)
                quota_cores = c_lim if quota_cores is None else min(quota_cores, c_lim)
        except ValueError:
            pass

    eff = affinity_cores if quota_cores is None else min(affinity_cores, quota_cores)
    return max(1, int(eff))


def _parse_mem_env_gib(raw: str) -> float | None:
    s = raw.strip().upper()
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?)(?:I?B)?", s)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2)
    scale = {
        "": 1.0 / (1024.0 ** 3),
        "K": 1.0 / (1024.0 ** 2),
        "M": 1.0 / 1024.0,
        "G": 1.0,
        "T": 1024.0,
        "P": 1024.0 * 1024.0,
    }[unit]
    return val * scale


def detect_available_mem_gib() -> float:
    """探测当前进程真实可用内存 GiB（综合 `/proc/meminfo`、cgroup v1/v2 `memory.max` 与 `MEM` 环境变量）。"""
    candidates: list[float] = []

    env_mem = os.environ.get("MEM")
    if env_mem:
        parsed = _parse_mem_env_gib(env_mem)
        if parsed is not None and parsed > 0:
            candidates.append(parsed)

    meminfo = _read_text_if_exists(Path("/proc/meminfo"))
    if meminfo:
        avail_kb: int | None = None
        total_kb: int | None = None
        for line in meminfo.splitlines():
            if line.startswith("MemAvailable:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    avail_kb = int(parts[1])
            elif line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    total_kb = int(parts[1])
        chosen_kb = avail_kb if avail_kb is not None else total_kb
        if chosen_kb is not None and chosen_kb > 0:
            candidates.append(chosen_kb / (1024.0 * 1024.0))

    sentinel_bytes = 1 << 50
    self_cg = _self_cgroup_v2_dir()
    if self_cg is not None:
        cur = self_cg
        cg_root = Path("/sys/fs/cgroup").resolve()
        while True:
            m_max = _read_text_if_exists(cur / "memory.max")
            if m_max and m_max != "max" and m_max.isdigit():
                b_val = int(m_max)
                if 0 < b_val < sentinel_bytes:
                    candidates.append(b_val / (1024.0 ** 3))
            if cur.resolve() == cg_root or cur.parent == cur:
                break
            cur = cur.parent

    v1_mem = _read_text_if_exists(Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"))
    if v1_mem and v1_mem.isdigit():
        b_val = int(v1_mem)
        if 0 < b_val < sentinel_bytes:
            candidates.append(b_val / (1024.0 ** 3))

    if not candidates:
        return 4.0
    return round(max(0.5, min(candidates)), 3)


@dataclass(frozen=True)
class HardwareProfile:
    """单节点三级并发配核画像：严格满足 `portfolio_lanes * subblock_pool_workers * threads_per_leaf <= total_cores`。"""

    total_cores: int
    mem_gib: float
    portfolio_lanes: int
    subblock_pool_workers: int
    threads_per_leaf: int

    def __post_init__(self) -> None:
        if self.total_cores < 1:
            raise ValueError(f"total_cores 必须 >= 1，收到 {self.total_cores}")
        if (
            self.portfolio_lanes < 1
            or self.subblock_pool_workers < 1
            or self.threads_per_leaf < 1
        ):
            raise ValueError("三级并发度均必须 >= 1")
        used = self.portfolio_lanes * self.subblock_pool_workers * self.threads_per_leaf
        if used > self.total_cores:
            raise ValueError(
                f"CPU 超卖违规: {self.portfolio_lanes} * {self.subblock_pool_workers} * "
                f"{self.threads_per_leaf} = {used} > total_cores={self.total_cores}"
            )

    @property
    def cores_per_lane(self) -> int:
        return max(1, self.total_cores // self.portfolio_lanes)

    def plan_batch(self, num_tasks: int) -> tuple[int, int, int]:
        """对 `num_tasks` 个同层待解子块规划 `(并发进程数, 单子块线程数, 波次数)`，闲置槽位自动捐献线程且绝不超卖。"""
        n = max(1, int(num_tasks))
        par = max(1, min(self.subblock_pool_workers, n))
        lane_budget = self.cores_per_lane
        leaf_th = max(1, min(lane_budget // par, max(self.threads_per_leaf, lane_budget // par)))
        while self.portfolio_lanes * par * leaf_th > self.total_cores and leaf_th > 1:
            leaf_th -= 1
        waves = (n + par - 1) // par
        return par, leaf_th, waves

    @classmethod
    def detect(
        cls,
        total_workers: int | None = None,
        mem_gib: float | None = None,
        *,
        portfolio_lanes: int | None = None,
        subblock_pool_workers: int | None = None,
        threads_per_leaf: int | None = None,
        target_m: int = 8,
        enable_portfolio: bool = True,
    ) -> "HardwareProfile":
        """自动探测或按显式覆盖规划三级无超卖并发配比。

        典型机器规划结果：
        - 本机单测 `4 核 / 6 GiB`：`lanes=1, pool=4, leaf_threads=1`（`1*4*1 = 4 <= 4`）；
        - High-RAM CPU `8 核 / 50 GiB`：`lanes=1, pool=8, leaf_threads=1`（`m=8` 1 波全并行）；
        - `A100-hm` `12 核 / 167 GiB`：`lanes=2, pool=6, leaf_threads=1`（`2*6*1 = 12 <= 12`）；
        - `v6e1` `44 核 / 173 GiB`：`lanes=2, pool=11, leaf_threads=2`（`2*11*2 = 44 <= 44`）；
        - `G4 / H100` `48 核 / 176 GiB`：`lanes=3, pool=8, leaf_threads=2`（`3*8*2 = 48 <= 48`）。
        """
        cores = max(1, int(total_workers)) if total_workers is not None else detect_available_cores()
        mem = max(0.5, float(mem_gib)) if mem_gib is not None else detect_available_mem_gib()

        # 每个独立求解进程预留约 1.35 GiB 安全水位，防止小内存范围 OOM
        max_procs_by_mem = max(1, int(mem // 1.35))

        if portfolio_lanes is not None:
            lanes = max(1, min(int(portfolio_lanes), cores, max_procs_by_mem))
        elif not enable_portfolio or cores < 12 or mem < 24.0:
            lanes = 1
        elif cores >= 48 and mem >= 64.0:
            lanes = 3
        else:
            lanes = 2

        lane_cores = max(1, cores // lanes)
        lane_mem_procs = max(1, max_procs_by_mem // lanes)
        want_m = max(1, int(target_m))

        if subblock_pool_workers is not None:
            pool = max(1, min(int(subblock_pool_workers), lane_cores, lane_mem_procs))
        else:
            if threads_per_leaf is not None and int(threads_per_leaf) >= 1:
                max_pool_for_th = max(1, lane_cores // int(threads_per_leaf))
                pool = max(1, min(want_m, max_pool_for_th, lane_mem_procs))
            elif lane_cores >= 16:
                # 大核车道给每个子块保底 2 线程加速多核摆块/CP-SAT，同时覆盖 m=8..11 单波零稀释
                pool = max(1, min(lane_cores // 2, max(want_m, lane_cores // 2), lane_mem_procs))
            else:
                pool = max(1, min(lane_cores, want_m, lane_mem_procs))

        if threads_per_leaf is not None:
            th = max(1, min(int(threads_per_leaf), max(1, lane_cores // pool)))
        else:
            th = max(1, lane_cores // pool)

        return cls(
            total_cores=cores,
            mem_gib=round(mem, 3),
            portfolio_lanes=lanes,
            subblock_pool_workers=pool,
            threads_per_leaf=th,
        )


def is_multiprocess_safe_callable(fn: Callable[..., Any]) -> bool:
    """判定目标函数是否可安全在独立子进程中执行（默认生产 `leaf.solve_leaf` 及顶层函数为 True，局部闭包测试桩为 False）。"""
    if fn is _default_solve_leaf or getattr(fn, "_multiprocess_safe", False):
        return True
    qual = getattr(fn, "__qualname__", "<locals>")
    return "<locals>" not in str(qual)


def _handle_worker_sigterm(_signum: int, _frame: Any) -> None:
    raise SystemExit(143)


def _install_worker_lifecycle_guards(
    expected_ppid: int | None = None, *, trap_sigterm: bool = True
) -> None:
    """自建独立进程组、锁死 BLAS 单线程，并按需注册 SIGTERM -> finally 级联清理与 Linux 父死即退保护。"""
    try:
        os.setpgrp()
    except OSError:
        pass
    os.environ["OMP_NUM_THREADS"] = "1"
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["MKL_NUM_THREADS"] = "1"
    os.environ["NUMEXPR_NUM_THREADS"] = "1"
    if trap_sigterm:
        try:
            signal.signal(signal.SIGTERM, _handle_worker_sigterm)
        except (OSError, ValueError):
            pass
    if (
        expected_ppid is not None
        and sys.platform.startswith("linux")
        and threading.current_thread() is threading.main_thread()
    ):
        try:
            libc = ctypes.CDLL("libc.so.6")
            libc.prctl(1, int(signal.SIGTERM), 0, 0, 0)
            if os.getppid() != int(expected_ppid):
                os._exit(143)
        except Exception:
            pass


def _terminate_process_group(proc: multiprocessing.Process) -> None:
    pid = proc.pid
    if pid is None or not proc.is_alive():
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            pass
    proc.join(timeout=0.15)
    if proc.is_alive():
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        proc.join(timeout=0.10)


@dataclass
class _QuickProbeUnknown:
    status: str = "UNKNOWN"
    witnesses: list[Any] = field(default_factory=list)
    proven_infeasible: bool = False


def _child_subblock_entry(
    conn: Connection,
    solve_fn: Callable[..., Any],
    idx: int,
    sub_q: dict[str, Any],
    budget_s: float,
    max_witnesses: int,
    leaf_threads: int,
    slot_tmpdir: str,
    expected_ppid: int,
) -> None:
    """独立子进程执行体：自建进程组以便父进程在兄弟证死时连同 C++ router 子进程毫秒级整组回收。"""
    _install_worker_lifecycle_guards(expected_ppid, trap_sigterm=False)
    os.environ["TMPDIR"] = slot_tmpdir
    try:
        Path(slot_tmpdir).mkdir(parents=True, exist_ok=True)
        res = solve_fn(
            sub_q,
            budget_s,
            max_witnesses=max_witnesses,
            workers=leaf_threads,
        )
        conn.send(("ok", idx, os.getpid(), res))
    except BaseException as exc:
        try:
            conn.send(("err", idx, os.getpid(), f"{type(exc).__name__}: {exc}"))
        except BaseException:
            pass
    finally:
        try:
            conn.close()
        except BaseException:
            pass


@dataclass
class SubblockBatchOutcome:
    """同层子块并行求解批次结果（携带波次预算、进程 PID 与提前止损统计）。"""

    results: dict[int, Any] = field(default_factory=dict)
    cancelled_early: bool = False
    trigger_infeasible_idx: int | None = None
    cancelled_indices: list[int] = field(default_factory=list)
    waves: int = 1
    parallel_workers: int = 1
    threads_per_leaf: int = 1
    per_block_budget_s: float = 0.0
    worker_pids: set[int] = field(default_factory=set)
    used_multiprocess: bool = False


def execute_subblock_batch(
    indices: Sequence[int],
    q_list: Sequence[dict[str, Any]],
    *,
    stage_budget_s: float,
    deadline: float,
    hw: HardwareProfile,
    solve_leaf_fn: Callable[..., Any],
    max_witnesses: int = 3,
    cancel_on_infeasible: bool = True,
    force_multiprocess: bool = False,
    per_block_budget_fn: Callable[[int, dict[str, Any], float], float] | None = None,
) -> SubblockBatchOutcome:
    """使用真多进程池并行求解同层子块，彻底消除小固定核波次稀释，并在任一子块严格证死时立即取消同层在途重块。"""
    idx_list = [int(i) for i in indices]
    if not idx_list:
        return SubblockBatchOutcome()

    par, leaf_th, waves = hw.plan_batch(len(idx_list))
    per_block_s = max(0.25, float(stage_budget_s) / max(1, waves))
    eff_budgets: dict[int, float] = {}
    runnable_indices: list[int] = []
    pre_results: dict[int, Any] = {}
    for idx in idx_list:
        eb = (
            float(per_block_budget_fn(idx, q_list[idx], per_block_s))
            if per_block_budget_fn is not None
            else per_block_s
        )
        eff_budgets[idx] = eb
        if eb < 0.05:
            pre_results[idx] = _QuickProbeUnknown()
        else:
            runnable_indices.append(idx)

    if not runnable_indices:
        return SubblockBatchOutcome(
            results=pre_results,
            waves=0,
            parallel_workers=par,
            threads_per_leaf=leaf_th,
            per_block_budget_s=0.0,
            worker_pids={os.getpid()},
            used_multiprocess=False,
        )

    par, leaf_th, waves = hw.plan_batch(len(runnable_indices))
    per_block_s = max(0.25, float(stage_budget_s) / max(1, waves))
    for idx in runnable_indices:
        eff_budgets[idx] = (
            float(per_block_budget_fn(idx, q_list[idx], per_block_s))
            if per_block_budget_fn is not None
            else per_block_s
        )
    reported_per_block_s = max(eff_budgets.values()) if eff_budgets else per_block_s

    can_mp = force_multiprocess or is_multiprocess_safe_callable(solve_leaf_fn)
    has_fork = "fork" in multiprocessing.get_all_start_methods()

    if not (can_mp and has_fork):
        # 局部测试桩闭包回退进程内执行以保持测试列表副作用兼容
        results: dict[int, Any] = dict(pre_results)
        cancelled_early = False
        trigger_idx: int | None = None
        cancelled_rest: list[int] = []
        for pos, idx in enumerate(runnable_indices):
            eb = eff_budgets[idx]
            if eb < 0.05:
                results[idx] = _QuickProbeUnknown()
                continue
            rem = max(0.05, min(eb, deadline - monotonic()))
            res = solve_leaf_fn(
                q_list[idx], rem, max_witnesses=max_witnesses, workers=leaf_th
            )
            results[idx] = res
            if cancel_on_infeasible and getattr(res, "proven_infeasible", False):
                cancelled_early = pos + 1 < len(runnable_indices)
                trigger_idx = idx
                cancelled_rest = runnable_indices[pos + 1 :]
                break
        return SubblockBatchOutcome(
            results=results,
            cancelled_early=cancelled_early,
            trigger_infeasible_idx=trigger_idx,
            cancelled_indices=cancelled_rest,
            waves=waves,
            parallel_workers=par,
            threads_per_leaf=leaf_th,
            per_block_budget_s=reported_per_block_s,
            worker_pids={os.getpid()},
            used_multiprocess=False,
        )

    mp_ctx = multiprocessing.get_context("fork")
    results = dict(pre_results)
    worker_pids: set[int] = set()
    cancelled_early = False
    trigger_idx = None
    cancelled_indices: list[int] = []

    pending = list(runnable_indices)
    active: dict[Connection, tuple[int, multiprocessing.Process]] = {}
    parent_pid = os.getpid()

    tmp_root = safe_tmpdir()
    with TemporaryDirectory(prefix="subpool-", dir=str(tmp_root)) as batch_td:
        batch_tmp = Path(batch_td)

        def _spawn_next() -> bool:
            while pending:
                rem_wall = deadline - monotonic()
                if rem_wall <= 0.02 and results:
                    return False
                nxt_idx = pending.pop(0)
                eb = eff_budgets[nxt_idx]
                if eb < 0.05:
                    results[nxt_idx] = _QuickProbeUnknown()
                    continue
                bud = max(0.05, min(eb, max(0.05, rem_wall)))
                r_conn, w_conn = mp_ctx.Pipe(duplex=False)
                slot_dir = str(batch_tmp / f"b_{nxt_idx}")
                proc = mp_ctx.Process(
                    target=_child_subblock_entry,
                    args=(
                        w_conn,
                        solve_leaf_fn,
                        nxt_idx,
                        q_list[nxt_idx],
                        bud,
                        int(max_witnesses),
                        int(leaf_th),
                        slot_dir,
                        parent_pid,
                    ),
                    daemon=False,
                )
                proc.start()
                w_conn.close()
                active[r_conn] = (nxt_idx, proc)
                if proc.pid is not None:
                    worker_pids.add(int(proc.pid))
                return True
            return False

        try:
            while len(active) < par and pending:
                if not _spawn_next():
                    break

            while active:
                ready_conns = wait_connections(list(active.keys()), timeout=0.04)
                for r_conn in ready_conns:
                    if r_conn not in active:
                        continue
                    b_idx, proc = active.pop(r_conn)
                    msg = None
                    try:
                        if r_conn.poll():
                            msg = r_conn.recv()
                    except EOFError:
                        msg = None
                    finally:
                        r_conn.close()
                    proc.join(timeout=0.10)
                    if proc.is_alive():
                        _terminate_process_group(proc)

                    if isinstance(msg, tuple) and len(msg) == 4 and msg[0] == "ok":
                        _, ret_idx, c_pid, leaf_res = msg
                        worker_pids.add(int(c_pid))
                        results[int(ret_idx)] = leaf_res
                        if cancel_on_infeasible and getattr(
                            leaf_res, "proven_infeasible", False
                        ):
                            trigger_idx = int(ret_idx)
                            in_flight = [i_a for i_a, _ in active.values()]
                            cancelled_indices = in_flight + list(pending)
                            cancelled_early = bool(cancelled_indices)
                            # 立即整组强杀所有同层仍在跑的重子块进程及嵌套 C++ router
                            for rem_conn, (_, rem_proc) in list(active.items()):
                                _terminate_process_group(rem_proc)
                                rem_conn.close()
                            active.clear()
                            pending.clear()
                            break
                    elif isinstance(msg, tuple) and len(msg) == 4 and msg[0] == "err":
                        raise RuntimeError(f"子块进程 {b_idx} 执行异常: {msg[3]}")

                if trigger_idx is not None:
                    break

                # 清理任何意外退出的无消息子进程
                for r_conn, (b_idx, proc) in list(active.items()):
                    if not proc.is_alive() and not r_conn.poll():
                        active.pop(r_conn, None)
                        r_conn.close()
                        proc.join(timeout=0.05)

                while len(active) < par and pending:
                    if not _spawn_next():
                        break
        finally:
            for r_conn, (_, proc) in list(active.items()):
                _terminate_process_group(proc)
                try:
                    r_conn.close()
                except OSError:
                    pass
            active.clear()

    return SubblockBatchOutcome(
        results=results,
        cancelled_early=cancelled_early,
        trigger_infeasible_idx=trigger_idx,
        cancelled_indices=cancelled_indices,
        waves=waves,
        parallel_workers=par,
        threads_per_leaf=leaf_th,
        per_block_budget_s=reported_per_block_s,
        worker_pids=worker_pids,
        used_multiprocess=True,
    )


def witness_bucket_key(q: dict[str, Any]) -> str:
    """计算子块契约的平移不变规格桶签名（仅依赖宽高、机器规格、成品箱、局部墙口/核心偏移与四边流量计数）。"""
    qn = normalize_contract(q)
    _, _, w, h = (int(v) for v in qn["框"])
    specs = {k: int(v) for k, v in sorted(qn["规格"].items()) if int(v) > 0}
    payload = {
        "w": w,
        "h": h,
        "specs": specs,
        "boxes": normalize_boxes(qn),
        "walls": extract_local_walls(qn),
        "core": extract_local_core(qn),
        "face": extract_face(qn),
    }
    return canonical_digest(payload)


def _serialize_relative_witness(
    qn: dict[str, Any], witness: Any
) -> tuple[str, str, dict[str, Any]]:
    """将已验证 `LeafWitness` 归一化为相对于块左上角 `(0, 0)` 的平移不变记录。"""
    x0, y0, w, h = (int(v) for v in qn["框"])
    bkey = witness_bucket_key(qn)
    manifest = witness.manifest

    rel_construction: list[dict[str, Any]] = []
    for piece in manifest.get("施工") or []:
        p_copy = copy.deepcopy(piece)
        px, py = int(p_copy["位置"][0]), int(p_copy["位置"][1])
        p_copy["位置"] = [px - x0, py - y0]
        rel_construction.append(p_copy)

    rel_poles = sorted(
        [[int(px) - x0, int(py) - y0] for px, py in (getattr(witness, "poles", None) or [])]
    )
    rel_new_poles = sorted(
        [[int(px) - x0, int(py) - y0] for px, py in (getattr(witness, "new_poles", None) or [])]
    )

    rel_pins: list[dict[str, Any]] = []
    rel_pin_coords: list[list[Any]] = []
    for pin in getattr(witness, "pins", None) or []:
        side = str(pin["边"])
        io = str(pin["向"])
        item = str(pin["货"])
        rate = int(pin["速"])
        coord = int(pin["口坐标"])
        base = y0 if side in ("左", "右") else x0
        rc = coord - base
        ix, iy = int(pin["位置"][0]) - x0, int(pin["位置"][1]) - y0
        ox, oy = int(pin["外邻格"][0]) - x0, int(pin["外邻格"][1]) - y0
        p_entry = {
            "边": side,
            "向": io,
            "货": item,
            "速": rate,
            "局口坐标": rc,
            "局位置": [ix, iy],
            "局外邻格": [ox, oy],
            "本侧件": str(pin.get("本侧件", "传送带")),
            "非运输顶线": bool(pin.get("非运输顶线", False)),
            "桥顶线": bool(pin.get("桥顶线", False)),
        }
        rel_pins.append(p_entry)
        rel_pin_coords.append([side, io, item, rate, rc])

    rel_exposed: list[dict[str, Any]] = []
    for ep in getattr(witness, "exposed_ports", None) or []:
        rel_exposed.append(
            {
                "局格": [int(ep["格"][0]) - x0, int(ep["格"][1]) - y0],
                "局外邻格": [int(ep["外邻格"][0]) - x0, int(ep["外邻格"][1]) - y0],
                "边": str(ep["边"]),
                "出": bool(ep["出"]),
                "种类": str(ep.get("种类", "")),
                "已申报": bool(ep.get("已申报", False)),
            }
        )

    rel_nets: list[dict[str, Any]] = []
    for net in getattr(witness, "nets", None) or []:
        rel_nets.append(
            {
                "从": str(net.get("从", "")),
                "到": str(net.get("到", "")),
                "货": str(net["货"]),
                "速": int(net["速"]),
                "局路径": [[int(c[0]) - x0, int(c[1]) - y0] for c in net["路径"]],
            }
        )

    pmode = str(qn["供电"]["mode"])
    br = qn["边界规则"]
    core_payload = {
        "bucket_key": bkey,
        "w": w,
        "h": h,
        "specs": {k: int(v) for k, v in sorted(qn["规格"].items()) if int(v) > 0},
        "boxes": normalize_boxes(qn),
        "power_mode": pmode,
        "direct_mode": str(br["direct_mode"]),
        "allow_boundary_bridge": bool(br["allow_boundary_bridge"]),
        "half_leaf_three_way": bool(br["half_leaf_three_way"]),
        "rel_pin_coords": sorted(rel_pin_coords),
        "witness": {
            "manifest": {
                "版本": 1,
                "施工": rel_construction,
                "开局": copy.deepcopy(manifest.get("开局") or []),
            },
            "pins": rel_pins,
            "poles": rel_poles,
            "new_poles": rel_new_poles,
            "exposed_ports": rel_exposed,
            "nets": rel_nets,
            "engine": str(getattr(witness, "engine", "leaf")),
        },
    }
    wid = canonical_digest(core_payload)
    full_rec = dict(core_payload, id=wid)
    return wid, bkey, full_rec


def _match_and_translate_witness(
    rec: dict[str, Any], q_target: dict[str, Any]
) -> LeafWitness | None:
    """将相对坐标见证记录 `rec` 平移到目标契约 `q_target` 并做边口二分匹配与纯内存真规则核验。"""
    tx, ty, tw, th = (int(v) for v in q_target["框"])
    if int(rec.get("w", -1)) != tw or int(rec.get("h", -1)) != th:
        return None

    t_br = q_target["边界规则"]
    t_pwr = q_target["供电"]
    t_pmode = str(t_pwr["mode"])
    r_pmode = str(rec.get("power_mode", "relaxed_shared_pool"))

    # 若原见证是在忽略供电下求出的无桩图，不可直接充当需电契约见证
    if r_pmode == "relaxed_ignore" and t_pmode != "relaxed_ignore":
        has_powered = bool(q_target["规格"]) or bool(q_target["成品箱"])
        if has_powered and not t_pwr.get("fixed_poles"):
            return None

    if DIRECT_RANK.get(str(t_br["direct_mode"]), 2) < DIRECT_RANK.get(
        str(rec.get("direct_mode", "both")), 2
    ):
        # 原见证可能使用了更宽的顶线规则，交由后续 verify_leaf_contract_in_memory 精确裁决；
        # 但先继续快速匹配过界带口位
        pass

    wit_data = rec.get("witness")
    if not isinstance(wit_data, dict):
        return None
    rel_pins = wit_data.get("pins") or []
    target_reqs = q_target.get("过界带") or []
    if len(rel_pins) != len(target_reqs):
        return None

    # 按 (side, io, item, rate) 分组做一维区间二分匹配：将见证口位映射到 q_target 过界带请求
    reqs_by_tag: dict[tuple[str, str, str, int], list[tuple[int, int, int]]] = defaultdict(list)
    for req_idx, req in enumerate(target_reqs):
        tag = (str(req["边"]), str(req["向"]), str(req["货"]), int(req["速"]))
        if req.get("格") is not None:
            lo = hi = int(req["格"])
        else:
            lo, hi = int(req["段"][0]), int(req["段"][1])
        reqs_by_tag[tag].append((req_idx, lo, hi))

    w_pins_by_tag: dict[tuple[str, str, str, int], list[tuple[int, int]]] = defaultdict(list)
    for wp_idx, wp in enumerate(rel_pins):
        side = str(wp["边"])
        tag = (side, str(wp["向"]), str(wp["货"]), int(wp["速"]))
        base = ty if side in ("左", "右") else tx
        g_coord = base + int(wp["局口坐标"])
        w_pins_by_tag[tag].append((wp_idx, g_coord))

    if set(reqs_by_tag.keys()) != set(w_pins_by_tag.keys()):
        return None

    req_to_wpin: dict[int, tuple[int, int]] = {}
    for tag, r_list in reqs_by_tag.items():
        w_list = w_pins_by_tag[tag]
        if len(r_list) != len(w_list):
            return None
        cost_mat: list[list[float]] = []
        for _, lo, hi in r_list:
            row = [
                0.0 if (lo <= g_coord <= hi) else 1e12
                for _, g_coord in w_list
            ]
            cost_mat.append(row)
        assign = min_cost_bipartite_assign(cost_mat)
        if assign is None:
            return None
        for r_pos, c_pos in enumerate(assign):
            if cost_mat[r_pos][c_pos] >= 1e11:
                return None
            req_idx = r_list[r_pos][0]
            req_to_wpin[req_idx] = w_list[c_pos]

    # 平移施工清单（处理供电桩与 fixed_poles / relaxed_ignore）
    fixed_poles_target = (
        []
        if t_pmode == "relaxed_ignore"
        else [(int(a), int(b)) for a, b in (t_pwr.get("fixed_poles") or [])]
    )
    fixed_set = set(fixed_poles_target)
    translated_construction: list[dict[str, Any]] = []
    seen_poles: set[tuple[int, int]] = set()
    new_poles_out: list[tuple[int, int]] = []

    for fpx, fpy in fixed_poles_target:
        if (fpx, fpy) not in seen_poles:
            seen_poles.add((fpx, fpy))
            translated_construction.append(
                {"种类": ["供电桩"], "名": f"定桩{fpx},{fpy}", "位置": [fpx, fpy]}
            )

    raw_manifest = wit_data.get("manifest") or {}
    for piece in raw_manifest.get("施工") or []:
        kind = piece["种类"]
        k0 = kind[0] if isinstance(kind, list) else str(kind)
        gx = int(piece["位置"][0]) + tx
        gy = int(piece["位置"][1]) + ty
        if k0 == "供电桩":
            if t_pmode == "relaxed_ignore":
                continue
            if (gx, gy) in seen_poles:
                continue
            seen_poles.add((gx, gy))
            if (gx, gy) not in fixed_set:
                new_poles_out.append((gx, gy))
            translated_construction.append(
                {"种类": ["供电桩"], "名": f"桩{gx},{gy}", "位置": [gx, gy]}
            )
        else:
            p_new = copy.deepcopy(piece)
            p_new["位置"] = [gx, gy]
            translated_construction.append(p_new)

    frame_cells = _rect_cells_set((tx, ty, tw, th))
    occ_in_frame: set[tuple[int, int]] = set()
    for idx_u, piece in enumerate(translated_construction):
        _, urect, _ = _unit_footprint_and_ports(piece, idx_u)
        occ_in_frame |= (_rect_cells_set(urect) & frame_cells)

    translated_pins: list[dict[str, Any]] = []
    for req_idx, req in enumerate(target_reqs):
        wp_idx, g_coord = req_to_wpin[req_idx]
        wp = rel_pins[wp_idx]
        side = str(req["边"])
        inner_pt = boundary_cell((tx, ty, tw, th), side, g_coord)
        outer_pt = step_cell(inner_pt, side)
        translated_pins.append(
            {
                "id": int(req["id"]),
                "index": req_idx,
                "边": side,
                "向": str(req["向"]),
                "货": str(req["货"]),
                "速": int(req["速"]),
                "口坐标": int(g_coord),
                "位置": [inner_pt[0], inner_pt[1]],
                "外邻格": [outer_pt[0], outer_pt[1]],
                "本侧件": str(wp.get("本侧件", "传送带")),
                "非运输顶线": bool(wp.get("非运输顶线", False)),
                "桥顶线": bool(wp.get("桥顶线", False)),
            }
        )

    declared_set = {
        ((int(p["位置"][0]), int(p["位置"][1])), str(p["边"]), str(p["向"]) == "出")
        for p in translated_pins
    }
    w_root, h_root = (int(v) for v in q_target["根框"])
    translated_exposed: list[dict[str, Any]] = []
    for ep in wit_data.get("exposed_ports") or []:
        gx = int(ep["局格"][0]) + tx
        gy = int(ep["局格"][1]) + ty
        ox = int(ep["局外邻格"][0]) + tx
        oy = int(ep["局外邻格"][1]) + ty
        if (ox, oy) not in frame_cells and 0 <= ox < w_root and 0 <= oy < h_root:
            sd = str(ep["边"])
            is_out = bool(ep["出"])
            translated_exposed.append(
                {
                    "格": [gx, gy],
                    "外邻格": [ox, oy],
                    "边": sd,
                    "出": is_out,
                    "种类": str(ep.get("种类", "")),
                    "已申报": ((gx, gy), sd, is_out) in declared_set,
                }
            )

    translated_nets: list[dict[str, Any]] = []
    for net in wit_data.get("nets") or []:
        translated_nets.append(
            {
                "从": str(net.get("从", "")),
                "到": str(net.get("到", "")),
                "货": str(net["货"]),
                "速": int(net["速"]),
                "路径": [[int(c[0]) + tx, int(c[1]) + ty] for c in net["局路径"]],
            }
        )

    cand_witness = LeafWitness(
        manifest={
            "版本": 1,
            "施工": translated_construction,
            "开局": copy.deepcopy(raw_manifest.get("开局") or []),
        },
        pins=translated_pins,
        poles=sorted(seen_poles),
        new_poles=sorted(new_poles_out),
        occupied_cells=occ_in_frame,
        exposed_ports=translated_exposed,
        nets=translated_nets,
        bodies=[],
        engine="witness_hub",
    )
    try:
        chk = verify_leaf_contract_in_memory(q_target, cand_witness)
    except Exception:
        return None
    if not chk.get("通过"):
        return None
    return cand_witness


class WitnessHub:
    """跨进程/跨机器平移不变正例见证热共享池（`run_dir/witnesses.jsonl` + `shared_hub_dir/shared_witnesses.jsonl`）。"""

    def __init__(
        self,
        *,
        local_jsonl_path: Path | str | None = None,
        shared_jsonl_path: Path | str | None = None,
        shard_id: int | None = None,
        sync_interval_s: float = 0.20,
        load_existing: bool = True,
    ) -> None:
        self.local_jsonl_path: Path | None = (
            Path(local_jsonl_path) if local_jsonl_path is not None else None
        )
        self.shared_jsonl_path: Path | None = (
            Path(shared_jsonl_path) if shared_jsonl_path is not None else None
        )
        self.shard_id: int | None = int(shard_id) if shard_id is not None else None
        self.sync_interval_s: float = max(0.0, float(sync_interval_s))
        self._last_sync_t: float = 0.0
        self._cursors: dict[Path, tuple[int, int, int]] = {}
        self.records_by_id: dict[str, dict[str, Any]] = {}
        self.buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._shared_exported_ids: set[str] = set()
        self.stats: dict[str, int] = {
            "published": 0,
            "imported": 0,
            "lookup_hits": 0,
            "lookup_queries": 0,
            "rejected": 0,
        }

        if self.local_jsonl_path is not None:
            self.local_jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            if load_existing and self.local_jsonl_path.is_file():
                self.import_external_witnesses(
                    self.local_jsonl_path, persist_to_local=False, force=True
                )
        if self.shared_jsonl_path is not None:
            self.shared_jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            self.import_external_witnesses(
                self.shared_jsonl_path, persist_to_local=True, force=True
            )

    @classmethod
    def from_dirs(
        cls,
        run_dir: Path | str | None = None,
        shared_hub_dir: Path | str | None = None,
        *,
        resume: bool = True,
        shard_id: int | None = None,
    ) -> "WitnessHub":
        local_jl = (Path(run_dir) / "witnesses.jsonl") if run_dir is not None else None
        shared_jl = (
            (Path(shared_hub_dir) / "shared_witnesses.jsonl")
            if shared_hub_dir is not None
            else None
        )
        return cls(
            local_jsonl_path=local_jl,
            shared_jsonl_path=shared_jl,
            shard_id=shard_id,
            load_existing=resume,
        )

    def __len__(self) -> int:
        return len(self.records_by_id)

    def sync_from_disk(self, extra_jsonl: Path | str | None = None) -> int:
        """增量重读本地 witnesses.jsonl、跨机 shared_witnesses.jsonl 及多进程批次临时见证文件。"""
        added = 0
        if self.local_jsonl_path is not None:
            r1 = self.import_external_witnesses(
                self.local_jsonl_path, persist_to_local=False, force=True
            )
            added += int(r1["imported"])
        if self.shared_jsonl_path is not None:
            r2 = self.import_external_witnesses(
                self.shared_jsonl_path,
                persist_to_local=(self.local_jsonl_path is not None),
                force=True,
            )
            added += int(r2["imported"])
        if extra_jsonl is not None:
            r3 = self.import_external_witnesses(
                extra_jsonl,
                persist_to_local=(self.local_jsonl_path is not None),
                force=True,
            )
            added += int(r3["imported"])
        return added

    def _validate_and_index_record(self, rec: dict[str, Any]) -> bool:
        if not isinstance(rec, dict):
            return False
        wid = rec.get("id")
        bkey = rec.get("bucket_key")
        wit_obj = rec.get("witness")
        if (
            not isinstance(wid, str)
            or not isinstance(bkey, str)
            or not isinstance(wit_obj, dict)
        ):
            return False
        core_fields = {
            k: rec[k]
            for k in (
                "bucket_key",
                "w",
                "h",
                "specs",
                "boxes",
                "power_mode",
                "direct_mode",
                "allow_boundary_bridge",
                "half_leaf_three_way",
                "rel_pin_coords",
                "witness",
            )
            if k in rec
        }
        if len(core_fields) != 11 or canonical_digest(core_fields) != wid:
            return False
        if wid in self.records_by_id:
            return False
        self.records_by_id[wid] = rec
        self.buckets[bkey].append(rec)
        return True

    def import_external_witnesses(
        self,
        external_path: Path | str | None = None,
        *,
        persist_to_local: bool = False,
        force: bool = False,
    ) -> dict[str, int]:
        """按文件字节偏移游标增量热导入外部正例见证记录。"""
        target = (
            Path(external_path) if external_path is not None else self.shared_jsonl_path
        )
        if target is None:
            return {"imported": 0, "rejected": 0}
        now = monotonic()
        if (
            not force
            and target == self.shared_jsonl_path
            and (now - self._last_sync_t) < self.sync_interval_s
        ):
            return {"imported": 0, "rejected": 0}
        if target == self.shared_jsonl_path:
            self._last_sync_t = now

        key_p = target.resolve()
        rows, new_cur = read_jsonl_incremental(key_p, self._cursors.get(key_p))
        self._cursors[key_p] = new_cur

        imported = 0
        rejected = 0
        same_local = (
            self.local_jsonl_path is not None
            and self.local_jsonl_path.resolve() == key_p
        )
        for rec in rows:
            rec_id = rec.get("id")
            if isinstance(rec_id, str) and rec_id in self.records_by_id:
                if target == self.shared_jsonl_path:
                    self._shared_exported_ids.add(rec_id)
                continue
            if not self._validate_and_index_record(rec):
                rejected += 1
                self.stats["rejected"] += 1
                continue
            if target == self.shared_jsonl_path and isinstance(rec_id, str):
                self._shared_exported_ids.add(rec_id)
            if persist_to_local and self.local_jsonl_path is not None and not same_local:
                append_jsonl_durable(self.local_jsonl_path, rec)
            imported += 1
            self.stats["imported"] += 1
        return {"imported": imported, "rejected": rejected}

    def publish_witness(
        self,
        q: dict[str, Any],
        witness: Any,
        *,
        shard_id: int | None = None,
    ) -> str | None:
        """经内存真规则核验后将子块/子树 `LeafWitness` 按平移不变规格写入本地与热共享池。"""
        qn = normalize_contract(q)
        try:
            chk = verify_leaf_contract_in_memory(qn, witness)
        except Exception:
            return None
        if not chk.get("通过"):
            return None

        wid, bkey, rec = _serialize_relative_witness(qn, witness)
        eff_shard = shard_id if shard_id is not None else self.shard_id
        src_meta: dict[str, Any] = {"ts": round(time(), 3)}
        if eff_shard is not None:
            src_meta["shard_id"] = int(eff_shard)
        rec["source"] = src_meta

        is_new = wid not in self.records_by_id
        if is_new:
            self.records_by_id[wid] = rec
            self.buckets[bkey].append(rec)
            self.stats["published"] += 1
            if self.local_jsonl_path is not None:
                append_jsonl_durable(self.local_jsonl_path, rec)

        if self.shared_jsonl_path is not None and wid not in self._shared_exported_ids:
            same_file = (
                self.local_jsonl_path is not None
                and self.local_jsonl_path.resolve() == self.shared_jsonl_path.resolve()
            )
            if not same_file:
                append_jsonl_durable(self.shared_jsonl_path, rec)
            self._shared_exported_ids.add(wid)
        return wid

    def lookup_witnesses(
        self,
        q_target: dict[str, Any],
        *,
        max_witnesses: int = 3,
        force_sync: bool = False,
    ) -> list[LeafWitness]:
        """在共享池中按平移不变桶检索匹配 `q_target` 的正例见证，逐份平移并通过 `verify_leaf_contract_in_memory` 验证后返回。"""
        self.stats["lookup_queries"] += 1
        if self.shared_jsonl_path is not None:
            self.import_external_witnesses(
                self.shared_jsonl_path, persist_to_local=False, force=force_sync
            )

        qn = normalize_contract(q_target)
        bkey = witness_bucket_key(qn)
        candidates = self.buckets.get(bkey)
        if not candidates:
            return []

        want = max(1, int(max_witnesses))
        hits: list[LeafWitness] = []
        seen_pin_sigs: set[tuple[int, ...]] = set()
        for rec in candidates:
            translated = _match_and_translate_witness(rec, qn)
            if translated is None:
                continue
            sig = tuple(int(p["口坐标"]) for p in translated.pins)
            if sig in seen_pin_sigs:
                continue
            seen_pin_sigs.add(sig)
            hits.append(translated)
            if len(hits) >= want:
                break
        if hits:
            self.stats["lookup_hits"] += 1
        return hits


class GlobalBestSync:
    """跨进程/跨机器全局已认证最优下界 `global_best.json` 热同步器（严格遵守 §1.4 字典序剪枝与 `certified==True` 门禁）。"""

    def __init__(
        self,
        shared_hub_dir: Path | str | None = None,
        *,
        shard_id: int = 0,
    ) -> None:
        self.hub_dir: Path | None = (
            Path(shared_hub_dir) if shared_hub_dir is not None else None
        )
        self.best_path: Path | None = (
            (self.hub_dir / "global_best.json") if self.hub_dir is not None else None
        )
        self.shard_id: int = int(shard_id)
        self._cached_stat: tuple[int, int] | None = None
        self._cached_L: tuple[int, int] = (0, 0)
        self._cached_doc: dict[str, Any] | None = None
        if self.hub_dir is not None:
            self.hub_dir.mkdir(parents=True, exist_ok=True)

    def read_global_best_L(self, *, force: bool = False) -> tuple[int, int]:
        """热读取集群最新经权威认证的 `L = (area, short_side)`；未认证或无文件一律返回 `(0, 0)`。"""
        if self.best_path is None:
            return self._cached_L
        try:
            st = self.best_path.stat()
        except FileNotFoundError:
            return self._cached_L
        stat_key = (st.st_mtime_ns, st.st_size)
        if not force and self._cached_stat == stat_key:
            return self._cached_L

        try:
            doc = json.loads(self.best_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return self._cached_L

        self._cached_stat = stat_key
        if not isinstance(doc, dict) or doc.get("certified") is not True:
            return self._cached_L
        raw_L = doc.get("incumbent_L")
        if (
            isinstance(raw_L, list)
            and len(raw_L) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) for v in raw_L)
        ):
            area, short_s = int(raw_L[0]), int(raw_L[1])
            if area >= 36 and short_s >= 6 and is_strictly_better_score(
                (area, short_s), self._cached_L
            ):
                self._cached_L = (area, short_s)
                self._cached_doc = doc
        return self._cached_L

    def should_prune_rect(
        self,
        rect: Sequence[int] | None,
        local_L: tuple[int, int] = (0, 0),
    ) -> tuple[bool, tuple[int, int]]:
        """合并本地与全局最优 `L`，按 §1.4 严格字典序判定候选空矩形是否可安全剪枝。"""
        g_L = self.read_global_best_L()
        eff_L = g_L if is_strictly_better_score(g_L, local_L) else local_L
        if rect is None or len(rect) != 4:
            return False, eff_L
        rw, rh = int(rect[2]), int(rect[3])
        pruned = can_prune_by_bound(rw * rh, min(rw, rh), eff_L)
        return pruned, eff_L

    def publish_global_best(
        self,
        score: tuple[int, int],
        verified_empty_rect: Sequence[int] | None,
        *,
        certified: bool,
        shard_id: int | None = None,
        best_width_44: int | None = None,
    ) -> bool:
        """唯有 `certified is True` 且严格优于现有 `global_best.json` 时原子更新全局下界。"""
        if not certified:
            return False
        cand_L = (int(score[0]), int(score[1]))
        if cand_L[0] < 36 or cand_L[1] < 6:
            return False
        cur_L = self.read_global_best_L(force=True)
        if not is_strictly_better_score(cand_L, cur_L):
            return False

        self._cached_L = cand_L
        if self.best_path is None:
            return True

        doc = {
            "version": 1,
            "incumbent_L": [cand_L[0], cand_L[1]],
            "certified": True,
            "verified_empty_rect": (
                [int(v) for v in verified_empty_rect]
                if verified_empty_rect is not None
                else None
            ),
            "best_width_44": best_width_44,
            "shard_id": int(self.shard_id if shard_id is None else shard_id),
            "updated_at": round(time(), 3),
        }
        atomic_write_json(self.best_path, doc)
        self._cached_doc = doc
        return True


@dataclass(frozen=True)
class RootWorkUnit:
    """跨机确定性分片与机内多路 Portfolio 的正交根层搜索工作单元。"""

    unit_id: str
    ordinal: int
    root_k: int | None
    storage_policy_hint: str
    allow_product_merge_hint: bool
    wall_gap_hint: int
    seed_stride: int
    empty_rect_candidate: tuple[int, int, int, int] | None


def plan_root_work_units(
    q: dict[str, Any],
    *,
    root_k: int | None = None,
    candidate_empty_rects: Sequence[Sequence[int]] | None = None,
    facility_policy: FacilityPolicy | None = None,
    num_shards: int = 1,
    shard_id: int = 0,
    max_units_per_rect: int = 24,
    base_seed: int = 317,
    min_units_per_shard: int = 1,
) -> list[RootWorkUnit]:
    """为 `num_shards` 台机器确定性生成零重叠根层工作单元序列（`ordinal % num_shards == shard_id`）。

    不同工作单元探索互不重叠的 `(root_k, storage_policy_hint, wall_gap_hint / seed_stride, empty_rect_candidate)` 组合，
    确保 1~4 台大内存实例同时跑 `219 台` 时 0 重复搜索同一根分法。
    """
    n_shards = int(num_shards)
    s_id = int(shard_id)
    if n_shards < 1:
        raise ValueError(f"num_shards 必须 >= 1，收到 {n_shards}")
    if not (0 <= s_id < n_shards):
        raise ValueError(f"shard_id 必须满足 0 <= shard_id < {n_shards}，收到 {s_id}")

    qn = normalize_contract(q)
    fp = facility_policy or FacilityPolicy()
    total_machines = sum(int(v) for v in qn["规格"].values())
    is_219 = (
        qn["框"] == [0, 0, 70, 70]
        and qn["根框"] == [70, 70]
        and total_machines == 219
        and not qn["过界带"]
    )

    if candidate_empty_rects:
        rect_list: list[tuple[int, int, int, int] | None] = [
            (int(r[0]), int(r[1]), int(r[2]), int(r[3]))
            for r in candidate_empty_rects
        ]
    elif qn.get("空地"):
        r0 = qn["空地"][0]
        rect_list = [(int(r0[0]), int(r0[1]), int(r0[2]), int(r0[3]))]
    else:
        rect_list = [None]

    if root_k is not None:
        k_choices: tuple[int | None, ...] = (int(root_k),)
    elif is_219:
        k_choices = (6, 8, 7, 9, 5, 10)
    elif total_machines >= 30:
        k_choices = (2, 3, 4)
    elif total_machines >= 10:
        k_choices = (2, 3)
    else:
        k_choices = (None,)

    if is_219 and fp.storage_policy == StoragePolicy.FREE_0_TO_6.value:
        # TWO_BOXES 为 FREE_0_TO_6 (0..6 单品箱) 的合法高效子空间，可与全自由 0..6 箱交错并行探索
        storage_choices: tuple[str, ...] = (
            StoragePolicy.FREE_0_TO_6.value,
            StoragePolicy.TWO_BOXES.value,
        )
    else:
        storage_choices = (fp.storage_policy,)

    if is_219 and fp.allow_product_merge:
        merge_choices: tuple[bool, ...] = (True, False)
    else:
        merge_choices = (bool(fp.allow_product_merge),)

    if is_219 and fp.wall_policy == WallPolicy.FREE_47_GAP_FREE_ORE.value:
        # 优先轮转 h_penalty=0 的左墙与底墙中段切刀空隙
        gap_hints: tuple[int, ...] = (12, 7, 11, 3, 8, 10, 35, 38)
    else:
        gap_hints = (0,)

    natural_combos = (
        len(k_choices) * len(storage_choices) * len(merge_choices) * (2 if is_219 else 1)
    )
    all_units: list[RootWorkUnit] = []
    ordinal = 0
    min_total = n_shards * max(1, int(min_units_per_shard))
    cap_per_rect = min(
        max(min_total, int(max_units_per_rect)),
        max(min_total, natural_combos),
    )

    for er in rect_list:
        emitted_for_rect = 0
        round_pass = 0
        while emitted_for_rect < cap_per_rect:
            for k_val in k_choices:
                for sp_hint in storage_choices:
                    for pm_hint in merge_choices:
                        gap_h = gap_hints[(ordinal + round_pass) % len(gap_hints)]
                        stride = 1009 * ordinal + 37 * gap_h + 211 * round_pass
                        uid = canonical_digest(
                            {
                                "base_seed": int(base_seed),
                                "num_shards": n_shards,
                                "ordinal": ordinal,
                                "rect": list(er) if er is not None else None,
                                "root_k": k_val,
                                "storage": sp_hint,
                                "merge": pm_hint,
                                "gap": gap_h,
                                "stride": stride,
                            }
                        )[:16]
                        all_units.append(
                            RootWorkUnit(
                                unit_id=uid,
                                ordinal=ordinal,
                                root_k=k_val,
                                storage_policy_hint=sp_hint,
                                allow_product_merge_hint=pm_hint,
                                wall_gap_hint=gap_h,
                                seed_stride=stride,
                                empty_rect_candidate=er,
                            )
                        )
                        ordinal += 1
                        emitted_for_rect += 1
                        if emitted_for_rect >= cap_per_rect:
                            break
                    if emitted_for_rect >= cap_per_rect:
                        break
                if emitted_for_rect >= cap_per_rect:
                    break
            round_pass += 1

    return [u for u in all_units if (u.ordinal % n_shards) == s_id]


class WorkLeaseBook:
    """基于 `O_CREAT | O_EXCL` 原子文件创建的无锁工作单元租约簿（防止机内多路 Portfolio 或跨机偷工作重复搜索）。"""

    def __init__(
        self,
        hub_dir: Path | str | None,
        *,
        ttl_s: float = 900.0,
    ) -> None:
        self.leases_dir: Path | None = (
            (Path(hub_dir) / "leases") if hub_dir is not None else None
        )
        self.ttl_s: float = max(5.0, float(ttl_s))
        self._local_claimed: set[str] = set()
        if self.leases_dir is not None:
            self.leases_dir.mkdir(parents=True, exist_ok=True)

    def try_acquire(self, unit_id: str, owner: str) -> bool:
        if self.leases_dir is None:
            if unit_id in self._local_claimed:
                return False
            self._local_claimed.add(unit_id)
            return True

        lpath = self.leases_dir / f"{unit_id}.json"
        now = time()
        payload = (
            json.dumps(
                {
                    "unit_id": unit_id,
                    "owner": owner,
                    "status": "leased",
                    "leased_at": round(now, 3),
                    "expires_at": round(now + self.ttl_s, 3),
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")

        for _ in range(2):
            try:
                fd = os.open(
                    str(lpath), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644
                )
            except OSError as exc:
                if exc.errno != errno.EEXIST:
                    return False
                try:
                    existing = json.loads(lpath.read_text(encoding="utf-8"))
                except Exception:
                    return False
                if existing.get("status") == "completed":
                    return False
                if float(existing.get("expires_at", 0.0)) > now:
                    return False
                # 租约已过期：尝试清理后重新竞争一次 O_CREAT | O_EXCL
                try:
                    lpath.unlink()
                except OSError:
                    return False
                continue
            else:
                try:
                    os.write(fd, payload)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                return True
        return False

    def release(self, unit_id: str, owner: str | None = None) -> None:
        """释放未达成终态（如 UNKNOWN 超时或中途退出）的租约，允许后续轮次结合新割重探。"""
        self._local_claimed.discard(unit_id)
        if self.leases_dir is None:
            return
        lpath = self.leases_dir / f"{unit_id}.json"
        if not lpath.is_file():
            return
        try:
            existing = json.loads(lpath.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
        if isinstance(existing, dict):
            if existing.get("status") == "completed":
                return
            if owner is not None and existing.get("owner") not in (None, owner):
                return
        try:
            lpath.unlink()
        except OSError:
            pass

    def mark_completed(
        self,
        unit_id: str,
        owner: str,
        status: str,
        *,
        proven_infeasible: bool = False,
    ) -> None:
        """仅在 FEASIBLE 或严格证死 (proven_infeasible / INFEASIBLE) 时标 completed；UNKNOWN 超时则释放租约。"""
        is_terminal = bool(proven_infeasible)
        if not is_terminal:
            self.release(unit_id, owner=owner)
            return
        if self.leases_dir is None:
            self._local_claimed.add(unit_id)
            return
        lpath = self.leases_dir / f"{unit_id}.json"
        atomic_write_json(
            lpath,
            {
                "unit_id": unit_id,
                "owner": owner,
                "status": "completed",
                "result_status": status,
                "proven_infeasible": bool(proven_infeasible),
                "completed_at": round(time(), 3),
                "expires_at": round(time() + 86400.0 * 30, 3),
            },
        )
