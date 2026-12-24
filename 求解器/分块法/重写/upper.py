"""全层级同构统一的零魔数自由长方形无缝铺满切分器 FreeRectPartitioner。

核心设计（100% 对齐 Stage A 实测胜出方案与零魔数完备架构）：
1. 内生可选槽位：K_max=8 前缀单调可选槽位 active[0..K_max-1]（至少激活 2 块真切分），
   未激活槽位退化至 (W, H, 0, 0) 并与邻接图及设施流完全断开；彻底废除外层滑块比例表；
2. 激活块非空实体律：常规切分下激活块须含至少 1 项真实物理实体（制造机/成品箱/核心/墙口）
   或为纯保留空地隔离块，根除 0 机器纯空走线走廊废块（proof_mode 与 CORRIDOR_BUFFER 保持完备放行）；
3. 零假割物理硬界：贴墙源口带 1 格净宽高扣除、《求解约束:84》LP 对偶传输格凸包下界 T_min
   （含活跃墙口与核心收出端口）、self_contained 模式《求解约束:102》加权供电桩下界 54*P >= 2s+3m+3l；
4. 全层级统一空间配平目标：
   - 第一级估计的余量缺口 max_def_var（加权桩份额 + 《求解约束:91》端口增量 + 非叶层子切缝走带）；
   - 第二级 max_starve，再按实际占用下界或最大子块负担破平手。交接条数仅用于观测；
   - 空矩形寻优层（optimize_empty_rect=True）：优先 (面积, 短边)，再比较缺口和空间偏差；
5. 块级墙口配额：根层与子块层全程按块级 {"蓝铁矿": a, "源矿": b} 配额流转，绝不提前钉死单口矿种；
6. 永久宽割全量单调编译 + 跨轮 active_cut_set 热继承 + 0ms 回调内实时验割 +
   25ms 后台守护线程对数中点（几何平均）自适应停滞看门狗。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from math import ceil, sqrt
from random import Random
from statistics import median
import threading
from time import monotonic
from typing import Any

from ortools.sat.python import cp_model as cp

from . import observation as obs
from .facilities import FIXED, Mobility
from . import packing, sections
from . import cuts as _cuts_mod
from .scheduling import DISTRICT_WINDOW_S, cheap_layout, initial_partition_cap
from .work import Work
from .bare_table import (
    IMPOSSIBLE_ENVELOPES,
    SIZES3,
    bare_impossible_bounds,
    check_arith_l1_plus_infeasible,
    frontier_clauses_for_totals,
    is_bare_impossible,
    rigid_counts,
    wall_front_excess,
)
from .cuts import (
    assumptions_imply_query,
    canonical_digest,
    extract_fixture,
    normalize_boxes,
    rule_involved_items,
    spec_items_map,
)
from .spec import (
    pole_covers_rect,
    BOX_MAX_INLETS,
    C_LEAF_MAX,
    CORE_INLET_TOTAL,
    CORE_OUTLET_TOTAL,
    DEFAULT_MAX_SLOTS,
    SMALL_LEAF_MACHINES,
    MAX_DEDICATED_BOXES,
    OPPOSITE_SIDE,
    ORES,
    PRODUCTS,
    RATE_UNIT,
    SHAPE_INDEX,
    SIDES,
    SPECS,
    TOTAL_ORE_DEMAND,
    UNIT_SIZES,
    WALL_GAP_LAYOUTS,
    WALL_PORT_PER_SIDE,
    WALL_PORT_TOTAL,
    FacilityPolicy,
    InterfacePolicy,
    PowerPolicy,
    StoragePolicy,
    WallPolicy,
    allowed_wall_cuts,
    boundary_cell,
    can_prune_empty_rect_branch,
    empty_score_upper_bound,
    clip_empty_rect,
    core_bound_valid,
    empty_rect_score,
    empty_rect_valid,
    extract_wall_ore_quota,
    local_boundary_bans,
    normalize_contract,
    product_merger_inputs,
    parse_core_ores,
    parse_core_sinks,
    rects_overlap,
    spec_loads,
    compute_true_net_free,
    transit_area,
    validate_subblock_contract,
    wall_port_rect,
)

OK_STATUS = {"OPTIMAL", "FEASIBLE"}
_CORE_W, _CORE_H = UNIT_SIZES["协议核心"]
_CORE_AREA = _CORE_W * _CORE_H
_POLE_AREA = UNIT_SIZES["供电桩"][0] * UNIT_SIZES["供电桩"][1]
_MIN_EMPTY_SIDE = 6
_WATCHDOG_POLL_S = 0.025
_FLOW_INDEPENDENT_ARITH_PREFIXES = (
    "mandatory_wall_front_packing",
    "wall_front_gap",
    "bare_table_on_eff_dims",
    "strip_wall_exhausts_span",
    "rigid_area_overflow",
    "rigid_strip_capacity",
    "core_min_span_9x9",
    "A1_",
    "A2_",
    "A3_",
    "A4_",
    "A5_",
    "A6_strict_",
    "D2_",
    "B1_span4_6x4_requires_direct_both",
    "C2_left_wall_w5_6x4_gap_cap",
    "C2_bot_wall_h5_6x4_gap_cap",
)

_MAX_BARE_LOOKUP_SUM = max(sum(k) for k in IMPOSSIBLE_ENVELOPES)

# 进程级热活跃割缓存：凡在惰性分离中实际命中过的宽割与二维刚体包络，后续建模直接热预装
_WARM_ACTIVE_CUT_DIGESTS: set[str] = set()
_WARM_ACTIVE_CUT_IDS: set[str] = set()
_WARM_BARE_CLAUSES: set[tuple[tuple[int, int, int], int, int]] = set()
_WARM_CACHE_LOCK = threading.Lock()


def clear_warm_cut_cache() -> None:
    """清空进程级热活跃割与刚体包络继承缓存（供确定性隔离测试调用）。"""
    with _WARM_CACHE_LOCK:
        _WARM_ACTIVE_CUT_DIGESTS.clear()
        _WARM_ACTIVE_CUT_IDS.clear()
        _WARM_BARE_CLAUSES.clear()


@dataclass
class PartitionPlan:
    """一次自由长方形切分求解的结构化输出。"""

    status: str  # "FEASIBLE" | "INFEASIBLE" | "UNKNOWN"
    proven_infeasible: bool = False
    parent_q: dict[str, Any] = field(default_factory=dict)
    blocks: list[dict[str, Any]] = field(default_factory=list)
    flows: list[dict[str, Any]] = field(default_factory=list)
    m: int = 0
    max_machines: int = 0
    cross_belts: int = 0
    tiling_kind: str = "单块"
    empty_rect: list[int] | None = None
    score: tuple[int, int] = (0, 0)
    elapsed_s: float = 0.0
    lazy_rounds: int = 0
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass
class _FixedStart:
    """固定几何求得、按原题完整检查过的候选。固定条件不带入自由模型。"""

    decoded: tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]
    values: list[int]
    objective: float
    cross: int
    deficit: int
    starve: int
    found_at: float

    @classmethod
    def capture(cls, part, reader, parent, blocks, flows):
        cross = sum(f["n"] for f in flows if f["src"] is not None and f["dst"] is not None)
        return cls(
            (parent, blocks, flows),
            list(reader.response_proto.solution),
            float(reader.value(part.partition_objective)),
            cross,
            reader.value(part.max_def_var),
            reader.value(part.max_starve_var) if part.max_starve_var is not None else 0,
            monotonic(),
        )


class _FixedImprover(cp.CpSolverSolutionCallback):
    """临时模型不会自己处理惰性割。逐次保留符合原题的完整分配和对应的提示。"""

    def __init__(self, part, library, incumbent):
        super().__init__()
        self.part = part
        self.library = library
        self.best = incumbent
        self.rejected = 0
        self.accepted = 0

    def on_solution_callback(self):
        if self.value(self.part.partition_objective) >= self.best.objective:
            return
        parent, blocks, flows, slots = self.part.decode_with_slots(self)
        if self.part._partition_violations(self, parent, blocks, slots, self.library):
            self.rejected += 1
            return
        self.accepted += 1
        self.best = _FixedStart.capture(self.part, self, parent, blocks, flows)


class _StagnationWatchdogCallback(cp.CpSolverSolutionCallback):
    """0ms 回调内实时验割 + 25ms 后台守护线程对数中点（几何平均）停滞看门狗（防惰性重启停滞窗口累加膨胀）。"""

    def __init__(
        self,
        part: FreeRectPartitioner,
        cut_library: Any | None,
        t_build_start: float,
        est_verify_s: float | None,
        hard_deadline: float,
        *,
        t_base_build: float | None = None,
        t_round_start: float | None = None,
        caller_gave_est_verify: bool = False,
        lazy_round_idx: int = 0,
        prior_floor_calibrated: bool = False,
        workers: int = 1,
        maximize_obj: bool = False,
        prior_best_obj: float | None = None,
        prior_best_primary_sig: tuple[int, ...] | None = None,
        prior_best_tier_sig: tuple[int, ...] | None = None,
        prior_tier_anchor_t: float | None = None,
        prior_tier_el_s: float | None = None,
        prior_last_improve_t: float | None = None,
        prior_best_decoded: tuple[
            dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]
        ]
        | None = None,
    ) -> None:
        super().__init__()
        self.part = part
        self.cut_library = cut_library
        self.t_build_start = float(t_build_start)
        now0 = monotonic()
        self.t_round_start = float(now0 if t_round_start is None else t_round_start)
        self.t_base_build = float(
            max(_WATCHDOG_POLL_S, self.t_round_start - self.t_build_start)
            if t_base_build is None
            else max(_WATCHDOG_POLL_S, float(t_base_build))
        )
        self.caller_gave_est_verify = bool(caller_gave_est_verify)
        self.lazy_round_idx = int(lazy_round_idx)
        self.floor_calibrated = bool(prior_floor_calibrated)
        self.est_verify_s: float | None = (
            float(est_verify_s)
            if (est_verify_s is not None and float(est_verify_s) > 0.0)
            else None
        )
        self.workers = max(1, int(workers))
        self.hard_deadline = float(hard_deadline)
        self.maximize_obj = bool(maximize_obj)

        self._lock = threading.Lock()
        self.solutions = 0
        self.valid_solutions = 0 if prior_best_decoded is None else 1
        self.best_obj: float | None = prior_best_obj
        self.best_primary_sig: tuple[int, ...] | None = prior_best_primary_sig
        self.best_tier_sig: tuple[int, ...] | None = prior_best_tier_sig
        self.tier_anchor_t: float | None = prior_tier_anchor_t
        self.tier_el_s: float | None = prior_tier_el_s
        self.last_improve_t: float | None = prior_last_improve_t
        self.best_valid_decoded = prior_best_decoded
        self.best_valid_boxes: list[tuple[int, int, int, int]] | None = None
        self.best_valid_sol_values: list[int] | None = None
        self.violation_payload: dict[str, Any] | None = None

        self._done = threading.Event()

    def run(self, solver: cp.CpSolver):
        if self.part.work.limit is not None:
            return self.part.work.solve("search", solver, self.part.model, self)
        # 惰性重启沿用上轮最后一次改善的时刻。后续有新改善时由同一个时钟更新。
        if self._should_stop_locked(monotonic()):
            return None
        watcher = threading.Thread(target=self._watchdog_loop, args=(solver,), daemon=True)
        watcher.start()
        try:
            return self.part.work.solve("search", solver, self.part.model, self)
        finally:
            self._done.set()
            watcher.join()

    def _should_stop_locked(self, now: float) -> bool:
        if now >= self.hard_deadline:
            self.part.curve.stop = "budget_exhausted"
            return True
        if self.last_improve_t is None:
            # 固定框没有给出可交卷的分法时，停滞时钟尚未开始。把原有整厂启动窗口
            # 也用于第一张分法之前；惰性重启仍共用本次建模时刻，不能从头计时。
            if self.part.root_decide and self.part.curve.fixed_attempts:
                window = self.t_base_build * self.part.K
                self.part.curve.watchdog = dict(
                    phase="first_plan",
                    wait_s=window,
                    elapsed_ref_s=self.t_base_build,
                    from_caller=self.caller_gave_est_verify,
                )
                if now - self.t_build_start >= self.t_base_build + window:
                    self.part.curve.stop = "initial_stall"
                    return True
            return False
        if self.part.root_decide:
            return self._root_stalled(now)

        # 小块仍沿用本层的求解和核验时标。
        elapsed = self.last_improve_t - self.t_build_start
        if self.lazy_round_idx > 0 and self.tier_el_s:
            elapsed = self.tier_el_s
        el_ref = max(_WATCHDOG_POLL_S, elapsed)
        estimate = self.est_verify_s
        wait = min(estimate, max(el_ref, sqrt(el_ref * estimate))) if estimate else el_ref
        tiers = 2 if self.caller_gave_est_verify else 4
        self.part.curve.watchdog = dict(
            estimate_s=estimate, above_tail=False, from_caller=self.caller_gave_est_verify,
            elapsed_ref_s=el_ref, wait_s=wait, tier_multiple=tiers,
            last_improvement_s=self.last_improve_t - self.t_build_start,
        )
        if now - self.last_improve_t >= wait:
            self.part.curve.stop = "stagnation"
            return True
        if (estimate and self.tier_anchor_t is not None
                and now - self.tier_anchor_t >= tiers * estimate):
            self.part.curve.stop = "tier_cap"
            return True
        return False

    def _root_stalled(self, now: float) -> bool:
        """首个可交候选启动总打磨时钟。改善只重置短时钟，惰性回割不重开窗口。"""
        curve = self.part.curve
        first = curve.fixed_valid_s if curve.fixed_valid_s is not None else curve.first_valid
        if first is None:
            first = self.t_base_build
        cold = max(first, _WATCHDOG_POLL_S)
        target = max(self.part.W, self.part.H)
        if self.part.max_starve_var is not None:
            target += self.part.total_machines // self.part.K
        coarse = (not self.part.optimize_empty_rect and
                  (not self.floor_calibrated or self.best_primary_sig is None
                   or self.best_primary_sig[-1] > target))
        # 统计滚动的改善间隔，避免把“已经搜了多久”当成“还要等多久”。
        recent = curve.points[-(self.part.K + 1):]
        gaps = [b["t_rel"] - a["t_rel"] for a, b in zip(recent, recent[1:])]
        cadence = median(gaps) if gaps else cold
        unit = min(DISTRICT_WINDOW_S, self.est_verify_s or DISTRICT_WINDOW_S)
        if coarse and not self.caller_gave_est_verify:
            unit = DISTRICT_WINDOW_S
        wait = min(unit, max(2 * cadence, sqrt(cold * unit)))
        if coarse:
            wait = max(wait, min(unit, cold * self.part.K))
        polish = min((self.hard_deadline - self.t_build_start) / 2, 2 * unit)
        end = min(self.hard_deadline, self.t_build_start + first + polish)
        curve.watchdog = dict(
            phase="improve", estimate_s=self.est_verify_s, above_tail=coarse,
            from_caller=self.caller_gave_est_verify, first_usable_s=first,
            cadence_s=cadence, wait_s=wait, polish_end_s=end - self.t_build_start,
            last_improvement_s=self.last_improve_t - self.t_build_start,
        )
        if now >= end:
            curve.stop = "tier_cap"
            return True
        if now - self.last_improve_t >= wait:
            curve.stop = "stagnation"
            return True
        return False

    def on_solution_callback(self) -> None:
        with self._lock:
            if self.violation_payload is not None:
                return
        now = monotonic()
        self.solutions += 1
        self.part.curve.raw()

        resolved_parent, blocks, flows, active_slots = self.part.decode_with_slots(self)
        violation = self.part._partition_violations(
            self, resolved_parent, blocks, active_slots, self.cut_library
        )
        if violation is not None:
            with self._lock:
                if self.violation_payload is not None:
                    return
                self.violation_payload = violation
            self.stop_search()
            return

        obj = float(self.objective_value)
        boxes_snap = [
            tuple(int(self.value(z)) for z in self.part.rects[s_i])
            for s_i in active_slots
        ]
        primary_floor_reached = (
            self.part.optimize_empty_rect
            or self.part.max_def_var is None
            or int(self.value(self.part.max_def_var)) == 0
        )
        cross_n = sum(
            int(f["n"])
            for f in flows
            if f["src"] is not None and f["dst"] is not None
        )
        mdef_v = (
            int(self.value(self.part.max_def_var))
            if self.part.max_def_var is not None
            else 0
        )
        mstarve_v = (
            int(self.value(self.part.max_starve_var))
            if self.part.max_starve_var is not None
            else 0
        )
        if self.part.optimize_empty_rect:
            er_l = resolved_parent.get("空地", [])
            er_sc = empty_rect_score(er_l[0]) if (er_l and len(er_l[0]) == 4) else (0, 0)
            tier_sig: tuple[int, ...] = (-er_sc[0], -er_sc[1])
            prim_sig: tuple[int, ...] = (
                -er_sc[0],
                -er_sc[1],
                mdef_v,
                mstarve_v,
            )
        else:
            tier_sig = (mdef_v,)
            prim_sig = (mdef_v, mstarve_v)
        with self._lock:
            t_active = max(
                _WATCHDOG_POLL_S,
                self.t_base_build + max(0.0, now - self.t_round_start),
            )
            waves0 = ceil(max(1, len(active_slots)) / self.workers)
            if primary_floor_reached and not self.floor_calibrated:
                self.floor_calibrated = True
                self.tier_anchor_t = now
                t_first = max(_WATCHDOG_POLL_S, now - self.t_build_start)
                self.tier_el_s = t_active if self.lazy_round_idx > 0 else t_first
                if not self.caller_gave_est_verify and not self.part.root_decide:
                    self.est_verify_s = waves0 * t_first
            if self.best_tier_sig is None or tier_sig < self.best_tier_sig:
                self.best_tier_sig = tier_sig
                self.tier_anchor_t = now
                self.tier_el_s = t_active
            self.valid_solutions += 1
            improved = (
                self.best_obj is None
                or (obj > self.best_obj if self.maximize_obj else obj < self.best_obj)
            )
            self.part.curve.accepted(
                improved,
                cross_n,
                mstarve_v,
                mdef_v,
                obj,
                er_sc if self.part.optimize_empty_rect else None,
            )
            if improved:
                self.part.curve.solution_source = "free"
                self.best_obj = obj
                self.best_valid_decoded = (resolved_parent, blocks, flows)
                self.best_valid_boxes = boxes_snap
                self.best_valid_sol_values = [
                    int(val) for val in self.response_proto.solution
                ]
            if self.best_primary_sig is None or prim_sig < self.best_primary_sig:
                self.best_primary_sig = prim_sig
                self.last_improve_t = now
            should_stop = self.part.work.limit is None and self._should_stop_locked(now)

        if should_stop:
            self.stop_search()

    def _watchdog_loop(self, solver: cp.CpSolver) -> None:
        while not self._done.wait(_WATCHDOG_POLL_S):
            now = monotonic()
            with self._lock:
                should_stop = self._should_stop_locked(now)
            if should_stop:
                # 新一轮可能尚未触发解回调。直接停止当前求解器，避免调用旧回调。
                solver.stop_search()


def _through_cuts(
    parent_box: Sequence[int], child_boxes: Sequence[Sequence[int]]
) -> tuple[list[int], list[int]]:
    x, y, w, h = map(int, parent_box)
    v_cuts = [
        c
        for c in range(x + 1, x + w)
        if all(c <= bx or c >= bx + bw for bx, by, bw, bh in child_boxes)
    ]
    h_cuts = [
        r
        for r in range(y + 1, y + h)
        if all(r <= by or r >= by + bh for bx, by, bw, bh in child_boxes)
    ]
    return v_cuts, h_cuts


def _has_pinwheel(
    parent_box: Sequence[int], child_boxes: Sequence[Sequence[int]]
) -> bool:
    if len(child_boxes) <= 1:
        return False
    v_cuts, h_cuts = _through_cuts(parent_box, child_boxes)
    if not v_cuts and not h_cuts:
        return True
    x, y, w, h = map(int, parent_box)
    if v_cuts:
        pts = [x, *v_cuts, x + w]
        for a, b in zip(pts, pts[1:]):
            sub = [r for r in child_boxes if a <= r[0] and r[0] + r[2] <= b]
            if _has_pinwheel((a, y, b - a, h), sub):
                return True
        return False
    pts = [y, *h_cuts, y + h]
    for a, b in zip(pts, pts[1:]):
        sub = [r for r in child_boxes if a <= r[1] and r[1] + r[3] <= b]
        if _has_pinwheel((x, a, w, b - a), sub):
            return True
    return False


def classify_tiling(
    parent_box: Sequence[int], child_boxes: Sequence[Sequence[int]]
) -> str:
    """区分：单块、直条、通切网格、错缝（T 字非贯通）、风车（无贯通直刀核）。"""
    m = len(child_boxes)
    if m <= 1:
        return "单块"
    v_cuts, h_cuts = _through_cuts(parent_box, child_boxes)
    if (not v_cuts and not h_cuts) or _has_pinwheel(parent_box, child_boxes):
        return "风车"
    if len(v_cuts) == m - 1 or len(h_cuts) == m - 1:
        return "直条"
    if (len(v_cuts) + 1) * (len(h_cuts) + 1) == m:
        return "通切网格"
    return "错缝"


def merge_adjacent_pair(
    blocks: Sequence[dict[str, Any]],
    i: int,
    j: int,
    parent_q: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """若相邻两块 blocks[i] 与 blocks[j] 的并集恰好构成完整长方形，合并为局部重分父块契约。"""
    if i == j or not (0 <= i < len(blocks) and 0 <= j < len(blocks)):
        return None
    qa, qb = blocks[i], blocks[j]
    ax, ay, aw, ah = qa["框"]
    bx, by, bw, bh = qb["框"]
    mx = min(ax, bx)
    my = min(ay, by)
    mu = max(ax + aw, bx + bw)
    mv = max(ay + ah, by + bh)
    mw, mh = mu - mx, mv - my
    if rects_overlap((ax, ay, aw, ah), (bx, by, bw, bh)):
        return None
    if aw * ah + bw * bh != mw * mh:
        return None

    frame = [mx, my, mw, mh]
    root_box = list(qa.get("根框", [70, 70]))
    specs: Counter[str] = Counter()
    for q in (qa, qb):
        for k, v in q.get("规格", {}).items():
            if v:
                specs[k] += int(v)

    boxes = list(qa.get("成品箱", [])) + list(qb.get("成品箱", []))
    walls = list(qa.get("墙口", [])) + list(qb.get("墙口", []))
    core = qa.get("核心") or qb.get("核心")

    if (
        parent_q is not None
        and parent_q.get("空地")
        and all(len(r) == 4 for r in parent_q["空地"])
    ):
        reserves = clip_empty_rect(parent_q["空地"], frame)
    else:
        reserves = _coalesce_rects(
            list(qa.get("空地", [])) + list(qb.get("空地", []))
        )

    ids_a = {int(p["id"]) for p in qa.get("过界带", [])}
    ids_b = {int(p["id"]) for p in qb.get("过界带", [])}
    internal_ids = ids_a & ids_b
    merged_pins = [
        dict(p)
        for q in (qa, qb)
        for p in q.get("过界带", [])
        if int(p["id"]) not in internal_ids
    ]

    pwr_a = qa.get("供电", {})
    pwr_b = qb.get("供电", {})
    fixed_poles_set = {
        (int(p[0]), int(p[1]))
        for p in list(pwr_a.get("fixed_poles", [])) + list(pwr_b.get("fixed_poles", []))
        if pole_covers_rect(p, frame)
    }
    forbid_poles_set = {
        (int(p[0]), int(p[1]))
        for p in list(pwr_a.get("forbidden_poles", []))
        + list(pwr_b.get("forbidden_poles", []))
        if pole_covers_rect(p, frame)
    }

    br_a = qa.get("边界规则", {})
    br_b = qb.get("边界规则", {})
    merged: dict[str, Any] = {
        "根框": root_box,
        "框": frame,
        "规格": dict(specs),
        "成品箱": boxes,
        "墙口": walls,
        "空地": reserves,
        "过界带": merged_pins,
        "供电": {
            "mode": str(pwr_a.get("mode", "relaxed_shared_pool")),
            "fixed_poles": [list(p) for p in sorted(fixed_poles_set)],
            "forbidden_poles": [list(p) for p in sorted(forbid_poles_set)],
        },
        "边界规则": {
            "direct_mode": str(br_a.get("direct_mode", "both")),
            "allow_boundary_bridge": bool(br_a.get("allow_boundary_bridge", True)),
            "allow_product_merge": bool(
                br_a.get("allow_product_merge", FacilityPolicy.allow_product_merge)
            ),
            "half_leaf_three_way": bool(
                br_a.get("half_leaf_three_way", FacilityPolicy.half_leaf_three_way)
            ),
            **local_boundary_bans(frame, br_a, br_b),
        },
    }
    qa_quota = extract_wall_ore_quota(qa)
    qb_quota = extract_wall_ore_quota(qb)
    if (qa_quota is not None or qb_quota is not None) and walls:
        eff_qa = qa_quota or Counter(
            str(wp["矿"]) for wp in qa.get("墙口", []) if wp.get("矿") in ORES
        )
        eff_qb = qb_quota or Counter(
            str(wp["矿"]) for wp in qb.get("墙口", []) if wp.get("矿") in ORES
        )
        merged["墙口配额"] = {
            ore: int(eff_qa.get(ore, 0)) + int(eff_qb.get(ore, 0)) for ore in ORES
        }
    if core is not None:
        merged["核心"] = dict(core)
    merged = normalize_contract(merged)
    validate_subblock_contract(merged)
    return merged


def _coalesce_rects(rects: list[list[int]]) -> list[list[int]]:
    """合并共享完整公共边的相邻同宽或同高子矩形。"""
    out = [list(map(int, r)) for r in rects if len(r) == 4 and r[2] > 0 and r[3] > 0]
    changed = True
    while changed:
        changed = False
        out.sort()
        for a in range(len(out)):
            x1, y1, w1, h1 = out[a]
            merged_one = False
            for b in range(a + 1, len(out)):
                x2, y2, w2, h2 = out[b]
                if y1 == y2 and h1 == h2 and x1 + w1 == x2:
                    out[a] = [x1, y1, w1 + w2, h1]
                    out.pop(b)
                    merged_one = changed = True
                    break
                if x1 == x2 and w1 == w2 and y1 + h1 == y2:
                    out[a] = [x1, y1, w1, h1 + h2]
                    out.pop(b)
                    merged_one = changed = True
                    break
            if merged_one:
                break
    return out


def _balanced_hint_boxes(
    w: int,
    h: int,
    m: int,
    seed: int,
    unsplittable_hulls: Sequence[tuple[int, int, int, int]] = (),
    reserve_rects: Sequence[tuple[int, int, int, int]] = (),
) -> list[tuple[int, int, int, int]] | None:
    """按净可用面积等比例生成各块面积均衡的 1ms 软几何提示（零魔数阈值，纯均匀随机破平局）。"""
    rng = Random(seed)
    min_rigid_side = SIZES3[0][0]
    min_d = (
        _CORE_W + 2
        if (w >= (_CORE_W + 2) * 4 and h >= (_CORE_H + 2) * 4)
        else (min_rigid_side if (w >= min_rigid_side * m or (w >= _CORE_W and h >= _CORE_H)) else 1)
    )

    def line_clear(axis: int, cut: int, box: tuple[int, int, int, int]) -> bool:
        bx, by, bu, bv = box
        for hx, hy, hw, hh in unsplittable_hulls:
            if axis == 0:
                if hx < cut < hx + hw and hy < bv and by < hy + hh:
                    return False
            else:
                if hy < cut < hy + hh and hx < bu and bx < hx + hw:
                    return False
        return True

    def net_area(box: tuple[int, int, int, int]) -> int:
        bx, by, bu, bv = box
        tot = (bu - bx) * (bv - by)
        for rx, ry, rw, rh in reserve_rects:
            ix0, iy0 = max(bx, rx), max(by, ry)
            ix1, iy1 = min(bu, rx + rw), min(bv, ry + rh)
            if ix0 < ix1 and iy0 < iy1:
                tot -= (ix1 - ix0) * (iy1 - iy0)
        return max(1, tot)

    def rec(
        box: tuple[int, int, int, int], cnt: int, depth: int
    ) -> list[tuple[int, int, int, int]] | None:
        if cnt <= 1:
            return [box]
        bx, by, bu, bv = box
        bw, bh = bu - bx, bv - by
        c1 = cnt // 2
        c2 = cnt - c1
        axes = (
            [0, 1]
            if bw > bh
            else (
                [1, 0]
                if bh > bw
                else ([0, 1] if (seed + depth) % 2 == 0 else [1, 0])
            )
        )
        if seed % 2 == 1 and rng.randrange(2) == 0:
            axes = [axes[1], axes[0]]
        tot_net = net_area(box)
        target_net = tot_net * c1 / cnt
        for ax in axes:
            lo = (bx if ax == 0 else by) + min_d
            hi = (bu if ax == 0 else bv) - min_d
            if lo > hi:
                continue
            opts = [k for k in range(lo, hi + 1) if line_clear(ax, k, box)]
            if not opts:
                continue

            def score_cut(k: int) -> float:
                b1 = (bx, by, k, bv) if ax == 0 else (bx, by, bu, k)
                return abs(net_area(b1) - target_net)

            best_k = min(opts, key=score_cut)
            b1 = (bx, by, best_k, bv) if ax == 0 else (bx, by, bu, best_k)
            b2 = (best_k, by, bu, bv) if ax == 0 else (bx, best_k, bu, bv)
            r1 = rec(b1, c1, depth + 1)
            if r1 is None:
                continue
            r2 = rec(b2, c2, depth + 1)
            if r2 is not None:
                return r1 + r2
        return None

    res = rec((0, 0, w, h), m, 0)
    if res is None or len(res) != m:
        return None
    return sorted(res, key=lambda r: r[1] * w + r[0])


def _sample_hint_boxes(
    w: int,
    h: int,
    m: int,
    seed: int,
    unsplittable_hulls: Sequence[tuple[int, int, int, int]] = (),
) -> list[tuple[int, int, int, int]] | None:
    """用 1ms 几何切分采样生成软几何提示（支持 5+ 块风车核与 T 字错缝，绝不作为硬约束）。"""
    rng = Random(seed)
    min_rigid_side = SIZES3[0][0]
    min_d = (
        _CORE_W + 2
        if (w >= _CORE_W * 4 and h >= _CORE_H * 4)
        else (min_rigid_side if (w >= min_rigid_side * m or (w >= _CORE_W and h >= _CORE_H)) else 1)
    )

    def line_clear(axis: int, cut: int, box: tuple[int, int, int, int]) -> bool:
        bx, by, bu, bv = box
        for hx, hy, hw, hh in unsplittable_hulls:
            if axis == 0:
                if hx < cut < hx + hw and hy < bv and by < hy + hh:
                    return False
            else:
                if hy < cut < hy + hh and hx < bu and bx < hx + hw:
                    return False
        return True

    def valid(boxes: Sequence[tuple[int, int, int, int]]) -> bool:
        if len(boxes) != m:
            return False
        tot = 0
        for bx, by, bu, bv in boxes:
            if bu - bx < 1 or bv - by < 1:
                return False
            tot += (bu - bx) * (bv - by)
            for hx, hy, hw, hh in unsplittable_hulls:
                if max(bx, hx) < min(bu, hx + hw) and max(by, hy) < min(bv, hy + hh):
                    if not (bx <= hx and hx + hw <= bu and by <= hy and hy + hh <= bv):
                        return False
        return tot == w * h

    xs = [c for c in range(min_d, w - min_d + 1) if line_clear(0, c, (0, 0, w, h))]
    ys = [r for r in range(min_d, h - min_d + 1) if line_clear(1, r, (0, 0, w, h))]

    if m >= 5 and seed % 2 == 1 and len(xs) >= 2 and len(ys) >= 2:
        for _ in range(m * 2):
            xl = [c for c in xs if c <= w - 2 * min_d]
            yl = [r for r in ys if r <= h - 2 * min_d]
            if not xl or not yl:
                break
            x1 = rng.choice(xl)
            xh = [c for c in xs if c >= x1 + min_d]
            y1 = rng.choice(yl)
            yh = [r for r in ys if r >= y1 + min_d]
            if not xh or not yh:
                continue
            x2 = rng.choice(xh)
            y2 = rng.choice(yh)
            base = (
                [
                    (0, 0, x2, y1),
                    (x2, 0, w, y2),
                    (x1, y1, x2, y2),
                    (0, y1, x1, h),
                    (x1, y2, w, h),
                ]
                if (seed // 2) % 2 == 0
                else [
                    (0, 0, x1, y2),
                    (x1, 0, w, y1),
                    (x1, y1, x2, y2),
                    (x2, y1, w, h),
                    (0, y2, x2, h),
                ]
            )
            boxes = list(base)
            while len(boxes) < m:
                boxes.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
                split_ok = False
                for idx, box in enumerate(boxes):
                    bx, by, bu, bv = box
                    for ax in ([0, 1] if (bu - bx) >= (bv - by) else [1, 0]):
                        lo = (bx if ax == 0 else by) + min_d
                        hi = (bu if ax == 0 else bv) - min_d
                        opts = [k for k in range(lo, hi + 1) if line_clear(ax, k, box)]
                        if not opts:
                            continue
                        mid = (lo + hi) // 2
                        cut = min(opts, key=lambda k: abs(k - mid))
                        b1 = (bx, by, cut, bv) if ax == 0 else (bx, by, bu, cut)
                        b2 = (cut, by, bu, bv) if ax == 0 else (bx, cut, bu, bv)
                        boxes = boxes[:idx] + [b1, b2] + boxes[idx + 1 :]
                        split_ok = True
                        break
                    if split_ok:
                        break
                if not split_ok:
                    break
            if valid(boxes):
                return sorted(boxes, key=lambda r: r[1] * w + r[0])

    for _ in range(m * 2):
        boxes = [(0, 0, w, h)]
        ok = True
        while len(boxes) < m:
            boxes.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
            picked = False
            for idx, box in enumerate(boxes):
                bx, by, bu, bv = box
                axes = [0, 1] if (bu - bx) >= (bv - by) else [1, 0]
                if rng.randrange(2) == 0:
                    axes = [axes[1], axes[0]]
                for ax in axes:
                    lo = (bx if ax == 0 else by) + min_d
                    hi = (bu if ax == 0 else bv) - min_d
                    if lo > hi:
                        continue
                    opts = [k for k in range(lo, hi + 1) if line_clear(ax, k, box)]
                    if not opts:
                        continue
                    q_lo = len(opts) // 4
                    q_hi = max(q_lo + 1, len(opts) - q_lo)
                    cut = rng.choice(opts[q_lo:q_hi])
                    b1 = (bx, by, cut, bv) if ax == 0 else (bx, by, bu, cut)
                    b2 = (cut, by, bu, bv) if ax == 0 else (bx, cut, bu, bv)
                    boxes = boxes[:idx] + [b1, b2] + boxes[idx + 1 :]
                    picked = True
                    break
                if picked:
                    break
            if not picked:
                ok = False
                break
        if ok and valid(boxes):
            return sorted(boxes, key=lambda r: r[1] * w + r[0])
    return None


class _BuildExpired(Exception):
    """一次提案的建模时间已用尽。"""


class FreeRectPartitioner:
    """全层级同构零魔数自由长方形切分与设施/流量分配 CP-SAT 建模器。"""

    def __init__(
        self,
        parent_q: dict[str, Any],
        *,
        m: int = DEFAULT_MAX_SLOTS,
        optional_slots: bool | None = None,
        max_machines: int | None = None,
        is_to_leaf: bool | None = None,
        facility_policy: FacilityPolicy | None = None,
        power_policy: PowerPolicy | str | None = None,
        interface_policy: InterfacePolicy | str | None = None,
        root_decide_facilities: bool | None = None,
        target_empty_rect: Sequence[int] | None = None,
        optimize_empty_rect: bool = False,
        best_lower_bound: tuple[int, int] = (0, 0),
        proof_mode: bool = False,
        build_budget_s: float | None = None,
        mobility: Mobility = FIXED,
    ) -> None:
        self.t_build_start = monotonic()
        self._build_end = None if build_budget_s is None else self.t_build_start + build_budget_s
        self.build_interrupted = False
        self.curve = obs.PartitionCurve(self.t_build_start)
        self.work = Work()
        self.retry_avoids: dict[tuple, set[str]] = {}
        self.raw_parent = normalize_contract(parent_q, facility_policy=facility_policy)
        self.w_root, self.h_root = self.raw_parent["根框"]
        self.ox, self.oy, self.W, self.H = self.raw_parent["框"]
        self.K = int(m)
        if self.K < 2:
            raise ValueError(f"FreeRectPartitioner 要求最大槽位数 m >= 2，收到 m={self.K}")

        self.proof_mode = bool(proof_mode)
        self.total_machines = sum(self.raw_parent["规格"].values())
        if optional_slots is None:
            self.optional_slots = not self.proof_mode
        else:
            self.optional_slots = bool(optional_slots) and not self.proof_mode

        if self.proof_mode:
            self.cap = self.total_machines
        elif max_machines is not None:
            self.cap = max(0, min(int(max_machines), self.total_machines))
        else:
            self.cap = initial_partition_cap(self.total_machines, self.K, self.optional_slots)

        if not self.optional_slots:
            self.m_min = self.K
        elif self.cap > 0 and self.total_machines > 0:
            self.m_min = min(
                self.K, max(2, ceil(self.total_machines / self.cap))
            )
        else:
            self.m_min = 2

        if is_to_leaf is None:
            self.is_to_leaf = self.cap <= C_LEAF_MAX
        else:
            self.is_to_leaf = bool(is_to_leaf)

        br = self.raw_parent["边界规则"]
        self.fp = (facility_policy or FacilityPolicy()).restricted_by(br)
        if power_policy is not None:
            pp = (
                PowerPolicy(power_policy)
                if not isinstance(power_policy, PowerPolicy)
                else power_policy
            )
            self.power_mode = pp.subblock_power_mode()
        else:
            self.power_mode = self.raw_parent["供电"]["mode"]

        self.interface_policy = (
            InterfacePolicy(interface_policy)
            if isinstance(interface_policy, str)
            else (interface_policy or InterfacePolicy.PARALLEL_POOL_JOIN)
        )
        self.direct_mode = str(br.get("direct_mode", "both"))
        self.allow_boundary_bridge = bool(br.get("allow_boundary_bridge", True))

        total_catalog_machines = sum(
            int(v["台数"]) for v in SPECS.values() if int(v["台数"]) > 0
        )
        is_full_root_219 = (
            [self.ox, self.oy, self.W, self.H] == [0, 0, self.w_root, self.h_root]
            and "核心" in self.raw_parent
            and len(self.raw_parent.get("墙口", [])) == WALL_PORT_TOTAL
            and not self.raw_parent.get("过界带")
            and self.total_machines == total_catalog_machines
        )
        has_unplaced_root_fac = is_full_root_219 and (
            self.raw_parent["核心"].get("左上") is None
            or any(len(r) == 2 for r in self.raw_parent.get("空地", []))
        )
        if root_decide_facilities is None:
            self.root_decide = is_full_root_219 and (
                not self.proof_mode or has_unplaced_root_fac
            )
        else:
            self.root_decide = is_full_root_219 and (
                bool(root_decide_facilities) or has_unplaced_root_fac
            )

        self.mobility = FIXED if self.root_decide else mobility.for_block(self.raw_parent)
        self.variable_core = self.root_decide or self.mobility.core
        self.target_empty_rect = (
            [int(v) for v in target_empty_rect]
            if target_empty_rect is not None
            else None
        )
        initial_empty = self.raw_parent.get("空地") or []
        if is_full_root_219 and initial_empty and len(initial_empty[0]) == 4:
            self.target_empty_rect = list(initial_empty[0])
        self.optimize_empty_rect = (
            bool(optimize_empty_rect) and is_full_root_219
            and len(self.target_empty_rect or ()) != 4
        )
        self.best_lower_bound = (int(best_lower_bound[0]), int(best_lower_bound[1]))
        self.pruned_by_bound = False

        self.model = cp.CpModel()
        self.literals: dict[Any, Any] = {}
        self._installed_bare_keys: set[tuple[tuple[int, int, int], int, int]] = set()
        self._installed_arith_families: set[str] = set()

        self.active: list[Any] = []
        self.rects: list[tuple[Any, Any, Any, Any]] = []
        self.global_rects: list[tuple[Any, Any, Any, Any]] = []
        self.widths: list[Any] = []
        self.heights: list[Any] = []
        self.areas: list[Any] = []
        self.touch_outer: list[tuple[Any, Any, Any, Any]] = []

        self.counts: list[dict[str, Any]] = []
        self.shape: list[list[Any]] = []
        self.box_count: list[Any] = []
        self.rigid_shape: list[list[Any]] = []
        self.wall_count: list[Any] = []
        self.left_wall_count: list[Any] = []
        self.bot_wall_count: list[Any] = []
        self.active_wall_layouts: tuple[Any, ...] = WALL_GAP_LAYOUTS
        self.block_wall_ore_vars: list[dict[str, Any]] = []
        self.has_core: list[Any] = []
        self.reserve_area: list[Any] = []
        self.splitter_terms: list[list[Any]] = [[] for _ in range(self.K)]
        self.merger_terms: list[list[Any]] = [[] for _ in range(self.K)]
        self.reserve_intersections: list[list[tuple[Any, Any, Any, Any, Any]]] = [
            [] for _ in range(self.K)
        ]

        self.supply: list[dict[tuple[str, int], list[Any]]] = [
            defaultdict(list) for _ in range(self.K)
        ]
        self.demand: list[dict[tuple[str, int], list[Any]]] = [
            defaultdict(list) for _ in range(self.K)
        ]
        self.pair_adj: dict[tuple[int, int], tuple[Any, Any, Any, Any]] = {}
        self.pair_spans: dict[tuple[int, int, int], tuple[Any, Any]] = {}
        self.pair_flows: dict[tuple[int, int, tuple[str, int]], Any] = {}
        self.outer_groups: list[dict[str, Any]] = []
        self.outer_flows: dict[tuple[int, int], Any] = {}
        self.tags: list[tuple[str, int]] = []
        self.pair_total_flows: dict[tuple[int, int], Any] = {}
        self._side_flow_cache: dict[tuple[int, int, str, tuple[str, int]], Any] = {}
        self.crossing_counts = {}
        self._side_total_pins_cache: dict[tuple[int, int], Any] = {}
        self.net_free_vars: list[Any] = []
        self.transport_vars: list[Any] = []
        self.transit_counts: list[Any] = []
        self.machine_areas: list[Any] = []
        self.eff_net_free_vars: list[Any] = []
        self.deficits: list[Any] = []
        self.starve_vars: list[Any] = []
        self.max_def_var: Any = None
        self.max_starve_var: Any = None
        self.r_parent: int = 0
        self.nf_ref: int = 0

        self._check_early_prune()
        if not self.pruned_by_bound:
            try:
                self._build_geometry()
                self._build_machines()
                self._build_facilities()
                self._build_half_rate_junctions()
                self._build_rigid_envelopes()
                self._build_flows()
                self._build_core_seam_flow_bounds()
                self._build_block_validity_and_objective()
                if not self.root_decide and self.raw_parent.get("墙口"):
                    self._install_wall_front_bounds()
            except _BuildExpired:
                self.build_interrupted = True
            finally:
                self._build_end = None
        self._built_at = monotonic()
        self.t_build_elapsed = max(_WATCHDOG_POLL_S, self._built_at - self.t_build_start)

    def _var(self, lo: int, hi: int, name: str = "") -> Any:
        if self._build_end is not None and monotonic() >= self._build_end:
            raise _BuildExpired
        return self.model.new_int_var(int(lo), int(hi), name)

    def _flag(self, name: str = "") -> Any:
        if self._build_end is not None and monotonic() >= self._build_end:
            raise _BuildExpired
        return self.model.new_bool_var(name)

    def _ge(self, expr: Any, val: int) -> Any:
        if isinstance(expr, int):
            return int(expr >= val)
        return self._literal(expr, "ge", val)

    def _literal(self, expr: Any, op: str, val: int) -> Any:
        if isinstance(expr, int):
            return int(
                {"eq": expr == val, "ge": expr >= val, "le": expr <= val}[op]
            )
        flat = cp.FlatIntExpr(expr)
        key = (
            tuple(z.index for z in flat.vars),
            tuple(flat.coeffs),
            flat.offset,
            op,
            int(val),
        )
        if key not in self.literals:
            flag = self._flag()
            if op == "eq":
                self.model.add(expr == val).only_enforce_if(flag)
                self.model.add(expr != val).only_enforce_if(~flag)
            elif op == "ge":
                self.model.add(expr >= val).only_enforce_if(flag)
                self.model.add(expr < val).only_enforce_if(~flag)
            elif op == "le":
                self.model.add(expr <= val).only_enforce_if(flag)
                self.model.add(expr > val).only_enforce_if(~flag)
            else:
                raise ValueError(op)
            self.literals[key] = flag
        return self.literals[key]

    def _max_var(self, exprs: Sequence[Any], lo: int, hi: int) -> Any:
        if all(isinstance(e, int) for e in exprs):
            return max(int(e) for e in exprs)
        z = self._var(lo, hi)
        self.model.add_max_equality(z, list(exprs))
        return z

    def _min_var(self, exprs: Sequence[Any], lo: int, hi: int) -> Any:
        if all(isinstance(e, int) for e in exprs):
            return min(int(e) for e in exprs)
        z = self._var(lo, hi)
        self.model.add_min_equality(z, list(exprs))
        return z

    def exclude_conjunction(self, terms: Sequence[tuple[Any, str, int]]) -> None:
        """向模型注入 ¬(term_1 ∧ term_2 ∧ ... ∧ term_k) 排除子句。"""
        lits = []
        for expr, op, val in terms:
            lit = self._literal(expr, op, val)
            if isinstance(lit, int):
                if lit == 0:
                    return
            else:
                lits.append(~lit)
        self.model.add_bool_or(lits)

    def _check_early_prune(self) -> None:
        if self.target_empty_rect is not None and len(self.target_empty_rect) not in (2, 4):
            raise ValueError(f"非法 target_empty_rect: {self.target_empty_rect}")
        if self.target_empty_rect is not None and self.best_lower_bound[0] > 0:
            self.pruned_by_bound = can_prune_empty_rect_branch(
                *empty_score_upper_bound(self.raw_parent), self.best_lower_bound
            )

    def _build_geometry(self) -> None:
        W, H = self.W, self.H
        x_ints, y_ints = [], []
        positions = []

        if self.optional_slots:
            self.active = [
                self.model.new_constant(1) if i < self.m_min else self._flag(f"act_{i}")
                for i in range(self.K)
            ]
            for i in range(self.m_min, self.K - 1):
                self.model.add_implication(self.active[i + 1], self.active[i])
        else:
            self.active = [self.model.new_constant(1) for _ in range(self.K)]

        for i in range(self.K):
            act = self.active[i]
            is_opt_slot = self.optional_slots and i >= self.m_min
            if i == 0:
                x = self._var(0, 0, "x0")
                y = self._var(0, 0, "y0")
            elif is_opt_slot:
                x = self._var(0, W, f"x{i}")
                y = self._var(0, H, f"y{i}")
                self.model.add(x <= W - 1).only_enforce_if(act)
                self.model.add(y <= H - 1).only_enforce_if(act)
                self.model.add(x == W).only_enforce_if(~act)
                self.model.add(y == H).only_enforce_if(~act)
            else:
                x = self._var(0, W - 1, f"x{i}")
                y = self._var(0, H - 1, f"y{i}")

            if is_opt_slot:
                u = self._var(0, W, f"u{i}")
                v = self._var(0, H, f"v{i}")
                w = self._var(0, W, f"w{i}")
                h = self._var(0, H, f"h{i}")
                self.model.add(w >= 1).only_enforce_if(act)
                self.model.add(h >= 1).only_enforce_if(act)
                self.model.add(w == 0).only_enforce_if(~act)
                self.model.add(h == 0).only_enforce_if(~act)
                self.model.add(u == x + w)
                self.model.add(v == y + h)
                xi = self.model.new_optional_interval_var(x, w, u, act, f"xi{i}")
                yi = self.model.new_optional_interval_var(y, h, v, act, f"yi{i}")
                area = self._var(0, W * H, f"area{i}")
            else:
                u = self._var(1, W, f"u{i}")
                v = self._var(1, H, f"v{i}")
                w = self._var(1, W, f"w{i}")
                h = self._var(1, H, f"h{i}")
                self.model.add(w == u - x)
                self.model.add(h == v - y)
                xi = self.model.new_interval_var(x, w, u, f"xi{i}")
                yi = self.model.new_interval_var(y, h, v, f"yi{i}")
                area = self._var(1, W * H, f"area{i}")

            self.model.add_multiplication_equality(area, [w, h])

            pos = y * W + x + (0 if not is_opt_slot else i * (1 - act))
            if i > 0:
                self.model.add(positions[-1] < pos)
            positions.append(pos)

            self.rects.append((x, y, u, v))
            self.global_rects.append(
                (x + self.ox, y + self.oy, u + self.ox, v + self.oy)
            )
            self.widths.append(w)
            self.heights.append(h)
            self.areas.append(area)
            x_ints.append(xi)
            y_ints.append(yi)

            if is_opt_slot:
                t_top = self._flag()
                t_right = self._flag()
                t_bot = self._flag()
                t_left = self._flag()
                for lit in (t_top, t_right, t_bot, t_left):
                    self.model.add_implication(lit, act)
                self.model.add(y == 0).only_enforce_if(t_top)
                self.model.add(y >= 1).only_enforce_if([act, ~t_top])
                self.model.add(u == W).only_enforce_if(t_right)
                self.model.add(u <= W - 1).only_enforce_if([act, ~t_right])
                self.model.add(v == H).only_enforce_if(t_bot)
                self.model.add(v <= H - 1).only_enforce_if([act, ~t_bot])
                self.model.add(x == 0).only_enforce_if(t_left)
                self.model.add(x >= 1).only_enforce_if([act, ~t_left])
            else:
                t_top = self._literal(y, "eq", 0)
                t_right = self._literal(u, "eq", W)
                t_bot = self._literal(v, "eq", H)
                t_left = self._literal(x, "eq", 0)
            self.touch_outer.append((t_top, t_right, t_bot, t_left))

        self.model.add_no_overlap_2d(x_ints, y_ints)
        self.model.add(sum(self.areas) == W * H)

        for d, spans, starts, ends, full_len in (
            (0, self.widths, [r[0] for r in self.rects], [r[2] for r in self.rects], W),
            (2, self.widths, [r[0] for r in self.rects], [r[2] for r in self.rects], W),
            (3, self.heights, [r[1] for r in self.rects], [r[3] for r in self.rects], H),
            (1, self.heights, [r[1] for r in self.rects], [r[3] for r in self.rects], H),
        ):
            contribs = []
            edge_ivs = []
            for i in range(self.K):
                touch = self.touch_outer[i][d]
                c = self._var(0, full_len)
                self.model.add(c == spans[i]).only_enforce_if(touch)
                self.model.add(c == 0).only_enforce_if(~touch)
                contribs.append(c)
                edge_ivs.append(
                    self.model.new_optional_interval_var(
                        starts[i], spans[i], ends[i], touch, ""
                    )
                )
            self.model.add(sum(contribs) == full_len)
            self.model.add_no_overlap(edge_ivs)

    def _build_machines(self) -> None:
        p_specs = self.raw_parent["规格"]
        shape_totals = [0, 0, 0]
        for k, n in p_specs.items():
            shape_totals[SHAPE_INDEX[k]] += n

        for i in range(self.K):
            act = self.active[i]
            is_opt_slot = self.optional_slots and i >= self.m_min
            row: dict[str, Any] = {}
            for k, tot in p_specs.items():
                v = self._var(0, min(tot, self.cap), f"cnt_{i}_{k}")
                if is_opt_slot:
                    self.model.add(v == 0).only_enforce_if(~act)
                row[k] = v
                spec_row = SPECS[k]
                ins = spec_loads(spec_row["进货"])
                outs = spec_loads(spec_row["出货"])
                for it, rt in ins:
                    self.demand[i][it, rt].append(v)
                for it, rt in outs:
                    self.supply[i][it, rt].append(v)
                if "半圈种植" in k:
                    sp = self._var(0, min(tot, self.cap))
                    self.model.add(sp <= v)
                    plant_item = outs[0][0]
                    self.supply[i][plant_item, RATE_UNIT].append(-sp)
                    self.supply[i][plant_item, RATE_UNIT // 2].append(2 * sp)

            if self.fp.half_leaf_three_way and "砂叶半载粉碎" in row:
                tot_sc = p_specs["砂叶半载粉碎"]
                sc_var = self._var(0, min(tot_sc, self.cap))
                self.model.add(sc_var <= row["砂叶半载粉碎"])
                self.supply[i]["砂叶粉末", RATE_UNIT].append(-sc_var)
                self.supply[i]["砂叶粉末", RATE_UNIT // 2].append(2 * sc_var)

            self.counts.append(row)
            sh = [
                self._var(0, min(self.cap, shape_totals[s]), f"sh_{i}_{s}")
                for s in range(3)
            ]
            for s in range(3):
                self.model.add(
                    sh[s] == sum(v for k, v in row.items() if SHAPE_INDEX[k] == s)
                )
            self.model.add(sum(sh) <= self.cap)
            if is_opt_slot:
                self.model.add(sum(sh) == 0).only_enforce_if(~act)
            self.shape.append(sh)

        for k, tot in p_specs.items():
            self.model.add(sum(self.counts[i][k] for i in range(self.K)) == tot)
        if self.total_machines > self.K * self.cap:
            self.model.add_bool_or([])

    def _build_facilities(self) -> None:
        self.wall_penalty_expr: Any = 0
        self.core_sinks_total_expr: Any = 0
        self.parent_wall_quota: dict[str, int] | None = None
        if self.root_decide:
            self._build_root_facilities()
        else:
            self._build_local_facilities()

        self.device_outputs = [{tag:sum(row) for tag, row in data.items() if row}
                               for data in self.supply]
        self.device_inputs = [{tag:sum(row) for tag, row in data.items() if row}
                              for data in self.demand]
        self.device_demand = []
        for demands in self.demand:
            rates = defaultdict(int)
            for (item, rate), terms in demands.items():
                rates[item] += rate * sum(terms)
            self.device_demand.append(rates)

        # 成品和中间物料共用一种汇流器计数。没有相应来源时不生成空的
        # 合流选项，也不会为不存在的成品带建立整张块间网络。
        if self.fp.allow_product_merge:
            choices = product_merger_inputs(self.raw_parent)
            for i in range(self.K):
                for item, inputs in choices:
                    merge = self._flag()
                    if self.optional_slots and i >= self.m_min:
                        self.model.add_implication(merge, self.active[i])
                    for rate, n in Counter(inputs).items():
                        self.demand[i][item, rate].append(n * merge)
                    self.supply[i][item, sum(inputs)].append(merge)
                    self.merger_terms[i].append(merge)

    def _build_half_rate_junctions(self) -> None:
        """为所有含半速端口的非成品物料补充 1x1 分流器与汇流器完备转换（每座占 1 格）。"""
        half_rate = RATE_UNIT // 2
        half_items: set[str] = set()
        for i in range(self.K):
            for it, rt in set(self.supply[i]) | set(self.demand[i]):
                if it not in PRODUCTS and rt == half_rate:
                    half_items.add(it)
        for pin in self.raw_parent.get("过界带", []):
            if str(pin["货"]) not in PRODUCTS and int(pin["速"]) == half_rate:
                half_items.add(str(pin["货"]))
        if not half_items:
            return

        total_rate_by_item: Counter[str] = Counter()
        for k, n in self.raw_parent["规格"].items():
            for it, tot_r, _ in SPECS[k]["出货"]:
                if it in half_items:
                    total_rate_by_item[str(it)] += int(tot_r) * int(n)
        for pin in self.raw_parent.get("过界带", []):
            if pin["向"] == "进" and str(pin["货"]) in half_items:
                total_rate_by_item[str(pin["货"])] += int(pin["速"])

        for it in sorted(half_items):
            ub = max(1, min(self.W * self.H, total_rate_by_item[it] // RATE_UNIT + 1))
            for i in range(self.K):
                act = self.active[i]
                is_opt_slot = self.optional_slots and i >= self.m_min
                sp_j = self._var(0, ub)
                mg_j = self._var(0, ub)
                if is_opt_slot:
                    self.model.add(sp_j == 0).only_enforce_if(~act)
                    self.model.add(mg_j == 0).only_enforce_if(~act)
                if not self.proof_mode:
                    dir_sp = self._flag()
                    self.model.add(sp_j == 0).only_enforce_if(~dir_sp)
                    self.model.add(mg_j == 0).only_enforce_if(dir_sp)
                self.demand[i][it, RATE_UNIT].append(sp_j)
                self.supply[i][it, half_rate].append(2 * sp_j)
                self.demand[i][it, half_rate].append(2 * mg_j)
                self.supply[i][it, RATE_UNIT].append(mg_j)
                self.splitter_terms[i].append(sp_j)
                self.merger_terms[i].append(mg_j)

    def _build_root_facilities(self) -> None:
        """全厂根层联合优化：47 种空隙 + 核心/块级墙口矿种配额 + 核心合法贴边 + 空矩形 + 0..6 专收箱。"""
        max_gap_idx = len(WALL_GAP_LAYOUTS) - 1
        if self.fp.wall_policy == WallPolicy.FIXED_SPEC.value:
            self.gap_idx_var = self._var(0, 0, "gap_idx")
            self.core_src_var = self._var(
                CORE_OUTLET_TOTAL, CORE_OUTLET_TOTAL, "core_src"
            )
            active_layouts = (WALL_GAP_LAYOUTS[0],)
        else:
            self.gap_idx_var = self._var(0, max_gap_idx, "gap_idx")
            self.core_src_var = self._var(0, CORE_OUTLET_TOTAL, "core_src")
            active_layouts = WALL_GAP_LAYOUTS
            pen_table = [(g.index, g.h_penalty) for g in WALL_GAP_LAYOUTS]
            max_h_pen = max(g.h_penalty for g in WALL_GAP_LAYOUTS)
            pen_var = self._var(0, max_h_pen, "wall_h_pen")
            self.model.add_allowed_assignments([self.gap_idx_var, pen_var], pen_table)
            self.wall_penalty_expr = pen_var

        self.active_wall_layouts = tuple(active_layouts)
        self.core_iron_var = self._var(0, CORE_OUTLET_TOTAL, "core_iron")
        self.model.add(self.core_src_var + self.core_iron_var == CORE_OUTLET_TOTAL)

        left_table = [
            (g.index, cut_y, sum(t + 3 <= cut_y for t in g.left_starts))
            for g in active_layouts
            for cut_y in g.allowed_left_cuts
        ]
        bot_table = [
            (g.index, cut_x, sum(t + 3 <= cut_x for t in g.bottom_starts))
            for g in active_layouts
            for cut_x in g.allowed_bottom_cuts
        ]

        self.root_wall_ores: dict[tuple[int, str, str], Any] = {}
        wall_counts_per_block = [[0, 0] for _ in range(self.K)]
        for side_idx, (side, touch_d, table, max_coord) in enumerate(
            (("左", 3, left_table, self.H), ("下", 2, bot_table, self.W))
        ):
            for i in range(self.K):
                touch = self.touch_outer[i][touch_d]
                x, y, u, v = self.rects[i]
                lo_c, hi_c = (y, v) if side == "左" else (x, u)
                lo_al = self._var(0, max_coord)
                hi_al = self._var(0, max_coord)
                r_lo = self._var(0, WALL_PORT_PER_SIDE)
                r_hi = self._var(0, WALL_PORT_PER_SIDE)
                self.model.add_allowed_assignments([self.gap_idx_var, lo_al, r_lo], table)
                self.model.add_allowed_assignments([self.gap_idx_var, hi_al, r_hi], table)
                self.model.add(lo_c == lo_al).only_enforce_if(touch)
                self.model.add(hi_c == hi_al).only_enforce_if(touch)
                self.model.add(lo_al == 0).only_enforce_if(~touch)
                self.model.add(hi_al == 0).only_enforce_if(~touch)

                cnt_s = self._var(0, WALL_PORT_PER_SIDE)
                self.model.add(cnt_s == r_hi - r_lo).only_enforce_if(touch)
                self.model.add(cnt_s == 0).only_enforce_if(~touch)
                wall_counts_per_block[i][side_idx] = cnt_s

                for ore in ORES:
                    ov = self._var(0, WALL_PORT_PER_SIDE)
                    self.model.add(ov == 0).only_enforce_if(~touch)
                    self.root_wall_ores[i, side, ore] = ov
                    self.supply[i][ore, RATE_UNIT].append(ov)
                self.model.add(
                    sum(self.root_wall_ores[i, side, ore] for ore in ORES) == cnt_s
                )

        for i in range(self.K):
            self.left_wall_count.append(wall_counts_per_block[i][0])
            self.bot_wall_count.append(wall_counts_per_block[i][1])
            wc = self._var(0, WALL_PORT_TOTAL, f"wcnt_{i}")
            self.model.add(
                wc == wall_counts_per_block[i][0] + wall_counts_per_block[i][1]
            )
            self.wall_count.append(wc)
            iron_tot_i = self._var(0, WALL_PORT_TOTAL)
            src_tot_i = self._var(0, WALL_PORT_TOTAL)
            self.model.add(
                iron_tot_i
                == self.root_wall_ores[i, "左", "蓝铁矿"]
                + self.root_wall_ores[i, "下", "蓝铁矿"]
            )
            self.model.add(
                src_tot_i
                == self.root_wall_ores[i, "左", "源矿"]
                + self.root_wall_ores[i, "下", "源矿"]
            )
            self.block_wall_ore_vars.append({"蓝铁矿": iron_tot_i, "源矿": src_tot_i})

        self.model.add(
            self.core_iron_var
            + sum(self.block_wall_ore_vars[i]["蓝铁矿"] for i in range(self.K))
            == TOTAL_ORE_DEMAND["蓝铁矿"]
        )
        self.model.add(
            self.core_src_var
            + sum(self.block_wall_ore_vars[i]["源矿"] for i in range(self.K))
            == TOTAL_ORE_DEMAND["源矿"]
        )

        # 2) 核心自由定位与合法贴边（《求解约束.txt》核心离带真界）
        cx_max = self.w_root - _CORE_W
        cy_max = self.h_root - _CORE_H - 2
        self.cx_var = self._var(2, cx_max, "core_x")
        self.cy_var = self._var(0, cy_max, "core_y")
        self.axis_ud_var = self._flag("core_axis_ud")  # 1="上下", 0="左右"
        fixed_core = self.raw_parent["核心"]
        if fixed_core.get("左上") is not None:
            x0, y0 = fixed_core["左上"]
            self.model.add(self.cx_var == x0)
            self.model.add(self.cy_var == y0)
            self.model.add(self.axis_ud_var == int(fixed_core["取货轴"] == "上下"))
        self.model.add(self.cy_var >= 1).only_enforce_if(self.axis_ud_var)
        self.model.add(self.cy_var <= cy_max - 2).only_enforce_if(self.axis_ud_var)
        self.model.add(self.cx_var >= 2).only_enforce_if(self.axis_ud_var)
        self.model.add(self.cx_var >= 4).only_enforce_if(~self.axis_ud_var)
        self.model.add(self.cx_var <= cx_max - 1).only_enforce_if(~self.axis_ud_var)
        self.model.add(self.cy_var <= cy_max).only_enforce_if(~self.axis_ud_var)

        cx_is_2 = self._literal(self.cx_var, "eq", 2)
        cy_is_bot = self._literal(self.cy_var, "eq", cy_max)
        self.model.add(self.cy_var >= 1).only_enforce_if(cx_is_2)
        self.model.add(self.cx_var >= 2).only_enforce_if(cy_is_bot)
        self.model.add(self.cx_var <= cx_max - 1).only_enforce_if(cy_is_bot)

        if self.fp.wall_policy == WallPolicy.FIXED_SPEC.value:
            self.model.add(cx_is_2 == 0)
            self.model.add(cy_is_bot == 0)
        else:
            valid_cx2_pairs = [
                (g.index, cy_v)
                for g in active_layouts
                for cy_v in range(1, cy_max + 1)
                if sum(cy_v <= t + 1 < cy_v + _CORE_H for t in g.left_starts) <= 2
                and not any(
                    rects_overlap((2, cy_v, _CORE_W, _CORE_H), [0, t, 1, 3])
                    for t in g.left_starts
                )
            ]
            if valid_cx2_pairs:
                g_c2 = self._var(0, max_gap_idx)
                y_c2 = self._var(1, cy_max)
                self.model.add_allowed_assignments([g_c2, y_c2], valid_cx2_pairs)
                self.model.add(self.gap_idx_var == g_c2).only_enforce_if(cx_is_2)
                self.model.add(self.cy_var == y_c2).only_enforce_if(cx_is_2)
            else:
                self.model.add(cx_is_2 == 0)

            valid_cy_bot_pairs = [
                (g.index, cx_v)
                for g in active_layouts
                for cx_v in range(2, cx_max)
                if sum(cx_v <= t + 1 < cx_v + _CORE_W for t in g.bottom_starts) <= 2
                and not any(
                    rects_overlap(
                        (cx_v, cy_max, _CORE_W, _CORE_H),
                        [t, self.h_root - 1, 3, 1],
                    )
                    for t in g.bottom_starts
                )
            ]
            if valid_cy_bot_pairs:
                g_cb = self._var(0, max_gap_idx)
                x_cb = self._var(2, cx_max - 1)
                self.model.add_allowed_assignments([g_cb, x_cb], valid_cy_bot_pairs)
                self.model.add(self.gap_idx_var == g_cb).only_enforce_if(cy_is_bot)
                self.model.add(self.cx_var == x_cb).only_enforce_if(cy_is_bot)
            else:
                self.model.add(cy_is_bot == 0)

        self.core_owners = [self._flag(f"core_own_{i}") for i in range(self.K)]
        self.model.add_exactly_one(self.core_owners)
        for i in range(self.K):
            on = self.core_owners[i]
            if self.optional_slots and i >= self.m_min:
                self.model.add_implication(on, self.active[i])
            x, y, u, v = self.rects[i]
            self.model.add(x <= self.cx_var).only_enforce_if(on)
            self.model.add(self.cx_var + _CORE_W <= u).only_enforce_if(on)
            self.model.add(y <= self.cy_var).only_enforce_if(on)
            self.model.add(self.cy_var + _CORE_H <= v).only_enforce_if(on)
            self.has_core.append(on)

            c_src_i = self._var(0, CORE_OUTLET_TOTAL)
            c_iron_i = self._var(0, CORE_OUTLET_TOTAL)
            self.model.add(c_src_i == self.core_src_var).only_enforce_if(on)
            self.model.add(c_src_i == 0).only_enforce_if(~on)
            self.model.add(c_iron_i == self.core_iron_var).only_enforce_if(on)
            self.model.add(c_iron_i == 0).only_enforce_if(~on)
            self.supply[i]["源矿", RATE_UNIT].append(c_src_i)
            self.supply[i]["蓝铁矿", RATE_UNIT].append(c_iron_i)

        # 3) 全局空矩形 [rx, ry, rw, rh] 自由决策与跨块截交（兼容 [6, 6] 尺寸型与 [x, y, w, h] 定点型）
        max_res_span = self.w_root - 2
        if self.optimize_empty_rect:
            self.rx_var = self._var(2, self.w_root - _MIN_EMPTY_SIDE, "res_x")
            self.ry_var = self._var(0, self.h_root - 2 - _MIN_EMPTY_SIDE, "res_y")
            self.rw_var = self._var(_MIN_EMPTY_SIDE, max_res_span, "res_w")
            self.rh_var = self._var(_MIN_EMPTY_SIDE, max_res_span, "res_h")
        elif self.target_empty_rect is not None and len(self.target_empty_rect) == 4:
            rx0, ry0, rw0, rh0 = self.target_empty_rect
            self.rx_var = self._var(rx0, rx0, "res_x")
            self.ry_var = self._var(ry0, ry0, "res_y")
            self.rw_var = self._var(rw0, rw0, "res_w")
            self.rh_var = self._var(rh0, rh0, "res_h")
        else:
            if self.target_empty_rect is not None and len(self.target_empty_rect) == 2:
                bw0, bh0 = self.target_empty_rect
            elif self.raw_parent.get("空地"):
                er0 = self.raw_parent["空地"][0]
                bw0, bh0 = (
                    (int(er0[0]), int(er0[1]))
                    if len(er0) == 2
                    else (int(er0[2]), int(er0[3]))
                )
            else:
                bw0, bh0 = _MIN_EMPTY_SIDE, _MIN_EMPTY_SIDE
            self.rx_var = self._var(2, self.w_root - min(bw0, bh0), "res_x")
            self.ry_var = self._var(0, self.h_root - 2 - min(bw0, bh0), "res_y")
            if bw0 == bh0:
                self.rw_var = self._var(bw0, bw0, "res_w")
                self.rh_var = self._var(bh0, bh0, "res_h")
            else:
                rot_r = self._flag("res_rot")
                self.rw_var = self._var(min(bw0, bh0), max(bw0, bh0), "res_w")
                self.rh_var = self._var(min(bw0, bh0), max(bw0, bh0), "res_h")
                self.model.add(self.rw_var == bw0 + (bh0 - bw0) * rot_r)
                self.model.add(self.rh_var == bh0 + (bw0 - bh0) * rot_r)

        self.ru_var = self._var(2 + _MIN_EMPTY_SIDE, self.w_root, "res_u")
        self.rv_var = self._var(_MIN_EMPTY_SIDE, self.h_root - 2, "res_v")
        self.model.add(self.ru_var == self.rx_var + self.rw_var)
        self.model.add(self.rv_var == self.ry_var + self.rh_var)
        # 《求解约束:106》角区：不含左下内角格 (2, h_root - 3)
        self.model.add_bool_or(
            [self._ge(self.rx_var, 3), self._literal(self.rv_var, "le", self.h_root - 3)]
        )
        # 空矩形与核心 9x9 本体及两侧 6 个出矿邻格完全互斥
        self.model.add_bool_or(
            [
                self._literal(self.cx_var + _CORE_W - self.rx_var, "le", 0),
                self._literal(self.ru_var - self.cx_var, "le", 0),
                self._literal(self.cy_var + _CORE_H - self.ry_var, "le", 0),
                self._literal(self.rv_var - self.cy_var, "le", 0),
            ]
        )
        self.model.add_bool_or(
            [
                ~self.axis_ud_var,
                self._literal(self.cx_var + (_CORE_W - 1) - self.rx_var, "le", 0),
                self._literal(self.ru_var - (self.cx_var + 1), "le", 0),
                self._literal(self.cy_var + (_CORE_H + 1) - self.ry_var, "le", 0),
                self._literal(self.rv_var - (self.cy_var - 1), "le", 0),
            ]
        )
        self.model.add_bool_or(
            [
                self.axis_ud_var,
                self._literal(self.cx_var + (_CORE_W + 1) - self.rx_var, "le", 0),
                self._literal(self.ru_var - (self.cx_var - 1), "le", 0),
                self._literal(self.cy_var + (_CORE_H - 1) - self.ry_var, "le", 0),
                self._literal(self.rv_var - (self.cy_var + 1), "le", 0),
            ]
        )

        self.total_res_area = self._var(
            _MIN_EMPTY_SIDE * _MIN_EMPTY_SIDE, self.w_root * self.h_root, "tot_res_area"
        )
        self.model.add_multiplication_equality(
            self.total_res_area, [self.rw_var, self.rh_var]
        )
        self.res_short_side = self._min_var(
            [self.rw_var, self.rh_var], _MIN_EMPTY_SIDE, max_res_span
        )
        if self.optimize_empty_rect and self.best_lower_bound[0] > 0:
            la, ls = self.best_lower_bound
            self.model.add(self.total_res_area >= la)
            self.model.add_bool_or(
                [
                    self._ge(self.total_res_area, la + 1),
                    self._ge(self.res_short_side, ls + 1),
                ]
            )

        for i in range(self.K):
            x, y, u, v = self.rects[i]
            ix0 = self._max_var([x, self.rx_var], 0, self.w_root)
            iy0 = self._max_var([y, self.ry_var], 0, self.h_root)
            ix1 = self._min_var([u, self.ru_var], 0, self.w_root)
            iy1 = self._min_var([v, self.rv_var], 0, self.h_root)
            ow = self._max_var([0, ix1 - ix0], 0, self.w_root)
            oh = self._max_var([0, iy1 - iy0], 0, self.h_root)
            ra = self._var(0, self.w_root * self.h_root, f"ra_{i}")
            self.model.add_multiplication_equality(ra, [ow, oh])
            self.reserve_area.append(ra)
            self.reserve_intersections[i].append((ix0, iy0, ow, oh, ra))
        self.active_reserve_rects = [(self.rx_var, self.ry_var, self.ru_var, self.rv_var)]

        # 4) 0..6 座单品专收协议储存箱与核心存货口自由拆分
        self.bat_box_slots: list[tuple[Any, dict[int, Any], list[Any]]] = []
        self.cap_box_slots: list[tuple[Any, dict[int, Any], list[Any]]] = []
        block_box_flags: list[list[Any]] = [[] for _ in range(self.K)]

        bat_rates = (4, 8, 12) if self.fp.allow_product_merge else (4,)
        bat_rate_ub = {4: 3, 8: 1, 12: 1}
        key_mult_inlet = self.K + 1
        key_mult_rate = key_mult_inlet * (BOX_MAX_INLETS + 1)
        prev_bat_key = None
        for b in range(3):
            on = self._flag(f"bat_box_on_{b}")
            r_vars = {r: self._var(0, bat_rate_ub[r]) for r in bat_rates}
            tot_inlets = sum(r_vars.values())
            self.model.add(tot_inlets == 0).only_enforce_if(~on)
            self.model.add(tot_inlets >= 1).only_enforce_if(on)
            self.model.add(tot_inlets <= BOX_MAX_INLETS)
            owners = [self._flag(f"bat_own_{b}_{i}") for i in range(self.K)]
            self.model.add(sum(owners) == on)
            for i in range(self.m_min, self.K):
                if self.optional_slots:
                    self.model.add_implication(owners[i], self.active[i])
            owner_idx_expr = sum((self.K - idx) * owners[idx] for idx in range(self.K))
            slot_key = (
                key_mult_rate * sum((r // 4) * v for r, v in r_vars.items())
                + key_mult_inlet * tot_inlets
                + owner_idx_expr
            )
            if prev_bat_key is not None:
                self.model.add(slot_key <= prev_bat_key)
            prev_bat_key = slot_key
            for i in range(self.K):
                block_box_flags[i].append(owners[i])
                for r, rv in r_vars.items():
                    dem_bi = self._var(0, bat_rate_ub[r])
                    self.model.add(dem_bi == rv).only_enforce_if(owners[i])
                    self.model.add(dem_bi == 0).only_enforce_if(~owners[i])
                    self.demand[i]["高容谷地电池", r].append(dem_bi)
            self.bat_box_slots.append((on, r_vars, owners))

        cap_rates = (3, 4, 7, 8, 11) if self.fp.allow_product_merge else (3, 4)
        cap_rate_ub = {3: 1, 4: 2, 7: 1, 8: 1, 11: 1}
        prev_cap_key = None
        for c in range(3):
            on = self._flag(f"cap_box_on_{c}")
            r_vars = {r: self._var(0, cap_rate_ub[r]) for r in cap_rates}
            tot_inlets = sum(r_vars.values())
            self.model.add(tot_inlets == 0).only_enforce_if(~on)
            self.model.add(tot_inlets >= 1).only_enforce_if(on)
            self.model.add(tot_inlets <= BOX_MAX_INLETS)
            owners = [self._flag(f"cap_own_{c}_{i}") for i in range(self.K)]
            self.model.add(sum(owners) == on)
            for i in range(self.m_min, self.K):
                if self.optional_slots:
                    self.model.add_implication(owners[i], self.active[i])
            owner_idx_expr = sum((self.K - idx) * owners[idx] for idx in range(self.K))
            slot_key = (
                key_mult_rate * sum(r * v for r, v in r_vars.items())
                + key_mult_inlet * tot_inlets
                + owner_idx_expr
            )
            if prev_cap_key is not None:
                self.model.add(slot_key <= prev_cap_key)
            prev_cap_key = slot_key
            for i in range(self.K):
                block_box_flags[i].append(owners[i])
                for r, rv in r_vars.items():
                    dem_ci = self._var(0, cap_rate_ub[r])
                    self.model.add(dem_ci == rv).only_enforce_if(owners[i])
                    self.model.add(dem_ci == 0).only_enforce_if(~owners[i])
                    self.demand[i]["精选荞愈胶囊", r].append(dem_ci)
            self.cap_box_slots.append((on, r_vars, owners))

        self.core_bat_vars = {r: self._var(0, bat_rate_ub[r]) for r in bat_rates}
        self.core_cap_vars = {r: self._var(0, cap_rate_ub[r]) for r in cap_rates}
        self.core_bat4_var = self.core_bat_vars[4]
        self.core_cap4_var = self.core_cap_vars[4]
        self.core_cap3_var = self.core_cap_vars[3]

        all_bat_by_r = {
            r: self.core_bat_vars[r] + sum(s[1][r] for s in self.bat_box_slots)
            for r in bat_rates
        }
        self.model.add(sum((r // 4) * v for r, v in all_bat_by_r.items()) == 3)

        all_cap_by_r = {
            r: self.core_cap_vars[r] + sum(s[1][r] for s in self.cap_box_slots)
            for r in cap_rates
        }
        fours_used = (
            all_cap_by_r[4]
            + all_cap_by_r.get(7, 0)
            + 2 * all_cap_by_r.get(8, 0)
            + 2 * all_cap_by_r.get(11, 0)
        )
        threes_used = (
            all_cap_by_r[3] + all_cap_by_r.get(7, 0) + all_cap_by_r.get(11, 0)
        )
        self.model.add(fours_used == 2)
        self.model.add(threes_used == 1)

        tot_core_sinks = sum(self.core_bat_vars.values()) + sum(
            self.core_cap_vars.values()
        )
        self.core_sinks_total_expr = tot_core_sinks
        if self.fp.storage_policy == StoragePolicy.CORE_DIRECT_0.value:
            for on_b, _, _ in self.bat_box_slots:
                self.model.add(on_b == 0)
            for on_c, _, _ in self.cap_box_slots:
                self.model.add(on_c == 0)
        elif self.fp.storage_policy == StoragePolicy.TWO_BOXES.value:
            self.model.add(tot_core_sinks == 0)
            self.model.add(self.bat_box_slots[0][0] == 1)
            self.model.add(self.bat_box_slots[1][0] == 0)
            self.model.add(self.bat_box_slots[2][0] == 0)
            self.model.add(self.cap_box_slots[0][0] == 1)
            self.model.add(self.cap_box_slots[1][0] == 0)
            self.model.add(self.cap_box_slots[2][0] == 0)

        half_inlets = CORE_INLET_TOTAL // 2
        touch_top_core = self._flag()
        self.model.add_min_equality(
            touch_top_core, [self._literal(self.cy_var, "eq", 0), ~self.axis_ud_var]
        )
        touch_right_core = self._flag()
        self.model.add_min_equality(
            touch_right_core,
            [self._literal(self.cx_var, "eq", cx_max), self.axis_ud_var],
        )
        self.model.add(
            tot_core_sinks
            <= CORE_INLET_TOTAL
            - half_inlets * touch_top_core
            - half_inlets * touch_right_core
        )

        for i in range(self.K):
            on = self.core_owners[i]
            for r, c_var in self.core_bat_vars.items():
                dv = self._var(0, bat_rate_ub[r])
                self.model.add(dv == c_var).only_enforce_if(on)
                self.model.add(dv == 0).only_enforce_if(~on)
                self.demand[i]["高容谷地电池", r].append(dv)
            for r, c_var in self.core_cap_vars.items():
                dv = self._var(0, cap_rate_ub[r])
                self.model.add(dv == c_var).only_enforce_if(on)
                self.model.add(dv == 0).only_enforce_if(~on)
                self.demand[i]["精选荞愈胶囊", r].append(dv)

            bc = self._var(0, MAX_DEDICATED_BOXES, f"bxcnt_{i}")
            self.model.add(bc == sum(block_box_flags[i]))
            self.box_count.append(bc)

    def _local_placement_vars(self):
        if self.mobility.core:
            yield from zip((self.cx_var, self.cy_var), self.raw_parent["核心"]["左上"])
            yield self.axis_ud_var, int(self.raw_parent["核心"]["取货轴"] == "上下")
        if self.mobility.reserve_size:
            yield from zip((self.rx_var, self.ry_var), self.raw_parent["空地"][0][:2])

    def _protect_local_facilities(self, reserves):
        """只在所属大区内移动，保留墙口、指定桩、钉口和原题的空地限制。"""
        q = self.raw_parent
        rectangles = list(reserves)
        if self.cx_var is not None:
            rectangles.append((self.cx_var, self.cy_var, _CORE_W, _CORE_H))
        rectangles.extend(wall_port_rect(w, q["根框"]) for w in q["墙口"])
        rectangles.extend((x, y, 2, 2) for x, y in q["供电"]["fixed_poles"])
        self.model.add_no_overlap_2d(
            [self.model.new_fixed_size_interval_var(x, w, "") for x, y, w, h in rectangles],
            [self.model.new_fixed_size_interval_var(y, h, "") for x, y, w, h in rectangles],
        )
        if self.mobility.reserve_size:
            x, y, w, h = reserves[0]
            if self.mobility.full_walls:
                self.model.add(x >= 2)
                self.model.add(y + h <= self.h_root - 2)
                self.model.add_bool_or([self._ge(x, 3), self._literal(y+h, "le", self.h_root-3)])
            for pin in q["过界带"]:
                if pin.get("格") is None:
                    continue
                px, py = boundary_cell(q["框"], pin["边"], pin["格"])
                self.model.add_bool_or([
                    self._ge(x, px + 1), self._literal(x + w, "le", px),
                    self._ge(y, py + 1), self._literal(y + h, "le", py),
                ])

    def _build_local_facilities(self) -> None:
        """子块层（或固定设施根层）：精确分发墙口（含块级墙口配额流转）、核心、成品箱与跨缝截交空地。"""
        p_walls = self.raw_parent.get("墙口", [])
        self.parent_wall_quota = extract_wall_ore_quota(self.raw_parent)

        left_starts = [int(wp["起"]) for wp in p_walls if wp["边"] == "左"]
        bot_starts = [int(wp["起"]) for wp in p_walls if wp["边"] == "下"]
        if left_starts and self.ox == 0:
            allowed_y = [
                v - self.oy
                for v in allowed_wall_cuts(left_starts, self.h_root)
                if self.oy <= v <= self.oy + self.H
            ]
            dom_y = cp.Domain.from_values(allowed_y)
            for i in range(self.K):
                t_left = self.touch_outer[i][3]
                y_al = self.model.new_int_var_from_domain(dom_y, "")
                v_al = self.model.new_int_var_from_domain(dom_y, "")
                self.model.add(self.rects[i][1] == y_al).only_enforce_if(t_left)
                self.model.add(self.rects[i][3] == v_al).only_enforce_if(t_left)
        if bot_starts and self.oy + self.H == self.h_root:
            allowed_x = [
                v - self.ox
                for v in allowed_wall_cuts(bot_starts, self.w_root)
                if self.ox <= v <= self.ox + self.W
            ]
            dom_x = cp.Domain.from_values(allowed_x)
            for i in range(self.K):
                t_bot = self.touch_outer[i][2]
                x_al = self.model.new_int_var_from_domain(dom_x, "")
                u_al = self.model.new_int_var_from_domain(dom_x, "")
                self.model.add(self.rects[i][0] == x_al).only_enforce_if(t_bot)
                self.model.add(self.rects[i][2] == u_al).only_enforce_if(t_bot)

        wall_flags_per_block: list[list[Any]] = [[] for _ in range(self.K)]
        left_flags_per_block: list[list[Any]] = [[] for _ in range(self.K)]
        bot_flags_per_block: list[list[Any]] = [[] for _ in range(self.K)]
        self.fixed_wall_owners: list[list[Any]] = []
        for wp in p_walls:
            wx, wy, ww, wh = wall_port_rect(wp, (self.w_root, self.h_root))
            is_left_wp = wp["边"] == "左"
            owners = [self._flag() for _ in range(self.K)]
            self.model.add_exactly_one(owners)
            self.fixed_wall_owners.append(owners)
            for i, on in enumerate(owners):
                if self.optional_slots and i >= self.m_min:
                    self.model.add_implication(on, self.active[i])
                X, Y, U, V = self.global_rects[i]
                self.model.add(X <= wx).only_enforce_if(on)
                self.model.add(wx + ww <= U).only_enforce_if(on)
                self.model.add(Y <= wy).only_enforce_if(on)
                self.model.add(wy + wh <= V).only_enforce_if(on)
                wall_flags_per_block[i].append(on)
                if is_left_wp:
                    left_flags_per_block[i].append(on)
                else:
                    bot_flags_per_block[i].append(on)
                if self.parent_wall_quota is None and wp.get("矿") in ORES:
                    self.supply[i][str(wp["矿"]), RATE_UNIT].append(on)

        self._sub_left_flags = left_flags_per_block
        self._sub_bot_flags = bot_flags_per_block
        for i in range(self.K):
            self.left_wall_count.append(None)
            self.bot_wall_count.append(None)
            wc = self._var(0, len(p_walls), f"wcnt_{i}")
            self.model.add(wc == sum(wall_flags_per_block[i]))
            self.wall_count.append(wc)

        if self.parent_wall_quota is not None and p_walls:
            all_active_parent = sum(self.parent_wall_quota.values()) == len(p_walls)
            for i in range(self.K):
                act = self.active[i]
                is_opt_slot = self.optional_slots and i >= self.m_min
                ore_map_i: dict[str, Any] = {}
                for ore in ORES:
                    ub_o = min(len(p_walls), int(self.parent_wall_quota.get(ore, 0)))
                    ov = self._var(0, ub_o, f"wq_{i}_{ore}")
                    if is_opt_slot:
                        self.model.add(ov == 0).only_enforce_if(~act)
                    ore_map_i[ore] = ov
                    self.supply[i][ore, RATE_UNIT].append(ov)
                if all_active_parent:
                    self.model.add(sum(ore_map_i.values()) == self.wall_count[i])
                else:
                    self.model.add(sum(ore_map_i.values()) <= self.wall_count[i])
                self.block_wall_ore_vars.append(ore_map_i)
            for ore in ORES:
                self.model.add(
                    sum(self.block_wall_ore_vars[i][ore] for i in range(self.K))
                    == int(self.parent_wall_quota.get(ore, 0))
                )
        else:
            for i in range(self.K):
                iron_expr = sum(
                    self.fixed_wall_owners[w_idx][i]
                    for w_idx, wp in enumerate(p_walls)
                    if wp.get("矿") == "蓝铁矿"
                )
                src_expr = sum(
                    self.fixed_wall_owners[w_idx][i]
                    for w_idx, wp in enumerate(p_walls)
                    if wp.get("矿") == "源矿"
                )
                self.block_wall_ore_vars.append(
                    {"蓝铁矿": iron_expr, "源矿": src_expr}
                )

        # 2) 核心
        core = self.raw_parent.get("核心")
        if core is not None:
            cx, cy = map(int, core["左上"])
            axis = int(core["取货轴"] == "上下")
            if self.mobility.core:
                cx = self._var(self.ox, self.ox + self.W - _CORE_W, "core_x")
                cy = self._var(self.oy, self.oy + self.H - _CORE_H, "core_y")
                axis = self._flag("core_axis_ud")
                for side, _, _ in parse_core_ores(core.get("出矿", [])):
                    if side:
                        self.model.add(axis == int(side in ("上", "下")))
            self.cx_var, self.cy_var, self.axis_ud_var = cx, cy, axis
            owners = [self._flag(f"core_own_{i}") for i in range(self.K)]
            self.model.add_exactly_one(owners)
            self.core_owners = owners
            core_ores = parse_core_ores(core.get("出矿", []))
            core_sinks = parse_core_sinks(core.get("收货", []))
            self.core_sinks_total_expr = len(core_sinks)
            for i, on in enumerate(owners):
                if self.optional_slots and i >= self.m_min:
                    self.model.add_implication(on, self.active[i])
                X, Y, U, V = self.global_rects[i]
                self.model.add(X <= cx).only_enforce_if(on)
                self.model.add(cx + _CORE_W <= U).only_enforce_if(on)
                self.model.add(Y <= cy).only_enforce_if(on)
                self.model.add(cy + _CORE_H <= V).only_enforce_if(on)
                self.has_core.append(on)
                for _, ore, num in core_ores:
                    self.supply[i][ore, RATE_UNIT].append(num * on)
                for it, rt in core_sinks:
                    self.demand[i][it, rt].append(on)
        else:
            self.cx_var = self.cy_var = None
            self.core_owners = [0] * self.K
            self.has_core = [0] * self.K

        # 3) 空地
        p_reserves = clip_empty_rect(
            self.raw_parent.get("空地", []), self.raw_parent["框"]
        )
        if self.mobility.reserve_size:
            rw, rh = self.mobility.reserve_size
            self.rx_var = self._var(self.ox, self.ox + self.W - rw, "res_x")
            self.ry_var = self._var(self.oy, self.oy + self.H - rh, "res_y")
            self.rw_var, self.rh_var = rw, rh
            p_reserves = [(self.rx_var, self.ry_var, rw, rh)]
        if self.mobility.active:
            self._protect_local_facilities(p_reserves)
        self.active_reserve_rects = [
            (rx, ry, rx + rw, ry + rh) for rx, ry, rw, rh in p_reserves
        ]
        tot_parent_res = sum(rw * rh for _, _, rw, rh in p_reserves)
        for i in range(self.K):
            X, Y, U, V = self.global_rects[i]
            ra_parts = []
            for rx, ry, rw, rh in p_reserves:
                ru, rv = rx + rw, ry + rh
                ix0 = self._max_var([X, rx], self.ox, self.ox + self.W)
                iy0 = self._max_var([Y, ry], self.oy, self.oy + self.H)
                ix1 = self._min_var([U, ru], self.ox, self.ox + self.W)
                iy1 = self._min_var([V, rv], self.oy, self.oy + self.H)
                ow = self._max_var([0, ix1 - ix0], 0, rw)
                oh = self._max_var([0, iy1 - iy0], 0, rh)
                ra = self._var(0, rw * rh)
                self.model.add_multiplication_equality(ra, [ow, oh])
                ra_parts.append(ra)
                self.reserve_intersections[i].append((ix0, iy0, ow, oh, ra))
            tot_i = self._var(0, tot_parent_res, f"ra_{i}")
            self.model.add(tot_i == sum(ra_parts))
            self.reserve_area.append(tot_i)

        # 4) 成品箱
        p_boxes = self.raw_parent.get("成品箱", [])
        self.fixed_box_owners: list[list[Any]] = []
        box_flags_per_block: list[list[Any]] = [[] for _ in range(self.K)]
        for box in p_boxes:
            owners = [self._flag() for _ in range(self.K)]
            self.model.add_exactly_one(owners)
            self.fixed_box_owners.append(owners)
            for i, on in enumerate(owners):
                if self.optional_slots and i >= self.m_min:
                    self.model.add_implication(on, self.active[i])
                box_flags_per_block[i].append(on)
                for it, rt in box["带"]:
                    self.demand[i][str(it), int(rt)].append(on)
        for i in range(self.K):
            bc = self._var(0, len(p_boxes), f"bxcnt_{i}")
            self.model.add(bc == sum(box_flags_per_block[i]))
            self.box_count.append(bc)

    def _build_rigid_envelopes(self) -> None:
        max_boxes = (
            MAX_DEDICATED_BOXES
            if self.root_decide
            else len(self.raw_parent.get("成品箱", []))
        )
        p_shapes = [0, 0, 0]
        for k, n in self.raw_parent["规格"].items():
            p_shapes[SHAPE_INDEX[k]] += n
        totals = (p_shapes[0] + max_boxes, p_shapes[1], p_shapes[2])
        self._rigid_totals = totals

        s0_w, s0_h = SIZES3[0]
        s1_w, s1_h = SIZES3[1]
        s2_w, s2_h = SIZES3[2]

        for i in range(self.K):
            act = self.active[i]
            r0 = self._var(0, totals[0], f"rig0_{i}")
            self.model.add(r0 == self.shape[i][0] + self.box_count[i])
            r_row = [r0, self.shape[i][1], self.shape[i][2]]
            self.rigid_shape.append(r_row)

            w_i, h_i = self.widths[i], self.heights[i]
            has_r0 = self._ge(r0, 1)
            self.model.add(w_i >= s0_w).only_enforce_if([act, has_r0])
            self.model.add(h_i >= s0_h).only_enforce_if([act, has_r0])
            has_r1 = self._ge(r_row[1], 1)
            self.model.add(w_i >= s1_w).only_enforce_if([act, has_r1])
            self.model.add(h_i >= s1_h).only_enforce_if([act, has_r1])
            has_r2 = self._ge(r_row[2], 1)
            r2_h = self._flag()
            self.model.add(w_i >= s2_w).only_enforce_if([act, has_r2, r2_h])
            self.model.add(h_i >= s2_h).only_enforce_if([act, has_r2, r2_h])
            self.model.add(w_i >= s2_h).only_enforce_if([act, has_r2, ~r2_h])
            self.model.add(h_i >= s2_w).only_enforce_if([act, has_r2, ~r2_h])

        # 零魔数静态预装：所有一维整边不可行包络 + 双刚体成对互斥包络（sum(inv)<=2）+ 进程级热命中继承
        for inv, bw, bh in frontier_clauses_for_totals(totals, self.W, self.H):
            if bw >= self.W or bh >= self.H or sum(inv) <= 2:
                self._add_bare_clause_all_slots(inv, bw, bh)
        with _WARM_CACHE_LOCK:
            warm_bares = list(_WARM_BARE_CLAUSES)
        for inv, bw, bh in warm_bares:
            if all(inv[s] <= totals[s] for s in range(3)):
                self._add_bare_clause_all_slots(inv, min(bw, self.W), min(bh, self.H))

    def _add_bare_clause_all_slots(
        self, inv: tuple[int, int, int], bw: int, bh: int
    ) -> None:
        key = (inv, int(bw), int(bh))
        if key in self._installed_bare_keys:
            return
        self._installed_bare_keys.add(key)
        for i in range(self.K):
            r_row = self.rigid_shape[i]
            w_i, h_i = self.widths[i], self.heights[i]
            terms = []
            if self.optional_slots and i >= self.m_min:
                terms.append(~self.active[i])
            for s_idx, need in enumerate(inv):
                if need > 0:
                    terms.append(~self._ge(r_row[s_idx], need))
            if bw < self.W:
                terms.append(self._ge(w_i, bw + 1))
            if bh < self.H:
                terms.append(self._ge(h_i, bh + 1))
            self.model.add_bool_or(terms)

    def install_bare_envelope_cut(self, bad_block_q: dict[str, Any]) -> bool:
        """为触发 bare_table 不可装箱的子块向全部槽位注入零误杀单调刚体包络割并记入热继承缓存。"""
        inv = rigid_counts(bad_block_q)
        bw, bh = int(bad_block_q["框"][2]), int(bad_block_q["框"][3])
        installed = False
        max_lookup = _MAX_BARE_LOOKUP_SUM
        for k_sum in range(1, min(max_lookup, sum(inv)) + 1):
            for n0 in range(min(inv[0], k_sum) + 1):
                for n1 in range(min(inv[1], k_sum - n0) + 1):
                    n2 = k_sum - n0 - n1
                    if n2 > inv[2]:
                        continue
                    sub = (n0, n1, n2)
                    for mw, mh in bare_impossible_bounds(sub):
                        if bw <= mw and bh <= mh:
                            self._add_bare_clause_all_slots(sub, mw, mh)
                            with _WARM_CACHE_LOCK:
                                _WARM_BARE_CLAUSES.add((sub, mw, mh))
                            if mw != mh:
                                self._add_bare_clause_all_slots(sub, mh, mw)
                                with _WARM_CACHE_LOCK:
                                    _WARM_BARE_CLAUSES.add((sub, mh, mw))
                            installed = True
            if installed:
                break
        if not installed:
            self._add_bare_clause_all_slots(inv, bw, bh)
            with _WARM_CACHE_LOCK:
                _WARM_BARE_CLAUSES.add((inv, bw, bh))
            if bw != bh:
                self._add_bare_clause_all_slots(inv, bh, bw)
                with _WARM_CACHE_LOCK:
                    _WARM_BARE_CLAUSES.add((inv, bh, bw))
            installed = True
        return installed

    def _build_flows(self) -> None:
        tag_set: set[tuple[str, int]] = set()
        for i in range(self.K):
            tag_set.update(self.supply[i].keys())
            tag_set.update(self.demand[i].keys())
        for pin in self.raw_parent.get("过界带", []):
            tag_set.add((str(pin["货"]), int(pin["速"])))
        self.tags = sorted(tag_set)

        # 同一条路径能多次穿过同一条公边。双向合计受可用格边数限制，
        # 不能用全厂的源头带数限制某一方向的穿越次数。
        max_dim = max(self.W, self.H)
        has_left_walls = self.ox == 0 and (
            self.root_decide
            or any(wp["边"] == "左" for wp in self.raw_parent.get("墙口", []))
        )
        has_bot_walls = (self.oy + self.H == self.h_root) and (
            self.root_decide
            or any(wp["边"] == "下" for wp in self.raw_parent.get("墙口", []))
        )

        self.in_flows: list[dict[tuple[str, int], list[Any]]] = [
            defaultdict(list) for _ in range(self.K)
        ]
        self.out_flows: list[dict[tuple[str, int], list[Any]]] = [
            defaultdict(list) for _ in range(self.K)
        ]
        self.block_total_pins: list[list[Any]] = [[] for _ in range(self.K)]
        all_internal_flows: list[Any] = []

        for i in range(self.K):
            Xi, Yi, Ui, Vi = self.global_rects[i]
            act_i = self.active[i]
            for j in range(i + 1, self.K):
                Xj, Yj, Uj, Vj = self.global_rects[j]
                act_j = self.active[j]
                lo_y = self._max_var([Yi, Yj], self.oy, self.oy + self.H)
                hi_y = self._min_var([Vi, Vj], self.oy, self.oy + self.H)
                pos_y = self._ge(hi_y - lo_y, 1)
                hi_y_eff = (
                    self._min_var([hi_y, self.h_root - 1], 0, self.oy + self.H)
                    if has_bot_walls
                    else hi_y
                )
                raw_y = self._max_var([0, hi_y_eff - lo_y], 0, max_dim)

                lo_x = self._max_var([Xi, Xj], self.ox, self.ox + self.W)
                hi_x = self._min_var([Ui, Uj], self.ox, self.ox + self.W)
                pos_x = self._ge(hi_x - lo_x, 1)
                lo_x_eff = (
                    self._max_var([lo_x, 1], 0, self.ox + self.W)
                    if has_left_walls
                    else lo_x
                )
                raw_x = self._max_var([0, hi_x - lo_x_eff], 0, max_dim)

                self.pair_spans[i, j, 1] = (lo_y, hi_y)
                self.pair_spans[i, j, 2] = (lo_x, hi_x)
                self.pair_spans[i, j, 3] = (lo_y, hi_y)

                dir_flags = []
                dir_caps = []
                for d, lhs, rhs, axis, pos_ov, lo_eff, hi_eff, raw_ov in (
                    (1, Ui, Xj, 0, pos_y, lo_y, hi_y_eff, raw_y),
                    (2, Vi, Yj, 1, pos_x, lo_x_eff, hi_x, raw_x),
                    (3, Xi, Uj, 0, pos_y, lo_y, hi_y_eff, raw_y),
                ):
                    eq_line = self._literal(lhs - rhs, "eq", 0)
                    adj_d = self._flag()
                    self.model.add_min_equality(
                        adj_d, [act_i, act_j, eq_line, pos_ov]
                    )
                    dir_flags.append(adj_d)

                    blocked_ov_terms = []
                    for rx, ry, ru, rv in self.active_reserve_rects:
                        r_n_lo, r_n_hi = (rx, ru) if axis == 0 else (ry, rv)
                        r_t_lo, r_t_hi = (ry, rv) if axis == 0 else (rx, ru)
                        touches_line = self._flag()
                        self.model.add_min_equality(
                            touches_line,
                            [
                                adj_d,
                                self._ge(lhs - r_n_lo, 0),
                                self._ge(r_n_hi - lhs, 0),
                            ],
                        )
                        max_root_c = max(self.w_root, self.h_root)
                        t_lo = self._max_var([lo_eff, r_t_lo], 0, max_root_c)
                        t_hi = self._min_var([hi_eff, r_t_hi], 0, max_root_c)
                        t_ov = self._max_var([0, t_hi - t_lo], 0, max_dim)
                        ded = self._var(0, max_dim)
                        self.model.add(ded == t_ov).only_enforce_if(touches_line)
                        self.model.add(ded == 0).only_enforce_if(~touches_line)
                        blocked_ov_terms.append(ded)

                    cap_d = self._var(0, max_dim)
                    self.model.add(
                        cap_d <= raw_ov - sum(blocked_ov_terms)
                    ).only_enforce_if(adj_d)
                    self.model.add(cap_d == 0).only_enforce_if(~adj_d)
                    dir_caps.append(cap_d)

                self.model.add_at_most_one(dir_flags)
                adj_ij = self._flag()
                self.model.add(adj_ij == sum(dir_flags))
                self.pair_adj[i, j] = (adj_ij, dir_flags[0], dir_flags[1], dir_flags[2])

                pair_sum_vars = []
                for tag in self.tags:
                    f_ij = self._var(0, max_dim)
                    f_ji = self._var(0, max_dim)
                    self.model.add(f_ij == 0).only_enforce_if(~adj_ij)
                    self.model.add(f_ji == 0).only_enforce_if(~adj_ij)
                    self.pair_flows[i, j, tag] = f_ij
                    self.pair_flows[j, i, tag] = f_ji
                    self.out_flows[i][tag].append(f_ij)
                    self.in_flows[j][tag].append(f_ij)
                    self.out_flows[j][tag].append(f_ji)
                    self.in_flows[i][tag].append(f_ji)
                    pair_sum_vars.extend((f_ij, f_ji))
                    all_internal_flows.extend((f_ij, f_ji))

                tot_pair = self._var(0, 2 * max_dim)
                self.model.add(tot_pair == sum(pair_sum_vars))
                self.model.add(tot_pair == 0).only_enforce_if(~adj_ij)
                self.model.add(tot_pair <= sum(dir_caps))
                self.pair_total_flows[i, j] = tot_pair
                self.block_total_pins[i].append(tot_pair)
                self.block_total_pins[j].append(tot_pair)

        self._build_outer_pins()
        self.cross_expr = sum(all_internal_flows)

    def _build_core_seam_flow_bounds(self) -> None:
        """核心贴边时，必须有足够的同矿种直出带；窄缝还要有足够的转出通路。"""
        if self.cx_var is None:
            return
        per_side = CORE_OUTLET_TOTAL // 2
        fixed: Counter[tuple[str, str]] = Counter()
        if self.root_decide:
            totals = {"源矿": self.core_src_var, "蓝铁矿": self.core_iron_var}
        else:
            totals = dict.fromkeys(ORES, 0)
            for side, ore, count in parse_core_ores(self.raw_parent["核心"]["出矿"]):
                totals[ore] += count
                if side is not None:
                    fixed[side, ore] += count

        for i, on in enumerate(self.core_owners):
            x, y, u, v = self.global_rects[i]
            gaps = (
                self.cy_var - y,
                u - self.cx_var - _CORE_W,
                v - self.cy_var - _CORE_H,
                self.cx_var - x,
            )
            for axis, sides, lateral in ((1, (0, 2), (3, 1)), (0, (3, 1), (0, 2))):
                if not self.variable_core and self.axis_ud_var != axis:
                    continue
                guards = [on]
                if self.variable_core:
                    guards.append(self.axis_ud_var if axis else ~self.axis_ud_var)
                both_ends = list(guards)
                joint = dict.fromkeys(ORES, 0)
                for side in sides:
                    touch = self._literal(gaps[side], "eq", 0)
                    both_ends.append(touch)
                    exits = {
                        ore: (
                            self._side_flow_expr(i, side, "出", (ore, RATE_UNIT))
                            if self.direct_mode != "none"
                            else 0
                        )
                        for ore in ORES
                    }
                    # 对边至多接三口，且指定给对边的其他矿种还要占其中一部分。
                    # 外来的同种矿可以借道，故这里只要求出带数达到下界。
                    opposite = OPPOSITE_SIDE[SIDES[side]]
                    required = [*guards, touch]
                    self.model.add(
                        sum(exits.values()) >= sum(totals.values()) - per_side
                    ).only_enforce_if(required)
                    for ore in ORES:
                        reserved = sum(fixed[opposite, other] for other in ORES if other != ore)
                        self.model.add(
                            exits[ore] >= totals[ore] - per_side + reserved
                        ).only_enforce_if(required)
                        if fixed[SIDES[side], ore]:
                            self.model.add(
                                exits[ore] >= fixed[SIDES[side], ore]
                            ).only_enforce_if(required)
                        joint[ore] += exits[ore]
                    if self.root_decide:
                        # 取货面距分界线一格或两格，沿用走廊端部的通行能力界。
                        corridor = list(guards)
                        if side == 2:
                            corridor.append(self._literal(v, "le", self.H - 1))
                        if side == 3:
                            corridor.append(self._ge(x, 1))
                        self._constrain_core_corridor(i, side, lateral, gaps, corridor)
                for ore in ORES:
                    self.model.add(joint[ore] >= totals[ore]).only_enforce_if(both_ends)

            if self.root_decide:
                both_in_lr = [
                    on,
                    self.axis_ud_var,
                    self._literal(self.cx_var - x, "eq", 0),
                    self._literal(u - (self.cx_var + _CORE_W), "eq", 0),
                ]
                both_in_ud = [
                    on,
                    ~self.axis_ud_var,
                    self._literal(self.cy_var - y, "eq", 0),
                    self._literal(v - (self.cy_var + _CORE_H), "eq", 0),
                ]
                if self.direct_mode != "both":
                    self.model.add(self.core_sinks_total_expr == 0).only_enforce_if(
                        both_in_lr
                    )
                    self.model.add(self.core_sinks_total_expr == 0).only_enforce_if(
                        both_in_ud
                    )
                elif self.proof_mode:
                    prod_tags = [t for t in self.tags if t[0] in PRODUCTS]
                    in_lr = sum(
                        self._side_flow_expr(i, d_s, "进", pt)
                        for d_s in (3, 1)
                        for pt in prod_tags
                    )
                    in_ud = sum(
                        self._side_flow_expr(i, d_s, "进", pt)
                        for d_s in (0, 2)
                        for pt in prod_tags
                    )
                    self.model.add(in_lr >= self.core_sinks_total_expr).only_enforce_if(
                        both_in_lr
                    )
                    self.model.add(in_ud >= self.core_sinks_total_expr).only_enforce_if(
                        both_in_ud
                    )

    def _constrain_core_corridor(
        self,
        i: int,
        side: int,
        lateral: tuple[int, int],
        gaps: Sequence[Any],
        guards: list[Any],
    ) -> None:
        def ore_out(direction: int) -> Any:
            return sum(
                self._side_flow_expr(i, direction, "出", (ore, RATE_UNIT)) for ore in ORES
            )

        out = ore_out(side)
        gap_one = self._literal(gaps[side], "eq", 1)
        gap_two = self._literal(gaps[side], "eq", 2)
        self.model.add(out >= 1).only_enforce_if([*guards, gap_one])
        for adjacent in lateral:
            closed = self._literal(gaps[adjacent], "eq", 0)
            self.model.add(out + ore_out(adjacent) >= 1).only_enforce_if(
                [*guards, gap_two, closed]
            )

    def _build_outer_pins(self) -> None:
        outer_pins = self.raw_parent.get("过界带", [])
        if not outer_pins:
            return

        fixed_blocked_on_side: dict[str, set[int]] = {s: set() for s in SIDES}
        for wp in self.raw_parent.get("墙口", []):
            wx, wy, ww, wh = wall_port_rect(wp, (self.w_root, self.h_root))
            if wp["边"] == "左" and self.ox == 0:
                fixed_blocked_on_side["左"].update(range(wy, wy + wh))
            elif wp["边"] == "下" and self.oy + self.H == self.h_root:
                fixed_blocked_on_side["下"].update(range(wx, wx + ww))
        for rx, ry, ru, rv in self.active_reserve_rects:
            if all(isinstance(v, int) for v in (rx, ry, ru, rv)):
                if rx <= self.ox < ru:
                    fixed_blocked_on_side["左"].update(range(ry, rv))
                if rx <= self.ox + self.W - 1 < ru:
                    fixed_blocked_on_side["右"].update(range(ry, rv))
                if ry <= self.oy < rv:
                    fixed_blocked_on_side["上"].update(range(rx, ru))
                if ry <= self.oy + self.H - 1 < rv:
                    fixed_blocked_on_side["下"].update(range(rx, ru))

        grouped: dict[
            tuple[str, str, str, int, int, int, int | None], list[dict[str, Any]]
        ] = defaultdict(list)
        for pin in outer_pins:
            sd = str(pin["边"])
            io = str(pin["向"])
            it = str(pin["货"])
            rt = int(pin["速"])
            slot = pin.get("格")
            lo, hi = (
                (int(slot), int(slot)) if slot is not None else map(int, pin["段"])
            )
            grouped[sd, io, it, rt, lo, hi, slot].append(pin)

        side_union_slots: dict[int, set[int]] = defaultdict(set)
        side_block_vars: dict[tuple[int, int], list[Any]] = defaultdict(list)

        for g_idx, ((sd, io, it, rt, lo, hi, slot), pins) in enumerate(
            sorted(
                grouped.items(),
                key=lambda x: (x[0][:6], -1 if x[0][6] is None else x[0][6]),
            )
        ):
            d = SIDES.index(sd)
            base_c = self.oy if sd in ("左", "右") else self.ox
            span_len = self.H if sd in ("左", "右") else self.W
            valid_local_slots = tuple(
                c - base_c
                for c in range(lo, hi + 1)
                if 0 <= c - base_c < span_len and c not in fixed_blocked_on_side[sd]
            )
            side_union_slots[d].update(valid_local_slots)
            n_pins = len(pins)
            self.outer_groups.append(
                {
                    "side": sd,
                    "d": d,
                    "io": io,
                    "item": it,
                    "rate": rt,
                    "lo": lo,
                    "hi": hi,
                    "slot": slot,
                    "pins": pins,
                    "local_slots": valid_local_slots,
                }
            )
            q_vars = []
            for i in range(self.K):
                touch = self.touch_outer[i][d]
                z = self._var(0, n_pins)
                self.model.add(z == 0).only_enforce_if(~touch)
                cap_i = self._span_slot_capacity(i, d, valid_local_slots, span_len)
                self.model.add(z <= cap_i).only_enforce_if(self.active[i])
                self.outer_flows[i, g_idx] = z
                q_vars.append(z)
                side_block_vars[i, d].append(z)
                self.block_total_pins[i].append(z)
                if io == "进":
                    self.in_flows[i][it, rt].append(z)
                else:
                    self.out_flows[i][it, rt].append(z)
            self.model.add(sum(q_vars) == n_pins)

        for (i, d), vs in side_block_vars.items():
            if len(vs) > 1:
                span_len = self.H if d % 2 == 1 else self.W
                cap_all = self._span_slot_capacity(
                    i, d, tuple(sorted(side_union_slots[d])), span_len
                )
                self.model.add(sum(vs) <= cap_all).only_enforce_if(self.active[i])

    def _span_slot_capacity(
        self, block_idx: int, side_d: int, local_slots: tuple[int, ...], span_len: int
    ) -> Any:
        if not local_slots:
            return 0
        slot_set = set(local_slots)
        prefix = [0]
        for t in range(span_len):
            prefix.append(prefix[-1] + int(t in slot_set))
        prefix.append(prefix[-1])
        x, y, u, v = self.rects[block_idx]
        lo_var, hi_var = (y, v) if side_d % 2 == 1 else (x, u)
        r_lo = self._var(0, len(slot_set))
        r_hi = self._var(0, len(slot_set))
        self.model.add_element(lo_var, prefix, r_lo)
        self.model.add_element(hi_var, prefix, r_hi)
        return r_hi - r_lo

    def _direct_credits(self):
        """分配每条实际交接的直连资格。内部边两端最多一侧能是非运输设备。

        先按物料和带速分配可用资格，再按实际端口数封顶。资格可以不用。
        外部边另一侧未知，故只约束本侧。设备表在添加分汇器之前截取。
        """
        send = [defaultdict(list) for _ in self.active]
        receive = [defaultdict(list) for _ in self.active]
        if self.direct_mode != "none":
            for (i, j, tag), flow in self.pair_flows.items():
                has_output = tag in self.device_outputs[i]
                has_input = self.direct_mode == "both" and tag in self.device_inputs[j]
                if has_output and has_input:
                    credit = self._var(0, max(flow.proto.domain))
                    self.model.add(credit <= flow)
                    send[i][tag].append(credit)
                    receive[j][tag].append(flow - credit)
                elif has_output:
                    send[i][tag].append(flow)
                elif has_input:
                    receive[j][tag].append(flow)
            for (i, g), flow in self.outer_flows.items():
                group = self.outer_groups[g]
                tag = (group["item"], group["rate"])
                if group["io"] == "出":
                    send[i][tag].append(flow)
                elif self.direct_mode == "both":
                    receive[i][tag].append(flow)

        def usable(devices, offers):
            terms = []
            for tag, count in devices.items():
                if offers.get(tag):
                    direct = self._var(0, 2 * (self.W + self.H))
                    self.model.add(direct <= count)
                    self.model.add(direct <= sum(offers[tag]))
                    terms.append(direct)
            return sum(terms)

        return [(usable(self.device_outputs[i], send[i]), usable(self.device_inputs[i], receive[i]))
                for i in range(self.K)]

    def _bound_opposing_flows(self, i, t_min):
        """从一面进、对面出的必经运输量。两个轴分别下界同一批运输格。"""
        tags = defaultdict(list)
        for tag in self.tags:
            tags[tag[0]].append(tag)
        # 连相邻两边的转弯也要占地。每种货的净借道流至少需要两个边口，
        # 不同边最多共享四角，不能假定边界必为运输格的虚拟口占死机身。
        through = []
        totals = {}
        for item, labels in tags.items():
            imported = sum(r * sum(self.in_flows[i][it, r]) for it, r in labels)
            demand = self.device_demand[i].get(item, 0)
            count = self._var(0, 2 * (self.W + self.H))
            self.model.add(count * RATE_UNIT >= imported - demand)
            through.append(count)
            totals[item] = demand + sum(r * sum(self.out_flows[i][it, r]) for it, r in labels)
        self.transit_counts.extend(through)
        self.model.add(t_min >= 2 * sum(through) - 4).only_enforce_if(
            [self._ge(self.widths[i], 2), self._ge(self.heights[i], 2)]
        )
        for front, back, span, width in (
            (3, 1, self.widths[i], self.H), (0, 2, self.heights[i], self.W)
        ):
            needed = []
            for item, labels in tags.items():
                total = totals[item]
                per_item = self._var(0, width)
                for entry, exit_side in ((front, back), (back, front)):
                    load = sum(tag[1] * (self._side_flow_expr(i, entry, "进", tag)
                                        + self._side_flow_expr(i, exit_side, "出", tag))
                               for tag in labels)
                    self.model.add(RATE_UNIT * per_item >= load - total)
                needed.append(per_item)
            count = self._var(0, width)
            self.model.add(count == sum(needed))
            self.crossing_counts[i, "x" if front == 3 else "y"] = count
            area = self._var(0, self.W * self.H)
            self.model.add_multiplication_equality(area, [span, count])
            self.model.add(t_min >= area)

    def _build_block_validity_and_objective(self) -> None:
        credits = self._direct_credits()
        p_specs = self.raw_parent["规格"]
        fixed_poles = self.raw_parent["供电"].get("fixed_poles", [])

        small_sp = [sp for sp in p_specs if SHAPE_INDEX[sp] == 0]
        mid_large_sp = [sp for sp in p_specs if SHAPE_INDEX[sp] != 0]
        parent_nonwall_entities = (
            self.total_machines
            + (
                MAX_DEDICATED_BOXES
                if self.root_decide
                else len(self.raw_parent.get("成品箱", []))
            )
            + (1 if "核心" in self.raw_parent else 0)
        )
        parent_real_entities = parent_nonwall_entities + len(
            self.raw_parent.get("墙口", [])
        )
        enforce_non_empty_entity = (
            not self.proof_mode
            and self.interface_policy != InterfacePolicy.CORRIDOR_BUFFER
            and parent_real_entities >= 2
        )

        s0_area = SIZES3[0][0] * SIZES3[0][1]
        s1_area = SIZES3[1][0] * SIZES3[1][1]
        s2_area = SIZES3[2][0] * SIZES3[2][1]
        s0_w, s0_h = SIZES3[0]
        s1_w, s1_h = SIZES3[1]
        s2_w, s2_h = SIZES3[2]

        r_parent = sum(
            SIZES3[SHAPE_INDEX[sp]][0] * SIZES3[SHAPE_INDEX[sp]][1] * int(cnt)
            for sp, cnt in p_specs.items()
        )
        n_mach_parent = int(self.total_machines)
        wall_port_area = UNIT_SIZES["仓库取货口"][0] * UNIT_SIZES["仓库取货口"][1]
        if self.root_decide:
            if self.optimize_empty_rect:
                parent_empty_area = max(
                    _MIN_EMPTY_SIDE * _MIN_EMPTY_SIDE, self.best_lower_bound[0]
                )
            elif self.target_empty_rect is not None:
                parent_empty_area = (
                    int(self.target_empty_rect[0]) * int(self.target_empty_rect[1])
                    if len(self.target_empty_rect) == 2
                    else int(self.target_empty_rect[2]) * int(self.target_empty_rect[3])
                )
            elif self.raw_parent.get("空地"):
                er0_p = self.raw_parent["空地"][0]
                parent_empty_area = (
                    int(er0_p[0]) * int(er0_p[1])
                    if len(er0_p) == 2
                    else int(er0_p[2]) * int(er0_p[3])
                )
            else:
                parent_empty_area = _MIN_EMPTY_SIDE * _MIN_EMPTY_SIDE
        else:
            parent_empty_area = sum(
                int(rw_p) * int(rh_p)
                for _, _, rw_p, rh_p in clip_empty_rect(
                    self.raw_parent.get("空地", []), self.raw_parent["框"]
                )
            )
        fixed_parent_area = (
            (_CORE_AREA if "核心" in self.raw_parent else 0)
            + wall_port_area * len(self.raw_parent.get("墙口", []))
            + parent_empty_area
            + s0_area * len(self.raw_parent.get("成品箱", []))
        )
        nf_ref = max(
            0, self.W * self.H - fixed_parent_area - r_parent - n_mach_parent
        )
        eff_nf_ref = min(nf_ref, r_parent)
        self.r_parent = r_parent
        self.nf_ref = nf_ref
        self.body_budget_area = self.W * self.H - fixed_parent_area
        self.largest_body = max(
            (s0_area, s1_area, s2_area)[SHAPE_INDEX[name]]
            for name in p_specs
        ) if p_specs else 0
        if not self.proof_mode and r_parent > 0:
            self.max_starve_var = self._var(0, max(0, eff_nf_ref), "max_starve")
        else:
            self.max_starve_var = None

        for i in range(self.K):
            act = self.active[i]
            is_opt_slot = self.optional_slots and i >= self.m_min

            # 1) 逐标签精确流量守恒
            for tag in self.tags:
                in_sum = sum(self.in_flows[i][tag]) + sum(self.supply[i][tag])
                out_sum = sum(self.out_flows[i][tag]) + sum(self.demand[i][tag])
                self.model.add(in_sum == out_sum)

            # 2) 激活块非空实体律（根除 0 机器纯空走线走廊废块）
            n_mach_i = sum(self.shape[i])
            n_units_i = n_mach_i + self.box_count[i]
            tot_pins_i = sum(self.block_total_pins[i])
            if is_opt_slot:
                self.model.add(tot_pins_i == 0).only_enforce_if(~act)
            real_entity_sum = (
                (n_units_i + self.has_core[i])
                if (enforce_non_empty_entity and parent_nonwall_entities >= 2)
                else (n_units_i + self.has_core[i] + self.wall_count[i])
            )
            has_real_entity = self._ge(real_entity_sum, 1)

            if enforce_non_empty_entity:
                is_pure_reserve = self._flag(f"pure_res_{i}")
                self.model.add(self.reserve_area[i] == self.areas[i]).only_enforce_if(
                    [act, is_pure_reserve]
                )
                self.model.add(self.reserve_area[i] >= 1).only_enforce_if(
                    [act, is_pure_reserve]
                )
                self.model.add(tot_pins_i == 0).only_enforce_if(
                    [act, is_pure_reserve]
                )
                self.model.add_bool_or([~act, has_real_entity, is_pure_reserve])
            else:
                has_any_content = self._ge(
                    real_entity_sum + self.reserve_area[i], 1
                )
                self.model.add(tot_pins_i >= 2).only_enforce_if(
                    [act, ~has_any_content]
                )

            # 3) 贴墙源口带 1 格扣除后的净刚体宽高硬界
            r0, r1, r2 = self.rigid_shape[i]
            rigid_area_i = s0_area * r0 + s1_area * r1 + s2_area * r2
            has_any_rig = self._ge(r0 + r1 + r2, 1)
            has_r1 = self._ge(r1, 1)
            has_r2 = self._ge(r2, 1)
            active_wall_ch_i = sum(self.block_wall_ore_vars[i].values())
            # 分面计算。某边余下不足三格才足以断言这条边放不下任何机身。
            # 角落只含另一面取货口时，不能同时扣掉本边。
            for span, length, cnt, min_size in (
                (
                    self.widths[i],
                    self.heights[i],
                    self._get_left_wall_count(i),
                    (s0_w, s1_w, min(s2_w, s2_h)),
                ),
                (
                    self.heights[i],
                    self.widths[i],
                    self._get_bot_wall_count(i),
                    (s0_h, s1_h, min(s2_w, s2_h)),
                ),
            ):
                if isinstance(cnt, int) and not cnt:
                    continue
                blocked = self._literal(length - 3 * cnt, "le", 2)
                present = self._ge(cnt, 1)
                for size, use in zip(min_size, (has_any_rig, has_r1, has_r2)):
                    self.model.add(span >= size + 1).only_enforce_if(
                        [act, present, blocked, use]
                    )

            # 3b) 子块/叶切分层 6x4 双对侧端口机型精确净空定理（《求解约束:63-74》 & 精确块/model.py:774-838，100% 零假割）：
            # 任意有进有出的 6x4 制造机在横置 (6x4) 时上下两面均须接带或直连过界口，竖置 (4x6) 时自身高为 6 >= 5；
            # 因此当 direct_mode != 'both'，或某块贴父框无外引脚侧（该面恒 0 过界口）时，含 6x4 制造机的块在该轴跨度必 >= 5。
            if not self.root_decide and any(
                SHAPE_INDEX[sp] == 2
                and SPECS[sp].get("进货")
                and SPECS[sp].get("出货")
                for sp in p_specs
            ):
                if self.direct_mode != "both":
                    self.model.add(self.widths[i] >= 5).only_enforce_if([act, has_r2])
                    self.model.add(self.heights[i] >= 5).only_enforce_if([act, has_r2])
                else:
                    parent_outer_sides = {
                        str(pin["边"]) for pin in self.raw_parent.get("过界带", [])
                    }
                    for d_tb, sd_tb in ((0, "上"), (2, "下")):
                        if sd_tb not in parent_outer_sides:
                            self.model.add(self.heights[i] >= 5).only_enforce_if(
                                [act, has_r2, self.touch_outer[i][d_tb]]
                            )
                    for d_lr, sd_lr in ((1, "右"), (3, "左")):
                        if sd_lr not in parent_outer_sides:
                            self.model.add(self.widths[i] >= 5).only_enforce_if(
                                [act, has_r2, self.touch_outer[i][d_lr]]
                            )

            # 4) 《求解约束:84》完整 LP 对偶传输格凸包下界 T_min（含活跃墙口与核心收出端口）
            u, v = credits[i]
            s_int = sum(self.device_outputs[i].values()) - u
            r_int = sum(self.device_inputs[i].values()) - v

            in_pins_i = sum(v for vs in self.in_flows[i].values() for v in vs)
            out_pins_i = sum(v for vs in self.out_flows[i].values() for v in vs)
            s_junc_i = sum(self.splitter_terms[i]) if self.splitter_terms[i] else 0
            m_junc_i = sum(self.merger_terms[i]) if self.merger_terms[i] else 0
            # merger_terms 已含成品汇流器，每个实物只占一格。
            junc_area_i = s_junc_i + m_junc_i

            t_min_i = self._var(0, self.W * self.H, f"tmin_{i}")
            self.transport_vars.append(t_min_i)
            self.model.add(t_min_i >= junc_area_i)
            self.model.add(t_min_i >= active_wall_ch_i - 1).only_enforce_if(
                [act, self._ge(self.widths[i], 2), self._ge(self.heights[i], 2)]
            )
            # 运输格既接本地机口，又接非直连过界带。每格总共只有四面。
            seam_in, seam_out = in_pins_i - v, out_pins_i - u
            self.model.add(4 * t_min_i >= s_int + r_int + seam_in + seam_out)
            self.model.add(3 * t_min_i >= s_int + seam_in)
            self.model.add(3 * t_min_i >= r_int + seam_out)
            # 每面边口唯一，普通框至多四个角能兼用相邻两边。1×1 可共享四面。
            self.model.add(t_min_i + 4 >= seam_in + seam_out).only_enforce_if(
                [self._ge(self.widths[i], 2), self._ge(self.heights[i], 2)]
            )
            self._bound_opposing_flows(i, t_min_i)
            if self.direct_mode == "out_only":
                if not self.allow_boundary_bridge:
                    self.model.add(t_min_i >= in_pins_i - 2 * m_junc_i)
                else:
                    self.model.add(2 * t_min_i >= in_pins_i + s_junc_i - m_junc_i)
            elif self.direct_mode == "none":
                if not self.allow_boundary_bridge:
                    self.model.add(t_min_i >= in_pins_i - 2 * m_junc_i)
                    self.model.add(t_min_i >= out_pins_i - 2 * s_junc_i)
                    self.model.add(
                        2 * t_min_i >= in_pins_i + out_pins_i - 2 * junc_area_i
                    )
                else:
                    self.model.add(2 * t_min_i >= in_pins_i + s_junc_i - m_junc_i)
                    self.model.add(2 * t_min_i >= out_pins_i + m_junc_i - s_junc_i)

            # 5) 《求解约束:102》加权供电桩下界 54*P >= 2s + 3m + 3l
            n_small_i = sum(self.counts[i][sp] for sp in small_sp)
            n_ml_i = sum(self.counts[i][sp] for sp in mid_large_sp)
            poles_share_i = self._var(0, self.W * self.H, f"poles_lb_{i}")
            self.model.add(54 * poles_share_i >= 2 * n_small_i + 3 * n_ml_i)
            if self.power_mode == "self_contained" and not fixed_poles:
                self.model.add(poles_share_i >= 1).only_enforce_if(
                    [act, has_any_rig]
                )
                min_pole_hard_i: Any = _POLE_AREA * poles_share_i
            else:
                min_pole_hard_i = 0

            fixed_nonres_i = (
                3 * self.wall_count[i] + _CORE_AREA * self.has_core[i]
            )
            req_i = rigid_area_i + fixed_nonres_i + min_pole_hard_i + t_min_i
            nf_i = self._var(0, self.W * self.H, f"nf_{i}")
            self.model.add(nf_i + req_i + self.reserve_area[i] == self.areas[i])
            self.net_free_vars.append(nf_i)

            if not self.proof_mode:
                # 估计需要留出的空间。沿用过去的端口均摊权重作软目标，不能据此证明单块无解。
                d_i = self._var(0, self.W * self.H, f"def_{i}")
                port_margin_i = self._var(0, self.W * self.H)
                self.model.add(876 * port_margin_i >= 181 * n_mach_i)
                if self.is_to_leaf:
                    sub_seam_walk_i: Any = 0
                else:
                    sub_seam_walk_i = self._var(0, self.W * self.H)
                    self.model.add(sub_seam_walk_i >= n_units_i - SMALL_LEAF_MACHINES)
                estimated_extra_i = (
                    _POLE_AREA * poles_share_i
                    - min_pole_hard_i
                    + port_margin_i
                    + (0 if self.is_to_leaf else sub_seam_walk_i)
                )
                self.model.add(nf_i + d_i >= estimated_extra_i).only_enforce_if(
                    [act, has_real_entity]
                )
                if is_opt_slot:
                    self.model.add(d_i == 0).only_enforce_if(~act)
                self.model.add(d_i == 0).only_enforce_if(~has_real_entity)
                self.deficits.append(d_i)

                # 按机身面积配平净余格。相邻块的直接交接没有固定的额外占地。
                m0_i, m1_i, m2_i = self.shape[i]
                r_machine_i = s0_area * m0_i + s1_area * m1_i + s2_area * m2_i
                self.machine_areas.append(r_machine_i)
                if self.max_starve_var is not None:
                    shortage = self._var(0, eff_nf_ref, f"shortage_{i}")
                    self.starve_vars.append(shortage)
                    self.model.add(shortage <= self.max_starve_var)
                    self.model.add(
                        r_parent * (nf_i + shortage)
                        >= eff_nf_ref * r_machine_i
                    ).only_enforce_if([act, has_real_entity])

                if self.is_to_leaf and not self.optimize_empty_rect:
                    eff_nf_i = self._var(0, self.W * self.H, f"eff_nf_{i}")
                    self.model.add(eff_nf_i == nf_i).only_enforce_if(
                        [act, has_real_entity]
                    )
                    if is_opt_slot:
                        self.model.add(eff_nf_i == self.W * self.H).only_enforce_if(
                            ~act
                        )
                    self.model.add(eff_nf_i == self.W * self.H).only_enforce_if(
                        ~has_real_entity
                    )
                    self.eff_net_free_vars.append(eff_nf_i)

        for (i, j), belts in self.pair_total_flows.items():
            self.model.add(self.transport_vars[i] + self.transport_vars[j] >= belts)
        if self.proof_mode:
            return

        self.max_def_var = self._max_var(self.deficits, 0, self.W * self.H)
        # 最紧块以外的短缺也计入排序。按机身分摊的目标之和为 eff_nf_ref，
        # 每块向上取整多出不到一格。该排序代价不能用作不可行证明。
        worst = self.max_starve_var if self.max_starve_var is not None else 0
        parity_expr = worst + sum(self.starve_vars)
        u_parity_bound = 2 * eff_nf_ref + self.K + 1
        space_cost = u_parity_bound * self.max_def_var + parity_expr
        # 运输格数和空间偏差同量纲。机身和运输件的实际所需格数只在摆图后才确定。
        physical = ((self.W * self.H + u_parity_bound) * self.max_def_var
                    + parity_expr + sum(self.transport_vars))

        if self.is_to_leaf and not self.optimize_empty_rect:
            min_nf_var = self._min_var(self.eff_net_free_vars, 0, self.W * self.H)
            u_nf_bound = self.W * self.H + 1
            # 只在占地、配平和最小余量全部打平后，优先试没有强制中继的分法。
            # 多条直接交接不会触发该项。需要借道的所有分法仍可选。
            relay = self._flag("needs_transit")
            self.model.add(sum(self.transit_counts) == 0).only_enforce_if(~relay)
            primary_partition_obj = 2 * (u_nf_bound * physical - min_nf_var) + relay
        else:
            # 先按实际的运输格和空间偏差挑选，再用最大子块的机身面积破平手。
            largest = self._max_var(self.machine_areas, 0, r_parent)
            primary_partition_obj = (r_parent + 1) * physical + largest

        if not self.root_decide:
            p_walls_a1 = self.raw_parent.get("墙口") or []
            if p_walls_a1:
                l_occ: set[int] = set()
                b_occ: set[int] = set()
                for wp_a in p_walls_a1:
                    wx_a, wy_a, ww_a, wh_a = wall_port_rect(wp_a, (self.w_root, self.h_root))
                    for dx_a in range(ww_a):
                        for dy_a in range(wh_a):
                            gx_a, gy_a = wx_a + dx_a, wy_a + dy_a
                            if self.ox <= gx_a < self.ox + self.W and self.oy <= gy_a < self.oy + self.H:
                                if gx_a == 0:
                                    l_occ.add(gy_a)
                                if gy_a == self.h_root - 1:
                                    b_occ.add(gx_a)
                for er_a in (() if self.mobility.reserve_size else self.raw_parent.get("空地", ())):
                    if len(er_a) == 4:
                        rx_a, ry_a, rw_a, rh_a = map(int, er_a)
                        for gx_a in range(max(self.ox, rx_a), min(self.ox + self.W, rx_a + rw_a)):
                            for gy_a in range(max(self.oy, ry_a), min(self.oy + self.H, ry_a + rh_a)):
                                if gx_a == 0:
                                    l_occ.add(gy_a)
                                if gy_a == self.h_root - 1:
                                    b_occ.add(gx_a)
                def _mf_a1(lo_a: int, hi_a: int, occ_a: set[int]) -> int:
                    bst = cur = 0
                    for p_a in range(lo_a, hi_a + 1):
                        if p_a in occ_a:
                            cur = 0
                        else:
                            cur += 1
                            if cur > bst:
                                bst = cur
                    return bst
                can_sl = self.ox == 0 and any(w["边"] == "左" for w in p_walls_a1) and _mf_a1(self.oy, self.oy + self.H - 1, l_occ) < 3
                can_sb = (self.oy + self.H) == self.h_root and any(w["边"] == "下" for w in p_walls_a1) and _mf_a1(self.ox, self.ox + self.W - 1, b_occ) < 3
                if can_sl or can_sb:
                    for i_s in range(self.K):
                        act_s = self.active[i_s]
                        r0_s, r1_s, r2_s = self.rigid_shape[i_s]
                        for r_var, min_sp in ((r0_s, 4), (r2_s, 5), (r1_s, 6)):
                            has_rk = self._ge(r_var, 1)
                            if can_sl:
                                self.model.add(self.widths[i_s] >= min_sp).only_enforce_if([act_s, self.touch_outer[i_s][3], has_rk])
                            if can_sb:
                                self.model.add(self.heights[i_s] >= min_sp).only_enforce_if([act_s, self.touch_outer[i_s][2], has_rk])

        if self.optimize_empty_rect:
            u_short = min(self.W, self.H) + 1
            rect_lex = u_short * self.total_res_area + self.res_short_side
            u_rect_step = u_parity_bound * (self.W * self.H + 1)
            self.partition_objective = u_rect_step * rect_lex - space_cost
            self.model.maximize(self.partition_objective)
        else:
            self.partition_objective = primary_partition_obj
            self.model.minimize(self.partition_objective)

    def _get_left_wall_count(self, i: int) -> Any:
        val = self.left_wall_count[i]
        if val is not None:
            return val
        fls = getattr(self, "_sub_left_flags", None)
        if not fls or not fls[i]:
            self.left_wall_count[i] = 0
            return 0
        lwc = self._var(0, len(fls[i]), f"lwcnt_{i}")
        self.model.add(lwc == sum(fls[i]))
        self.left_wall_count[i] = lwc
        return lwc

    def _get_bot_wall_count(self, i: int) -> Any:
        val = self.bot_wall_count[i]
        if val is not None:
            return val
        fls = getattr(self, "_sub_bot_flags", None)
        if not fls or not fls[i]:
            self.bot_wall_count[i] = 0
            return 0
        bwc = self._var(0, len(fls[i]), f"bwcnt_{i}")
        self.model.add(bwc == sum(fls[i]))
        self.bot_wall_count[i] = bwc
        return bwc

    def _install_wall_front_bounds(self) -> None:
        family = "mandatory_wall_front_packing"
        if family in self._installed_arith_families:
            return
        self._installed_arith_families.add(family)
        for i, act in enumerate(self.active):
            active_total = sum(self.block_wall_ore_vars[i].values())
            for span, length, count in (
                (self.widths[i], self.heights[i], self._get_left_wall_count(i)),
                (self.heights[i], self.widths[i], self._get_bot_wall_count(i)),
            ):
                if isinstance(count, int) and not count:
                    continue
                # 另一面的墙口即使用满，本面仍要提供这么多。负下界自然放松两式。
                active_lb = active_total - (self.wall_count[i] - count)
                area_excess, depth_excess = wall_front_excess(
                    self.rigid_shape[i], self.has_core[i], self.areas[i], length, active_lb
                )
                # 墙口占满边长时，第一列没有空格，第二列每三格就有一个落脚格。
                # 剩一个空格时，机身仍进不了第一列。余量再多时退化成普通尺寸下界。
                spare = length - 3 * active_lb
                for shape, dimensions in zip(self.rigid_shape[i], SIZES3):
                    self.model.add(span + spare >= min(dimensions) + 2).only_enforce_if(
                        [act, self._ge(shape, 1)]
                    )
                self.model.add(area_excess <= 0).only_enforce_if([act, self._ge(span, 2)])
                self.model.add(depth_excess <= 0).only_enforce_if(
                    [act, self._literal(span, "le", 7)]
                )

    def _total_on_edge(self, i: int, side: int) -> Any:
        """按真实邻接方向投影整面带数，不为每一种物料单独建辅助变量。"""
        key = (i, side)
        if key not in self._side_total_pins_cache:
            terms = [
                self.outer_flows[i, g]
                for g, group in enumerate(self.outer_groups)
                if group["d"] == side
            ]
            for j in range(self.K):
                if i == j:
                    continue
                d = side if i < j else (side + 2) % 4
                if d == 0:
                    continue
                pair = min(i, j), max(i, j)
                on = self.pair_adj[pair][d]
                value = self._var(0, max(self.W, self.H))
                self.model.add(value == self.pair_total_flows[pair]).only_enforce_if(on)
                self.model.add(value == 0).only_enforce_if(~on)
                terms.append(value)
            self._side_total_pins_cache[key] = sum(terms)
        return self._side_total_pins_cache[key]

    def _install_edge_capacity(self) -> None:
        """对最多两排的窄块，沿一面必须露出的机身会挤掉过界位置。"""
        if "edge_capacity" in self._installed_arith_families:
            return
        self._installed_arith_families.add("edge_capacity")
        caps = {
            n: sections.ports(n, self.direct_mode, self.fp.half_leaf_three_way)[1]
            for n in self.raw_parent["规格"]
            if SHAPE_INDEX[n] == 0
        }
        if not caps:
            return
        for i, act in enumerate(self.active):
            single = sum(self.counts[i][n] for n, cap in caps.items() if cap <= 1)
            lost = sum(max(0, 3 - cap) * self.counts[i][n] for n, cap in caps.items())
            for d in range(4):
                length, depth = (
                    (self.widths[i], self.heights[i])
                    if d % 2 == 0
                    else (self.heights[i], self.widths[i])
                )
                pins = self._total_on_edge(i, d)
                # 厚度 <=3 时全部贴边；厚度 <=6 时至多 floor(length/3) 台能避开这条边。
                self.model.add(pins + lost <= length).only_enforce_if(
                    [act, self._literal(depth, "le", 3)]
                )
                self.model.add(3 * pins + 6 * single <= 5 * length).only_enforce_if(
                    [act, self._literal(depth, "le", 6)]
                )

    def install_lazy_arith_cut(self, bad_qb: dict[str, Any], reason: str) -> None:
        """将观察到的算术冲突推广到其他槽位，具体提案另由原条件排除。"""
        if not reason:
            return
        if reason == "section_capacity":
            # 回调中的算术否决只约束本轮。对可表达的整边和整轴，同步给所有槽位。
            projection = sections.project(bad_qb)
            if sections.full_span_rule(projection):
                self.install_cut_variant(projection)
            else:
                self._install_edge_capacity()
            return
        if reason.startswith(("B2_strict", "side_")):
            self._install_edge_capacity()
        if reason == "wall_front_gap":
            projection = _cuts_mod.wall_front_rule(bad_qb)
            key = canonical_digest(projection)
            if key not in self._installed_arith_families:
                self.install_cut_variant(projection)
                self._installed_arith_families.add(key)
            return
        if reason == "mandatory_wall_front_packing":
            self._install_wall_front_bounds()
            return

        if reason.startswith("A") or reason.startswith("D2_") or reason == "bare_table_on_eff_dims":
            inv = rigid_counts(bad_qb)
            bw, bh = int(bad_qb["框"][2]), int(bad_qb["框"][3])
            is_white_imp = (
                not bad_qb.get("墙口")
                and "核心" not in bad_qb
                and not bad_qb.get("空地")
            )
            if not is_white_imp:
                wg_q = {
                    "根框": [self.w_root, self.h_root],
                    "框": [1, 1, bw, bh],
                    "规格": dict(bad_qb.get("规格") or {}),
                    "成品箱": list(bad_qb.get("成品箱") or []),
                    "墙口": [],
                    "空地": [],
                    "过界带": [],
                    "边界规则": dict(bad_qb.get("边界规则") or {}),
                }
                wg_inf, wg_rsn = check_arith_l1_plus_infeasible(wg_q)
                is_white_imp = wg_inf and (wg_rsn.startswith("A") or wg_rsn.startswith("D2_") or wg_rsn == "bare_table_on_eff_dims")
            if is_white_imp:
                self._add_bare_clause_all_slots(inv, bw, bh)
                if bw != bh:
                    self._add_bare_clause_all_slots(inv, bh, bw)
                return

        if (
            reason.startswith("B1_")
            and self.direct_mode != "both"
            and "B1_NON_BOTH" not in self._installed_arith_families
        ):
            self._installed_arith_families.add("B1_NON_BOTH")
            for s_k in range(self.K):
                act_k = self.active[s_k]
                hr2_k = self._ge(self.rigid_shape[s_k][2], 1)
                self.model.add(self.heights[s_k] >= 5).only_enforce_if([act_k, hr2_k])
                self.model.add(self.widths[s_k] >= 5).only_enforce_if([act_k, hr2_k])
            return

    def add_geometry_hints(
        self, boxes: Sequence[tuple[int, int, int, int]] | None
    ) -> None:
        if not boxes or not (2 <= len(boxes) <= self.K):
            return
        self.model.clear_hints()
        m_b = len(boxes)
        for i in range(self.K):
            if self.optional_slots and i >= self.m_min:
                self.model.add_hint(self.active[i], int(i < m_b))
            if i < m_b:
                bx, by, bu, bv = boxes[i]
                for var, val in zip(self.rects[i], (bx, by, bu, bv)):
                    self.model.add_hint(var, int(val))
                self.model.add_hint(self.widths[i], int(bu - bx))
                self.model.add_hint(self.heights[i], int(bv - by))
                self.model.add_hint(self.areas[i], int((bu - bx) * (bv - by)))
            else:
                for var, val in zip(
                    self.rects[i], (self.W, self.H, self.W, self.H)
                ):
                    self.model.add_hint(var, int(val))
                self.model.add_hint(self.widths[i], 0)
                self.model.add_hint(self.heights[i], 0)
                self.model.add_hint(self.areas[i], 0)

    def _partition_violations(
        self,
        reader: Any,
        resolved_parent: dict[str, Any],
        blocks: Sequence[dict[str, Any]],
        active_slots: Sequence[int],
        cut_library: Any | None,
    ) -> dict[str, Any] | None:
        """初值、主搜索、证否搜索使用同一组条件。在模型改变前记录实际用到的赋值。"""
        bare_bad: list[tuple[int, dict[str, Any]]] = []
        core_bad: list[int] = []
        empty_bad = False
        placement_bad = False
        contract_bad: list[int] = []
        arith_bad: list[tuple[int, dict[str, Any], str]] = []

        if self.mobility.active:
            try:
                validate_subblock_contract(resolved_parent)
            except ValueError:
                placement_bad = True

        if self.root_decide and "核心" in resolved_parent:
            er_list = resolved_parent.get("空地", [])
            core_pos_idx = next((idx for idx, b in enumerate(blocks) if "核心" in b), 0)
            core_slot = active_slots[core_pos_idx] if active_slots else 0
            if er_list and not empty_rect_valid(
                er_list[0],
                (self.w_root, self.h_root),
                has_full_walls=True,
                wall_ports=resolved_parent.get("墙口", []),
                core=resolved_parent["核心"],
            ):
                empty_bad = True
            elif not core_bound_valid(resolved_parent):
                core_bad.append(core_slot)
            else:
                try:
                    validate_subblock_contract(resolved_parent)
                except ValueError:
                    contract_bad.append(core_slot)

        for slot_i, qb in zip(active_slots, blocks):
            if is_bare_impossible(rigid_counts(qb), qb["框"][2], qb["框"][3]):
                bare_bad.append((slot_i, qb))
                continue
            if "核心" in qb and not core_bound_valid(qb):
                core_bad.append(slot_i)
                continue
            inf_l1, rsn_l1 = check_arith_l1_plus_infeasible(qb)
            if not inf_l1 and qb.get("过界带"):
                projection = sections.project(qb)
                if sections.conflict(projection):
                    inf_l1, rsn_l1 = True, "section_capacity"
                elif transit_area(projection["limits"]) and compute_true_net_free(qb)["net_free"] < 0:
                    inf_l1, rsn_l1 = True, "section_area"
            if inf_l1:
                arith_bad.append((slot_i, qb, rsn_l1))
                if not rsn_l1.startswith(_FLOW_INDEPENDENT_ARITH_PREFIXES):
                    contract_bad.append(slot_i)
                continue
            try:
                validate_subblock_contract(qb)
            except ValueError:
                contract_bad.append(slot_i)

        cut_hits: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
        if cut_library is not None:
            finder = getattr(
                cut_library,
                "find_violations",
                getattr(cut_library, "violations", None),
            )
            if finder is not None:
                for b_pos, rl in finder(blocks):
                    cut_hits.append((active_slots[b_pos], rl, blocks[b_pos]))

        same_frames = self.retry_avoids.get(tuple(tuple(b["框"]) for b in blocks))
        repeated = bool(same_frames and obs.assignment_id(blocks) in same_frames)
        if repeated or placement_bad or bare_bad or empty_bad or core_bad or contract_bad or arith_bad or cut_hits:
            excl_terms_list: list[list[tuple[Any, str, int]]] = []
            if repeated:
                excl_terms_list.append(self._retry_terms(reader, active_slots))
            if empty_bad or placement_bad:
                et = (
                    [(v, "eq", reader.value(v)) for v, _ in self._local_placement_vars()]
                    if self.mobility.active else self._empty_rect_violation_terms(reader)
                )
                if et:
                    excl_terms_list.append(et)
            for core_s in set(core_bad):
                excl_terms_list.append(self._core_bound_violation_terms(reader, core_s))
            full_c_slots = set(contract_bad)
            geom_only_slots = {
                a_s
                for a_s, _aq, a_rsn in arith_bad
                if a_rsn.startswith(_FLOW_INDEPENDENT_ARITH_PREFIXES)
                and a_s not in full_c_slots
            }
            arith_slots = {a_s for a_s, _aq, _arsn in arith_bad}
            for c_slot in full_c_slots:
                excl_terms_list.append(
                    self._exact_block_assignment_terms(
                        reader,
                        c_slot,
                        include_flows=True,
                        allow_translation_invariance=(c_slot in arith_slots),
                    )
                )
            for g_slot in geom_only_slots:
                if any(s == g_slot and r in ("wall_front_gap", "mandatory_wall_front_packing")
                       for s, _, r in arith_bad):
                    # 同一块内，用以证否的几何和出矿下界相同，增加任一类机身仍然放不下。
                    terms = [(z, "eq", reader.value(z)) for z in self.rects[g_slot]]
                    if self.root_decide:
                        terms.append((self.gap_idx_var, "eq", reader.value(self.gap_idx_var)))
                    active = sum(self.block_wall_ore_vars[g_slot].values())
                    terms.append((active, "ge", reader.value(active)))
                    for z in self.rigid_shape[g_slot]:
                        if reader.value(z):
                            terms.append((z, "ge", reader.value(z)))
                    if reader.value(self.has_core[g_slot]):
                        terms.append((self.has_core[g_slot], "eq", 1))
                        for z in (self.cx_var, self.cy_var):
                            terms.append((z, "eq", reader.value(z)))
                    for x, y, w, h, area in self.reserve_intersections[g_slot]:
                        if reader.value(area):
                            terms.extend((z, "eq", reader.value(z)) for z in (x, y, w, h))
                    excl_terms_list.append(terms)
                else:
                    excl_terms_list.append(self._exact_block_assignment_terms(
                        reader, g_slot, include_flows=False, allow_translation_invariance=True
                    ))
            hit_slot_terms: dict[int, list[tuple[Any, str, int]]] = {}
            for h_slot, _vr, _hq in cut_hits:
                if h_slot not in hit_slot_terms:
                    hit_slot_terms[h_slot] = self._exact_block_assignment_terms(reader, h_slot)
            return {
                "retry_duplicate": repeated,
                "placement_bad": placement_bad,
                "bare_bad": bare_bad,
                "empty_bad": empty_bad,
                "core_bad": core_bad,
                "contract_bad": contract_bad,
                "arith_bad": arith_bad,
                "cut_hits": cut_hits,
                "excl_terms_list": excl_terms_list,
                "hit_slot_terms": hit_slot_terms,
            }
        return None

    def _repeat_start(self, seed, deadline, cut_library):
        """同一批配方能整套复制时，试一份可平移复用的独立分法。

        仅副本要求独立。返回的起点仍须通过原题的全部检查，打分也沿用原目标。
        """
        specs = self.raw_parent["规格"]
        if (self.optional_slots or self.K < 2 or not specs
                or any(n % self.K for n in specs.values()) or self.work.limit is None):
            return None
        replica = self.model.clone()
        replica.clear_hints()
        replica.add(sum(self.pair_total_flows.values()) == 0)
        for row in self.counts:
            for name, n in specs.items():
                replica.add(row[name] == n // self.K)
        trial = cp.CpSolver()
        trial.parameters.num_workers = 1
        trial.parameters.random_seed = seed
        trial.parameters.max_time_in_seconds = max(0, deadline - monotonic())
        status = self.work.solve("repeat", trial, replica, allowance=self.work.remaining / 3)
        if status == cp.MODEL_INVALID:
            raise ValueError(trial.response_stats())
        if status not in (cp.FEASIBLE, cp.OPTIMAL):
            return None
        parent, blocks, flows, slots = self.decode_with_slots(trial)
        if self._partition_violations(trial, parent, blocks, slots, cut_library):
            return None
        self.curve.fixed_valid_s = self.curve.relative()
        return _FixedStart.capture(self, trial, parent, blocks, flows)

    def _hint_assignment(self, start):
        self.model.clear_hints()
        # 固定几何副本可带额外截面变量。自由模型只接收二者共享的变量前缀。
        del start.values[len(self.model.proto.variables):]
        for idx, value in enumerate(start.values):
            self.model.add_hint(self.model.get_int_var_from_proto_index(idx), value)

    def _populate_warm_hints(
        self,
        seed: int,
        rem_budget_s: float,
        workers: int = 2,
        est_verify_s: float | None = None,
        cut_library: Any | None = None,
    ) -> _FixedStart | None:
        """固定框只进临时副本。通过原题检查的完整分配同时作为初解与自由搜索提示。"""
        started = monotonic()
        if not self.root_decide:
            replica = self._repeat_start(seed, started + rem_budget_s, cut_library)
            if replica is not None:
                self._hint_assignment(replica)
                return replica
            for var, value in self._local_placement_vars():
                self.model.add_hint(var, value)
            hulls = []
            for wp in self.raw_parent.get("墙口", []):
                wx, wy, ww, wh = wall_port_rect(wp, (self.w_root, self.h_root))
                hulls.append((wx - self.ox, wy - self.oy, ww, wh))
            if core := self.raw_parent.get("核心"):
                if core.get("左上") is not None:
                    cx, cy = core["左上"]
                    hulls.append((cx - self.ox, cy - self.oy, _CORE_W, _CORE_H))
            known_res = [
                (rx0 - self.ox, ry0 - self.oy, rw0, rh0)
                for rx0, ry0, rw0, rh0 in clip_empty_rect(
                    self.raw_parent.get("空地", []), self.raw_parent["框"]
                )
            ]
            n_tot_u = self.total_machines + len(self.raw_parent.get("成品箱") or [])
            m_hint = (
                max(
                    self.m_min,
                    min(self.K, ceil(max(1, n_tot_u) / SMALL_LEAF_MACHINES)),
                )
                if self.optional_slots
                else self.K
            )
            bcand = _balanced_hint_boxes(
                self.W, self.H, m_hint, seed, hulls, known_res
            )
            if bcand is None:
                bcand = _sample_hint_boxes(self.W, self.H, m_hint, seed, hulls)
            if bcand is not None:
                self.add_geometry_hints(bcand)
                # 固定框先试一个完整分配，防止整轮都耗在几何和物料的联合首解上。
                # 副本用尽预算或撞割时仍按原题自由切分。
                if (self.optional_slots and not cheap_layout(self.raw_parent)
                        and rem_budget_s > _WATCHDOG_POLL_S):
                    attempt = self._fixed_start(
                        bcand, None, seed, started + rem_budget_s / 3, workers, cut_library,
                        allowance=self.work.remaining / 3,
                    )
                    if attempt is not None:
                        self._hint_assignment(attempt)
                        return attempt
            return

        g0 = (
            WALL_GAP_LAYOUTS[0]
            if self.fp.wall_policy == WallPolicy.FIXED_SPEC.value
            else WALL_GAP_LAYOUTS[int(seed) % len(WALL_GAP_LAYOUTS)]
        )
        hulls = [(0, t, 1, 3) for t in g0.left_starts] + [
            (t, self.h_root - 1, 3, 1) for t in g0.bottom_starts
        ]
        known_res = []
        if self.target_empty_rect is not None and len(self.target_empty_rect) == 4:
            rx0, ry0, rw0, rh0 = self.target_empty_rect
            known_res.append((rx0 - self.ox, ry0 - self.oy, rw0, rh0))

        m_hint = self.K
        core_min_box = _CORE_W + 2
        candidates: list[list[tuple[int, int, int, int]]] = []
        for b_try in range(2):
            bcand = _balanced_hint_boxes(
                self.W, self.H, m_hint, seed + b_try, hulls, known_res
            )
            if (
                bcand is not None
                and bcand not in candidates
                and any(
                    (bu - bx) >= core_min_box and (bv - by) >= core_min_box
                    for bx, by, bu, bv in bcand
                )
            ):
                candidates.append(bcand)
        for try_idx in range(self.K):
            cand = _sample_hint_boxes(
                self.W, self.H, m_hint, seed + try_idx, hulls
            )
            if (
                cand is not None
                and cand not in candidates
                and any(
                    (bu - bx) >= core_min_box and (bv - by) >= core_min_box
                    for bx, by, bu, bv in cand
                )
            ):
                candidates.append(cand)
                if len(candidates) >= 2:
                    break
        if not candidates:
            return

        self.add_geometry_hints(candidates[0])
        self.model.add_hint(self.gap_idx_var, g0.index)

        # 固定框只作用于临时模型，不限制之后的重分。
        cap_ref = DISTRICT_WINDOW_S
        if est_verify_s is not None and est_verify_s > 0:
            cap_ref = min(cap_ref, float(est_verify_s))
        # 每个候选一份，给自由搜索留两份。下方还要在待试框间均分，
        # 这里必须算所有固定框的总额，否则每份时间又被除了一次。
        n = len(candidates)
        by_work = self.work.limit is not None
        # 临时面积限制会拖慢首解。短于一个验证窗口时优先交出可用候选。
        try_balance = (by_work or rem_budget_s >= cap_ref) and not self.optimize_empty_rect
        warm_total_s = rem_budget_s if by_work else min(rem_budget_s * n / (n + 2), cap_ref)
        warm_limit = self.work.remaining * n / (n + 2)
        if warm_total_s <= _WATCHDOG_POLL_S:
            return
        t_end = started + warm_total_s
        # 每个几何先试一个分配。已找到分配但未通过检查时，可在同一限额内换种子重试。
        pending = list(candidates)
        while pending:
            remaining = t_end - monotonic()
            if remaining <= _WATCHDOG_POLL_S or self.work.used >= warm_limit:
                break
            share = remaining / len(pending)
            trial_work = (warm_limit - self.work.used) / len(pending)
            boxes = pending.pop(0)
            attempt = self._fixed_start(
                boxes,
                g0.index,
                seed + len(self.curve.fixed_attempts),
                t_end if by_work else min(t_end, monotonic() + share),
                workers,
                cut_library,
                allowance=trial_work,
                balance=try_balance and bool(pending),
            )
            if attempt is not None:
                # 先保住过了全部检查的起点。用同一个临时几何改善分配，
                # 避免把几百条跨带的首解直接交给自由模型从头整理。
                if not self.optimize_empty_rect:
                    # 固定框内分配也要计入首解后的打磨总额，给自由搜索留出时间。
                    polish_end = t_end if by_work else min(t_end, attempt.found_at + rem_budget_s / 3)
                    if (self.work.used < warm_limit if by_work else
                            polish_end - monotonic() > self.curve.fixed_valid_s):
                        attempt = self._improve_start(
                            attempt, boxes, g0.index, seed, polish_end, workers, cut_library,
                            allowance=warm_limit-self.work.used,
                        )
                self._hint_assignment(attempt)
                return attempt
            if self.curve.fixed_attempts[-1]["outcome"] == "rejected" and (
                    not by_work or self.work.calls[-1][2] > 0):
                pending.append(boxes)
        # 如果整套第一提示（矩形与空隙）已在固定模型中证否，不再传给自由搜索。
        if (
            self.curve.fixed_attempts
            and self.curve.fixed_attempts[0]["outcome"] == "infeasible"
        ):
            self.model.clear_hints()
        return None

    def _fixed_model(self, boxes, gap):
        warm = self.model.clone()
        warm.clear_hints()
        for i, box in enumerate(boxes):
            for var, val in zip(self.rects[i], box):
                warm.add(warm.get_int_var_from_proto_index(var.index) == val)
        if gap is not None:
            warm.add(warm.get_int_var_from_proto_index(self.gap_idx_var.index) == gap)
            self._bound_fixed_sections(warm, boxes, gap)
        return warm

    def _bound_fixed_sections(self, warm, boxes, gap):
        """固定整厂几何之后，同一边的两段口也可能隔着空地。约束仅属于该副本。"""
        if not self.root_decide or len(boxes) != self.K:
            return
        blocked = set()
        # 自由空地还没定位置，但框与邻区的接触范围已经知道。
        if self.target_empty_rect and len(self.target_empty_rect) == 4:
            rx, ry, w, h = self.target_empty_rect
            blocked.update((x, y) for x in range(rx, rx+w) for y in range(ry, ry+h))
        walls = WALL_GAP_LAYOUTS[gap]
        for y in walls.left_starts:
            blocked.update((0, y+k) for k in range(3))
        for x in walls.bottom_starts:
            blocked.update((x+k, self.H-1) for k in range(3))
        by_item = defaultdict(list)
        for tag in self.tags:
            by_item[tag[0]].append(tag)

        for (i, _), bands in sections.fixed_bands(boxes, blocked).items():
            area = []
            for length, capacity, left, right in bands:
                needed = []
                for item, tags in by_item.items():
                    count = warm.new_int_var(0, capacity, "")
                    total = self.device_demand[i].get(item, 0) + sum(
                        t[1] * sum(self.out_flows[i][t]) for t in tags
                    )
                    for src, dst in ((left, right), (right, left)):
                        incoming = sum(t[1] * self.pair_flows[j, i, t] for t in tags for j in src)
                        outgoing = sum(t[1] * self.pair_flows[i, j, t] for t in tags for j in dst)
                        warm.add(RATE_UNIT * count >= incoming + outgoing - total)
                    needed.append(count)
                warm.add(sum(needed) <= capacity)
                area.append(length * sum(needed))
            warm.add(self.transport_vars[i] >= sum(area))

    def _improve_start(self, incumbent, boxes, gap, seed, deadline, workers, cut_library, *, allowance=None):
        """沿已用的供货关系重新配平。临时副本没有改善时保留原解。"""
        start = monotonic()
        warm = self._fixed_model(boxes, gap)
        # 暂留核心归属和各区箱数，允许设施移动、机器换区、在用的流增减或归零。
        # 不把“缺口估计为零”变成硬条件，原有完整解始终是本轮可用的起点。
        for z in (*self.has_core, *self.box_count):
            warm.add(z == incumbent.values[z.index])
        for flow in self.pair_flows.values():
            if not incumbent.values[flow.index]:
                warm.add(flow == 0)
        for idx, value in enumerate(incumbent.values):
            warm.add_hint(warm.get_int_var_from_proto_index(idx), value)
        keeper = _FixedImprover(self, cut_library, incumbent)
        ws = cp.CpSolver()
        ws.parameters.num_workers = max(1, int(workers))
        ws.parameters.random_seed = int(seed)
        ws.parameters.cp_model_probing_level = 0
        ws.parameters.linearization_level = 2
        ws.parameters.max_time_in_seconds = max(0.0, deadline - monotonic())
        status = ws.status_name(self.work.solve("polish", ws, warm, keeper, allowance=allowance))
        record = self.curve.fixed_attempts[-1]
        record.update(polish_status=status, polish_s=monotonic() - start,
                      polish_accepted=keeper.accepted, polish_rejected=keeper.rejected,
                      polish_links=sum(incumbent.values[v.index] > 0 for v in self.pair_flows.values()))
        if status == "MODEL_INVALID":
            raise ValueError(ws.response_stats())
        if keeper.accepted:
            record.update(polished_cross=keeper.best.cross, polished_starve=keeper.best.starve,
                          polished_at_s=keeper.best.found_at - self.t_build_start)
        return keeper.best

    def _balance_start(self, warm, boxes):
        """先找机身面积接近可用地份额的分配。最大机身给离散分配留一个单位的误差。"""
        area = self.body_budget_area
        for i, (l, t, r, b) in enumerate(boxes):
            usable = ((r-l)*(b-t) - _CORE_AREA * self.has_core[i]
                      - 3 * self.wall_count[i] - self.reserve_area[i])
            body = self.machine_areas[i] + SIZES3[0][0] * SIZES3[0][1] * self.box_count[i]
            warm.add(area * (body - self.largest_body) <= self.r_parent * usable)

    def _fixed_start(self, boxes, gap, seed, deadline, workers, cut_library, *,
                     allowance=None, balance=False):
        start = monotonic()
        warm = self._fixed_model(boxes, gap)
        if balance:
            self._balance_start(warm, boxes)
        warm.clear_objective()
        ws = cp.CpSolver()
        ws.parameters.num_workers = max(1, int(workers))
        ws.parameters.cp_model_probing_level = 0
        ws.parameters.random_seed = int(seed)
        ws.parameters.stop_after_first_solution = True
        record = dict(seed=seed, gap=gap, boxes=boxes, balance=balance)
        self.curve.fixed_attempts.append(record)
        remaining = deadline - monotonic()
        if remaining <= 0:
            record.update(outcome="not_started", elapsed_s=monotonic() - start)
            return None
        ws.parameters.max_time_in_seconds = remaining
        status = ws.status_name(self.work.solve("start", ws, warm, allowance=allowance))
        record.update(status=status, elapsed_s=monotonic() - start)
        if status == "MODEL_INVALID":
            raise ValueError(ws.response_stats())
        if status not in OK_STATUS:
            record["outcome"] = "undecided"
            if status == "INFEASIBLE":
                record["outcome"] = "balance_failed" if balance else "infeasible"
            return None
        parent, blocks, flows, slots = self.decode_with_slots(ws)
        bad = self._partition_violations(ws, parent, blocks, slots, cut_library)
        if bad:
            reasons = Counter(reason for _, _, reason in bad["arith_bad"])
            for name in ("bare_bad", "contract_bad", "core_bad", "empty_bad", "retry_duplicate"):
                if bad.get(name):
                    reasons[name] += 1
            record.update(
                outcome="rejected", rejections=dict(reasons), cut_hits=len(bad["cut_hits"])
            )
            # 和主搜索共用已验证的必要条件。一次分配失败不排除这套矩形。
            for _, qb, reason in bad["arith_bad"]:
                self.install_lazy_arith_cut(qb, reason)
            return None
        self.curve.fixed_valid_s = self.curve.relative()
        initial = _FixedStart.capture(self, ws, parent, blocks, flows)
        record.update(
            outcome="accepted",
            cross_belts=initial.cross,
            max_deficit=initial.deficit,
            max_starve=initial.starve,
            sizes=[sum(b["规格"].values()) for b in blocks],
        )
        return initial

    def _side_flow_expr(
        self, block_idx: int, side_d: int, io: str, tag: tuple[str, int]
    ) -> Any:
        """投影子块 block_idx 在指定面 side_d、方向 io、标签 tag 上的过界带数表达式（带缓存复用）。"""
        if tag not in self.tags:
            return 0
        cache_key = (block_idx, side_d, io, tag)
        if cache_key in self._side_flow_cache:
            return self._side_flow_cache[cache_key]
        terms = []
        for g_idx, grp in enumerate(self.outer_groups):
            if (
                grp["d"] == side_d
                and grp["io"] == io
                and (grp["item"], grp["rate"]) == tag
            ):
                terms.append(self.outer_flows[block_idx, g_idx])
        for other in range(self.K):
            if other == block_idx:
                continue
            lo_idx, hi_idx = (
                (block_idx, other) if block_idx < other else (other, block_idx)
            )
            _, adj_1, adj_2, adj_3 = self.pair_adj[lo_idx, hi_idx]
            dir_flag = None
            if block_idx == lo_idx:
                if side_d == 1:
                    dir_flag = adj_1
                elif side_d == 2:
                    dir_flag = adj_2
                elif side_d == 3:
                    dir_flag = adj_3
            else:
                if side_d == 3:
                    dir_flag = adj_1
                elif side_d == 0:
                    dir_flag = adj_2
                elif side_d == 1:
                    dir_flag = adj_3
            if dir_flag is None:
                continue
            f_var = (
                self.pair_flows[block_idx, other, tag]
                if io == "出"
                else self.pair_flows[other, block_idx, tag]
            )
            dom = list(f_var.proto.domain)
            ub = max(int(v) for v in dom) if dom else 0
            proj = self._var(0, ub)
            self.model.add(proj == f_var).only_enforce_if(dir_flag)
            self.model.add(proj == 0).only_enforce_if(~dir_flag)
            terms.append(proj)
        expr = sum(terms) if terms else 0
        self._side_flow_cache[cache_key] = expr
        return expr

    def _rule_reachable_on_parent(self, variant_rule: dict[str, Any]) -> bool:
        """快速判定一条永久割在当前父块规格/设施上限下是否可能触发（含 d=0 带墙大区割预装支持！）。"""
        kind = variant_rule.get("kind")
        if kind == "L2":
            return (
                sections.full_span_rule(variant_rule)
                and variant_rule["w"] <= self.W
                and variant_rule["h"] <= self.H
            )
        if kind not in ("L1", "L1_plus", "exact_relaxed"):
            return False
        rw, rh = variant_rule.get("w"), variant_rule.get("h")
        if rw is not None and int(rw) < 1:
            return False
        if rh is not None and int(rh) < 1:
            return False
        if not _cuts_mod.is_rule_dim_monotone(variant_rule):
            if rw is not None and int(rw) > self.W:
                return False
            if rh is not None and int(rh) > self.H:
                return False
        fix = variant_rule.get("fixture") or {}
        if fix.get("core") is not None and self.cx_var is None:
            return False
        if (fix.get("reserves") or []) and not self.active_reserve_rects:
            return False
        req_walls = fix.get("walls") or []
        if req_walls:
            if self.root_decide:
                n_req_l = sum(1 for w in req_walls if w[0] == "左")
                n_req_b = sum(1 for w in req_walls if w[0] == "下")
                if n_req_l > WALL_PORT_PER_SIDE or n_req_b > WALL_PORT_PER_SIDE:
                    return False
                if n_req_l > 0 and self.ox != 0:
                    return False
                if n_req_b > 0 and (self.oy + self.H) != self.h_root:
                    return False
            else:
                if len(req_walls) > len(self.raw_parent.get("墙口", [])):
                    return False
        if kind in ("L1", "L1_plus"):
            shapes = variant_rule.get("shapes") or (0, 0, 0)
            return all(
                int(shapes[s]) <= self._rigid_totals[s] for s in range(3)
            )
        if not assumptions_imply_query(variant_rule, self.raw_parent):
            return False
        if variant_rule.get("pinned_segments") is not None:
            return False
        req_specs = variant_rule.get("specs") or {}
        return all(
            int(cnt) <= self.raw_parent["规格"].get(sp, 0)
            for sp, cnt in req_specs.items()
        )

    def _precompute_root_wall_placements(
        self,
        req_walls: list[list],
        rw: int | None,
        rh: int | None,
        pwa: set[str],
        kind: str,
    ) -> dict[str, Any] | None:
        """为 d=0 (root_decide=True) 计算平移不变的带墙割编译模式（彻底消除 hit_frame 单坐标焊死！）。"""
        if any(len(w) != 3 for w in req_walls):
            variant_norm = _cuts_mod.normalize_cut_rule(
                {"kind": kind, "w": rw, "h": rh, "fixture": {"walls": req_walls, "reserves": []}}
            )
            req_walls = variant_norm["fixture"]["walls"]

        n_left = sum(1 for w in req_walls if w[0] == "左")
        n_bot = sum(1 for w in req_walls if w[0] == "下")

        # 1) 周期单侧墙消融割（h=None 左墙 或 w=None 底墙）
        if "h" in pwa and "w" not in pwa and n_left > 0 and n_bot == 0:
            max_end = max(int(w[1]) + 3 for w in req_walls)
            r_gaps = max(0, max_end - 3 * n_left)
            if r_gaps == 0:
                return {"mode": "periodic_left_zero_gap", "n_left": n_left}
            # 1-gap prefix: collect exact (gap_idx, y_start) pairs whose walls start with req_walls
            pairs_gy: list[tuple[int, int]] = []
            for g in self.active_wall_layouts:
                for y_s in g.allowed_left_cuts:
                    sub_starts = [t - y_s for t in g.left_starts if t >= y_s][:n_left]
                    if len(sub_starts) == n_left and [
                        ["左", int(off), "左"] for off in sub_starts
                    ] == req_walls:
                        pairs_gy.append((g.index, int(y_s)))
            return {"mode": "periodic_left_prefix", "n_left": n_left, "pairs": pairs_gy} if pairs_gy else None

        if "w" in pwa and "h" not in pwa and n_bot > 0 and n_left == 0:
            max_end = max(int(w[1]) + 3 for w in req_walls)
            r_gaps = max(0, max_end - 3 * n_bot)
            if r_gaps == 0:
                return {"mode": "periodic_bot_zero_gap", "n_bot": n_bot}
            pairs_gx: list[tuple[int, int]] = []
            for g in self.active_wall_layouts:
                for x_s in g.allowed_bottom_cuts:
                    sub_starts = [t - x_s for t in g.bottom_starts if t >= x_s][:n_bot]
                    if len(sub_starts) == n_bot and [
                        ["下", int(off), "下"] for off in sub_starts
                    ] == req_walls:
                        pairs_gx.append((g.index, int(x_s)))
            return {"mode": "periodic_bot_prefix", "n_bot": n_bot, "pairs": pairs_gx} if pairs_gx else None

        # 2) 仅左墙固定墙口模式
        if n_left > 0 and n_bot == 0:
            std_zero_gap = [["左", 3 * j, "左"] for j in range(n_left)]
            if req_walls == std_zero_gap and (rh is None or int(rh) >= 3 * n_left):
                # 任何满足 X_i==0, bot_wall_count==0, left_wall_count==n_left, heights[i]==3*n_left 的块必 100% 具有 std_zero_gap！
                return {"mode": "left_zero_gap", "n_left": n_left, "exact_h": 3 * n_left}
            # 含 1 格空隙相位的特定局部偏移：枚举全部合法 (gap_idx, Y_i, V_i) 三元组（每个 gap 至多 1 个位置，总数 <= 24）
            triples_l: list[tuple[int, int, int]] = []
            max_h_chk = int(rh) if rh is not None else self.H
            exact_h_only = not _cuts_mod.is_rule_dim_monotone(
                {"kind": kind, "fixture": {"walls": req_walls, "reserves": []}}
            )
            for g in self.active_wall_layouts:
                cuts_l = g.allowed_left_cuts
                for idx_a, y_s in enumerate(cuts_l):
                    for y_e in cuts_l[idx_a + 1 :]:
                        span_h = y_e - y_s
                        if rh is not None:
                            if exact_h_only and span_h != max_h_chk:
                                continue
                            if span_h > max_h_chk:
                                break
                        w_in = [
                            ["左", int(t - y_s), "左"]
                            for t in g.left_starts
                            if y_s <= t and t + 3 <= y_e
                        ]
                        if w_in == req_walls:
                            triples_l.append((g.index, int(y_s), int(y_e)))
            return {"mode": "left_triples", "triples": triples_l} if triples_l else None

        # 3) 仅底墙固定墙口模式
        if n_bot > 0 and n_left == 0:
            std_zero_gap_b = [["下", 3 * j, "下"] for j in range(n_bot)]
            if req_walls == std_zero_gap_b and (rw is None or int(rw) >= 3 * n_bot):
                return {"mode": "bot_zero_gap", "n_bot": n_bot, "exact_w": 3 * n_bot}
            triples_b: list[tuple[int, int, int]] = []
            max_w_chk = int(rw) if rw is not None else self.W
            exact_w_only = not _cuts_mod.is_rule_dim_monotone(
                {"kind": kind, "fixture": {"walls": req_walls, "reserves": []}}
            )
            for g in self.active_wall_layouts:
                cuts_b = g.allowed_bottom_cuts
                for idx_a, x_s in enumerate(cuts_b):
                    for x_e in cuts_b[idx_a + 1 :]:
                        span_w = x_e - x_s
                        if rw is not None:
                            if exact_w_only and span_w != max_w_chk:
                                continue
                            if span_w > max_w_chk:
                                break
                        w_in = [
                            ["下", int(t - x_s), "下"]
                            for t in g.bottom_starts
                            if x_s <= t and t + 3 <= x_e
                        ]
                        if w_in == req_walls:
                            triples_b.append((g.index, int(x_s), int(x_e)))
            return {"mode": "bot_triples", "triples": triples_b} if triples_b else None

        # 4) 左+底双墙左下角锚定模式（局部坐标由左下角 (0, h_root-1) 唯一锚定，零宽度/高度焊死！）
        if n_left > 0 and n_bot > 0:
            valid_gaps: list[int] = []
            for g in self.active_wall_layouts:
                bot_most_left = sorted(g.left_starts)[-n_left:]
                left_most_bot = sorted(g.bottom_starts)[:n_bot]
                if len(bot_most_left) != n_left or len(left_most_bot) != n_bot:
                    continue
                cand_w = sorted(
                    [["左", int((self.h_root - 1) - t), "左下"] for t in bot_most_left]
                    + [["下", int(t), "下"] for t in left_most_bot]
                )
                if cand_w == req_walls:
                    valid_gaps.append(g.index)
            return (
                {"mode": "corner_double", "n_left": n_left, "n_bot": n_bot, "gaps": valid_gaps}
                if valid_gaps
                else None
            )
        return None

    def install_cut_variant(
        self,
        variant_rule: dict[str, Any],
        target_slots: Sequence[int] | None = None,
        hit_frame: Sequence[int] | None = None,
    ) -> bool:
        """将永久宽割变体编译为零误杀平移不变 + 擦除引理颜色投影单调 CP-SAT 排除子句。"""
        _ = hit_frame
        kind = variant_rule.get("kind")
        if kind == "L2":
            if not sections.full_span_rule(variant_rule):
                return False
            if any(side in SIDES for side, *_ in variant_rule["limits"]):
                self._install_edge_capacity()
            for i in range(self.K) if target_slots is None else target_slots:
                terms = [
                    (self.active[i], "eq", 1),
                    (self.widths[i], "eq", variant_rule["w"]),
                    (self.heights[i], "eq", variant_rule["h"]),
                ]
                for typ, cap, _ in variant_rule["bodies"]:
                    required = sum(
                        n for t, c, n in variant_rule["bodies"] if typ == t and c <= cap
                    )
                    count = sum(
                        v
                        for name, v in self.counts[i].items()
                        if SHAPE_INDEX[name] == typ
                        and sections.ports(name, self.direct_mode, self.fp.half_leaf_three_way)[
                            1
                        ]
                        <= cap
                    )
                    if typ == 0 and cap >= 3:
                        count += self.box_count[i]
                    terms.append((count, "ge", required))
                for side, lo, hi, n in variant_rule["limits"]:
                    load = (self.crossing_counts[i, side] if side in ("x", "y")
                            else self._total_on_edge(i, SIDES.index(side)))
                    terms.append((load, "ge", n))
                self.exclude_conjunction(terms)
            return True
        if kind not in ("L1", "L1_plus", "exact_relaxed"):
            return False

        fix = variant_rule["fixture"]
        req_walls = fix.get("walls") or []
        req_core = fix.get("core")
        req_res = fix.get("reserves") or []
        req_wall_quota = fix.get("wall_ore_quota")
        pwa = set(variant_rule.get("periodic_wall_axes") or ())
        has_free_wall_quota = (
            self.root_decide and self.fp.wall_policy != WallPolicy.FIXED_SPEC.value
        ) or (self.parent_wall_quota is not None)

        i0_items: set[str] = set()
        s_items_map: dict[str, frozenset[str]] = {}
        if kind == "exact_relaxed":
            if not assumptions_imply_query(variant_rule, self.raw_parent):
                return False
            if variant_rule.get("pinned_segments") is not None:
                return False
            # 逐口固定矿不能只按块级配额编译；使用逐口匹配和精确分配排除。
            if fix.get("fixed_wall_ores"):
                return False
            req_specs = variant_rule.get("specs") or {}
            if any(
                int(cnt) > self.raw_parent["规格"].get(sp, 0)
                for sp, cnt in req_specs.items()
            ):
                return False
            i0_items = rule_involved_items(variant_rule)
            s_items_map = spec_items_map()
            # 在 219 d=0 根层所有墙口 100% 出矿：若非周期墙割且蓝铁矿与源矿均在 I0 中，总配额须等于墙口数
            if (
                self.root_decide
                and req_walls
                and not pwa
                and req_wall_quota is not None
                and "蓝铁矿" in i0_items
                and "源矿" in i0_items
            ):
                if isinstance(req_wall_quota, dict):
                    tot_wq = int(req_wall_quota.get("蓝铁矿", 0)) + int(req_wall_quota.get("源矿", 0))
                else:
                    tot_wq = int(req_wall_quota[0]) + int(req_wall_quota[1])
                if tot_wq != len(req_walls):
                    return False

        if req_core is not None and self.cx_var is None:
            return False
        if req_res and not self.active_reserve_rects:
            return False
        if len(req_res) > len(self.active_reserve_rects):
            return False

        dim_op = "le" if _cuts_mod.is_rule_dim_monotone(variant_rule) else "eq"
        rw, rh = variant_rule.get("w"), variant_rule.get("h")

        root_wall_plan: dict[str, Any] | None = None
        if self.root_decide and req_walls:
            if self.ox != 0 and any(w[0] == "左" for w in req_walls):
                return False
            if (self.oy + self.H) != self.h_root and any(w[0] == "下" for w in req_walls):
                return False
            root_wall_plan = self._precompute_root_wall_placements(
                req_walls,
                int(rw) if rw is not None else None,
                int(rh) if rh is not None else None,
                pwa,
                kind,
            )
            if root_wall_plan is None:
                return False

        front_grid = packing.from_rule(variant_rule) if kind == "L1_plus" else None
        slots = range(self.K) if target_slots is None else target_slots
        installed_any = False
        for i in slots:
            terms: list[tuple[Any, str, int]] = []
            if self.optional_slots and i >= self.m_min:
                terms.append((self.active[i], "eq", 1))

            if rw is not None:
                terms.append((self.widths[i], dim_op, int(rw)))
            if rh is not None:
                terms.append((self.heights[i], dim_op, int(rh)))

            # 1) fixture: core（exact_relaxed 支持 I0 颜色投影；L1 无核割在含核块上同样成立）
            if req_core is None:
                if kind == "exact_relaxed":
                    terms.append((self.has_core[i], "eq", 0))
            else:
                if not self.root_decide and kind == "exact_relaxed":
                    p_core_fix = extract_fixture(
                        self.raw_parent, geometry_only=False
                    )["core"]
                    if p_core_fix is None:
                        continue
                    if self.mobility.core:
                        terms.append((self.axis_ud_var, "eq", int(req_core["取货轴"] == "上下")))
                    elif p_core_fix.get("取货轴") != req_core.get("取货轴"):
                        continue
                    if i0_items:
                        p_co = [r for r in (p_core_fix.get("出矿") or []) if str(r[0]) in i0_items]
                        r_co = [r for r in (req_core.get("出矿") or []) if str(r[0]) in i0_items]
                        p_cs = [r for r in (p_core_fix.get("收货") or []) if str(r[0]) in i0_items]
                        r_cs = [r for r in (req_core.get("收货") or []) if str(r[0]) in i0_items]
                        if p_co != r_co or p_cs != r_cs:
                            continue
                    else:
                        if (
                            p_core_fix.get("出矿") != req_core.get("出矿")
                            or p_core_fix.get("收货") != req_core.get("收货")
                        ):
                            continue
                elif self.root_decide and kind == "exact_relaxed":
                    req_ax = int(req_core.get("取货轴") == "上下")
                    terms.append((self.axis_ud_var, "eq", req_ax))
                    wanted_c_ores: Counter[str] = Counter()
                    bad_side_ore = False
                    for m_name, m_cnt, m_sd in req_core.get("出矿") or []:
                        if m_sd and (not i0_items or str(m_name) in i0_items):
                            bad_side_ore = True
                            break
                        wanted_c_ores[str(m_name)] += int(m_cnt)
                    if bad_side_ore:
                        return False
                    for ore_n, c_var in (("源矿", self.core_src_var), ("蓝铁矿", self.core_iron_var)):
                        if not i0_items or ore_n in i0_items:
                            terms.append((c_var, "eq", int(wanted_c_ores[ore_n])))
                    sink_map = {
                        **{("高容谷地电池", r): v for r, v in self.core_bat_vars.items()},
                        **{("精选荞愈胶囊", r): v for r, v in self.core_cap_vars.items()},
                    }
                    wanted_sinks: Counter[tuple[str, int]] = Counter()
                    ok_sinks = True
                    for it_s, rt_s, cnt_s in req_core.get("收货") or []:
                        if i0_items and str(it_s) not in i0_items:
                            continue
                        if (it_s, int(rt_s)) not in sink_map:
                            ok_sinks = False
                            break
                        wanted_sinks[it_s, int(rt_s)] += int(cnt_s)
                    if not ok_sinks:
                        continue
                    for (it_k, rt_k), v_s in sink_map.items():
                        if not i0_items or it_k in i0_items:
                            terms.append((v_s, "eq", wanted_sinks[it_k, rt_k]))

                terms.append((self.has_core[i], "eq", 1))
                dx, dy = map(int, req_core["rel_pos"])
                X_i, Y_i, _, _ = self.global_rects[i]
                terms.append((self.cx_var - X_i, "eq", dx))
                terms.append((self.cy_var - Y_i, "eq", dy))

            # 2) fixture: reserves
            if not req_res:
                if kind == "exact_relaxed":
                    terms.append((self.reserve_area[i], "eq", 0))
            elif len(req_res) == 1 and len(self.reserve_intersections[i]) == 1:
                rx_rel, ry_rel, rw_r, rh_r = map(int, req_res[0])
                ix0, iy0, ow, oh, _ = self.reserve_intersections[i][0]
                X_i, Y_i, _, _ = self.global_rects[i]
                terms.extend(
                    [
                        (ow, "eq", rw_r),
                        (oh, "eq", rh_r),
                        (ix0 - X_i, "eq", rx_rel),
                        (iy0 - Y_i, "eq", ry_rel),
                    ]
                )
            else:
                continue

            # 3) fixture: walls & wall_ore_quota（平移不变 + 周期外墙支持 + I0 矿种投影）
            if kind == "exact_relaxed":
                if not req_walls:
                    terms.append((self.wall_count[i], "eq", 0))
                elif not pwa:
                    terms.append((self.wall_count[i], "eq", len(req_walls)))
                if req_wall_quota is not None:
                    if isinstance(req_wall_quota, dict):
                        n_iron_req = int(req_wall_quota.get("蓝铁矿", 0))
                        n_src_req = int(req_wall_quota.get("源矿", 0))
                    else:
                        n_iron_req, n_src_req = map(int, req_wall_quota)
                    if not i0_items or "蓝铁矿" in i0_items:
                        terms.append(
                            (self.block_wall_ore_vars[i]["蓝铁矿"], "eq", n_iron_req)
                        )
                    if not i0_items or "源矿" in i0_items:
                        terms.append(
                            (self.block_wall_ore_vars[i]["源矿"], "eq", n_src_req)
                        )

            if req_walls:
                if self.root_decide:
                    assert root_wall_plan is not None
                    wmode = root_wall_plan["mode"]
                    X_i, Y_i, U_i, V_i = self.global_rects[i]
                    if wmode == "periodic_left_zero_gap":
                        terms.append((self.touch_outer[i][3], "eq", 1))
                        terms.append((self._get_bot_wall_count(i), "eq", 0))
                        terms.append((self._get_left_wall_count(i), "ge", int(root_wall_plan["n_left"])))
                        if kind == "exact_relaxed":
                            terms.append((self.heights[i] - 3 * self._get_left_wall_count(i), "eq", 0))
                        else:
                            terms.append((self.heights[i] - 3 * self._get_left_wall_count(i), "le", 1))
                    elif wmode == "periodic_left_prefix":
                        terms.append((self.touch_outer[i][3], "eq", 1))
                        terms.append((self._get_bot_wall_count(i), "eq", 0))
                        terms.append((self._get_left_wall_count(i), "ge", int(root_wall_plan["n_left"])))
                        terms.append(
                            (
                                self.heights[i] - 3 * self._get_left_wall_count(i),
                                "eq" if kind == "exact_relaxed" else "le",
                                1,
                            )
                        )
                        pair_lits = []
                        for g_id, y_s in root_wall_plan["pairs"]:
                            pf = self._flag()
                            self.model.add_min_equality(
                                pf,
                                [
                                    self._literal(self.gap_idx_var, "eq", g_id),
                                    self._literal(Y_i, "eq", y_s),
                                ],
                            )
                            pair_lits.append(pf)
                        any_pf = self._flag()
                        self.model.add_max_equality(any_pf, pair_lits)
                        terms.append((any_pf, "eq", 1))
                    elif wmode == "periodic_bot_zero_gap":
                        terms.append((self.touch_outer[i][2], "eq", 1))
                        terms.append((self._get_left_wall_count(i), "eq", 0))
                        terms.append((self._get_bot_wall_count(i), "ge", int(root_wall_plan["n_bot"])))
                        if kind == "exact_relaxed":
                            terms.append((self.widths[i] - 3 * self._get_bot_wall_count(i), "eq", 0))
                        else:
                            terms.append((self.widths[i] - 3 * self._get_bot_wall_count(i), "le", 1))
                    elif wmode == "periodic_bot_prefix":
                        terms.append((self.touch_outer[i][2], "eq", 1))
                        terms.append((self._get_left_wall_count(i), "eq", 0))
                        terms.append((self._get_bot_wall_count(i), "ge", int(root_wall_plan["n_bot"])))
                        terms.append(
                            (
                                self.widths[i] - 3 * self._get_bot_wall_count(i),
                                "eq" if kind == "exact_relaxed" else "le",
                                1,
                            )
                        )
                        pair_lits = []
                        for g_id, x_s in root_wall_plan["pairs"]:
                            pf = self._flag()
                            self.model.add_min_equality(
                                pf,
                                [
                                    self._literal(self.gap_idx_var, "eq", g_id),
                                    self._literal(X_i, "eq", x_s),
                                ],
                            )
                            pair_lits.append(pf)
                        any_pf = self._flag()
                        self.model.add_max_equality(any_pf, pair_lits)
                        terms.append((any_pf, "eq", 1))
                    elif wmode == "left_zero_gap":
                        terms.append((self.touch_outer[i][3], "eq", 1))
                        terms.append((self._get_bot_wall_count(i), "eq", 0))
                        terms.append((self._get_left_wall_count(i), "eq", int(root_wall_plan["n_left"])))
                        terms.append((self.heights[i], "eq", int(root_wall_plan["exact_h"])))
                    elif wmode == "bot_zero_gap":
                        terms.append((self.touch_outer[i][2], "eq", 1))
                        terms.append((self._get_left_wall_count(i), "eq", 0))
                        terms.append((self._get_bot_wall_count(i), "eq", int(root_wall_plan["n_bot"])))
                        terms.append((self.widths[i], "eq", int(root_wall_plan["exact_w"])))
                    elif wmode == "left_triples":
                        terms.append((self.touch_outer[i][3], "eq", 1))
                        terms.append((self._get_bot_wall_count(i), "eq", 0))
                        tr_lits = []
                        for g_id, y_s, y_e in root_wall_plan["triples"]:
                            tf = self._flag()
                            self.model.add_min_equality(
                                tf,
                                [
                                    self._literal(self.gap_idx_var, "eq", g_id),
                                    self._literal(Y_i, "eq", y_s),
                                    self._literal(V_i, "eq", y_e),
                                ],
                            )
                            tr_lits.append(tf)
                        any_tf = self._flag()
                        self.model.add_max_equality(any_tf, tr_lits)
                        terms.append((any_tf, "eq", 1))
                    elif wmode == "bot_triples":
                        terms.append((self.touch_outer[i][2], "eq", 1))
                        terms.append((self._get_left_wall_count(i), "eq", 0))
                        tr_lits = []
                        for g_id, x_s, x_e in root_wall_plan["triples"]:
                            tf = self._flag()
                            self.model.add_min_equality(
                                tf,
                                [
                                    self._literal(self.gap_idx_var, "eq", g_id),
                                    self._literal(X_i, "eq", x_s),
                                    self._literal(U_i, "eq", x_e),
                                ],
                            )
                            tr_lits.append(tf)
                        any_tf = self._flag()
                        self.model.add_max_equality(any_tf, tr_lits)
                        terms.append((any_tf, "eq", 1))
                    elif wmode == "corner_double":
                        terms.append((self.touch_outer[i][3], "eq", 1))
                        terms.append((self.touch_outer[i][2], "eq", 1))
                        terms.append((self._get_left_wall_count(i), "eq", int(root_wall_plan["n_left"])))
                        terms.append((self._get_bot_wall_count(i), "eq", int(root_wall_plan["n_bot"])))
                        gap_lits = [
                            self._literal(self.gap_idx_var, "eq", g_id)
                            for g_id in root_wall_plan["gaps"]
                        ]
                        gap_in_set = self._flag()
                        self.model.add_max_equality(gap_in_set, gap_lits)
                        terms.append((gap_in_set, "eq", 1))
                else:
                    p_walls = self.raw_parent.get("墙口", [])
                    X_i, Y_i, _, V_i = self.global_rects[i]
                    if pwa:
                        # 子块层周期外墙消融割编译（L1 允许 <=1 格墙隙；exact_relaxed 要求 0 格墙隙即标准周期排布）
                        if "h" in pwa and "w" not in pwa:
                            if self.ox != 0:
                                continue
                            max_re = max(int(w[1]) + 3 for w in req_walls)
                            if kind == "exact_relaxed" and max_re > 3 * len(req_walls):
                                continue
                            terms.append((self.touch_outer[i][3], "eq", 1))
                            terms.append((self._get_bot_wall_count(i), "eq", 0))
                            terms.append((self._get_left_wall_count(i), "ge", len(req_walls)))
                            if kind == "exact_relaxed":
                                terms.append((self.heights[i] - 3 * self._get_left_wall_count(i), "eq", 0))
                            else:
                                terms.append((self.heights[i] - 3 * self._get_left_wall_count(i), "le", 1))
                        elif "w" in pwa and "h" not in pwa:
                            if (self.oy + self.H) != self.h_root:
                                continue
                            max_re = max(int(w[1]) + 3 for w in req_walls)
                            if kind == "exact_relaxed" and max_re > 3 * len(req_walls):
                                continue
                            terms.append((self.touch_outer[i][2], "eq", 1))
                            terms.append((self._get_left_wall_count(i), "eq", 0))
                            terms.append((self._get_bot_wall_count(i), "ge", len(req_walls)))
                            if kind == "exact_relaxed":
                                terms.append((self.widths[i] - 3 * self._get_bot_wall_count(i), "eq", 0))
                            else:
                                terms.append((self.widths[i] - 3 * self._get_bot_wall_count(i), "le", 1))
                        else:
                            continue
                    else:
                        ok_w = True
                        for w_entry in req_walls:
                            if len(w_entry) == 3:
                                s_w, off_w, anchor_w = (
                                    str(w_entry[0]),
                                    int(w_entry[1]),
                                    str(w_entry[2]),
                                )
                                if anchor_w in ("下", "左下"):
                                    if self.oy + self.H != self.h_root:
                                        ok_w = False
                                        break
                                    terms.append((self.touch_outer[i][2], "eq", 1))
                                if anchor_w in ("左", "左下") or s_w == "左":
                                    if self.ox != 0:
                                        ok_w = False
                                        break
                                    terms.append((self.touch_outer[i][3], "eq", 1))
                                cands = []
                                for w_idx, wp in enumerate(p_walls):
                                    if wp["边"] != s_w:
                                        continue
                                    own_flag = self.fixed_wall_owners[w_idx][i]
                                    if anchor_w == "左":
                                        align_expr = int(wp["起"]) - Y_i
                                    elif anchor_w == "下":
                                        align_expr = int(wp["起"]) - X_i
                                    elif anchor_w == "左下":
                                        align_expr = V_i - 1 - int(wp["起"])
                                    else:
                                        ok_w = False
                                        break
                                    align_flag = self._literal(align_expr, "eq", off_w)
                                    if isinstance(align_flag, int):
                                        if align_flag:
                                            cands.append(own_flag)
                                    else:
                                        both = self._flag()
                                        self.model.add_min_equality(
                                            both, [own_flag, align_flag]
                                        )
                                        cands.append(both)
                                if not ok_w or not cands:
                                    ok_w = False
                                    break
                                terms.append((sum(cands), "eq", 1))
                            else:
                                s_w, loc_t, ore_w, depth_w = w_entry
                                if s_w == "下":
                                    terms.append(
                                        (self.heights[i], "eq", int(depth_w) + 1)
                                    )
                                shift = Y_i if s_w == "左" else X_i
                                cands = []
                                for w_idx, wp in enumerate(p_walls):
                                    if wp["边"] != s_w:
                                        continue
                                    if (
                                        kind == "exact_relaxed"
                                        and req_wall_quota is None
                                        and not has_free_wall_quota
                                        and ore_w
                                        and wp.get("矿") != ore_w
                                    ):
                                        continue
                                    own_flag = self.fixed_wall_owners[w_idx][i]
                                    align_flag = self._literal(
                                        int(wp["起"]) - shift, "eq", int(loc_t)
                                    )
                                    if isinstance(align_flag, int):
                                        if align_flag:
                                            cands.append(own_flag)
                                    else:
                                        both = self._flag()
                                        self.model.add_min_equality(
                                            both, [own_flag, align_flag]
                                        )
                                        cands.append(both)
                                if not cands:
                                    ok_w = False
                                    break
                                terms.append((sum(cands), "eq", 1))
                        if not ok_w:
                            continue

            # 4) shapes / specs / boxes / face（严守擦除引理颜色投影子集单调性：仅约束触及 I0 的规格/箱/过界流！）
            if front_grid is not None:
                # 落脚候选集由相对几何与轴向决定，激活下界不绑定矿种。
                terms.append((self.wall_count[i], "eq", len(req_walls)))
                if variant_rule["core_cells"]:
                    axis = int(req_core["取货轴"] == "上下")
                    terms.append((self.axis_ud_var, "eq", axis))
                    ports = (
                        CORE_OUTLET_TOTAL
                        if self.root_decide
                        else sum(
                            row[2]
                            for row in parse_core_ores(self.raw_parent["核心"].get("出矿", []))
                        )
                    )
                    if ports - front_grid.outside_core < variant_rule["core_cells"]:
                        continue
                if variant_rule["wall_cells"]:
                    active = sum(self.block_wall_ore_vars[i].values())
                    terms.append(
                        (active, "ge", variant_rule["wall_cells"] + front_grid.outside_walls)
                    )
            if kind in ("L1", "L1_plus"):
                for s_idx, need in enumerate(variant_rule["shapes"]):
                    if int(need) > 0:
                        terms.append((self.rigid_shape[i][s_idx], "ge", int(need)))
            else:
                req_specs = variant_rule.get("specs") or {}
                if i0_items:
                    for sp, var in self.counts[i].items():
                        if s_items_map[sp] & i0_items:
                            terms.append((var, "eq", int(req_specs.get(sp, 0))))
                else:
                    for sp, var in self.counts[i].items():
                        terms.append((var, "eq", int(req_specs.get(sp, 0))))

                req_boxes = variant_rule.get("boxes") or []
                if not self.root_decide:
                    if not req_boxes and not i0_items:
                        terms.append((self.box_count[i], "eq", 0))
                    else:
                        p_boxes = self.raw_parent.get("成品箱", [])
                        wanted_b = Counter(
                            canonical_digest(normalize_boxes({"成品箱": [b]})[0])
                            for b in [
                                {"品": it_b, "带": lanes_b}
                                for it_b, lanes_b in req_boxes
                            ]
                        )
                        by_sig: dict[str, list[Any]] = defaultdict(list)
                        for b_idx, pb in enumerate(p_boxes):
                            norm_pb = normalize_boxes({"成品箱": [pb]})[0]
                            pb_items = {str(norm_pb[0])} | {str(it) for it, _ in norm_pb[1]}
                            if not i0_items or (pb_items & i0_items):
                                sig = canonical_digest(norm_pb)
                                by_sig[sig].append(self.fixed_box_owners[b_idx][i])
                        if set(wanted_b) - set(by_sig):
                            continue
                        for sig in set(by_sig) | set(wanted_b):
                            terms.append((sum(by_sig[sig]), "eq", wanted_b[sig]))
                else:
                    if any(str(it_b) not in PRODUCTS for it_b, _ in req_boxes):
                        continue
                    i0_prods = {p for p in PRODUCTS if (not i0_items or p in i0_items)}
                    if not req_boxes and len(i0_prods) == len(PRODUCTS):
                        terms.append((self.box_count[i], "eq", 0))
                    elif i0_prods:
                        wanted_by_prod: Counter[str] = Counter()
                        wanted_box_rows: Counter[tuple[str, tuple[tuple[int, int], ...]]] = Counter()
                        for it_b, lanes_b in req_boxes:
                            wanted_by_prod[str(it_b)] += 1
                            rate_cnt = Counter(int(rt) for _, rt in lanes_b)
                            wanted_box_rows[str(it_b), tuple(sorted(rate_cnt.items()))] += 1
                        ok_rb = True
                        for prod_p in sorted(i0_prods):
                            slot_pool = (
                                self.bat_box_slots
                                if prod_p == "高容谷地电池"
                                else self.cap_box_slots
                            )
                            terms.append(
                                (
                                    sum(owners_s[i] for _on_s, _rm_s, owners_s in slot_pool),
                                    "eq",
                                    int(wanted_by_prod[prod_p]),
                                )
                            )
                        for (prod_b, rate_sig), need_cnt in wanted_box_rows.items():
                            slot_pool = (
                                self.bat_box_slots
                                if prod_b == "高容谷地电池"
                                else self.cap_box_slots
                            )
                            match_flags = []
                            for on_s, r_map_s, owners_s in slot_pool:
                                if any(r_k not in r_map_s for r_k, _ in rate_sig):
                                    continue
                                want_dict = dict(rate_sig)
                                sub_lits = [on_s, owners_s[i]] + [
                                    self._literal(r_var, "eq", want_dict.get(r_k, 0))
                                    for r_k, r_var in r_map_s.items()
                                ]
                                mf = self._flag()
                                self.model.add_min_equality(mf, sub_lits)
                                match_flags.append(mf)
                            if len(match_flags) < need_cnt:
                                ok_rb = False
                                break
                            terms.append((sum(match_flags), "ge", need_cnt))
                        if not ok_rb:
                            continue

                req_face = variant_rule.get("face") or []
                tot_face_n = 0
                ok_face = True
                for s_f, io_f, it_f, rt_f, n_f in req_face:
                    tag = (str(it_f), int(rt_f))
                    if tag not in self.tags:
                        ok_face = False
                        break
                    d_f = SIDES.index(str(s_f))
                    expr_f = self._side_flow_expr(i, d_f, str(io_f), tag)
                    terms.append((expr_f, "eq", int(n_f)))
                    tot_face_n += int(n_f)
                if not ok_face:
                    continue
                if i0_items:
                    tot_i0_pins = sum(
                        v
                        for tag_k, vs in self.in_flows[i].items()
                        if tag_k[0] in i0_items
                        for v in vs
                    ) + sum(
                        v
                        for tag_k, vs in self.out_flows[i].items()
                        if tag_k[0] in i0_items
                        for v in vs
                    )
                    terms.append((tot_i0_pins, "eq", tot_face_n))
                else:
                    terms.append((sum(self.block_total_pins[i]), "eq", tot_face_n))

            self.exclude_conjunction(terms)
            installed_any = True
        return installed_any

    def _empty_rect_violation_terms(self, val_reader: Any) -> list[tuple[Any, str, int]]:
        if not self.root_decide:
            return []
        V = val_reader.value
        return [
            (self.cx_var, "eq", V(self.cx_var)),
            (self.cy_var, "eq", V(self.cy_var)),
            (self.axis_ud_var, "eq", V(self.axis_ud_var)),
            (self.gap_idx_var, "eq", V(self.gap_idx_var)),
            (self.rx_var, "eq", V(self.rx_var)),
            (self.ry_var, "eq", V(self.ry_var)),
            (self.rw_var, "eq", V(self.rw_var)),
            (self.rh_var, "eq", V(self.rh_var)),
        ]

    def exclude_empty_rect_violation(self, val_reader: Any) -> None:
        """精确排除违反 empty_rect_valid 的根层 (核心位姿, 墙口布局, 空矩形) 组合（零假割，不绑无关机器数）。"""
        terms = self._empty_rect_violation_terms(val_reader)
        if terms:
            self.exclude_conjunction(terms)

    def _core_bound_violation_terms(self, val_reader: Any, block_idx: int) -> list[tuple[Any, str, int]]:
        # 核心出矿、收货的边与可用格段也依赖邻块，不单独维护一份不完整的投影。
        return self._exact_block_assignment_terms(val_reader, block_idx)

    def exclude_core_bound_violation(self, val_reader: Any, block_idx: int) -> None:
        """精确排除违反 core_bound_valid 的全部依赖变量支撑集（框+核心位姿/收出矿+墙口/空地+矿与成品过界流，100% 零假割）。"""
        self.exclude_conjunction(self._core_bound_violation_terms(val_reader, block_idx))

    def _exact_block_assignment_terms(
        self,
        val_reader: Any,
        block_idx: int,
        *,
        include_flows: bool = True,
        allow_translation_invariance: bool = False,
    ) -> list[tuple[Any, str, int]]:
        V = val_reader.value
        terms: list[tuple[Any, str, int]] = []
        if self.optional_slots and block_idx >= self.m_min:
            terms.append((self.active[block_idx], "eq", int(V(self.active[block_idx]))))

        hc_val = int(self.has_core[block_idx]) if isinstance(self.has_core[block_idx], int) else int(V(self.has_core[block_idx]))
        wc_val = int(self.wall_count[block_idx]) if isinstance(self.wall_count[block_idx], int) else int(V(self.wall_count[block_idx]))
        ra_var = self.reserve_area[block_idx]
        ra_val = int(ra_var) if isinstance(ra_var, int) else int(V(ra_var))
        p_br = self.raw_parent.get("边界规则") or {}
        p_pw = self.raw_parent.get("供电") or {}
        is_pure_floating = (
            allow_translation_invariance
            and not include_flows
            and hc_val == 0
            and wc_val == 0
            and ra_val == 0
            and not p_pw.get("fixed_poles")
            and not p_pw.get("forbidden_poles")
            and not p_br.get("forbid_mouth_cells")
            and not p_br.get("forbid_bridge_cells")
        )
        if is_pure_floating:
            terms.append((self.widths[block_idx], "eq", int(V(self.widths[block_idx]))))
            terms.append((self.heights[block_idx], "eq", int(V(self.heights[block_idx]))))
            if not isinstance(self.has_core[block_idx], int):
                terms.append((self.has_core[block_idx], "eq", 0))
            if not isinstance(ra_var, int):
                terms.append((ra_var, "eq", 0))
        else:
            for z in self.rects[block_idx]:
                terms.append((z, "eq", V(z)))
            if not isinstance(self.has_core[block_idx], int):
                terms.append((self.has_core[block_idx], "eq", hc_val))
                if hc_val and self.variable_core:
                    terms.append((self.cx_var, "eq", V(self.cx_var)))
                    terms.append((self.cy_var, "eq", V(self.cy_var)))
                    terms.append((self.axis_ud_var, "eq", V(self.axis_ud_var)))
                    if self.root_decide:
                        terms.append((self.core_src_var, "eq", V(self.core_src_var)))
            if self.root_decide:
                terms.append((self.gap_idx_var, "eq", V(self.gap_idx_var)))
            if self.root_decide or self.mobility.reserve_size:
                for var_r in (self.rx_var, self.ry_var, self.rw_var, self.rh_var):
                    terms.append((var_r, "eq", V(var_r)))

        for z in self.counts[block_idx].values():
            terms.append((z, "eq", V(z)))
        terms.append((self.box_count[block_idx], "eq", V(self.box_count[block_idx])))
        terms.append((self.wall_count[block_idx], "eq", V(self.wall_count[block_idx])))
        for ore in ORES:
            wv = self.block_wall_ore_vars[block_idx][ore]
            if not isinstance(wv, int):
                terms.append((wv, "eq", V(wv)))
        if self.root_decide:
            for on_b, r_map, ow_b in self.bat_box_slots:
                terms.append((ow_b[block_idx], "eq", V(ow_b[block_idx])))
                if V(ow_b[block_idx]):
                    for rv in r_map.values():
                        terms.append((rv, "eq", V(rv)))
            for on_c, r_map, ow_c in self.cap_box_slots:
                terms.append((ow_c[block_idx], "eq", V(ow_c[block_idx])))
                if V(ow_c[block_idx]):
                    for rv in r_map.values():
                        terms.append((rv, "eq", V(rv)))
        if self.root_decide and hc_val:
            for z in (*self.core_bat_vars.values(), *self.core_cap_vars.values()):
                terms.append((z, "eq", V(z)))
        if not self.root_decide:
            for owners in self.fixed_box_owners:
                z = owners[block_idx]
                terms.append((z, "eq", V(z)))
        if include_flows:
            # 口所在的方向和公边取决于有流邻居的位置，与其他邻对的流无关。
            for other in range(self.K):
                if other == block_idx:
                    continue
                touches = False
                for tag in self.tags:
                    f1 = self.pair_flows[block_idx, other, tag]
                    f2 = self.pair_flows[other, block_idx, tag]
                    terms.append((f1, "eq", V(f1)))
                    if V(f1) or V(f2):
                        touches = True
                    terms.append((f2, "eq", V(f2)))
                if touches:
                    for z in self.rects[other]:
                        terms.append((z, "eq", V(z)))
            for g_idx in range(len(self.outer_groups)):
                zf = self.outer_flows[block_idx, g_idx]
                terms.append((zf, "eq", V(zf)))
        return terms

    def _retry_terms(self, reader, slots):
        """只在真的重复时编译完整分配。流量非负，正项和总量同时确定零项。"""
        terms = []
        for i in slots:
            terms.extend(self._exact_block_assignment_terms(reader, i, include_flows=False))
        if self.optional_slots and len(slots) < self.K:
            terms.append((self.active[len(slots)], "eq", 0))
        for flows in (self.pair_flows, self.outer_flows):
            total = 0
            for var in flows.values():
                n = reader.value(var)
                if n:
                    terms.append((var, "eq", n))
                    total += n
            if flows:
                terms.append((sum(flows.values()), "eq", total))
        return terms

    def exclude_exact_block_assignment(
        self,
        val_reader: Any,
        block_idx: int,
    ) -> None:
        """当某一具体子块触发了带可变设施/窄走廊/L1+违约时，精确排除该子块的完整相关赋值组合（零假割）。"""
        self.exclude_conjunction(self._exact_block_assignment_terms(val_reader, block_idx))

    def decode_with_slots(
        self, val_reader: Any
    ) -> tuple[
        dict[str, Any],
        list[dict[str, Any]],
        list[dict[str, Any]],
        list[int],
    ]:
        """从 CP-SAT 解还原具象化 parent_q、激活子块契约 blocks（附块级墙口配额）、严格 DAG 流与激活槽位列表。"""
        V = val_reader.value
        active_slots = [
            i for i in range(self.K) if int(V(self.active[i])) == 1
        ]
        m_act = len(active_slots)
        resolved_parent = normalize_contract(self.raw_parent)
        child_frames: list[list[int]] = []
        for i in range(m_act):
            x, y, u, v = (V(z) for z in self.rects[i])
            child_frames.append([self.ox + x, self.oy + y, u - x, v - y])

        block_walls: list[list[dict[str, Any]]] = [[] for _ in range(m_act)]
        block_wall_quotas: list[dict[str, int] | None] = [None] * m_act
        block_boxes: list[list[dict[str, Any]]] = [[] for _ in range(m_act)]
        block_core: list[dict[str, Any] | None] = [None] * m_act

        emit_root_quota = (
            self.root_decide
            and self.fp.wall_policy != WallPolicy.FIXED_SPEC.value
        )

        if self.root_decide:
            gap_layout = WALL_GAP_LAYOUTS[V(self.gap_idx_var)]
            all_walls: list[dict[str, Any]] = []
            for side, starts in (
                ("左", gap_layout.left_starts),
                ("下", gap_layout.bottom_starts),
            ):
                for i in range(m_act):
                    bx, by, bw, bh = child_frames[i]
                    touches = (bx == 0) if side == "左" else (by + bh == self.h_root)
                    if not touches:
                        continue
                    lo_s, hi_s = (by, by + bh) if side == "左" else (bx, bx + bw)
                    owned_starts = [t for t in starts if lo_s <= t and t + 3 <= hi_s]
                    n_iron = V(self.root_wall_ores[i, side, "蓝铁矿"])
                    n_src = V(self.root_wall_ores[i, side, "源矿"])
                    ore_labels = ["蓝铁矿"] * n_iron + ["源矿"] * n_src
                    if len(ore_labels) != len(owned_starts):
                        raise ValueError("解码墙口数与区间不符")
                    for t, ore in zip(owned_starts, ore_labels):
                        wp = {"边": side, "起": int(t), "矿": ore}
                        block_walls[i].append(wp)
                        all_walls.append(wp)
            resolved_parent["墙口"] = sorted(
                all_walls, key=lambda r: (r["边"], r["起"])
            )
            if emit_root_quota:
                tot_w_iron = TOTAL_ORE_DEMAND["蓝铁矿"] - V(self.core_iron_var)
                tot_w_src = TOTAL_ORE_DEMAND["源矿"] - V(self.core_src_var)
                resolved_parent["墙口配额"] = {
                    "蓝铁矿": int(tot_w_iron),
                    "源矿": int(tot_w_src),
                }
                resolved_parent["边界规则"]["墙口配额"] = dict(
                    resolved_parent["墙口配额"]
                )
                for i in range(m_act):
                    if block_walls[i]:
                        block_wall_quotas[i] = {
                            "蓝铁矿": int(V(self.block_wall_ore_vars[i]["蓝铁矿"])),
                            "源矿": int(V(self.block_wall_ore_vars[i]["源矿"])),
                        }

            all_boxes: list[dict[str, Any]] = []
            for on_var, r_map, owners in self.bat_box_slots:
                if V(on_var):
                    lanes_b = [
                        ("高容谷地电池", r)
                        for r in sorted(r_map)
                        for _ in range(V(r_map[r]))
                    ]
                    box_obj = {"品": "高容谷地电池", "带": lanes_b}
                    owner_i = next(idx for idx in range(m_act) if V(owners[idx]))
                    block_boxes[owner_i].append(box_obj)
                    all_boxes.append(box_obj)
            for on_var, r_map, owners in self.cap_box_slots:
                if V(on_var):
                    lanes_c = [
                        ("精选荞愈胶囊", r)
                        for r in sorted(r_map, reverse=True)
                        for _ in range(V(r_map[r]))
                    ]
                    box_obj = {"品": "精选荞愈胶囊", "带": lanes_c}
                    owner_i = next(idx for idx in range(m_act) if V(owners[idx]))
                    block_boxes[owner_i].append(box_obj)
                    all_boxes.append(box_obj)
            resolved_parent["成品箱"] = all_boxes

            c_ores = []
            if V(self.core_src_var) > 0:
                c_ores.append({"矿": "源矿", "数": V(self.core_src_var)})
            if V(self.core_iron_var) > 0:
                c_ores.append({"矿": "蓝铁矿", "数": V(self.core_iron_var)})
            c_sinks = []
            for r in sorted(self.core_bat_vars):
                cnt = V(self.core_bat_vars[r])
                if cnt > 0:
                    c_sinks.append({"货": "高容谷地电池", "速": r, "数": cnt})
            for r in sorted(self.core_cap_vars, reverse=True):
                cnt = V(self.core_cap_vars[r])
                if cnt > 0:
                    c_sinks.append({"货": "精选荞愈胶囊", "速": r, "数": cnt})
            core_obj = {
                "左上": [V(self.cx_var), V(self.cy_var)],
                "取货轴": "上下" if V(self.axis_ud_var) else "左右",
                "出矿": c_ores,
                "收货": c_sinks,
            }
            resolved_parent["核心"] = core_obj
            core_i = next(idx for idx in range(m_act) if V(self.core_owners[idx]))
            block_core[core_i] = core_obj

            er = [V(self.rx_var), V(self.ry_var), V(self.rw_var), V(self.rh_var)]
            resolved_parent["空地"] = [er]
        else:
            for w_idx, wp in enumerate(self.raw_parent.get("墙口", [])):
                owner_i = next(
                    idx for idx in range(m_act) if V(self.fixed_wall_owners[w_idx][idx])
                )
                block_walls[owner_i].append(dict(wp))
            if self.parent_wall_quota is not None:
                updated_parent_walls: list[dict[str, Any]] = []
                for i in range(m_act):
                    if block_walls[i]:
                        n_ir = int(V(self.block_wall_ore_vars[i]["蓝铁矿"]))
                        n_sr = int(V(self.block_wall_ore_vars[i]["源矿"]))
                        block_wall_quotas[i] = {"蓝铁矿": n_ir, "源矿": n_sr}
                        seq_i: list[str | None] = (
                            ["蓝铁矿"] * n_ir
                            + ["源矿"] * n_sr
                            + [None] * max(0, len(block_walls[i]) - n_ir - n_sr)
                        )
                        block_walls[i].sort(key=lambda r: (r["边"], r["起"]))
                        for wp_i, ore_lbl in zip(block_walls[i], seq_i):
                            wp_i["矿"] = ore_lbl
                            updated_parent_walls.append(dict(wp_i))
                if updated_parent_walls:
                    resolved_parent["墙口"] = sorted(
                        updated_parent_walls, key=lambda r: (r["边"], r["起"])
                    )
            for b_idx, box in enumerate(self.raw_parent.get("成品箱", [])):
                owner_i = next(
                    idx for idx in range(m_act) if V(self.fixed_box_owners[b_idx][idx])
                )
                block_boxes[owner_i].append(dict(box))
            if self.raw_parent.get("核心") is not None:
                core_i = next(
                    idx for idx in range(m_act) if V(self.core_owners[idx])
                )
                if self.mobility.core:
                    resolved_parent["核心"] = dict(
                        self.raw_parent["核心"], 左上=[V(self.cx_var), V(self.cy_var)],
                        取货轴="上下" if V(self.axis_ud_var) else "左右",
                    )
                block_core[core_i] = dict(resolved_parent["核心"])
            if self.mobility.reserve_size:
                resolved_parent["空地"] = [
                    [V(self.rx_var), V(self.ry_var), self.rw_var, self.rh_var]
                ]

        block_reserves = [
            clip_empty_rect(resolved_parent.get("空地", []), child_frames[i])
            for i in range(m_act)
        ]
        blocked_cells_per_block: list[set[tuple[int, int]]] = []
        fixed_poles_all = resolved_parent["供电"].get("fixed_poles", [])
        for i in range(m_act):
            bcells: set[tuple[int, int]] = set()
            for wp in block_walls[i]:
                wx, wy, ww, wh = wall_port_rect(wp, (self.w_root, self.h_root))
                for gx in range(wx, wx + ww):
                    for gy in range(wy, wy + wh):
                        bcells.add((gx, gy))
            for rx, ry, rw, rh in block_reserves[i]:
                for gx in range(rx, rx + rw):
                    for gy in range(ry, ry + rh):
                        bcells.add((gx, gy))
            for px, py in fixed_poles_all:
                for gx in range(px, px + 2):
                    for gy in range(py, py + 2):
                        bcells.add((gx, gy))
            blocked_cells_per_block.append(bcells)

        block_pins: list[list[dict[str, Any]]] = [[] for _ in range(m_act)]
        flows_out: list[dict[str, Any]] = []

        for g_idx, grp in enumerate(self.outer_groups):
            sd = grp["side"]
            io = grp["io"]
            it = grp["item"]
            rt = grp["rate"]
            p_lo, p_hi = grp["lo"], grp["hi"]
            pins_pool = list(grp["pins"])
            cursor = 0
            for i in range(m_act):
                n_take = V(self.outer_flows[i, g_idx])
                if n_take <= 0:
                    continue
                bx, by, bw, bh = child_frames[i]
                b_lo, b_hi = (
                    (by, by + bh - 1) if sd in ("左", "右") else (bx, bx + bw - 1)
                )
                c_lo, c_hi = max(p_lo, b_lo), min(p_hi, b_hi)
                valid_coords = [
                    c
                    for c in range(c_lo, c_hi + 1)
                    if boundary_cell(child_frames[i], sd, c)
                    not in blocked_cells_per_block[i]
                ]
                if not valid_coords or len(valid_coords) < n_take:
                    seg_span = [c_lo, c_hi]
                else:
                    seg_span = [valid_coords[0], valid_coords[-1]]
                for _ in range(n_take):
                    orig_pin = pins_pool[cursor]
                    cursor += 1
                    fid = int(orig_pin["id"])
                    slot_val = orig_pin.get("格")
                    pin_rec = {
                        "id": fid,
                        "边": sd,
                        "向": io,
                        "货": it,
                        "速": rt,
                        "段": [int(slot_val), int(slot_val)]
                        if slot_val is not None
                        else seg_span,
                        "格": None if slot_val is None else int(slot_val),
                    }
                    block_pins[i].append(pin_rec)
                flows_out.append(
                    {
                        "src": None if io == "进" else i,
                        "dst": i if io == "进" else None,
                        "src_side": OPPOSITE_SIDE[sd] if io == "进" else sd,
                        "dst_side": sd if io == "进" else OPPOSITE_SIDE[sd],
                        "item": it,
                        "rate": rt,
                        "n": n_take,
                        "span": seg_span,
                    }
                )

        next_fid = (
            max((int(p["id"]) for p in resolved_parent.get("过界带", [])), default=-1)
            + 1
        )
        for i in range(m_act):
            for j in range(i + 1, m_act):
                adj_ij, adj_1, adj_2, adj_3 = self.pair_adj[i, j]
                if not V(adj_ij):
                    continue
                if V(adj_1):
                    d_ij, s_i, s_j = 1, "右", "左"
                elif V(adj_2):
                    d_ij, s_i, s_j = 2, "下", "上"
                else:
                    d_ij, s_i, s_j = 3, "左", "右"
                lo_v, hi_v = (V(z) for z in self.pair_spans[i, j, d_ij])
                c_lo, c_hi = int(lo_v), int(hi_v) - 1
                valid_coords = [
                    c
                    for c in range(c_lo, c_hi + 1)
                    if boundary_cell(child_frames[i], s_i, c)
                    not in blocked_cells_per_block[i]
                    and boundary_cell(child_frames[j], s_j, c)
                    not in blocked_cells_per_block[j]
                ]
                seg_span = (
                    [valid_coords[0], valid_coords[-1]]
                    if valid_coords
                    else [c_lo, c_hi]
                )

                for src, dst, s_src, s_dst in (
                    (i, j, s_i, s_j),
                    (j, i, s_j, s_i),
                ):
                    for tag in self.tags:
                        # 收支相等并不能替代实际走线。两块之间同种货可能走不同通道。
                        n_f = int(V(self.pair_flows[src, dst, tag]))
                        if n_f <= 0:
                            continue
                        fids = []
                        for _ in range(n_f):
                            fid = next_fid
                            next_fid += 1
                            fids.append(fid)
                            block_pins[src].append(
                                {
                                    "id": fid,
                                    "边": s_src,
                                    "向": "出",
                                    "货": tag[0],
                                    "速": tag[1],
                                    "段": list(seg_span),
                                    "格": None,
                                }
                            )
                            block_pins[dst].append(
                                {
                                    "id": fid,
                                    "边": s_dst,
                                    "向": "进",
                                    "货": tag[0],
                                    "速": tag[1],
                                    "段": list(seg_span),
                                    "格": None,
                                }
                            )
                        flows_out.append(
                            {
                                "ids": fids,
                                "src": src,
                                "dst": dst,
                                "src_side": s_src,
                                "dst_side": s_dst,
                                "item": tag[0],
                                "rate": tag[1],
                                "n": n_f,
                                "span": list(seg_span),
                            }
                        )

        blocks_out: list[dict[str, Any]] = []
        parent_forbid_poles = resolved_parent["供电"].get("forbidden_poles", [])

        for i in range(m_act):
            bx, by, bw, bh = child_frames[i]
            specs_i = {
                k: V(var)
                for k, var in sorted(self.counts[i].items())
                if V(var) > 0
            }
            sub_fixed_poles = [
                [int(px), int(py)]
                for px, py in fixed_poles_all
                if pole_covers_rect((px, py), child_frames[i])
            ]
            sub_forbid_poles = [
                [int(px), int(py)]
                for px, py in parent_forbid_poles
                if pole_covers_rect((px, py), child_frames[i])
            ]

            q_i: dict[str, Any] = {
                "根框": [self.w_root, self.h_root],
                "框": child_frames[i],
                "规格": specs_i,
                "成品箱": block_boxes[i],
                "墙口": sorted(block_walls[i], key=lambda r: (r["边"], r["起"])),
                "空地": block_reserves[i],
                "过界带": block_pins[i],
                "供电": {
                    "mode": self.power_mode,
                    "fixed_poles": sub_fixed_poles,
                    "forbidden_poles": sub_forbid_poles,
                },
                "边界规则": {
                    "direct_mode": self.direct_mode,
                    "allow_boundary_bridge": self.allow_boundary_bridge,
                    "allow_product_merge": self.fp.allow_product_merge,
                    "half_leaf_three_way": self.fp.half_leaf_three_way,
                    **local_boundary_bans(child_frames[i], resolved_parent["边界规则"]),
                },
            }
            if block_wall_quotas[i] is not None:
                q_i["墙口配额"] = dict(block_wall_quotas[i])
            if block_core[i] is not None:
                q_i["核心"] = block_core[i]
            blocks_out.append(normalize_contract(q_i))

        return resolved_parent, blocks_out, flows_out, active_slots

    def decode(
        self, val_reader: Any
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        """兼容解码接口：返回 `(resolved_parent, blocks, flows)`。"""
        resolved_parent, blocks_out, flows_out, _ = self.decode_with_slots(val_reader)
        return resolved_parent, blocks_out, flows_out

    def _build_plan_from_decoded(
        self,
        resolved_parent: dict[str, Any],
        blocks: list[dict[str, Any]],
        flows: list[dict[str, Any]],
        *,
        start_t: float,
        lazy_rounds: int,
        installed_cuts: int,
        objective_val: float,
    ) -> PartitionPlan:
        er_out = (
            resolved_parent["空地"][0]
            if (resolved_parent.get("空地") and len(resolved_parent["空地"][0]) == 4)
            else None
        )
        sc = empty_rect_score(er_out) if er_out is not None else (0, 0)
        cross_n = sum(
            int(f["n"])
            for f in flows
            if f["src"] is not None and f["dst"] is not None
        )
        return PartitionPlan(
            status="FEASIBLE",
            proven_infeasible=False,
            parent_q=resolved_parent,
            blocks=blocks,
            flows=flows,
            m=len(blocks),
            max_machines=self.cap,
            cross_belts=cross_n,
            tiling_kind=classify_tiling(
                resolved_parent["框"], [b["框"] for b in blocks]
            ),
            empty_rect=er_out,
            score=sc,
            elapsed_s=monotonic() - start_t,
            lazy_rounds=lazy_rounds,
            stats={
                "objective": objective_val,
                "k_max": self.K,
                "optional_slots": self.optional_slots,
                "is_to_leaf": self.is_to_leaf,
                "installed_cuts": installed_cuts,
                "boxes_count": len(resolved_parent.get("成品箱", [])),
            },
        )

    @obs.observe_partition
    def solve(
        self,
        *,
        cut_library: Any | None = None,
        avoid_plans: Sequence[dict[str, Any]] = (),
        budget_s: float = 5.0,
        est_verify_s: float | None = None,
        seed: int = 317,
        workers: int = 2,
        max_lazy_rounds: int | None = None,
        work_limit: float | None = None,
    ) -> PartitionPlan:
        """执行自由长方形切分 + 0ms 回调内实时验割 + 25ms 几何平均停滞看门狗。"""
        # 轨迹、上层返回值和下层预算都从同一次建模开始计时。
        start = self.t_build_start
        self.work = Work(work_limit)
        deadline = start + max(0.0, float(budget_s))
        cal_verify_s: float | None = (
            float(est_verify_s)
            if (est_verify_s is not None and float(est_verify_s) > 0.0)
            else None
        )

        if self.pruned_by_bound:
            return PartitionPlan(
                status="INFEASIBLE",
                proven_infeasible=False,
                parent_q=self.raw_parent,
                m=self.K,
                max_machines=self.cap,
                elapsed_s=monotonic() - start,
                stats={"pruned_by_bound": True},
            )

        if self.build_interrupted or monotonic() >= deadline:
            self.curve.stop = "budget_exhausted"
            return PartitionPlan(status="UNKNOWN", parent_q=self.raw_parent,
                                 m=self.K, max_machines=self.cap, elapsed_s=monotonic()-start)

        self.retry_avoids.clear()
        for prev in avoid_plans:
            blocks = prev.get("blocks", ())
            if not (2 <= len(blocks) <= self.K):
                continue
            if not self.optional_slots and len(blocks) != self.K:
                continue
            key = tuple(tuple(b["框"]) for b in blocks)
            identity = obs.assignment_id(blocks)
            self.retry_avoids.setdefault(key, set()).add(identity)
            self.curve.applied_avoids.append(identity)

        # 零膨胀静态预装：仅预装未被 14 条线性不等式覆盖的纯 L1 小核/单轴几何割、周期外墙割与进程级真命中热活跃割；
        # 其余走 O(1) 分桶惰性回调并在命中时自动平移不变编译入模与晋升热活跃集。
        caller_gave_est_verify = cal_verify_s is not None
        installed_cut_keys: set[str] = set()
        if cut_library is not None and hasattr(cut_library, "active_variants"):
            with _WARM_CACHE_LOCK:
                warm_digests = set(_WARM_ACTIVE_CUT_DIGESTS)
                warm_ids = set(_WARM_ACTIVE_CUT_IDS)
            if hasattr(cut_library, "preinstall_candidates"):
                cands_iter = cut_library.preinstall_candidates(
                    root_decide=self.root_decide, warm_ids=warm_ids
                )
                for _cid_v, var in cands_iter:
                    if not self._rule_reachable_on_parent(var):
                        continue
                    v_key = canonical_digest(var)
                    if v_key in installed_cut_keys:
                        continue
                    if self.install_cut_variant(var):
                        installed_cut_keys.add(v_key)
            else:
                for cid_v, var in cut_library.active_variants():
                    v_fix = var.get("fixture") or {}
                    is_pure_l1 = (
                        var.get("kind") == "L1"
                        and not v_fix.get("walls")
                        and v_fix.get("core") is None
                        and not v_fix.get("reserves")
                        and (
                            var.get("w") is None
                            or var.get("h") is None
                            or sum(int(x) for x in (var.get("shapes") or (0, 0, 0))) <= C_LEAF_MAX
                        )
                    )
                    is_per_sub = (not self.root_decide) and bool(var.get("periodic_wall_axes"))
                    is_warm_id = bool(cid_v) and (str(cid_v) in warm_ids)
                    if not (is_pure_l1 or is_per_sub or is_warm_id or (warm_digests and not cid_v)):
                        continue
                    if not is_warm_id and _cuts_mod.is_rule_covered_by_static_arith(var):
                        continue
                    if not self._rule_reachable_on_parent(var):
                        continue
                    v_key = canonical_digest(var)
                    if v_key in installed_cut_keys:
                        continue
                    if self.install_cut_variant(var):
                        installed_cut_keys.add(v_key)

        self.curve.preinstalled = len(installed_cut_keys)
        self.curve.after_preload = self.curve.relative()
        initial = None
        if not self.proof_mode:
            rem0 = max(0.0, deadline - monotonic())
            initial = self._populate_warm_hints(
                seed, rem0, workers=workers, est_verify_s=cal_verify_s, cut_library=cut_library
            )
        self.curve.after_warm = self.curve.relative()
        t_base_build = max(_WATCHDOG_POLL_S, monotonic() - self.t_build_start)

        lazy_rounds = 0
        last_status = "UNKNOWN"
        clean_for_proof = (
            self.proof_mode
            and not avoid_plans
            and self.cap >= self.total_machines
            and not self.optimize_empty_rect
        )

        best_valid_decoded: tuple[
            dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]
        ] | None = None
        best_valid_obj: float | None = None
        best_primary_sig: tuple[int, ...] | None = None
        best_tier_sig: tuple[int, ...] | None = None
        tier_anchor_t: float | None = None
        tier_el_s: float | None = None
        floor_calibrated = False
        last_improve_t: float | None = None
        best_valid_sol_values: list[int] | None = None
        if initial is not None:
            self.curve.solution_source = "fixed"
            best_valid_decoded = initial.decoded
            best_valid_sol_values = initial.values
            best_valid_obj = initial.objective
            last_improve_t = initial.found_at
            if not self.optimize_empty_rect:
                best_tier_sig = (initial.deficit,)
                best_primary_sig = (initial.deficit, initial.starve)
                floor_calibrated = initial.deficit == 0
                tier_anchor_t = initial.found_at

        while True:
            self.curve.round = lazy_rounds
            if not self.work.remaining:
                self.curve.stop = "work_limit"
                break
            if max_lazy_rounds is not None and lazy_rounds >= int(max_lazy_rounds):
                self.curve.stop = "lazy_limit"
                last_status = "UNKNOWN"
                break
            now = monotonic()
            rem = deadline - now
            if rem <= 0.0:
                last_status = "UNKNOWN"
                break
            # CP-SAT 只接收总截止时间。把当前停滞窗口写成硬时限会截断本轮的新改善。
            solver = cp.CpSolver()
            solver.parameters.num_workers = max(1, int(workers))
            if not self.proof_mode:
                solver.parameters.cp_model_probing_level = 0
            solver.parameters.random_seed = int(seed + lazy_rounds)
            solver.parameters.max_time_in_seconds = rem

            if self.proof_mode:
                solver.parameters.stop_after_first_solution = True
                code = self.work.solve("proof", solver, self.model)
                st_name = solver.status_name(code)
                last_status = st_name
                self.curve.last_status = st_name
                if st_name == "MODEL_INVALID":
                    raise ValueError(solver.response_stats())
                if st_name not in OK_STATUS:
                    break
                self.curve.raw()
                resolved_parent, blocks, flows, active_slots = (
                    self.decode_with_slots(solver)
                )
                violation = self._partition_violations(
                    solver, resolved_parent, blocks, active_slots, cut_library
                )
                if violation is None:
                    self.curve.accepted(
                        True,
                        sum(
                            int(f["n"])
                            for f in flows
                            if f["src"] is not None and f["dst"] is not None
                        ),
                        0,
                        0,
                        0.0,
                    )
                    return self._build_plan_from_decoded(
                        resolved_parent,
                        blocks,
                        flows,
                        start_t=start,
                        lazy_rounds=lazy_rounds,
                        installed_cuts=len(installed_cut_keys),
                        objective_val=0.0,
                    )
            else:
                cb = _StagnationWatchdogCallback(
                    self,
                    cut_library,
                    self.t_build_start,
                    cal_verify_s,
                    deadline,
                    t_base_build=t_base_build,
                    t_round_start=now,
                    caller_gave_est_verify=caller_gave_est_verify,
                    lazy_round_idx=lazy_rounds,
                    prior_floor_calibrated=floor_calibrated,
                    workers=workers,
                    maximize_obj=self.optimize_empty_rect,
                    prior_best_obj=best_valid_obj,
                    prior_best_primary_sig=best_primary_sig,
                    prior_best_tier_sig=best_tier_sig,
                    prior_tier_anchor_t=tier_anchor_t,
                    prior_tier_el_s=tier_el_s,
                    prior_last_improve_t=last_improve_t,
                    prior_best_decoded=best_valid_decoded,
                )
                code = cb.run(solver)
                if code is None:
                    break
                floor_calibrated = cb.floor_calibrated
                if not caller_gave_est_verify and cb.est_verify_s is not None:
                    cal_verify_s = cb.est_verify_s
                st_name = solver.status_name(code)
                last_status = st_name
                self.curve.last_status = st_name
                if st_name == "MODEL_INVALID":
                    raise ValueError(solver.response_stats())

                if cb.best_valid_decoded is not None:
                    best_valid_decoded = cb.best_valid_decoded
                    best_valid_obj = cb.best_obj
                    best_primary_sig = cb.best_primary_sig
                    best_tier_sig = cb.best_tier_sig
                    tier_anchor_t = cb.tier_anchor_t
                    tier_el_s = cb.tier_el_s
                    last_improve_t = cb.last_improve_t
                if cb.best_valid_sol_values is not None:
                    best_valid_sol_values = cb.best_valid_sol_values

                if cb.violation_payload is None:
                    if not self.curve.stop and st_name in ("UNKNOWN", "FEASIBLE"):
                        self.curve.stop = (
                            "work_limit" if work_limit is not None and monotonic() < deadline
                            else "budget_exhausted"
                        )
                    if best_valid_decoded is not None:
                        rp, blks, flws = best_valid_decoded
                        return self._build_plan_from_decoded(
                            rp,
                            blks,
                            flws,
                            start_t=start,
                            lazy_rounds=lazy_rounds,
                            installed_cuts=len(installed_cut_keys),
                            objective_val=float(best_valid_obj or 0.0),
                        )
                    break
                violation = cb.violation_payload

            # 注入本轮回调捕获的违约宽割并继续恢复搜索
            self.curve.rejected(violation)
            lazy_rounds += 1
            for _, bad_qb in violation["bare_bad"]:
                self.install_bare_envelope_cut(bad_qb)
            for _, bad_aq, rsn_a in violation["arith_bad"]:
                self.install_lazy_arith_cut(bad_aq, rsn_a)
            for terms in violation["excl_terms_list"]:
                self.exclude_conjunction(terms)

            for hit_slot, v_rule, _hit_qb in violation["cut_hits"]:
                to_install = [v_rule]
                cid_hit = v_rule.get("id")
                for sym_v in _cuts_mod.symmetric_variants(v_rule):
                    sym_cand = dict(sym_v, id=cid_hit) if cid_hit else sym_v
                    if sym_cand != v_rule:
                        to_install.append(sym_cand)

                installed_primary = False
                for idx_v, cand_rule in enumerate(to_install):
                    v_key = canonical_digest(cand_rule)
                    with _WARM_CACHE_LOCK:
                        _WARM_ACTIVE_CUT_DIGESTS.add(v_key)
                        if cid_hit:
                            _WARM_ACTIVE_CUT_IDS.add(str(cid_hit))
                    if v_key not in installed_cut_keys:
                        ok_one = self.install_cut_variant(cand_rule)
                        if ok_one:
                            installed_cut_keys.add(v_key)
                            if idx_v == 0:
                                installed_primary = True
                    elif idx_v == 0:
                        installed_primary = True
                if not installed_primary:
                    hs_map = violation.get("hit_slot_terms") or {}
                    if hit_slot in hs_map:
                        self.exclude_conjunction(hs_map[hit_slot])
                    else:
                        self.exclude_exact_block_assignment(solver, hit_slot)

            self.model.clear_hints()
            if best_valid_sol_values is not None:
                for idx, value in enumerate(best_valid_sol_values):
                    self.model.add_hint(self.model.get_int_var_from_proto_index(idx), value)

        if best_valid_decoded is not None:
            rp, blks, flws = best_valid_decoded
            return self._build_plan_from_decoded(
                rp,
                blks,
                flws,
                start_t=start,
                lazy_rounds=lazy_rounds,
                installed_cuts=len(installed_cut_keys),
                objective_val=float(best_valid_obj or 0.0),
            )

        is_infeas = last_status == "INFEASIBLE"
        return PartitionPlan(
            status="INFEASIBLE" if is_infeas else "UNKNOWN",
            proven_infeasible=bool(is_infeas and clean_for_proof),
            parent_q=self.raw_parent,
            m=self.K,
            max_machines=self.cap,
            elapsed_s=monotonic() - start,
            lazy_rounds=lazy_rounds,
            stats={"installed_cuts": len(installed_cut_keys)},
        )


def propose_partition(
    parent_q: dict[str, Any],
    *,
    mobility: Mobility = FIXED,
    m: int = DEFAULT_MAX_SLOTS,
    optional_slots: bool | None = None,
    max_machines: int | None = None,
    is_to_leaf: bool | None = None,
    cut_library: Any | None = None,
    avoid_plans: Sequence[dict[str, Any]] = (),
    facility_policy: FacilityPolicy | None = None,
    power_policy: PowerPolicy | str | None = None,
    interface_policy: InterfacePolicy | str | None = None,
    root_decide_facilities: bool | None = None,
    target_empty_rect: Sequence[int] | None = None,
    optimize_empty_rect: bool = False,
    best_lower_bound: tuple[int, int] = (0, 0),
    budget_s: float = 5.0,
    work_limit: float | None = None,
    est_verify_s: float | None = None,
    seed: int = 317,
    workers: int = 2,
) -> PartitionPlan:
    """统一零魔数自由长方形切分顶层入口（默认 K_max=8 内生可选槽位）。"""
    if int(m) == 1:
        norm_p = normalize_contract(parent_q, facility_policy=facility_policy)
        validate_subblock_contract(norm_p)
        er = (
            norm_p["空地"][0]
            if (norm_p.get("空地") and len(norm_p["空地"][0]) == 4)
            else None
        )
        return PartitionPlan(
            status="FEASIBLE",
            proven_infeasible=False,
            parent_q=norm_p,
            blocks=[norm_p],
            flows=[],
            m=1,
            max_machines=sum(norm_p["规格"].values()),
            cross_belts=0,
            tiling_kind="单块",
            empty_rect=er,
            score=empty_rect_score(er) if er is not None else (0, 0),
            elapsed_s=0.0,
            lazy_rounds=0,
        )

    partitioner = FreeRectPartitioner(
        parent_q,
        build_budget_s=budget_s,
        mobility=mobility,
        m=m,
        optional_slots=optional_slots,
        max_machines=max_machines,
        is_to_leaf=is_to_leaf,
        facility_policy=facility_policy,
        power_policy=power_policy,
        interface_policy=interface_policy,
        root_decide_facilities=root_decide_facilities,
        target_empty_rect=target_empty_rect,
        optimize_empty_rect=optimize_empty_rect,
        best_lower_bound=best_lower_bound,
    )
    return partitioner.solve(
        cut_library=cut_library,
        work_limit=work_limit,
        avoid_plans=avoid_plans,
        budget_s=budget_s,
        est_verify_s=est_verify_s,
        seed=seed,
        workers=workers,
    )
