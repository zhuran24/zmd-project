"""统一同构递归滑块 LBBD 主驱动与 CLI（零手铐、零假割、全层级共享 CutLibrary、原子增量断点续跑）。

核心设计（对齐重写蓝图第三部分、《分层求解思考.txt》《讨论整理.txt》及云端抢占式持久化规范）：
1. 显式暴露三大实验策略开关：
   - `PowerPolicy`：`SHARED_RELAXED_CUT`（默认）| `UPPER_COORDINATED_POLE` | `SELF_CONTAINED`
   - `InterfacePolicy`：`PARALLEL_POOL_JOIN`（默认）| `UPPER_PINNED` | `CORRIDOR_BUFFER`
   - `FacilityPolicy`：`StoragePolicy`（0..6 单品专收箱 / 2 箱 / 0 箱直塞）+ `WallPolicy`（47 空隙自由矿 / 固定规格）
2. 全层级共用同一个 `CutLibrary` 实例直通根层：
   - 任意深度子块由 CP-SAT 严格证死即刻写入 `CutLibrary`（保底先入库 + 单轴/整面消融），
     0.01s 向上冒泡直通中间切分器与根层 `FreeRectPartitioner`；
   - `UNKNOWN` 超时、`摆块` 启发式及切分器局部无解严格 **0 永久割、0 多轮单调封杀**！
3. 同构递归天花板滑块 $C$ 与局部二合一重分：
   - 块直解优先（彻底废除 `n > 10` 硬禁令）-> 证死回宽割 -> `UNKNOWN` 超时仅按需下拨天花板滑块 $C$ 拆分；
   - 并行对口中个别重块超时仅对该重块递归下拨滑块 $C$，轻兄弟块原池保留直接合拢；
   - 跨缝对口冲突优先在同一切分内用 `forbid_mouth_cells` / `forbidden_poles` 冲突割消解，
     仍冲突则尝试相邻冲突块 `merge_adjacent_pair` 局部二合一重分，最后才退回当前层换新切分。
4. 严格整厂权威认证门禁：
   - 70x70 双成品整厂唯有通过 `accept.certify_full_factory`（零步静态 + 有电 + 空矩形 + 双品联合探针稳态及三类堵仓恢复 +
     双单品 `ip-check` 稳态/四堵放/六序离线重建 **全部为 True**），方可判定 `certified=True` 并更新字典序下界 `L=(area, short_side)`！
5. 抢占式实例原子增量持久化与断点续跑（`--run-dir` / `--resume`）：
   - 每学到一条新永久宽割，立即增量追加 + `fsync` 落盘至 `run_dir/cuts.jsonl`；
   - 每完成一个外轮或拼出新真图，立即以同目录隐藏临时文件 + `fsync` + `os.replace` 原子更新 `state.json`、`best/` 并追加 `progress.jsonl`；
   - 传 `--resume` 重启时，自动修复任何强杀残尾并加载已验证永久割库、最优下界 `L` 与已完成外轮无缝续跑。
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Sequence
import copy
from dataclasses import dataclass, field
import json
from pathlib import Path
from time import monotonic, time
from typing import Any, Callable

from .accept import (
    AcceptanceReport,
    can_prune_by_bound,
    certify_full_factory,
    is_strictly_better_score,
    rect_score,
    run_simulator_check,
)
from .bare_table import is_bare_impossible
from .cuts import (
    CutLibrary,
    append_jsonl_durable,
    atomic_write_bytes,
    atomic_write_json,
    canonical_digest,
    load_jsonl_resilient,
)
import math
import multiprocessing
from multiprocessing.connection import Connection, wait as wait_connections
import os
import sys
from tempfile import TemporaryDirectory

from .parallel import (
    GlobalBestSync,
    HardwareProfile,
    RootWorkUnit,
    WorkLeaseBook,
    WitnessHub,
    _install_worker_lifecycle_guards,
    _terminate_process_group,
    execute_subblock_batch,
    is_multiprocess_safe_callable,
    plan_root_work_units,
)
from .seam import (
    SeamJoinResult,
    _FallbackWitness,
    _inject_static_illegal_poles,
    _is_corridor_block,
    solve_and_join_children,
)
from .spec import (
    FacilityPolicy,
    InterfacePolicy,
    PowerPolicy,
    StoragePolicy,
    WallPolicy,
    make_problem,
    normalize_contract,
    rects_overlap,
    validate_subblock_contract,
    wall_port_rect,
)
from .upper import merge_adjacent_pair, propose_partition, slider_schedule


@dataclass
class SolverConfig:
    """统一递归滑块 LBBD 主循环配置。"""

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
    max_witnesses: int = 3
    max_conflict_rounds: int = 8
    max_plans_per_stage: int = 4
    max_recursion_depth: int = 3
    root_decide_facilities: bool | None = None
    optimize_empty_rect: bool = False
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
            self.mem_gib = max(0.5, float(self.mem_gib))
        self.num_shards = int(self.num_shards)
        self.shard_id = int(self.shard_id)
        if self.num_shards < 1:
            raise ValueError(f"num_shards 必须 >= 1，收到 {self.num_shards}")
        if not (0 <= self.shard_id < self.num_shards):
            raise ValueError(
                f"shard_id 必须满足 0 <= shard_id < {self.num_shards}，收到 {self.shard_id}"
            )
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
        target_m: int = 8,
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
            # 先容错修复可能因强杀留下的 progress.jsonl 残尾
            progress_rows = load_jsonl_resilient(self.progress_path, repair_torn_tail=True)
            loaded_state = self._try_read_json(self.state_path)
            if isinstance(loaded_state, dict) and loaded_state.get("version") == 1:
                self.state.update(loaded_state)
            else:
                # 若 state.json 尚未生成，从 progress.jsonl 与 best/meta.json 兜底重建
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
            if meta.get("certified") is True and isinstance(meta.get("score"), list) and len(meta["score"]) == 2:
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
        if not isinstance(meta, dict) or not isinstance(manifest, dict) or not isinstance(resolved_q, dict):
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
    w_root, h_root = (int(v) for v in q.get("根框", [70, 70]))
    frame = [int(v) for v in q["框"]]
    is_219 = (
        frame == [0, 0, 70, 70]
        and [w_root, h_root] == [70, 70]
        and "核心" in q
        and len(q.get("墙口") or []) == 46
        and not q.get("过界带")
        and sum(int(v) for v in (q.get("规格") or {}).values()) == 219
    )
    if not is_219:
        return False
    if config.root_decide_facilities is not None:
        return bool(config.root_decide_facilities)
    return (
        config.facility_policy.storage_policy == StoragePolicy.FREE_0_TO_6.value
        or config.facility_policy.wall_policy == WallPolicy.FREE_47_GAP_FREE_ORE.value
        or config.optimize_empty_rect
    )


def _assign_upper_coordinated_poles(
    parent_q: dict[str, Any],
    blocks: list[dict[str, Any]],
    *,
    phase_offset: int = 0,
) -> list[dict[str, Any]]:
    """UPPER_COORDINATED_POLE 策略：在父框与子块切缝上预协调不撞固定设施的跨界共享供电桩网格。"""
    w_root, h_root = (int(v) for v in parent_q.get("根框", [70, 70]))
    ox, oy, pw, ph = (int(v) for v in parent_q["框"])
    enforce_in_parent = ([ox, oy, pw, ph] == [0, 0, w_root, h_root]) or (
        str((parent_q.get("供电") or {}).get("mode", "")) == "self_contained"
    )
    x_min = ox if enforce_in_parent else max(0, ox - 1)
    y_min = oy if enforce_in_parent else max(0, oy - 1)
    x_max = (ox + pw - 2) if enforce_in_parent else min(w_root - 2, ox + pw - 1)
    y_max = (oy + ph - 2) if enforce_in_parent else min(h_root - 2, oy + ph - 1)

    obstacles: list[tuple[int, int, int, int]] = []
    for wp in parent_q.get("墙口") or []:
        wr = wall_port_rect(wp, (w_root, h_root))
        obstacles.append((int(wr[0]), int(wr[1]), int(wr[2]), int(wr[3])))
    if parent_q.get("核心"):
        cx, cy = parent_q["核心"]["左上"]
        obstacles.append((int(cx), int(cy), 9, 9))
    for rx, ry, rw, rh in parent_q.get("空地") or []:
        obstacles.append((int(rx), int(ry), int(rw), int(rh)))

    forbid_set = {
        (int(p[0]), int(p[1]))
        for p in (parent_q.get("供电") or {}).get("forbidden_poles") or []
    }
    chosen_poles: list[tuple[int, int]] = [
        (int(p[0]), int(p[1]))
        for p in (parent_q.get("供电") or {}).get("fixed_poles") or []
    ]

    def pole_legal(px: int, py: int) -> bool:
        if not (x_min <= px <= x_max and y_min <= py <= y_max):
            return False
        if (px, py) in forbid_set:
            return False
        for obs in obstacles:
            if rects_overlap((px, py, 2, 2), obs):
                return False
        for ex, ey in chosen_poles:
            if (ex, ey) != (px, py) and rects_overlap((px, py, 2, 2), (ex, ey, 2, 2)):
                return False
        return True

    x_anchors = sorted(
        {
            int(b["框"][0]) - 1
            for b in blocks
            if ox < int(b["框"][0]) < ox + pw
        }
        | set(range(ox + 4 + (phase_offset % 3) * 2, ox + pw, 10))
    )
    y_anchors = sorted(
        {
            int(b["框"][1]) - 1
            for b in blocks
            if oy < int(b["框"][1]) < oy + ph
        }
        | set(range(oy + 4 + ((phase_offset // 3) % 3) * 2, oy + ph, 10))
    )
    if not x_anchors:
        x_anchors = [max(x_min, min(x_max, ox + pw // 2 - 1))]
    if not y_anchors:
        y_anchors = [max(y_min, min(y_max, oy + ph // 2 - 1))]

    shifts = [
        (dx, dy)
        for rad in range(4)
        for dx in range(-rad, rad + 1)
        for dy in range(-rad, rad + 1)
        if max(abs(dx), abs(dy)) == rad
    ]
    for ax in x_anchors:
        for ay in y_anchors:
            for dx, dy in shifts:
                px, py = ax + dx, ay + dy
                if pole_legal(px, py):
                    chosen_poles.append((px, py))
                    break

    out_blocks: list[dict[str, Any]] = []
    for qb in blocks:
        q_copy = copy.deepcopy(qb)
        bx, by, bw, bh = (int(v) for v in q_copy["框"])
        bu, bv = bx + bw, by + bh
        local_fixed = [
            [px, py]
            for px, py in sorted(set(chosen_poles))
            if bx - 5 <= px <= bu + 5 and by - 5 <= py <= bv + 5
        ]
        q_copy["供电"]["mode"] = "fixed_shared"
        q_copy["供电"]["fixed_poles"] = local_fixed
        out_blocks.append(q_copy)
    return out_blocks


def _log_progress(cfg: SolverConfig, msg: str) -> None:
    if cfg.log_progress:
        print(
            f"[solver s={cfg.shard_id}/{cfg.num_shards} pid={os.getpid()}] {msg}",
            file=sys.stderr,
            flush=True,
        )


def _direct_leaf_budget(total_units: int, rem_s: float, can_subdivide: bool) -> float:
    """按块内实体规模与是否可继续细分分配直解探路预算。

    - <=12 台小块在小预算下不折损（防 5~10 台精确 CP-SAT 被饥饿截断），大预算下封顶 18s；
    - 仍可继续细分的 >16 台大区严格封顶为 4~6s L1 + 摆块快探（把 85%~99% 预算留给 depth+1 切分小块）；
    - 不可再细分的原子叶或 <=4 台极小块放开完整剩余预算。
    """
    if rem_s <= 0.0:
        return 0.0
    if not can_subdivide or total_units <= 4:
        return rem_s
    if total_units <= 12:
        if rem_s >= 2.5:
            return min(rem_s, min(18.0, max(1.5, rem_s * 0.65)))
        return rem_s
    if total_units <= 16:
        return min(rem_s, min(12.0, max(3.5, rem_s * 0.45)))
    if total_units <= 25:
        return min(rem_s, min(6.0, max(2.0, rem_s * 0.25)))
    if total_units <= 60:
        return min(rem_s, min(4.0, max(1.2, rem_s * 0.08)))
    return 0.0


def _wrap_leaf_solver_with_witness_hub(
    raw_solve_leaf_fn: Callable[..., Any],
    witness_hub: WitnessHub | None,
) -> Callable[..., Any]:
    if witness_hub is None:
        return raw_solve_leaf_fn

    def _hub_wrapped(
        q_sub: dict[str, Any],
        budget_s: float,
        max_witnesses: int = 1,
        workers: int = 1,
    ) -> Any:
        want = max(1, int(max_witnesses))
        cached = witness_hub.lookup_witnesses(q_sub, max_witnesses=want)
        if len(cached) >= want:
            pm = str((q_sub.get("供电") or {}).get("mode", "relaxed_shared_pool"))
            br = q_sub.get("边界规则") or {}
            return _StubLeafResult(
                status="FEASIBLE",
                witnesses=cached[:want],
                proven_infeasible=False,
                power_mode=pm,
                direct_mode=str(br.get("direct_mode", "both")),
                allow_boundary_bridge=bool(br.get("allow_boundary_bridge", True)),
                elapsed_s=0.0,
                engine="witness_hub",
                stats={"witness_hub_hit": len(cached)},
            )
        res = raw_solve_leaf_fn(
            q_sub, budget_s, max_witnesses=want, workers=workers
        )
        if res.status == "FEASIBLE" and getattr(res, "witnesses", None):
            for wit in res.witnesses:
                witness_hub.publish_witness(q_sub, wit)
            if cached:
                seen_sigs = {
                    tuple(int(p["口坐标"]) for p in w.pins) for w in res.witnesses
                }
                merged = list(res.witnesses)
                for cw in cached:
                    csig = tuple(int(p["口坐标"]) for p in cw.pins)
                    if csig not in seen_sigs:
                        seen_sigs.add(csig)
                        merged.append(cw)
                res.witnesses = merged[:want]
        elif cached and not getattr(res, "proven_infeasible", False):
            return _StubLeafResult(
                status="FEASIBLE",
                witnesses=cached[:want],
                proven_infeasible=False,
                engine="witness_hub",
                stats={"witness_hub_fallback_hit": len(cached)},
            )
        return res

    return _hub_wrapped


def _parallel_stage_a_and_join(
    parent_q: dict[str, Any],
    blocks_work: list[dict[str, Any]],
    *,
    config: SolverConfig,
    hw_lane: HardwareProfile,
    cut_library: CutLibrary,
    witness_hub: WitnessHub | None,
    raw_solve_leaf_fn: Callable[..., Any],
    hub_solve_leaf_fn: Callable[..., Any],
    prove_relaxed_fn: Callable[..., bool] | None,
    join_budget_s: float,
    power_scope: str,
    depth: int,
    history: list[dict[str, Any]] | None = None,
) -> SeamJoinResult:
    """先以真多进程子块池（无波次稀释 + WitnessHub 平移命中 + 任一证死毫秒级取消止损）完成阶段 A 采池，再交 seam.py 合拢。"""
    join_deadline = monotonic() + max(0.25, float(join_budget_s))
    ipol = config.interface_policy
    m = len(blocks_work)

    # UPPER_PINNED 依赖预指派跨缝格位，直接委托 seam.py
    if ipol == InterfacePolicy.UPPER_PINNED:
        return solve_and_join_children(
            parent_q,
            blocks_work,
            cut_library=cut_library,
            solve_leaf_fn=hub_solve_leaf_fn,
            prove_relaxed_fn=prove_relaxed_fn,
            interface_policy=ipol,
            power_policy=config.power_policy,
            budget_s=join_budget_s,
            max_witnesses=config.max_witnesses,
            max_conflict_rounds=config.max_conflict_rounds,
            workers=hw_lane.cores_per_lane,
        )

    working_qs = [copy.deepcopy(b) for b in blocks_work]
    _inject_static_illegal_poles(parent_q, working_qs)

    if ipol == InterfacePolicy.CORRIDOR_BUFFER:
        func_indices = [
            i for i in range(m) if not _is_corridor_block(working_qs[i])
        ]
    else:
        func_indices = list(range(m))

    pools: dict[int, list[Any]] = {i: [] for i in range(m)}
    todo_indices: list[int] = []
    hub_hits = 0

    for idx_pos, b_i in enumerate(func_indices):
        if witness_hub is not None:
            hits = witness_hub.lookup_witnesses(
                working_qs[b_i],
                max_witnesses=config.max_witnesses,
                force_sync=(idx_pos == 0),
            )
            if hits:
                pools[b_i].extend(hits)
                hub_hits += 1
                continue
        todo_indices.append(b_i)

    if hub_hits and history is not None:
        history.append(
            {
                "depth": depth,
                "m": m,
                "hub_hits": hub_hits,
                "event": "witness_hub_subblock_hits",
            }
        )

    if todo_indices:
        # 0.005s 永久割库 + L1 刚体快筛前置：若任一子块已违背割库或 L1 无解，立即回割免起进程池
        for b_i in todo_indices:
            q_orig_i = blocks_work[b_i]
            if cut_library.violated_by(q_orig_i):
                return SeamJoinResult(
                    status="CHILD_INFEASIBLE",
                    pools=pools,
                    failed_indices=[b_i],
                    notes=[f"子块 {b_i} 命中永久割库"],
                )
            if is_bare_impossible(q_orig_i):
                cut_library.l1_screen(
                    q_orig_i,
                    budget_s=0.08,
                    ablate=True,
                    source={"depth": depth + 1, "stage": "stage_a_bare_l1"},
                )
                return SeamJoinResult(
                    status="CHILD_INFEASIBLE",
                    pools=pools,
                    failed_indices=[b_i],
                    notes=[f"子块 {b_i} 命中裸包络/L1 无解"],
                )
            st_l1_i, _ = cut_library.l1_screen(
                q_orig_i,
                budget_s=0.06,
                ablate=True,
                source={"depth": depth + 1, "stage": "stage_a_l1"},
            )
            if st_l1_i == "INFEASIBLE":
                return SeamJoinResult(
                    status="CHILD_INFEASIBLE",
                    pools=pools,
                    failed_indices=[b_i],
                    notes=[f"子块 {b_i} L1 刚体装箱无解"],
                )

        def _stage_a_block_budget(
            _idx: int, q_blk: dict[str, Any], wave_share_s: float
        ) -> float:
            m_cnt = sum(int(v) for v in (q_blk.get("规格") or {}).values())
            u_cnt = m_cnt + len(q_blk.get("成品箱") or [])
            if u_cnt <= 12:
                return min(wave_share_s, 18.0)
            can_sub_blk = (
                depth < config.max_recursion_depth
                and u_cnt >= 4
                and m_cnt >= 2
                and (int(q_blk["框"][2]) * int(q_blk["框"][3]) >= 2)
            )
            return _direct_leaf_budget(u_cnt, wave_share_s, can_sub_blk)

        pool_budget = max(0.35, (join_deadline - monotonic()) * 0.65)
        batch_out = execute_subblock_batch(
            todo_indices,
            working_qs,
            stage_budget_s=pool_budget,
            deadline=join_deadline,
            hw=hw_lane,
            solve_leaf_fn=raw_solve_leaf_fn,
            max_witnesses=config.max_witnesses,
            cancel_on_infeasible=True,
            per_block_budget_fn=_stage_a_block_budget,
        )
        if history is not None:
            history.append(
                {
                    "depth": depth,
                    "m": m,
                    "todo": len(todo_indices),
                    "waves": batch_out.waves,
                    "parallel_workers": batch_out.parallel_workers,
                    "threads_per_leaf": batch_out.threads_per_leaf,
                    "per_block_budget_s": round(batch_out.per_block_budget_s, 3),
                    "cancelled_early": batch_out.cancelled_early,
                    "used_multiprocess": batch_out.used_multiprocess,
                    "event": "subblock_pool_batch",
                }
            )

        failed_infeas: list[int] = []
        unknown_list: list[int] = []
        for b_i, res in sorted(batch_out.results.items()):
            if res.status == "FEASIBLE" and getattr(res, "witnesses", None):
                pools[b_i].extend(res.witnesses)
                if witness_hub is not None:
                    for wit in res.witnesses:
                        witness_hub.publish_witness(working_qs[b_i], wit)
            elif getattr(res, "proven_infeasible", False):
                res_pmode = str(getattr(res, "power_mode", ""))
                cut_library.record_infeasible(
                    blocks_work[b_i],
                    already_proven_relaxed=(
                        res_pmode in ("relaxed_ignore", "self_contained")
                        and res_pmode == power_scope
                    ),
                    prove_fn=prove_relaxed_fn,
                    power_scope=power_scope,
                    budget_s=min(1.5, max(0.2, join_deadline - monotonic())),
                    source={"depth": depth, "stage": "subblock_pool"},
                )
                failed_infeas.append(b_i)
            else:
                unknown_list.append(b_i)

        if failed_infeas:
            return SeamJoinResult(
                status="CHILD_INFEASIBLE",
                pools=pools,
                failed_indices=failed_infeas,
                notes=[
                    f"子块 {failed_infeas} 严格证死（提前止损取消 {batch_out.cancelled_indices}）"
                ],
                stats={
                    "cancelled_early": batch_out.cancelled_early,
                    "cancelled_indices": batch_out.cancelled_indices,
                    "waves": batch_out.waves,
                },
            )

        # 若未触发证死但仍有未解完块，归入 CHILD_UNKNOWN 交递归滑块细分
        for b_i in todo_indices:
            if not pools[b_i] and b_i not in unknown_list:
                unknown_list.append(b_i)

        if unknown_list:
            return SeamJoinResult(
                status="CHILD_UNKNOWN",
                pools=pools,
                unknown_indices=sorted(unknown_list),
                notes=[f"子块 {unknown_list} 直解超时 UNKNOWN（0 假割，交滑块细分）"],
                stats={"waves": batch_out.waves},
            )

    rem_join = max(0.25, join_deadline - monotonic())
    join_res = solve_and_join_children(
        parent_q,
        blocks_work,
        cut_library=cut_library,
        solve_leaf_fn=hub_solve_leaf_fn,
        prove_relaxed_fn=prove_relaxed_fn,
        initial_pools=pools,
        interface_policy=ipol,
        power_policy=config.power_policy,
        budget_s=rem_join,
        max_witnesses=config.max_witnesses,
        max_conflict_rounds=config.max_conflict_rounds,
        workers=hw_lane.threads_per_leaf,
    )
    if (
        join_res.status == "FEASIBLE"
        and join_res.witness is not None
        and witness_hub is not None
        and depth >= 1
    ):
        witness_hub.publish_witness(parent_q, join_res.witness)
    return join_res


def _recursive_child_node_worker_entry(
    conn: Connection,
    u_idx: int,
    sub_q: dict[str, Any],
    sub_cfg: SolverConfig,
    sub_hw: HardwareProfile,
    sub_deadline: float,
    depth_next: int,
    local_cuts_str: str | None,
    shared_cuts_str: str | None,
    local_wits_str: str | None,
    shared_wits_str: str | None,
    hub_dir_str: str | None,
    sl_fn: Callable[..., Any],
    pr_fn: Callable[..., bool] | None,
    slot_tmpdir: str,
    expected_ppid: int,
) -> None:
    """并行递归求解单个 CHILD_UNKNOWN 重子块的独立进程执行体（新割与见证通过无锁 JSONL 实时回传父进程与兄弟进程）。"""
    _install_worker_lifecycle_guards(expected_ppid)
    os.environ["TMPDIR"] = slot_tmpdir
    Path(slot_tmpdir).mkdir(parents=True, exist_ok=True)

    child_lib = CutLibrary(
        jsonl_path=Path(local_cuts_str) if local_cuts_str else None,
        shared_jsonl_path=Path(shared_cuts_str) if shared_cuts_str else None,
        shard_id=sub_cfg.shard_id,
        load_existing=True,
        log_stderr=sub_cfg.log_progress,
    )
    child_hub = WitnessHub(
        local_jsonl_path=Path(local_wits_str) if local_wits_str else None,
        shared_jsonl_path=Path(shared_wits_str) if shared_wits_str else None,
        shard_id=sub_cfg.shard_id,
        load_existing=True,
    )
    child_gbest = (
        GlobalBestSync(Path(hub_dir_str), shard_id=sub_cfg.shard_id)
        if hub_dir_str
        else None
    )
    child_hist: list[dict[str, Any]] = []
    try:
        out = solve_node(
            sub_q,
            config=sub_cfg,
            cut_library=child_lib,
            deadline=sub_deadline,
            depth=depth_next,
            solve_leaf_fn=sl_fn,
            prove_relaxed_fn=pr_fn,
            history=child_hist,
            hw_profile=sub_hw,
            witness_hub=child_hub,
            global_best_sync=child_gbest,
            skip_direct_leaf=True,
        )
        conn.send(("ok", u_idx, os.getpid(), sub_hw.total_cores, out, child_hist))
    except BaseException as exc:
        try:
            conn.send(
                (
                    "err",
                    u_idx,
                    os.getpid(),
                    sub_hw.total_cores,
                    f"{type(exc).__name__}: {exc}",
                    child_hist,
                )
            )
        except BaseException:
            pass
    finally:
        child_lib.close()
        try:
            conn.close()
        except BaseException:
            pass


def _execute_parallel_unknown_children(
    unknown_indices: Sequence[int],
    blocks_work: Sequence[dict[str, Any]],
    *,
    config: SolverConfig,
    hw_lane: HardwareProfile,
    cut_library: CutLibrary,
    witness_hub: WitnessHub | None,
    global_best_sync: GlobalBestSync | None,
    stage_budget_s: float,
    deadline: float,
    depth_next: int,
    solve_leaf_fn: Callable[..., Any],
    prove_relaxed_fn: Callable[..., bool] | None,
    history: list[dict[str, Any]] | None,
) -> tuple[dict[int, _NodeOutcome], dict[str, Any]]:
    """跨 hw_lane 多进程并行执行 CHILD_UNKNOWN 大区递归细分（总核数严格 <= cores_per_lane 零超卖，任一证死立即取消，结束后父进程增量重载新割）。"""
    idx_list = [int(i) for i in unknown_indices]
    n_unk = len(idx_list)
    lane_cores = max(1, int(hw_lane.cores_per_lane))
    max_par_nodes = lane_cores // 2
    can_mp = (
        n_unk >= 2
        and max_par_nodes >= 2
        and is_multiprocess_safe_callable(solve_leaf_fn)
        and (prove_relaxed_fn is None or is_multiprocess_safe_callable(prove_relaxed_fn))
        and "fork" in multiprocessing.get_all_start_methods()
    )

    if not can_mp:
        outcomes: dict[int, _NodeOutcome] = {}
        for pos_u, u_idx in enumerate(idx_list):
            rem_u = deadline - monotonic()
            if rem_u <= 0.2:
                break
            rem_budget = min(rem_u, max(0.25, stage_budget_s / max(1, n_unk - pos_u)))
            sub_out = solve_node(
                blocks_work[u_idx],
                config=config,
                cut_library=cut_library,
                deadline=monotonic() + rem_budget,
                depth=depth_next,
                solve_leaf_fn=solve_leaf_fn,
                prove_relaxed_fn=prove_relaxed_fn,
                history=history,
                hw_profile=hw_lane,
                witness_hub=witness_hub,
                global_best_sync=global_best_sync,
                skip_direct_leaf=True,
            )
            outcomes[u_idx] = sub_out
            if sub_out.status != "FEASIBLE" or sub_out.witness is None:
                break
        return outcomes, {
            "used_multiprocess": False,
            "parallel_nodes": 1,
            "waves": n_unk,
            "cancelled_early": False,
            "worker_pids": [os.getpid()],
            "max_concurrent_cores": lane_cores,
        }

    from .accept import safe_tmpdir

    par_nodes = max(1, min(n_unk, max_par_nodes))
    waves = math.ceil(n_unk / par_nodes)
    per_wave_s = max(0.30, float(stage_budget_s) / max(1, waves))

    base_c = max(1, lane_cores // par_nodes)
    rem_c = max(0, lane_cores - base_c * par_nodes)
    slot_cores = [base_c + (1 if s < rem_c else 0) for s in range(par_nodes)]
    assert sum(slot_cores) <= lane_cores

    # 按机器台数降序排队，使最重大区优先拿到 base_c + 1 核槽位
    ordered_pending = sorted(
        idx_list,
        key=lambda bi: sum(int(v) for v in (blocks_work[bi].get("规格") or {}).values()),
        reverse=True,
    )

    mp_ctx = multiprocessing.get_context("fork")
    parent_pid = os.getpid()
    outcomes = {}
    worker_pids: set[int] = set()
    cancelled_early = False
    cancelled_indices: list[int] = []
    peak_concurrent_cores = 0

    tmp_root = safe_tmpdir()
    with TemporaryDirectory(prefix="recnode-", dir=str(tmp_root)) as rec_td:
        rec_tmp = Path(rec_td)
        batch_cuts_jl = rec_tmp / "batch_shared_cuts.jsonl"
        batch_wits_jl = rec_tmp / "batch_shared_witnesses.jsonl"

        # 若当前未配置外部 shared_cuts.jsonl，则把父进程已知割先导出到批次临时共享文件供所有子进程即刻命中
        eff_shared_cuts = (
            cut_library.shared_jsonl_path
            if cut_library.shared_jsonl_path is not None
            else batch_cuts_jl
        )
        if cut_library.shared_jsonl_path is None and cut_library.rules:
            for cid, clean_rule in list(cut_library.rules.items()):
                ev = cut_library.evidence_map.get(
                    cid, {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "exported"}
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

        eff_shared_wits = (
            witness_hub.shared_jsonl_path
            if (witness_hub is not None and witness_hub.shared_jsonl_path is not None)
            else batch_wits_jl
        )
        local_cuts_str = (
            str(cut_library.jsonl_path) if cut_library.jsonl_path is not None else None
        )
        local_wits_str = (
            str(witness_hub.local_jsonl_path)
            if (witness_hub is not None and witness_hub.local_jsonl_path is not None)
            else None
        )
        hub_dir_str = (
            str(config.shared_hub_dir) if config.shared_hub_dir is not None else None
        )

        free_slots: list[int] = list(range(par_nodes))
        active: dict[Connection, tuple[int, int, multiprocessing.Process]] = {}

        def _spawn_into_slot(slot_id: int) -> bool:
            if not ordered_pending:
                return False
            rem_wall = deadline - monotonic()
            if rem_wall <= 0.15:
                return False
            u_idx = ordered_pending.pop(0)
            s_cores = slot_cores[slot_id]
            s_mem = round(max(0.5, hw_lane.mem_gib * (s_cores / lane_cores)), 3)
            sub_hw = HardwareProfile.detect(
                total_workers=s_cores,
                mem_gib=s_mem,
                enable_portfolio=False,
            )
            sub_cfg = copy.copy(config)
            sub_cfg.workers = s_cores
            sub_cfg.total_workers = s_cores
            sub_cfg.portfolio_lanes = 1
            sub_cfg.subblock_pool_workers = sub_hw.subblock_pool_workers
            sub_cfg.threads_per_leaf = sub_hw.threads_per_leaf

            bud = max(0.20, min(per_wave_s, rem_wall))
            sub_dl = monotonic() + bud
            r_conn, w_conn = mp_ctx.Pipe(duplex=False)
            slot_dir = str(rec_tmp / f"u_{u_idx}_s{slot_id}")
            proc = mp_ctx.Process(
                target=_recursive_child_node_worker_entry,
                args=(
                    w_conn,
                    u_idx,
                    blocks_work[u_idx],
                    sub_cfg,
                    sub_hw,
                    sub_dl,
                    depth_next,
                    local_cuts_str,
                    str(eff_shared_cuts),
                    local_wits_str,
                    str(eff_shared_wits),
                    hub_dir_str,
                    solve_leaf_fn,
                    prove_relaxed_fn,
                    slot_dir,
                    parent_pid,
                ),
                daemon=False,
            )
            proc.start()
            w_conn.close()
            active[r_conn] = (u_idx, slot_id, proc)
            if proc.pid is not None:
                worker_pids.add(int(proc.pid))
            return True

        try:
            while free_slots and ordered_pending:
                s_id = free_slots.pop(0)
                if not _spawn_into_slot(s_id):
                    free_slots.append(s_id)
                    break

            cur_cores = sum(slot_cores[s_id] for _, s_id, _ in active.values())
            peak_concurrent_cores = max(peak_concurrent_cores, cur_cores)

            while active:
                ready_conns = wait_connections(list(active.keys()), timeout=0.05)
                for r_conn in ready_conns:
                    if r_conn not in active:
                        continue
                    u_idx, slot_id, proc = active.pop(r_conn)
                    free_slots.append(slot_id)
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

                    # 每有一个子进程收尾立即增量同步其新证出的永久割与正例见证回父进程内存和磁盘
                    cut_library.sync_from_disk(
                        extra_jsonl=(batch_cuts_jl if batch_cuts_jl.is_file() else None)
                    )
                    if witness_hub is not None:
                        witness_hub.sync_from_disk(
                            extra_jsonl=(batch_wits_jl if batch_wits_jl.is_file() else None)
                        )

                    if isinstance(msg, tuple) and len(msg) == 6 and msg[0] == "ok":
                        _, ret_idx, c_pid, _, out_obj, c_hist = msg
                        worker_pids.add(int(c_pid))
                        outcomes[int(ret_idx)] = out_obj
                        if history is not None and c_hist:
                            history.extend(c_hist)
                        if out_obj.proven_infeasible:
                            # 任一大区被严格证死：立即终止其余在途大区进程组，毫秒级回割重切！
                            in_flight = [i_a for i_a, _, _ in active.values()]
                            cancelled_indices = in_flight + list(ordered_pending)
                            cancelled_early = bool(cancelled_indices)
                            for rem_c, (_, _, rem_p) in list(active.items()):
                                _terminate_process_group(rem_p)
                                rem_c.close()
                            active.clear()
                            ordered_pending.clear()
                            break
                        if out_obj.status != "FEASIBLE" or out_obj.witness is None:
                            # 当前切分已缺一块可行解：不再派生下一波，待当前波在途进程收完割即退回换切分
                            ordered_pending.clear()
                    elif isinstance(msg, tuple) and len(msg) == 6 and msg[0] == "err":
                        raise RuntimeError(f"递归大区进程 {u_idx} 异常: {msg[4]}")

                if cancelled_early:
                    break

                for r_conn, (u_idx, slot_id, proc) in list(active.items()):
                    if not proc.is_alive() and not r_conn.poll():
                        active.pop(r_conn, None)
                        free_slots.append(slot_id)
                        r_conn.close()
                        proc.join(timeout=0.05)

                while free_slots and ordered_pending:
                    s_id = free_slots.pop(0)
                    if not _spawn_into_slot(s_id):
                        free_slots.append(s_id)
                        break
                cur_cores = sum(slot_cores[s_id] for _, s_id, _ in active.values())
                peak_concurrent_cores = max(peak_concurrent_cores, cur_cores)
        finally:
            for r_conn, (_, _, proc) in list(active.items()):
                _terminate_process_group(proc)
                try:
                    r_conn.close()
                except OSError:
                    pass
            active.clear()
            cut_library.sync_from_disk(
                extra_jsonl=(batch_cuts_jl if batch_cuts_jl.is_file() else None)
            )
            if witness_hub is not None:
                witness_hub.sync_from_disk(
                    extra_jsonl=(batch_wits_jl if batch_wits_jl.is_file() else None)
                )

    return outcomes, {
        "used_multiprocess": True,
        "parallel_nodes": par_nodes,
        "waves": waves,
        "slot_cores": slot_cores,
        "peak_concurrent_cores": peak_concurrent_cores,
        "cancelled_early": cancelled_early,
        "cancelled_indices": cancelled_indices,
        "worker_pids": sorted(worker_pids),
    }


def solve_node(
    q: dict[str, Any],
    *,
    config: SolverConfig,
    cut_library: CutLibrary,
    deadline: float,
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
) -> _NodeOutcome:
    """统一同构递归节点求解：直解优先 -> 证死产宽割 -> 超时下拨滑块 C -> 真多进程子块池 + 跨缝消解与局部二合一重分。"""
    norm_q = normalize_contract(q)
    total_machines = sum(int(v) for v in (norm_q.get("规格") or {}).values())
    total_units = total_machines + len(norm_q.get("成品箱") or [])
    need_root_decide = _needs_root_facility_decision(norm_q, config, depth)
    power_scope = (
        "self_contained"
        if config.power_policy == PowerPolicy.SELF_CONTAINED
        else "relaxed_ignore"
    )
    hw_lane = hw_profile or config.build_hardware_profile(enable_portfolio=False)
    hub_leaf_fn = _wrap_leaf_solver_with_witness_hub(solve_leaf_fn, witness_hub)

    if cut_library.shared_jsonl_path is not None:
        cut_library.import_external_cuts(force=False)
    if global_best_sync is not None and depth == 0:
        g_L = global_best_sync.read_global_best_L()
        if is_strictly_better_score(g_L, best_lower_bound):
            best_lower_bound = g_L

    if _is_trivial_zero_block(norm_q):
        return _NodeOutcome(
            status="FEASIBLE",
            witness=_make_trivial_zero_witness(norm_q),
            resolved_q=norm_q,
        )

    # 1. 非可变设施根层：0.001s 全局永久割库查表 + 裸包络 + L1 刚体装箱快筛
    if not need_root_decide:
        if cut_library.violated_by(norm_q):
            if history is not None:
                history.append({"depth": depth, "frame": norm_q["框"], "event": "cut_hit"})
            return _NodeOutcome(status="INFEASIBLE", proven_infeasible=True, resolved_q=norm_q)

        rem = deadline - monotonic()
        if rem <= 0.01:
            return _NodeOutcome(status="UNKNOWN", resolved_q=norm_q)

        if is_bare_impossible(norm_q):
            cut_library.l1_screen(
                norm_q, budget_s=min(0.12, max(0.02, rem)), ablate=True, source={"depth": depth}
            )
            if history is not None:
                history.append({"depth": depth, "frame": norm_q["框"], "event": "bare_l1_infeasible"})
            return _NodeOutcome(status="INFEASIBLE", proven_infeasible=True, resolved_q=norm_q)

        st_l1, _ = cut_library.l1_screen(
            norm_q,
            budget_s=min(0.12, max(0.02, rem * 0.15)),
            ablate=True,
            source={"depth": depth},
        )
        if st_l1 == "INFEASIBLE":
            if history is not None:
                history.append({"depth": depth, "frame": norm_q["框"], "event": "l1_infeasible"})
            return _NodeOutcome(status="INFEASIBLE", proven_infeasible=True, resolved_q=norm_q)

    # 2. 直解优先（当未强制指定 root_k >= 2 且无需根层联合决策设施时）
    can_subdivide = (
        depth < config.max_recursion_depth
        and total_machines >= 2
        and (norm_q["框"][2] * norm_q["框"][3] >= 2)
    )
    force_partition = need_root_decide or (depth == 0 and root_k is not None and int(root_k) >= 2)

    if not force_partition:
        rem = deadline - monotonic()
        if rem <= 0.02:
            return _NodeOutcome(status="UNKNOWN", resolved_q=norm_q)

        if total_units >= 15 and total_units <= 80 and prove_relaxed_fn is not None and rem > 0.6:
            probe_s = min(1.0, rem * 0.10)
            q_probe = copy.deepcopy(norm_q)
            q_probe["供电"] = {
                "mode": "relaxed_ignore",
                "fixed_poles": [],
                "forbidden_poles": [],
            }
            if prove_relaxed_fn(
                q_probe, probe_s, workers=1, drop_pin_slots=False, drop_seam_forbids=False
            ):
                rec = cut_library.record_infeasible(
                    q_probe,
                    already_proven_relaxed=True,
                    prove_fn=prove_relaxed_fn,
                    power_scope="relaxed_ignore",
                    budget_s=min(1.2, max(0.1, deadline - monotonic())),
                    source={"depth": depth, "stage": "relax_probe"},
                )
                has_forbid_mouths = bool(
                    (norm_q.get("边界规则") or {}).get("forbid_mouth_cells")
                )
                if history is not None:
                    history.append(
                        {
                            "depth": depth,
                            "frame": norm_q["框"],
                            "event": "relax_probe_infeasible",
                            "cut_recorded": rec is not None,
                        }
                    )
                return _NodeOutcome(
                    status="INFEASIBLE",
                    proven_infeasible=(not has_forbid_mouths),
                    resolved_q=norm_q,
                )

        if witness_hub is not None:
            cached_direct = witness_hub.lookup_witnesses(
                norm_q, max_witnesses=1
            )
            if cached_direct:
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
                    witness=cached_direct[0],
                    resolved_q=norm_q,
                )

        rem = deadline - monotonic()
        leaf_budget = (
            0.0
            if (skip_direct_leaf and can_subdivide)
            else _direct_leaf_budget(total_units, rem, can_subdivide)
        )
        if leaf_budget >= 0.05:
            leaf_res = hub_leaf_fn(
                norm_q,
                leaf_budget,
                max_witnesses=1 if depth == 0 else config.max_witnesses,
                workers=hw_lane.cores_per_lane,
            )
            if leaf_res.status == "FEASIBLE" and leaf_res.witnesses:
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
                    witness=leaf_res.witnesses[0],
                    resolved_q=norm_q,
                )
            if getattr(leaf_res, "proven_infeasible", False):
                leaf_pmode = str(getattr(leaf_res, "power_mode", ""))
                rec = cut_library.record_infeasible(
                    norm_q,
                    already_proven_relaxed=(leaf_pmode in ("relaxed_ignore", "self_contained") and leaf_pmode == power_scope),
                    prove_fn=prove_relaxed_fn,
                    power_scope=power_scope,
                    budget_s=min(1.5, max(0.15, deadline - monotonic())),
                    source={"depth": depth, "stage": "direct_leaf"},
                )
                has_temp_restrictions = bool(
                    (norm_q.get("边界规则") or {}).get("forbid_mouth_cells")
                    or (norm_q.get("供电") or {}).get("forbidden_poles")
                    or (
                        (norm_q.get("供电") or {}).get("mode") == "fixed_shared"
                        and rec is None
                    )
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

    # 3. 直解超时 UNKNOWN -> 按需逐级下拨天花板滑块 C 调用 FreeRectPartitioner 切分
    schedule = slider_schedule(
        total_machines, root_k=(int(root_k) if (depth == 0 and root_k is not None) else None)
    )
    if not schedule:
        return _NodeOutcome(status="UNKNOWN", resolved_q=norm_q)

    avoid_plans_by_m: dict[int, list[dict[str, Any]]] = defaultdict(list)

    def _hybrid_child_solver(
        sub_q: dict[str, Any],
        sub_budget_s: float,
        max_witnesses: int = 1,
        workers: int = 1,
    ) -> Any:
        sub_machines = sum(int(v) for v in (sub_q.get("规格") or {}).values())
        sub_units = sub_machines + len(sub_q.get("成品箱") or [])
        can_sub_child = (
            depth + 1 <= config.max_recursion_depth
            and sub_units >= 4
            and sub_machines >= 2
            and (int(sub_q["框"][2]) * int(sub_q["框"][3]) >= 2)
            and sub_budget_s >= 0.8
        )
        if can_sub_child:
            # 直接委派 solve_node(depth+1)：其内部自带 _direct_leaf_budget 快探与后续切分，避免双跑直解吞光预算
            sub_cfg = copy.copy(config)
            sub_cfg.workers = max(1, int(workers))
            sub_cfg.total_workers = sub_cfg.workers
            sub_hw = HardwareProfile.detect(
                total_workers=sub_cfg.workers,
                mem_gib=config.mem_gib,
                enable_portfolio=False,
            )
            sub_out = solve_node(
                sub_q,
                config=sub_cfg,
                cut_library=cut_library,
                deadline=min(deadline, monotonic() + sub_budget_s),
                depth=depth + 1,
                solve_leaf_fn=solve_leaf_fn,
                prove_relaxed_fn=prove_relaxed_fn,
                history=history,
                hw_profile=sub_hw,
                witness_hub=witness_hub,
                global_best_sync=global_best_sync,
            )
            if sub_out.status == "FEASIBLE" and sub_out.witness is not None:
                return _StubLeafResult(status="FEASIBLE", witnesses=[sub_out.witness])
            if sub_out.status == "INFEASIBLE":
                return _StubLeafResult(
                    status="INFEASIBLE",
                    witnesses=[],
                    proven_infeasible=bool(sub_out.proven_infeasible),
                    power_mode=power_scope,
                )
            return _StubLeafResult(status="UNKNOWN", witnesses=[], proven_infeasible=False)
        return hub_leaf_fn(
            sub_q, sub_budget_s, max_witnesses=max_witnesses, workers=workers
        )

    total_stages = sum(len(ms) for _, ms in schedule)
    stage_counter = 0

    for max_c, m_list in schedule:
        for m in m_list:
            rem_stages = max(1, total_stages - stage_counter)
            stage_counter += 1
            for plan_try in range(config.max_plans_per_stage):
                rem = deadline - monotonic()
                if rem <= 0.08:
                    return _NodeOutcome(status="UNKNOWN", resolved_q=norm_q)

                if cut_library.shared_jsonl_path is not None:
                    cut_library.import_external_cuts(force=False)
                if global_best_sync is not None and depth == 0:
                    g_L = global_best_sync.read_global_best_L()
                    if is_strictly_better_score(g_L, best_lower_bound):
                        best_lower_bound = g_L
                    chk_er = (
                        target_empty_rect
                        if target_empty_rect is not None
                        else (norm_q["空地"][0] if norm_q.get("空地") else None)
                    )
                    if (
                        chk_er is not None
                        and not config.optimize_empty_rect
                        and can_prune_by_bound(
                            int(chk_er[2]) * int(chk_er[3]),
                            min(int(chk_er[2]), int(chk_er[3])),
                            best_lower_bound,
                        )
                    ):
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

                stage_share = min(rem, max(2.2, rem / rem_stages)) if rem_stages > 1 else rem
                part_budget = min(rem * 0.40, max(0.25, min(16.0, stage_share * 0.32)))
                cuts_before = len(cut_library)

                plan = propose_partition(
                    norm_q,
                    m=m,
                    max_machines=max_c,
                    cut_library=cut_library,
                    avoid_plans=avoid_plans_by_m[m],
                    facility_policy=config.facility_policy,
                    power_policy=config.power_policy,
                    interface_policy=config.interface_policy,
                    root_decide_facilities=(
                        config.root_decide_facilities if depth == 0 else False
                    ),
                    target_empty_rect=target_empty_rect if depth == 0 else None,
                    optimize_empty_rect=(config.optimize_empty_rect and depth == 0),
                    best_lower_bound=best_lower_bound if depth == 0 else (0, 0),
                    budget_s=part_budget,
                    seed=config.seed + 97 * depth + 31 * m + 13 * plan_try,
                    workers=hw_lane.cores_per_lane,
                )

                if plan.status != "FEASIBLE" or not plan.blocks:
                    if history is not None:
                        history.append(
                            {
                                "depth": depth,
                                "m": m,
                                "max_c": max_c,
                                "try": plan_try,
                                "event": f"partition_{plan.status.lower()}",
                            }
                        )
                    break

                if history is not None:
                    history.append(
                        {
                            "depth": depth,
                            "m": m,
                            "max_c": max_c,
                            "try": plan_try,
                            "tiling": plan.tiling_kind,
                            "cross_belts": plan.cross_belts,
                            "event": "partition_proposed",
                        }
                    )
                if depth <= 1:
                    _log_progress(
                        config,
                        f"partition d={depth} m={m} max_c={max_c} try={plan_try} "
                        f"tiling={plan.tiling_kind} cross_belts={plan.cross_belts} "
                        f"cuts={len(cut_library)} rem={deadline - monotonic():.1f}s",
                    )

                blocks_work = [copy.deepcopy(b) for b in plan.blocks]
                if config.power_policy == PowerPolicy.UPPER_COORDINATED_POLE:
                    blocks_work = _assign_upper_coordinated_poles(
                        plan.parent_q, blocks_work, phase_offset=plan_try
                    )

                join_budget = max(0.35, min(deadline - monotonic(), stage_share * 0.75))
                join_res = _parallel_stage_a_and_join(
                    plan.parent_q,
                    blocks_work,
                    config=config,
                    hw_lane=hw_lane,
                    cut_library=cut_library,
                    witness_hub=witness_hub,
                    raw_solve_leaf_fn=solve_leaf_fn,
                    hub_solve_leaf_fn=hub_leaf_fn,
                    prove_relaxed_fn=prove_relaxed_fn,
                    join_budget_s=join_budget,
                    power_scope=power_scope,
                    depth=depth,
                    history=history,
                )

                if join_res.status == "FEASIBLE" and join_res.witness is not None:
                    return _NodeOutcome(
                        status="FEASIBLE",
                        witness=join_res.witness,
                        resolved_q=plan.parent_q,
                        report=join_res.report,
                    )

                # 分支 A：大区/重块直解超时 CHILD_UNKNOWN -> 多进程并行递归下拨滑块 C（总核 <= cores_per_lane 零超卖）！
                if (
                    join_res.status == "CHILD_UNKNOWN"
                    and join_res.unknown_indices
                    and depth < config.max_recursion_depth
                    and monotonic() < deadline - 0.3
                ):
                    pools = {k: list(v) for k, v in join_res.pools.items()}
                    rem_u = deadline - monotonic()
                    max_unk_u = max(
                        sum(int(v) for v in (blocks_work[ui].get("规格") or {}).values())
                        + len(blocks_work[ui].get("成品箱") or [])
                        for ui in join_res.unknown_indices
                    )
                    if max_unk_u > 16 and total_machines >= 32:
                        # 44/219 台级大题的 >16 台大区在 Stage-A 仅做了 <=4~6s 快探，主力预算拨给 depth+1 并行切分
                        rec_ratio = 0.55 if (plan_try + 1 < config.max_plans_per_stage) else 0.78
                        try_cap = min(rem_u * 0.78, max(1.6, stage_share * rec_ratio))
                    elif plan_try + 1 < config.max_plans_per_stage:
                        # 中小题或偏斜切分（如 18 台切 17+1）在非末次尝试严格限流，确保后续均衡切分 try=1..3 拿满 Stage-A 预算
                        try_cap = min(3.0, rem_u * 0.28, max(1.4, stage_share * 0.28))
                    else:
                        try_cap = min(rem_u * 0.75, max(1.6, stage_share * 0.65))
                    if depth == 0:
                        _log_progress(
                            config,
                            f"recurse-children d=0->1 unknown={len(join_res.unknown_indices)}/{m} "
                            f"lane_cores={hw_lane.cores_per_lane} slice={try_cap:.1f}s",
                        )
                    rec_outcomes, rec_meta = _execute_parallel_unknown_children(
                        join_res.unknown_indices,
                        blocks_work,
                        config=config,
                        hw_lane=hw_lane,
                        cut_library=cut_library,
                        witness_hub=witness_hub,
                        global_best_sync=global_best_sync,
                        stage_budget_s=try_cap,
                        deadline=deadline,
                        depth_next=depth + 1,
                        solve_leaf_fn=solve_leaf_fn,
                        prove_relaxed_fn=prove_relaxed_fn,
                        history=history,
                    )
                    if history is not None:
                        history.append(
                            {
                                "depth": depth,
                                "m": m,
                                "unknown_count": len(join_res.unknown_indices),
                                "event": "parallel_unknown_recursion",
                                **rec_meta,
                            }
                        )
                    for u_idx in join_res.unknown_indices:
                        sub_out = rec_outcomes.get(u_idx)
                        if sub_out is not None and sub_out.status == "FEASIBLE" and sub_out.witness is not None:
                            pools[u_idx] = [sub_out.witness]
                            if witness_hub is not None:
                                witness_hub.publish_witness(blocks_work[u_idx], sub_out.witness)
                    all_heavy_solved = all(
                        bool(pools.get(u_i)) for u_i in join_res.unknown_indices
                    )

                    if all_heavy_solved and monotonic() < deadline - 0.15:
                        rejoin_res = solve_and_join_children(
                            plan.parent_q,
                            blocks_work,
                            cut_library=cut_library,
                            solve_leaf_fn=_hybrid_child_solver,
                            prove_relaxed_fn=prove_relaxed_fn,
                            initial_pools=pools,
                            interface_policy=config.interface_policy,
                            power_policy=config.power_policy,
                            budget_s=max(0.3, min(deadline - monotonic(), stage_share * 0.5)),
                            max_witnesses=config.max_witnesses,
                            max_conflict_rounds=config.max_conflict_rounds,
                            workers=hw_lane.threads_per_leaf,
                        )
                        if rejoin_res.status == "FEASIBLE" and rejoin_res.witness is not None:
                            return _NodeOutcome(
                                status="FEASIBLE",
                                witness=rejoin_res.witness,
                                resolved_q=plan.parent_q,
                                report=rejoin_res.report,
                            )
                        join_res = rejoin_res

                # 分支 B：跨缝对口冲突且 m >= 3 -> 优先尝试相邻冲突两块局部二合一重分！
                if (
                    join_res.status == "SEAM_CONFLICT"
                    and m >= 3
                    and depth < config.max_recursion_depth
                    and monotonic() < deadline - 0.4
                ):
                    cand_pairs = list(join_res.conflict_pairs)
                    if not cand_pairs:
                        cand_pairs = [
                            (a, b)
                            for a in range(m)
                            for b in range(a + 1, m)
                        ]
                    for i_p, j_p in cand_pairs[:2]:
                        if monotonic() >= deadline - 0.35:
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
                            deadline=monotonic()
                            + min(deadline - monotonic() - 0.15, max(0.4, stage_share * 0.45)),
                            depth=depth + 1,
                            solve_leaf_fn=solve_leaf_fn,
                            prove_relaxed_fn=prove_relaxed_fn,
                            history=history,
                            hw_profile=hw_lane,
                            witness_hub=witness_hub,
                            global_best_sync=global_best_sync,
                        )
                        if merge_out.status != "FEASIBLE" or merge_out.witness is None:
                            continue
                        reduced_blocks: list[dict[str, Any]] = []
                        reduced_pools: dict[int, list[Any]] = {}
                        for orig_idx in range(m):
                            if orig_idx in (i_p, j_p):
                                continue
                            new_idx = len(reduced_blocks)
                            reduced_blocks.append(blocks_work[orig_idx])
                            reduced_pools[new_idx] = list(join_res.pools.get(orig_idx, ()))
                        merged_slot = len(reduced_blocks)
                        reduced_blocks.append(merged_ij)
                        reduced_pools[merged_slot] = [merge_out.witness]

                        merged_join = solve_and_join_children(
                            plan.parent_q,
                            reduced_blocks,
                            cut_library=cut_library,
                            solve_leaf_fn=_hybrid_child_solver,
                            prove_relaxed_fn=prove_relaxed_fn,
                            initial_pools=reduced_pools,
                            interface_policy=config.interface_policy,
                            power_policy=config.power_policy,
                            budget_s=max(0.25, deadline - monotonic()),
                            max_witnesses=config.max_witnesses,
                            max_conflict_rounds=config.max_conflict_rounds,
                            workers=hw_lane.threads_per_leaf,
                        )
                        if merged_join.status == "FEASIBLE" and merged_join.witness is not None:
                            if history is not None:
                                history.append(
                                    {
                                        "depth": depth,
                                        "m": m,
                                        "merged_pair": [i_p, j_p],
                                        "event": "local_merge_resolved",
                                    }
                                )
                            return _NodeOutcome(
                                status="FEASIBLE",
                                witness=merged_join.witness,
                                resolved_q=plan.parent_q,
                                report=merged_join.report,
                            )

                if len(cut_library) == cuts_before or join_res.status != "CHILD_INFEASIBLE":
                    avoid_plans_by_m[m].append({"blocks": plan.blocks})

    return _NodeOutcome(status="UNKNOWN", resolved_q=norm_q)


def _is_full_219_factory(q: dict[str, Any]) -> bool:
    w_root, h_root = (int(v) for v in q.get("根框", [70, 70]))
    return (
        [int(v) for v in q["框"]] == [0, 0, 70, 70]
        and [w_root, h_root] == [70, 70]
        and not q.get("过界带")
        and sum(int(v) for v in (q.get("规格") or {}).values()) == 219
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
    target_empty_rect: list[int] | None,
    initial_lb: tuple[int, int],
    sl_fn: Callable[..., Any],
    pr_fn: Callable[..., bool] | None,
    lane_tmpdir: str,
) -> None:
    """单条根分法 Portfolio 车道独立进程（通过无锁 hub_dir 实时互通永久割、正例见证、租约与全局下界）。"""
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
    try:
        n_lanes_eff = max(1, int(base_cfg.portfolio_lanes or 1))
        my_order = work_units[lane_idx::n_lanes_eff] + [
            u for i_u, u in enumerate(work_units) if (i_u % n_lanes_eff) != lane_idx
        ]
        for idx_u, unit in enumerate(my_order):
            rem = deadline - monotonic()
            if rem <= 0.10:
                break
            if not lease_book.try_acquire(unit.unit_id, owner_tag):
                continue
            held_unit_id = unit.unit_id
            est_my_share = max(1, (len(my_order) - idx_u + n_lanes_eff - 1) // n_lanes_eff)
            unit_slice = rem if est_my_share <= 1 else max(1.5, rem * 0.68)
            unit_deadline = min(deadline, monotonic() + unit_slice)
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
                f"gap={unit.wall_gap_hint} rect={eff_er} slice={unit_slice:.1f}s cuts={len(lane_lib)}",
            )
            out_u = solve_node(
                norm_q,
                config=cfg_u,
                cut_library=lane_lib,
                deadline=unit_deadline,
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
                    "wall_gap_hint": unit.wall_gap_hint,
                    "seed_stride": unit.seed_stride,
                    "status": out_u.status,
                }
            )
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
                return
        conn.send(("done", lane_idx, os.getpid(), None, executed_units, lane_history))
    except BaseException as exc:
        try:
            conn.send(("err", lane_idx, os.getpid(), f"{type(exc).__name__}: {exc}", executed_units, lane_history))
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
    """执行多机确定性分片（`--shard-id` / `--num-shards`）及单机多车道 Portfolio 并行根切分探索。"""
    cand_er = [target_empty_rect] if target_empty_rect is not None else None
    work_units = plan_root_work_units(
        norm_q,
        root_k=root_k,
        candidate_empty_rects=cand_er,
        facility_policy=cfg.facility_policy,
        num_shards=cfg.num_shards,
        shard_id=cfg.shard_id,
        max_units_per_rect=max(12, cfg.num_shards * max(2, hw.portfolio_lanes) * 3),
        base_seed=cfg.seed,
        min_units_per_shard=max(1, hw.portfolio_lanes),
    )

    lane_hw = HardwareProfile(
        total_cores=hw.cores_per_lane,
        mem_gib=round(max(0.5, hw.mem_gib / hw.portfolio_lanes), 3),
        portfolio_lanes=1,
        subblock_pool_workers=hw.subblock_pool_workers,
        threads_per_leaf=hw.threads_per_leaf,
    )

    # 单车道分片模式（如 num_shards > 1 且 portfolio_lanes == 1）：本进程顺序消费归属本分片的正交工作单元
    if hw.portfolio_lanes <= 1 or not is_multiprocess_safe_callable(sl_fn) or "fork" not in multiprocessing.get_all_start_methods():
        lease_book = WorkLeaseBook(cfg.shared_hub_dir)
        owner = f"shard{cfg.shard_id}-main"
        executed: list[dict[str, Any]] = []
        for idx_u, unit in enumerate(work_units):
            rem = deadline - monotonic()
            if rem <= 0.08:
                break
            if not lease_book.try_acquire(unit.unit_id, owner):
                continue
            held_single_uid: str | None = unit.unit_id
            try:
                rem_slots = max(1, len(work_units) - idx_u)
                slice_s = rem if rem_slots <= 1 else max(1.2, rem * 0.68)
                u_deadline = min(deadline, monotonic() + slice_s)
                cfg_u = _apply_work_unit_to_config(cfg, unit, lane_hw)
                eff_er = (
                    list(unit.empty_rect_candidate)
                    if unit.empty_rect_candidate is not None
                    else target_empty_rect
                )
                _log_progress(
                    cfg_u,
                    f"unit-start lane=0 unit={unit.unit_id[:8]} ord={unit.ordinal} "
                    f"root_k={unit.root_k} storage={unit.storage_policy_hint} "
                    f"gap={unit.wall_gap_hint} rect={eff_er} slice={slice_s:.1f}s cuts={len(lib)}",
                )
                out_u = solve_node(
                    norm_q,
                    config=cfg_u,
                    cut_library=lib,
                    deadline=u_deadline,
                    depth=0,
                    root_k=unit.root_k,
                    target_empty_rect=eff_er,
                    best_lower_bound=eff_lb,
                    solve_leaf_fn=sl_fn,
                    prove_relaxed_fn=pr_fn,
                    history=history,
                    hw_profile=lane_hw,
                    witness_hub=witness_hub,
                    global_best_sync=global_sync,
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
                    "wall_gap_hint": unit.wall_gap_hint,
                    "seed_stride": unit.seed_stride,
                    "status": out_u.status,
                }
            )
            if out_u.status == "FEASIBLE" and out_u.witness is not None:
                return out_u, executed, {os.getpid()}
        # 受限提示/分片子空间未搜出解时严格返回 UNKNOWN (proven_infeasible=False)，严守完备性！
        return _NodeOutcome(status="UNKNOWN", proven_infeasible=False, resolved_q=norm_q), executed, {os.getpid()}

    # 多车道 Portfolio 并行进程模式（12~48 核机器开 2~3 路并发探索不同根切分，首胜即停！）
    from .accept import safe_tmpdir

    mp_ctx = multiprocessing.get_context("fork")
    tmp_root = safe_tmpdir()
    with TemporaryDirectory(prefix="portfolio-", dir=str(tmp_root)) as port_td:
        port_tmp = Path(port_td)
        hub_dir = cfg.shared_hub_dir if cfg.shared_hub_dir is not None else (port_tmp / "intra_node_hub")
        hub_dir.mkdir(parents=True, exist_ok=True)
        if cfg.shared_hub_dir is None:
            lib.attach_shared_hub(hub_dir, shard_id=cfg.shard_id, export_existing=True)

        active: dict[Connection, tuple[int, multiprocessing.Process]] = {}
        lane_pids: set[int] = set()
        executed_all: list[dict[str, Any]] = []
        winner_outcome: _NodeOutcome | None = None

        try:
            n_lanes = min(hw.portfolio_lanes, max(1, len(work_units)))
            for lane_i in range(n_lanes):
                r_conn, w_conn = mp_ctx.Pipe(duplex=False)
                lane_tdir = str(port_tmp / f"lane_{lane_i}")
                cfg_for_lane = copy.copy(cfg)
                cfg_for_lane.portfolio_lanes = n_lanes
                proc = mp_ctx.Process(
                    target=_portfolio_lane_worker_entry,
                    args=(
                        w_conn,
                        lane_i,
                        norm_q,
                        cfg_for_lane,
                        lane_hw,
                        work_units,
                        str(hub_dir),
                        str(cfg.run_dir) if cfg.run_dir is not None else None,
                        deadline,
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
                ready = wait_connections(list(active.keys()), timeout=0.05)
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
                    proc.join(timeout=0.10)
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
                        elif tag == "err":
                            raise RuntimeError(f"Portfolio 车道 {lane_i} 异常: {out_obj}")

                if winner_outcome is not None:
                    break

                for r_conn, (_, proc) in list(active.items()):
                    if not proc.is_alive() and not r_conn.poll():
                        active.pop(r_conn, None)
                        r_conn.close()
                        proc.join(timeout=0.05)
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
    return _NodeOutcome(status="UNKNOWN", proven_infeasible=False, resolved_q=norm_q), executed_all, lane_pids


def solve_contract(
    q: dict[str, Any],
    *,
    config: SolverConfig | None = None,
    cut_library: CutLibrary | None = None,
    budget_s: float = 30.0,
    root_k: int | None = None,
    target_empty_rect: Sequence[int] | None = None,
    best_lower_bound: tuple[int, int] = (0, 0),
    solve_leaf_fn: Callable[..., Any] | None = None,
    prove_relaxed_fn: Callable[..., bool] | None = None,
    _checkpoint_managed_externally: bool = False,
) -> SolveResult:
    """对任意统一契约 q 执行同构递归滑块求解、权威验收及原子增量落盘。"""
    cfg = config or SolverConfig()
    norm_q = normalize_contract(q)
    validate_subblock_contract(norm_q)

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
                "target_empty_rect": list(target_empty_rect) if target_empty_rect is not None else None,
                "verify_full_dynamic": cfg.verify_full_dynamic,
                "shard_id": cfg.shard_id,
                "num_shards": cfg.num_shards,
            }
        )
        is_219_req = _is_full_219_factory(norm_q)

        # --resume 快速恢复：若该契约已完成求解/证死，直接从检查点返回！
        if ckpt is not None and cfg.resume:
            prev_rec = ckpt.state.get("completed_contracts", {}).get(q_key)
            if isinstance(prev_rec, dict):
                if prev_rec.get("status") == "FEASIBLE" and (
                    not (is_219_req and cfg.verify_full_dynamic) or prev_rec.get("certified") is True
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
        deadline = start_t + max(0.1, float(budget_s))

        eff_er = (
            [int(v) for v in target_empty_rect]
            if target_empty_rect is not None
            else (norm_q["空地"][0] if norm_q.get("空地") else None)
        )
        eff_lb = best_lower_bound
        if ckpt is not None and cfg.resume and ckpt.state.get("incumbent_certified") is True:
            saved_L = tuple(int(x) for x in ckpt.state.get("incumbent_L", [0, 0]))
            if saved_L > eff_lb:
                eff_lb = saved_L
        g_L = global_sync.read_global_best_L()
        if is_strictly_better_score(g_L, eff_lb):
            eff_lb = g_L

        if (
            eff_er is not None
            and not cfg.optimize_empty_rect
            and can_prune_by_bound(
                int(eff_er[2]) * int(eff_er[3]),
                min(int(eff_er[2]), int(eff_er[3])),
                eff_lb,
            )
        ):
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
            (is_219_req or total_machines_root >= 10)
            and float(budget_s) >= 2.0
            and is_multiprocess_safe_callable(sl_fn)
        )
        hw = cfg.build_hardware_profile(
            target_m=(int(root_k) if (root_k is not None and int(root_k) >= 2) else 8),
            enable_portfolio=(want_portfolio or cfg.portfolio_lanes is not None),
        )
        sharded_units_executed: list[dict[str, Any]] = []
        portfolio_pids: set[int] = set()

        use_sharded_or_portfolio = (
            (cfg.num_shards > 1 or hw.portfolio_lanes > 1)
            and (is_219_req or total_machines_root >= 10)
        )
        if use_sharded_or_portfolio:
            outcome, sharded_units_executed, portfolio_pids = _run_sharded_or_portfolio_root(
                norm_q,
                cfg=cfg,
                hw=hw,
                lib=lib,
                witness_hub=witness_hub,
                global_sync=global_sync,
                deadline=deadline,
                root_k=root_k,
                target_empty_rect=eff_er,
                eff_lb=eff_lb,
                sl_fn=sl_fn,
                pr_fn=pr_fn,
                history=history,
            )
        else:
            _log_progress(
                cfg,
                f"unit-start direct root_k={root_k} rect={eff_er} "
                f"cores={hw.total_cores} budget={budget_s:.1f}s cuts={len(lib)}",
            )
            outcome = solve_node(
                norm_q,
                config=cfg,
                cut_library=lib,
                deadline=deadline,
                depth=0,
                root_k=root_k,
                target_empty_rect=target_empty_rect,
                best_lower_bound=eff_lb,
                solve_leaf_fn=sl_fn,
                prove_relaxed_fn=pr_fn,
                history=history,
                hw_profile=hw,
                witness_hub=witness_hub,
                global_best_sync=global_sync,
            )
        cuts_delta = len(lib) - cuts_start

        if outcome.status != "FEASIBLE" or outcome.witness is None:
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
                    "hardware": {
                        "total_cores": hw.total_cores,
                        "mem_gib": hw.mem_gib,
                        "portfolio_lanes": hw.portfolio_lanes,
                        "subblock_pool_workers": hw.subblock_pool_workers,
                        "threads_per_leaf": hw.threads_per_leaf,
                    },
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
        manifest = outcome.witness.manifest
        resolved_er = resolved_q["空地"][0] if resolved_q.get("空地") else eff_er
        is_219 = _is_full_219_factory(resolved_q)
        verify_dir = (cfg.out_dir / "verify") if (ckpt is not None and cfg.out_dir is not None) else cfg.out_dir

        if is_219 and cfg.verify_full_dynamic:
            rep = certify_full_factory(
                manifest,
                target_empty_rect=resolved_er,
                out_dir=verify_dir,
                workers=cfg.workers,
            )
            if not rep.passed:
                res_fail = SolveResult(
                    status="CERTIFICATION_FAILED",
                    witness=outcome.witness,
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
            else:
                res_fail = SolveResult(
                    status="FEASIBLE",
                    witness=outcome.witness,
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
            final_res = res_fail
        else:
            is_closed = len(resolved_q.get("过界带") or []) == 0
            allow_outer = str((resolved_q.get("供电") or {}).get("mode", "")) != "self_contained"
            rep = run_simulator_check(
                manifest,
                zero_step=is_closed,
                frame=resolved_q["框"],
                target_empty_rect=resolved_er,
                extra_reserves=resolved_q.get("空地") or [],
                allow_outer_poles=allow_outer,
                out_dir=verify_dir,
            )
            if not rep.passed:
                final_res = SolveResult(
                    status="CERTIFICATION_FAILED",
                    witness=outcome.witness,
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
                    witness=outcome.witness,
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

        final_res.stats.update(
            {
                "witness_hub_total": len(witness_hub),
                "witness_hub_hits": witness_hub.stats["lookup_hits"],
                "hardware": {
                    "total_cores": hw.total_cores,
                    "mem_gib": hw.mem_gib,
                    "portfolio_lanes": hw.portfolio_lanes,
                    "subblock_pool_workers": hw.subblock_pool_workers,
                    "threads_per_leaf": hw.threads_per_leaf,
                },
                "shard_id": cfg.shard_id,
                "num_shards": cfg.num_shards,
                "work_units": sharded_units_executed,
                "portfolio_pids": sorted(portfolio_pids),
            }
        )
        if is_219 and final_res.status == "FEASIBLE" and final_res.certified:
            global_sync.publish_global_best(
                final_res.best_score,
                final_res.verified_empty_rect,
                certified=True,
                shard_id=cfg.shard_id,
            )

        if ckpt is not None:
            if final_res.status == "FEASIBLE" and (not (is_219 and cfg.verify_full_dynamic) or final_res.certified):
                ckpt.save_best_bundle(final_res, tag="single_contract")
                if is_219 and final_res.certified:
                    cur_L = tuple(int(x) for x in ckpt.state.get("incumbent_L", [0, 0]))
                    if is_strictly_better_score(final_res.best_score, cur_L):
                        ckpt.state["incumbent_L"] = [final_res.best_score[0], final_res.best_score[1]]
                        ckpt.state["incumbent_certified"] = True
                        ckpt.state["best_empty_rect"] = final_res.verified_empty_rect
            ckpt.state.setdefault("completed_contracts", {})[q_key] = {
                "status": final_res.status,
                "proven_infeasible": False,
                "certified": final_res.certified,
                "score": list(final_res.best_score),
                "budget_s": float(budget_s),
            }
            ckpt.state["total_cuts"] = len(lib)
            ckpt.save_state()
            ckpt.append_progress(
                {
                    "phase": "solve_contract",
                    "frame": resolved_q["框"],
                    "status": final_res.status,
                    "certified": final_res.certified,
                    "score": list(final_res.best_score),
                    "cuts_recorded": cuts_delta,
                    "total_cuts": len(lib),
                    "elapsed_s": round(final_res.elapsed_s, 3),
                }
            )
        return final_res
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
    per_width_budget_s: float = 30.0,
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
    global_sync = GlobalBestSync(cfg.shared_hub_dir, shard_id=cfg.shard_id)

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
                    best_feasible_w = w if best_feasible_w is None else min(best_feasible_w, w)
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
    per_candidate_budget_s: float = 120.0,
    root_k: int | None = None,
    initial_lower_bound: tuple[int, int] = (0, 0),
    solve_leaf_fn: Callable[..., Any] | None = None,
    prove_relaxed_fn: Callable[..., bool] | None = None,
) -> tuple[tuple[int, int], SolveResult | None, list[dict[str, Any]]]:
    """在候选目标空矩形序列上按 (面积, 短边) 字典序寻优（仅在整厂动态权威认证全过时更新 L，支持 --resume 断点续跑与跨机 global_best.json 热剪枝）。"""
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
                    incumbent_L = saved_L
                    restored_best = ckpt.load_best_result(total_cuts=len(lib))
                    if restored_best is not None and restored_best.certified:
                        best_result = restored_best

        trace: list[dict[str, Any]] = []
        for idx, er in enumerate(candidate_rects):
            rx, ry, rw, rh = (int(v) for v in er)
            r_key = f"{rx},{ry},{rw},{rh}"
            cand_score = rect_score([rx, ry, rw, rh])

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
                        "rect": [rx, ry, rw, rh],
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
                        "rect": [rx, ry, rw, rh],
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
                empty_rect=[rx, ry, rw, rh],
            )
            sub_cfg = copy.copy(cfg)
            sub_cfg.optimize_empty_rect = False
            if cfg.run_dir is not None:
                sub_cfg.out_dir = cfg.run_dir / "rounds" / f"cand_{idx}_{rw}x{rh}"

            res = solve_contract(
                q,
                config=sub_cfg,
                cut_library=lib,
                budget_s=per_candidate_budget_s,
                root_k=root_k,
                target_empty_rect=[rx, ry, rw, rh],
                best_lower_bound=incumbent_L,
                solve_leaf_fn=solve_leaf_fn,
                prove_relaxed_fn=prove_relaxed_fn,
                _checkpoint_managed_externally=True,
            )

            # 硬门禁：唯有 res.certified 为 True（即全套静态+动态认证全部为 True）才允许更新下界 L！
            updated = False
            if res.status == "FEASIBLE" and res.certified and is_strictly_better_score(res.best_score, incumbent_L):
                incumbent_L = res.best_score
                best_result = res
                updated = True
                global_sync.publish_global_best(
                    incumbent_L,
                    res.verified_empty_rect or [rx, ry, rw, rh],
                    certified=True,
                    shard_id=cfg.shard_id,
                )

            if ckpt is not None:
                if updated:
                    ckpt.save_best_bundle(res, tag=f"219_{r_key}")
                    ckpt.state["incumbent_L"] = [incumbent_L[0], incumbent_L[1]]
                    ckpt.state["incumbent_certified"] = True
                    ckpt.state["best_empty_rect"] = [rx, ry, rw, rh]
                ckpt.state.setdefault("completed_candidates", {})[r_key] = {
                    "rect": [rx, ry, rw, rh],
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
                        "rect": [rx, ry, rw, rh],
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
                f"candidate-done rect={[rx, ry, rw, rh]} status={res.status} "
                f"certified={res.certified} L={list(incumbent_L)} "
                f"cuts={len(lib)} elapsed={res.elapsed_s:.2f}s",
            )
            trace.append(
                {
                    "rect": [rx, ry, rw, rh],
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
        description="零补丁同构递归滑块 LBBD 分块求解器（全层级共享完备 CutLibrary + 原子增量断点续跑）",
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
        help="显式指定根层分块数 K（默认由天花板滑块按需自动决定）",
    )
    parser.add_argument(
        "--empty-rect",
        type=str,
        default=None,
        help="目标全局空矩形 X,Y,W,H（例如 56,0,14,14）；也可传分号分隔的多个候选按序寻优",
    )
    parser.add_argument(
        "--optimize-empty-rect",
        action="store_true",
        help="在根层开启空矩形 (面积, 短边) 字典序联合优化",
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
        help="跨缝接口格位协调策略开关（默认: PARALLEL_POOL_JOIN）",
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
    parser.add_argument(
        "--no-product-merge",
        action="store_true",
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

    parser.add_argument("--budget", type=float, default=30.0, help="求解预算秒数（默认: 30）")
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="并行核数上限兼容别名（未指定时由 HardwareProfile.detect() 自动探测真实可用核数）",
    )
    parser.add_argument(
        "--total-workers",
        type=int,
        default=None,
        help="节点可用总 CPU 核数上限（覆盖自动探测，自动做三级无超卖配核）",
    )
    parser.add_argument(
        "--mem-gib",
        type=float,
        default=None,
        help="节点可用内存 GiB 上限（覆盖 /proc/meminfo 与 cgroup 自动探测）",
    )
    parser.add_argument(
        "--portfolio-lanes",
        type=int,
        default=None,
        help="覆盖多路根分法 Portfolio 并发车道数（默认按核数与内存自动规划）",
    )
    parser.add_argument(
        "--subblock-workers",
        type=int,
        default=None,
        help="覆盖单车道同层子块真多进程并行池大小（默认按核数与内存自动规划）",
    )
    parser.add_argument(
        "--leaf-threads",
        type=int,
        default=None,
        help="覆盖单子块内部 CP-SAT / 摆块并发线程数（默认按核数与内存自动规划）",
    )
    parser.add_argument(
        "--shard-id",
        type=int,
        default=0,
        help="多机确定性分片当前机器编号 0 .. S-1（默认: 0）",
    )
    parser.add_argument(
        "--num-shards",
        type=int,
        default=1,
        help="多机确定性分片总分片数 S >= 1（默认: 1）",
    )
    parser.add_argument(
        "--shared-hub-dir",
        type=Path,
        default=None,
        help="跨进程/跨机无锁 CRDT 热共享目录（实时同步 shared_cuts.jsonl / shared_witnesses.jsonl / global_best.json）",
    )
    parser.add_argument("--seed", type=int, default=317, help="随机种子（默认: 317）")
    parser.add_argument(
        "--run-dir",
        type=Path,
        default=None,
        help="持久化检查点目录（自动维护 cuts.jsonl、progress.jsonl、state.json 与 best/）",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="从 --run-dir 自动恢复已验证永久割库、最优下界 L 与已完成进度无缝续跑",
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
        help="对 219 整厂仅跑 endfield-sim --走 0 静态核验（跳过动态探针，不产出认证下界 L）",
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
        allow_product_merge=(not args.no_product_merge),
        half_leaf_three_way=(not args.no_half_leaf_three_way),
    )

    if args.num_shards < 1 or not (0 <= args.shard_id < args.num_shards):
        parser.error(f"分片参数非法: 要求 0 <= --shard-id ({args.shard_id}) < --num-shards ({args.num_shards})")

    auto_hw = HardwareProfile.detect(
        total_workers=(
            args.total_workers
            if args.total_workers is not None
            else args.workers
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
        verify_full_dynamic=(not args.skip_dynamic),
        run_dir=eff_run_dir,
        resume=bool(args.resume),
        out_dir=eff_run_dir,
        log_progress=True,
    )

    shared_cuts_jl = (eff_hub_dir / "shared_cuts.jsonl") if eff_hub_dir is not None else None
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

        # 若 --case 219 且 --empty-rect 传入分号分隔的多组候选矩形，直接进入候选序列字典序寻优（支持逐轮断点续跑）
        if args.empty_rect and ";" in args.empty_rect and args.contract is None and args.case == "219":
            cands = []
            for seg in args.empty_rect.split(";"):
                seg = seg.strip()
                if not seg:
                    continue
                vals = [int(x.strip()) for x in seg.split(",")]
                if len(vals) != 4:
                    raise ValueError(f"每个候选空矩形须为 X,Y,W,H: {seg}")
                cands.append(vals)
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
                "verified_empty_rect": best_res.verified_empty_rect if best_res is not None else None,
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
            target_er = [int(x.strip()) for x in args.empty_rect.split(",")]
            if len(target_er) != 4:
                raise ValueError("--empty-rect 须包含 4 个整数 X,Y,W,H")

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
