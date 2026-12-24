"""大中型块的刚体摆位 + 供电桩 + 边口落位 CP-SAT 枚举器（含端口与边口非封堵完备必要约束）。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from time import monotonic

from ortools.sat.python import cp_model as cp

from ..catalog import ORES, RATE, SPECS
from ..contract import BlockContract, Point, Rect, STEP, pole_body
from ..verify.geometry import PlacedPiece
from .shared import (
    FacilityCpStage,
    build_facility_cp_stage,
    build_pin_slot_vars,
)
from .verdict import Attempt

# 刚体网格候选含大量对称布尔变量：关闭重型探测/对称/线性化预处理并启用随机分支，将单次找位从 ~1s 压至 ~0.15s 且保持可行域与完备无解性不变。
_PLACEMENT_CP_PARAMS: dict[str, int] = {
    "cp_model_probing_level": 0,
    "symmetry_level": 0,
    "linearization_level": 0,
    "search_branching": cp.RANDOMIZED_SEARCH,
}


@dataclass(frozen=True, slots=True)
class PlacementCandidate:
    machines: tuple[PlacedPiece, ...]
    boxes: tuple[PlacedPiece, ...]
    pickups: tuple[tuple[PlacedPiece, str], ...]
    core: PlacedPiece | None
    poles: tuple[Point, ...]
    pin_slots: dict[int, int]
    target_rect: Rect | None
    cut_literals: tuple[cp.IntVar, ...]


@dataclass(frozen=True, slots=True)
class _PlacementModel:
    model: cp.CpModel
    fac: FacilityCpStage
    pin_vars: dict[tuple[int, int], cp.IntVar]


class PlacementEnumerator:
    """按 CP-SAT 枚举合法刚体/供电桩/口位摆位；仅在未加走线排除割（cuts_added==0）且无解时标 complete_space=True。"""

    def __init__(self, q: BlockContract, deadline: float, *, workers: int = 1, seed: int = 317) -> None:
        self.q = q
        self.deadline = deadline
        self.workers = max(1, int(workers))
        self.seed = int(seed)
        self.cuts_added = 0
        self._built = _build_placement_model(q, deadline)

    def next_candidate(self) -> PlacementCandidate | Attempt:
        if isinstance(self._built, Attempt):
            return self._built
        rem = self.deadline - monotonic()
        if rem <= 0:
            return Attempt("INCOMPLETE", None, False, "budget_exhausted")

        pm = self._built
        solver = cp.CpSolver()
        solver.parameters.num_search_workers = self.workers
        solver.parameters.random_seed = self.seed + self.cuts_added
        for attr, val in _PLACEMENT_CP_PARAMS.items():
            setattr(solver.parameters, attr, val)
        solver.parameters.max_time_in_seconds = rem
        status = solver.solve(pm.model)

        if status == cp.MODEL_INVALID:
            raise RuntimeError(f"刚体摆位 CP-SAT 模型非法: {solver.solution_info()}")
        if status == cp.INFEASIBLE:
            return Attempt(
                "EXHAUSTED" if self.cuts_added == 0 else "INCOMPLETE",
                None,
                self.cuts_added == 0,
                "placement_infeasible" if self.cuts_added == 0 else "placement_cuts_exhausted",
            )
        if status not in (cp.OPTIMAL, cp.FEASIBLE):
            return Attempt("INCOMPLETE", None, False, "placement_timeout")
        return _decode_candidate(self.q, solver, pm)

    def forbid_candidate(self, cand: PlacementCandidate) -> None:
        if isinstance(self._built, Attempt) or not cand.cut_literals:
            return
        self.cuts_added += 1
        self._built.model.add_bool_or([~lit for lit in cand.cut_literals])


def _build_placement_model(q: BlockContract, deadline: float) -> _PlacementModel | Attempt:
    m = cp.CpModel()
    fac = build_facility_cp_stage(q, m, deadline, hint_center_pole=True)
    if isinstance(fac, Attempt):
        return fac

    elig_ports = {
        (gp.xy, gp.side, gp.io)
        for idx in fac.walls.eligible_indices
        for gp in fac.wall_pieces[idx].ports
    }
    core_ports = {(gp.xy, gp.side, gp.io) for gp in fac.core_piece.ports} if fac.core_piece else set()
    fixed_pole_cells = {c for pt in q.power.fixed for c in pole_body(pt).cells()}
    pin_vars = build_pin_slot_vars(
        q, m, fac.res_cells, fac.walls, elig_ports, fac.core_cells, core_ports, fixed_pole_cells,
    )
    if pin_vars is None:
        return Attempt("EXHAUSTED", None, True, "boundary_pins_unmatchable")

    occ_var = _build_cell_occupancy_vars(q, m, fac)
    _constrain_pins_and_ports_unblocked(q, m, fac, pin_vars, occ_var)
    return _PlacementModel(m, fac, pin_vars)


def _build_cell_occupancy_vars(
    q: BlockContract, m: cp.CpModel, fac: FacilityCpStage
) -> dict[Point, cp.IntVar]:
    rigid_occ: dict[Point, list[cp.IntVar]] = defaultdict(list)
    for grp in (*fac.machine_groups, *fac.box_groups):
        for cand in grp:
            for c in cand.piece.rect.cells():
                rigid_occ[c].append(cand.var)

    occ_var: dict[Point, cp.IntVar] = {}
    for c in q.frame.cells():
        if c in fac.equip_blocked:
            occ_var[c] = m.new_int_var(1, 1, "")
            continue
        here = [*rigid_occ[c], *fac.in_pole_occ[c]]
        if fac.target_by_cell[c]:
            t_act = m.new_bool_var("")
            m.add_bool_or([*fac.target_by_cell[c], ~t_act])
            for tv in fac.target_by_cell[c]:
                m.add_implication(tv, t_act)
            here.append(t_act)
        if len(here) > 1:
            m.add_at_most_one(here)
        ov = m.new_bool_var("")
        m.add(ov == (sum(here) if here else 0))
        occ_var[c] = ov
    return occ_var


def _constrain_pins_and_ports_unblocked(
    q: BlockContract,
    m: cp.CpModel,
    fac: FacilityCpStage,
    pin_vars: dict[tuple[int, int], cp.IntVar],
    occ_var: dict[Point, cp.IntVar],
) -> None:
    f = q.frame
    direct_ports: dict[tuple[Point, str, str, str], list[cp.IntVar]] = defaultdict(list)
    _collect_direct_port_candidates(q, m, fac, direct_ports)

    bnd_pins: dict[tuple[Point, str, str], list[tuple[object, cp.IntVar]]] = defaultdict(list)
    for pin in q.pins:
        direct_ok = q.rules.direct_mode == "both" or (q.rules.direct_mode == "out_only" and pin.io == "出")
        for sl in range(pin.window[0], pin.window[1] + 1):
            pv = pin_vars.get((pin.id, sl))
            if pv is None:
                continue
            bcell, ocell = f.cell(pin.side, sl), f.outside(pin.side, sl)
            bnd_pins[(bcell, pin.side, pin.io)].append((pin, pv))
            for pole_v in fac.poles_at_cell[ocell]:
                m.add_implication(pv, ~pole_v)
            compat = direct_ports[(bcell, pin.side, pin.io, pin.item)] if direct_ok else []
            m.add_bool_or([~pv, ~occ_var[bcell], *compat])

    _require_minimum_open_ports(q, m, fac, occ_var, bnd_pins)


def _collect_direct_port_candidates(
    q: BlockContract,
    m: cp.CpModel,
    fac: FacilityCpStage,
    direct_ports: dict[tuple[Point, str, str, str], list[cp.IntVar]],
) -> None:
    for wp, omap in zip(fac.wall_pieces, fac.wall_ores):
        gp = wp.ports[0]
        for ore, ov in omap.items():
            direct_ports[(gp.xy, gp.side, "出", ore)].append(ov)
    if fac.core_piece is not None and q.core is not None:
        one = m.new_int_var(1, 1, "")
        in_items = {ln.item for ln in q.core.inputs}
        for gp in fac.core_piece.ports:
            for it in (ORES if gp.io == "出" else in_items):
                direct_ports[(gp.xy, gp.side, gp.io, it)].append(one)
    for grp in fac.machine_groups:
        for cand in grp:
            in_its = {it for it, tot, _ in SPECS[cand.spec_name]["进货"] if tot > 0}
            out_its = {it for it, tot, _ in SPECS[cand.spec_name]["出货"] if tot > 0}
            for gp in cand.piece.ports:
                for it in (in_its if gp.io == "进" else out_its):
                    direct_ports[(gp.xy, gp.side, gp.io, it)].append(cand.var)
    for b_i, grp in enumerate(fac.box_groups):
        b_it = q.boxes[b_i].item
        for cand in grp:
            for gp in cand.piece.ports:
                if gp.io == "进":
                    direct_ports[(gp.xy, gp.side, "进", b_it)].append(cand.var)


def _require_minimum_open_ports(
    q: BlockContract,
    m: cp.CpModel,
    fac: FacilityCpStage,
    occ_var: dict[Point, cp.IntVar],
    bnd_pins: dict[tuple[Point, str, str], list[tuple[object, cp.IntVar]]],
) -> None:
    """完备几何必要条件：每台机器与专箱的进/出货面至少保留满足总带速下限的未封堵端口数（site.rs:32）。"""
    f = q.frame
    bnd_cache: dict[tuple[Point, str, str, frozenset[str]], cp.LinearExpr | int] = {}
    for grp in fac.machine_groups:
        spec = SPECS[grp[0].spec_name]
        req_in = sum((tot + RATE - 1) // RATE for _, tot, _ in spec["进货"] if tot > 0)
        req_out = sum((tot + RATE - 1) // RATE for _, tot, _ in spec["出货"] if tot > 0)
        in_its = frozenset(it for it, tot, _ in spec["进货"] if tot > 0)
        out_its = frozenset(it for it, tot, _ in spec["出货"] if tot > 0)
        for cand in grp:
            if req_in > 0:
                u_in = [_port_usable_expr(q, m, f, gp, in_its, occ_var, bnd_pins, bnd_cache) for gp in cand.piece.ports if gp.io == "进"]
                m.add(sum(u_in) >= req_in).only_enforce_if(cand.var)
            if req_out > 0:
                u_out = [_port_usable_expr(q, m, f, gp, out_its, occ_var, bnd_pins, bnd_cache) for gp in cand.piece.ports if gp.io == "出"]
                m.add(sum(u_out) >= req_out).only_enforce_if(cand.var)

    for b_i, grp in enumerate(fac.box_groups):
        req_in = sum(1 for r in q.boxes[b_i].rates if r > 0)
        b_its = frozenset({q.boxes[b_i].item})
        if req_in <= 0:
            continue
        for cand in grp:
            u_in = [_port_usable_expr(q, m, f, gp, b_its, occ_var, bnd_pins, bnd_cache) for gp in cand.piece.ports if gp.io == "进"]
            m.add(sum(u_in) >= req_in).only_enforce_if(cand.var)


def _port_usable_expr(
    q: BlockContract,
    m: cp.CpModel,
    f: Rect,
    gp: object,
    allowed_items: frozenset[str],
    occ_var: dict[Point, cp.IntVar],
    bnd_pins: dict[tuple[Point, str, str], list[tuple[object, cp.IntVar]]],
    bnd_cache: dict[tuple[Point, str, str, frozenset[str]], cp.LinearExpr | int],
) -> cp.LinearExpr | int:
    nc = (gp.xy[0] + STEP[gp.side][0], gp.xy[1] + STEP[gp.side][1])
    if f.contains(nc):
        return 1 - occ_var[nc]
    direct_ok = q.rules.direct_mode == "both" or (q.rules.direct_mode == "out_only" and gp.io == "出")
    if not direct_ok or (gp.xy[0], gp.xy[1], gp.side) in set(q.rules.forbid_mouth_cells):
        return 0
    key = (gp.xy, gp.side, gp.io, allowed_items)
    if key in bnd_cache:
        return bnd_cache[key]
    pvs = [pv for pin, pv in bnd_pins[(gp.xy, gp.side, gp.io)] if pin.item in allowed_items]
    if not pvs:
        bnd_cache[key] = 0
        return 0
    uv = m.new_bool_var("")
    m.add_bool_or([*pvs, ~uv])
    for pv in pvs:
        m.add_implication(pv, uv)
    bnd_cache[key] = uv
    return uv


def _decode_candidate(
    q: BlockContract, solver: cp.CpSolver, pm: _PlacementModel
) -> PlacementCandidate:
    fac = pm.fac
    machines, boxes, cuts = [], [], []
    for grp in fac.machine_groups:
        chosen = next(c for c in grp if solver.value(c.var))
        machines.append(chosen.piece)
        cuts.append(chosen.var)
    for grp in fac.box_groups:
        chosen = next(c for c in grp if solver.value(c.var))
        boxes.append(chosen.piece)
        cuts.append(chosen.var)

    pickups: list[tuple[PlacedPiece, str]] = []
    for wp, omap in zip(fac.wall_pieces, fac.wall_ores):
        for ore, ov in omap.items():
            if solver.value(ov):
                pickups.append((wp, ore))
                if q.quota is not None:
                    cuts.append(ov)

    poles = tuple(sorted(pt for pt, pv in fac.pole_vars.items() if solver.value(pv)))
    for pt in poles:
        if q.frame.intersect(pole_body(pt)) is not None and pt not in set(q.power.fixed):
            cuts.append(fac.pole_vars[pt])

    pin_slots: dict[int, int] = {}
    for pin in q.pins:
        sl = next(
            s for s in range(pin.window[0], pin.window[1] + 1)
            if (pin.id, s) in pm.pin_vars and solver.value(pm.pin_vars[(pin.id, s)])
        )
        pin_slots[pin.id] = sl
        if not machines and not boxes:
            cuts.append(pm.pin_vars[(pin.id, sl)])

    target_rect = None
    for tr, tv in fac.target_choices:
        if solver.value(tv):
            target_rect = tr
            cuts.append(tv)
            break

    return PlacementCandidate(
        tuple(machines), tuple(boxes), tuple(pickups), fac.core_piece,
        poles, pin_slots, target_rect, tuple(cuts),
    )
