"""核对各节点物料收支。给定接线时固定逐边流量，缺少标注时只求能否补全。"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from time import monotonic

from ortools.sat.python import cp_model as cp

from ..catalog import ORES, PRODUCTS, RATE, SPECS
from ..contract import BlockContract
from .geometry import PlacedPiece, contract_items
from .opening import OpeningState, check_facility_opening_states
from .channels import Node, Edge, collapse_chains, PinContacts


_UNSET = object()


class VerifyUndecidedError(TimeoutError):
    """静态守恒核验在给定时限内未决（既不能放行也不能判为不合格）。"""


@dataclass(frozen=True, slots=True)
class _FlowContext:
    q: BlockContract
    active_items: tuple[str, ...]
    item_idx: dict[str, int]
    edges: tuple[Edge, ...]
    in_edges: dict[Node, tuple[int, ...]]
    out_edges: dict[Node, tuple[int, ...]]
    edge_rate: tuple[tuple[cp.IntVar, ...], ...]
    edge_active: tuple[tuple[cp.IntVar, ...], ...]
    edge_total: tuple[cp.IntVar, ...]


def check_node_conservation(
    q: BlockContract,
    pieces: tuple[PlacedPiece, ...],
    pin_contacts: PinContacts,
    opening: OpeningState,
    physical_edges: tuple[Edge, ...],
    deadline: float,
    *,
    fixed_flows: dict[int, tuple[str, int]] | None,
) -> None:
    check_facility_opening_states(pieces, opening)
    # 两条路径均检查独立闭环。只有待补全的守恒模型使用折链后的边。
    chains = collapse_chains(pieces, physical_edges)
    flow_edges = chains if fixed_flows is None else physical_edges
    model = cp.CpModel()
    ctx = _build_flow_context(q, model, flow_edges, fixed_flows)
    _constrain_pins(model, ctx, pin_contacts)
    _constrain_transport_nodes(model, ctx, pieces, include_pass_nodes=fixed_flows is not None)

    pickups = [p for p in pieces if p.category == "仓库取货口"]
    if q.quota is None:
        _constrain_fixed_walls(model, ctx, pickups, opening)
    else:
        _constrain_quota_walls(model, ctx, pickups, opening)

    if q.core is not None:
        core_p = next(p for p in pieces if p.category == "协议核心")
        _constrain_core_outlets(model, ctx, core_p, opening)
        _constrain_core_inlets(model, ctx, core_p)

    _constrain_boxes(model, ctx, [p for p in pieces if p.category == "协议储存箱"], physical_edges, opening)
    _constrain_machines(model, ctx, [p for p in pieces if p.category == "制造"], opening)

    rem = deadline - monotonic()
    if rem <= 0:
        raise VerifyUndecidedError("静态守恒核验预算已耗尽")

    solver = cp.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = rem
    status = solver.solve(model)

    if status == cp.MODEL_INVALID:
        raise RuntimeError(f"静态守恒校验 CP-SAT 模型非法: {solver.solution_info()}")
    if status == cp.UNKNOWN:
        raise VerifyUndecidedError("静态守恒校验在时限内未决")
    if status == cp.INFEASIBLE:
        raise ValueError("摆法的物理接线网络不满足题目物料速率守恒或端口配额约束")


def _create_edge_vars(
    model: cp.CpModel,
    edge: Edge,
    active_items: tuple[str, ...],
    fixed: tuple[str, int] | None,
    is_fixed_mode: bool,
) -> tuple[tuple[cp.IntVar, ...], tuple[cp.IntVar, ...], cp.IntVar]:
    r_vars: list[cp.IntVar] = []
    a_vars: list[cp.IntVar] = []
    for it in active_items:
        allowed = edge.allowed_items is None or it in edge.allowed_items
        if is_fixed_mode:
            val = fixed[1] if (fixed is not None and fixed[0] == it) else 0
            if val > 0 and not allowed:
                raise ValueError(f"标注物料 {it} 不被准入口放行")
            rv = model.new_int_var(val, val, "")
            av = model.new_int_var(int(val > 0), int(val > 0), "")
        elif not allowed:
            rv = model.new_int_var(0, 0, "")
            av = model.new_int_var(0, 0, "")
        else:
            rv = model.new_int_var(0, RATE, "")
            av = model.new_bool_var("")
            model.add(rv >= 1).only_enforce_if(av)
            model.add(rv == 0).only_enforce_if(~av)
        r_vars.append(rv)
        a_vars.append(av)
    model.add(sum(a_vars) <= 1)
    tot = model.new_int_var(0, RATE, "")
    model.add(tot == sum(r_vars))
    return tuple(r_vars), tuple(a_vars), tot


def _build_flow_context(
    q: BlockContract,
    model: cp.CpModel,
    edges: tuple[Edge, ...],
    fixed_flows: dict[int, tuple[str, int]] | None,
) -> _FlowContext:
    extra = (it for it, _ in fixed_flows.values()) if fixed_flows else ()
    active_items = contract_items(q, extra)
    in_map: dict[Node, list[int]] = defaultdict(list)
    out_map: dict[Node, list[int]] = defaultdict(list)
    e_rates, e_acts, e_tots = [], [], []

    for e_i, edge in enumerate(edges):
        in_map[edge.dst].append(e_i)
        out_map[edge.src].append(e_i)
        rv, av, tv = _create_edge_vars(
            model, edge, active_items, None if fixed_flows is None else fixed_flows.get(e_i), fixed_flows is not None
        )
        e_rates.append(rv)
        e_acts.append(av)
        e_tots.append(tv)

    return _FlowContext(
        q=q,
        active_items=active_items,
        item_idx={it: i for i, it in enumerate(active_items)},
        edges=edges,
        in_edges={k: tuple(v) for k, v in in_map.items()},
        out_edges={k: tuple(v) for k, v in out_map.items()},
        edge_rate=tuple(e_rates),
        edge_active=tuple(e_acts),
        edge_total=tuple(e_tots),
    )


def _constrain_pins(
    model: cp.CpModel,
    ctx: _FlowContext,
    pin_contacts: PinContacts,
) -> None:
    for pid, (pin, _, _, _) in pin_contacts.items():
        es = ctx.out_edges.get(Node("pin_in", pid), ()) if pin.io == "进" else ctx.in_edges.get(Node("pin_out", pid), ())
        if len(es) != 1:
            raise ValueError(f"边口 #{pid} 未能形成唯一有效通道")
        model.add(ctx.edge_rate[es[0]][ctx.item_idx[pin.item]] == pin.rate)
        model.add(ctx.edge_total[es[0]] == pin.rate)


def _constrain_transport_nodes(
    model: cp.CpModel,
    ctx: _FlowContext,
    pieces: tuple[PlacedPiece, ...],
    include_pass_nodes: bool,
) -> None:
    """统一校验运输节点进出守恒，并对无 Net 补全模式施加正流量纯运输拓扑序以禁绝挂靠运输闭环。"""
    piece_map = {p.index: p for p in pieces}
    for p in pieces:
        if include_pass_nodes and p.category in ("传送带", "物品准入口", "桥接器"):
            for sub in (range(4) if p.category == "桥接器" else (0,)):
                nd = Node("piece", p.index, sub)
                ins, outs = ctx.in_edges.get(nd, ()), ctx.out_edges.get(nd, ())
                for i_it in range(len(ctx.active_items)):
                    model.add(sum(ctx.edge_rate[ie][i_it] for ie in ins) == sum(ctx.edge_rate[oe][i_it] for oe in outs))
        elif p.category == "分流器":
            _constrain_single_splitter(model, ctx, p)
        elif p.category == "汇流器":
            _constrain_single_merger(model, ctx, p)

    if not include_pass_nodes:
        _constrain_transport_dag_order(model, ctx, piece_map)


def _constrain_single_splitter(model: cp.CpModel, ctx: _FlowContext, p: PlacedPiece) -> None:
    nd = Node("piece", p.index)
    ins, outs = ctx.in_edges.get(nd, ()), ctx.out_edges.get(nd, ())
    if len(ins) > 1 or (ins and not outs):
        raise ValueError(f"分流器@{p.unit.xy} 端口连接不合法")
    for i_it in range(len(ctx.active_items)):
        in_r = ctx.edge_rate[ins[0]][i_it] if ins else 0
        model.add(in_r == sum(ctx.edge_rate[oe][i_it] for oe in outs))
        if ins:
            for oe in outs:
                model.add(ctx.edge_active[oe][i_it] <= ctx.edge_active[ins[0]][i_it])


def _constrain_single_merger(model: cp.CpModel, ctx: _FlowContext, p: PlacedPiece) -> None:
    nd = Node("piece", p.index)
    ins, outs = ctx.in_edges.get(nd, ()), ctx.out_edges.get(nd, ())
    if len(outs) > 1:
        raise ValueError(f"汇流器@{p.unit.xy} 出口超过 1")
    for i_it, it in enumerate(ctx.active_items):
        out_r = ctx.edge_rate[outs[0]][i_it] if outs else 0
        model.add(out_r == sum(ctx.edge_rate[ie][i_it] for ie in ins))
        if outs:
            for ie in ins:
                model.add(ctx.edge_active[ie][i_it] <= ctx.edge_active[outs[0]][i_it])
        if not ctx.q.rules.allow_product_merge and it in PRODUCTS and len(ins) > 1:
            model.add(sum(ctx.edge_active[ie][i_it] for ie in ins) <= 1)


def _constrain_transport_dag_order(
    model: cp.CpModel, ctx: _FlowContext, piece_map: dict[int, PlacedPiece]
) -> None:
    tr_edges = [
        (e_i, e.src, e.dst)
        for e_i, e in enumerate(ctx.edges)
        if e.src.kind == "piece" and piece_map[e.src.index].is_transport
        and e.dst.kind == "piece" and piece_map[e.dst.index].is_transport
    ]
    if not tr_edges:
        return
    tr_nodes = {nd for _, u, v in tr_edges for nd in (u, v)}
    ranks = {nd: model.new_int_var(0, len(tr_nodes), "") for nd in tr_nodes}
    for e_i, u, v in tr_edges:
        if u == v:
            model.add(ctx.edge_total[e_i] == 0)
            continue
        pos = model.new_bool_var("")
        model.add(ctx.edge_total[e_i] >= 1).only_enforce_if(pos)
        model.add(ctx.edge_total[e_i] == 0).only_enforce_if(~pos)
        model.add(ranks[v] >= ranks[u] + 1).only_enforce_if(pos)


def _resolve_pickup_outlet(
    model: cp.CpModel, ctx: _FlowContext, pk: PlacedPiece, opening: OpeningState
) -> str | None:
    """统一读取仓库取货口开局指向并施加流量约束：缺失指向报错，None 置零流，矿种强制满速输出。"""
    outs = ctx.out_edges.get(Node("piece", pk.index), ())
    exp_ore = opening.targets.get((pk.index, 0), _UNSET)
    if exp_ore is _UNSET:
        raise ValueError(f"仓库取货口@{pk.unit.xy} 缺少开局指向指令")
    if exp_ore is None:
        for oe in outs:
            model.add(ctx.edge_total[oe] == 0)
        return None
    assert isinstance(exp_ore, str)
    if len(outs) != 1:
        raise ValueError(f"已启用指向 {exp_ore!r} 的仓库取货口@{pk.unit.xy} 未接通唯一下游通道")
    model.add(ctx.edge_rate[outs[0]][ctx.item_idx[exp_ore]] == RATE)
    model.add(ctx.edge_total[outs[0]] == RATE)
    return exp_ore


def _constrain_fixed_walls(
    model: cp.CpModel, ctx: _FlowContext, pickups: list[PlacedPiece], opening: OpeningState
) -> None:
    wall_by_rect = {w.rect(ctx.q.root): w for w in ctx.q.walls}
    for pk in pickups:
        w = wall_by_rect[pk.rect]
        exp_ore = _resolve_pickup_outlet(model, ctx, pk, opening)
        if exp_ore != w.ore:
            raise ValueError(f"固定墙口 {w} 开局指向 {exp_ore!r} 与合约 {w.ore!r} 不一致")


def _constrain_quota_walls(
    model: cp.CpModel, ctx: _FlowContext, pickups: list[PlacedPiece], opening: OpeningState
) -> None:
    assert ctx.q.quota is not None
    ore_counts = Counter()
    for pk in pickups:
        exp_ore = _resolve_pickup_outlet(model, ctx, pk, opening)
        if exp_ore is not None:
            ore_counts[exp_ore] += 1
    qd = dict(ctx.q.quota)
    for ore in ORES:
        if ore_counts[ore] != qd.get(ore, 0):
            raise ValueError(f"仓库取货口开局指向的 {ore} 路数 {ore_counts[ore]} 与合约配额 {qd.get(ore, 0)} 不一致")


def _constrain_core_outlets(
    model: cp.CpModel, ctx: _FlowContext, core_p: PlacedPiece, opening: OpeningState
) -> None:
    assert ctx.q.core is not None
    c_node = Node("piece", core_p.index)
    out_faces = {gp.outlet_index: gp.side for gp in core_p.ports if gp.io == "出" and gp.outlet_index is not None}
    outlet_edge = {
        ctx.edges[e_i].src_port.outlet_index: e_i
        for e_i in ctx.out_edges.get(c_node, ())
        if ctx.edges[e_i].src_port is not None and ctx.edges[e_i].src_port.outlet_index is not None
    }
    outlet_vars: dict[tuple[int, str], cp.IntVar] = {}
    for out_idx in out_faces:
        exp_ore = opening.targets.get((core_p.index, out_idx), _UNSET)
        e_i = outlet_edge.get(out_idx)
        if exp_ore in ORES:
            if e_i is None:
                raise ValueError(f"协议核心取货口 #{out_idx} 指定了出矿 {exp_ore!r} 但未接通通道")
            for ore in ORES:
                val = int(ore == exp_ore)
                outlet_vars[(out_idx, ore)] = model.new_int_var(val, val, "")
            model.add(ctx.edge_rate[e_i][ctx.item_idx[exp_ore]] == RATE)
            model.add(ctx.edge_total[e_i] == RATE)
        else:
            for ore in ORES:
                outlet_vars[(out_idx, ore)] = model.new_int_var(0, 0, "")
            if e_i is not None:
                model.add(ctx.edge_total[e_i] == 0)

    _match_core_outlet_quotas(model, ctx, out_faces, outlet_vars)


def _match_core_outlet_quotas(
    model: cp.CpModel,
    ctx: _FlowContext,
    out_faces: dict[int, str],
    outlet_vars: dict[tuple[int, str], cp.IntVar],
) -> None:
    assert ctx.q.core is not None
    assign_by_out: dict[tuple[int, str], list[cp.IntVar]] = defaultdict(list)
    for req in ctx.q.core.outputs:
        req_vs = []
        for out_idx, side in out_faces.items():
            if req.side is None or side == req.side:
                av = model.new_bool_var("")
                model.add(av <= outlet_vars[(out_idx, req.ore)])
                req_vs.append(av)
                assign_by_out[(out_idx, req.ore)].append(av)
        model.add(sum(req_vs) == req.count)
    for key, ov in outlet_vars.items():
        model.add(ov == (sum(assign_by_out[key]) if assign_by_out[key] else 0))


def _constrain_core_inlets(model: cp.CpModel, ctx: _FlowContext, core_p: PlacedPiece) -> None:
    assert ctx.q.core is not None
    c_ins = ctx.in_edges.get(Node("piece", core_p.index), ())
    if len(c_ins) < len(ctx.q.core.inputs):
        raise ValueError("协议核心接通的收货口数少于需求路数")
    lane_types = list(Counter(ctx.q.core.inputs).items())
    choice: dict[tuple[int, int], cp.IntVar] = {}
    for e_i in c_ins:
        l_vs = []
        for l_i, (lane, _) in enumerate(lane_types):
            lv = model.new_bool_var("")
            choice[(e_i, l_i)] = lv
            l_vs.append(lv)
            model.add(ctx.edge_rate[e_i][ctx.item_idx[lane.item]] == lane.rate).only_enforce_if(lv)
            model.add(ctx.edge_total[e_i] == lane.rate).only_enforce_if(lv)
        zv = model.new_bool_var("")
        model.add(ctx.edge_total[e_i] == 0).only_enforce_if(zv)
        model.add_exactly_one([*l_vs, zv])
    for l_i, (_, cnt) in enumerate(lane_types):
        model.add(sum(choice[(e_i, l_i)] for e_i in c_ins) == cnt)


def _constrain_boxes(
    model: cp.CpModel,
    ctx: _FlowContext,
    boxes: list[PlacedPiece],
    physical_edges: tuple[Edge, ...],
    opening: OpeningState,
) -> None:
    if len(boxes) != len(ctx.q.boxes):
        raise ValueError(f"协议储存箱数量不符: 期望 {len(ctx.q.boxes)} 个，实际 {len(boxes)} 个")
    for bx in boxes:
        for oe in ctx.out_edges.get(Node("piece", bx.index), ()):
            model.add(ctx.edge_total[oe] == 0)
    if not ctx.q.boxes:
        return

    prof_list = list(Counter((b.item, tuple(sorted(b.rates))) for b in ctx.q.boxes).items())
    box_assign: dict[tuple[int, int], cp.IntVar] = {}
    for b_i, bx in enumerate(boxes):
        outlets = tuple(e for e in physical_edges if e.src == Node("piece", bx.index))
        preloaded = {it for it, cnt in opening.box_slots.get(bx.index, ()) if cnt > 0}
        _constrain_single_box_profiles(model, ctx, b_i, bx, outlets, preloaded, prof_list, box_assign)

    for p_i, (_, need_cnt) in enumerate(prof_list):
        matched = [box_assign[(b_i, p_i)] for b_i in range(len(boxes)) if (b_i, p_i) in box_assign]
        if len(matched) < need_cnt:
            raise ValueError("协议储存箱无法凑齐题目要求的专箱配置")
        model.add(sum(matched) == need_cnt)


def _constrain_single_box_profiles(
    model: cp.CpModel,
    ctx: _FlowContext,
    b_i: int,
    bx: PlacedPiece,
    outlets: tuple[Edge, ...],
    preloaded_items: set[str],
    prof_list: list[tuple[tuple[str, tuple[int, ...]], int]],
    box_assign: dict[tuple[int, int], cp.IntVar],
) -> None:
    ins = ctx.in_edges.get(Node("piece", bx.index), ())
    p_vars = []
    for p_i, ((b_item, rates_tup), _) in enumerate(prof_list):
        if len(ins) < len(rates_tup):
            continue
        held_items = preloaded_items | {b_item}
        if any(e.allowed_items is None or bool(e.allowed_items & held_items) for e in outlets):
            continue
        pv = model.new_bool_var("")
        box_assign[(b_i, p_i)] = pv
        p_vars.append(pv)
        slots_spec = list(rates_tup) + [0] * (len(ins) - len(rates_tup))
        perm = [[model.new_bool_var("") for _ in ins] for _ in ins]
        for u in range(len(ins)):
            model.add(sum(perm[u]) == pv)
            model.add(sum(perm[r][u] for r in range(len(ins))) == pv)
        for u, e_i in enumerate(ins):
            for v, req_r in enumerate(slots_spec):
                if req_r == 0:
                    model.add(ctx.edge_total[e_i] == 0).only_enforce_if(perm[u][v])
                else:
                    model.add(ctx.edge_rate[e_i][ctx.item_idx[b_item]] == req_r).only_enforce_if(perm[u][v])
                    model.add(ctx.edge_total[e_i] == req_r).only_enforce_if(perm[u][v])
    if not p_vars:
        raise ValueError(f"协议储存箱@{bx.unit.xy} 进货口不足或出货侧首跳可放行箱内/预装货种导致外泄")
    model.add_exactly_one(p_vars)


def _constrain_machines(
    model: cp.CpModel, ctx: _FlowContext, machines: list[PlacedPiece], opening: OpeningState
) -> None:
    expected = sum(c.count for c in ctx.q.specs)
    if len(machines) != expected:
        raise ValueError(f"制造机总台数不符: 期望 {expected} 台，实际 {len(machines)} 台")
    spec_counts = dict(ctx.q.specs)
    spec_assign: dict[tuple[int, str], cp.IntVar] = {}

    for m_i, mp in enumerate(machines):
        _constrain_single_machine(model, ctx, m_i, mp, spec_counts, opening, spec_assign)

    for s_name, need_cnt in spec_counts.items():
        s_vs = [spec_assign[(m_i, s_name)] for m_i in range(len(machines)) if (m_i, s_name) in spec_assign]
        if len(s_vs) < need_cnt:
            raise ValueError(f"配方 {s_name} 缺少足够数量的可匹配机型")
        model.add(sum(s_vs) == need_cnt)


def _constrain_single_machine(
    model: cp.CpModel,
    ctx: _FlowContext,
    m_i: int,
    mp: PlacedPiece,
    spec_counts: dict[str, int],
    opening: OpeningState,
    spec_assign: dict[tuple[int, str], cp.IntVar],
) -> None:
    m_type = mp.unit.kind[1]
    preloaded = set(opening.stocks.get(mp.index, ()))
    if mp.unit.spec:
        if mp.unit.spec not in spec_counts or SPECS[mp.unit.spec]["机型"] != m_type:
            raise ValueError(f"制造机@{mp.unit.xy} 标注配方 {mp.unit.spec!r} 与题目规格或机型不符")
        cands = [mp.unit.spec]
    else:
        cands = [s for s in spec_counts if SPECS[s]["机型"] == m_type]
    cands = [s for s in cands if preloaded <= {it for it, _, _ in SPECS[s]["进货"]}]
    if not cands:
        raise ValueError(f"制造机@{mp.unit.xy} ({m_type}) 无可匹配配方（或开局放货与配方用料冲突）")

    ins = ctx.in_edges.get(Node("piece", mp.index), ())
    outs = ctx.out_edges.get(Node("piece", mp.index), ())
    if not outs:
        raise ValueError(f"制造机@{mp.unit.xy} 没有任何出货连接")

    c_vars = []
    for s_name in cands:
        sv = model.new_bool_var("")
        spec_assign[(m_i, s_name)] = sv
        c_vars.append(sv)
        in_req = {it: tot for it, tot, _ in SPECS[s_name]["进货"]}
        out_req = {it: tot for it, tot, _ in SPECS[s_name]["出货"]}
        for i_it, it in enumerate(ctx.active_items):
            model.add(sum(ctx.edge_rate[ie][i_it] for ie in ins) == in_req.get(it, 0)).only_enforce_if(sv)
            model.add(sum(ctx.edge_rate[oe][i_it] for oe in outs) == out_req.get(it, 0)).only_enforce_if(sv)
        if not ctx.q.rules.half_leaf_three_way and s_name == "砂叶半载粉碎":
            i_sp = ctx.item_idx["砂叶粉末"]
            model.add(sum(ctx.edge_active[oe][i_sp] for oe in outs) <= 2).only_enforce_if(sv)
    model.add_exactly_one(c_vars)
