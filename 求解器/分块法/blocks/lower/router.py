"""针对给定刚体与供电桩摆位的协商拥塞 A* 网格走线器（支持顶线直连扣减、带、四向直桥与一分二/二分一），不产无解证明。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import heapq
from time import monotonic
from typing import NamedTuple

from ..catalog import PRODUCTS, RATE, lanes
from ..contract import BlockContract, GridLayout, OPPOSITE, Point, Rect, SIDES, STEP, Unit, pole_body
from ..verify.geometry import GridPort, PlacedPiece, parse_unit
from .placement import PlacementCandidate, PlacementEnumerator
from .shared import assemble_layout
from .verdict import Attempt

_MAX_RIPUP_ITERS = 18
_STEP_BASE_COST = 1.0
_TURN_PENALTY = 0.2
_CONGESTION_BASE = 2.0
_CONGESTION_SLOPE = 1.8
_HISTORY_INCREMENT = 1.5
_DEADLINE_POLL_MASK = 63


class PortLaunch(NamedTuple):
    xy: Point
    side: str


class BeltStep(NamedTuple):
    xy: Point
    in_side: str
    out_side: str


@dataclass(frozen=True, slots=True)
class _PortTerminal:
    item: str
    rate: int
    io: str
    ports: tuple[GridPort, ...]
    boundary_pin: bool = False


@dataclass(frozen=True, slots=True)
class _RouteDemand:
    item: str
    rate: int
    srcs: tuple[PortLaunch, ...]
    dsts: tuple[PortLaunch, ...]


def solve_with_router(
    q: BlockContract,
    deadline: float,
    *,
    workers: int = 1,
    seed: int = 317,
) -> Attempt:
    """用刚体 CP-SAT 枚举摆位并调用协商拥塞网格走线器构造完整图；走线失败只切摆位，不升级为原题无解。"""
    if monotonic() >= deadline:
        return Attempt("INCOMPLETE", None, False, "budget_exhausted")

    enumerator = PlacementEnumerator(q, deadline, workers=workers, seed=seed)
    while monotonic() < deadline:
        cand = enumerator.next_candidate()
        if isinstance(cand, Attempt):
            return cand
        layout = _route_candidate(q, cand, deadline)
        if layout is not None:
            return Attempt("LAYOUT", layout, False, "placement_router")
        enumerator.forbid_candidate(cand)
    return Attempt("INCOMPLETE", None, False, "router_budget_exhausted")


def _route_candidate(
    q: BlockContract, cand: PlacementCandidate, deadline: float
) -> GridLayout | None:
    f = q.frame
    blocked: set[Point] = (
        {c for r in q.reserves for c in r.cells()}
        | {c for w in q.walls for c in w.rect(q.root).cells()}
        | {c for pt in cand.poles for c in pole_body(pt).cells() if f.contains(c)}
    )
    if cand.target_rect is not None:
        blocked.update(cand.target_rect.cells())

    rigids: list[PlacedPiece] = [*cand.machines, *cand.boxes, *(wp for wp, _ in cand.pickups)]
    if cand.core is not None:
        rigids.append(cand.core)
    for rp in rigids:
        blocked.update(rp.rect.cells())

    rigid_adj_ports = {
        ((gp.xy[0] + STEP[gp.side][0], gp.xy[1] + STEP[gp.side][1]), OPPOSITE[gp.side], gp.io)
        for rp in rigids
        for gp in rp.ports
        if f.contains((gp.xy[0] + STEP[gp.side][0], gp.xy[1] + STEP[gp.side][1]))
    }

    demands, junction_units, opening = _build_demands(q, cand, blocked)
    if demands is None:
        return None
    for ju in junction_units:
        blocked.add(ju.xy)

    routed_units = _pathfinder_route(q, demands, blocked, rigid_adj_ports, deadline)
    if routed_units is None:
        return None

    non_pole_units = [*(rp.unit for rp in rigids), *junction_units, *routed_units]
    return assemble_layout(q, non_pole_units, cand.poles, cand.pin_slots, opening, "placement_router")


def _deduct_lane(pool: list[tuple[str, int]], item: str, rate: int) -> bool:
    """从刚体需求/供给池中精确扣减一条由顶线边口直接兑现的 (item, rate) 支路（#241-1）。"""
    if (item, rate) in pool:
        pool.remove((item, rate))
        return True
    for idx, (it, cur_r) in enumerate(pool):
        if it == item and cur_r > rate:
            pool[idx] = (it, cur_r - rate)
            return True
    return False


