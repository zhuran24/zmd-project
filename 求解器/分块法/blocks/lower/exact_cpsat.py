"""零启发式逐格完备 CP-SAT 模型：穷举块内全部合法摆位、供电桩与四向桥/分汇流网络，不做打分或速率收窄。"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from time import monotonic

from ortools.sat.python import cp_model as cp

from ..catalog import ORES, PRODUCTS, RATE, SPECS
from ..contract import BlockContract, GridLayout, OPPOSITE, Point, SIDES, STEP, Unit
from ..verify.geometry import PlacedPiece, contract_items
from .shared import (
    RigidCandidate,
    assemble_layout,
    build_facility_cp_stage,
)
from .verdict import Attempt


@dataclass(frozen=True, slots=True)
class _RigidStage:
    equip_blocked: set[Point]
    walls: object
    core_piece: PlacedPiece | None
    wall_pieces: tuple[PlacedPiece, ...]
    wall_active: tuple[cp.IntVar, ...]
    wall_ores: tuple[dict[str, cp.IntVar], ...]
    pole_vars: dict[Point, cp.IntVar]
    in_pole_occ: dict[Point, list[cp.IntVar]]
    poles_at_cell: dict[Point, list[cp.IntVar]]
    target_by_cell: dict[Point, list[cp.IntVar]]
    machine_groups: tuple[tuple[RigidCandidate, ...], ...]
    box_groups: tuple[tuple[RigidCandidate, ...], ...]
    rigid_occ: dict[Point, list[cp.IntVar]]
    rigid_out: dict[tuple[Point, str], list[cp.IntVar]]
    rigid_in: dict[tuple[Point, str], list[cp.IntVar]]
    box_out: dict[tuple[Point, str], list[cp.IntVar]]


@dataclass(frozen=True, slots=True)
class _GridStage:
    tr_belt: dict[tuple[Point, str, str], cp.IntVar]
    tr_split: dict[tuple[Point, str], cp.IntVar]
    tr_merge: dict[tuple[Point, str], cp.IntVar]
    tr_bridge: dict[Point, cp.IntVar]
    is_tr: dict[Point, cp.IntVar]
    has_out: dict[tuple[Point, str], cp.IntVar]
    has_in: dict[tuple[Point, str], cp.IntVar]
    chan: dict[tuple[Point, str], cp.IntVar]
    pin_slot_vars: dict[tuple[int, int], cp.IntVar]
    bnd_in_pins: dict[tuple[Point, str], list[tuple[object, cp.IntVar]]]
    bnd_out_pins: dict[tuple[Point, str], list[tuple[object, cp.IntVar]]]
    bnd_in_act: dict[tuple[Point, str], cp.IntVar]
    bnd_out_act: dict[tuple[Point, str], cp.IntVar]


@dataclass(frozen=True, slots=True)
class _FlowStage:
    active_items: tuple[str, ...]
    item_idx: dict[str, int]
    out_flow: dict[tuple[Point, str], tuple[cp.IntVar, ...]]
    out_act: dict[tuple[Point, str], tuple[cp.IntVar, ...]]
    out_tot: dict[tuple[Point, str], cp.IntVar]
    in_flow: dict[tuple[Point, str], tuple[cp.IntVar, ...]]
    in_act: dict[tuple[Point, str], tuple[cp.IntVar, ...]]
    in_tot: dict[tuple[Point, str], cp.IntVar]


def solve_exact(
    q: BlockContract,
    deadline: float,
    *,
    workers: int = 1,
    seed: int = 317,
) -> Attempt:
    """在小中型块上构建逐格完备静态满足模型；仅当 CP-SAT 严格返回 INFEASIBLE 时才标 complete_space=True。"""
    if monotonic() >= deadline:
        return Attempt("INCOMPLETE", None, False, "budget_exhausted")

    model = cp.CpModel()
    rigids = _build_rigid_stage(q, model, deadline)
    if isinstance(rigids, Attempt):
        return rigids
    if monotonic() >= deadline:
        return Attempt("INCOMPLETE", None, False, "budget_exhausted")

    grid = _build_grid_stage(q, model, rigids)
    if monotonic() >= deadline:
        return Attempt("INCOMPLETE", None, False, "budget_exhausted")

    flows = _build_flow_stage(q, model, grid)
    _constrain_transport_conservation(q, model, grid, flows)
    _constrain_facility_conservation(q, model, rigids, flows)
    _constrain_topology_reachability(q, model, grid, flows)

    rem = deadline - monotonic()
    if rem <= 0:
        return Attempt("INCOMPLETE", None, False, "budget_exhausted")

    solver = cp.CpSolver()
    solver.parameters.num_search_workers = max(1, int(workers))
    solver.parameters.random_seed = int(seed)
    solver.parameters.max_time_in_seconds = rem
    status = solver.solve(model)

    if status == cp.MODEL_INVALID:
        raise RuntimeError(f"exact_cpsat 模型非法: {solver.solution_info()}")
    if status == cp.INFEASIBLE:
        return Attempt("EXHAUSTED", None, True, "exact_cpsat_infeasible")
    if status not in (cp.OPTIMAL, cp.FEASIBLE):
        return Attempt("INCOMPLETE", None, False, "exact_cpsat_timeout")

    layout = _decode_exact_layout(q, solver, rigids, grid, flows)
    if layout is None:
        return Attempt("INCOMPLETE", None, False, "exact_decode_failed")
    return Attempt("LAYOUT", layout, True, "exact_cpsat")


def _build_rigid_stage(q: BlockContract, m: cp.CpModel, deadline: float) -> _RigidStage | Attempt:
    fac = build_facility_cp_stage(q, m, deadline)
    if isinstance(fac, Attempt):
        return fac

    rigid_occ: dict[Point, list[cp.IntVar]] = defaultdict(list)
    rigid_out: dict[tuple[Point, str], list[cp.IntVar]] = defaultdict(list)
    rigid_in: dict[tuple[Point, str], list[cp.IntVar]] = defaultdict(list)
    box_out: dict[tuple[Point, str], list[cp.IntVar]] = defaultdict(list)

    for grp in (*fac.machine_groups, *fac.box_groups):
        for cand in grp:
            for c in cand.piece.rect.cells():
                rigid_occ[c].append(cand.var)
            for gp in cand.piece.ports:
                (rigid_out if gp.io == "出" else rigid_in)[(gp.xy, gp.side)].append(cand.var)
                if cand.piece.category == "协议储存箱" and gp.io == "出":
                    box_out[(gp.xy, gp.side)].append(cand.var)

    for wp, av, omap in zip(fac.wall_pieces, fac.wall_active, fac.wall_ores):
        if omap:
            rigid_out[(wp.ports[0].xy, wp.ports[0].side)].append(av)
    if fac.core_piece is not None:
        one = m.new_int_var(1, 1, "")
        for gp in fac.core_piece.ports:
            (rigid_out if gp.io == "出" else rigid_in)[(gp.xy, gp.side)].append(one)

    return _RigidStage(
        fac.equip_blocked, fac.walls, fac.core_piece, fac.wall_pieces, fac.wall_active, fac.wall_ores,
        fac.pole_vars, fac.in_pole_occ, fac.poles_at_cell, fac.target_by_cell,
        fac.machine_groups, fac.box_groups, rigid_occ, rigid_out, rigid_in, box_out,
    )


def _build_grid_stage(q: BlockContract, m: cp.CpModel, rigids: _RigidStage) -> _GridStage:
    f = q.frame
    forbid_bridges = set(q.rules.forbid_bridge_cells)
    tr_belt: dict[tuple[Point, str, str], cp.IntVar] = {}
    tr_split: dict[tuple[Point, str], cp.IntVar] = {}
    tr_merge: dict[tuple[Point, str], cp.IntVar] = {}
    tr_bridge: dict[Point, cp.IntVar] = {}
    is_tr: dict[Point, cp.IntVar] = {}

    for c in f.cells():
        if c in rigids.equip_blocked:
            is_tr[c] = m.new_int_var(0, 0, "")
            continue
        cell_tr: list[cp.IntVar] = []
        for in_s in SIDES:
            for out_s in SIDES:
                if in_s != out_s:
                    bv = m.new_bool_var("")
                    tr_belt[(c, in_s, out_s)] = bv
                    cell_tr.append(bv)
            sv, mv = m.new_bool_var(""), m.new_bool_var("")
            tr_split[(c, in_s)], tr_merge[(c, in_s)] = sv, mv
            cell_tr.extend((sv, mv))
        if c not in forbid_bridges:
            brv = m.new_bool_var("")
            tr_bridge[c] = brv
            cell_tr.append(brv)

        occ_here = [*rigids.rigid_occ[c], *rigids.in_pole_occ[c], *cell_tr]
        if rigids.target_by_cell[c]:
            t_act = m.new_bool_var("")
            m.add_bool_or([*rigids.target_by_cell[c], ~t_act])
            for tv in rigids.target_by_cell[c]:
                m.add_implication(tv, t_act)
            occ_here.append(t_act)
        m.add_at_most_one(occ_here)
        itr = m.new_bool_var("")
        m.add(itr == sum(cell_tr))
        is_tr[c] = itr

    return _wire_ports_and_pins(q, m, rigids, tr_belt, tr_split, tr_merge, tr_bridge, is_tr)


def _wire_ports_and_pins(
    q: BlockContract,
    m: cp.CpModel,
    rigids: _RigidStage,
    tr_belt: dict[tuple[Point, str, str], cp.IntVar],
    tr_split: dict[tuple[Point, str], cp.IntVar],
    tr_merge: dict[tuple[Point, str], cp.IntVar],
    tr_bridge: dict[Point, cp.IntVar],
    is_tr: dict[Point, cp.IntVar],
) -> _GridStage:
    f = q.frame
    has_out: dict[tuple[Point, str], cp.IntVar] = {}
    has_in: dict[tuple[Point, str], cp.IntVar] = {}
    for c in f.cells():
        br_l = [tr_bridge[c]] if c in tr_bridge else []
        for s in SIDES:
            tr_o = [tr_belt[(c, ins, s)] for ins in SIDES if ins != s and (c, ins, s) in tr_belt] + [tr_split[(c, ins)] for ins in SIDES if ins != s and (c, ins) in tr_split] + ([tr_merge[(c, s)]] if (c, s) in tr_merge else []) + br_l
            tr_i = [tr_belt[(c, s, outs)] for outs in SIDES if outs != s and (c, s, outs) in tr_belt] + ([tr_split[(c, s)]] if (c, s) in tr_split else []) + [tr_merge[(c, outs)] for outs in SIDES if outs != s and (c, outs) in tr_merge] + br_l
            ho, hi = m.new_bool_var(""), m.new_bool_var("")
            m.add(ho == sum(rigids.rigid_out[(c, s)]) + sum(tr_o))
            m.add(hi == sum(rigids.rigid_in[(c, s)]) + sum(tr_i))
            has_out[(c, s)], has_in[(c, s)] = ho, hi

    pin_slot_vars: dict[tuple[int, int], cp.IntVar] = {}
    bnd_in_pins: dict[tuple[Point, str], list[tuple[object, cp.IntVar]]] = defaultdict(list)
    bnd_out_pins: dict[tuple[Point, str], list[tuple[object, cp.IntVar]]] = defaultdict(list)
    for pin in q.pins:
        pvs = []
        for sl in range(pin.window[0], pin.window[1] + 1):
            pv = m.new_bool_var("")
            pin_slot_vars[(pin.id, sl)] = pv
            pvs.append(pv)
            (bnd_in_pins if pin.io == "进" else bnd_out_pins)[(f.cell(pin.side, sl), pin.side)].append((pin, pv))
        m.add_exactly_one(pvs)

    grid = _GridStage(tr_belt, tr_split, tr_merge, tr_bridge, is_tr, has_out, has_in, {}, pin_slot_vars, bnd_in_pins, bnd_out_pins, {}, {})
    _constrain_all_adjacencies(q, m, rigids, grid)
    return grid


def _constrain_all_adjacencies(q: BlockContract, m: cp.CpModel, rigids: _RigidStage, g: _GridStage) -> None:
    f = q.frame
    for c in f.cells():
        for s in SIDES:
            nc = (c[0] + STEP[s][0], c[1] + STEP[s][1])
            if f.contains(nc):
                opp = OPPOSITE[s]
                etr, ch = m.new_bool_var(""), m.new_bool_var("")
                m.add_bool_or([g.is_tr[c], g.is_tr[nc], ~etr])
                m.add_implication(g.is_tr[c], etr)
                m.add_implication(g.is_tr[nc], etr)
                m.add_implication(ch, g.has_out[(c, s)])
                m.add_implication(ch, g.has_in[(nc, opp)])
                m.add_implication(ch, etr)
                m.add_bool_or([~g.has_out[(c, s)], ~g.has_in[(nc, opp)], ~etr, ch])
                g.chan[(c, s)] = ch
                for bv in rigids.box_out[(c, s)]:
                    m.add_implication(bv, ~ch)
            else:
                _constrain_boundary_edge(q, m, rigids, g, c, s, nc)


def _constrain_boundary_edge(
    q: BlockContract, m: cp.CpModel, rigids: _RigidStage, g: _GridStage, c: Point, s: str, nc: Point
) -> None:
    in_l, out_l = g.bnd_in_pins[(c, s)], g.bnd_out_pins[(c, s)]
    if len(in_l) > 1:
        m.add_at_most_one([v for _, v in in_l])
    if len(out_l) > 1:
        m.add_at_most_one([v for _, v in out_l])
    bi, bo = m.new_bool_var(""), m.new_bool_var("")
    m.add(bi == (sum(v for _, v in in_l) if in_l else 0))
    m.add(bo == (sum(v for _, v in out_l) if out_l else 0))
    g.bnd_in_act[(c, s)], g.bnd_out_act[(c, s)] = bi, bo
    m.add_implication(bi, g.has_in[(c, s)])
    m.add_implication(bo, g.has_out[(c, s)])
    for bv in rigids.box_out[(c, s)]:
        m.add_implication(bv, ~bo)
    if c in g.tr_bridge and q.rules.allow_boundary_bridge:
        m.add_bool_or([~bi, ~bo, g.tr_bridge[c]])
    else:
        m.add_at_most_one([bi, bo])
        if c in g.tr_bridge and not q.rules.allow_boundary_bridge:
            m.add_implication(bi, ~g.tr_bridge[c])
            m.add_implication(bo, ~g.tr_bridge[c])
    if q.rules.direct_mode == "none":
        m.add_implication(bi, g.is_tr[c])
        m.add_implication(bo, g.is_tr[c])
    elif q.rules.direct_mode == "out_only":
        m.add_implication(bi, g.is_tr[c])
    for pv in rigids.poles_at_cell[nc]:
        m.add_implication(bi, ~pv)
        m.add_implication(bo, ~pv)
    for os in SIDES:
        if os != s:
            if (c, s, os) in g.tr_belt:
                m.add_implication(g.tr_belt[(c, s, os)], bi)
            if (c, os, s) in g.tr_belt:
                m.add_implication(g.tr_belt[(c, os, s)], bo)


def _build_flow_stage(q: BlockContract, m: cp.CpModel, g: _GridStage) -> _FlowStage:
    f = q.frame
    active_items = contract_items(q)
    n_it = len(active_items)
    out_flow, out_act, out_tot = {}, {}, {}
    in_flow, in_act, in_tot = {}, {}, {}

    for c in f.cells():
        for s in SIDES:
            nc = (c[0] + STEP[s][0], c[1] + STEP[s][1])
            if f.contains(nc):
                out_flow[(c, s)], out_act[(c, s)], out_tot[(c, s)] = _channel_flow_vars(m, n_it, g.chan[(c, s)])
            else:
                out_flow[(c, s)], out_act[(c, s)], out_tot[(c, s)] = _boundary_flow_vars(m, active_items, g.bnd_out_pins[(c, s)])

    for c in f.cells():
        for s in SIDES:
            nc = (c[0] + STEP[s][0], c[1] + STEP[s][1])
            if f.contains(nc):
                opp = OPPOSITE[s]
                in_flow[(c, s)], in_act[(c, s)], in_tot[(c, s)] = out_flow[(nc, opp)], out_act[(nc, opp)], out_tot[(nc, opp)]
            else:
                in_flow[(c, s)], in_act[(c, s)], in_tot[(c, s)] = _boundary_flow_vars(m, active_items, g.bnd_in_pins[(c, s)])

    return _FlowStage(active_items, {it: i for i, it in enumerate(active_items)}, out_flow, out_act, out_tot, in_flow, in_act, in_tot)


def _channel_flow_vars(
    m: cp.CpModel, n_it: int, ch: cp.IntVar
) -> tuple[tuple[cp.IntVar, ...], tuple[cp.IntVar, ...], cp.IntVar]:
    f_vs, a_vs = [], []
    for _ in range(n_it):
        fv, av = m.new_int_var(0, RATE, ""), m.new_bool_var("")
        m.add(fv >= 1).only_enforce_if(av)
        m.add(fv == 0).only_enforce_if(~av)
        m.add_implication(av, ch)
        f_vs.append(fv)
        a_vs.append(av)
    m.add(sum(a_vs) <= 1)
    tot = m.new_int_var(0, RATE, "")
    m.add(tot == sum(f_vs))
    return tuple(f_vs), tuple(a_vs), tot


def _boundary_flow_vars(
    m: cp.CpModel, active_items: tuple[str, ...], pin_list: list[tuple[object, cp.IntVar]]
) -> tuple[tuple[cp.IntVar, ...], tuple[cp.IntVar, ...], cp.IntVar]:
    f_vs, a_vs = [], []
    for it in active_items:
        contribs = [pv * pin.rate for pin, pv in pin_list if pin.item == it]
        fv, av = m.new_int_var(0, RATE, ""), m.new_bool_var("")
        m.add(fv == (sum(contribs) if contribs else 0))
        m.add(fv >= 1).only_enforce_if(av)
        m.add(fv == 0).only_enforce_if(~av)
        f_vs.append(fv)
        a_vs.append(av)
    tot = m.new_int_var(0, RATE, "")
    m.add(tot == sum(f_vs))
    return tuple(f_vs), tuple(a_vs), tot


def _constrain_transport_conservation(q: BlockContract, m: cp.CpModel, g: _GridStage, fl: _FlowStage) -> None:
    f, n_it = q.frame, len(fl.active_items)
    for c in f.cells():
        if (c, "上") not in g.tr_split:
            continue
        for in_s in SIDES:
            for out_s in SIDES:
                if in_s == out_s:
                    continue
                bv = g.tr_belt[(c, in_s, out_s)]
                nc_in, nc_out = (c[0] + STEP[in_s][0], c[1] + STEP[in_s][1]), (c[0] + STEP[out_s][0], c[1] + STEP[out_s][1])
                m.add_implication(bv, g.chan[(nc_in, OPPOSITE[in_s])] if f.contains(nc_in) else g.bnd_in_act[(c, in_s)])
                m.add_implication(bv, g.chan[(c, out_s)] if f.contains(nc_out) else g.bnd_out_act[(c, out_s)])
                for i_it in range(n_it):
                    m.add(fl.in_flow[(c, in_s)][i_it] == fl.out_flow[(c, out_s)][i_it]).only_enforce_if(bv)
                for os in SIDES:
                    if os != in_s:
                        m.add(fl.in_tot[(c, os)] == 0).only_enforce_if(bv)
                    if os != out_s:
                        m.add(fl.out_tot[(c, os)] == 0).only_enforce_if(bv)

            sv, mv = g.tr_split[(c, in_s)], g.tr_merge[(c, in_s)]
            others = [s for s in SIDES if s != in_s]
            m.add(fl.out_tot[(c, in_s)] == 0).only_enforce_if(sv)
            m.add(fl.in_tot[(c, in_s)] == 0).only_enforce_if(mv)
            for s in others:
                m.add(fl.in_tot[(c, s)] == 0).only_enforce_if(sv)
                m.add(fl.out_tot[(c, s)] == 0).only_enforce_if(mv)
            for i_it, it in enumerate(fl.active_items):
                m.add(fl.in_flow[(c, in_s)][i_it] == sum(fl.out_flow[(c, os)][i_it] for os in others)).only_enforce_if(sv)
                m.add(fl.out_flow[(c, in_s)][i_it] == sum(fl.in_flow[(c, is_)][i_it] for is_ in others)).only_enforce_if(mv)
                if not q.rules.allow_product_merge and it in PRODUCTS:
                    m.add(sum(fl.in_act[(c, is_)][i_it] for is_ in others) <= 1).only_enforce_if(mv)

        if c in g.tr_bridge:
            brv = g.tr_bridge[c]
            for s in SIDES:
                for i_it in range(n_it):
                    m.add(fl.in_flow[(c, s)][i_it] == fl.out_flow[(c, OPPOSITE[s])][i_it]).only_enforce_if(brv)


def _constrain_facility_conservation(q: BlockContract, m: cp.CpModel, rigids: _RigidStage, fl: _FlowStage) -> None:
    for grp in rigids.machine_groups:
        for cand in grp:
            in_req = {it: tot for it, tot, _ in SPECS[cand.spec_name]["进货"]}
            out_req = {it: tot for it, tot, _ in SPECS[cand.spec_name]["出货"]}
            ins = [gp for gp in cand.piece.ports if gp.io == "进"]
            outs = [gp for gp in cand.piece.ports if gp.io == "出"]
            for i_it, it in enumerate(fl.active_items):
                m.add(sum(fl.in_flow[(gp.xy, gp.side)][i_it] for gp in ins) == in_req.get(it, 0)).only_enforce_if(cand.var)
                m.add(sum(fl.out_flow[(gp.xy, gp.side)][i_it] for gp in outs) == out_req.get(it, 0)).only_enforce_if(cand.var)
            if not q.rules.half_leaf_three_way and cand.spec_name == "砂叶半载粉碎":
                i_sp = fl.item_idx["砂叶粉末"]
                m.add(sum(fl.out_act[(gp.xy, gp.side)][i_sp] for gp in outs) <= 2).only_enforce_if(cand.var)

    _constrain_boxes_and_walls_exact(q, m, rigids, fl)
    if rigids.core_piece is not None and q.core is not None:
        _constrain_core_exact(q, m, rigids.core_piece, fl)


def _constrain_boxes_and_walls_exact(q: BlockContract, m: cp.CpModel, rigids: _RigidStage, fl: _FlowStage) -> None:
    for b_i, grp in enumerate(rigids.box_groups):
        b_it = fl.item_idx[q.boxes[b_i].item]
        spec_r = list(q.boxes[b_i].rates) + [0] * (3 - len(q.boxes[b_i].rates))
        for cand in grp:
            ins = [gp for gp in cand.piece.ports if gp.io == "进"]
            perm = [[m.new_bool_var("") for _ in range(3)] for _ in range(3)]
            for u in range(3):
                m.add(sum(perm[u]) == cand.var)
                m.add(sum(perm[r][u] for r in range(3)) == cand.var)
            for u, gp in enumerate(ins):
                for v, req_r in enumerate(spec_r):
                    if req_r == 0:
                        m.add(fl.in_tot[(gp.xy, gp.side)] == 0).only_enforce_if(perm[u][v])
                    else:
                        m.add(fl.in_flow[(gp.xy, gp.side)][b_it] == req_r).only_enforce_if(perm[u][v])
                        m.add(fl.in_tot[(gp.xy, gp.side)] == req_r).only_enforce_if(perm[u][v])

    for wp, av, omap in zip(rigids.wall_pieces, rigids.wall_active, rigids.wall_ores):
        gp = wp.ports[0]
        if not omap:
            m.add(fl.out_tot[(gp.xy, gp.side)] == 0)
            continue
        m.add(fl.out_tot[(gp.xy, gp.side)] == 0).only_enforce_if(~av)
        for ore, ov in omap.items():
            m.add(fl.out_flow[(gp.xy, gp.side)][fl.item_idx[ore]] == RATE).only_enforce_if(ov)
            m.add(fl.out_tot[(gp.xy, gp.side)] == RATE).only_enforce_if(ov)


def _constrain_core_exact(q: BlockContract, m: cp.CpModel, cp_p: PlacedPiece, fl: _FlowStage) -> None:
    assert q.core is not None
    out_ports = {gp.outlet_index: gp for gp in cp_p.ports if gp.io == "出" and gp.outlet_index is not None}
    c_ores: dict[tuple[int, str], cp.IntVar] = {}
    for out_idx, gp in out_ports.items():
        ovs = []
        for ore in ORES:
            ov = m.new_bool_var("")
            c_ores[(out_idx, ore)] = ov
            ovs.append(ov)
            m.add(fl.out_flow[(gp.xy, gp.side)][fl.item_idx[ore]] == RATE).only_enforce_if(ov)
            m.add(fl.out_tot[(gp.xy, gp.side)] == RATE).only_enforce_if(ov)
        zv = m.new_bool_var("")
        m.add(fl.out_tot[(gp.xy, gp.side)] == 0).only_enforce_if(zv)
        m.add_exactly_one([*ovs, zv])

    assign_map: dict[tuple[int, str], list[cp.IntVar]] = defaultdict(list)
    for req in q.core.outputs:
        rvs = []
        for out_idx, gp in out_ports.items():
            if req.side is None or gp.side == req.side:
                av = m.new_bool_var("")
                m.add(av <= c_ores[(out_idx, req.ore)])
                rvs.append(av)
                assign_map[(out_idx, req.ore)].append(av)
        m.add(sum(rvs) == req.count)
    for key, ov in c_ores.items():
        m.add(ov == (sum(assign_map[key]) if assign_map[key] else 0))

    _constrain_core_inlets_exact(q, m, cp_p, fl)


def _constrain_core_inlets_exact(q: BlockContract, m: cp.CpModel, cp_p: PlacedPiece, fl: _FlowStage) -> None:
    assert q.core is not None
    in_ports = [gp for gp in cp_p.ports if gp.io == "进"]
    lane_types = list(Counter(q.core.inputs).items())
    choice: dict[tuple[int, int], cp.IntVar] = {}
    for p_i, gp in enumerate(in_ports):
        l_vs = []
        for l_i, (lane, _) in enumerate(lane_types):
            lv = m.new_bool_var("")
            choice[(p_i, l_i)] = lv
            l_vs.append(lv)
            m.add(fl.in_flow[(gp.xy, gp.side)][fl.item_idx[lane.item]] == lane.rate).only_enforce_if(lv)
            m.add(fl.in_tot[(gp.xy, gp.side)] == lane.rate).only_enforce_if(lv)
        zv = m.new_bool_var("")
        m.add(fl.in_tot[(gp.xy, gp.side)] == 0).only_enforce_if(zv)
        m.add_exactly_one([*l_vs, zv])
    for l_i, (_, cnt) in enumerate(lane_types):
        m.add(sum(choice[(p_i, l_i)] for p_i in range(len(in_ports))) == cnt)


def _constrain_topology_reachability(q: BlockContract, m: cp.CpModel, g: _GridStage, fl: _FlowStage) -> None:
    f, max_d = q.frame, 4 * q.frame.area + 2
    e_reach, e_dist, e_supp, e_pos, e_rank = {}, {}, {}, {}, {}
    for c in f.cells():
        for s in SIDES:
            er, es, ep = m.new_bool_var(""), m.new_bool_var(""), m.new_bool_var("")
            ed, erk = m.new_int_var(0, max_d, ""), m.new_int_var(0, max_d, "")
            m.add(fl.out_tot[(c, s)] >= 1).only_enforce_if(ep)
            m.add(fl.out_tot[(c, s)] == 0).only_enforce_if(~ep)
            e_reach[(c, s)], e_dist[(c, s)], e_supp[(c, s)], e_pos[(c, s)], e_rank[(c, s)] = er, ed, es, ep, erk

    for c in f.cells():
        for s in SIDES:
            nc = (c[0] + STEP[s][0], c[1] + STEP[s][1])
            er, ed, ep, erk = e_reach[(c, s)], e_dist[(c, s)], e_pos[(c, s)], e_rank[(c, s)]
            if not f.contains(nc):
                m.add(er == g.bnd_out_act[(c, s)])
                m.add(ed == 0).only_enforce_if(er)
                continue
            m.add_implication(er, g.chan[(c, s)])
            m.add(ed == 0).only_enforce_if([er, ~g.is_tr[nc]])
            if nc in g.tr_bridge:
                br = g.tr_bridge[nc]
                m.add_implication(er, e_reach[(nc, s)]).only_enforce_if(br)
                m.add(ed >= e_dist[(nc, s)] + 1).only_enforce_if([er, br])
                m.add_implication(ep, e_pos[(nc, s)]).only_enforce_if(br)
                m.add(e_rank[(nc, s)] >= erk + 1).only_enforce_if([ep, br])

            non_br = m.new_bool_var("")
            m.add(non_br == (g.is_tr[nc] - g.tr_bridge[nc] if nc in g.tr_bridge else g.is_tr[nc]))
            w_phys = []
            for ns in (d for d in SIDES if d != OPPOSITE[s]):
                wp = m.new_bool_var("")
                w_phys.append(wp)
                m.add_implication(wp, e_reach[(nc, ns)])
                m.add(ed >= e_dist[(nc, ns)] + 1).only_enforce_if(wp)
                m.add(e_rank[(nc, ns)] >= erk + 1).only_enforce_if([ep, non_br, e_pos[(nc, ns)]])
            m.add_bool_or([*w_phys, ~er, ~non_br])

    _propagate_supply_and_bridge_termination(q, m, g, e_reach, e_supp)


def _propagate_supply_and_bridge_termination(
    q: BlockContract,
    m: cp.CpModel,
    g: _GridStage,
    e_reach: dict[tuple[Point, str], cp.IntVar],
    e_supp: dict[tuple[Point, str], cp.IntVar],
) -> None:
    f = q.frame
    for c in f.cells():
        for s in SIDES:
            nc = (c[0] + STEP[s][0], c[1] + STEP[s][1])
            es = e_supp[(c, s)]
            if not f.contains(nc):
                m.add_implication(g.bnd_out_act[(c, s)], es).only_enforce_if(~g.is_tr[c])
            else:
                ch = g.chan[(c, s)]
                m.add(es == 1).only_enforce_if([ch, ~g.is_tr[c]])
                opp = OPPOSITE[s]
                if c in g.tr_bridge:
                    p_nc = (c[0] + STEP[opp][0], c[1] + STEP[opp][1])
                    m.add(es == 1).only_enforce_if([ch, g.tr_bridge[c], e_supp[(p_nc, s)] if f.contains(p_nc) else g.bnd_in_act[(c, opp)]])
                for in_s in (d for d in SIDES if d != s):
                    p_nc = (c[0] + STEP[in_s][0], c[1] + STEP[in_s][1])
                    in_sp = e_supp[(p_nc, OPPOSITE[in_s])] if f.contains(p_nc) else g.bnd_in_act[(c, in_s)]
                    guards = [ch, g.is_tr[c], ~g.tr_bridge[c], in_sp] if c in g.tr_bridge else [ch, g.is_tr[c], in_sp]
                    m.add(es == 1).only_enforce_if(guards)
                if nc in g.tr_bridge:
                    m.add_implication(es, e_reach[(nc, s)]).only_enforce_if([ch, g.tr_bridge[nc]])

        for in_s in SIDES:
            p_nc = (c[0] + STEP[in_s][0], c[1] + STEP[in_s][1])
            if not f.contains(p_nc) and c in g.tr_bridge:
                m.add_implication(g.bnd_in_act[(c, in_s)], e_reach[(c, OPPOSITE[in_s])]).only_enforce_if(g.tr_bridge[c])

        if (c, "上") in g.tr_split:
            for in_s in SIDES:
                for out_s in SIDES:
                    if in_s != out_s:
                        m.add_implication(g.tr_belt[(c, in_s, out_s)], e_reach[(c, out_s)])
                m.add_bool_or([*(e_reach[(c, os)] for os in SIDES if os != in_s), ~g.tr_split[(c, in_s)]])
                m.add_implication(g.tr_merge[(c, in_s)], e_reach[(c, in_s)])


def _decode_exact_layout(
    q: BlockContract,
    solver: cp.CpSolver,
    rigids: _RigidStage,
    g: _GridStage,
    fl: _FlowStage,
) -> GridLayout | None:
    units, opening = _decode_facility_units(q, solver, rigids, fl)
    for (c, in_s, out_s), bv in g.tr_belt.items():
        if solver.value(bv):
            units.append(Unit(("传送带", in_s, out_s), c))
    for (c, in_s), sv in g.tr_split.items():
        if solver.value(sv):
            units.append(Unit(("分流器", in_s), c))
    for (c, out_s), mv in g.tr_merge.items():
        if solver.value(mv):
            units.append(Unit(("汇流器", out_s), c))
    for c, brv in g.tr_bridge.items():
        if solver.value(brv):
            units.append(Unit(("桥接器", "右"), c))

    poles = tuple(sorted(pt for pt, pv in rigids.pole_vars.items() if solver.value(pv)))
    pin_slots = {
        pin.id: next(s for s in range(pin.window[0], pin.window[1] + 1) if solver.value(g.pin_slot_vars[(pin.id, s)]))
        for pin in q.pins
    }
    return assemble_layout(q, units, poles, pin_slots, opening, "exact_cpsat")


def _decode_facility_units(
    q: BlockContract, solver: cp.CpSolver, rigids: _RigidStage, fl: _FlowStage
) -> tuple[list[Unit], list[tuple[str | int, ...]]]:
    units: list[Unit] = []
    opening: list[tuple[str | int, ...]] = []
    if rigids.core_piece is not None and q.core is not None:
        units.append(rigids.core_piece.unit)
        for side in SIDES:
            on_side = sorted([gp for gp in rigids.core_piece.ports if gp.io == "出" and gp.side == side], key=lambda p: p.xy)
            for rk, gp in enumerate(on_side, start=1):
                for ore in ORES:
                    if solver.value(fl.out_flow[(gp.xy, gp.side)][fl.item_idx[ore]]) > 0:
                        opening.append(("指向", rigids.core_piece.unit.name, f"{side} {rk}", ore))

    for wp, av, omap in zip(rigids.wall_pieces, rigids.wall_active, rigids.wall_ores):
        if solver.value(av):
            units.append(wp.unit)
            for ore, ov in omap.items():
                if solver.value(ov):
                    opening.append(("指向", wp.unit.name, 1, ore))

    for grp in (*rigids.machine_groups, *rigids.box_groups):
        for cand in grp:
            if solver.value(cand.var):
                units.append(cand.piece.unit)
                break
    return units, opening
