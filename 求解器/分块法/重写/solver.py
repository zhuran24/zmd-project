"""统一零魔数同构递归 LBBD 主驱动与 CLI（Exact L1+ 门禁 + E3 竞速叶层 + K_max=8 内生可选槽位 + 两层无参数 Luby 调度 + 动态验收四步墓碑抢救闭环）。"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Sequence
import copy
from dataclasses import dataclass, field, replace as dc_replace
import inspect
import json
from math import ceil
import multiprocessing
from multiprocessing.connection import Connection, wait as wait_connections
import os
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import monotonic, time
from typing import Any, Callable

from .accept import (
    AcceptanceReport,
    can_prune_by_bound,
    certify_full_factory,
    is_strictly_better_score,
    rect_score,
    run_simulator_check,
    safe_tmpdir,
)
from .bare_table import (
    check_arith_l1_plus_infeasible,
    solve_l1_plus_cpsat,
)
from .cuts import (
    CutLibrary,
    append_jsonl_durable,
    atomic_write_bytes,
    atomic_write_json,
    canonical_digest,
    load_jsonl_resilient,
)
from .parallel import (
    GlobalBestSync,
    HardwareProfile,
    RootWorkUnit,
    WitnessHub,
    WorkLeaseBook,
    _install_worker_lifecycle_guards,
    _terminate_process_group,
    is_atomic_leaf,
    is_multiprocess_safe_callable,
    plan_root_work_units,
)
from .seam import (
    SeamJoinResult,
    _FallbackWitness,
    extract_internal_links,
    luby_multiplier,
    merge_witnesses_to_parent,
    resolve_poles_min_cover_cpsat,
    solve_and_join_children,
)
from .spec import (
    C_LEAF_MAX,
    F_MIN_HONEST,
    FacilityPolicy,
    InterfacePolicy,
    PowerPolicy,
    StoragePolicy,
    UNIT_SIZES,
    WallPolicy,
    compute_true_net_free,
    make_problem,
    normalize_contract,
    rects_overlap,
    validate_subblock_contract,
)
from .upper import merge_adjacent_pair, propose_partition


_N_ZERO_SURV_MACHINES = 6
_DEFAULT_MAX_SLOTS = 8
_FULL_ROOT_SPAN = 70
_FULL_219_WALL_PORTS = 46
_FULL_219_MACHINES = 219


def _empty_rect_score_any(er: Sequence[int]) -> tuple[int, int]:
    vals = [int(v) for v in er]
    if len(vals) == 2:
        w_e, h_e = vals
        return (w_e * h_e, min(w_e, h_e))
    if len(vals) == 4:
        return rect_score(vals)
    raise ValueError(f"空矩形参数须为 2 元组 [W,H] 或 4 元组 [X,Y,W,H]，收到: {vals}")


def _parse_empty_rect_spec(raw: str) -> list[int]:
    vals = [int(x.strip()) for x in raw.split(",") if x.strip()]
    if len(vals) not in (2, 4):
        raise ValueError(
            f"--empty-rect 须包含 2 个整数 W,H（自由选址）或 4 个整数 X,Y,W,H（固定位置），收到: {raw!r}"
        )
    return vals


@dataclass
class SolverConfig:
    """零魔数统一 LBBD 主循环配置（无拍脑袋台阶、比例或硬上限）。"""

    power_policy: PowerPolicy = PowerPolicy.SHARED_RELAXED_CUT
    interface_policy: InterfacePolicy = InterfacePolicy.PARALLEL_POOL_JOIN
    facility_policy: FacilityPolicy = field(default_factory=FacilityPolicy)
    direct_mode: str = "both"
    allow_boundary_bridge: bool = True
    workers: int = 2
    total_workers: int | None = None
    mem_gib: float | None = None
    portfolio_lanes: int | None = None
    subblock_pool_workers: int | None = None
    threads_per_leaf: int | None = None
    shard_id: int = 0
    num_shards: int = 1
    shared_hub_dir: Path | None = None
    seed: int = 317
    max_witnesses: int = 1
    max_conflict_rounds: int | None = None
    max_plans_per_stage: int | None = None
    max_recursion_depth: int | None = None
    root_decide_facilities: bool | None = None
    optimize_empty_rect: bool = False
    stop_on_first_certified: bool = False
    verify_full_dynamic: bool = True
    run_dir: Path | None = None
    resume: bool = False
    out_dir: Path | None = None
    log_progress: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.power_policy, PowerPolicy):
            self.power_policy = PowerPolicy(self.power_policy)
        if not isinstance(self.interface_policy, InterfacePolicy):
            self.interface_policy = InterfacePolicy(self.interface_policy)
        if self.total_workers is not None:
            self.total_workers = max(1, int(self.total_workers))
            self.workers = self.total_workers
        else:
            self.workers = max(1, int(self.workers))
        if self.mem_gib is not None:
            self.mem_gib = float(self.mem_gib)
        self.num_shards = int(self.num_shards)
        self.shard_id = int(self.shard_id)
        if self.num_shards < 1:
            raise ValueError(f"num_shards 必须 >= 1，收到 {self.num_shards}")
        if self.shard_id < 0:
            raise ValueError(f"shard_id 必须 >= 0，收到 {self.shard_id}")
        if self.num_shards > 1 and self.shard_id >= self.num_shards:
            raise ValueError(
                f"静态分片模式下 shard_id 必须满足 0 <= shard_id < {self.num_shards}，收到 {self.shard_id}"
            )
        self.max_witnesses = max(1, int(self.max_witnesses))
        if self.max_conflict_rounds is not None:
            self.max_conflict_rounds = max(1, int(self.max_conflict_rounds))
        if self.max_plans_per_stage is not None:
            self.max_plans_per_stage = max(1, int(self.max_plans_per_stage))
        if self.max_recursion_depth is not None:
            self.max_recursion_depth = max(0, int(self.max_recursion_depth))
        if self.shared_hub_dir is not None:
            self.shared_hub_dir = Path(self.shared_hub_dir)
        if self.run_dir is not None:
            self.run_dir = Path(self.run_dir)
        if self.out_dir is not None:
            self.out_dir = Path(self.out_dir)
        if self.run_dir is None and self.out_dir is not None:
            self.run_dir = self.out_dir
        elif self.out_dir is None and self.run_dir is not None:
            self.out_dir = self.run_dir

    def build_hardware_profile(
        self,
        *,
        target_m: int = _DEFAULT_MAX_SLOTS,
        enable_portfolio: bool = True,
    ) -> HardwareProfile:
        eff_cores = self.total_workers if self.total_workers is not None else self.workers
        return HardwareProfile.detect(
            total_workers=eff_cores,
            mem_gib=self.mem_gib,
            portfolio_lanes=self.portfolio_lanes if enable_portfolio else 1,
            subblock_pool_workers=self.subblock_pool_workers,
            threads_per_leaf=self.threads_per_leaf,
            target_m=target_m,
            enable_portfolio=enable_portfolio,
        )


@dataclass
class SolveResult:
    """顶层求解结构化结果。"""

    status: str  # "FEASIBLE" | "INFEASIBLE" | "UNKNOWN" | "CERTIFICATION_FAILED"
    proven_infeasible: bool = False
    witness: Any | None = None
    manifest: dict[str, Any] | None = None
    resolved_q: dict[str, Any] | None = None
    report: AcceptanceReport | None = None
    certified: bool = False
    best_score: tuple[int, int] = (0, 0)
    verified_empty_rect: list[int] | None = None
    cuts_recorded: int = 0
    elapsed_s: float = 0.0
    history: list[dict[str, Any]] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)


class RunCheckpoint:
    """抢占式运行检查点管理器：管理 run_dir 下的 state.json、progress.jsonl 与 best/ 原子提交。"""

    def __init__(self, run_dir: Path | str, *, resume: bool = False) -> None:
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.resume = bool(resume)
        self.cuts_path = self.run_dir / "cuts.jsonl"
        self.progress_path = self.run_dir / "progress.jsonl"
        self.state_path = self.run_dir / "state.json"
        self.best_dir = self.run_dir / "best"

        self.state: dict[str, Any] = self._default_state()
        if self.resume:
            progress_rows = load_jsonl_resilient(self.progress_path, repair_torn_tail=True)
            loaded_state = self._try_read_json(self.state_path)
            if isinstance(loaded_state, dict) and loaded_state.get("version") == 1:
                self.state.update(loaded_state)
            else:
                self._rebuild_state_from_logs(progress_rows)
        else:
            if self.progress_path.exists():
                atomic_write_bytes(self.progress_path, b"")
            self.save_state()

    @staticmethod
    def _default_state() -> dict[str, Any]:
        return {
            "version": 1,
            "incumbent_L": [0, 0],
            "incumbent_certified": False,
            "best_empty_rect": None,
            "best_width_44": None,
            "completed_widths": {},
            "completed_candidates": {},
            "completed_contracts": {},
            "total_cuts": 0,
            "updated_at": round(time(), 3),
        }

    @staticmethod
    def _try_read_json(path: Path) -> Any | None:
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None

    def _rebuild_state_from_logs(self, progress_rows: list[dict[str, Any]]) -> None:
        meta = self._try_read_json(self.best_dir / "meta.json")
        if isinstance(meta, dict):
            if (
                meta.get("certified") is True
                and isinstance(meta.get("score"), list)
                and len(meta["score"]) == 2
            ):
                self.state["incumbent_L"] = [int(meta["score"][0]), int(meta["score"][1])]
                self.state["incumbent_certified"] = True
                self.state["best_empty_rect"] = meta.get("verified_empty_rect")
            if meta.get("width_44") is not None:
                self.state["best_width_44"] = int(meta["width_44"])

        for row in progress_rows:
            phase = row.get("phase")
            if phase == "scan_44_width" and row.get("width") is not None:
                w_str = str(int(row["width"]))
                w_entry: dict[str, Any] = {
                    "status": row.get("status", "UNKNOWN"),
                    "proven_infeasible": bool(row.get("proven_infeasible", False)),
                    "certified": bool(row.get("certified", False)),
                    "budget_s": float(row.get("budget_s", 0.0)),
                    "elapsed_s": float(row.get("elapsed_s", 0.0)),
                }
                if row.get("seed") is not None:
                    w_entry["seed"] = int(row["seed"])
                self.state["completed_widths"][w_str] = w_entry
                if row.get("status") == "FEASIBLE":
                    w_int = int(row["width"])
                    cur_best = self.state["best_width_44"]
                    if cur_best is None or w_int < int(cur_best):
                        self.state["best_width_44"] = w_int
            elif phase == "optimize_219_candidate" and row.get("rect_key"):
                r_key = str(row["rect_key"])
                c_entry: dict[str, Any] = {
                    "rect": row.get("rect"),
                    "status": row.get("status", "UNKNOWN"),
                    "proven_infeasible": bool(row.get("proven_infeasible", False)),
                    "certified": bool(row.get("certified", False)),
                    "score": list(row.get("score", [0, 0])),
                    "budget_s": float(row.get("budget_s", 0.0)),
                }
                if row.get("seed") is not None:
                    c_entry["seed"] = int(row["seed"])
                self.state["completed_candidates"][r_key] = c_entry
                sc = tuple(int(x) for x in row.get("score", [0, 0]))
                cur_L = tuple(int(x) for x in self.state["incumbent_L"])
                if row.get("status") == "FEASIBLE" and row.get("certified") is True and sc > cur_L:
                    self.state["incumbent_L"] = [sc[0], sc[1]]
                    self.state["incumbent_certified"] = True
                    self.state["best_empty_rect"] = row.get("rect")
        self.save_state()

    def save_state(self) -> None:
        self.state["updated_at"] = round(time(), 3)
        atomic_write_json(self.state_path, self.state)

    def append_progress(self, event: dict[str, Any]) -> None:
        payload = dict(event, ts=round(time(), 3))
        append_jsonl_durable(self.progress_path, payload)

    def save_best_bundle(
        self,
        res: SolveResult,
        *,
        tag: str,
        width_44: int | None = None,
    ) -> None:
        """原子更新 run_dir/best/（逐文件隐藏临时文件 + fsync + os.replace，最后提交 meta.json）。"""
        if res.manifest is None or res.resolved_q is None:
            return
        self.best_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.best_dir / "清单.json", res.manifest)
        atomic_write_json(self.best_dir / "契约.json", res.resolved_q)

        rep_dict: dict[str, Any] = {}
        if res.report is not None:
            rep_dict = {
                "passed": res.report.passed,
                "static_zero_ok": res.report.static_zero_ok,
                "powered_ok": res.report.powered_ok,
                "empty_rect_ok": res.report.empty_rect_ok,
                "verified_empty_rect": res.report.verified_empty_rect,
                "max_empty_rect": res.report.max_empty_rect,
                "score": list(res.report.score),
                "joint_ok": res.report.joint_ok,
                "battery_ok": res.report.battery_ok,
                "capsule_ok": res.report.capsule_ok,
                "reasons": list(res.report.reasons),
                "culprit_units": list(res.report.culprit_units),
                "culprit_rects": list(res.report.culprit_rects),
            }
            atomic_write_json(self.best_dir / "认证报告.json", rep_dict)
            if res.report.drawing is not None:
                atomic_write_json(self.best_dir / "图面.json", res.report.drawing)

        meta = {
            "version": 1,
            "tag": tag,
            "status": res.status,
            "certified": bool(res.certified),
            "score": [int(res.best_score[0]), int(res.best_score[1])],
            "verified_empty_rect": res.verified_empty_rect,
            "width_44": width_44,
            "updated_at": round(time(), 3),
        }
        atomic_write_json(self.best_dir / "meta.json", meta)

    def load_best_result(self, *, total_cuts: int = 0) -> SolveResult | None:
        meta = self._try_read_json(self.best_dir / "meta.json")
        manifest = self._try_read_json(self.best_dir / "清单.json")
        resolved_q = self._try_read_json(self.best_dir / "契约.json")
        if (
            not isinstance(meta, dict)
            or not isinstance(manifest, dict)
            or not isinstance(resolved_q, dict)
        ):
            return None
        rep_raw = self._try_read_json(self.best_dir / "认证报告.json")
        drawing = self._try_read_json(self.best_dir / "图面.json")
        rep: AcceptanceReport | None = None
        if isinstance(rep_raw, dict):
            sc_raw = rep_raw.get("score") or [0, 0]
            rep = AcceptanceReport(
                passed=bool(rep_raw.get("passed", False)),
                static_zero_ok=bool(rep_raw.get("static_zero_ok", False)),
                powered_ok=bool(rep_raw.get("powered_ok", False)),
                empty_rect_ok=bool(rep_raw.get("empty_rect_ok", False)),
                verified_empty_rect=rep_raw.get("verified_empty_rect"),
                max_empty_rect=rep_raw.get("max_empty_rect"),
                score=(int(sc_raw[0]), int(sc_raw[1])),
                joint_ok=bool(rep_raw.get("joint_ok", False)),
                battery_ok=bool(rep_raw.get("battery_ok", False)),
                capsule_ok=bool(rep_raw.get("capsule_ok", False)),
                reasons=list(rep_raw.get("reasons") or []),
                drawing=drawing if isinstance(drawing, dict) else None,
                culprit_units=list(rep_raw.get("culprit_units") or []),
                culprit_rects=list(rep_raw.get("culprit_rects") or []),
            )
        poles = [
            (int(r["位置"][0]), int(r["位置"][1]))
            for r in (manifest.get("施工") or [])
            if (r["种类"][0] if isinstance(r.get("种类"), list) else r.get("种类")) == "供电桩"
        ]
        wit = _FallbackWitness(
            manifest=manifest,
            pins=[],
            poles=poles,
            new_poles=poles,
            occupied_cells=set(),
            exposed_ports=[],
            nets=[],
            bodies=[],
            engine="checkpoint_resume",
        )
        sc_meta = meta.get("score") or [0, 0]
        return SolveResult(
            status=str(meta.get("status", "FEASIBLE")),
            witness=wit,
            manifest=manifest,
            resolved_q=resolved_q,
            report=rep,
            certified=bool(meta.get("certified", False)),
            best_score=(int(sc_meta[0]), int(sc_meta[1])),
            verified_empty_rect=meta.get("verified_empty_rect"),
            cuts_recorded=0,
            elapsed_s=0.0,
            history=[{"event": "resumed_from_best_checkpoint", "tag": meta.get("tag")}],
            stats={"resumed_from_checkpoint": True, "total_cuts": total_cuts},
        )


@dataclass
class _NodeOutcome:
    status: str  # "FEASIBLE" | "INFEASIBLE" | "UNKNOWN"
    proven_infeasible: bool = False
    witness: Any | None = None
    resolved_q: dict[str, Any] | None = None
    report: AcceptanceReport | None = None
    leaf_bundle: list[tuple[dict[str, Any], Any]] = field(default_factory=list)


@dataclass
class _StubLeafResult:
    status: str
    witnesses: list[Any] = field(default_factory=list)
    proven_infeasible: bool = False
    power_mode: str = "relaxed_shared_pool"
    direct_mode: str = "both"
    allow_boundary_bridge: bool = True
    elapsed_s: float = 0.0
    engine: str = "composite_node"
    stats: dict[str, Any] = field(default_factory=dict)


def _resolve_leaf_engines(
    solve_leaf_fn: Callable[..., Any] | None,
    prove_relaxed_fn: Callable[..., bool] | None,
) -> tuple[Callable[..., Any], Callable[..., bool] | None]:
    if solve_leaf_fn is None:
        from .leaf import solve_leaf as _sl  # type: ignore

        solve_leaf_fn = _sl
    if prove_relaxed_fn is None:
        try:
            from .leaf import prove_relaxation_infeasible as _pr  # type: ignore

            prove_relaxed_fn = _pr
        except Exception:
            prove_relaxed_fn = None
    return solve_leaf_fn, prove_relaxed_fn


def _callable_accepts_kwarg(fn: Callable[..., Any], kw_name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == kw_name and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
    return False


def _call_leaf_solver(
    fn: Callable[..., Any],
    q_sub: dict[str, Any],
    budget_s: float,
    *,
    max_witnesses: int = 1,
    workers: int = 1,
    seed: int | None = None,
    core_ids: Sequence[int] | None = None,
) -> Any:
    kwargs: dict[str, Any] = {
        "max_witnesses": max(1, int(max_witnesses)),
        "workers": max(1, int(workers)),
    }
    if seed is not None and _callable_accepts_kwarg(fn, "seed"):
        kwargs["seed"] = int(seed)
    if core_ids is not None and _callable_accepts_kwarg(fn, "core_ids"):
        kwargs["core_ids"] = list(core_ids)
    return fn(q_sub, budget_s, **kwargs)


def _clone_witness_without_bundle(wit: Any) -> Any:
    w_clean = copy.copy(wit)
    if hasattr(w_clean, "__dict__"):
        w_clean.__dict__.pop("_leaf_bundle", None)
    return w_clean


def _pin_contract_to_witness(q_sub: dict[str, Any], wit: Any) -> dict[str, Any]:
    q_pinned = copy.deepcopy(q_sub)
    bands = q_pinned.get("过界带") or []
    pins = getattr(wit, "pins", None) or []
    by_idx: dict[int, int] = {}
    by_id: dict[Any, int] = {}
    for p_pos, pin in enumerate(pins):
        if "口坐标" not in pin:
            continue
        coord = int(pin["口坐标"])
        p_idx = pin.get("index", p_pos)
        if isinstance(p_idx, int):
            by_idx[p_idx] = coord
        if "id" in pin and pin["id"] is not None:
            by_id[pin["id"]] = coord
    for b_idx, band in enumerate(bands):
        coord_hit: int | None = None
        if b_idx in by_idx:
            coord_hit = by_idx[b_idx]
        elif band.get("id") in by_id:
            coord_hit = by_id[band["id"]]
        if coord_hit is not None:
            band["格"] = coord_hit
            band["段"] = [coord_hit, coord_hit]
    return q_pinned


def _extract_bundle_from_join(
    blocks_work: Sequence[dict[str, Any]],
    child_witnesses: Sequence[Any],
) -> list[tuple[dict[str, Any], Any]]:
    bundle: list[tuple[dict[str, Any], Any]] = []
    for idx, cw in enumerate(child_witnesses):
        sub_b = getattr(cw, "_leaf_bundle", None)
        if isinstance(sub_b, list) and sub_b:
            for q_leaf, w_leaf in sub_b:
                bundle.append((q_leaf, _clone_witness_without_bundle(w_leaf)))
        elif idx < len(blocks_work):
            q_pin = _pin_contract_to_witness(blocks_work[idx], cw)
            bundle.append((q_pin, _clone_witness_without_bundle(cw)))
    return bundle


def _is_trivial_zero_block(q: dict[str, Any]) -> bool:
    return (
        not q.get("规格")
        and not q.get("成品箱")
        and q.get("核心") is None
        and not q.get("墙口")
        and not q.get("过界带")
    )


def _make_trivial_zero_witness(q: dict[str, Any]) -> Any:
    x0, y0, w, h = (int(v) for v in q["框"])
    poles: list[tuple[int, int]] = []
    construction: list[dict[str, Any]] = []
    occ: set[tuple[int, int]] = set()
    bodies: list[dict[str, Any]] = []
    for idx, (px, py) in enumerate((q.get("供电") or {}).get("fixed_poles") or []):
        ipx, ipy = int(px), int(py)
        if x0 <= ipx and ipx + 2 <= x0 + w and y0 <= ipy and ipy + 2 <= y0 + h:
            poles.append((ipx, ipy))
            pname = f"固桩{idx}@{ipx},{ipy}"
            construction.append({"种类": ["供电桩"], "名": pname, "位置": [ipx, ipy]})
            occ |= {(ipx, ipy), (ipx + 1, ipy), (ipx, ipy + 1), (ipx + 1, ipy + 1)}
            bodies.append(
                {
                    "kind": "供电桩",
                    "name": pname,
                    "x": ipx,
                    "y": ipy,
                    "d": 0,
                    "active": True,
                }
            )
    manifest = {"版本": 1, "施工": construction, "开局": []}
    try:
        from .leaf import LeafWitness  # type: ignore

        return LeafWitness(
            manifest=manifest,
            pins=[],
            poles=poles,
            new_poles=[],
            occupied_cells=occ,
            exposed_ports=[],
            nets=[],
            bodies=bodies,
            engine="trivial_empty",
        )
    except Exception:
        return _FallbackWitness(
            manifest=manifest,
            pins=[],
            poles=poles,
            new_poles=[],
            occupied_cells=occ,
            exposed_ports=[],
            nets=[],
            bodies=bodies,
            engine="trivial_empty",
        )


def _needs_root_facility_decision(
    q: dict[str, Any], config: SolverConfig, depth: int
) -> bool:
    if depth != 0:
        return False
    w_root, h_root = (int(v) for v in q.get("根框", [_FULL_ROOT_SPAN, _FULL_ROOT_SPAN]))
    frame = [int(v) for v in q["框"]]
    is_219 = (
        frame == [0, 0, _FULL_ROOT_SPAN, _FULL_ROOT_SPAN]
        and [w_root, h_root] == [_FULL_ROOT_SPAN, _FULL_ROOT_SPAN]
        and "核心" in q
        and len(q.get("墙口") or []) == _FULL_219_WALL_PORTS
        and not q.get("过界带")
        and sum(int(v) for v in (q.get("规格") or {}).values()) == _FULL_219_MACHINES
    )
    if not is_219:
        return False
    core_obj = q.get("核心") or {}
    if core_obj.get("左上") is None:
        return True
    if config.root_decide_facilities is not None:
        return bool(config.root_decide_facilities)
    for er in q.get("空地") or []:
        if isinstance(er, (list, tuple)) and len(er) == 2:
            return True
    return (
        config.facility_policy.storage_policy == StoragePolicy.FREE_0_TO_6.value
        or config.facility_policy.wall_policy == WallPolicy.FREE_47_GAP_FREE_ORE.value
        or config.optimize_empty_rect
    )


def _log_progress(cfg: SolverConfig, msg: str) -> None:
    if cfg.log_progress:
        print(
            f"[solver s={cfg.shard_id} pid={os.getpid()}] {msg}",
            file=sys.stderr,
            flush=True,
        )


def _strip_temporary_forbids_for_l1_plus_cut(q: dict[str, Any]) -> dict[str, Any]:
    q_clean = copy.deepcopy(q)
    q_clean["供电"] = {
        "mode": "relaxed_ignore",
        "fixed_poles": [],
        "forbidden_poles": [],
    }
    br = dict(q_clean.get("边界规则") or {})
    br["forbid_mouth_cells"] = []
    br["forbid_bridge_cells"] = []
    q_clean["边界规则"] = br
    return q_clean


def _prove_l1_plus_for_cut_ablation(
    q_cand: dict[str, Any],
    budget_s: float,
    workers: int = 1,
    *,
    drop_pin_slots: bool = False,
    drop_seam_forbids: bool = True,
    **_kw: Any,
) -> bool:
    """毫秒级 L1+ 沙盒消融证死器：支持整边释放 drop_pin_slots 后调 solve_l1_plus_cpsat 极速证死大区/叶块单轴宽割。"""
    if budget_s <= 0.0:
        return False
    q_work = copy.deepcopy(q_cand)
    if drop_seam_forbids:
        br = dict(q_work.get("边界规则") or {})
        br["forbid_mouth_cells"] = []
        br["forbid_bridge_cells"] = []
        q_work["边界规则"] = br
    if drop_pin_slots:
        x0, y0, bw, bh = (int(v) for v in q_work["框"])
        for band in q_work.get("过界带") or []:
            sd = str(band["边"])
            base, span = (y0, bh) if sd in ("左", "右") else (x0, bw)
            band["格"] = None
            band["段"] = [base, base + max(1, span) - 1]
    if check_arith_l1_plus_infeasible(q_work)[0]:
        return True
    st, _ = solve_l1_plus_cpsat(q_work, budget_s=budget_s, workers=max(1, int(workers)))
    return st == "INFEASIBLE"


class _L1PlusFirstAblationProver:
    """优先调用毫秒级 _prove_l1_plus_for_cut_ablation；仅当 L1+ 未死且 <= C_LEAF_MAX 时回退逐格 prove_relaxed_fn。"""

    def __init__(self, fallback_fn: Callable[..., bool] | None) -> None:
        self.fallback_fn = fallback_fn

    def __call__(
        self,
        q_cand: dict[str, Any],
        budget_s: float,
        workers: int = 1,
        *,
        drop_pin_slots: bool = False,
        drop_seam_forbids: bool = True,
        **kw: Any,
    ) -> bool:
        if _prove_l1_plus_for_cut_ablation(
            q_cand,
            budget_s,
            workers=workers,
            drop_pin_slots=drop_pin_slots,
            drop_seam_forbids=drop_seam_forbids,
            **kw,
        ):
            return True
        if self.fallback_fn is None:
            return False
        total_u = sum(int(v) for v in (q_cand.get("规格") or {}).values()) + len(
            q_cand.get("成品箱") or []
        )
        if total_u <= C_LEAF_MAX:
            return bool(
                self.fallback_fn(
                    q_cand,
                    budget_s,
                    workers=workers,
                    drop_pin_slots=drop_pin_slots,
                    drop_seam_forbids=drop_seam_forbids,
                )
            )
        return False


class _NodeChildSolver:
    """顶层可序列化多进程安全子块调度包装器（供 seam.solve_and_join_children / execute_subblock_batch 并发 fork）。"""

    def __init__(
        self,
        *,
        config: SolverConfig,
        depth_next: int,
        parent_deadline: float,
        global_deadline: float | None = None,
        raw_solve_leaf_fn: Callable[..., Any],
        prove_relaxed_fn: Callable[..., bool] | None,
        local_cuts_str: str | None,
        shared_cuts_str: str | None,
        local_wits_str: str | None,
        shared_wits_str: str | None,
        hub_dir_str: str | None,
        inproc_lib: CutLibrary | None = None,
        inproc_hub: WitnessHub | None = None,
        inproc_history: list[dict[str, Any]] | None = None,
    ) -> None:
        self.config = copy.copy(config)
        self.depth_next = int(depth_next)
        self.parent_deadline = float(parent_deadline)
        self.global_deadline = float(global_deadline if global_deadline is not None else parent_deadline)
        self.raw_solve_leaf_fn = raw_solve_leaf_fn
        self.prove_relaxed_fn = prove_relaxed_fn
        self.local_cuts_str = local_cuts_str
        self.shared_cuts_str = shared_cuts_str
        self.local_wits_str = local_wits_str
        self.shared_wits_str = shared_wits_str
        self.hub_dir_str = hub_dir_str
        self.owner_pid = os.getpid()
        self._inproc_lib = inproc_lib
        self._inproc_hub = inproc_hub
        self._inproc_history = inproc_history
        self._multiprocess_safe = bool(
            is_multiprocess_safe_callable(raw_solve_leaf_fn)
            and (
                prove_relaxed_fn is None
                or is_multiprocess_safe_callable(prove_relaxed_fn)
            )
        )

    def __getstate__(self) -> dict[str, Any]:
        st = dict(self.__dict__)
        st["_inproc_lib"] = None
        st["_inproc_hub"] = None
        st["_inproc_history"] = None
        return st

    def __call__(
        self,
        sub_q: dict[str, Any],
        sub_budget_s: float,
        max_witnesses: int = 1,
        workers: int = 1,
        *,
        seed: int | None = None,
        core_ids: Sequence[int] | None = None,
    ) -> Any:
        t0 = monotonic()
        power_scope = (
            "self_contained"
            if self.config.power_policy == PowerPolicy.SELF_CONTAINED
            else "relaxed_ignore"
        )
        eff_workers = (
            max(1, len(core_ids))
            if (core_ids is not None and len(core_ids) > 0)
            else max(1, int(workers))
        )
        sub_cfg = copy.copy(self.config)
        sub_cfg.workers = eff_workers
        sub_cfg.total_workers = eff_workers
        sub_cfg.portfolio_lanes = 1
        sub_cfg.max_witnesses = max(1, int(max_witnesses))
        if seed is not None:
            sub_cfg.seed = int(seed)

        sub_hw = HardwareProfile.detect(
            total_workers=eff_workers,
            mem_gib=self.config.mem_gib,
            enable_portfolio=False,
            affinity_cores=core_ids,
        )
        if core_ids:
            sub_hw = dc_replace(sub_hw, allowed_cores=tuple(int(c) for c in core_ids))

        child_deadline = min(self.parent_deadline, t0 + max(0.0, float(sub_budget_s)))
        is_owner_proc = os.getpid() == self.owner_pid
        can_reuse_fork_mem = (self._inproc_lib is not None) and (
            is_owner_proc or getattr(self._inproc_lib, "db", None) is None
        )

        if can_reuse_fork_mem:
            assert self._inproc_lib is not None
            eff_lib = self._inproc_lib
            eff_hub = self._inproc_hub
            child_gbest: GlobalBestSync | None = None
            if not is_owner_proc:
                eff_lib.jsonl_path = (
                    Path(self.local_cuts_str) if self.local_cuts_str else None
                )
                eff_lib.shared_jsonl_path = (
                    Path(self.shared_cuts_str) if self.shared_cuts_str else None
                )
                eff_lib.log_stderr = sub_cfg.log_progress
                eff_lib.sync_from_disk()
                if eff_hub is not None:
                    eff_hub.local_jsonl_path = (
                        Path(self.local_wits_str) if self.local_wits_str else None
                    )
                    eff_hub.shared_jsonl_path = (
                        Path(self.shared_wits_str) if self.shared_wits_str else None
                    )
                    eff_hub.sync_from_disk()
                elif self.local_wits_str or self.shared_wits_str:
                    eff_hub = WitnessHub(
                        local_jsonl_path=(
                            Path(self.local_wits_str) if self.local_wits_str else None
                        ),
                        shared_jsonl_path=(
                            Path(self.shared_wits_str) if self.shared_wits_str else None
                        ),
                        shard_id=sub_cfg.shard_id,
                        load_existing=True,
                    )
                if self.hub_dir_str:
                    child_gbest = GlobalBestSync(
                        Path(self.hub_dir_str), shard_id=sub_cfg.shard_id
                    )
            out = solve_node(
                sub_q,
                config=sub_cfg,
                cut_library=eff_lib,
                deadline=child_deadline,
                cut_deadline=self.global_deadline,
                depth=self.depth_next,
                solve_leaf_fn=self.raw_solve_leaf_fn,
                prove_relaxed_fn=self.prove_relaxed_fn,
                history=(self._inproc_history if is_owner_proc else None),
                hw_profile=sub_hw,
                witness_hub=eff_hub,
                global_best_sync=child_gbest,
                core_ids=core_ids,
            )
        else:
            child_lib = CutLibrary(
                jsonl_path=Path(self.local_cuts_str) if self.local_cuts_str else None,
                shared_jsonl_path=(
                    Path(self.shared_cuts_str) if self.shared_cuts_str else None
                ),
                shard_id=sub_cfg.shard_id,
                load_existing=True,
                log_stderr=sub_cfg.log_progress,
            )
            child_hub: WitnessHub | None = None
            if self.local_wits_str or self.shared_wits_str:
                child_hub = WitnessHub(
                    local_jsonl_path=(
                        Path(self.local_wits_str) if self.local_wits_str else None
                    ),
                    shared_jsonl_path=(
                        Path(self.shared_wits_str) if self.shared_wits_str else None
                    ),
                    shard_id=sub_cfg.shard_id,
                    load_existing=True,
                )
            child_gbest = (
                GlobalBestSync(Path(self.hub_dir_str), shard_id=sub_cfg.shard_id)
                if self.hub_dir_str
                else None
            )
            try:
                out = solve_node(
                    sub_q,
                    config=sub_cfg,
                    cut_library=child_lib,
                    deadline=child_deadline,
                    cut_deadline=self.global_deadline,
                    depth=self.depth_next,
                    solve_leaf_fn=self.raw_solve_leaf_fn,
                    prove_relaxed_fn=self.prove_relaxed_fn,
                    history=None,
                    hw_profile=sub_hw,
                    witness_hub=child_hub,
                    global_best_sync=child_gbest,
                    core_ids=core_ids,
                )
            finally:
                child_lib.close()

        dt = monotonic() - t0
        if out.status == "FEASIBLE" and out.witness is not None:
            wit = out.witness
            if out.leaf_bundle:
                setattr(wit, "_leaf_bundle", out.leaf_bundle)
            return _StubLeafResult(
                status="FEASIBLE",
                witnesses=[wit],
                proven_infeasible=False,
                elapsed_s=dt,
            )
        if out.status == "INFEASIBLE":
            return _StubLeafResult(
                status="INFEASIBLE",
                witnesses=[],
                proven_infeasible=bool(out.proven_infeasible),
                power_mode=power_scope,
                elapsed_s=dt,
            )
        return _StubLeafResult(
            status="UNKNOWN",
            witnesses=[],
            proven_infeasible=False,
            elapsed_s=dt,
        )


def solve_node(
    q: dict[str, Any],
    *,
    config: SolverConfig,
    cut_library: CutLibrary,
    deadline: float,
    cut_deadline: float | None = None,
    depth: int = 0,
    root_k: int | None = None,
    target_empty_rect: Sequence[int] | None = None,
    best_lower_bound: tuple[int, int] = (0, 0),
    solve_leaf_fn: Callable[..., Any],
    prove_relaxed_fn: Callable[..., bool] | None,
    history: list[dict[str, Any]] | None = None,
    hw_profile: HardwareProfile | None = None,
    witness_hub: WitnessHub | None = None,
    global_best_sync: GlobalBestSync | None = None,
    skip_direct_leaf: bool = False,
    core_ids: Sequence[int] | None = None,
) -> _NodeOutcome:
    """统一零魔数节点树：Step 1 Exact L1+ 门禁 -> Step 2 (<=C_LEAF_MAX & F_MIN_HONEST) E3_HybridRace -> Step 3 FreeRectPartitioner(K_max=8) + 两层无参数 Luby + 整车道 A_SingleClean_K1 + 冲突邻块合并。"""
    norm_q = normalize_contract(q)
    total_machines = sum(int(v) for v in (norm_q.get("规格") or {}).values())
    total_units = total_machines + len(norm_q.get("成品箱") or [])
    need_root_decide = _needs_root_facility_decision(norm_q, config, depth)
    power_scope = (
        "self_contained"
        if config.power_policy == PowerPolicy.SELF_CONTAINED
        else "relaxed_ignore"
    )
    eff_cut_deadline = (
        min(float(deadline), float(cut_deadline))
        if cut_deadline is not None
        else float(deadline)
    )
    hw_lane = hw_profile or config.build_hardware_profile(enable_portfolio=False)

    if cut_library.shared_jsonl_path is not None:
        cut_library.import_external_cuts(force=False)
    if global_best_sync is not None and depth == 0:
        g_L = global_best_sync.read_global_best_L()
        if is_strictly_better_score(g_L, best_lower_bound):
            best_lower_bound = g_L

    if _is_trivial_zero_block(norm_q):
        w_zero = _make_trivial_zero_witness(norm_q)
        b_zero = [(norm_q, _clone_witness_without_bundle(w_zero))]
        setattr(w_zero, "_leaf_bundle", b_zero)
        return _NodeOutcome(
            status="FEASIBLE",
            witness=w_zero,
            resolved_q=norm_q,
            leaf_bundle=b_zero,
        )

    # Step 1：非可变设施根层 -> 永久割库查表 + Exact L1+ (0ms 算术/Hall + 二维刚体/矿格 CP-SAT) 门禁
    if not need_root_decide:
        if cut_library.violated_by(norm_q):
            if history is not None:
                history.append({"depth": depth, "frame": norm_q["框"], "event": "cut_hit"})
            return _NodeOutcome(
                status="INFEASIBLE", proven_infeasible=True, resolved_q=norm_q
            )

        t_arith0 = monotonic()
        arith_bad, arith_reason = check_arith_l1_plus_infeasible(norm_q)
        dt_arith = monotonic() - t_arith0
        if arith_bad:
            rem_cut = max(0.0, eff_cut_deadline - monotonic())
            st_l1, _ = cut_library.l1_screen(
                norm_q,
                budget_s=rem_cut,
                prove_elapsed_s=None,
                ablate=True,
                source={"depth": depth, "stage": "arith_l1_plus"},
            )
            if st_l1 != "INFEASIBLE":
                q_l1p_clean = _strip_temporary_forbids_for_l1_plus_cut(norm_q)
                cut_library.record_infeasible(
                    q_l1p_clean,
                    already_proven_relaxed=True,
                    prove_fn=_prove_l1_plus_for_cut_ablation,
                    power_scope="relaxed_ignore",
                    budget_s=max(0.0, eff_cut_deadline - monotonic()),
                    prove_elapsed_s=max(dt_arith, 1 / 1000),
                    source={"depth": depth, "stage": "arith_l1_plus", "reason": arith_reason},
                )
            if history is not None:
                history.append(
                    {
                        "depth": depth,
                        "frame": norm_q["框"],
                        "event": "arith_l1_plus_infeasible",
                        "reason": arith_reason,
                    }
                )
            return _NodeOutcome(
                status="INFEASIBLE", proven_infeasible=True, resolved_q=norm_q
            )

        rem = deadline - monotonic()
        if rem <= 0.0:
            return _NodeOutcome(status="UNKNOWN", resolved_q=norm_q)

        t_l1p0 = monotonic()
        st_l1p, rsn_l1p = solve_l1_plus_cpsat(norm_q, budget_s=rem / 2, workers=1)
        dt_l1p = monotonic() - t_l1p0
        if st_l1p == "INFEASIBLE":
            rem_cut = max(0.0, eff_cut_deadline - monotonic())
            st_l1, _ = cut_library.l1_screen(
                norm_q,
                budget_s=rem_cut,
                prove_elapsed_s=None,
                ablate=True,
                source={"depth": depth, "stage": "l1_plus_cpsat"},
            )
            if st_l1 != "INFEASIBLE":
                q_l1p_clean = _strip_temporary_forbids_for_l1_plus_cut(norm_q)
                cut_library.record_infeasible(
                    q_l1p_clean,
                    already_proven_relaxed=True,
                    prove_fn=_prove_l1_plus_for_cut_ablation,
                    power_scope="relaxed_ignore",
                    budget_s=max(0.0, eff_cut_deadline - monotonic()),
                    prove_elapsed_s=max(dt_l1p, 1 / 1000),
                    source={"depth": depth, "stage": "l1_plus_cpsat", "reason": rsn_l1p},
                )
            if history is not None:
                history.append(
                    {
                        "depth": depth,
                        "frame": norm_q["框"],
                        "event": "l1_plus_infeasible",
                        "reason": rsn_l1p,
                    }
                )
            return _NodeOutcome(
                status="INFEASIBLE", proven_infeasible=True, resolved_q=norm_q
            )

    # Step 2：<= C_LEAF_MAX (16) 一律允许进入 E3_HybridRace 直解（7..16 台紧叶按量子整数商分配探针预算，超时才下切）
    can_subdivide = (
        (config.max_recursion_depth is None or depth < config.max_recursion_depth)
        and total_machines >= 2
        and (int(norm_q["框"][2]) * int(norm_q["框"][3]) >= 2)
    )
    force_partition = need_root_decide or (
        depth == 0 and root_k is not None and int(root_k) >= 2
    )

    if not force_partition and witness_hub is not None:
        cached_direct = witness_hub.lookup_witnesses(norm_q, max_witnesses=1)
        if cached_direct:
            w_hit = cached_direct[0]
            q_pin_hit = _pin_contract_to_witness(norm_q, w_hit)
            b_hit = [(q_pin_hit, _clone_witness_without_bundle(w_hit))]
            setattr(w_hit, "_leaf_bundle", b_hit)
            if history is not None:
                history.append(
                    {
                        "depth": depth,
                        "frame": norm_q["框"],
                        "event": "witness_hub_direct_hit",
                    }
                )
            return _NodeOutcome(
                status="FEASIBLE",
                witness=w_hit,
                resolved_q=norm_q,
                leaf_bundle=b_hit,
            )

    nf = compute_true_net_free(norm_q)["net_free"]
    run_direct_leaf = (not force_partition) and (
        (not can_subdivide)
        or ((not skip_direct_leaf) and (total_units <= C_LEAF_MAX))
    )

    if run_direct_leaf:
        rem = deadline - monotonic()
        if rem <= 0.0:
            return _NodeOutcome(status="UNKNOWN", resolved_q=norm_q)

        full_leaf_budget = (
            (not can_subdivide)
            or (total_machines <= _N_ZERO_SURV_MACHINES)
        )
        leaf_budget = (
            rem
            if full_leaf_budget
            else (rem / max(2, ceil(total_units / _N_ZERO_SURV_MACHINES)))
        )

        t_leaf0 = monotonic()
        eff_cores = core_ids if core_ids is not None else (hw_lane.allowed_cores or None)
        leaf_res = _call_leaf_solver(
            solve_leaf_fn,
            norm_q,
            leaf_budget,
            max_witnesses=1,
            workers=hw_lane.cores_per_lane,
            seed=config.seed + depth,
            core_ids=eff_cores,
        )
        dt_leaf = float(getattr(leaf_res, "elapsed_s", 0.0)) or (monotonic() - t_leaf0)

        if leaf_res.status == "FEASIBLE" and getattr(leaf_res, "witnesses", None):
            w_leaf = leaf_res.witnesses[0]
            if witness_hub is not None:
                for wit_pub in leaf_res.witnesses:
                    witness_hub.publish_witness(norm_q, wit_pub)
            q_pin_leaf = _pin_contract_to_witness(norm_q, w_leaf)
            b_leaf = [(q_pin_leaf, _clone_witness_without_bundle(w_leaf))]
            setattr(w_leaf, "_leaf_bundle", b_leaf)
            if history is not None:
                history.append(
                    {
                        "depth": depth,
                        "frame": norm_q["框"],
                        "event": "direct_leaf_feasible",
                        "engine": getattr(leaf_res, "engine", "leaf"),
                    }
                )
            return _NodeOutcome(
                status="FEASIBLE",
                witness=w_leaf,
                resolved_q=norm_q,
                leaf_bundle=b_leaf,
            )

        if getattr(leaf_res, "proven_infeasible", False):
            leaf_pmode = str(getattr(leaf_res, "power_mode", ""))
            leaf_winner = str((getattr(leaf_res, "stats", None) or {}).get("winner", ""))
            pure_l1p_kill = leaf_winner in ("arith_l1_plus", "relax_L1_plus")
            rec = cut_library.record_infeasible(
                norm_q,
                already_proven_relaxed=(
                    leaf_pmode in ("relaxed_ignore", "self_contained")
                    and leaf_pmode == power_scope
                ),
                prove_fn=(
                    _prove_l1_plus_for_cut_ablation
                    if pure_l1p_kill
                    else prove_relaxed_fn
                ),
                power_scope=power_scope,
                budget_s=max(0.0, eff_cut_deadline - monotonic()),
                prove_elapsed_s=(
                    max(dt_leaf, 1 / 1000)
                    if pure_l1p_kill
                    else (dt_leaf if dt_leaf > 0.0 else None)
                ),
                source={"depth": depth, "stage": "direct_leaf"},
            )
            br_cur = norm_q.get("边界规则") or {}
            pw_cur = norm_q.get("供电") or {}
            has_temp_restrictions = bool(
                br_cur.get("forbid_mouth_cells")
                or br_cur.get("forbid_bridge_cells")
                or pw_cur.get("forbidden_poles")
                or (pw_cur.get("mode") == "fixed_shared" and rec is None)
            )
            if history is not None:
                history.append(
                    {
                        "depth": depth,
                        "frame": norm_q["框"],
                        "event": "direct_leaf_infeasible",
                        "cut_recorded": rec is not None,
                    }
                )
            return _NodeOutcome(
                status="INFEASIBLE",
                proven_infeasible=(not has_temp_restrictions),
                resolved_q=norm_q,
            )

    if not can_subdivide and not force_partition:
        return _NodeOutcome(status="UNKNOWN", resolved_q=norm_q)

    # Step 3：FreeRectPartitioner(K_max=8, optional_slots=True) + 两层无参数 Luby 尝试截止时间 + 整车道合拢 + 冲突邻块合并
    if depth == 0 and root_k is not None:
        m_arg = int(root_k)
        opt_slots = False
    else:
        m_arg = _DEFAULT_MAX_SLOTS
        opt_slots = True
    sub_max_machines = (
        max(_N_ZERO_SURV_MACHINES, ceil(total_machines / 2))
        if (total_units <= C_LEAF_MAX and total_machines > _N_ZERO_SURV_MACHINES)
        else None
    )

    hard_avoid_plans: list[dict[str, Any]] = []
    timeout_avoid_plans: list[tuple[float, dict[str, Any]]] = []
    tau_verify: float | None = None
    verify_obs_samples: list[float] = []
    tau_child: float | None = None
    part_obs_samples: list[float] = []
    child_obs_samples: list[float] = []
    t_verify_hat: float | None = None
    last_layer_composite: bool = False

    need_temp_mp_hub = (
        hw_lane.cores_per_lane >= 2
        and is_multiprocess_safe_callable(solve_leaf_fn)
        and (prove_relaxed_fn is None or is_multiprocess_safe_callable(prove_relaxed_fn))
        and (
            cut_library.shared_jsonl_path is None
            or (witness_hub is not None and witness_hub.shared_jsonl_path is None)
        )
    )

    with TemporaryDirectory(prefix="nodehub-", dir=str(safe_tmpdir())) as node_td:
        node_tmp = Path(node_td)
        batch_cuts_jl = node_tmp / "node_shared_cuts.jsonl"
        batch_wits_jl = node_tmp / "node_shared_witnesses.jsonl"

        eff_shared_cuts = (
            cut_library.shared_jsonl_path
            if cut_library.shared_jsonl_path is not None
            else (batch_cuts_jl if need_temp_mp_hub else None)
        )
        eff_shared_wits = (
            witness_hub.shared_jsonl_path
            if (witness_hub is not None and witness_hub.shared_jsonl_path is not None)
            else (batch_wits_jl if (need_temp_mp_hub and witness_hub is not None) else None)
        )
        exported_cut_ids: set[str] = set()

        def _export_parent_cuts_to_temp() -> None:
            if eff_shared_cuts == batch_cuts_jl and cut_library.rules:
                for cid, clean_rule in list(cut_library.rules.items()):
                    if cid in exported_cut_ids:
                        continue
                    exported_cut_ids.add(cid)
                    ev = cut_library.evidence_map.get(
                        cid,
                        {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "exported"},
                    )
                    append_jsonl_durable(
                        batch_cuts_jl,
                        {
                            "id": cid,
                            "kind": clean_rule["kind"],
                            "rule": clean_rule,
                            "evidence": ev,
                            "source": {"engine": "CP-SAT"},
                        },
                    )

        def _sync_back_from_children() -> None:
            cut_library.sync_from_disk(
                extra_jsonl=(batch_cuts_jl if batch_cuts_jl.is_file() else None)
            )
            if witness_hub is not None:
                witness_hub.sync_from_disk(
                    extra_jsonl=(batch_wits_jl if batch_wits_jl.is_file() else None)
                )

        k_attempt = 0
        while True:
            k_attempt += 1
            if (
                config.max_plans_per_stage is not None
                and k_attempt > config.max_plans_per_stage
            ):
                break
            rem_global = deadline - monotonic()
            if rem_global <= 0.0:
                break

            if cut_library.shared_jsonl_path is not None:
                cut_library.import_external_cuts(force=False)
            chk_er = (
                list(target_empty_rect)
                if target_empty_rect is not None
                else (list(norm_q["空地"][0]) if norm_q.get("空地") else None)
            )
            if global_best_sync is not None and depth == 0:
                g_L = global_best_sync.read_global_best_L()
                if is_strictly_better_score(g_L, best_lower_bound):
                    best_lower_bound = g_L
                if (
                    chk_er is not None
                    and len(chk_er) == 4
                    and not config.optimize_empty_rect
                    and best_lower_bound[0] > 0
                ):
                    sc_chk = _empty_rect_score_any(chk_er)
                    if can_prune_by_bound(sc_chk[0], sc_chk[1], best_lower_bound):
                        if history is not None:
                            history.append(
                                {
                                    "depth": depth,
                                    "event": "pruned_by_hot_global_best",
                                    "incumbent_L": list(best_lower_bound),
                                }
                            )
                        return _NodeOutcome(
                            status="INFEASIBLE",
                            proven_infeasible=False,
                            resolved_q=norm_q,
                        )

            is_root_219 = depth == 0 and _is_full_219_factory(norm_q)
            if depth != 0:
                eff_opt_er_node = False
            elif is_root_219:
                if best_lower_bound == (0, 0):
                    # L=(0,0) 保底优先：严禁在未拿到首张认证保底图前跳大框
                    eff_opt_er_node = False
                elif (
                    config.verify_full_dynamic
                    and (not config.stop_on_first_certified)
                    and (
                        config.optimize_empty_rect
                        or chk_er is None
                        or len(chk_er) == 2
                    )
                ):
                    eff_opt_er_node = True
                else:
                    eff_opt_er_node = bool(config.optimize_empty_rect)
            else:
                eff_opt_er_node = bool(config.optimize_empty_rect)

            luby_mult = luby_multiplier(k_attempt)
            cuts_before = len(cut_library)

            part_budget = rem_global
            if part_budget <= 0.0:
                break
            active_tau = (
                tau_child
                if (last_layer_composite and tau_child is not None)
                else tau_verify
            )
            if active_tau is None:
                cur_avoid = list(hard_avoid_plans)
            else:
                expected_verify_window = luby_mult * active_tau
                cur_avoid = list(hard_avoid_plans) + [
                    p_entry
                    for prev_b, p_entry in timeout_avoid_plans
                    if prev_b >= expected_verify_window
                ]

            eff_est_verify = (
                t_verify_hat if t_verify_hat is not None else tau_child
            )
            t_part0 = monotonic()
            plan = propose_partition(
                norm_q,
                m=m_arg,
                optional_slots=opt_slots,
                max_machines=sub_max_machines,
                cut_library=cut_library,
                avoid_plans=cur_avoid,
                facility_policy=config.facility_policy,
                power_policy=config.power_policy,
                interface_policy=config.interface_policy,
                root_decide_facilities=(
                    config.root_decide_facilities if depth == 0 else False
                ),
                target_empty_rect=target_empty_rect if depth == 0 else None,
                optimize_empty_rect=eff_opt_er_node,
                best_lower_bound=best_lower_bound if depth == 0 else (0, 0),
                budget_s=part_budget,
                est_verify_s=eff_est_verify,
                seed=config.seed + depth * 97 + k_attempt * 13,
                workers=hw_lane.cores_per_lane,
            )
            dt_part = float(plan.elapsed_s) if plan.elapsed_s > 0.0 else (monotonic() - t_part0)

            if plan.status != "FEASIBLE" or not plan.blocks:
                if history is not None:
                    history.append(
                        {
                            "depth": depth,
                            "m": m_arg,
                            "attempt": k_attempt,
                            "luby": luby_mult,
                            "event": f"partition_{plan.status.lower()}",
                        }
                    )
                if plan.status == "INFEASIBLE":
                    # 完备性红线：FreeRectPartitioner INFEASIBLE 绝不置父块 proven_infeasible=True！
                    if len(cur_avoid) == len(hard_avoid_plans):
                        break
                    if (
                        active_tau is not None
                        and min(deadline, monotonic() + luby_mult * active_tau) >= deadline
                    ):
                        break
                    continue
                if monotonic() >= deadline or len(cur_avoid) == len(hard_avoid_plans):
                    break
                continue

            m_act = len(plan.blocks)
            children_can_subdivide = (
                config.max_recursion_depth is None
                or (depth + 1) < config.max_recursion_depth
            )
            is_composite_layer = children_can_subdivide and any(
                not is_atomic_leaf(b) for b in plan.blocks
            )
            last_layer_composite = is_composite_layer

            now_after_part = monotonic()
            rem_after_part = max(0.0, deadline - now_after_part)
            if rem_after_part <= 0.0:
                break
            if is_composite_layer:
                part_obs_samples.append(dt_part)
                if tau_child is None:
                    tau_child = dt_part
                elif not child_obs_samples:
                    tau_child = float(median(part_obs_samples))
                wave_tau = max(tau_child, dt_part)
                per_child_window: float | None = luby_mult * wave_tau
                cur_luby_window = per_child_window
            else:
                p_par = max(1, min(m_act, hw_lane.cores_per_lane))
                waves_est = (m_act + p_par - 1) // p_par
                if tau_verify is None:
                    tau_verify = dt_part * waves_est
                per_child_window = None
                cur_luby_window = luby_mult * tau_verify

            if history is not None:
                history.append(
                    {
                        "depth": depth,
                        "m": m_arg,
                        "m_active": m_act,
                        "attempt": k_attempt,
                        "luby": luby_mult,
                        "tiling": plan.tiling_kind,
                        "cross_belts": plan.cross_belts,
                        "event": "partition_proposed",
                    }
                )
            if depth <= 1:
                _log_progress(
                    config,
                    f"partition d={depth} m={m_act}/{m_arg} k={k_attempt} luby={luby_mult} "
                    f"tiling={plan.tiling_kind} cross_belts={plan.cross_belts} "
                    f"cuts={len(cut_library)} rem={deadline - monotonic():.1f}s",
                )

            blocks_work = [copy.deepcopy(b) for b in plan.blocks]
            now_join = monotonic()
            rem_parent_now = max(0.0, deadline - now_join)
            if rem_parent_now <= 0.0:
                break

            if is_composite_layer:
                assert per_child_window is not None
                rem_join = rem_parent_now
                eff_per_child_bud: float | None = min(per_child_window, rem_parent_now)
                child_parent_deadline = deadline
                join_deadline_k = min(deadline, now_join + per_child_window)
                tested_window = (
                    per_child_window
                    if (now_join + per_child_window) <= deadline
                    else rem_parent_now
                )
            else:
                rem_join = min(cur_luby_window, rem_parent_now)
                if rem_join <= 0.0:
                    break
                eff_per_child_bud = None
                join_deadline_k = now_join + rem_join
                child_parent_deadline = join_deadline_k
                tested_window = (
                    cur_luby_window
                    if (now_join + cur_luby_window) <= deadline
                    else rem_join
                )

            _export_parent_cuts_to_temp()
            child_solver = _NodeChildSolver(
                config=config,
                depth_next=depth + 1,
                parent_deadline=child_parent_deadline,
                global_deadline=eff_cut_deadline,
                raw_solve_leaf_fn=solve_leaf_fn,
                prove_relaxed_fn=prove_relaxed_fn,
                local_cuts_str=(
                    str(cut_library.jsonl_path)
                    if cut_library.jsonl_path is not None
                    else None
                ),
                shared_cuts_str=(
                    str(eff_shared_cuts) if eff_shared_cuts is not None else None
                ),
                local_wits_str=(
                    str(witness_hub.local_jsonl_path)
                    if (witness_hub is not None and witness_hub.local_jsonl_path is not None)
                    else None
                ),
                shared_wits_str=(
                    str(eff_shared_wits) if eff_shared_wits is not None else None
                ),
                hub_dir_str=(
                    str(config.shared_hub_dir)
                    if config.shared_hub_dir is not None
                    else None
                ),
                inproc_lib=cut_library,
                inproc_hub=witness_hub,
                inproc_history=history,
            )

            join_extra_kw: dict[str, Any] = {}
            if _callable_accepts_kwarg(solve_and_join_children, "per_child_budget_s"):
                join_extra_kw["per_child_budget_s"] = eff_per_child_bud
            if _callable_accepts_kwarg(solve_and_join_children, "cancel_on_unknown"):
                join_extra_kw["cancel_on_unknown"] = is_composite_layer
            if _callable_accepts_kwarg(
                solve_and_join_children, "allow_composite_concentration"
            ):
                join_extra_kw["allow_composite_concentration"] = children_can_subdivide

            t_join0 = monotonic()
            try:
                join_res: SeamJoinResult = solve_and_join_children(
                    plan.parent_q,
                    blocks_work,
                    cut_library=cut_library,
                    witness_hub=witness_hub,
                    solve_leaf_fn=child_solver,
                    prove_relaxed_fn=prove_relaxed_fn,
                    interface_policy=config.interface_policy,
                    power_policy=config.power_policy,
                    budget_s=rem_join,
                    max_witnesses=1,
                    workers=hw_lane.cores_per_lane,
                    threads_per_leaf=hw_lane.threads_per_leaf,
                    hw=hw_lane,
                    core_ids=core_ids,
                    max_conflict_rounds=config.max_conflict_rounds,
                    **join_extra_kw,
                )
            finally:
                _sync_back_from_children()

            obs_verify = (
                float(join_res.verified_time_s)
                if join_res.verified_time_s > 0.0
                else (monotonic() - t_join0)
            )
            if depth <= 1:
                solved_cnt = sum(1 for v in join_res.pools.values() if v)
                _log_progress(
                    config,
                    f"join-done d={depth} k={k_attempt} status={join_res.status} "
                    f"solved={solved_cnt}/{m_act} failed={join_res.failed_indices} "
                    f"elapsed={obs_verify:.1f}s",
                )
            if is_composite_layer:
                fresh_comp_obs = [
                    float(join_res.block_obs_s[b_idx])
                    for b_idx, b_q in enumerate(blocks_work)
                    if join_res.pools.get(b_idx)
                    and not is_atomic_leaf(b_q)
                    and float(join_res.block_obs_s.get(b_idx, 0.0)) > 0.0
                ]
                if join_res.status in ("FEASIBLE", "SEAM_CONFLICT"):
                    child_obs_samples.extend(fresh_comp_obs)
                    if child_obs_samples:
                        tau_child = float(median(child_obs_samples))
                    if obs_verify > 0.0:
                        verify_obs_samples.append(obs_verify)
                        t_verify_hat = float(median(verify_obs_samples))
                elif join_res.status == "CHILD_UNKNOWN":
                    child_obs_samples.extend(fresh_comp_obs)
                    if child_obs_samples and tau_child is not None:
                        cand_med = float(median(child_obs_samples))
                        if cand_med > tau_child:
                            tau_child = cand_med
            else:
                if (
                    join_res.status in ("FEASIBLE", "SEAM_CONFLICT")
                    and obs_verify > 0.0
                ):
                    verify_obs_samples.append(obs_verify)
                    t_verify_hat = float(median(verify_obs_samples))
                    tau_verify = t_verify_hat
                elif (
                    join_res.status == "CHILD_UNKNOWN"
                    and not verify_obs_samples
                    and tau_verify is not None
                    and obs_verify >= tau_verify
                ):
                    tau_verify = max(tau_verify, obs_verify) * 2

            if join_res.status == "FEASIBLE" and join_res.witness is not None:
                p_bundle = _extract_bundle_from_join(
                    blocks_work, join_res.child_witnesses
                )
                setattr(join_res.witness, "_leaf_bundle", p_bundle)
                if witness_hub is not None and depth >= 1:
                    witness_hub.publish_witness(plan.parent_q, join_res.witness)
                return _NodeOutcome(
                    status="FEASIBLE",
                    witness=join_res.witness,
                    resolved_q=plan.parent_q,
                    report=join_res.report,
                    leaf_bundle=p_bundle,
                )

            # 单失败子块精准归因：确保仅对实际失败子块产永久割，绝不牵连健康兄弟或父块
            if join_res.status == "CHILD_INFEASIBLE":
                if len(cut_library) == cuts_before and join_res.failed_indices:
                    for f_idx in join_res.failed_indices:
                        if 0 <= f_idx < len(blocks_work):
                            q_failed = blocks_work[f_idx]
                            if not cut_library.violated_by(q_failed):
                                obs_f = join_res.block_obs_s.get(f_idx)
                                f_units = sum(
                                    int(v) for v in (q_failed.get("规格") or {}).values()
                                ) + len(q_failed.get("成品箱") or [])
                                eff_attr_prover = (
                                    _prove_l1_plus_for_cut_ablation
                                    if (
                                        f_units > C_LEAF_MAX
                                        and prove_relaxed_fn is prove_relaxation_infeasible
                                    )
                                    else prove_relaxed_fn
                                )
                                cut_library.record_infeasible(
                                    q_failed,
                                    already_proven_relaxed=False,
                                    prove_fn=eff_attr_prover,
                                    power_scope=power_scope,
                                    budget_s=max(0.0, eff_cut_deadline - monotonic()),
                                    prove_elapsed_s=obs_f if (obs_f and obs_f > 0.0) else None,
                                    source={"depth": depth + 1, "stage": "child_attribution"},
                                )
                if len(cut_library) == cuts_before:
                    hard_avoid_plans.append({"blocks": plan.blocks})
                continue

            # 相邻冲突块长方形合并整块求解 / 证死（共享 attempt_deadline_k，遍历全部非空合并对）
            if (
                is_composite_layer
                and join_res.status == "SEAM_CONFLICT"
                and per_child_window is not None
            ):
                join_deadline_k = min(deadline, monotonic() + per_child_window)
            if join_res.status == "SEAM_CONFLICT" and m_act >= 3:
                pair_counts: Counter[tuple[int, int]] = Counter()
                for a_idx, b_idx in join_res.conflict_pairs:
                    pair_key = (min(int(a_idx), int(b_idx)), max(int(a_idx), int(b_idx)))
                    if 0 <= pair_key[0] < pair_key[1] < m_act:
                        pair_counts[pair_key] += 1
                ordered_pairs = [p for p, _ in pair_counts.most_common()]
                seen_pairs = set(ordered_pairs)
                for a_idx in range(m_act):
                    for b_idx in range(a_idx + 1, m_act):
                        if (a_idx, b_idx) not in seen_pairs:
                            ordered_pairs.append((a_idx, b_idx))

                merged_cut_found = False
                for i_p, j_p in ordered_pairs:
                    if monotonic() >= join_deadline_k:
                        break
                    merged_ij = merge_adjacent_pair(
                        blocks_work, i_p, j_p, plan.parent_q
                    )
                    if merged_ij is None or merged_ij["框"] == plan.parent_q["框"]:
                        continue
                    merge_out = solve_node(
                        merged_ij,
                        config=config,
                        cut_library=cut_library,
                        deadline=join_deadline_k,
                        cut_deadline=eff_cut_deadline,
                        depth=depth + 1,
                        solve_leaf_fn=solve_leaf_fn,
                        prove_relaxed_fn=prove_relaxed_fn,
                        history=history,
                        hw_profile=hw_lane,
                        witness_hub=witness_hub,
                        global_best_sync=global_best_sync,
                        core_ids=core_ids,
                    )
                    if merge_out.proven_infeasible:
                        if history is not None:
                            history.append(
                                {
                                    "depth": depth,
                                    "m": m_act,
                                    "merged_pair": [i_p, j_p],
                                    "event": "local_merge_proven_infeasible",
                                }
                            )
                        merged_cut_found = True
                        break
                    if merge_out.status != "FEASIBLE" or merge_out.witness is None:
                        continue

                    if merge_out.leaf_bundle:
                        setattr(merge_out.witness, "_leaf_bundle", merge_out.leaf_bundle)

                    reduced_blocks: list[dict[str, Any]] = []
                    reduced_pools: dict[int, list[Any]] = {}
                    for orig_idx in range(m_act):
                        if orig_idx in (i_p, j_p):
                            continue
                        new_idx = len(reduced_blocks)
                        reduced_blocks.append(blocks_work[orig_idx])
                        reduced_pools[new_idx] = list(join_res.pools.get(orig_idx, ()))
                    merged_slot = len(reduced_blocks)
                    reduced_blocks.append(merged_ij)
                    reduced_pools[merged_slot] = [merge_out.witness]

                    rem_rejoin = join_deadline_k - monotonic()
                    if rem_rejoin <= 0.0:
                        break
                    _export_parent_cuts_to_temp()
                    rejoin_child_solver = _NodeChildSolver(
                        config=config,
                        depth_next=depth + 1,
                        parent_deadline=join_deadline_k,
                        global_deadline=eff_cut_deadline,
                        raw_solve_leaf_fn=solve_leaf_fn,
                        prove_relaxed_fn=prove_relaxed_fn,
                        local_cuts_str=(
                            str(cut_library.jsonl_path)
                            if cut_library.jsonl_path is not None
                            else None
                        ),
                        shared_cuts_str=(
                            str(eff_shared_cuts) if eff_shared_cuts is not None else None
                        ),
                        local_wits_str=(
                            str(witness_hub.local_jsonl_path)
                            if (
                                witness_hub is not None
                                and witness_hub.local_jsonl_path is not None
                            )
                            else None
                        ),
                        shared_wits_str=(
                            str(eff_shared_wits) if eff_shared_wits is not None else None
                        ),
                        hub_dir_str=(
                            str(config.shared_hub_dir)
                            if config.shared_hub_dir is not None
                            else None
                        ),
                        inproc_lib=cut_library,
                        inproc_hub=witness_hub,
                        inproc_history=history,
                    )
                    try:
                        merged_join = solve_and_join_children(
                            plan.parent_q,
                            reduced_blocks,
                            cut_library=cut_library,
                            witness_hub=witness_hub,
                            solve_leaf_fn=rejoin_child_solver,
                            prove_relaxed_fn=prove_relaxed_fn,
                            initial_pools=reduced_pools,
                            interface_policy=config.interface_policy,
                            power_policy=config.power_policy,
                            budget_s=rem_rejoin,
                            max_witnesses=1,
                            workers=hw_lane.cores_per_lane,
                            threads_per_leaf=hw_lane.threads_per_leaf,
                            hw=hw_lane,
                            core_ids=core_ids,
                            max_conflict_rounds=config.max_conflict_rounds,
                        )
                    finally:
                        _sync_back_from_children()

                    if merged_join.status == "FEASIBLE" and merged_join.witness is not None:
                        m_bundle = _extract_bundle_from_join(
                            reduced_blocks, merged_join.child_witnesses
                        )
                        setattr(merged_join.witness, "_leaf_bundle", m_bundle)
                        if witness_hub is not None and depth >= 1:
                            witness_hub.publish_witness(plan.parent_q, merged_join.witness)
                        if history is not None:
                            history.append(
                                {
                                    "depth": depth,
                                    "m": m_act,
                                    "merged_pair": [i_p, j_p],
                                    "event": "local_merge_resolved",
                                }
                            )
                        return _NodeOutcome(
                            status="FEASIBLE",
                            witness=merged_join.witness,
                            resolved_q=plan.parent_q,
                            report=merged_join.report,
                            leaf_bundle=m_bundle,
                        )

                if merged_cut_found:
                    continue

            seam_timed_out = bool((join_res.stats or {}).get("timed_out", False))
            if (
                join_res.status == "SEAM_CONFLICT"
                and (not seam_timed_out)
                and monotonic() < join_deadline_k
            ):
                if len(cut_library) == cuts_before:
                    hard_avoid_plans.append({"blocks": plan.blocks})
            else:
                timeout_avoid_plans.append((tested_window, {"blocks": plan.blocks}))

    return _NodeOutcome(status="UNKNOWN", proven_infeasible=False, resolved_q=norm_q)


def _is_full_219_factory(q: dict[str, Any]) -> bool:
    w_root, h_root = (int(v) for v in q.get("根框", [_FULL_ROOT_SPAN, _FULL_ROOT_SPAN]))
    return (
        [int(v) for v in q["框"]] == [0, 0, _FULL_ROOT_SPAN, _FULL_ROOT_SPAN]
        and [w_root, h_root] == [_FULL_ROOT_SPAN, _FULL_ROOT_SPAN]
        and not q.get("过界带")
        and sum(int(v) for v in (q.get("规格") or {}).values()) == _FULL_219_MACHINES
    )


def _apply_work_unit_to_config(
    base_cfg: SolverConfig,
    unit: RootWorkUnit,
    lane_hw: HardwareProfile,
) -> SolverConfig:
    cfg_u = copy.copy(base_cfg)
    cfg_u.facility_policy = FacilityPolicy(
        storage_policy=unit.storage_policy_hint,
        wall_policy=base_cfg.facility_policy.wall_policy,
        half_leaf_three_way=base_cfg.facility_policy.half_leaf_three_way,
        allow_product_merge=unit.allow_product_merge_hint,
    )
    cfg_u.seed = int(base_cfg.seed + unit.seed_stride)
    cfg_u.workers = lane_hw.cores_per_lane
    cfg_u.total_workers = lane_hw.cores_per_lane
    cfg_u.portfolio_lanes = 1
    cfg_u.subblock_pool_workers = lane_hw.subblock_pool_workers
    cfg_u.threads_per_leaf = lane_hw.threads_per_leaf
    return cfg_u


def _synthesize_overflow_work_unit(
    norm_q: dict[str, Any],
    *,
    ordinal: int,
    base_seed: int,
    root_k: int | None,
    candidate_empty_rects: Sequence[Sequence[int]] | None,
    facility_policy: FacilityPolicy | None,
) -> RootWorkUnit:
    """按递增 ordinal 动态续造溢出 RootWorkUnit（优先走 parallel.make_root_work_unit，保持与 plan_root_work_units 100% 同构）。"""
    from . import parallel as _par_mod

    make_fn = getattr(_par_mod, "make_root_work_unit", None)
    if callable(make_fn):
        cand_kwargs: dict[str, Any] = {
            "ordinal": int(ordinal),
            "base_seed": int(base_seed),
            "root_k": root_k,
            "candidate_empty_rects": candidate_empty_rects,
            "facility_policy": facility_policy,
        }
        accepted_kwargs = {
            k: v for k, v in cand_kwargs.items() if _callable_accepts_kwarg(make_fn, k)
        }
        return make_fn(norm_q, **accepted_kwargs)

    ord_val = int(ordinal)
    fp = facility_policy or FacilityPolicy()
    eff_root_k = int(root_k) if root_k is not None else None
    sp_val = (
        fp.storage_policy.value
        if hasattr(fp.storage_policy, "value")
        else str(fp.storage_policy)
    )
    pm_val = bool(fp.allow_product_merge)
    if candidate_empty_rects:
        rect_list: list[tuple[int, ...] | None] = [
            tuple(int(v) for v in r) for r in candidate_empty_rects
        ]
    elif norm_q.get("空地尺寸") is not None:
        rect_list = [tuple(int(v) for v in norm_q["空地尺寸"])]
    elif norm_q.get("空地"):
        rect_list = [tuple(int(v) for v in norm_q["空地"][0])]
    else:
        rect_list = [None]
    er = rect_list[ord_val % len(rect_list)]
    local_idx = ord_val // len(rect_list)
    stride_mod = 1 << 20
    digest_full = canonical_digest(
        {
            "base_seed": int(base_seed),
            "ordinal": ord_val,
            "local_idx": local_idx,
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


def _did_exhaust_unavoided_root_partition(
    hist_slice: Sequence[dict[str, Any]],
) -> bool:
    return any(
        e.get("depth") == 0
        and e.get("attempt") == 1
        and e.get("event") == "partition_infeasible"
        for e in hist_slice
    )


def _portfolio_lane_worker_entry(
    conn: Connection,
    lane_idx: int,
    norm_q: dict[str, Any],
    base_cfg: SolverConfig,
    lane_hw: HardwareProfile,
    work_units: list[RootWorkUnit],
    hub_dir_str: str,
    run_dir_str: str | None,
    deadline: float,
    root_k: int | None,
    target_empty_rect: list[int] | None,
    initial_lb: tuple[int, int],
    sl_fn: Callable[..., Any],
    pr_fn: Callable[..., bool] | None,
    lane_tmpdir: str,
) -> None:
    """单条根分法 Portfolio 车道独立进程（无比例预扣，共享全局截止时间，支持溢出动态续造 RootWorkUnit）。"""
    _install_worker_lifecycle_guards()
    os.environ["TMPDIR"] = lane_tmpdir
    Path(lane_tmpdir).mkdir(parents=True, exist_ok=True)

    hub_dir = Path(hub_dir_str)
    local_cuts_jl = (Path(run_dir_str) / "cuts.jsonl") if run_dir_str else None
    lane_lib = CutLibrary(
        jsonl_path=local_cuts_jl,
        shared_jsonl_path=hub_dir / "shared_cuts.jsonl",
        shard_id=base_cfg.shard_id,
        load_existing=True,
        log_stderr=base_cfg.log_progress,
    )
    lane_hub = WitnessHub.from_dirs(
        run_dir=run_dir_str,
        shared_hub_dir=hub_dir,
        resume=True,
        shard_id=base_cfg.shard_id,
    )
    lane_gbest = GlobalBestSync(hub_dir, shard_id=base_cfg.shard_id)
    lease_book = WorkLeaseBook(hub_dir)
    owner_tag = f"shard{base_cfg.shard_id}-lane{lane_idx}-pid{os.getpid()}"

    lane_history: list[dict[str, Any]] = []
    executed_units: list[dict[str, Any]] = []
    held_unit_id: str | None = None
    terminal_infeasible_out: _NodeOutcome | None = None
    saw_unavoided_root_part_infeasible = False
    cand_er = [target_empty_rect] if target_empty_rect is not None else None
    use_dynamic_hub = base_cfg.shared_hub_dir is not None
    eff_num_shards = 1 if use_dynamic_hub else max(1, int(base_cfg.num_shards))
    eff_shard_id = 0 if use_dynamic_hub else int(base_cfg.shard_id)
    unbounded_search = base_cfg.max_plans_per_stage is None and (
        base_cfg.max_recursion_depth is None
        or int(base_cfg.max_recursion_depth) > 0
    )

    def _run_claimed_unit(unit: RootWorkUnit, rem_now: float) -> bool:
        nonlocal held_unit_id, terminal_infeasible_out, saw_unavoided_root_part_infeasible
        held_unit_id = unit.unit_id
        cfg_u = _apply_work_unit_to_config(base_cfg, unit, lane_hw)
        eff_er = (
            list(unit.empty_rect_candidate)
            if unit.empty_rect_candidate is not None
            else target_empty_rect
        )
        _log_progress(
            cfg_u,
            f"unit-start lane={lane_idx} unit={unit.unit_id[:8]} ord={unit.ordinal} "
            f"root_k={unit.root_k} storage={unit.storage_policy_hint} "
            f"merge={unit.allow_product_merge_hint} rect={eff_er} "
            f"rem={rem_now:.1f}s cuts={len(lane_lib)}",
        )
        h_before = len(lane_history)
        out_u = solve_node(
            norm_q,
            config=cfg_u,
            cut_library=lane_lib,
            deadline=deadline,
            depth=0,
            root_k=unit.root_k,
            target_empty_rect=eff_er,
            best_lower_bound=initial_lb,
            solve_leaf_fn=sl_fn,
            prove_relaxed_fn=pr_fn,
            history=lane_history,
            hw_profile=lane_hw,
            witness_hub=lane_hub,
            global_best_sync=lane_gbest,
            core_ids=lane_hw.allowed_cores or None,
        )
        lease_book.mark_completed(
            unit.unit_id,
            owner_tag,
            out_u.status,
            proven_infeasible=bool(out_u.proven_infeasible),
        )
        held_unit_id = None
        executed_units.append(
            {
                "unit_id": unit.unit_id,
                "ordinal": unit.ordinal,
                "root_k": unit.root_k,
                "storage_policy_hint": unit.storage_policy_hint,
                "allow_product_merge_hint": unit.allow_product_merge_hint,
                "seed_stride": unit.seed_stride,
                "status": out_u.status,
            }
        )
        if _did_exhaust_unavoided_root_partition(lane_history[h_before:]):
            saw_unavoided_root_part_infeasible = True
        if out_u.status == "FEASIBLE" and out_u.witness is not None:
            conn.send(
                (
                    "feasible",
                    lane_idx,
                    os.getpid(),
                    out_u,
                    executed_units,
                    lane_history,
                )
            )
            return True
        if out_u.proven_infeasible or out_u.status == "INFEASIBLE":
            terminal_infeasible_out = out_u
        return False

    try:
        n_lanes_eff = max(1, int(base_cfg.portfolio_lanes or 1))
        my_order = work_units[lane_idx::n_lanes_eff] + [
            u for i_u, u in enumerate(work_units) if (i_u % n_lanes_eff) != lane_idx
        ]
        for unit in my_order:
            if terminal_infeasible_out is not None:
                break
            rem = deadline - monotonic()
            if rem <= 0.0:
                break
            if not lease_book.try_acquire(unit.unit_id, owner_tag):
                continue
            if _run_claimed_unit(unit, rem):
                return

        next_ord = max((int(u.ordinal) for u in work_units), default=-1) + 1
        while terminal_infeasible_out is None:
            rem = deadline - monotonic()
            if rem <= 0.0:
                break
            can_overflow = (len(executed_units) == 0) or (
                unbounded_search and not saw_unavoided_root_part_infeasible
            )
            if not can_overflow:
                break
            if not use_dynamic_hub and eff_num_shards > 1:
                rem_mod = (eff_shard_id - (next_ord % eff_num_shards)) % eff_num_shards
                next_ord += rem_mod
            ord_cand = next_ord
            next_ord += 1 if use_dynamic_hub else eff_num_shards
            unit_ov = _synthesize_overflow_work_unit(
                norm_q,
                ordinal=ord_cand,
                base_seed=base_cfg.seed,
                root_k=root_k,
                candidate_empty_rects=cand_er,
                facility_policy=base_cfg.facility_policy,
            )
            if not lease_book.try_acquire(unit_ov.unit_id, owner_tag):
                continue
            if _run_claimed_unit(unit_ov, rem):
                return

        if terminal_infeasible_out is not None:
            conn.send(
                (
                    "infeasible",
                    lane_idx,
                    os.getpid(),
                    terminal_infeasible_out,
                    executed_units,
                    lane_history,
                )
            )
        else:
            conn.send(
                ("done", lane_idx, os.getpid(), None, executed_units, lane_history)
            )
    except BaseException as exc:
        try:
            conn.send(
                (
                    "err",
                    lane_idx,
                    os.getpid(),
                    f"{type(exc).__name__}: {exc}",
                    executed_units,
                    lane_history,
                )
            )
        except BaseException:
            pass
    finally:
        if held_unit_id is not None:
            lease_book.release(held_unit_id, owner=owner_tag)
        lane_lib.close()
        try:
            conn.close()
        except BaseException:
            pass


def _run_sharded_or_portfolio_root(
    norm_q: dict[str, Any],
    *,
    cfg: SolverConfig,
    hw: HardwareProfile,
    lib: CutLibrary,
    witness_hub: WitnessHub,
    global_sync: GlobalBestSync,
    deadline: float,
    root_k: int | None,
    target_empty_rect: list[int] | None,
    eff_lb: tuple[int, int],
    sl_fn: Callable[..., Any],
    pr_fn: Callable[..., bool] | None,
    history: list[dict[str, Any]],
) -> tuple[_NodeOutcome, list[dict[str, Any]], set[int]]:
    """执行共享 hub 动态租约竞争（无静态模除分片黑洞，支持溢出动态续造）及单机多车道 Portfolio 并行根切分探索。"""
    cand_er = [target_empty_rect] if target_empty_rect is not None else None
    use_dynamic_hub = cfg.shared_hub_dir is not None
    eff_num_shards = 1 if use_dynamic_hub else cfg.num_shards
    eff_shard_id = 0 if use_dynamic_hub else cfg.shard_id

    plan_kwargs: dict[str, Any] = {
        "root_k": root_k,
        "candidate_empty_rects": cand_er,
        "facility_policy": cfg.facility_policy,
        "num_shards": eff_num_shards,
        "shard_id": eff_shard_id,
        "base_seed": cfg.seed,
        "min_units_per_shard": max(1, hw.portfolio_lanes),
    }
    if _callable_accepts_kwarg(plan_root_work_units, "hub_dir"):
        plan_kwargs["hub_dir"] = cfg.shared_hub_dir
    work_units = plan_root_work_units(norm_q, **plan_kwargs)

    lane_slices = hw.lane_core_slices() if hasattr(hw, "lane_core_slices") else []

    def _build_lane_hw(lane_i: int) -> HardwareProfile:
        cores_i = (
            tuple(lane_slices[lane_i])
            if lane_i < len(lane_slices) and lane_slices[lane_i]
            else ()
        )
        n_c = len(cores_i) if cores_i else hw.cores_per_lane
        p_set = set(hw.p_cores)
        l_p = tuple(c for c in cores_i if c in p_set) or cores_i
        l_e = tuple(c for c in cores_i if c not in set(l_p))
        return HardwareProfile(
            total_cores=n_c,
            mem_gib=round(hw.mem_gib / max(1, hw.portfolio_lanes), 3),
            portfolio_lanes=1,
            subblock_pool_workers=min(n_c, hw.subblock_pool_workers),
            threads_per_leaf=min(n_c, hw.threads_per_leaf),
            allowed_cores=cores_i,
            p_cores=l_p,
            e_cores=l_e,
        )

    if (
        hw.portfolio_lanes <= 1
        or not is_multiprocess_safe_callable(sl_fn)
        or "fork" not in multiprocessing.get_all_start_methods()
    ):
        lane_hw0 = _build_lane_hw(0)
        lease_book = WorkLeaseBook(cfg.shared_hub_dir)
        owner = f"shard{cfg.shard_id}-main-pid{os.getpid()}"
        executed: list[dict[str, Any]] = []
        terminal_infeasible_single: _NodeOutcome | None = None
        saw_unavoided_root_part_infeasible = False
        unbounded_search = cfg.max_plans_per_stage is None and (
            cfg.max_recursion_depth is None or int(cfg.max_recursion_depth) > 0
        )

        def _run_single_unit(unit: RootWorkUnit, rem_now: float) -> _NodeOutcome | None:
            nonlocal terminal_infeasible_single, saw_unavoided_root_part_infeasible
            held_single_uid: str | None = unit.unit_id
            h_before = len(history)
            try:
                cfg_u = _apply_work_unit_to_config(cfg, unit, lane_hw0)
                eff_er = (
                    list(unit.empty_rect_candidate)
                    if unit.empty_rect_candidate is not None
                    else target_empty_rect
                )
                _log_progress(
                    cfg_u,
                    f"unit-start lane=0 unit={unit.unit_id[:8]} ord={unit.ordinal} "
                    f"root_k={unit.root_k} storage={unit.storage_policy_hint} "
                    f"merge={unit.allow_product_merge_hint} rect={eff_er} "
                    f"rem={rem_now:.1f}s cuts={len(lib)}",
                )
                out_u = solve_node(
                    norm_q,
                    config=cfg_u,
                    cut_library=lib,
                    deadline=deadline,
                    depth=0,
                    root_k=unit.root_k,
                    target_empty_rect=eff_er,
                    best_lower_bound=eff_lb,
                    solve_leaf_fn=sl_fn,
                    prove_relaxed_fn=pr_fn,
                    history=history,
                    hw_profile=lane_hw0,
                    witness_hub=witness_hub,
                    global_best_sync=global_sync,
                    core_ids=lane_hw0.allowed_cores or None,
                )
                lease_book.mark_completed(
                    unit.unit_id,
                    owner,
                    out_u.status,
                    proven_infeasible=bool(out_u.proven_infeasible),
                )
                held_single_uid = None
            finally:
                if held_single_uid is not None:
                    lease_book.release(held_single_uid, owner=owner)
            executed.append(
                {
                    "unit_id": unit.unit_id,
                    "ordinal": unit.ordinal,
                    "root_k": unit.root_k,
                    "storage_policy_hint": unit.storage_policy_hint,
                    "allow_product_merge_hint": unit.allow_product_merge_hint,
                    "seed_stride": unit.seed_stride,
                    "status": out_u.status,
                }
            )
            if _did_exhaust_unavoided_root_partition(history[h_before:]):
                saw_unavoided_root_part_infeasible = True
            if out_u.status == "FEASIBLE" and out_u.witness is not None:
                return out_u
            if out_u.proven_infeasible or out_u.status == "INFEASIBLE":
                terminal_infeasible_single = out_u
            return None

        for unit in work_units:
            if terminal_infeasible_single is not None:
                break
            rem = deadline - monotonic()
            if rem <= 0.0:
                break
            if not lease_book.try_acquire(unit.unit_id, owner):
                continue
            win_u = _run_single_unit(unit, rem)
            if win_u is not None:
                return win_u, executed, {os.getpid()}

        next_ord = max((int(u.ordinal) for u in work_units), default=-1) + 1
        while terminal_infeasible_single is None:
            rem = deadline - monotonic()
            if rem <= 0.0:
                break
            can_overflow = (len(executed) == 0) or (
                unbounded_search and not saw_unavoided_root_part_infeasible
            )
            if not can_overflow:
                break
            if not use_dynamic_hub and eff_num_shards > 1:
                rem_mod = (eff_shard_id - (next_ord % eff_num_shards)) % eff_num_shards
                next_ord += rem_mod
            ord_cand = next_ord
            next_ord += 1 if use_dynamic_hub else max(1, eff_num_shards)
            unit_ov = _synthesize_overflow_work_unit(
                norm_q,
                ordinal=ord_cand,
                base_seed=cfg.seed,
                root_k=root_k,
                candidate_empty_rects=cand_er,
                facility_policy=cfg.facility_policy,
            )
            if not lease_book.try_acquire(unit_ov.unit_id, owner):
                continue
            win_ov = _run_single_unit(unit_ov, rem)
            if win_ov is not None:
                return win_ov, executed, {os.getpid()}

        if terminal_infeasible_single is not None:
            return terminal_infeasible_single, executed, {os.getpid()}
        return (
            _NodeOutcome(status="UNKNOWN", proven_infeasible=False, resolved_q=norm_q),
            executed,
            {os.getpid()},
        )

    mp_ctx = multiprocessing.get_context("fork")
    tmp_root = safe_tmpdir()
    with TemporaryDirectory(prefix="portfolio-", dir=str(tmp_root)) as port_td:
        port_tmp = Path(port_td)
        hub_dir = (
            cfg.shared_hub_dir
            if cfg.shared_hub_dir is not None
            else (port_tmp / "intra_node_hub")
        )
        hub_dir.mkdir(parents=True, exist_ok=True)
        if cfg.shared_hub_dir is None:
            lib.attach_shared_hub(hub_dir, shard_id=cfg.shard_id, export_existing=True)

        active: dict[Connection, tuple[int, multiprocessing.Process]] = {}
        lane_pids: set[int] = set()
        executed_all: list[dict[str, Any]] = []
        winner_outcome: _NodeOutcome | None = None
        infeasible_outcome: _NodeOutcome | None = None

        try:
            n_lanes = max(1, int(hw.portfolio_lanes))
            for lane_i in range(n_lanes):
                r_conn, w_conn = mp_ctx.Pipe(duplex=False)
                lane_tdir = str(port_tmp / f"lane_{lane_i}")
                cfg_for_lane = copy.copy(cfg)
                cfg_for_lane.portfolio_lanes = n_lanes
                lane_hw_i = _build_lane_hw(lane_i)
                proc = mp_ctx.Process(
                    target=_portfolio_lane_worker_entry,
                    args=(
                        w_conn,
                        lane_i,
                        norm_q,
                        cfg_for_lane,
                        lane_hw_i,
                        work_units,
                        str(hub_dir),
                        str(cfg.run_dir) if cfg.run_dir is not None else None,
                        deadline,
                        root_k,
                        target_empty_rect,
                        eff_lb,
                        sl_fn,
                        pr_fn,
                        lane_tdir,
                    ),
                    daemon=False,
                )
                proc.start()
                w_conn.close()
                active[r_conn] = (lane_i, proc)
                if proc.pid is not None:
                    lane_pids.add(int(proc.pid))

            while active:
                rem_wait = max(0.0, deadline - monotonic())
                ready = wait_connections(list(active.keys()), timeout=rem_wait if rem_wait > 0.0 else 0.0)
                if not ready and monotonic() >= deadline:
                    # 再给刚完成写入管道的子进程一次零等待轮询机会
                    ready = [rc for rc in list(active.keys()) if rc.poll()]
                    if not ready:
                        break
                for r_conn in ready:
                    if r_conn not in active:
                        continue
                    lane_i, proc = active.pop(r_conn)
                    msg = None
                    try:
                        if r_conn.poll():
                            msg = r_conn.recv()
                    except EOFError:
                        msg = None
                    finally:
                        r_conn.close()
                    proc.join()
                    if proc.is_alive():
                        _terminate_process_group(proc)

                    if isinstance(msg, tuple) and len(msg) == 6:
                        tag, _, c_pid, out_obj, exec_u, lane_hist = msg
                        lane_pids.add(int(c_pid))
                        executed_all.extend(exec_u)
                        history.extend(lane_hist)
                        if tag == "feasible" and out_obj is not None:
                            winner_outcome = out_obj
                            for rem_c, (_, rem_p) in list(active.items()):
                                _terminate_process_group(rem_p)
                                rem_c.close()
                            active.clear()
                            break
                        elif tag == "infeasible" and out_obj is not None:
                            if infeasible_outcome is None or getattr(
                                out_obj, "proven_infeasible", False
                            ):
                                infeasible_outcome = out_obj
                            if getattr(out_obj, "proven_infeasible", False):
                                for rem_c, (_, rem_p) in list(active.items()):
                                    _terminate_process_group(rem_p)
                                    rem_c.close()
                                active.clear()
                                break
                        elif tag == "err":
                            raise RuntimeError(f"Portfolio 车道 {lane_i} 异常: {out_obj}")

                if winner_outcome is not None or (
                    infeasible_outcome is not None
                    and infeasible_outcome.proven_infeasible
                ):
                    break

                for r_conn, (_, proc) in list(active.items()):
                    if not proc.is_alive() and not r_conn.poll():
                        active.pop(r_conn, None)
                        r_conn.close()
                        proc.join()
        finally:
            for r_conn, (_, proc) in list(active.items()):
                _terminate_process_group(proc)
                try:
                    r_conn.close()
                except OSError:
                    pass
            active.clear()
            lib.sync_from_disk(extra_jsonl=hub_dir / "shared_cuts.jsonl")
            witness_hub.sync_from_disk(extra_jsonl=hub_dir / "shared_witnesses.jsonl")
            if cfg.shared_hub_dir is None:
                lib.shared_jsonl_path = None

    if winner_outcome is not None:
        return winner_outcome, executed_all, lane_pids
    if infeasible_outcome is not None:
        return infeasible_outcome, executed_all, lane_pids
    return (
        _NodeOutcome(status="UNKNOWN", proven_infeasible=False, resolved_q=norm_q),
        executed_all,
        lane_pids,
    )


def _manifest_unit_occupied_cells(
    manifest: dict[str, Any], *, exclude_poles: bool = True
) -> set[tuple[int, int]]:
    cells: set[tuple[int, int]] = set()
    for row in manifest.get("施工") or []:
        raw_kind = row.get("种类")
        k0 = raw_kind[0] if isinstance(raw_kind, list) and raw_kind else str(raw_kind or "")
        if exclude_poles and k0 == "供电桩":
            continue
        k_sub = (
            raw_kind[1]
            if isinstance(raw_kind, list) and len(raw_kind) >= 2 and k0 == "制造"
            else k0
        )
        pos = row.get("位置")
        if not isinstance(pos, (list, tuple)) or len(pos) != 2:
            continue
        ux, uy = int(pos[0]), int(pos[1])
        uw, uh = UNIT_SIZES.get(k_sub, (1, 1))
        for dx in range(int(uw)):
            for dy in range(int(uh)):
                cells.add((ux + dx, uy + dy))
    return cells


def _locate_culprit_leaf_index(
    leaf_bundle: Sequence[tuple[dict[str, Any], Any]],
    rep: AcceptanceReport,
) -> int | None:
    if not leaf_bundle:
        return None
    culprit_units = rep.culprit_units or []
    culprit_rects = [
        (int(r[0]), int(r[1]), int(r[2]), int(r[3]))
        for r in (rep.culprit_rects or [])
        if isinstance(r, (list, tuple)) and len(r) == 4
    ]
    jammed_rects = [
        (int(u["矩形"][0]), int(u["矩形"][1]), int(u["矩形"][2]), int(u["矩形"][3]))
        for u in culprit_units
        if bool(u.get("堵塞"))
        and isinstance(u.get("矩形"), (list, tuple))
        and len(u["矩形"]) == 4
    ]

    best_idx: int | None = None
    best_rank = (0, 0)
    for idx, (q_leaf, _w_leaf) in enumerate(leaf_bundle):
        fx, fy, fw, fh = (int(v) for v in q_leaf["框"])
        f_rect = (fx, fy, fw, fh)
        jam_hits = sum(1 for jr in jammed_rects if rects_overlap(f_rect, jr))
        tot_hits = sum(1 for cr in culprit_rects if rects_overlap(f_rect, cr))
        rank = (jam_hits, tot_hits)
        if rank > best_rank:
            best_rank = rank
            best_idx = idx

    if best_idx is not None:
        return best_idx

    # 回退：优先定位含汇流器或协议储存箱成品合流的叶块
    fallback_idx: int | None = None
    fallback_rank = (0, 0)
    for idx, (_q_leaf, w_leaf) in enumerate(leaf_bundle):
        man = getattr(w_leaf, "manifest", None) or {}
        n_mergers = 0
        n_boxes = 0
        for row in man.get("施工") or []:
            rk = row.get("种类")
            k0 = rk[0] if isinstance(rk, list) and rk else str(rk or "")
            if k0 == "汇流器":
                n_mergers += 1
            elif k0 == "协议储存箱":
                n_boxes += 1
        r_fb = (n_mergers, n_boxes)
        if r_fb > fallback_rank:
            fallback_rank = r_fb
            fallback_idx = idx
    return fallback_idx


def _attempt_dynamic_tombstone_rescue(
    *,
    resolved_q: dict[str, Any],
    leaf_bundle: Sequence[tuple[dict[str, Any], Any]],
    failed_rep: AcceptanceReport,
    resolved_er: Sequence[int] | None,
    verify_dir: Path | None,
    cfg: SolverConfig,
    hw: HardwareProfile,
    witness_hub: WitnessHub,
    sl_fn: Callable[..., Any],
    deadline: float,
    history: list[dict[str, Any]],
    certify_fn: Callable[..., AcceptanceReport] = certify_full_factory,
) -> tuple[Any | None, AcceptanceReport | None]:
    """动态验收失败四步墓碑抢救闭环：定位肇事叶 -> WitnessHub 墓碑驱逐（0 永久割）-> 钉口 + allow_product_merge=False 原地重解 -> 复验整厂。"""
    bad_idx = _locate_culprit_leaf_index(leaf_bundle, failed_rep)
    if bad_idx is None:
        return None, None

    q_bad, w_bad = leaf_bundle[bad_idx]
    evicted_wid = witness_hub.evict_matching_witness(
        q_bad,
        w_bad,
        reason="dynamic_certification_failed",
        coords=failed_rep.culprit_rects,
        shard_id=cfg.shard_id,
    )
    history.append(
        {
            "event": "tombstone_evicted",
            "leaf_index": bad_idx,
            "frame": list(q_bad["框"]),
            "witness_id": evicted_wid,
            "culprit_rects": list(failed_rep.culprit_rects),
        }
    )

    rem = deadline - monotonic()
    if rem <= 0.0:
        return None, None

    # 保持其余 N-1 个健康兄弟叶见证与全部跨缝口位不动，对肇事叶钉口 + allow_product_merge=False + 屏蔽冲突框外桩
    q_rescue = _pin_contract_to_witness(q_bad, w_bad)
    br_rescue = dict(q_rescue.get("边界规则") or {})
    br_rescue["allow_product_merge"] = False
    q_rescue["边界规则"] = br_rescue

    healthy_non_pole_occ: set[tuple[int, int]] = set()
    for j_idx, (_q_sib, w_sib) in enumerate(leaf_bundle):
        if j_idx == bad_idx:
            continue
        pole_cells = {
            (int(px) + dx, int(py) + dy)
            for px, py in (getattr(w_sib, "poles", None) or [])
            for dx in (0, 1)
            for dy in (0, 1)
        }
        sib_occ = set(getattr(w_sib, "occupied_cells", None) or set()) - pole_cells
        if not sib_occ and getattr(w_sib, "manifest", None):
            sib_occ = _manifest_unit_occupied_cells(w_sib.manifest, exclude_poles=True)
        healthy_non_pole_occ |= sib_occ

    w_root, h_root = (int(v) for v in resolved_q.get("根框", [_FULL_ROOT_SPAN, _FULL_ROOT_SPAN]))
    bx, by, bw, bh = (int(v) for v in q_rescue["框"])
    pw_rescue = dict(q_rescue.get("供电") or {})
    forb_poles = {
        (int(p[0]), int(p[1])) for p in (pw_rescue.get("forbidden_poles") or [])
    }
    for px in range(max(0, bx - 1), min(w_root - 1, bx + bw)):
        for py in range(max(0, by - 1), min(h_root - 1, by + bh)):
            if not (bx <= px and px + 2 <= bx + bw and by <= py and py + 2 <= by + bh):
                footprint = {(px, py), (px + 1, py), (px, py + 1), (px + 1, py + 1)}
                if footprint & healthy_non_pole_occ:
                    forb_poles.add((px, py))
    pw_rescue["forbidden_poles"] = [[px, py] for px, py in sorted(forb_poles)]
    q_rescue["供电"] = pw_rescue

    rescue_lr = _call_leaf_solver(
        sl_fn,
        q_rescue,
        rem,
        max_witnesses=1,
        workers=hw.total_cores,
        seed=cfg.seed + bad_idx + 1,
        core_ids=hw.allowed_cores or None,
    )
    if rescue_lr.status != "FEASIBLE" or not getattr(rescue_lr, "witnesses", None):
        history.append(
            {
                "event": "tombstone_inplace_releaf_unsolved",
                "leaf_index": bad_idx,
                "status": getattr(rescue_lr, "status", "UNKNOWN"),
            }
        )
        return None, None

    w_new = rescue_lr.witnesses[0]
    witness_hub.publish_witness(q_rescue, w_new)

    rescued_qs = [
        (q_rescue if idx == bad_idx else q_item)
        for idx, (q_item, _w_item) in enumerate(leaf_bundle)
    ]
    rescued_ws = [
        (_clone_witness_without_bundle(w_new) if idx == bad_idx else _clone_witness_without_bundle(w_item))
        for idx, (_q_item, w_item) in enumerate(leaf_bundle)
    ]

    if len(rescued_qs) == 1:
        rescued_parent_wit = w_new
    else:
        links, outer_entries = extract_internal_links(rescued_qs)
        surv_poles, pole_confs = resolve_poles_min_cover_cpsat(
            resolved_q,
            rescued_qs,
            rescued_ws,
            budget_s=max(0.0, deadline - monotonic()),
        )
        if surv_poles is None or pole_confs:
            history.append(
                {
                    "event": "tombstone_inplace_pole_conflict",
                    "leaf_index": bad_idx,
                    "conflicts": len(pole_confs),
                }
            )
            return None, None
        rescued_parent_wit = merge_witnesses_to_parent(
            resolved_q,
            rescued_qs,
            rescued_ws,
            links,
            outer_entries,
            surv_poles,
        )

    new_bundle = list(zip(rescued_qs, rescued_ws))
    setattr(rescued_parent_wit, "_leaf_bundle", new_bundle)

    rep_rescued = certify_fn(
        rescued_parent_wit.manifest,
        target_empty_rect=list(resolved_er) if resolved_er is not None else None,
        out_dir=verify_dir,
        workers=cfg.workers,
    )
    history.append(
        {
            "event": (
                "tombstone_inplace_rescue_succeeded"
                if rep_rescued.passed
                else "tombstone_inplace_rescue_recert_failed"
            ),
            "leaf_index": bad_idx,
            "passed": rep_rescued.passed,
            "score": list(rep_rescued.score),
        }
    )
    if rep_rescued.passed:
        return rescued_parent_wit, rep_rescued
    return None, rep_rescued


def solve_contract(
    q: dict[str, Any],
    *,
    config: SolverConfig | None = None,
    cut_library: CutLibrary | None = None,
    budget_s: float = 30,
    root_k: int | None = None,
    target_empty_rect: Sequence[int] | None = None,
    best_lower_bound: tuple[int, int] = (0, 0),
    solve_leaf_fn: Callable[..., Any] | None = None,
    prove_relaxed_fn: Callable[..., bool] | None = None,
    certify_factory_fn: Callable[..., AcceptanceReport] | None = None,
    _checkpoint_managed_externally: bool = False,
) -> SolveResult:
    """对任意统一契约 q 执行零魔数统一节点树求解、权威认证、四步墓碑抢救及 L=(0,0) 保底后持续抬升。"""
    cfg = config or SolverConfig()
    norm_q = normalize_contract(q)
    validate_subblock_contract(norm_q)
    cert_fn = certify_factory_fn or certify_full_factory

    ckpt: RunCheckpoint | None = None
    owns_lib = False
    if cfg.run_dir is not None and not _checkpoint_managed_externally:
        ckpt = RunCheckpoint(cfg.run_dir, resume=cfg.resume)
        if cut_library is None:
            lib = CutLibrary.from_run_dir(
                cfg.run_dir,
                resume=cfg.resume,
                shared_hub_dir=cfg.shared_hub_dir,
                shard_id=cfg.shard_id,
            )
            owns_lib = True
        else:
            lib = cut_library
    else:
        if cut_library is not None:
            lib = cut_library
        else:
            lib = CutLibrary(
                shared_jsonl_path=(
                    (cfg.shared_hub_dir / "shared_cuts.jsonl")
                    if cfg.shared_hub_dir is not None
                    else None
                ),
                shard_id=cfg.shard_id,
            )
            owns_lib = True

    if cfg.log_progress:
        lib.log_stderr = True
    if cfg.shared_hub_dir is not None and lib.shared_jsonl_path is None:
        lib.attach_shared_hub(cfg.shared_hub_dir, shard_id=cfg.shard_id)

    witness_hub = WitnessHub.from_dirs(
        run_dir=cfg.run_dir,
        shared_hub_dir=cfg.shared_hub_dir,
        resume=cfg.resume,
        shard_id=cfg.shard_id,
    )
    global_sync = GlobalBestSync(cfg.shared_hub_dir, shard_id=cfg.shard_id)

    try:
        q_key = canonical_digest(
            {
                "q": norm_q,
                "root_k": root_k,
                "target_empty_rect": (
                    list(target_empty_rect) if target_empty_rect is not None else None
                ),
                "verify_full_dynamic": cfg.verify_full_dynamic,
                "optimize_empty_rect": cfg.optimize_empty_rect,
                "stop_on_first_certified": cfg.stop_on_first_certified,
                "shard_id": cfg.shard_id,
                "num_shards": cfg.num_shards,
            }
        )
        is_219_req = _is_full_219_factory(norm_q)
        eff_er = (
            [int(v) for v in target_empty_rect]
            if target_empty_rect is not None
            else (list(norm_q["空地"][0]) if norm_q.get("空地") else None)
        )
        is_fixed_4tuple_er = eff_er is not None and len(eff_er) == 4
        area_ub_219 = (
            _FULL_ROOT_SPAN * _FULL_ROOT_SPAN
            - compute_true_net_free(norm_q)["occupied_lb"]
            if is_219_req
            else 0
        )
        want_219_climb = (
            is_219_req
            and cfg.verify_full_dynamic
            and (not cfg.stop_on_first_certified)
            and (cfg.optimize_empty_rect or not is_fixed_4tuple_er)
        )

        if ckpt is not None and cfg.resume:
            prev_rec = ckpt.state.get("completed_contracts", {}).get(q_key)
            saved_ckpt_L = tuple(int(x) for x in ckpt.state.get("incumbent_L", [0, 0]))
            if isinstance(prev_rec, dict):
                if (
                    prev_rec.get("status") == "FEASIBLE"
                    and (not want_219_climb or saved_ckpt_L[0] >= area_ub_219)
                    and (
                        not (is_219_req and cfg.verify_full_dynamic)
                        or prev_rec.get("certified") is True
                    )
                ):
                    restored = ckpt.load_best_result(total_cuts=len(lib))
                    if restored is not None:
                        return restored
                if prev_rec.get("proven_infeasible") is True:
                    return SolveResult(
                        status="INFEASIBLE",
                        proven_infeasible=True,
                        resolved_q=norm_q,
                        elapsed_s=0.0,
                        history=[{"event": "resumed_infeasible_from_checkpoint"}],
                        stats={"resumed_from_checkpoint": True, "total_cuts": len(lib)},
                    )

        cuts_start = len(lib)
        start_t = monotonic()
        deadline = start_t + max(0.0, float(budget_s))

        eff_lb = (int(best_lower_bound[0]), int(best_lower_bound[1]))
        best_certified_res: SolveResult | None = None
        if ckpt is not None and cfg.resume and ckpt.state.get("incumbent_certified") is True:
            saved_L = tuple(int(x) for x in ckpt.state.get("incumbent_L", [0, 0]))
            if is_strictly_better_score(saved_L, eff_lb):
                eff_lb = (int(saved_L[0]), int(saved_L[1]))
            restored_cert = ckpt.load_best_result(total_cuts=len(lib))
            if restored_cert is not None and restored_cert.certified:
                best_certified_res = restored_cert
        g_L = global_sync.read_global_best_L()
        if is_strictly_better_score(g_L, eff_lb):
            eff_lb = g_L
        if (
            is_fixed_4tuple_er
            and not cfg.optimize_empty_rect
            and eff_lb[0] > 0
        ):
            assert eff_er is not None
            sc_fixed = _empty_rect_score_any(eff_er)
            if can_prune_by_bound(sc_fixed[0], sc_fixed[1], eff_lb):
                return SolveResult(
                    status="INFEASIBLE",
                    proven_infeasible=False,
                    resolved_q=norm_q,
                    elapsed_s=monotonic() - start_t,
                    stats={"pruned_by_lower_bound": True, "incumbent_L": list(eff_lb)},
                )

        sl_fn, pr_fn = _resolve_leaf_engines(solve_leaf_fn, prove_relaxed_fn)
        history: list[dict[str, Any]] = []
        total_machines_root = sum(int(v) for v in (norm_q.get("规格") or {}).values())
        want_portfolio = (
            (is_219_req or total_machines_root > C_LEAF_MAX)
            and is_multiprocess_safe_callable(sl_fn)
        )
        hw = cfg.build_hardware_profile(
            target_m=(
                int(root_k)
                if (root_k is not None and int(root_k) >= 2)
                else _DEFAULT_MAX_SLOTS
            ),
            enable_portfolio=(want_portfolio or cfg.portfolio_lanes is not None),
        )
        sharded_units_executed: list[dict[str, Any]] = []
        portfolio_pids: set[int] = set()
        use_sharded_or_portfolio = (
            (cfg.shared_hub_dir is not None or cfg.num_shards > 1 or hw.portfolio_lanes > 1)
            and (is_219_req or total_machines_root > C_LEAF_MAX)
        )

        outer_round = 0
        last_failed_res: SolveResult | None = None

        while True:
            outer_round += 1
            if monotonic() >= deadline and outer_round > 1:
                break

            hot_g_L = global_sync.read_global_best_L()
            if is_strictly_better_score(hot_g_L, eff_lb):
                eff_lb = hot_g_L

            round_cfg = copy.copy(cfg)
            round_cfg.seed = int(cfg.seed + (outer_round - 1) * 101)
            round_er = eff_er

            if is_219_req:
                if eff_lb == (0, 0):
                    # L=(0,0) 时强制先拿自由 [6,6]（或指定框）首张认证保底图，绝不跳大框！
                    round_cfg.optimize_empty_rect = False
                else:
                    can_climb = want_219_climb and (eff_lb[0] < area_ub_219)
                    if best_certified_res is not None and not can_climb:
                        break
                    if can_climb:
                        round_cfg.optimize_empty_rect = True
                        if is_fixed_4tuple_er and cfg.optimize_empty_rect:
                            round_er = [6, 6]

            if use_sharded_or_portfolio:
                outcome, exec_u, p_pids = _run_sharded_or_portfolio_root(
                    norm_q,
                    cfg=round_cfg,
                    hw=hw,
                    lib=lib,
                    witness_hub=witness_hub,
                    global_sync=global_sync,
                    deadline=deadline,
                    root_k=root_k,
                    target_empty_rect=round_er,
                    eff_lb=eff_lb,
                    sl_fn=sl_fn,
                    pr_fn=pr_fn,
                    history=history,
                )
                sharded_units_executed.extend(exec_u)
                portfolio_pids |= p_pids
            else:
                _log_progress(
                    round_cfg,
                    f"unit-start direct round={outer_round} root_k={root_k} rect={round_er} "
                    f"opt_er={round_cfg.optimize_empty_rect} L={list(eff_lb)} "
                    f"cores={hw.total_cores} rem={deadline - monotonic():.1f}s cuts={len(lib)}",
                )
                outcome = solve_node(
                    norm_q,
                    config=round_cfg,
                    cut_library=lib,
                    deadline=deadline,
                    depth=0,
                    root_k=root_k,
                    target_empty_rect=round_er,
                    best_lower_bound=eff_lb,
                    solve_leaf_fn=sl_fn,
                    prove_relaxed_fn=pr_fn,
                    history=history,
                    hw_profile=hw,
                    witness_hub=witness_hub,
                    global_best_sync=global_sync,
                    core_ids=hw.allowed_cores or None,
                )

            if outcome.status != "FEASIBLE" or outcome.witness is None:
                if best_certified_res is not None:
                    break
                cuts_delta = len(lib) - cuts_start
                res_out = SolveResult(
                    status=outcome.status,
                    proven_infeasible=outcome.proven_infeasible,
                    resolved_q=outcome.resolved_q or norm_q,
                    cuts_recorded=cuts_delta,
                    elapsed_s=monotonic() - start_t,
                    history=history,
                    stats={
                        "total_cuts": len(lib),
                        "witness_hub_total": len(witness_hub),
                        "witness_hub_hits": witness_hub.stats["lookup_hits"],
                        "hardware": hw.to_dict(),
                        "shard_id": cfg.shard_id,
                        "num_shards": cfg.num_shards,
                        "work_units": sharded_units_executed,
                        "portfolio_pids": sorted(portfolio_pids),
                    },
                )
                if ckpt is not None:
                    ckpt.state.setdefault("completed_contracts", {})[q_key] = {
                        "status": res_out.status,
                        "proven_infeasible": res_out.proven_infeasible,
                        "certified": False,
                        "budget_s": float(budget_s),
                    }
                    ckpt.state["total_cuts"] = len(lib)
                    ckpt.save_state()
                    ckpt.append_progress(
                        {
                            "phase": "solve_contract",
                            "frame": norm_q["框"],
                            "status": res_out.status,
                            "proven_infeasible": res_out.proven_infeasible,
                            "cuts_recorded": cuts_delta,
                            "total_cuts": len(lib),
                            "elapsed_s": round(res_out.elapsed_s, 3),
                        }
                    )
                return res_out

            resolved_q = outcome.resolved_q or norm_q
            cur_wit = outcome.witness
            manifest = cur_wit.manifest
            resolved_er = (
                list(resolved_q["空地"][0]) if resolved_q.get("空地") else round_er
            )
            is_219 = _is_full_219_factory(resolved_q)
            verify_dir = (
                (cfg.out_dir / "verify")
                if (ckpt is not None and cfg.out_dir is not None)
                else cfg.out_dir
            )

            if not (is_219 and cfg.verify_full_dynamic):
                is_closed = len(resolved_q.get("过界带") or []) == 0
                allow_outer = (
                    str((resolved_q.get("供电") or {}).get("mode", ""))
                    != "self_contained"
                )
                rep = run_simulator_check(
                    manifest,
                    zero_step=is_closed,
                    frame=resolved_q["框"],
                    target_empty_rect=resolved_er,
                    extra_reserves=resolved_q.get("空地") or [],
                    allow_outer_poles=allow_outer,
                    out_dir=verify_dir,
                )
                cuts_delta = len(lib) - cuts_start
                if not rep.passed:
                    final_res = SolveResult(
                        status="CERTIFICATION_FAILED",
                        witness=cur_wit,
                        manifest=manifest,
                        resolved_q=resolved_q,
                        report=rep,
                        certified=False,
                        best_score=(0, 0),
                        cuts_recorded=cuts_delta,
                        elapsed_s=monotonic() - start_t,
                        history=history,
                        stats={"total_cuts": len(lib)},
                    )
                else:
                    sub_certified = not is_219
                    final_res = SolveResult(
                        status="FEASIBLE",
                        witness=cur_wit,
                        manifest=manifest,
                        resolved_q=resolved_q,
                        report=rep,
                        certified=sub_certified,
                        best_score=rep.score if sub_certified else (0, 0),
                        verified_empty_rect=rep.verified_empty_rect,
                        cuts_recorded=cuts_delta,
                        elapsed_s=monotonic() - start_t,
                        history=history,
                        stats={"total_cuts": len(lib)},
                    )
                best_certified_res = final_res
                break

            # 219 整厂全套静态 + 三进程并发动态认证 + 四步墓碑抢救闭环
            rep = cert_fn(
                manifest,
                target_empty_rect=resolved_er,
                out_dir=verify_dir,
                workers=cfg.workers,
            )
            if not rep.passed and rep.static_zero_ok and monotonic() < deadline:
                cur_bundle = (
                    outcome.leaf_bundle
                    or getattr(cur_wit, "_leaf_bundle", None)
                    or [(resolved_q, _clone_witness_without_bundle(cur_wit))]
                )
                rescued_wit, rescued_rep = _attempt_dynamic_tombstone_rescue(
                    resolved_q=resolved_q,
                    leaf_bundle=cur_bundle,
                    failed_rep=rep,
                    resolved_er=resolved_er,
                    verify_dir=verify_dir,
                    cfg=round_cfg,
                    hw=hw,
                    witness_hub=witness_hub,
                    sl_fn=sl_fn,
                    deadline=deadline,
                    history=history,
                    certify_fn=cert_fn,
                )
                if rescued_rep is not None:
                    rep = rescued_rep
                if rescued_wit is not None and rep.passed:
                    cur_wit = rescued_wit
                    manifest = rescued_wit.manifest

            cuts_delta = len(lib) - cuts_start
            if not rep.passed:
                last_failed_res = SolveResult(
                    status="CERTIFICATION_FAILED",
                    witness=cur_wit,
                    manifest=manifest,
                    resolved_q=resolved_q,
                    report=rep,
                    certified=False,
                    best_score=(0, 0),
                    verified_empty_rect=None,
                    cuts_recorded=cuts_delta,
                    elapsed_s=monotonic() - start_t,
                    history=history,
                    stats={"total_cuts": len(lib)},
                )
                if monotonic() < deadline:
                    history.append(
                        {
                            "event": "tombstone_rescue_retry_next_round",
                            "round": outer_round,
                        }
                    )
                    continue
                break

            cert_res = SolveResult(
                status="FEASIBLE",
                witness=cur_wit,
                manifest=manifest,
                resolved_q=resolved_q,
                report=rep,
                certified=True,
                best_score=rep.score,
                verified_empty_rect=rep.verified_empty_rect,
                cuts_recorded=cuts_delta,
                elapsed_s=monotonic() - start_t,
                history=history,
                stats={"total_cuts": len(lib)},
            )
            if best_certified_res is None or is_strictly_better_score(
                cert_res.best_score, best_certified_res.best_score
            ):
                best_certified_res = cert_res
            if is_strictly_better_score(cert_res.best_score, eff_lb):
                eff_lb = cert_res.best_score

            global_sync.publish_global_best(
                cert_res.best_score,
                cert_res.verified_empty_rect,
                certified=True,
                shard_id=cfg.shard_id,
            )
            if ckpt is not None:
                ckpt.save_best_bundle(cert_res, tag=f"round_{outer_round}")
                cur_ckpt_L = tuple(int(x) for x in ckpt.state.get("incumbent_L", [0, 0]))
                if is_strictly_better_score(cert_res.best_score, cur_ckpt_L):
                    ckpt.state["incumbent_L"] = [
                        cert_res.best_score[0],
                        cert_res.best_score[1],
                    ]
                    ckpt.state["incumbent_certified"] = True
                    ckpt.state["best_empty_rect"] = cert_res.verified_empty_rect
                    ckpt.save_state()

            history.append(
                {
                    "event": "certified_incumbent_updated",
                    "round": outer_round,
                    "incumbent_L": list(eff_lb),
                    "verified_empty_rect": cert_res.verified_empty_rect,
                }
            )

            if (
                not want_219_climb
                or eff_lb[0] >= area_ub_219
                or monotonic() >= deadline
            ):
                break

        final_out = best_certified_res if best_certified_res is not None else last_failed_res
        if final_out is None:
            final_out = SolveResult(
                status="UNKNOWN",
                proven_infeasible=False,
                resolved_q=norm_q,
                cuts_recorded=len(lib) - cuts_start,
                elapsed_s=monotonic() - start_t,
                history=history,
                stats={"total_cuts": len(lib)},
            )
        final_out.cuts_recorded = len(lib) - cuts_start
        final_out.elapsed_s = monotonic() - start_t
        final_out.stats.update(
            {
                "total_cuts": len(lib),
                "witness_hub_total": len(witness_hub),
                "witness_hub_hits": witness_hub.stats["lookup_hits"],
                "tombstones_total": len(witness_hub.tombstoned_ids),
                "hardware": hw.to_dict(),
                "shard_id": cfg.shard_id,
                "num_shards": cfg.num_shards,
                "work_units": sharded_units_executed,
                "portfolio_pids": sorted(portfolio_pids),
            }
        )

        if ckpt is not None:
            if final_out.status == "FEASIBLE" and (
                not (is_219_req and cfg.verify_full_dynamic) or final_out.certified
            ):
                ckpt.save_best_bundle(final_out, tag="single_contract")
                if is_219_req and final_out.certified:
                    cur_L = tuple(int(x) for x in ckpt.state.get("incumbent_L", [0, 0]))
                    if is_strictly_better_score(final_out.best_score, cur_L):
                        ckpt.state["incumbent_L"] = [
                            final_out.best_score[0],
                            final_out.best_score[1],
                        ]
                        ckpt.state["incumbent_certified"] = True
                        ckpt.state["best_empty_rect"] = final_out.verified_empty_rect
            ckpt.state.setdefault("completed_contracts", {})[q_key] = {
                "status": final_out.status,
                "proven_infeasible": False,
                "certified": final_out.certified,
                "score": list(final_out.best_score),
                "budget_s": float(budget_s),
            }
            ckpt.state["total_cuts"] = len(lib)
            ckpt.save_state()
            ckpt.append_progress(
                {
                    "phase": "solve_contract",
                    "frame": (final_out.resolved_q or norm_q)["框"],
                    "status": final_out.status,
                    "certified": final_out.certified,
                    "score": list(final_out.best_score),
                    "cuts_recorded": final_out.cuts_recorded,
                    "total_cuts": len(lib),
                    "elapsed_s": round(final_out.elapsed_s, 3),
                }
            )
        return final_out
    finally:
        if owns_lib:
            lib.close()


def scan_44_widths(
    *,
    start_w: int = 36,
    min_w: int = 27,
    height: int = 36,
    config: SolverConfig | None = None,
    cut_library: CutLibrary | None = None,
    per_width_budget_s: float = 30,
    root_k: int | None = None,
    solve_leaf_fn: Callable[..., Any] | None = None,
    prove_relaxed_fn: Callable[..., bool] | None = None,
) -> dict[str, Any]:
    """扫描 44 台钢块基准题宽度序列（全序列共享同一 CutLibrary，原生支持 --run-dir / --resume 断点续跑）。"""
    cfg = config or SolverConfig()
    ckpt = RunCheckpoint(cfg.run_dir, resume=cfg.resume) if cfg.run_dir is not None else None
    owns_lib = False
    if cut_library is not None:
        lib = cut_library
    elif cfg.run_dir is not None:
        lib = CutLibrary.from_run_dir(
            cfg.run_dir,
            resume=cfg.resume,
            shared_hub_dir=cfg.shared_hub_dir,
            shard_id=cfg.shard_id,
        )
        owns_lib = True
    else:
        lib = CutLibrary(
            shared_jsonl_path=(
                (cfg.shared_hub_dir / "shared_cuts.jsonl")
                if cfg.shared_hub_dir is not None
                else None
            ),
            shard_id=cfg.shard_id,
        )
        owns_lib = True

    try:
        records: list[dict[str, Any]] = []
        best_feasible_w: int | None = None
        completed_map: dict[str, dict[str, Any]] = {}
        if ckpt is not None and cfg.resume:
            if ckpt.state.get("best_width_44") is not None:
                best_feasible_w = int(ckpt.state["best_width_44"])
            completed_map = dict(ckpt.state.get("completed_widths") or {})

        step = -1 if start_w >= min_w else 1
        for w in range(int(start_w), int(min_w) + step, step):
            w_key = str(w)
            prev = completed_map.get(w_key)
            if prev is not None and (
                prev.get("status") == "FEASIBLE"
                or prev.get("proven_infeasible") is True
                or (
                    int(prev.get("seed", cfg.seed)) == int(cfg.seed)
                    and float(per_width_budget_s) <= float(prev.get("budget_s", 0.0))
                )
            ):
                if prev.get("status") == "FEASIBLE":
                    best_feasible_w = (
                        w if best_feasible_w is None else min(best_feasible_w, w)
                    )
                records.append(
                    {
                        "width": w,
                        "height": height,
                        "status": prev["status"],
                        "proven_infeasible": bool(prev.get("proven_infeasible", False)),
                        "elapsed_s": float(prev.get("elapsed_s", 0.0)),
                        "total_cuts": len(lib),
                        "resumed": True,
                    }
                )
                continue

            q = make_problem(
                "44",
                width=w,
                height=height,
                facility_policy=cfg.facility_policy,
                power_policy=cfg.power_policy,
                interface_policy=cfg.interface_policy,
                direct_mode=cfg.direct_mode,
                allow_boundary_bridge=cfg.allow_boundary_bridge,
            )
            sub_cfg = copy.copy(cfg)
            if cfg.run_dir is not None:
                sub_cfg.out_dir = cfg.run_dir / "rounds" / f"w{w}"
            res = solve_contract(
                q,
                config=sub_cfg,
                cut_library=lib,
                budget_s=per_width_budget_s,
                root_k=root_k,
                solve_leaf_fn=solve_leaf_fn,
                prove_relaxed_fn=prove_relaxed_fn,
                _checkpoint_managed_externally=True,
            )
            is_new_best = False
            if res.status == "FEASIBLE":
                if best_feasible_w is None or w < best_feasible_w:
                    best_feasible_w = w
                    is_new_best = True

            row_rec = {
                "width": w,
                "height": height,
                "status": res.status,
                "proven_infeasible": res.proven_infeasible,
                "elapsed_s": round(res.elapsed_s, 3),
                "total_cuts": len(lib),
                "resumed": False,
            }
            records.append(row_rec)

            if ckpt is not None:
                if is_new_best:
                    ckpt.save_best_bundle(res, tag=f"44_w{w}", width_44=w)
                ckpt.state.setdefault("completed_widths", {})[w_key] = {
                    "status": res.status,
                    "proven_infeasible": res.proven_infeasible,
                    "certified": res.certified,
                    "budget_s": float(per_width_budget_s),
                    "elapsed_s": round(res.elapsed_s, 3),
                    "seed": int(cfg.seed),
                }
                ckpt.state["best_width_44"] = best_feasible_w
                ckpt.state["total_cuts"] = len(lib)
                ckpt.save_state()
                ckpt.append_progress(
                    {
                        "phase": "scan_44_width",
                        "width": w,
                        "height": height,
                        "status": res.status,
                        "proven_infeasible": res.proven_infeasible,
                        "certified": res.certified,
                        "budget_s": float(per_width_budget_s),
                        "seed": int(cfg.seed),
                        "best_feasible_width": best_feasible_w,
                        "total_cuts": len(lib),
                        "elapsed_s": round(res.elapsed_s, 3),
                    }
                )

        return {
            "best_feasible_width": best_feasible_w,
            "total_cuts": len(lib),
            "records": records,
        }
    finally:
        if owns_lib:
            lib.close()


def optimize_219_empty_rect(
    *,
    candidate_rects: Sequence[Sequence[int]],
    config: SolverConfig | None = None,
    cut_library: CutLibrary | None = None,
    per_candidate_budget_s: float = 120,
    root_k: int | None = None,
    initial_lower_bound: tuple[int, int] = (0, 0),
    solve_leaf_fn: Callable[..., Any] | None = None,
    prove_relaxed_fn: Callable[..., bool] | None = None,
) -> tuple[tuple[int, int], SolveResult | None, list[dict[str, Any]]]:
    """在候选目标空矩形序列（支持 [W,H] 2 元组自由选址与 [X,Y,W,H] 4 元组）上按 (面积, 短边) 词典序寻优。"""
    cfg = config or SolverConfig(verify_full_dynamic=True)
    ckpt = RunCheckpoint(cfg.run_dir, resume=cfg.resume) if cfg.run_dir is not None else None
    owns_lib = False
    if cut_library is not None:
        lib = cut_library
    elif cfg.run_dir is not None:
        lib = CutLibrary.from_run_dir(
            cfg.run_dir,
            resume=cfg.resume,
            shared_hub_dir=cfg.shared_hub_dir,
            shard_id=cfg.shard_id,
        )
        owns_lib = True
    else:
        lib = CutLibrary(
            shared_jsonl_path=(
                (cfg.shared_hub_dir / "shared_cuts.jsonl")
                if cfg.shared_hub_dir is not None
                else None
            ),
            shard_id=cfg.shard_id,
        )
        owns_lib = True
    global_sync = GlobalBestSync(cfg.shared_hub_dir, shard_id=cfg.shard_id)

    try:
        incumbent_L = (int(initial_lower_bound[0]), int(initial_lower_bound[1]))
        best_result: SolveResult | None = None
        completed_cands: dict[str, dict[str, Any]] = {}

        if ckpt is not None and cfg.resume:
            completed_cands = dict(ckpt.state.get("completed_candidates") or {})
            if ckpt.state.get("incumbent_certified") is True:
                saved_L = tuple(int(x) for x in ckpt.state.get("incumbent_L", [0, 0]))
                if is_strictly_better_score(saved_L, incumbent_L):
                    incumbent_L = (int(saved_L[0]), int(saved_L[1]))
                    restored_best = ckpt.load_best_result(total_cuts=len(lib))
                    if restored_best is not None and restored_best.certified:
                        best_result = restored_best

        trace: list[dict[str, Any]] = []
        for idx, er in enumerate(candidate_rects):
            er_list = [int(v) for v in er]
            if len(er_list) not in (2, 4):
                raise ValueError(f"候选空矩形须为 [W,H] 或 [X,Y,W,H]，收到: {er_list}")
            r_key = ",".join(str(v) for v in er_list)
            cand_score = _empty_rect_score_any(er_list)
            rw, rh = (er_list[0], er_list[1]) if len(er_list) == 2 else (er_list[2], er_list[3])

            prev = completed_cands.get(r_key)
            if prev is not None and (
                (prev.get("status") == "FEASIBLE" and prev.get("certified") is True)
                or prev.get("proven_infeasible") is True
                or (
                    int(prev.get("seed", cfg.seed)) == int(cfg.seed)
                    and float(per_candidate_budget_s) <= float(prev.get("budget_s", 0.0))
                )
            ):
                trace.append(
                    {
                        "rect": er_list,
                        "status": prev["status"],
                        "certified": bool(prev.get("certified", False)),
                        "score": list(prev.get("score", [0, 0])),
                        "action": "resumed_skip",
                        "incumbent_L": list(incumbent_L),
                    }
                )
                continue

            hot_L = global_sync.read_global_best_L()
            if is_strictly_better_score(hot_L, incumbent_L):
                incumbent_L = hot_L
            if can_prune_by_bound(cand_score[0], cand_score[1], incumbent_L):
                trace.append(
                    {
                        "rect": er_list,
                        "cand_score": list(cand_score),
                        "action": "pruned_by_L",
                        "incumbent_L": list(incumbent_L),
                    }
                )
                continue

            q = make_problem(
                "219",
                facility_policy=cfg.facility_policy,
                power_policy=cfg.power_policy,
                interface_policy=cfg.interface_policy,
                direct_mode=cfg.direct_mode,
                allow_boundary_bridge=cfg.allow_boundary_bridge,
                empty_rect=er_list,
            )
            sub_cfg = copy.copy(cfg)
            sub_cfg.optimize_empty_rect = False
            sub_cfg.stop_on_first_certified = True
            if cfg.run_dir is not None:
                sub_cfg.out_dir = cfg.run_dir / "rounds" / f"cand_{idx}_{rw}x{rh}"

            res = solve_contract(
                q,
                config=sub_cfg,
                cut_library=lib,
                budget_s=per_candidate_budget_s,
                root_k=root_k,
                target_empty_rect=er_list,
                best_lower_bound=incumbent_L,
                solve_leaf_fn=solve_leaf_fn,
                prove_relaxed_fn=prove_relaxed_fn,
                _checkpoint_managed_externally=True,
            )

            updated = False
            if (
                res.status == "FEASIBLE"
                and res.certified
                and is_strictly_better_score(res.best_score, incumbent_L)
            ):
                incumbent_L = res.best_score
                best_result = res
                updated = True
                global_sync.publish_global_best(
                    incumbent_L,
                    res.verified_empty_rect or er_list,
                    certified=True,
                    shard_id=cfg.shard_id,
                )

            if ckpt is not None:
                if updated:
                    ckpt.save_best_bundle(res, tag=f"219_{r_key}")
                    ckpt.state["incumbent_L"] = [incumbent_L[0], incumbent_L[1]]
                    ckpt.state["incumbent_certified"] = True
                    ckpt.state["best_empty_rect"] = res.verified_empty_rect or er_list
                ckpt.state.setdefault("completed_candidates", {})[r_key] = {
                    "rect": er_list,
                    "status": res.status,
                    "proven_infeasible": res.proven_infeasible,
                    "certified": res.certified,
                    "score": list(res.best_score),
                    "budget_s": float(per_candidate_budget_s),
                    "seed": int(cfg.seed),
                }
                ckpt.state["total_cuts"] = len(lib)
                ckpt.save_state()
                ckpt.append_progress(
                    {
                        "phase": "optimize_219_candidate",
                        "rect_key": r_key,
                        "rect": er_list,
                        "status": res.status,
                        "proven_infeasible": res.proven_infeasible,
                        "certified": res.certified,
                        "score": list(res.best_score),
                        "updated_L": updated,
                        "incumbent_L": list(incumbent_L),
                        "budget_s": float(per_candidate_budget_s),
                        "seed": int(cfg.seed),
                        "total_cuts": len(lib),
                        "elapsed_s": round(res.elapsed_s, 3),
                    }
                )

            _log_progress(
                cfg,
                f"candidate-done rect={er_list} status={res.status} "
                f"certified={res.certified} L={list(incumbent_L)} "
                f"cuts={len(lib)} elapsed={res.elapsed_s:.2f}s",
            )
            trace.append(
                {
                    "rect": er_list,
                    "status": res.status,
                    "certified": res.certified,
                    "score": list(res.best_score),
                    "updated_L": updated,
                    "incumbent_L": list(incumbent_L),
                }
            )

        return incumbent_L, best_result, trace
    finally:
        if owns_lib:
            lib.close()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="重写.solver",
        description="零魔数统一节点树 LBBD 分块求解器（Exact L1+ 门禁 + E3 竞速叶层 + K_max=8 可选槽位 + 两层 Luby 调度）",
    )
    src = parser.add_mutually_exclusive_group(required=False)
    src.add_argument(
        "--case",
        choices=("18", "24", "44", "219"),
        default="18",
        help="标准基准题编号（默认: 18）",
    )
    src.add_argument(
        "--contract",
        type=Path,
        default=None,
        help="自定义统一契约 JSON 文件路径",
    )

    parser.add_argument("--width", type=int, default=None, help="覆盖基准题框宽度")
    parser.add_argument("--height", type=int, default=None, help="覆盖基准题框高度")
    parser.add_argument(
        "--scan-widths",
        type=str,
        default=None,
        help="对 44 台题扫描宽度区间 START:MIN（例如 36:27）",
    )
    parser.add_argument(
        "--root-k",
        type=int,
        default=None,
        help="显式指定根层分块数 K（默认由 K_max=8 可选槽位自动决定）",
    )
    parser.add_argument(
        "--empty-rect",
        type=str,
        default=None,
        help="目标全局空矩形 W,H 自由选址（例如 6,6）或 X,Y,W,H 固定位置；也支持分号分隔的多个候选",
    )
    parser.add_argument(
        "--optimize-empty-rect",
        action="store_true",
        help="首张认证保底图落盘后持续按 (面积, 短边) 严格词典序抬升空矩形下界",
    )
    parser.add_argument(
        "--stop-on-first-certified",
        action="store_true",
        help="拿到首张全套动态认证通过图后即刻停机返回",
    )

    parser.add_argument(
        "--power-policy",
        choices=[p.value for p in PowerPolicy],
        default=PowerPolicy.SHARED_RELAXED_CUT.value,
        help="跨块供电策略开关（默认: SHARED_RELAXED_CUT）",
    )
    parser.add_argument(
        "--interface-policy",
        choices=[p.value for p in InterfacePolicy],
        default=InterfacePolicy.PARALLEL_POOL_JOIN.value,
        help="跨缝接口协调策略开关（默认: PARALLEL_POOL_JOIN）",
    )
    parser.add_argument(
        "--storage-policy",
        choices=[p.value for p in StoragePolicy],
        default=StoragePolicy.FREE_0_TO_6.value,
        help="协议储存箱策略开关（默认: FREE_0_TO_6）",
    )
    parser.add_argument(
        "--wall-policy",
        choices=[p.value for p in WallPolicy],
        default=WallPolicy.FREE_47_GAP_FREE_ORE.value,
        help="墙口 1 格空隙与源矿分配策略开关（默认: FREE_47_GAP_FREE_ORE）",
    )
    pm_group = parser.add_mutually_exclusive_group(required=False)
    pm_group.add_argument(
        "--allow-product-merge",
        dest="allow_product_merge",
        action="store_true",
        default=FacilityPolicy().allow_product_merge,
        help="开启同品成品慢带合流进核心/单品专收箱（默认开启）",
    )
    pm_group.add_argument(
        "--no-product-merge",
        dest="allow_product_merge",
        action="store_false",
        help="关闭成品慢带合流进核心/成品箱",
    )
    parser.add_argument(
        "--no-half-leaf-three-way",
        action="store_true",
        help="关闭砂叶半载粉碎三口直出 / 半圈种植双口直出",
    )
    parser.add_argument(
        "--direct-mode",
        choices=("both", "out_only", "none"),
        default="both",
        help="子块边界非运输口顶线策略（默认: both）",
    )
    parser.add_argument(
        "--no-boundary-bridge",
        action="store_true",
        help="禁止子块分界线格放置桥接器",
    )

    parser.add_argument("--budget", type=float, default=30, help="求解预算秒数（默认: 30）")
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="并行核数上限兼容别名（未指定时由 HardwareProfile.detect() 自动探测）",
    )
    parser.add_argument(
        "--total-workers",
        type=int,
        default=None,
        help="节点可用总 CPU 核数上限（覆盖自动探测）",
    )
    parser.add_argument(
        "--mem-gib",
        type=float,
        default=None,
        help="节点可用内存 GiB 上限（覆盖自动探测）",
    )
    parser.add_argument(
        "--portfolio-lanes",
        type=int,
        default=None,
        help="覆盖多路根分法 Portfolio 并发车道数",
    )
    parser.add_argument(
        "--subblock-workers",
        type=int,
        default=None,
        help="覆盖单车道同层子块多进程并行池大小",
    )
    parser.add_argument(
        "--leaf-threads",
        type=int,
        default=None,
        help="覆盖单叶求解并发核数",
    )
    parser.add_argument(
        "--shard-id",
        type=int,
        default=0,
        help="当前节点标识编号 >= 0（默认: 0）",
    )
    parser.add_argument(
        "--num-shards",
        type=int,
        default=1,
        help="离线无 hub 模式分片总数 >= 1（--shared-hub-dir 模式下统一动态租约竞争）",
    )
    parser.add_argument(
        "--shared-hub-dir",
        type=Path,
        default=None,
        help="跨进程/跨机无锁 CRDT 热共享目录",
    )
    parser.add_argument("--seed", type=int, default=317, help="随机种子（默认: 317）")
    parser.add_argument(
        "--run-dir",
        type=Path,
        default=None,
        help="持久化检查点目录",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="从 --run-dir 自动恢复永久割库、最优下界 L 与已完成进度续跑",
    )
    parser.add_argument(
        "--cuts-db",
        type=Path,
        default=None,
        help="额外或独立指定的割库路径（支持 .jsonl 或 .sqlite）",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="--run-dir 的兼容别名",
    )
    parser.add_argument(
        "--skip-dynamic",
        action="store_true",
        help="对 219 整厂仅跑 endfield-sim --走 0 静态核验",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以单份格式化 JSON 输出摘要结果",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    eff_run_dir = args.run_dir if args.run_dir is not None else args.out_dir
    if args.resume and eff_run_dir is None:
        parser.error("使用 --resume 时必须同时指定 --run-dir（或 --out-dir）")
    if eff_run_dir is not None:
        eff_run_dir = Path(eff_run_dir)
        eff_run_dir.mkdir(parents=True, exist_ok=True)

    fp = FacilityPolicy(
        storage_policy=args.storage_policy,
        wall_policy=args.wall_policy,
        allow_product_merge=bool(args.allow_product_merge),
        half_leaf_three_way=(not args.no_half_leaf_three_way),
    )

    if args.num_shards < 1 or args.shard_id < 0:
        parser.error(
            f"分片参数非法: --shard-id ({args.shard_id}) >= 0 且 --num-shards ({args.num_shards}) >= 1"
        )
    if args.num_shards > 1 and args.shard_id >= args.num_shards:
        parser.error(
            f"静态分片模式下要求 0 <= --shard-id ({args.shard_id}) < --num-shards ({args.num_shards})"
        )

    auto_hw = HardwareProfile.detect(
        total_workers=(
            args.total_workers if args.total_workers is not None else args.workers
        ),
        mem_gib=args.mem_gib,
        portfolio_lanes=args.portfolio_lanes,
        subblock_pool_workers=args.subblock_workers,
        threads_per_leaf=args.leaf_threads,
    )

    eff_hub_dir = Path(args.shared_hub_dir) if args.shared_hub_dir is not None else None
    if eff_hub_dir is not None:
        eff_hub_dir.mkdir(parents=True, exist_ok=True)

    cfg = SolverConfig(
        power_policy=PowerPolicy(args.power_policy),
        interface_policy=InterfacePolicy(args.interface_policy),
        facility_policy=fp,
        direct_mode=args.direct_mode,
        allow_boundary_bridge=(not args.no_boundary_bridge),
        workers=auto_hw.total_cores,
        total_workers=auto_hw.total_cores,
        mem_gib=auto_hw.mem_gib,
        portfolio_lanes=args.portfolio_lanes,
        subblock_pool_workers=args.subblock_workers,
        threads_per_leaf=args.leaf_threads,
        shard_id=args.shard_id,
        num_shards=args.num_shards,
        shared_hub_dir=eff_hub_dir,
        seed=args.seed,
        optimize_empty_rect=bool(args.optimize_empty_rect),
        stop_on_first_certified=bool(args.stop_on_first_certified),
        verify_full_dynamic=(not args.skip_dynamic),
        run_dir=eff_run_dir,
        resume=bool(args.resume),
        out_dir=eff_run_dir,
        log_progress=True,
    )

    shared_cuts_jl = (
        (eff_hub_dir / "shared_cuts.jsonl") if eff_hub_dir is not None else None
    )
    if args.cuts_db is not None and eff_run_dir is not None:
        lib = CutLibrary(
            args.cuts_db,
            jsonl_path=eff_run_dir / "cuts.jsonl",
            shared_jsonl_path=shared_cuts_jl,
            shard_id=cfg.shard_id,
            load_existing=cfg.resume,
            log_stderr=True,
        )
    elif args.cuts_db is not None:
        lib = CutLibrary(
            args.cuts_db,
            shared_jsonl_path=shared_cuts_jl,
            shard_id=cfg.shard_id,
            load_existing=True,
            log_stderr=True,
        )
    elif eff_run_dir is not None:
        lib = CutLibrary.from_run_dir(
            eff_run_dir,
            resume=cfg.resume,
            shared_hub_dir=eff_hub_dir,
            shard_id=cfg.shard_id,
            log_stderr=True,
        )
    else:
        lib = CutLibrary(
            shared_jsonl_path=shared_cuts_jl,
            shard_id=cfg.shard_id,
            log_stderr=True,
        )

    try:
        if args.scan_widths:
            parts = [int(x.strip()) for x in args.scan_widths.split(":")]
            if len(parts) != 2:
                raise ValueError("--scan-widths 格式须为 START:MIN，例如 36:27")
            scan_out = scan_44_widths(
                start_w=parts[0],
                min_w=parts[1],
                height=args.height or 36,
                config=cfg,
                cut_library=lib,
                per_width_budget_s=args.budget,
                root_k=args.root_k,
            )
            if args.json:
                print(json.dumps(scan_out, ensure_ascii=False, indent=2))
            else:
                print(
                    f"[44 宽度扫描] 最窄可行宽度={scan_out['best_feasible_width']} "
                    f"累计永久宽割={scan_out['total_cuts']}"
                )
                for row in scan_out["records"]:
                    tag = " [resumed]" if row.get("resumed") else ""
                    print(
                        f"  w={row['width']}: {row['status']} "
                        f"(proven_infeasible={row['proven_infeasible']}, {row['elapsed_s']}s){tag}"
                    )
            return 0 if scan_out["best_feasible_width"] is not None else 1

        if (
            args.empty_rect
            and ";" in args.empty_rect
            and args.contract is None
            and args.case == "219"
        ):
            cands = [
                _parse_empty_rect_spec(seg)
                for seg in args.empty_rect.split(";")
                if seg.strip()
            ]
            best_L, best_res, trace = optimize_219_empty_rect(
                candidate_rects=cands,
                config=cfg,
                cut_library=lib,
                per_candidate_budget_s=args.budget,
                root_k=args.root_k,
            )
            out_opt = {
                "incumbent_L": list(best_L),
                "certified": bool(best_res is not None and best_res.certified),
                "verified_empty_rect": (
                    best_res.verified_empty_rect if best_res is not None else None
                ),
                "total_cuts": len(lib),
                "trace": trace,
            }
            if args.json:
                print(json.dumps(out_opt, ensure_ascii=False, indent=2))
            else:
                print(
                    f"[219 空矩形寻优] incumbent_L={best_L} "
                    f"empty_rect={out_opt['verified_empty_rect']} cuts={len(lib)}"
                )
            return 0 if best_L[0] > 0 else 1

        target_er: list[int] | None = None
        if args.empty_rect:
            target_er = _parse_empty_rect_spec(args.empty_rect)

        if args.contract is not None:
            q = json.loads(Path(args.contract).read_text(encoding="utf-8"))
        else:
            q = make_problem(
                args.case,
                width=args.width,
                height=args.height,
                facility_policy=fp,
                power_policy=cfg.power_policy,
                interface_policy=cfg.interface_policy,
                direct_mode=cfg.direct_mode,
                allow_boundary_bridge=cfg.allow_boundary_bridge,
                empty_rect=target_er,
            )

        res = solve_contract(
            q,
            config=cfg,
            cut_library=lib,
            budget_s=args.budget,
            root_k=args.root_k,
            target_empty_rect=target_er,
        )
        _log_progress(
            cfg,
            f"contract-done status={res.status} certified={res.certified} "
            f"score={list(res.best_score)} cuts={len(lib)}(+{res.cuts_recorded}) "
            f"elapsed={res.elapsed_s:.2f}s",
        )
        payload = {
            "status": res.status,
            "proven_infeasible": res.proven_infeasible,
            "certified": res.certified,
            "best_score": list(res.best_score),
            "verified_empty_rect": res.verified_empty_rect,
            "cuts_recorded": res.cuts_recorded,
            "total_cuts": len(lib),
            "witness_hub_hits": int(res.stats.get("witness_hub_hits", 0)),
            "shard_id": cfg.shard_id,
            "num_shards": cfg.num_shards,
            "hardware": res.stats.get("hardware"),
            "resumed": bool(res.stats.get("resumed_from_checkpoint", False)),
            "elapsed_s": round(res.elapsed_s, 3),
            "reasons": res.report.reasons if res.report is not None else [],
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(
                f"[{args.contract or ('case=' + str(args.case))}] "
                f"status={res.status} certified={res.certified} "
                f"score={res.best_score} empty_rect={res.verified_empty_rect} "
                f"cuts={len(lib)}(+{res.cuts_recorded}) elapsed={res.elapsed_s:.2f}s"
            )
            if res.report is not None and res.report.reasons:
                for r in res.report.reasons[:5]:
                    print(f"  reason: {r}")
        return 0 if res.status == "FEASIBLE" else 1
    finally:
        lib.close()


if __name__ == "__main__":
    raise SystemExit(main())