def _collect_terminals(
    q: BlockContract, cand: PlacementCandidate
) -> tuple[dict[str, list[_PortTerminal]], dict[str, list[_PortTerminal]], list[tuple[str | int, ...]]] | None:
    supplies: dict[str, list[_PortTerminal]] = defaultdict(list)
    sinks: dict[str, list[_PortTerminal]] = defaultdict(list)
    opening: list[tuple[str | int, ...]] = []

    m_in = [list(lanes(mp.unit.spec, "进货")) for mp in cand.machines]
    m_out = [list(lanes(mp.unit.spec, "出货")) for mp in cand.machines]
    b_in = [[(box.item, r) for r in box.rates] for box in q.boxes]
    pk_out = {wp.rect: [(ore, RATE)] for wp, ore in cand.pickups}
    core_in = [(ln.item, ln.rate) for ln in q.core.inputs] if q.core else []

    owner_by_cell = _index_rigid_owners(cand)
    used_ports: set[tuple[Point, str, str]] = set()
    core_direct_outs: list[tuple[GridPort, str]] = []

    if not _route_boundary_pins(
        q, cand, owner_by_cell, used_ports, m_in, m_out, b_in, pk_out, core_in, core_direct_outs, supplies, sinks,
    ):
        return None

    for wp, ore in cand.pickups:
        opening.append(("指向", wp.unit.name, 1, ore))
        for it, r in pk_out[wp.rect]:
            supplies[it].append(_PortTerminal(it, r, "出", wp.ports))

    if cand.core is not None and q.core is not None:
        if not _append_core_terminals(q, cand.core, used_ports, core_in, core_direct_outs, supplies, sinks, opening):
            return None

    _append_machine_and_box_terminals(cand, used_ports, m_in, m_out, b_in, supplies, sinks)
    return supplies, sinks, opening


def _index_rigid_owners(cand: PlacementCandidate) -> dict[Point, tuple[str, int, PlacedPiece]]:
    owners: dict[Point, tuple[str, int, PlacedPiece]] = {}
    for i, mp in enumerate(cand.machines):
        for c in mp.rect.cells():
            owners[c] = ("m", i, mp)
    for i, bp in enumerate(cand.boxes):
        for c in bp.rect.cells():
            owners[c] = ("b", i, bp)
    for i, (wp, _) in enumerate(cand.pickups):
        for c in wp.rect.cells():
            owners[c] = ("w", i, wp)
    if cand.core is not None:
        for c in cand.core.rect.cells():
            owners[c] = ("c", 0, cand.core)
    return owners


def _route_boundary_pins(
    q: BlockContract,
    cand: PlacementCandidate,
    owner_by_cell: dict[Point, tuple[str, int, PlacedPiece]],
    used_ports: set[tuple[Point, str, str]],
    m_in: list[list[tuple[str, int]]],
    m_out: list[list[tuple[str, int]]],
    b_in: list[list[tuple[str, int]]],
    pk_out: dict[Rect, list[tuple[str, int]]],
    core_in: list[tuple[str, int]],
    core_direct_outs: list[tuple[GridPort, str]],
    supplies: dict[str, list[_PortTerminal]],
    sinks: dict[str, list[_PortTerminal]],
) -> bool:
    f = q.frame
    for pin in q.pins:
        bcell = f.cell(pin.side, cand.pin_slots[pin.id])
        hit = owner_by_cell.get(bcell)
        if hit is None:
            gp = GridPort(bcell, pin.side, pin.io)
            (supplies if pin.io == "进" else sinks)[pin.item].append(_PortTerminal(pin.item, pin.rate, pin.io, (gp,), True))
            continue
        tag, idx, rp = hit
        gp = next((g for g in rp.ports if g.xy == bcell and g.side == pin.side and g.io == pin.io), None)
        if gp is None or (bcell, pin.side, pin.io) in used_ports:
            return False
        used_ports.add((bcell, pin.side, pin.io))
        if not _settle_direct_pin(pin, tag, idx, rp, gp, m_in, m_out, b_in, pk_out, core_in, core_direct_outs):
            return False
    return True


