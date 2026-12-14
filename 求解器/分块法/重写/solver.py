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
from .seam import _FallbackWitness, solve_and_join_children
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

    def __post_init__(self) -> None:
        if not isinstance(self.power_policy, PowerPolicy):
            self.power_policy = PowerPolicy(self.power_policy)
        if not isinstance(self.interface_policy, InterfacePolicy):
            self.interface_policy = InterfacePolicy(self.interface_policy)
        self.workers = max(1, int(self.workers))
        if self.run_dir is not None:
            self.run_dir = Path(self.run_dir)
        if self.out_dir is not None:
            self.out_dir = Path(self.out_dir)
        if self.run_dir is None and self.out_dir is not None:
            self.run_dir = self.out_dir
        elif self.out_dir is None and self.run_dir is not None:
            self.out_dir = self.run_dir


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
                self.state["completed_widths"][w_str] = {
                    "status": row.get("status", "UNKNOWN"),
                    "proven_infeasible": bool(row.get("proven_infeasible", False)),
                    "certified": bool(row.get("certified", False)),
                    "budget_s": float(row.get("budget_s", 0.0)),
                    "elapsed_s": float(row.get("elapsed_s", 0.0)),
                }
                if row.get("status") == "FEASIBLE":
                    w_int = int(row["width"])
                    cur_best = self.state["best_width_44"]
                    if cur_best is None or w_int < int(cur_best):
                        self.state["best_width_44"] = w_int
            elif phase == "optimize_219_candidate" and row.get("rect_key"):
                r_key = str(row["rect_key"])
                self.state["completed_candidates"][r_key] = {
                    "rect": row.get("rect"),
                    "status": row.get("status", "UNKNOWN"),
                    "proven_infeasible": bool(row.get("proven_infeasible", False)),
                    "certified": bool(row.get("certified", False)),
                    "score": list(row.get("score", [0, 0])),
                    "budget_s": float(row.get("budget_s", 0.0)),
                }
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


