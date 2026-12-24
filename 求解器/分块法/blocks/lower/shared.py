"""下层共用的设施/供电/空地/刚体 CP-SAT 建模、边口窗口模型与含自动投种的 GridLayout 组装函数。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from time import monotonic

from ortools.sat.python import cp_model as cp

from ..catalog import ORES, SPECS
from ..contract import (
    BlockContract,
    GridLayout,
    Point,
    Rect,
    SIDES,
    Unit,
    covering_pole_coords,
    pole_body,
)
from ..verify.geometry import (
    PlacedPiece,
    WallSlotClassification,
    candidate_target_rects,
    classify_wall_slots,
    derive_grid_layout,
    parse_unit,
)
from .verdict import Attempt

__all__ = [
    "FacilityCpStage",
    "RigidCandidate",
    "assemble_layout",
    "build_facility_cp_stage",
    "build_pin_slot_vars",
    "build_rigid_groups",
    "enumerate_legal_poles",
]


@dataclass(frozen=True, slots=True)
class RigidCandidate:
    var: cp.IntVar
    piece: PlacedPiece
    spec_name: str = ""


@dataclass(frozen=True, slots=True)
class FacilityCpStage:
    """exact_cpsat 与 placement 共用的单一设施/空地/供电/墙口/刚体候选阶段。"""
    res_cells: set[Point]
    walls: WallSlotClassification
    core_piece: PlacedPiece | None
    core_cells: set[Point]
    equip_blocked: set[Point]
    target_choices: tuple[tuple[Rect, cp.IntVar], ...]
    target_by_cell: dict[Point, list[cp.IntVar]]
    pole_vars: dict[Point, cp.IntVar]
    in_pole_occ: dict[Point, list[cp.IntVar]]
    poles_at_cell: dict[Point, list[cp.IntVar]]
    wall_pieces: tuple[PlacedPiece, ...]
    wall_active: tuple[cp.IntVar, ...]
    wall_ores: tuple[dict[str, cp.IntVar], ...]
    machine_groups: tuple[tuple[RigidCandidate, ...], ...]
    box_groups: tuple[tuple[RigidCandidate, ...], ...]


def build_facility_cp_stage(
    q: BlockContract,
    model: cp.CpModel,
    deadline: float,
    *,
    hint_center_pole: bool = False,
) -> FacilityCpStage | Attempt:
    """统一构建目标空地、供电桩、墙口配额及机器/专箱刚体候选 CP 变量（exact_cpsat 与 placement 单一来源）。"""
    res_cells = {c for r in q.reserves for c in r.cells()}
    walls = classify_wall_slots(q)
    if walls.overlap_conflict:
        return Attempt("EXHAUSTED", None, True, "wall_reserve_overlap")
    core_p = parse_unit(0, Unit(("协议核心", q.core.axis), q.core.xy, "核心")) if q.core and q.core.xy else None
    core_cells = set(core_p.rect.cells()) if core_p else set()
    equip_blocked = res_cells | set(walls.all_cells) | core_cells

    t_res = _build_shared_targets(q, model, walls, core_cells)
    if isinstance(t_res, Attempt):
        return t_res
    target_choices, target_by_cell = t_res

    pole_pts = enumerate_legal_poles(q, equip_blocked)
    if pole_pts is None:
        return Attempt("EXHAUSTED", None, True, "illegal_fixed_pole")
    pole_vars, in_pole_occ, poles_at_cell = _build_shared_poles(q, model, pole_pts, hint_center=hint_center_pole)

    m_groups = build_rigid_groups(
        q, model, deadline, equip_blocked, pole_vars,
        [("制造", SPECS[c.name]["机型"], c.name, f"m_{i}") for i, c in enumerate(c for c in q.specs for _ in range(c.count))],
    )
    if isinstance(m_groups, Attempt):
        return m_groups
    b_groups = build_rigid_groups(
        q, model, deadline, equip_blocked, pole_vars,
        [("协议储存箱", "", f"{b.item}:{tuple(sorted(b.rates))}", f"box_{i}") for i, b in enumerate(q.boxes)],
    )
    if isinstance(b_groups, Attempt):
        return b_groups

    wall_pieces, wall_active, wall_ores = _build_shared_walls(q, model, walls, target_by_cell)
    return FacilityCpStage(
        res_cells, walls, core_p, core_cells, equip_blocked,
        target_choices, target_by_cell, pole_vars, in_pole_occ, poles_at_cell,
        wall_pieces, wall_active, wall_ores, m_groups, b_groups,
    )


def _build_shared_targets(
    q: BlockContract, m: cp.CpModel, walls: WallSlotClassification, core_cells: set[Point]
) -> tuple[tuple[tuple[Rect, cp.IntVar], ...], dict[Point, list[cp.IntVar]]] | Attempt:
    by_cell: dict[Point, list[cp.IntVar]] = defaultdict(list)
    if q.target is None:
        return (), by_cell
    cands = candidate_target_rects(q, walls, core_cells)
    if not cands:
        return Attempt("EXHAUSTED", None, True, "target_empty_rect_cannot_fit")
    choices: list[tuple[Rect, cp.IntVar]] = []
    for tr in cands:
        tv = m.new_bool_var("")
        choices.append((tr, tv))
        for c in tr.cells():
            by_cell[c].append(tv)
    m.add_exactly_one([tv for _, tv in choices])
    return tuple(choices), by_cell


def _build_shared_poles(
    q: BlockContract,
    m: cp.CpModel,
    pole_pts: tuple[Point, ...],
    *,
    hint_center: bool,
) -> tuple[dict[Point, cp.IntVar], dict[Point, list[cp.IntVar]], dict[Point, list[cp.IntVar]]]:
    f, fixed_set = q.frame, set(q.power.fixed)
    pole_vars: dict[Point, cp.IntVar] = {}
    in_occ: dict[Point, list[cp.IntVar]] = defaultdict(list)
    ext_occ: dict[Point, list[cp.IntVar]] = defaultdict(list)
    all_occ: dict[Point, list[cp.IntVar]] = defaultdict(list)
    cx, cy = f.x + f.w // 2 - 1, f.y + f.h // 2 - 1
    center_pt = min(pole_pts, key=lambda p: abs(p[0] - cx) + abs(p[1] - cy)) if pole_pts else None
    use_hint = hint_center and q.power.mode != "relaxed_ignore" and (q.machines + len(q.boxes)) > 0 and not fixed_set

    for pt in pole_pts:
        pv = m.new_bool_var("")
        pole_vars[pt] = pv
        if pt in fixed_set:
            m.add(pv == 1)
        elif hint_center:
            m.add_hint(pv, int(use_hint and pt == center_pt))
        for c in pole_body(pt).cells():
            all_occ[c].append(pv)
            (in_occ[c] if f.contains(c) else ext_occ[c]).append(pv)
    for pvs in ext_occ.values():
        if len(pvs) > 1:
            m.add_at_most_one(pvs)
    return pole_vars, in_occ, all_occ


def _build_shared_walls(
    q: BlockContract,
    m: cp.CpModel,
    walls: WallSlotClassification,
    target_by_cell: dict[Point, list[cp.IntVar]],
) -> tuple[tuple[PlacedPiece, ...], tuple[cp.IntVar, ...], tuple[dict[str, cp.IntVar], ...]]:
    w_pieces: list[PlacedPiece] = []
    w_act: list[cp.IntVar] = []
    w_ores: list[dict[str, cp.IntVar]] = []

    for idx, (w, wr) in enumerate(zip(q.walls, walls.wall_rects)):
        wp = parse_unit(0, Unit(("仓库取货口", "右" if w.side == "左" else "上"), (wr.x, wr.y), f"wall_{idx}"))
        w_pieces.append(wp)
        if idx not in walls.eligible_indices:
            av, omap = m.new_int_var(0, 0, ""), {}
        elif q.quota is None:
            av = m.new_int_var(1, 1, "")
            omap = {w.ore: av}
        else:
            omap = {ore: m.new_bool_var("") for ore in ORES}
            av = m.new_bool_var("")
            m.add(av == sum(omap.values()))
            for wc in wp.rect.cells():
                for tv in target_by_cell[wc]:
                    m.add_implication(tv, ~av)
        w_act.append(av)
        w_ores.append(omap)

    if q.quota is not None:
        qd = dict(q.quota)
        for ore in ORES:
            m.add(sum(om.get(ore, 0) for om in w_ores) == qd.get(ore, 0))
    return tuple(w_pieces), tuple(w_act), tuple(w_ores)


def enumerate_legal_poles(
    q: BlockContract, static_blocked: set[Point]
) -> tuple[Point, ...] | None:
    """按题目供电模式枚举全部不越界、不撞静态设施与禁桩的候选供电桩坐标；固定桩非法时返回 None。"""
    f, field = q.frame, Rect(0, 0, *q.root)
    fixed_set, forbid_set = set(q.power.fixed), set(q.power.forbidden)
    bounds = f if q.power.mode in ("self_contained", "fixed_shared") else field
    cands = {
        pt for pt in covering_pole_coords(f, bounds)
        if pt not in forbid_set and static_blocked.isdisjoint(pole_body(pt).cells())
    }

    for pt in fixed_set:
        body = pole_body(pt)
        if pt in forbid_set or field.intersect(body) != body or any(c in static_blocked for c in body.cells()):
            return None
        if q.power.mode == "self_contained" and f.intersect(body) != body:
            return None
        cands.add(pt)
    return tuple(sorted(cands))


def build_rigid_groups(
    q: BlockContract,
    model: cp.CpModel,
    deadline: float,
    static_blocked: set[Point],
    pole_vars: dict[Point, cp.IntVar],
    entries: list[tuple[str, str, str, str]],
) -> tuple[tuple[RigidCandidate, ...], ...] | Attempt:
    """为机器或专箱枚举旋转/平移摆位、供电覆盖与同规格字典序对称破缺（exact_cpsat 与 placement 单一来源）。"""
    forbid_mouths = set(q.rules.forbid_mouth_cells)
    groups: list[tuple[RigidCandidate, ...]] = []
    prev_sym, prev_iv = "", None

    for cat, m_type, sym_key, u_name in entries:
        if monotonic() >= deadline:
            return Attempt("INCOMPLETE", None, False, "budget_exhausted")
        cands = _unit_candidates(q, model, cat, m_type, sym_key, u_name, static_blocked, forbid_mouths, pole_vars)
        if not cands:
            return Attempt("EXHAUSTED", None, True, "rigid_body_cannot_fit")
        model.add_exactly_one([c.var for c in cands])
        iv = model.new_int_var(0, len(cands) - 1, "")
        model.add(iv == sum(k * c.var for k, c in enumerate(cands)))
        if sym_key == prev_sym and prev_iv is not None:
            model.add(prev_iv < iv)
        prev_sym, prev_iv = sym_key, iv
        groups.append(cands)
    return tuple(groups)


def _unit_candidates(
    q: BlockContract,
    model: cp.CpModel,
    cat: str,
    m_type: str,
    sym_key: str,
    u_name: str,
    static_blocked: set[Point],
    forbid_mouths: set[tuple[int, int, str]],
    pole_vars: dict[Point, cp.IntVar],
) -> tuple[RigidCandidate, ...]:
    f = q.frame
    cands: list[RigidCandidate] = []
    for x in range(f.x, f.right):
        for y in range(f.y, f.bottom):
            for orient in SIDES:
                u = (
                    Unit(("制造", m_type, orient), (x, y), u_name, sym_key)
                    if cat == "制造"
                    else Unit(("协议储存箱", orient), (x, y), u_name)
                )
                piece = parse_unit(0, u)
                if f.intersect(piece.rect) != piece.rect or any(c in static_blocked for c in piece.rect.cells()):
                    continue
                if any(f.on_edge((gp.xy[0], gp.xy[1], gp.side)) and (gp.xy[0], gp.xy[1], gp.side) in forbid_mouths for gp in piece.ports):
                    continue
                cov = [pole_vars[pt] for pt in covering_pole_coords(piece.rect) if pt in pole_vars]
                if q.power.mode != "relaxed_ignore" and not cov:
                    continue
                bv = model.new_bool_var("")
                if q.power.mode != "relaxed_ignore":
                    model.add_bool_or([*cov, ~bv])
                cands.append(RigidCandidate(bv, piece, sym_key if cat == "制造" else ""))
    return tuple(cands)


def build_pin_slot_vars(
    q: BlockContract,
    model: cp.CpModel,
    res_cells: set[Point],
    walls: WallSlotClassification,
    eligible_wall_ports: set[tuple[Point, str, str]],
    core_cells: set[Point],
    core_ports: set[tuple[Point, str, str]],
    fixed_pole_cells: set[Point],
) -> dict[tuple[int, int], cp.IntVar] | None:
    """在 model 中建立边口窗口指派变量及同向互异、反向贴边桥互斥约束（necessary 与 placement 共用）。"""
    f = q.frame
    forbid_mouths = set(q.rules.forbid_mouth_cells)
    forbid_bridges = set(q.rules.forbid_bridge_cells)
    pin_vars: dict[tuple[int, int], cp.IntVar] = {}
    by_sio: dict[tuple[str, str, int], list[cp.IntVar]] = defaultdict(list)
    by_ss: dict[tuple[str, int], list[cp.IntVar]] = defaultdict(list)

    for pin in q.pins:
        pvs = _pin_candidate_vars(
            q, model, pin, res_cells, walls.all_cells, eligible_wall_ports,
            core_cells, core_ports, fixed_pole_cells, forbid_mouths, pin_vars, by_sio, by_ss,
        )
        if not pvs:
            return None
        model.add_exactly_one(pvs)

    for vs in by_sio.values():
        if len(vs) > 1:
            model.add_at_most_one(vs)
    for (side, sl), vs in by_ss.items():
        if len(vs) > 1:
            bcell = f.cell(side, sl)
            if not q.rules.allow_boundary_bridge or bcell in forbid_bridges or bcell in core_cells or bcell in walls.all_cells:
                model.add_at_most_one(vs)
    return pin_vars


def _pin_candidate_vars(
    q: BlockContract,
    model: cp.CpModel,
    pin: object,
    res_cells: set[Point],
    wall_cells: frozenset[Point],
    wall_ports: set[tuple[Point, str, str]],
    core_cells: set[Point],
    core_ports: set[tuple[Point, str, str]],
    fixed_pole_cells: set[Point],
    forbid_mouths: set[tuple[int, int, str]],
    pin_vars: dict[tuple[int, int], cp.IntVar],
    by_sio: dict[tuple[str, str, int], list[cp.IntVar]],
    by_ss: dict[tuple[str, int], list[cp.IntVar]],
) -> list[cp.IntVar]:
    f = q.frame
    pvs: list[cp.IntVar] = []
    for sl in range(pin.window[0], pin.window[1] + 1):
        bcell, ocell = f.cell(pin.side, sl), f.outside(pin.side, sl)
        if bcell in res_cells or bcell in fixed_pole_cells or ocell in fixed_pole_cells:
            continue
        if bcell in wall_cells and ((bcell, pin.side, pin.io) not in wall_ports or (bcell[0], bcell[1], pin.side) in forbid_mouths or q.rules.direct_mode == "none"):
            continue
        if bcell in core_cells and ((bcell, pin.side, pin.io) not in core_ports or (bcell[0], bcell[1], pin.side) in forbid_mouths or q.rules.direct_mode == "none" or (q.rules.direct_mode == "out_only" and pin.io == "进")):
            continue
        pv = model.new_bool_var("")
        pin_vars[(pin.id, sl)] = pv
        pvs.append(pv)
        by_sio[(pin.side, pin.io, sl)].append(pv)
        by_ss[(pin.side, sl)].append(pv)
    return pvs


def assemble_layout(
    q: BlockContract,
    non_pole_units: list[Unit],
    selected_poles: tuple[Point, ...],
    pin_slots: dict[int, int],
    opening: list[tuple[str | int, ...]],
    engine: str,
) -> GridLayout | None:
    """按 Unit.seed_command 自动补齐一次开局投种后，委托 derive_grid_layout 统一派生 GridLayout。"""
    full_opening = list(opening)
    seen = set(full_opening)
    for u in non_pole_units:
        cmd = u.seed_command
        if cmd is not None and cmd not in seen:
            seen.add(cmd)
            full_opening.append(cmd)
    return derive_grid_layout(q, non_pole_units, selected_poles, pin_slots, full_opening, engine)