def _settle_direct_pin(
    pin, tag: str, idx: int, rp: PlacedPiece, gp: GridPort,
    m_in, m_out, b_in, pk_out, core_in, core_direct_outs,
) -> bool:
    if tag == "m":
        return _deduct_lane(m_in[idx] if pin.io == "进" else m_out[idx], pin.item, pin.rate)
    if tag == "b":
        return pin.io == "进" and _deduct_lane(b_in[idx], pin.item, pin.rate)
    if tag == "w":
        return pin.io == "出" and _deduct_lane(pk_out[rp.rect], pin.item, pin.rate)
    if tag == "c":
        if pin.io == "进":
            return _deduct_lane(core_in, pin.item, pin.rate)
        if pin.rate != RATE:
            return False
        core_direct_outs.append((gp, pin.item))
        return True
    return False


def _append_machine_and_box_terminals(
    cand: PlacementCandidate,
    used_ports: set[tuple[Point, str, str]],
    m_in: list[list[tuple[str, int]]],
    m_out: list[list[tuple[str, int]]],
    b_in: list[list[tuple[str, int]]],
    supplies: dict[str, list[_PortTerminal]],
    sinks: dict[str, list[_PortTerminal]],
) -> None:
    for i, mp in enumerate(cand.machines):
        ins = tuple(g for g in mp.ports if g.io == "进" and (g.xy, g.side, "进") not in used_ports)
        outs = tuple(g for g in mp.ports if g.io == "出" and (g.xy, g.side, "出") not in used_ports)
        for it, r in m_in[i]:
            sinks[it].append(_PortTerminal(it, r, "进", ins))
        for it, r in m_out[i]:
            supplies[it].append(_PortTerminal(it, r, "出", outs))
    for i, bp in enumerate(cand.boxes):
        ins = tuple(g for g in bp.ports if g.io == "进" and (g.xy, g.side, "进") not in used_ports)
        for it, r in b_in[i]:
            sinks[it].append(_PortTerminal(it, r, "进", ins))


def _append_core_terminals(
    q: BlockContract,
    core_p: PlacedPiece,
    used_ports: set[tuple[Point, str, str]],
    core_in: list[tuple[str, int]],
    core_direct_outs: list[tuple[GridPort, str]],
    supplies: dict[str, list[_PortTerminal]],
    sinks: dict[str, list[_PortTerminal]],
    opening: list[tuple[str | int, ...]],
) -> bool:
    assert q.core is not None
    rank_of: dict[Point, tuple[str, int]] = {}
    free_by_side: dict[str, list[tuple[int, GridPort]]] = defaultdict(list)
    for sd in SIDES:
        on_s = sorted([g for g in core_p.ports if g.io == "出" and g.side == sd], key=lambda p: p.xy)
        for rk, gp in enumerate(on_s, start=1):
            rank_of[gp.xy] = (sd, rk)
            if (gp.xy, gp.side, "出") not in used_ports:
                free_by_side[sd].append((rk, gp))

    rem_reqs = [[req.side, req.ore, req.count] for req in sorted(q.core.outputs, key=lambda r: r.side is None)]
    for gp, ore in core_direct_outs:
        sd, rk = rank_of[gp.xy]
        hit = next((r for r in rem_reqs if r[2] > 0 and r[1] == ore and (r[0] is None or r[0] == sd)), None)
        if hit is None:
            return False
        hit[2] -= 1
        opening.append(("指向", core_p.unit.name, f"{sd} {rk}", ore))

    taken: set[Point] = set()
    for req_sd, ore, cnt in rem_reqs:
        cands = [(sd, rk, gp) for sd, lst in free_by_side.items() if req_sd is None or sd == req_sd for rk, gp in lst if gp.xy not in taken]
        if len(cands) < cnt:
            return False
        for sd, rk, gp in cands[:cnt]:
            taken.add(gp.xy)
            opening.append(("指向", core_p.unit.name, f"{sd} {rk}", ore))
            supplies[ore].append(_PortTerminal(ore, RATE, "出", (gp,)))

    in_ports = tuple(g for g in core_p.ports if g.io == "进" and (g.xy, g.side, "进") not in used_ports)
    for it, r in core_in:
        sinks[it].append(_PortTerminal(it, r, "进", in_ports))
    return True