def _direct_leaf_budget(total_units: int, rem_s: float, can_subdivide: bool) -> float:
    """按块内实体规模自适应分配直解预算（绝不设 n > 10 硬禁令！）。"""
    if not can_subdivide or total_units <= 4:
        return rem_s
    if total_units <= 14:
        return min(rem_s, max(0.45, rem_s * 0.65))
    if total_units <= 30:
        return min(6.0, max(0.40, rem_s * 0.28))
    if total_units <= 60:
        return min(3.0, max(0.35, rem_s * 0.14))
    return 0.0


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
) -> _NodeOutcome:
    """统一同构递归节点求解：直解优先 -> 证死产宽割 -> 超时下拨滑块 C -> 跨缝消解与局部二合一重分。"""
    norm_q = normalize_contract(q)
    total_machines = sum(int(v) for v in (norm_q.get("规格") or {}).values())
    total_units = total_machines + len(norm_q.get("成品箱") or [])
    need_root_decide = _needs_root_facility_decision(norm_q, config, depth)
    power_scope = (
        "self_contained"
        if config.power_policy == PowerPolicy.SELF_CONTAINED
        else "relaxed_ignore"
    )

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

        rem = deadline - monotonic()
        leaf_budget = _direct_leaf_budget(total_units, rem, can_subdivide)
        if leaf_budget >= 0.05:
            leaf_res = solve_leaf_fn(
                norm_q,
                leaf_budget,
                max_witnesses=1 if depth == 0 else config.max_witnesses,
                workers=config.workers,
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
        sub_units = sum(int(v) for v in (sub_q.get("规格") or {}).values()) + len(
            sub_q.get("成品箱") or []
        )
        direct_res = solve_leaf_fn(
            sub_q, sub_budget_s, max_witnesses=max_witnesses, workers=workers
        )
        if direct_res.status == "FEASIBLE" or getattr(direct_res, "proven_infeasible", False):
            return direct_res
        if depth + 1 <= config.max_recursion_depth and sub_units >= 4 and sub_budget_s >= 0.8:
            sub_cfg = copy.copy(config)
            sub_cfg.workers = max(1, int(workers))
            sub_out = solve_node(
                sub_q,
                config=sub_cfg,
                cut_library=cut_library,
                deadline=min(deadline, monotonic() + sub_budget_s),
                depth=depth + 1,
                solve_leaf_fn=solve_leaf_fn,
                prove_relaxed_fn=prove_relaxed_fn,
                history=history,
            )
            if sub_out.status == "FEASIBLE" and sub_out.witness is not None:
                return _StubLeafResult(status="FEASIBLE", witnesses=[sub_out.witness])
        return direct_res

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

                stage_share = max(0.5, rem / rem_stages) if rem_stages > 1 else rem
                part_budget = min(rem * 0.45, max(0.25, stage_share * 0.35))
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
                    workers=config.workers,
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

                blocks_work = [copy.deepcopy(b) for b in plan.blocks]
                if config.power_policy == PowerPolicy.UPPER_COORDINATED_POLE:
                    blocks_work = _assign_upper_coordinated_poles(
                        plan.parent_q, blocks_work, phase_offset=plan_try
                    )

                join_budget = max(0.35, min(deadline - monotonic(), stage_share * 0.75))
                join_res = solve_and_join_children(
                    plan.parent_q,
                    blocks_work,
                    cut_library=cut_library,
                    solve_leaf_fn=solve_leaf_fn,
                    prove_relaxed_fn=prove_relaxed_fn,
                    interface_policy=config.interface_policy,
                    power_policy=config.power_policy,
                    budget_s=join_budget,
                    max_witnesses=config.max_witnesses,
                    max_conflict_rounds=config.max_conflict_rounds,
                    workers=config.workers,
                )

                if join_res.status == "FEASIBLE" and join_res.witness is not None:
                    return _NodeOutcome(
                        status="FEASIBLE",
                        witness=join_res.witness,
                        resolved_q=plan.parent_q,
                        report=join_res.report,
                    )

                # 分支 A：个别重块直解超时 CHILD_UNKNOWN -> 仅对该重块递归下拨滑块 C！
                if (
                    join_res.status == "CHILD_UNKNOWN"
                    and join_res.unknown_indices
                    and depth < config.max_recursion_depth
                    and monotonic() < deadline - 0.3
                ):
                    pools = {k: list(v) for k, v in join_res.pools.items()}
                    all_heavy_solved = True
                    n_unk = len(join_res.unknown_indices)
                    for pos_u, u_idx in enumerate(join_res.unknown_indices):
                        rem_u = deadline - monotonic()
                        if rem_u <= 0.2:
                            all_heavy_solved = False
                            break
                        sub_deadline = monotonic() + max(
                            0.25, (rem_u * 0.80) / max(1, n_unk - pos_u)
                        )
                        sub_out = solve_node(
                            blocks_work[u_idx],
                            config=config,
                            cut_library=cut_library,
                            deadline=sub_deadline,
                            depth=depth + 1,
                            solve_leaf_fn=solve_leaf_fn,
                            prove_relaxed_fn=prove_relaxed_fn,
                            history=history,
                        )
                        if sub_out.status == "FEASIBLE" and sub_out.witness is not None:
                            pools[u_idx] = [sub_out.witness]
                        else:
                            all_heavy_solved = False
                            break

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
                            workers=config.workers,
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
                            workers=config.workers,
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
            lib = CutLibrary.from_run_dir(cfg.run_dir, resume=cfg.resume)
            owns_lib = True
        else:
            lib = cut_library
    else:
        lib = cut_library if cut_library is not None else CutLibrary()

    try:
        q_key = canonical_digest(
            {
                "q": norm_q,
                "root_k": root_k,
                "target_empty_rect": list(target_empty_rect) if target_empty_rect is not None else None,
                "verify_full_dynamic": cfg.verify_full_dynamic,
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
                stats={"total_cuts": len(lib)},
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
        lib = CutLibrary.from_run_dir(cfg.run_dir, resume=cfg.resume)
        owns_lib = True
    else:
        lib = CutLibrary()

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
                or float(per_width_budget_s) <= float(prev.get("budget_s", 0.0))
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
    """在候选目标空矩形序列上按 (面积, 短边) 字典序寻优（仅在整厂动态权威认证全过时更新 L，支持 --resume 断点续跑）。"""
    cfg = config or SolverConfig(verify_full_dynamic=True)
    ckpt = RunCheckpoint(cfg.run_dir, resume=cfg.resume) if cfg.run_dir is not None else None
    owns_lib = False
    if cut_library is not None:
        lib = cut_library
    elif cfg.run_dir is not None:
        lib = CutLibrary.from_run_dir(cfg.run_dir, resume=cfg.resume)
        owns_lib = True
    else:
        lib = CutLibrary()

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
                or float(per_candidate_budget_s) <= float(prev.get("budget_s", 0.0))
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
                        "total_cuts": len(lib),
                        "elapsed_s": round(res.elapsed_s, 3),
                    }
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
    parser.add_argument("--workers", type=int, default=2, help="并行线程/核数上限（默认: 2）")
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

    cfg = SolverConfig(
        power_policy=PowerPolicy(args.power_policy),
        interface_policy=InterfacePolicy(args.interface_policy),
        facility_policy=fp,
        direct_mode=args.direct_mode,
        allow_boundary_bridge=(not args.no_boundary_bridge),
        workers=args.workers,
        seed=args.seed,
        optimize_empty_rect=bool(args.optimize_empty_rect),
        verify_full_dynamic=(not args.skip_dynamic),
        run_dir=eff_run_dir,
        resume=bool(args.resume),
        out_dir=eff_run_dir,
    )

    if args.cuts_db is not None and eff_run_dir is not None:
        lib = CutLibrary(args.cuts_db, jsonl_path=eff_run_dir / "cuts.jsonl", load_existing=cfg.resume)
    elif args.cuts_db is not None:
        lib = CutLibrary(args.cuts_db, load_existing=True)
    elif eff_run_dir is not None:
        lib = CutLibrary.from_run_dir(eff_run_dir, resume=cfg.resume)
    else:
        lib = CutLibrary()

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
        payload = {
            "status": res.status,
            "proven_infeasible": res.proven_infeasible,
            "certified": res.certified,
            "best_score": list(res.best_score),
            "verified_empty_rect": res.verified_empty_rect,
            "cuts_recorded": res.cuts_recorded,
            "total_cuts": len(lib),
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
