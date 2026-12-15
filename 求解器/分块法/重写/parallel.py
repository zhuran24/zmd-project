"""单机多核与异构 P/E 核弹性并发调度（S4 零饥饿全兄弟铺核 + 零损失 Booster）、无租约秒数锁与墓碑见证热共享。

核心能力：
1. `HardwareProfile.detect()`：基于 `os.sched_getaffinity(0)` 与 Linux sysfs 拓扑自动区分物理 P/E 核，
   结合 `/proc/self/status`、`ru_maxrss`、`/proc/meminfo` 与 cgroup 配额实测内存水位，规划零超卖并发核池；
2. `execute_subblock_batch()`（`S4_ElasticAllSiblings_TightestFirst`）：
   - t=0 按真净余量率 `rho` 最紧优先将车道核铺满全部同层兄弟块（每块 >= 1 核，0 块排队饿死）；
   - 快块解出 `FEASIBLE` 释放 >= 2 核时，不杀在途慢块原进程，零进度损失派生高核 Booster 竞速增援最紧未完块；
   - 任一子块严格证死（`proven_infeasible=True`）时毫秒级整进程组强杀止损；
3. `WitnessHub` / `SharedWitnessHub`：平移不变正例见证无锁增量共享，原生支持 `tombstone` 墓碑跨机驱逐与 0 实体空废见证过滤；
4. `GlobalBestSync`：跨进程/跨机器已认证最优下界 `L = (area, short_side)` 热同步；
5. `plan_root_work_units()` + `WorkLeaseBook`：全合法空间并发多样化工作流，同机按 `(host_id, pid, proc_start_ticks)` `os.kill(pid, 0)` 判活、
   跨机绑定集群在线会话状态秒级原子回收，彻底废除静态超时秒数租约。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Sequence
import copy
import ctypes
from dataclasses import dataclass, field
import errno
import inspect
import json
import multiprocessing
from multiprocessing.connection import Connection, wait as wait_connections
import os
from pathlib import Path
import re
import resource
import signal
import sys
import threading
from tempfile import TemporaryDirectory
from time import monotonic, time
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
    BOX_MAX_INLETS,
    C_LEAF_MAX,
    CORE_INLET_TOTAL,
    CORE_OUTLET_TOTAL,
    F_MIN_HONEST,
    FacilityPolicy,
    ORES,
    RATE_UNIT,
    SIDES,
    SPECS,
    UNIT_SIZES,
    boundary_cell,
    compute_true_net_free,
    machine_body_area,
    normalize_contract,
    parse_core_ores,
    parse_core_sinks,
    step_cell,
)

# 赛题空地硬底线：短边 >= 6，面积 >= 6 * 6
_MIN_EMPTY_SHORT_SIDE: int = 6
_MIN_EMPTY_AREA: int = _MIN_EMPTY_SHORT_SIDE * _MIN_EMPTY_SHORT_SIDE
# 上层自由长方形切分默认内生槽位规模（与 FreeRectPartitioner K_max 对齐）
_STRUCTURAL_PARTITION_SLOTS: int = 8
# 原子叶 E3_HybridRace 三路异构竞速引擎数（cpp_heur, relax, exact）与非平凡切分最小槽数
_E3_HYBRID_RACE_WAYS: int = 3
_MIN_PARTITION_SLOTS: int = 2
_N_ZERO_SURV_MACHINES: int = max(
    idx for idx, val in enumerate(F_MIN_HONEST) if int(val) == 0
)
_KIB_PER_GIB: float = float(1024 * 1024)
_BYTES_PER_GIB: float = float(1024 ** 3)


def luby_multiplier(k: int) -> int:
    """无参数通用最优重启序列 Luby(k), k >= 1: 1, 1, 2, 1, 1, 2, 4, ..."""
    n = max(1, int(k))
    p = 1
    while (1 << p) - 1 < n:
        p += 1
    while (1 << p) - 1 != n:
        n = n - (1 << (p - 1)) + 1
        p = 1
        while (1 << p) - 1 < n:
            p += 1
    return 1 << (p - 1)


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


def _detect_cgroup_cpu_quota() -> int | None:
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
    return quota_cores


def _parse_cpu_list_spec(spec: str) -> list[int]:
    out: list[int] = []
    for chunk in spec.split(","):
        tok = chunk.strip()
        if not tok:
            continue
        if "-" in tok:
            lo_s, hi_s = tok.split("-", 1)
            if lo_s.isdigit() and hi_s.isdigit():
                out.extend(range(int(lo_s), int(hi_s) + 1))
        elif tok.isdigit():
            out.append(int(tok))
    return out


def _cpu_perf_metric(cid: int) -> int:
    cpu_dir = Path(f"/sys/devices/system/cpu/cpu{cid}")
    for rel in ("cpu_capacity", "cpufreq/cpuinfo_max_freq", "acpi_cppc/highest_perf"):
        txt = _read_text_if_exists(cpu_dir / rel)
        if txt and txt.isdigit():
            val = int(txt)
            if val > 0:
                return val
    return 1


def _cpu_primary_sibling_key(cid: int) -> tuple[int, int]:
    sib_txt = _read_text_if_exists(
        Path(f"/sys/devices/system/cpu/cpu{cid}/topology/thread_siblings_list")
    )
    if sib_txt:
        sibs = sorted(set(_parse_cpu_list_spec(sib_txt)))
        if cid in sibs:
            return (sibs.index(cid), cid)
    return (0, cid)


def detect_physical_p_e_cores(
    affinity_override: Collection[int] | None = None,
) -> tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]:
    """基于 `sched_getaffinity` 与内核 sysfs `cpu_capacity`/`thread_siblings_list` 区分物理 P/E 核。

    返回 `(ordered_allowed_cores, p_cores, e_cores)`：
    - 物理主线程优先于同核超线程（SMT sibling rank 0 在前）；
    - 异构 CPU（如 P+E 架构）中最高容量档归入 `p_cores`、低容量档归入 `e_cores`；
    - 同构服务器 CPU（如 v6e1 / G4 / H100）全部归入 `p_cores`，`e_cores` 为空元组。
    """
    if affinity_override is not None:
        raw_ids = sorted({int(c) for c in affinity_override if int(c) >= 0})
    elif hasattr(os, "sched_getaffinity"):
        try:
            aff = os.sched_getaffinity(0)
            raw_ids = sorted(int(c) for c in aff) if aff else list(range(os.cpu_count() or 1))
        except OSError:
            raw_ids = list(range(os.cpu_count() or 1))
    else:
        raw_ids = list(range(os.cpu_count() or 1))

    if not raw_ids:
        raw_ids = [0]

    caps = {cid: _cpu_perf_metric(cid) for cid in raw_ids}
    # 按 (SMT 主线程优先, 容量降序, 核编号升序) 排列后截断至 cgroup 配额
    ranked = sorted(
        raw_ids,
        key=lambda c: (_cpu_primary_sibling_key(c)[0], -caps[c], c),
    )
    if affinity_override is None:
        quota = _detect_cgroup_cpu_quota()
        if quota is not None and quota < len(ranked):
            ranked = ranked[: max(1, quota)]

    max_cap = max(caps[c] for c in ranked)
    min_cap = min(caps[c] for c in ranked)
    if min_cap < max_cap:
        p_list = tuple(c for c in ranked if caps[c] == max_cap)
        e_list = tuple(c for c in ranked if caps[c] < max_cap)
    else:
        p_list = tuple(ranked)
        e_list = ()
    ordered = p_list + e_list
    return ordered, p_list, e_list


def detect_available_cores() -> int:
    """探测当前进程真实可用核数（同时尊重 `os.sched_getaffinity` 与 cgroup v1/v2 CPU 配额）。"""
    ordered, _, _ = detect_physical_p_e_cores()
    return max(1, len(ordered))


def measure_process_rss_gib() -> float:
    """读取 `/proc/self/status` (`VmRSS`) 与自身/子进程 `ru_maxrss` 实测单求解进程峰值内存 GiB。"""
    kib_vals: list[int] = []
    status_txt = _read_text_if_exists(Path("/proc/self/status"))
    if status_txt:
        for line in status_txt.splitlines():
            if line.startswith("VmRSS:") or line.startswith("VmHWM:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    kib_vals.append(int(parts[1]))
    for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN):
        try:
            ru = resource.getrusage(who)
            if ru.ru_maxrss > 0:
                kib_vals.append(int(ru.ru_maxrss))
        except (OSError, ValueError):
            pass
    if not kib_vals:
        return 0.0
    return max(kib_vals) / _KIB_PER_GIB


def _parse_mem_env_gib(raw: str) -> float | None:
    s = raw.strip().upper()
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?)(?:I?B)?", s)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2)
    scale = {
        "": 1.0 / _BYTES_PER_GIB,
        "K": 1.0 / _KIB_PER_GIB,
        "M": 1.0 / 1024.0,
        "G": 1.0,
        "T": 1024.0,
        "P": _KIB_PER_GIB,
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
            candidates.append(chosen_kb / _KIB_PER_GIB)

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
                    candidates.append(b_val / _BYTES_PER_GIB)
            if cur.resolve() == cg_root or cur.parent == cur:
                break
            cur = cur.parent

    v1_mem = _read_text_if_exists(Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"))
    if v1_mem and v1_mem.isdigit():
        b_val = int(v1_mem)
        if 0 < b_val < sentinel_bytes:
            candidates.append(b_val / _BYTES_PER_GIB)

    if not candidates:
        return 1.0
    return round(max(0.5, min(candidates)), 3)


def _structural_max_slots() -> int:
    try:
        from . import spec as _spec_mod
        for attr in ("K_MAX_PARTITIONS", "DEFAULT_K_MAX", "K_MAX_SLOTS"):
            val = getattr(_spec_mod, attr, None)
            if isinstance(val, int) and val >= 2:
                return val
    except Exception:
        pass
    return _STRUCTURAL_PARTITION_SLOTS


def is_atomic_leaf(q: dict[str, Any]) -> bool:
    """判定子块契约是否为一步直解的原子叶（`n_units <= C_LEAF_MAX` 且满足 `F_MIN_HONEST`，或不可再几何切分）。"""
    qn = normalize_contract(q)
    total_machines = sum(int(v) for v in (qn.get("规格") or {}).values())
    total_units = total_machines + len(qn.get("成品箱") or [])
    w, h = int(qn["框"][2]), int(qn["框"][3])
    if total_machines < _MIN_PARTITION_SLOTS or (w * h < _MIN_PARTITION_SLOTS):
        return True
    if total_units > C_LEAF_MAX:
        return False
    if total_machines <= _N_ZERO_SURV_MACHINES:
        return True
    nf = int(compute_true_net_free(qn)["net_free"])
    return total_machines < len(F_MIN_HONEST) and nf >= int(F_MIN_HONEST[total_machines])


def estimate_composite_leaf_count(q: dict[str, Any]) -> int:
    """基于 `C_LEAF_MAX` 与 `F_MIN_HONEST` 零赤字叶量子求复合子树在下一层展开的诚实原子叶数 `k_i`（0 魔数）。"""
    if is_atomic_leaf(q):
        return 1
    qn = normalize_contract(q)
    m_mach = sum(int(v) for v in (qn.get("规格") or {}).values())
    n_units = m_mach + len(qn.get("成品箱") or [])
    k_max = _structural_max_slots()
    k_cap = max(_MIN_PARTITION_SLOTS, (n_units + C_LEAF_MAX - 1) // C_LEAF_MAX)
    k_honest = min(
        k_max,
        (m_mach + _N_ZERO_SURV_MACHINES - 1) // max(1, _N_ZERO_SURV_MACHINES),
    )
    return max(k_cap, k_honest)


def composite_frontier_core_demand(q: dict[str, Any]) -> int:
    """计算子块内在叶前沿异构竞速核需求：原子叶为 3 核（E3 三路），复合子树为 `D_i = 3 * k_i` 核。"""
    return _E3_HYBRID_RACE_WAYS * estimate_composite_leaf_count(q)


def _plan_wave_slot_allocations(
    cand_indices: Sequence[int],
    q_list: Sequence[dict[str, Any]],
    avail_tokens: int,
    lane_capacity: int,
    *,
    has_composite: bool,
    allow_under_quantum_single: bool,
) -> list[int]:
    """规划当前波次可并发启动的前缀子块数与各槽分核数（原子叶全铺 S4；复合子树按 `min(C_lane, D_i)` 集中喂核）。"""
    if not cand_indices or avail_tokens <= 0:
        return []
    if not has_composite:
        p = max(1, min(avail_tokens, len(cand_indices)))
        base_q, rem_q = divmod(avail_tokens, p)
        return [base_q + (1 if s < rem_q else 0) for s in range(p)]

    cap = max(1, int(lane_capacity))
    reqs = [min(cap, composite_frontier_core_demand(q_list[bi])) for bi in cand_indices]
    p = 0
    acc = 0
    for r_val in reqs:
        if acc + r_val <= avail_tokens:
            acc += r_val
            p += 1
        else:
            break
    if p == 0:
        return [avail_tokens] if allow_under_quantum_single else []
    if p == 1:
        return [avail_tokens]
    alloc = list(reqs[:p])
    surplus = avail_tokens - sum(alloc)
    for s in range(surplus):
        alloc[s % p] += 1
    return alloc


def _distribute_tokens_by_quotas(
    tokens_pool: Sequence[int | None], quotas: Sequence[int]
) -> tuple[list[list[int | None]], list[int | None]]:
    """将已按 P 核优先排好序的核令牌按 `quotas` 轮转交错装桶，保证各并发槽对称均衡获得物理 P/E 核。"""
    p = len(quotas)
    total_take = min(len(tokens_pool), sum(quotas))
    buckets: list[list[int | None]] = [[] for _ in range(p)]
    if p == 0 or total_take <= 0:
        return buckets, list(tokens_pool)
    cursor = 0
    for tok in tokens_pool[:total_take]:
        while len(buckets[cursor]) >= quotas[cursor]:
            cursor = (cursor + 1) % p
        buckets[cursor].append(tok)
        cursor = (cursor + 1) % p
    return buckets, list(tokens_pool[total_take:])


def _count_planned_waves(
    indices_seq: Sequence[int],
    q_list: Sequence[dict[str, Any]],
    total_tokens: int,
    *,
    has_composite: bool,
) -> int:
    if not indices_seq:
        return 0
    if not has_composite:
        par = max(1, min(total_tokens, len(indices_seq)))
        return (len(indices_seq) + par - 1) // par
    waves_cnt = 0
    pos = 0
    n_items = len(indices_seq)
    while pos < n_items:
        alloc = _plan_wave_slot_allocations(
            indices_seq[pos:],
            q_list,
            total_tokens,
            total_tokens,
            has_composite=True,
            allow_under_quantum_single=True,
        )
        pos += max(1, len(alloc))
        waves_cnt += 1
    return max(1, waves_cnt)


def _compute_block_rho(q: dict[str, Any]) -> float:
    """计算子块真实净余量率 `rho = net_free / area`（优先委托 `spec.compute_true_net_free`）。"""
    try:
        from .spec import compute_true_net_free
        out = compute_true_net_free(q)
        return float(out["net_free"]) / float(max(1, int(out["area"])))
    except Exception:
        pass

    qn = normalize_contract(q)
    x0, y0, w, h = (int(v) for v in qn["框"])
    w_root, h_root = (int(v) for v in qn["根框"])
    area = max(1, w * h)
    a_mach_box = machine_body_area(qn, include_boxes=True)
    a_fixed = 0
    if qn.get("核心") is not None:
        a_fixed += UNIT_SIZES["协议核心"][0] * UNIT_SIZES["协议核心"][1]
    a_fixed += (UNIT_SIZES["仓库取货口"][0] * UNIT_SIZES["仓库取货口"][1]) * len(qn.get("墙口") or [])
    for rx, ry, rw, rh in qn.get("空地") or []:
        a_fixed += int(rw) * int(rh)

    br = qn["边界规则"]
    direct_mode = str(br["direct_mode"])
    direct_out = direct_mode in ("out_only", "both")
    direct_in = direct_mode == "both"
    half_three = bool(br["half_leaf_three_way"])

    s_need = 0
    r_need = 0
    for sname, cnt in qn["规格"].items():
        if int(cnt) <= 0:
            continue
        srow = SPECS[sname]
        in_ports = sum(len(qs_r) for _, _, qs_r in srow["进货"])
        out_ports = sum(len(qs_r) for _, _, qs_r in srow["出货"])
        r_need += int(cnt) * in_ports
        s_need += int(cnt) * out_ports
    for box in qn["成品箱"]:
        r_need += min(BOX_MAX_INLETS, max(1, len(box.get("带") or [])))
    if qn.get("核心") is not None:
        c = qn["核心"]
        s_need += min(CORE_OUTLET_TOTAL, sum(n for _, _, n in parse_core_ores(c.get("出矿") or [])))
        r_need += min(CORE_INLET_TOTAL, len(parse_core_sinks(c.get("收货") or [])))

    quota = qn.get("墙口配额")
    if isinstance(quota, dict):
        active_walls = sum(int(v) for v in quota.values() if int(v) > 0)
    else:
        active_walls = sum(1 for wp in (qn.get("墙口") or []) if wp.get("矿") in ORES)
    if active_walls > 0 and not (direct_out and (w == 1 or h == 1)):
        s_need += active_walls

    pins = qn.get("过界带") or []
    in_pins = sum(1 for p in pins if p["向"] == "进")
    out_pins = len(pins) - in_pins
    if direct_in:
        r_need = max(0, r_need - in_pins)
    else:
        s_need += in_pins
    if direct_out:
        s_need = max(0, s_need - out_pins)
    else:
        r_need += out_pins

    t_min = max((s_need + r_need + 3) // 4, (s_need + 2) // 3, (r_need + 2) // 3)
    pmode = str(qn["供电"]["mode"])
    is_closed_root = ([x0, y0, w, h] == [0, 0, w_root, h_root]) and not pins
    pole_min = (
        UNIT_SIZES["供电桩"][0] * UNIT_SIZES["供电桩"][1]
        if (pmode == "self_contained" and is_closed_root and a_mach_box > 0 and not qn["供电"].get("fixed_poles"))
        else 0
    )
    net_free = area - (a_mach_box + a_fixed + t_min + pole_min)
    return net_free / float(area)


@dataclass(frozen=True)
class HardwareProfile:
    """单节点异构 P/E 核与实测内存并发配核画像：严格满足 `portfolio_lanes * subblock_pool_workers * threads_per_leaf <= total_cores`。"""

    total_cores: int
    mem_gib: float
    portfolio_lanes: int
    subblock_pool_workers: int
    threads_per_leaf: int
    allowed_cores: tuple[int, ...] = ()
    p_cores: tuple[int, ...] = ()
    e_cores: tuple[int, ...] = ()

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

    def lane_core_slices(self) -> list[tuple[int, ...]]:
        """将物理 P/E 核对称交错切分为 `portfolio_lanes` 条互不重叠的车道核列表。"""
        n_lanes = self.portfolio_lanes
        cap_per_lane = self.cores_per_lane
        if not self.allowed_cores:
            return [() for _ in range(n_lanes)]
        p_src = list(self.p_cores) if self.p_cores else list(self.allowed_cores)
        p_set = set(p_src)
        e_src = [c for c in self.allowed_cores if c not in p_set]
        buckets: list[list[int]] = [[] for _ in range(n_lanes)]
        for idx_p, cid in enumerate(p_src):
            lane = idx_p % n_lanes
            if len(buckets[lane]) < cap_per_lane:
                buckets[lane].append(cid)
        for idx_e, cid in enumerate(e_src):
            lane = idx_e % n_lanes
            if len(buckets[lane]) < cap_per_lane:
                buckets[lane].append(cid)
        return [tuple(b) for b in buckets]

    def for_single_lane(self, lane_index: int = 0) -> "HardwareProfile":
        """投影出单条车道的独立 `HardwareProfile`（供车道子进程内部 S4 弹性铺核使用）。"""
        if self.portfolio_lanes == 1:
            return self
        c_lane = self.cores_per_lane
        slices = self.lane_core_slices()
        l_cores = slices[lane_index % len(slices)] if slices else ()
        p_set = set(self.p_cores)
        l_p = tuple(c for c in l_cores if c in p_set) or l_cores
        l_e = tuple(c for c in l_cores if c not in set(l_p))
        pool = max(1, min(self.subblock_pool_workers, c_lane))
        th = max(1, c_lane // pool)
        return HardwareProfile(
            total_cores=c_lane,
            mem_gib=round(max(0.5, self.mem_gib / self.portfolio_lanes), 3),
            portfolio_lanes=1,
            subblock_pool_workers=pool,
            threads_per_leaf=th,
            allowed_cores=l_cores,
            p_cores=l_p,
            e_cores=l_e,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_cores": self.total_cores,
            "mem_gib": self.mem_gib,
            "portfolio_lanes": self.portfolio_lanes,
            "subblock_pool_workers": self.subblock_pool_workers,
            "threads_per_leaf": self.threads_per_leaf,
            "p_cores": list(self.p_cores),
            "e_cores": list(self.e_cores),
        }

    def plan_batch(
        self, num_tasks: int, q_list: Sequence[dict[str, Any]] | None = None
    ) -> tuple[int, int, int]:
        """对 `num_tasks` 个同层待解子块规划 `(并发进程数, 单子块基准核数, 波次数)`（原子叶 S4 全铺；复合子树集中喂核）。"""
        lane_budget = self.cores_per_lane
        if q_list is not None and len(q_list) > 0:
            ordered = sorted(
                range(len(q_list)),
                key=lambda i: (_compute_block_rho(q_list[i]), i),
            )
            has_comp = any(not is_atomic_leaf(q_list[i]) for i in ordered)
            if has_comp:
                alloc0 = _plan_wave_slot_allocations(
                    ordered,
                    q_list,
                    lane_budget,
                    lane_budget,
                    has_composite=True,
                    allow_under_quantum_single=True,
                )
                par = max(1, len(alloc0))
                leaf_th = max(1, lane_budget // par)
                while self.portfolio_lanes * par * leaf_th > self.total_cores and leaf_th > 1:
                    leaf_th -= 1
                waves = _count_planned_waves(
                    ordered, q_list, lane_budget, has_composite=True
                )
                return par, leaf_th, waves
        n = max(1, int(num_tasks))
        par = max(1, min(lane_budget, n))
        leaf_th = max(1, lane_budget // par)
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
        target_m: int | None = None,
        enable_portfolio: bool = True,
        affinity_cores: Collection[int] | None = None,
    ) -> "HardwareProfile":
        """基于真实亲和性 P/E 核与 `/proc` 实测进程 RSS 弹性计算无超卖并发配比（0 硬编码核数/内存阶梯）。"""
        host_ordered, host_p, host_e = detect_physical_p_e_cores(affinity_cores)
        cores = max(1, int(total_workers)) if total_workers is not None else max(1, len(host_ordered))
        mem = max(0.5, float(mem_gib)) if mem_gib is not None else detect_available_mem_gib()

        if cores <= len(host_ordered):
            sel_allowed = host_ordered[:cores]
            p_set = set(host_p)
            sel_p = tuple(c for c in sel_allowed if c in p_set)
            sel_e = tuple(c for c in sel_allowed if c not in p_set)
            if not sel_p:
                sel_p = sel_allowed
                sel_e = ()
        else:
            sel_allowed = ()
            sel_p = ()
            sel_e = ()

        obs_rss = measure_process_rss_gib()
        max_procs_by_mem = cores if obs_rss <= 0.0 else max(1, int(mem // obs_rss))
        eff_token_cap = max(1, min(cores, max_procs_by_mem))

        k_slots = max(1, int(target_m)) if target_m is not None else _structural_max_slots()
        # 每条完整多核车道对应 k_slots 个并发子块槽各配 >= 2 核（2 * k_slots 核/车道）
        full_lane_unit = 2 * k_slots

        if portfolio_lanes is not None:
            lanes = max(1, min(int(portfolio_lanes), eff_token_cap))
        elif not enable_portfolio:
            lanes = 1
        else:
            lanes = max(1, eff_token_cap // full_lane_unit)

        lane_cores = max(1, cores // lanes)
        lane_mem_procs = max(1, max_procs_by_mem // lanes)

        if subblock_pool_workers is not None:
            pool = max(1, min(int(subblock_pool_workers), lane_cores, lane_mem_procs))
        elif threads_per_leaf is not None and int(threads_per_leaf) >= 1:
            max_pool_for_th = max(1, lane_cores // int(threads_per_leaf))
            pool = max(1, min(k_slots, max_pool_for_th, lane_mem_procs))
        else:
            pool = max(1, min(lane_cores, k_slots, lane_mem_procs))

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
            allowed_cores=sel_allowed,
            p_cores=sel_p,
            e_cores=sel_e,
        )


def is_multiprocess_safe_callable(fn: Callable[..., Any]) -> bool:
    """判定目标函数是否可安全在独立子进程中执行（默认生产 `leaf.solve_leaf` 及顶层函数为 True，局部闭包测试桩为 False）。"""
    if fn is _default_solve_leaf or getattr(fn, "_multiprocess_safe", False):
        return True
    qual = getattr(fn, "__qualname__", "<locals>")
    return "<locals>" not in str(qual)


def _callable_accepts_core_ids(fn: Callable[..., Any]) -> bool:
    if fn is _default_solve_leaf:
        return True
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for p in sig.parameters.values():
        if p.name == "core_ids" or p.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return False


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
    proc.join(timeout=0.1)
    if proc.is_alive():
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        proc.join(timeout=0.1)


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
    assigned_cores: list[int],
    worker_threads: int,
    pass_core_ids: bool,
    slot_tmpdir: str,
    expected_ppid: int,
) -> None:
    """独立子进程执行体：绑定分配物理核并自建进程组，支持毫秒级整组回收。"""
    _install_worker_lifecycle_guards(expected_ppid, trap_sigterm=False)
    os.environ["TMPDIR"] = slot_tmpdir
    t_w0 = monotonic()
    if assigned_cores and hasattr(os, "sched_setaffinity"):
        try:
            cur_aff = os.sched_getaffinity(0)
            valid_c = {int(c) for c in assigned_cores if int(c) in cur_aff}
            if valid_c:
                os.sched_setaffinity(0, valid_c)
        except OSError:
            pass
    try:
        Path(slot_tmpdir).mkdir(parents=True, exist_ok=True)
        kwargs: dict[str, Any] = {
            "max_witnesses": max_witnesses,
            "workers": worker_threads,
        }
        if pass_core_ids and assigned_cores:
            kwargs["core_ids"] = list(assigned_cores)
        res = solve_fn(sub_q, budget_s, **kwargs)
        conn.send(("ok", idx, os.getpid(), res, monotonic() - t_w0))
    except BaseException as exc:
        try:
            conn.send(("err", idx, os.getpid(), f"{type(exc).__name__}: {exc}", monotonic() - t_w0))
        except BaseException:
            pass
    finally:
        try:
            conn.close()
        except BaseException:
            pass


@dataclass
class SubblockBatchOutcome:
    """同层子块弹性并行求解批次结果（携带波次预算、Booster 增援次数、单块观测耗时与 INFEASIBLE/UNKNOWN 早停统计）。"""

    results: dict[int, Any] = field(default_factory=dict)
    cancelled_early: bool = False
    trigger_infeasible_idx: int | None = None
    trigger_unknown_idx: int | None = None
    cancelled_indices: list[int] = field(default_factory=list)
    waves: int = 1
    parallel_workers: int = 1
    threads_per_leaf: int = 1
    per_block_budget_s: float = 0.0
    worker_pids: set[int] = field(default_factory=set)
    used_multiprocess: bool = False
    boosters_launched: int = 0
    block_obs_s: dict[int, float] = field(default_factory=dict)
    elapsed_s: float = 0.0

    @property
    def parallel_slots(self) -> int:
        return self.parallel_workers


BatchSubblockOutcome = SubblockBatchOutcome


def execute_subblock_batch(
    indices: Sequence[int],
    q_list: Sequence[dict[str, Any]],
    *,
    stage_budget_s: float,
    deadline: float,
    hw: HardwareProfile,
    solve_leaf_fn: Callable[..., Any],
    max_witnesses: int = 1,
    cancel_on_infeasible: bool = True,
    cancel_on_unknown: bool = False,
    force_multiprocess: bool = False,
    per_block_budget_s: float | None = None,
    per_block_budget_fn: Callable[[int, dict[str, Any], float], float] | None = None,
    lane_cores: Sequence[int] | None = None,
    enable_boosters: bool = True,
    allow_composite_concentration: bool = True,
) -> SubblockBatchOutcome:
    """树形前沿配核调度器：原子叶层执行 `S4_ElasticAllSiblings_TightestFirst` 全铺竞速；复合子树层按 `min(C_lane, D_i)` 集中喂核并支持 AND 兄弟 `UNKNOWN` 早停。"""
    t_batch0 = monotonic()
    idx_list = [int(i) for i in indices]
    if not idx_list:
        return SubblockBatchOutcome()

    # 解析当前车道可用核令牌（P 核在前，E 核在后）
    if lane_cores is not None and len(lane_cores) > 0:
        ordered_c, _, _ = detect_physical_p_e_cores(lane_cores)
        core_tokens: list[int | None] = [int(c) for c in ordered_c]
    elif hw.allowed_cores and len(hw.allowed_cores) >= hw.cores_per_lane:
        slice0 = hw.lane_core_slices()[0]
        core_tokens = [int(c) for c in slice0]
    else:
        core_tokens = [None] * max(1, hw.cores_per_lane)

    total_tokens = max(1, len(core_tokens))

    # 按真净余量率 rho 升序（最紧 Fail-First）排列全部待解兄弟块
    rho_cache: dict[int, float] = {idx: _compute_block_rho(q_list[idx]) for idx in idx_list}
    ordered_indices = sorted(idx_list, key=lambda idx: (rho_cache[idx], idx))
    has_composite = bool(allow_composite_concentration) and any(
        not is_atomic_leaf(q_list[idx]) for idx in ordered_indices
    )

    init_alloc_pre = _plan_wave_slot_allocations(
        ordered_indices,
        q_list,
        total_tokens,
        total_tokens,
        has_composite=has_composite,
        allow_under_quantum_single=True,
    )
    par_init = max(1, len(init_alloc_pre))
    waves = _count_planned_waves(
        ordered_indices, q_list, total_tokens, has_composite=has_composite
    )
    base_leaf_th = max(1, total_tokens // par_init)
    per_block_s = (
        max(0.0, float(per_block_budget_s))
        if per_block_budget_s is not None
        else (float(stage_budget_s) / float(max(1, waves)))
    )

    eff_budgets: dict[int, float] = {}
    runnable_indices: list[int] = []
    pre_results: dict[int, Any] = {}
    for idx in ordered_indices:
        eb = (
            float(per_block_budget_fn(idx, q_list[idx], per_block_s))
            if per_block_budget_fn is not None
            else per_block_s
        )
        eff_budgets[idx] = eb
        if eb <= 0.0:
            pre_results[idx] = _QuickProbeUnknown()
        else:
            runnable_indices.append(idx)

    if not runnable_indices:
        return SubblockBatchOutcome(
            results=pre_results,
            waves=0,
            parallel_workers=par_init,
            threads_per_leaf=base_leaf_th,
            per_block_budget_s=0.0,
            worker_pids={os.getpid()},
            used_multiprocess=False,
            elapsed_s=round(monotonic() - t_batch0, 4),
        )

    has_composite = bool(allow_composite_concentration) and any(
        not is_atomic_leaf(q_list[idx]) for idx in runnable_indices
    )
    init_quotas = _plan_wave_slot_allocations(
        runnable_indices,
        q_list,
        total_tokens,
        total_tokens,
        has_composite=has_composite,
        allow_under_quantum_single=True,
    )
    par_init = max(1, len(init_quotas))
    waves = _count_planned_waves(
        runnable_indices, q_list, total_tokens, has_composite=has_composite
    )
    base_leaf_th = max(1, total_tokens // par_init)
    per_block_s = (
        max(0.0, float(per_block_budget_s))
        if per_block_budget_s is not None
        else (float(stage_budget_s) / float(max(1, waves)))
    )
    for idx in runnable_indices:
        eff_budgets[idx] = (
            float(per_block_budget_fn(idx, q_list[idx], per_block_s))
            if per_block_budget_fn is not None
            else per_block_s
        )
    reported_per_block_s = max(eff_budgets.values()) if eff_budgets else per_block_s
    pass_core_ids = _callable_accepts_core_ids(solve_leaf_fn)

    can_mp = force_multiprocess or is_multiprocess_safe_callable(solve_leaf_fn)
    has_fork = "fork" in multiprocessing.get_all_start_methods()

    if not (can_mp and has_fork):
        results: dict[int, Any] = dict(pre_results)
        block_obs_s: dict[int, float] = {}
        cancelled_early = False
        trigger_idx: int | None = None
        trigger_unk_idx: int | None = None
        cancelled_rest: list[int] = []
        for pos, idx in enumerate(runnable_indices):
            rem_wall = deadline - monotonic()
            if rem_wall <= 0.0 and results:
                results[idx] = _QuickProbeUnknown()
                if cancel_on_unknown:
                    cancelled_early = pos + 1 < len(runnable_indices)
                    trigger_unk_idx = idx
                    cancelled_rest = runnable_indices[pos + 1 :]
                    break
                continue
            bud = min(eff_budgets[idx], max(0.0, rem_wall)) if rem_wall > 0.0 else eff_budgets[idx]
            if bud <= 0.0:
                results[idx] = _QuickProbeUnknown()
                if cancel_on_unknown:
                    cancelled_early = pos + 1 < len(runnable_indices)
                    trigger_unk_idx = idx
                    cancelled_rest = runnable_indices[pos + 1 :]
                    break
                continue
            t_i0 = monotonic()
            res = solve_leaf_fn(
                q_list[idx], bud, max_witnesses=max_witnesses, workers=base_leaf_th
            )
            block_obs_s[idx] = round(monotonic() - t_i0, 4)
            results[idx] = res
            if cancel_on_infeasible and getattr(res, "proven_infeasible", False):
                cancelled_early = pos + 1 < len(runnable_indices)
                trigger_idx = idx
                cancelled_rest = runnable_indices[pos + 1 :]
                break
            if (
                cancel_on_unknown
                and getattr(res, "status", "UNKNOWN") == "UNKNOWN"
                and not getattr(res, "proven_infeasible", False)
            ):
                cancelled_early = pos + 1 < len(runnable_indices)
                trigger_unk_idx = idx
                cancelled_rest = runnable_indices[pos + 1 :]
                break
        return SubblockBatchOutcome(
            results=results,
            cancelled_early=cancelled_early,
            trigger_infeasible_idx=trigger_idx,
            trigger_unknown_idx=trigger_unk_idx,
            cancelled_indices=cancelled_rest,
            waves=waves,
            parallel_workers=par_init,
            threads_per_leaf=base_leaf_th,
            per_block_budget_s=reported_per_block_s,
            worker_pids={os.getpid()},
            used_multiprocess=False,
            boosters_launched=0,
            block_obs_s=block_obs_s,
            elapsed_s=round(monotonic() - t_batch0, 4),
        )

    mp_ctx = multiprocessing.get_context("fork")
    results = dict(pre_results)
    block_obs_s = {}
    worker_pids: set[int] = set()
    cancelled_early = False
    trigger_idx = None
    trigger_unk_idx = None
    cancelled_indices: list[int] = []
    boosters_launched = 0
    boosted_blocks: set[int] = set()
    feasible_obs_times: list[float] = []

    # t=0: 按最紧优先及各槽配额交错分配物理 P/E 核令牌（原子叶全铺；复合子树集中喂满 min(C_lane, D_i) 核）
    init_token_buckets, leftover_init = _distribute_tokens_by_quotas(
        core_tokens, init_quotas
    )

    pending = list(runnable_indices[par_init:])
    free_tokens: list[int | None] = list(leftover_init)
    # active: r_conn -> (block_idx, assigned_tokens, proc, is_booster)
    active: dict[Connection, tuple[int, list[int | None], multiprocessing.Process, bool]] = {}
    parent_pid = os.getpid()
    spawn_seq = 0

    tmp_root = safe_tmpdir()
    with TemporaryDirectory(prefix="subpool-", dir=str(tmp_root)) as batch_td:
        batch_tmp = Path(batch_td)

        def _spawn_worker(b_idx: int, tokens_use: list[int | None], is_booster: bool) -> bool:
            nonlocal spawn_seq
            if not tokens_use:
                return False
            rem_wall = deadline - monotonic()
            if rem_wall <= 0.0 and (results or is_booster):
                return False
            eb = eff_budgets[b_idx]
            if eb <= 0.0:
                if b_idx not in results:
                    results[b_idx] = _QuickProbeUnknown()
                return False
            bud = min(eb, rem_wall) if rem_wall > 0.0 else eb
            if bud <= 0.0:
                return False
            spawn_seq += 1
            real_c = [int(c) for c in tokens_use if c is not None]
            n_th = max(1, len(tokens_use))
            r_conn, w_conn = mp_ctx.Pipe(duplex=False)
            tag = "bst" if is_booster else "pri"
            slot_dir = str(batch_tmp / f"b_{b_idx}_{tag}_{spawn_seq}")
            proc = mp_ctx.Process(
                target=_child_subblock_entry,
                args=(
                    w_conn,
                    solve_leaf_fn,
                    b_idx,
                    q_list[b_idx],
                    bud,
                    int(max_witnesses),
                    real_c,
                    n_th,
                    pass_core_ids,
                    slot_dir,
                    parent_pid,
                ),
                daemon=False,
            )
            proc.start()
            w_conn.close()
            active[r_conn] = (b_idx, list(tokens_use), proc, is_booster)
            if proc.pid is not None:
                worker_pids.add(int(proc.pid))
            return True

        try:
            for slot_pos in range(par_init):
                bi = runnable_indices[slot_pos]
                toks = init_token_buckets[slot_pos]
                if not _spawn_worker(bi, toks, is_booster=False):
                    free_tokens.extend(toks)

            while active:
                ready_conns = wait_connections(list(active.keys()), timeout=0.03)
                for r_conn in ready_conns:
                    if r_conn not in active:
                        continue
                    b_idx, used_toks, proc, _ = active.pop(r_conn)
                    free_tokens.extend(used_toks)
                    msg = None
                    try:
                        if r_conn.poll():
                            msg = r_conn.recv()
                    except EOFError:
                        msg = None
                    finally:
                        r_conn.close()
                    proc.join(timeout=0.08)
                    if proc.is_alive():
                        _terminate_process_group(proc)

                    if b_idx in results:
                        continue

                    if isinstance(msg, tuple) and len(msg) == 5 and msg[0] == "ok":
                        _, ret_idx, c_pid, leaf_res, obs_dt = msg
                        ret_i = int(ret_idx)
                        worker_pids.add(int(c_pid))
                        twin_running = any(act_b == ret_i for act_b, _, _, _ in active.values())
                        if (
                            getattr(leaf_res, "status", "UNKNOWN") == "UNKNOWN"
                            and twin_running
                            and monotonic() < deadline
                        ):
                            continue

                        results[ret_i] = leaf_res
                        block_obs_s[ret_i] = round(float(obs_dt), 4)
                        if getattr(leaf_res, "status", "") == "FEASIBLE":
                            feasible_obs_times.append(float(obs_dt))

                        # 回收同一块仍在跑的原进程/增援进程并归还其核令牌
                        for dup_conn, (dup_b, dup_toks, dup_proc, _) in list(active.items()):
                            if dup_b == ret_i:
                                active.pop(dup_conn, None)
                                _terminate_process_group(dup_proc)
                                try:
                                    dup_conn.close()
                                except OSError:
                                    pass
                                free_tokens.extend(dup_toks)

                        is_infeas_kill = cancel_on_infeasible and bool(
                            getattr(leaf_res, "proven_infeasible", False)
                        )
                        is_unknown_kill = (
                            cancel_on_unknown
                            and getattr(leaf_res, "status", "UNKNOWN") == "UNKNOWN"
                            and not bool(getattr(leaf_res, "proven_infeasible", False))
                        )
                        if is_infeas_kill or is_unknown_kill:
                            if is_infeas_kill:
                                trigger_idx = ret_i
                            else:
                                trigger_unk_idx = ret_i
                            in_flight = sorted(
                                {i_a for i_a, _, _, _ in active.values() if i_a not in results}
                            )
                            cancelled_indices = in_flight + [p_i for p_i in pending if p_i not in results]
                            cancelled_early = bool(cancelled_indices)
                            for rem_conn, (_, _, rem_proc, _) in list(active.items()):
                                _terminate_process_group(rem_proc)
                                try:
                                    rem_conn.close()
                                except OSError:
                                    pass
                            active.clear()
                            pending.clear()
                            break
                    elif isinstance(msg, tuple) and len(msg) == 5 and msg[0] == "err":
                        raise RuntimeError(f"子块进程 {b_idx} 执行异常: {msg[3]}")

                if trigger_idx is not None or trigger_unk_idx is not None:
                    break

                # 清理意外退出的无消息子进程并回收核令牌
                for r_conn, (b_idx, used_toks, proc, _) in list(active.items()):
                    if not proc.is_alive() and not r_conn.poll():
                        active.pop(r_conn, None)
                        free_tokens.extend(used_toks)
                        try:
                            r_conn.close()
                        except OSError:
                            pass
                        proc.join(timeout=0.05)

                # 优先将空闲核按 P 核优先排序
                p_ref = set(hw.p_cores)
                free_tokens.sort(
                    key=lambda c: (0 if (c is not None and c in p_ref) else 1, c if c is not None else 0)
                )

                # 1) 待启动波次补位（复合子树必须攒够 min(C_lane, D_i) 或当前已无在途进程时才满血启动，绝不零星饿核启动）
                if pending and free_tokens:
                    rep_quotas = _plan_wave_slot_allocations(
                        pending,
                        q_list,
                        len(free_tokens),
                        total_tokens,
                        has_composite=has_composite,
                        allow_under_quantum_single=(not active),
                    )
                    if rep_quotas:
                        rep_buckets, free_tokens = _distribute_tokens_by_quotas(
                            free_tokens, rep_quotas
                        )
                        launched_n = 0
                        for slot_i, give_toks in enumerate(rep_buckets):
                            nxt_idx = pending[slot_i]
                            if _spawn_worker(nxt_idx, give_toks, is_booster=False):
                                launched_n += 1
                            else:
                                free_tokens.extend(give_toks)
                                break
                        del pending[:launched_n]
                        for unlaunched_toks in rep_buckets[launched_n:]:
                            free_tokens.extend(unlaunched_toks)

                # 2) 零进度损失弹性阶梯 Booster：不依赖 feasible_obs_times，只要无排队块、空闲核 >= 2 且距 deadline 有余量，
                #    即为当前最缺核/最紧在途块派生（或合并旧小核增援翻倍升级）>= 2 倍核数的高核 Booster 竞速！
                if (
                    enable_boosters
                    and not pending
                    and len(free_tokens) >= 2
                    and (deadline - monotonic()) > 0.05
                ):
                    best_cand: tuple[int, int, int, list[Connection]] | None = None
                    for pos_r, bi in enumerate(runnable_indices):
                        if bi in results or eff_budgets.get(bi, 0.0) <= 0.0:
                            continue
                        bi_entries = [
                            (rc, toks, is_b)
                            for rc, (act_b, toks, _, is_b) in active.items()
                            if act_b == bi
                        ]
                        if not bi_entries:
                            continue
                        cur_max_cores = max(1, max(len(toks) for _, toks, _ in bi_entries))
                        old_bst_conns = [rc for rc, _, is_b in bi_entries if is_b]
                        reclaim_cores = sum(len(active[rc][1]) for rc in old_bst_conns)
                        potential_cores = len(free_tokens) + reclaim_cores
                        if potential_cores >= 2 * cur_max_cores:
                            cand_key = (cur_max_cores, pos_r, bi, old_bst_conns)
                            if best_cand is None or cand_key[:2] < best_cand[:2]:
                                best_cand = cand_key

                    if best_cand is not None:
                        _, _, target_bi, old_bst_conns = best_cand
                        for old_rc in old_bst_conns:
                            old_entry = active.pop(old_rc, None)
                            if old_entry is not None:
                                _, old_toks, old_proc, _ = old_entry
                                _terminate_process_group(old_proc)
                                try:
                                    old_rc.close()
                                except OSError:
                                    pass
                                free_tokens.extend(old_toks)
                        free_tokens.sort(
                            key=lambda c: (
                                0 if (c is not None and c in p_ref) else 1,
                                c if c is not None else 0,
                            )
                        )
                        bst_toks = list(free_tokens)
                        free_tokens.clear()
                        if _spawn_worker(target_bi, bst_toks, is_booster=True):
                            boosted_blocks.add(target_bi)
                            boosters_launched += 1
                        else:
                            free_tokens.extend(bst_toks)
        finally:
            for r_conn, (_, _, proc, _) in list(active.items()):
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
        trigger_unknown_idx=trigger_unk_idx,
        cancelled_indices=cancelled_indices,
        waves=waves,
        parallel_workers=par_init,
        threads_per_leaf=base_leaf_th,
        per_block_budget_s=reported_per_block_s,
        worker_pids=worker_pids,
        used_multiprocess=True,
        boosters_launched=boosters_launched,
        block_obs_s=block_obs_s,
        elapsed_s=round(monotonic() - t_batch0, 4),
    )


def _is_empty_corridor_contract(qn: dict[str, Any]) -> bool:
    return (
        sum(int(v) for v in (qn.get("规格") or {}).values()) == 0
        and len(qn.get("成品箱") or []) == 0
        and qn.get("核心") is None
        and len(qn.get("墙口") or []) == 0
    )


def _is_empty_corridor_witness_record(rec: dict[str, Any]) -> bool:
    if sum(int(v) for v in (rec.get("specs") or {}).values()) > 0:
        return False
    if len(rec.get("boxes") or []) > 0:
        return False
    cons = ((rec.get("witness") or {}).get("manifest") or {}).get("施工") or []
    for piece in cons:
        kind = piece.get("种类")
        k0 = kind[0] if isinstance(kind, list) and kind else str(kind or "")
        if k0 in ("制造", "协议储存箱", "协议核心", "仓库取货口"):
            return False
    return True


def witness_bucket_key(q: dict[str, Any]) -> str:
    """计算子块契约的平移不变规格桶签名（兼容块级 `墙口配额` 与单口固定矿签名）。"""
    qn = normalize_contract(q)
    _, _, w, h = (int(v) for v in qn["框"])
    specs = {k: int(v) for k, v in sorted(qn["规格"].items()) if int(v) > 0}
    payload: dict[str, Any] = {
        "w": w,
        "h": h,
        "specs": specs,
        "boxes": normalize_boxes(qn),
        "walls": extract_local_walls(qn),
        "core": extract_local_core(qn),
        "face": extract_face(qn),
    }
    if isinstance(qn.get("墙口配额"), dict):
        payload["wall_ore_quota"] = [
            int(qn["墙口配额"].get("蓝铁矿", 0)),
            int(qn["墙口配额"].get("源矿", 0)),
        ]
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

    if r_pmode == "relaxed_ignore" and t_pmode != "relaxed_ignore":
        has_powered = bool(q_target["规格"]) or bool(q_target["成品箱"])
        if has_powered and not t_pwr.get("fixed_poles"):
            return None

    # direct_mode 实际顶边兼容性由下方 verify_leaf_contract_in_memory 做逐口权威校验

    wit_data = rec.get("witness")
    if not isinstance(wit_data, dict):
        return None
    rel_pins = wit_data.get("pins") or []
    target_reqs = q_target.get("过界带") or []
    if len(rel_pins) != len(target_reqs):
        return None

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

    infeasible_edge_cost = float(max(tw, th) + 2)
    req_to_wpin: dict[int, tuple[int, int]] = {}
    for tag, r_list in reqs_by_tag.items():
        w_list = w_pins_by_tag[tag]
        if len(r_list) != len(w_list):
            return None
        cost_mat: list[list[float]] = []
        for _, lo, hi in r_list:
            row = [
                0.0 if (lo <= g_coord <= hi) else infeasible_edge_cost
                for _, g_coord in w_list
            ]
            cost_mat.append(row)
        assign = min_cost_bipartite_assign(cost_mat)
        if assign is None:
            return None
        for r_pos, c_pos in enumerate(assign):
            if cost_mat[r_pos][c_pos] >= infeasible_edge_cost:
                return None
            req_idx = r_list[r_pos][0]
            req_to_wpin[req_idx] = w_list[c_pos]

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
    setattr(cand_witness, "witness_id", str(rec.get("id", "")))
    try:
        chk = verify_leaf_contract_in_memory(q_target, cand_witness)
    except Exception:
        return None
    if not chk.get("通过"):
        return None
    return cand_witness


class WitnessHub:
    """跨进程/跨机器平移不变正例见证热共享池（原生支持 `tombstone` 墓碑驱逐与 0 实体空废见证过滤）。"""

    def __init__(
        self,
        *,
        local_jsonl_path: Path | str | None = None,
        shared_jsonl_path: Path | str | None = None,
        shard_id: int | None = None,
        sync_interval_s: float = 0.0,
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
        self.secondary_buckets: dict[tuple[int, int, tuple[tuple[str, int], ...]], list[dict[str, Any]]] = defaultdict(list)
        self.tombstoned_ids: set[str] = set()
        self._shared_exported_ids: set[str] = set()
        self._exported_tombstones: set[str] = set()
        self.stats: dict[str, int] = {
            "published": 0,
            "imported": 0,
            "lookup_hits": 0,
            "lookup_queries": 0,
            "rejected": 0,
            "filtered_empty": 0,
            "tombstones": 0,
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

    @staticmethod
    def _shape_sig(rec_or_q: dict[str, Any], *, is_contract: bool = False) -> tuple[int, int, tuple[tuple[str, int], ...]]:
        if is_contract:
            _, _, w, h = (int(v) for v in rec_or_q["框"])
            specs = tuple((str(k), int(v)) for k, v in sorted(rec_or_q["规格"].items()) if int(v) > 0)
        else:
            w = int(rec_or_q.get("w", 0))
            h = int(rec_or_q.get("h", 0))
            specs = tuple((str(k), int(v)) for k, v in sorted((rec_or_q.get("specs") or {}).items()) if int(v) > 0)
        return (w, h, specs)

    def _apply_tombstone_in_memory(self, target_id: str) -> bool:
        if not target_id:
            return False
        was_new = target_id not in self.tombstoned_ids
        self.tombstoned_ids.add(target_id)
        removed = self.records_by_id.pop(target_id, None)
        if removed is not None:
            bkey = removed.get("bucket_key")
            if isinstance(bkey, str) and bkey in self.buckets:
                self.buckets[bkey] = [r for r in self.buckets[bkey] if r.get("id") != target_id]
            ssig = self._shape_sig(removed, is_contract=False)
            if ssig in self.secondary_buckets:
                self.secondary_buckets[ssig] = [
                    r for r in self.secondary_buckets[ssig] if r.get("id") != target_id
                ]
        if was_new:
            self.stats["tombstones"] += 1
        return was_new or (removed is not None)

    def evict_witness(
        self,
        witness_id: str,
        *,
        reason: str = "",
        coords: Sequence[Sequence[int]] | None = None,
        shard_id: int | None = None,
    ) -> bool:
        """按 `witness_id` 写入跨进程/跨机持久 `tombstone` 墓碑记录并从内存池立即驱逐。"""
        wid = str(witness_id).strip()
        if not wid:
            return False
        changed = self._apply_tombstone_in_memory(wid)
        eff_shard = shard_id if shard_id is not None else self.shard_id
        tomb_payload: dict[str, Any] = {
            "kind": "tombstone",
            "target_id": wid,
            "reason": str(reason),
            "coords": [[int(v) for v in c] for c in (coords or [])],
            "ts": round(time(), 3),
        }
        if eff_shard is not None:
            tomb_payload["shard_id"] = int(eff_shard)
        tomb_payload["id"] = canonical_digest({"kind": "tombstone", "target_id": wid})

        if self.local_jsonl_path is not None and wid not in self._exported_tombstones:
            append_jsonl_durable(self.local_jsonl_path, tomb_payload)
        if self.shared_jsonl_path is not None and wid not in self._exported_tombstones:
            same_file = (
                self.local_jsonl_path is not None
                and self.local_jsonl_path.resolve() == self.shared_jsonl_path.resolve()
            )
            if not same_file:
                append_jsonl_durable(self.shared_jsonl_path, tomb_payload)
        self._exported_tombstones.add(wid)
        return changed

    tombstone_witness = evict_witness

    def evict_matching_witness(
        self,
        q_sub: dict[str, Any],
        witness: Any,
        *,
        reason: str = "",
        coords: Sequence[Sequence[int]] | None = None,
        shard_id: int | None = None,
    ) -> str | None:
        """由肇事子块契约与叶见证定位其 `witness_id`（兼容直接缓存 ID 与平移归一化 ID）并双写墓碑。"""
        evicted_id: str | None = None
        cached_wid = getattr(witness, "witness_id", None)
        if isinstance(cached_wid, str) and cached_wid:
            self.evict_witness(cached_wid, reason=reason, coords=coords, shard_id=shard_id)
            evicted_id = cached_wid
        try:
            qn = normalize_contract(q_sub)
            wid_norm, _, _ = _serialize_relative_witness(qn, witness)
            if wid_norm != evicted_id:
                self.evict_witness(wid_norm, reason=reason, coords=coords, shard_id=shard_id)
                if evicted_id is None:
                    evicted_id = wid_norm
        except Exception:
            pass
        return evicted_id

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

    def _validate_and_index_record(self, rec: dict[str, Any]) -> str:
        """校验并索引单条记录；返回 `'imported' | 'duplicate' | 'tombstone' | 'filtered_empty' | 'rejected'`。"""
        if not isinstance(rec, dict):
            return "rejected"
        if rec.get("kind") == "tombstone":
            target_id = rec.get("target_id")
            if not isinstance(target_id, str) or not target_id.strip():
                return "rejected"
            self._apply_tombstone_in_memory(target_id.strip())
            return "tombstone"

        wid = rec.get("id")
        bkey = rec.get("bucket_key")
        wit_obj = rec.get("witness")
        if (
            not isinstance(wid, str)
            or not isinstance(bkey, str)
            or not isinstance(wit_obj, dict)
        ):
            return "rejected"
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
            return "rejected"
        if wid in self.tombstoned_ids:
            return "tombstone"
        if _is_empty_corridor_witness_record(rec):
            return "filtered_empty"
        if wid in self.records_by_id:
            return "duplicate"
        self.records_by_id[wid] = rec
        self.buckets[bkey].append(rec)
        self.secondary_buckets[self._shape_sig(rec, is_contract=False)].append(rec)
        return "imported"

    def import_external_witnesses(
        self,
        external_path: Path | str | None = None,
        *,
        persist_to_local: bool = False,
        force: bool = False,
    ) -> dict[str, int]:
        """按文件字节偏移游标增量热导入外部正例见证与墓碑驱逐记录。"""
        target = (
            Path(external_path) if external_path is not None else self.shared_jsonl_path
        )
        if target is None:
            return {"imported": 0, "rejected": 0, "filtered_empty": 0, "tombstones": 0}
        now = monotonic()
        if (
            not force
            and target == self.shared_jsonl_path
            and (now - self._last_sync_t) < self.sync_interval_s
        ):
            return {"imported": 0, "rejected": 0, "filtered_empty": 0, "tombstones": 0}
        if target == self.shared_jsonl_path:
            self._last_sync_t = now

        key_p = target.resolve()
        rows, new_cur = read_jsonl_incremental(key_p, self._cursors.get(key_p))
        self._cursors[key_p] = new_cur

        imported = 0
        rejected = 0
        filtered_empty = 0
        tombstones = 0
        same_local = (
            self.local_jsonl_path is not None
            and self.local_jsonl_path.resolve() == key_p
        )
        for rec in rows:
            rec_id = rec.get("id")
            if rec.get("kind") != "tombstone" and isinstance(rec_id, str):
                if rec_id in self.tombstoned_ids:
                    continue
                if rec_id in self.records_by_id:
                    if target == self.shared_jsonl_path:
                        self._shared_exported_ids.add(rec_id)
                    continue
            outcome = self._validate_and_index_record(rec)
            if outcome == "rejected":
                rejected += 1
                self.stats["rejected"] += 1
                continue
            if outcome == "filtered_empty":
                filtered_empty += 1
                self.stats["filtered_empty"] += 1
                continue
            if outcome == "tombstone":
                tombstones += 1
                tid = rec.get("target_id")
                if isinstance(tid, str):
                    self._exported_tombstones.add(tid)
                if persist_to_local and self.local_jsonl_path is not None and not same_local:
                    append_jsonl_durable(self.local_jsonl_path, rec)
                continue
            if outcome == "duplicate":
                continue
            if target == self.shared_jsonl_path and isinstance(rec_id, str):
                self._shared_exported_ids.add(rec_id)
            if persist_to_local and self.local_jsonl_path is not None and not same_local:
                append_jsonl_durable(self.local_jsonl_path, rec)
            imported += 1
            self.stats["imported"] += 1
        return {
            "imported": imported,
            "rejected": rejected,
            "filtered_empty": filtered_empty,
            "tombstones": tombstones,
        }

    def publish_witness(
        self,
        q: dict[str, Any],
        witness: Any,
        *,
        shard_id: int | None = None,
    ) -> str | None:
        """经内存真规则核验后将非空子块/子树 `LeafWitness` 按平移不变规格写入本地与热共享池。"""
        qn = normalize_contract(q)
        if _is_empty_corridor_contract(qn):
            self.stats["filtered_empty"] += 1
            return None
        try:
            chk = verify_leaf_contract_in_memory(qn, witness)
        except Exception:
            return None
        if not chk.get("通过"):
            return None

        wid, bkey, rec = _serialize_relative_witness(qn, witness)
        if wid in self.tombstoned_ids:
            return None
        setattr(witness, "witness_id", wid)
        eff_shard = shard_id if shard_id is not None else self.shard_id
        src_meta: dict[str, Any] = {"ts": round(time(), 3)}
        if eff_shard is not None:
            src_meta["shard_id"] = int(eff_shard)
        rec["source"] = src_meta

        is_new = wid not in self.records_by_id
        if is_new:
            self.records_by_id[wid] = rec
            self.buckets[bkey].append(rec)
            self.secondary_buckets[self._shape_sig(rec, is_contract=False)].append(rec)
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
        max_witnesses: int = 1,
        force_sync: bool = False,
    ) -> list[LeafWitness]:
        """在共享池中按平移不变桶（含二级宽高+规格桶兼容历史墙口签名）检索未墓碑化的正例见证。"""
        self.stats["lookup_queries"] += 1
        if self.shared_jsonl_path is not None:
            self.import_external_witnesses(
                self.shared_jsonl_path, persist_to_local=False, force=force_sync
            )

        qn = normalize_contract(q_target)
        bkey = witness_bucket_key(qn)
        primary = list(self.buckets.get(bkey) or ())
        seen_rec_ids = {r.get("id") for r in primary}
        secondary = [
            r
            for r in (self.secondary_buckets.get(self._shape_sig(qn, is_contract=True)) or ())
            if r.get("id") not in seen_rec_ids
        ]
        candidates = primary + secondary
        if not candidates:
            return []

        want = max(1, int(max_witnesses))
        hits: list[LeafWitness] = []
        seen_pin_sigs: set[tuple[int, ...]] = set()
        for rec in candidates:
            rid = rec.get("id")
            if isinstance(rid, str) and rid in self.tombstoned_ids:
                continue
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


SharedWitnessHub = WitnessHub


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
            if (
                area >= _MIN_EMPTY_AREA
                and short_s >= _MIN_EMPTY_SHORT_SIDE
                and is_strictly_better_score((area, short_s), self._cached_L)
            ):
                self._cached_L = (area, short_s)
                self._cached_doc = doc
        return self._cached_L

    def should_prune_rect(
        self,
        rect: Sequence[int] | None,
        local_L: tuple[int, int] = (0, 0),
    ) -> tuple[bool, tuple[int, int]]:
        """合并本地与全局最优 `L`，按 §1.4 严格字典序判定候选空矩形（支持 2 元组 `[w, h]` 或 4 元组 `[x, y, w, h]`）是否可安全剪枝。"""
        g_L = self.read_global_best_L()
        eff_L = g_L if is_strictly_better_score(g_L, local_L) else local_L
        if rect is None or len(rect) not in (2, 4):
            return False, eff_L
        rw, rh = (int(rect[0]), int(rect[1])) if len(rect) == 2 else (int(rect[2]), int(rect[3]))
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
        if cand_L[0] < _MIN_EMPTY_AREA or cand_L[1] < _MIN_EMPTY_SHORT_SIDE:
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
    """统一合法全空间的并发多样化根层搜索流任务描述（0 策略子空间肢解、0 死字段）。"""

    unit_id: str
    ordinal: int
    root_k: int | None
    storage_policy_hint: str
    allow_product_merge_hint: bool
    seed_stride: int
    empty_rect_candidate: tuple[int, ...] | None


def _normalize_empty_rect_candidate(raw: Sequence[int] | None) -> tuple[int, ...] | None:
    if raw is None:
        return None
    vals = tuple(int(v) for v in raw)
    if len(vals) in (2, 4):
        return vals
    raise ValueError(f"empty_rect_candidate 长度须为 2 或 4，收到 {raw}")


def extract_root_empty_rect_candidates(
    q: dict[str, Any],
    candidate_empty_rects: Sequence[Sequence[int]] | None = None,
) -> list[tuple[int, ...] | None]:
    """从根契约或显式候选列表中提取规范化的空矩形候选序列（支持 `[w, h]` 2 元组与 `[x, y, w, h]` 4 元组）。"""
    if candidate_empty_rects:
        return [_normalize_empty_rect_candidate(r) for r in candidate_empty_rects]
    if q.get("空地尺寸") is not None:
        return [_normalize_empty_rect_candidate(q["空地尺寸"])]
    if q.get("空地"):
        return [_normalize_empty_rect_candidate(q["空地"][0])]
    return [None]


def count_online_hub_sessions(hub_dir: Path | str | None) -> int:
    """从 `hub_dir/active_sessions.json` 读取当前在线分片/会话基数 `N_online`（无文件或未上报时返回 `1`）。"""
    if hub_dir is None:
        return 1
    spath = Path(hub_dir) / "active_sessions.json"
    if not spath.is_file():
        return 1
    try:
        doc = json.loads(spath.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return 1
    if not isinstance(doc, dict):
        return 1
    best_n = 1
    for key in (
        "online_owners",
        "active_owners",
        "online_shards",
        "active_shards",
        "sessions",
    ):
        vals = doc.get(key)
        if isinstance(vals, (list, dict)):
            best_n = max(best_n, len(vals))
    return best_n


def make_root_work_unit(
    q: dict[str, Any] | None = None,
    *,
    ordinal: int,
    base_seed: int = 317,
    root_k: int | None = None,
    empty_rect_candidate: Sequence[int] | None = None,
    candidate_empty_rects: Sequence[Sequence[int]] | None = None,
    facility_policy: FacilityPolicy | None = None,
    local_idx: int | None = None,
) -> RootWorkUnit:
    """按 `(base_seed, ordinal)` 纯函数确定性生成单个 `RootWorkUnit`，供多机多车道无上限动态溢出续领。"""
    ord_val = int(ordinal)
    if ord_val < 0:
        raise ValueError(f"ordinal 必须 >= 0，收到 {ord_val}")

    fp = facility_policy or FacilityPolicy()
    eff_root_k = int(root_k) if root_k is not None else None
    sp_val = (
        fp.storage_policy.value
        if hasattr(fp.storage_policy, "value")
        else str(fp.storage_policy)
    )
    pm_val = bool(fp.allow_product_merge)

    if empty_rect_candidate is not None:
        er = _normalize_empty_rect_candidate(empty_rect_candidate)
        eff_local_idx = ord_val if local_idx is None else int(local_idx)
    elif q is not None or candidate_empty_rects is not None:
        rect_list = extract_root_empty_rect_candidates(q or {}, candidate_empty_rects)
        er = rect_list[ord_val % len(rect_list)]
        eff_local_idx = (
            (ord_val // len(rect_list)) if local_idx is None else int(local_idx)
        )
    else:
        er = None
        eff_local_idx = ord_val if local_idx is None else int(local_idx)

    stride_mod = 1 << 20
    digest_full = canonical_digest(
        {
            "base_seed": int(base_seed),
            "ordinal": ord_val,
            "local_idx": eff_local_idx,
            "rect": list(er) if er is not None else None,
            "root_k": eff_root_k,
            "storage": sp_val,
            "merge": pm_val,
        }
    )
    stride = (
        0 if ord_val == 0 else ((int(digest_full[:8], 16) % stride_mod) + ord_val)
    )
    return RootWorkUnit(
        unit_id=digest_full[:16],
        ordinal=ord_val,
        root_k=eff_root_k,
        storage_policy_hint=sp_val,
        allow_product_merge_hint=pm_val,
        seed_stride=stride,
        empty_rect_candidate=er,
    )


def plan_root_work_units(
    q: dict[str, Any],
    *,
    root_k: int | None = None,
    candidate_empty_rects: Sequence[Sequence[int]] | None = None,
    facility_policy: FacilityPolicy | None = None,
    num_shards: int = 1,
    shard_id: int = 0,
    hub_dir: Path | str | None = None,
    max_units_per_rect: int | None = None,
    base_seed: int = 317,
    min_units_per_shard: int = 1,
) -> list[RootWorkUnit]:
    """在完整合法策略空间内按真实分片/在线会话基数生成根层工作单元（0 写死 16 上限，支持 `make_root_work_unit` 动态续领）。"""
    n_shards = int(num_shards)
    s_id = int(shard_id)
    if n_shards < 1:
        raise ValueError(f"num_shards 必须 >= 1，收到 {n_shards}")
    if not (0 <= s_id < n_shards):
        raise ValueError(f"shard_id 必须满足 0 <= shard_id < {n_shards}，收到 {s_id}")

    rect_list = extract_root_empty_rect_candidates(q, candidate_empty_rects)
    n_online = count_online_hub_sessions(hub_dir)
    min_total = max(n_shards, n_online) * max(1, int(min_units_per_shard))
    units_per_rect = (
        max(min_total, int(max_units_per_rect))
        if max_units_per_rect is not None
        else min_total
    )

    total_units = len(rect_list) * units_per_rect
    all_units = [
        make_root_work_unit(
            q,
            ordinal=ord_i,
            base_seed=base_seed,
            root_k=root_k,
            candidate_empty_rects=rect_list,  # type: ignore[arg-type]
            facility_policy=facility_policy,
        )
        for ord_i in range(total_units)
        if rect_list[ord_i % len(rect_list)] is not None
    ]
    if rect_list == [None]:
        all_units = [
            make_root_work_unit(
                None,
                ordinal=ord_i,
                base_seed=base_seed,
                root_k=root_k,
                empty_rect_candidate=None,
                facility_policy=facility_policy,
            )
            for ord_i in range(units_per_rect)
        ]

    return [u for u in all_units if (u.ordinal % n_shards) == s_id]


def _local_host_boot_id() -> str:
    boot_txt = _read_text_if_exists(Path("/proc/sys/kernel/random/boot_id"))
    if not boot_txt:
        try:
            boot_txt = os.uname().nodename
        except AttributeError:
            boot_txt = "local"
    return canonical_digest({"boot": boot_txt})[:16]


def _read_proc_start_ticks(pid: int) -> int | None:
    if pid <= 0:
        return None
    stat_txt = _read_text_if_exists(Path(f"/proc/{pid}/stat"))
    if not stat_txt:
        return None
    rparen = stat_txt.rfind(")")
    if rparen < 0:
        return None
    after = stat_txt[rparen + 1 :].split()
    # /proc/[pid]/stat 中 ')' 之后第 20 个字段（0-based index 19，整体第 22 字段）为 starttime
    if len(after) > 19 and after[19].isdigit():
        return int(after[19])
    return None


def _is_local_process_alive(pid: int, expected_ticks: int | None) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return False
    if expected_ticks is not None:
        cur_ticks = _read_proc_start_ticks(pid)
        if cur_ticks is not None and cur_ticks != expected_ticks:
            return False
    return True


class WorkLeaseBook:
    """基于 `O_CREAT | O_EXCL` + 同机 `(pid, proc_start_ticks)` 判活 + 跨机在线会话判活的无秒数锁租约簿。"""

    def __init__(
        self,
        hub_dir: Path | str | None,
        *,
        online_owners: Collection[str] | None = None,
    ) -> None:
        self.hub_dir: Path | None = Path(hub_dir) if hub_dir is not None else None
        self.leases_dir: Path | None = (
            (self.hub_dir / "leases") if self.hub_dir is not None else None
        )
        self.sessions_path: Path | None = (
            (self.hub_dir / "active_sessions.json") if self.hub_dir is not None else None
        )
        self.online_owners: set[str] | None = (
            {str(x) for x in online_owners} if online_owners is not None else None
        )
        self._host_id: str = _local_host_boot_id()
        self._local_claimed: set[str] = set()
        if self.leases_dir is not None:
            self.leases_dir.mkdir(parents=True, exist_ok=True)

    def _is_remote_owner_online(self, owner: str) -> bool:
        if self.online_owners is not None:
            return owner in self.online_owners
        if self.sessions_path is None or not self.sessions_path.is_file():
            return True
        try:
            doc = json.loads(self.sessions_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return True
        if not isinstance(doc, dict):
            return True
        for key in ("online_owners", "active_owners"):
            vals = doc.get(key)
            if isinstance(vals, list):
                return owner in {str(x) for x in vals}
        for key in ("online_shards", "active_shards"):
            vals = doc.get(key)
            if isinstance(vals, list):
                online_tags = {f"shard{int(s)}" for s in vals if isinstance(s, int) or str(s).isdigit()}
                for tag in online_tags:
                    if owner == tag or owner.startswith(tag + "-"):
                        return True
                return False
        return True

    def _is_existing_lease_active(self, existing: dict[str, Any]) -> bool:
        if existing.get("status") == "completed":
            return True
        lease_host = existing.get("host_id")
        lease_pid = existing.get("pid")
        lease_ticks = existing.get("proc_start_ticks")
        if lease_host == self._host_id and isinstance(lease_pid, int):
            ticks_val = int(lease_ticks) if isinstance(lease_ticks, int) else None
            return _is_local_process_alive(lease_pid, ticks_val)
        owner = str(existing.get("owner", ""))
        return self._is_remote_owner_online(owner)

    def try_acquire(self, unit_id: str, owner: str) -> bool:
        if self.leases_dir is None:
            if unit_id in self._local_claimed:
                return False
            self._local_claimed.add(unit_id)
            return True

        lpath = self.leases_dir / f"{unit_id}.json"
        cur_pid = os.getpid()
        cur_ticks = _read_proc_start_ticks(cur_pid)
        payload = (
            json.dumps(
                {
                    "unit_id": unit_id,
                    "owner": owner,
                    "host_id": self._host_id,
                    "pid": cur_pid,
                    "proc_start_ticks": cur_ticks,
                    "status": "leased",
                    "leased_at": round(time(), 3),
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
                if isinstance(existing, dict) and self._is_existing_lease_active(existing):
                    return False
                # 持有进程已死或远端会话已掉线：原子清理死租约后重新竞争一次 O_CREAT | O_EXCL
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
        certified_feasible: bool = False,
    ) -> None:
        """仅在严格证死 (`proven_infeasible=True`) 或已认证可行 (`certified_feasible=True`) 时标 completed；UNKNOWN 释放租约。"""
        is_terminal = bool(proven_infeasible) or (status == "FEASIBLE" and bool(certified_feasible))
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
                "host_id": self._host_id,
                "pid": os.getpid(),
                "status": "completed",
                "result_status": status,
                "proven_infeasible": bool(proven_infeasible),
                "completed_at": round(time(), 3),
            },
        )