def _launches(f: Rect, term: _PortTerminal, is_source: bool) -> tuple[PortLaunch, ...]:
    if term.boundary_pin:
        gp = term.ports[0]
        return (PortLaunch(gp.xy, gp.side),)
    out: list[PortLaunch] = []
    for gp in term.ports:
        nxy = (gp.xy[0] + STEP[gp.side][0], gp.xy[1] + STEP[gp.side][1])
        if f.contains(nxy):
            out.append(PortLaunch(nxy, OPPOSITE[gp.side]))
    return tuple(out)


def _build_demands(
    q: BlockContract, cand: PlacementCandidate, blocked: set[Point]
) -> tuple[list[_RouteDemand] | None, list[Unit], list[tuple[str | int, ...]]]:
    res = _collect_terminals(q, cand)
    if res is None:
        return None, [], []
    supplies, sinks, opening = res
    demands: list[_RouteDemand] = []
    junctions: list[Unit] = []
    temp_blocked = set(blocked)

    for item in sorted(set(supplies) | set(sinks)):
        srcs = sorted(supplies[item], key=lambda t: t.rate, reverse=True)
        dsts = sorted(sinks[item], key=lambda t: t.rate, reverse=True)
        if not _pair_item_streams(q, item, srcs, dsts, temp_blocked, junctions, demands):
            return None, [], []
    return demands, junctions, opening


def _pair_item_streams(
    q: BlockContract,
    item: str,
    srcs: list[_PortTerminal],
    dsts: list[_PortTerminal],
    temp_blocked: set[Point],
    junctions: list[Unit],
    demands: list[_RouteDemand],
) -> bool:
    f = q.frame
    rem_srcs: list[_PortTerminal] = []
    used_d = [False] * len(dsts)

    for s in srcs:
        sc = _launches(f, s, True)
        if not sc:
            return False
        best_j, best_dist = -1, 10**9
        for j, d in enumerate(dsts):
            if not used_d[j] and d.rate == s.rate:
                dc = _launches(f, d, False)
                if dc:
                    dist = min(abs(a.xy[0] - b.xy[0]) + abs(a.xy[1] - b.xy[1]) for a in sc for b in dc)
                    if dist < best_dist:
                        best_dist, best_j = dist, j
        if best_j >= 0:
            used_d[best_j] = True
            demands.append(_RouteDemand(item, s.rate, sc, _launches(f, dsts[best_j], False)))
        else:
            rem_srcs.append(s)

    rem_dsts = [d for j, d in enumerate(dsts) if not used_d[j]]
    while rem_srcs and len(rem_dsts) >= 2 and rem_dsts[0].rate + rem_dsts[1].rate == rem_srcs[0].rate:
        if not _place_two_way_junction(f, item, True, (rem_srcs.pop(0),), (rem_dsts.pop(0), rem_dsts.pop(0)), temp_blocked, junctions, demands):
            return False
    while len(rem_srcs) >= 2 and rem_dsts and rem_srcs[0].rate + rem_srcs[1].rate == rem_dsts[0].rate:
        if not q.rules.allow_product_merge and item in PRODUCTS:
            return False
        if not _place_two_way_junction(f, item, False, (rem_srcs.pop(0), rem_srcs.pop(0)), (rem_dsts.pop(0),), temp_blocked, junctions, demands):
            return False
    return not rem_srcs and not rem_dsts


