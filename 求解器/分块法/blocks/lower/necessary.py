"""基于《游戏规则》的完备静态必要条件检查，共用截止时钟，必要条件严格不严于 verify.check。"""
from __future__ import annotations

from time import monotonic
from typing import NamedTuple

from ortools.sat.python import cp_model as cp

from ..catalog import BOX_SIDE, POLE_SIDE, size
from ..contract import BlockContract, Point, Unit, pole_body
from ..flow import balance
from ..validate import validate
from ..verify.geometry import (
    WallSlotClassification,
    candidate_target_rects,
    classify_wall_slots,
    parse_unit,
)
from .shared import build_pin_slot_vars
from .verdict import Attempt


class _StaticEnv(NamedTuple):
    res_cells: set[Point]
    walls: WallSlotClassification
    eligible_wall_ports: set[tuple[Point, str, str]]
    core_cells: set[Point]
    core_ports: set[tuple[Point, str, str]]
    fixed_pole_cells: set[Point]


def check_necessary(q: BlockContract, deadline: float) -> Attempt | None:
    """检查对一切合法摆法均成立的完备必要条件；仅在严格证伪时返回 complete_space=True 的 EXHAUSTED。"""
    validate(q)
    bal = balance(q)
    if bal:
        return Attempt("EXHAUSTED", None, True, f"material_imbalance:{dict(bal)}")
    if q.core is not None and q.core.xy is None:
        return Attempt("INCOMPLETE", None, False, "unplaced_core")

    env = _collect_static_env(q)
    if isinstance(env, Attempt):
        return env

    if q.target is not None and not candidate_target_rects(q, env.walls, env.core_cells):
        return Attempt("EXHAUSTED", None, True, "target_empty_rect_cannot_fit")

    area_abort = _check_area_lower_bound(q, env)
    if area_abort is not None:
        return area_abort

    if q.pins:
        rem = deadline - monotonic()
        if rem <= 0:
            return Attempt("INCOMPLETE", None, False, "budget_exhausted")
        return _check_pin_windows(q, env, rem)
    return None


def _collect_static_env(q: BlockContract) -> _StaticEnv | Attempt:
    res_cells = {c for res in q.reserves for c in res.cells()}
    walls = classify_wall_slots(q)
    if walls.overlap_conflict:
        return Attempt("EXHAUSTED", None, True, "wall_reserve_overlap")
    if q.quota is not None and len(walls.eligible_indices) < sum(c.count for c in q.quota):
        return Attempt("EXHAUSTED", None, True, "insufficient_eligible_wall_slots")

    eligible_ports: set[tuple[Point, str, str]] = set()
    for idx in walls.eligible_indices:
        w = q.walls[idx]
        wr = walls.wall_rects[idx]
        wp = parse_unit(0, Unit(("仓库取货口", "右" if w.side == "左" else "上"), (wr.x, wr.y)))
        eligible_ports.update((gp.xy, gp.side, gp.io) for gp in wp.ports)

    core_cells: set[Point] = set()
    core_ports: set[tuple[Point, str, str]] = set()
    if q.core is not None and q.core.rect is not None:
        cp_p = parse_unit(0, Unit(("协议核心", q.core.axis), q.core.xy))
        if any(c in res_cells or c in walls.all_cells for c in cp_p.rect.cells()):
            return Attempt("EXHAUSTED", None, True, "core_static_overlap")
        core_cells.update(cp_p.rect.cells())
        core_ports.update((gp.xy, gp.side, gp.io) for gp in cp_p.ports)

    fixed_pole_cells: set[Point] = set()
    for pt in q.power.fixed:
        if pt in q.power.forbidden:
            return Attempt("EXHAUSTED", None, True, "fixed_forbidden_pole_conflict")
        for cell in pole_body(pt).cells():
            if cell in fixed_pole_cells or cell in res_cells or cell in walls.all_cells or cell in core_cells:
                return Attempt("EXHAUSTED", None, True, "fixed_pole_facility_overlap")
            fixed_pole_cells.add(cell)

    return _StaticEnv(res_cells, walls, eligible_ports, core_cells, core_ports, fixed_pole_cells)


def _check_area_lower_bound(q: BlockContract, env: _StaticEnv) -> Attempt | None:
    frame_cells = set(q.frame.cells())
    equip_blocked = (env.res_cells | set(env.walls.all_cells) | env.core_cells | env.fixed_pole_cells) & frame_cells
    machine_area = sum(size(c.name)[0] * size(c.name)[1] * c.count for c in q.specs)
    box_area = len(q.boxes) * BOX_SIDE * BOX_SIDE
    pole_area = (
        POLE_SIDE * POLE_SIDE
        if q.power.mode == "self_contained" and (q.machines + len(q.boxes)) > 0 and not q.power.fixed
        else 0
    )
    need_equip = machine_area + box_area + pole_area
    if need_equip > q.frame.area - len(equip_blocked):
        return Attempt("EXHAUSTED", None, True, f"rigid_area_exceeds_free:{need_equip}>{q.frame.area - len(equip_blocked)}")

    if q.target is not None:
        unit_fixed = (set(env.walls.mandatory_cells) | env.core_cells | env.fixed_pole_cells) & frame_cells
        active_quota_area = 3 * sum(c.count for c in q.quota) if q.quota is not None else 0
        target_area = q.target[0] * q.target[1]
        if need_equip + active_quota_area + len(unit_fixed) + target_area > q.frame.area:
            return Attempt("EXHAUSTED", None, True, "unit_plus_target_area_exceeds_frame")
    return None


def _check_pin_windows(q: BlockContract, env: _StaticEnv, budget_s: float) -> Attempt | None:
    model = cp.CpModel()
    pvars = build_pin_slot_vars(
        q, model, env.res_cells, env.walls, env.eligible_wall_ports,
        env.core_cells, env.core_ports, env.fixed_pole_cells,
    )
    if pvars is None:
        return Attempt("EXHAUSTED", None, True, "empty_pin_window")

    solver = cp.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = budget_s
    status = solver.solve(model)
    if status == cp.MODEL_INVALID:
        raise RuntimeError(f"边口窗口匹配模型非法: {solver.solution_info()}")
    if status == cp.INFEASIBLE:
        return Attempt("EXHAUSTED", None, True, "boundary_pins_unmatchable")
    if status not in (cp.OPTIMAL, cp.FEASIBLE):
        return Attempt("INCOMPLETE", None, False, "pin_window_check_timeout")
    return None