def _place_two_way_junction(
    f: Rect,
    item: str,
    is_split: bool,
    s_terms: tuple[_PortTerminal, ...],
    d_terms: tuple[_PortTerminal, ...],
    temp_blocked: set[Point],
    junctions: list[Unit],
    demands: list[_RouteDemand],
) -> bool:
    """统一构造一分二分流器或二合一汇流器及其 3 条子路由需求（#241-4）。"""
    s_ls = [_launches(f, s, True) for s in s_terms]
    d_ls = [_launches(f, d, False) for d in d_terms]
    if any(not x for x in (*s_ls, *d_ls)):
        return False
    anchors = [x[0].xy for x in (*s_ls, *d_ls)]
    center = (sum(p[0] for p in anchors) // len(anchors), sum(p[1] for p in anchors) // len(anchors))
    spot = _nearest_free_interior_cell(f, center, temp_blocked)
    if spot is None:
        return False

    temp_blocked.add(spot)
    j_unit = Unit(("分流器", "左") if is_split else ("汇流器", "右"), spot)
    junctions.append(j_unit)
    jp = parse_unit(0, j_unit)
    j_ins = [ _launches(f, _PortTerminal(item, 1, "进", (g,)), False) for g in jp.ports if g.io == "进" ]
    j_outs = [ _launches(f, _PortTerminal(item, 1, "出", (g,)), True) for g in jp.ports if g.io == "出" ]
    if any(not x for x in (*j_ins[: len(s_terms)], *j_outs[: len(d_terms)])):
        return False

    for idx, s in enumerate(s_terms):
        demands.append(_RouteDemand(item, s.rate, s_ls[idx], j_ins[idx]))
    for idx, d in enumerate(d_terms):
        demands.append(_RouteDemand(item, d.rate, j_outs[idx], d_ls[idx]))
    return True


def _nearest_free_interior_cell(f: Rect, target: Point, blocked: set[Point]) -> Point | None:
    best, best_d = None, 10**9
    for x in range(f.x + 1, f.right - 1):
        for y in range(f.y + 1, f.bottom - 1):
            c = (x, y)
            if c not in blocked and not any((x + dx, y + dy) in blocked for dx, dy in STEP.values()):
                d = abs(x - target[0]) + abs(y - target[1])
                if d < best_d:
                    best_d, best = d, c
    return best


def _pathfinder_route(
    q: BlockContract,
    demands: list[_RouteDemand],
    blocked: set[Point],
    rigid_adj_ports: set[tuple[Point, str, str]],
    deadline: float,
) -> list[Unit] | None:
    if not demands:
        return []
    f = q.frame
    forbid_bridges = set(q.rules.forbid_bridge_cells)
    history: dict[Point, float] = defaultdict(float)
    paths: list[list[BeltStep] | None] = [None] * len(demands)

    for iteration in range(_MAX_RIPUP_ITERS):
        if monotonic() >= deadline:
            return None
        cell_steps: dict[Point, list[tuple[int, BeltStep]]] = defaultdict(list)
        for idx, p in enumerate(paths):
            if p is not None:
                for st in p:
                    cell_steps[st.xy].append((idx, st))

        for idx, dem in enumerate(demands):
            if paths[idx] is not None:
                for st in paths[idx]:
                    cell_steps[st.xy].remove((idx, st))
            new_p = _astar_single(q, f, dem, blocked, forbid_bridges, rigid_adj_ports, cell_steps, history, iteration, deadline)
            if new_p is None:
                return None
            paths[idx] = new_p
            for st in new_p:
                cell_steps[st.xy].append((idx, st))

        all_clean = True
        for c, usages in cell_steps.items():
            if not _cell_usages_legal(q, f, c, usages, forbid_bridges, rigid_adj_ports):
                all_clean = False
                history[c] += _HISTORY_INCREMENT
        if all_clean:
            return [
                Unit(("传送带", us[0][1].in_side, us[0][1].out_side), c) if len(us) == 1 else Unit(("桥接器", "右"), c)
                for c, us in sorted(cell_steps.items()) if us
            ]
    return None


def _cell_usages_legal(
    q: BlockContract,
    f: Rect,
    c: Point,
    usages: list[tuple[int, BeltStep]],
    forbid_bridges: set[Point],
    rigid_adj_ports: set[tuple[Point, str, str]],
) -> bool:
    if len(usages) <= 1:
        return True
    if c in forbid_bridges or len(usages) > 4:
        return False
    if not q.rules.allow_boundary_bridge and (c[0] in (f.x, f.right - 1) or c[1] in (f.y, f.bottom - 1)):
        return False
    seen_in: set[str] = set()
    for _, st in usages:
        if st.out_side != OPPOSITE[st.in_side] or st.in_side in seen_in:
            return False
        seen_in.add(st.in_side)
    for s in SIDES:
        if s not in seen_in and (c, s, "出") in rigid_adj_ports:
            return False
        if OPPOSITE[s] not in seen_in and (c, s, "进") in rigid_adj_ports:
            return False
    return True


def _astar_single(
    q: BlockContract,
    f: Rect,
    dem: _RouteDemand,
    blocked: set[Point],
    forbid_bridges: set[Point],
    rigid_adj_ports: set[tuple[Point, str, str]],
    cell_steps: dict[Point, list[tuple[int, BeltStep]]],
    history: dict[Point, float],
    iteration: int,
    deadline: float,
) -> list[BeltStep] | None:
    dst_map: dict[Point, set[str]] = defaultdict(set)
    for ln in dem.dsts:
        dst_map[ln.xy].add(ln.side)
    dst_pts = [ln.xy for ln in dem.dsts]
    pen_factor = 1.0 + _CONGESTION_SLOPE * iteration

    pq, best_g, parent = _init_astar_frontier(dem.srcs, dst_pts, blocked)
    pops = 0
    while pq:
        if (pops & _DEADLINE_POLL_MASK) == 0 and monotonic() >= deadline:
            return None
        pops += 1
        _, g, cur, in_s = heapq.heappop(pq)
        cur_state = PortLaunch(cur, in_s)
        if g > best_g.get(cur_state, 1e18):
            continue
        for out_s in SIDES:
            if out_s == in_s:
                continue
            step_cost = _STEP_BASE_COST + (_TURN_PENALTY if out_s != OPPOSITE[in_s] else 0.0)
            if not _cell_usages_legal(q, f, cur, [*cell_steps[cur], (-1, BeltStep(cur, in_s, out_s))], forbid_bridges, rigid_adj_ports):
                step_cost += pen_factor * (_CONGESTION_BASE + history[cur])
            if cur in dst_map and out_s in dst_map[cur]:
                return _reconstruct_belt_chain(parent, cur_state, out_s)
            nxt = (cur[0] + STEP[out_s][0], cur[1] + STEP[out_s][1])
            if f.contains(nxt) and nxt not in blocked:
                nxt_st = PortLaunch(nxt, OPPOSITE[out_s])
                ng = g + step_cost
                if ng < best_g.get(nxt_st, 1e18):
                    best_g[nxt_st] = ng
                    parent[nxt_st] = cur_state
                    h_val = min(abs(nxt[0] - dx) + abs(nxt[1] - dy) for dx, dy in dst_pts)
                    heapq.heappush(pq, (ng + h_val, ng, nxt, nxt_st.side))
    return None


def _init_astar_frontier(
    srcs: tuple[PortLaunch, ...], dst_pts: list[Point], blocked: set[Point]
) -> tuple[list[tuple[float, float, Point, str]], dict[PortLaunch, float], dict[PortLaunch, PortLaunch | None]]:
    pq: list[tuple[float, float, Point, str]] = []
    best_g: dict[PortLaunch, float] = {}
    parent: dict[PortLaunch, PortLaunch | None] = {}
    for src in srcs:
        if src.xy not in blocked:
            best_g[src] = _STEP_BASE_COST
            parent[src] = None
            h0 = min(abs(src.xy[0] - dx) + abs(src.xy[1] - dy) for dx, dy in dst_pts)
            heapq.heappush(pq, (_STEP_BASE_COST + h0, _STEP_BASE_COST, src.xy, src.side))
    return pq, best_g, parent


def _reconstruct_belt_chain(
    parent: dict[PortLaunch, PortLaunch | None], last: PortLaunch, final_out: str
) -> list[BeltStep]:
    chain = [BeltStep(last.xy, last.side, final_out)]
    at: PortLaunch | None = last
    while at is not None and parent[at] is not None:
        prev = parent[at]
        assert prev is not None
        chain.append(BeltStep(prev.xy, prev.side, OPPOSITE[at.side]))
        at = prev
    chain.reverse()
    return chain
