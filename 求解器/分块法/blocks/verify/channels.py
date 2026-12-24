"""按相邻物理端口建有向通道，检查闭环并沿原图逐段核对接线标注。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import NamedTuple

from ..catalog import ITEMS, RATE
from ..contract import (
    BlockContract,
    Contact,
    Net,
    OPPOSITE,
    Pin,
    Point,
    direction_between,
    parse_pin_name,
    step,
)
from .geometry import GridPort, PlacedPiece
from .opening import OpeningState


PinContacts = dict[int, tuple[Pin, Contact, PlacedPiece, GridPort]]


class Node(NamedTuple):
    kind: str
    index: int
    sub: int = 0


class Edge(NamedTuple):
    src: Node
    dst: Node
    src_port: GridPort | None = None
    dst_port: GridPort | None = None
    allowed_items: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class _NetTraceContext:
    q: BlockContract
    piece_by_cell: dict[Point, PlacedPiece]
    pin_contacts: PinContacts
    opening: OpeningState
    edges: tuple[Edge, ...]
    by_step: dict[tuple[Point, str], int]
    pin_in_edge: dict[int, int]
    pin_out_edge: dict[int, int]


def _gate_allowance(piece: PlacedPiece, gates: dict[int, str | None]) -> frozenset[str] | None:
    if piece.category != "物品准入口":
        return None
    filt = gates.get(piece.index)
    return None if filt is None else frozenset((filt,))


def _intersect_allowance(
    a: frozenset[str] | None, b: frozenset[str] | None
) -> frozenset[str] | None:
    return b if a is None else (a if b is None else (a & b))


def _collect_port_edges(
    q: BlockContract,
    pieces: tuple[PlacedPiece, ...],
    pin_contacts: PinContacts,
    opening: OpeningState,
) -> list[Edge]:
    f = q.frame
    in_lookup = {(gp.xy, gp.side): (p, gp) for p in pieces for gp in p.ports if gp.io == "进"}
    declared = {(gp.xy, gp.side, gp.io) for _, _, _, gp in pin_contacts.values()}
    edges: list[Edge] = []

    for pin, _, piece, gp in pin_contacts.values():
        allow = _gate_allowance(piece, opening.gates)
        if pin.io == "进":
            edges.append(Edge(Node("pin_in", pin.id), Node("piece", piece.index, gp.sub_unit), None, gp, allow))
        else:
            edges.append(Edge(Node("piece", piece.index, gp.sub_unit), Node("pin_out", pin.id), gp, None, allow))

    for p in pieces:
        for gp in p.ports:
            nxy = step(gp.xy, gp.side)
            if not f.contains(nxy):
                if (gp.xy, gp.side, gp.io) not in declared and p.category in ("传送带", "物品准入口"):
                    raise ValueError(f"{p.category}@{p.unit.xy} 朝块外边 {gp.side} 存在未声明的跨界端口")
                continue
            if gp.io != "出":
                continue
            hit = in_lookup.get((nxy, OPPOSITE[gp.side]))
            if hit is None or hit[0].index == p.index or not (p.is_transport or hit[0].is_transport):
                continue
            allow = _intersect_allowance(_gate_allowance(p, opening.gates), _gate_allowance(hit[0], opening.gates))
            edges.append(Edge(Node("piece", p.index, gp.sub_unit), Node("piece", hit[0].index, hit[1].sub_unit), gp, hit[1], allow))
    return edges


def build_and_validate_channels(
    q: BlockContract,
    pieces: tuple[PlacedPiece, ...],
    pin_contacts: PinContacts,
    opening: OpeningState,
) -> tuple[Edge, ...]:
    edges = _collect_port_edges(q, pieces, pin_contacts, opening)
    piece_map = {p.index: p for p in pieces}
    out_adj: dict[Node, list[Node]] = defaultdict(list)
    in_adj: dict[Node, list[Node]] = defaultdict(list)
    incident: set[Node] = set()
    for e in edges:
        out_adj[e.src].append(e.dst)
        in_adj[e.dst].append(e.src)
        incident.update((e.src, e.dst))

    for p in pieces:
        if p.category in ("传送带", "物品准入口"):
            nd = Node("piece", p.index)
            if len(in_adj[nd]) != 1 or len(out_adj[nd]) != 1:
                raise ValueError(f"{p.category}@{p.unit.xy} 未形成完整一进一出连接")

    reaches_term = _walk_graph(
        [n for n in incident if n.kind == "pin_out" or (n.kind == "piece" and not piece_map[n.index].is_transport)],
        in_adj,
    )
    supplied = _walk_graph(
        [n for n in incident if n.kind == "pin_in" or (n.kind == "piece" and not piece_map[n.index].is_transport)],
        out_adj,
    )
    for n in incident:
        if n.kind == "piece" and piece_map[n.index].is_transport and n not in reaches_term:
            if piece_map[n.index].category != "桥接器" or n in supplied:
                raise ValueError(f"运输节点 {piece_map[n.index].category}@{piece_map[n.index].unit.xy} 无法通达有效终点")
    return tuple(edges)


def _walk_graph(seeds: list[Node], adj: dict[Node, list[Node]]) -> set[Node]:
    seen: set[Node] = set()
    stack = list(seeds)
    while stack:
        cur = stack.pop()
        if cur not in seen:
            seen.add(cur)
            stack.extend(adj[cur])
    return seen


def collapse_chains(pieces: tuple[PlacedPiece, ...], edges: tuple[Edge, ...]) -> tuple[Edge, ...]:
    piece_map = {p.index: p for p in pieces}

    def is_pass(n: Node) -> bool:
        return n.kind == "piece" and piece_map[n.index].category in ("传送带", "物品准入口", "桥接器")

    in_map = {e.dst: e for e in edges if is_pass(e.dst)}
    out_map = {e.src: e for e in edges if is_pass(e.src)}
    visited: set[Node] = set()
    macros: list[Edge] = []

    for e in edges:
        if is_pass(e.src):
            continue
        cur_e = e
        allow = e.allowed_items
        while is_pass(cur_e.dst):
            mid = cur_e.dst
            visited.add(mid)
            if mid not in out_map:
                cur_e = None  # type: ignore[assignment]
                break
            nxt_e = out_map[mid]
            allow = _intersect_allowance(allow, nxt_e.allowed_items)
            cur_e = nxt_e
        if cur_e is not None:
            macros.append(Edge(e.src, cur_e.dst, e.src_port, cur_e.dst_port, allow))

    for n in set(in_map) | set(out_map):
        if n not in visited and n in out_map:
            cur_n = n
            seen_loop: set[Node] = set()
            while cur_n in out_map:
                if cur_n in seen_loop:
                    raise ValueError("存在独立闭合运输死环")
                seen_loop.add(cur_n)
                visited.add(cur_n)
                if not is_pass(out_map[cur_n].dst):
                    break
                cur_n = out_map[cur_n].dst
    return tuple(macros)


def _resolve_net_endpoint(
    label: str,
    is_src: bool,
    net_item: str,
    opening: OpeningState,
    pin_contacts: PinContacts,
) -> tuple[str, int]:
    """严格解析 Net 端点：边口统一调用 contract.parse_pin_name 只认规范 pin:<id>，拒绝 pin:020 等非规范写法。"""
    if label.startswith("pin:"):
        pid = parse_pin_name(label)
        if pid not in pin_contacts:
            raise ValueError(f"Net 引用了未知的边口端点: {label!r}")
        pin = pin_contacts[pid][0]
        if pin.io != ("进" if is_src else "出"):
            raise ValueError(f"Net 端点 {label!r} 方向与{'起点' if is_src else '终点'}不符")
        if pin.item != net_item:
            raise ValueError(f"Net 端点 {label!r} 货种 {pin.item!r} 与 Net 货种 {net_item!r} 不符")
        return ("pin", pid)
    if label in opening.by_name:
        return ("piece", opening.by_name[label].index)
    raise ValueError(f"Net 引用了不存在的{'起点' if is_src else '终点'}: {label!r}")


def _build_trace_context(
    q: BlockContract,
    piece_by_cell: dict[Point, PlacedPiece],
    pin_contacts: PinContacts,
    opening: OpeningState,
    edges: tuple[Edge, ...],
) -> _NetTraceContext:
    by_step: dict[tuple[Point, str], int] = {}
    pin_in: dict[int, int] = {}
    pin_out: dict[int, int] = {}
    for idx, e in enumerate(edges):
        if e.src.kind == "pin_in":
            pin_in[e.src.index] = idx
        elif e.dst.kind == "pin_out":
            pin_out[e.dst.index] = idx
        elif e.src_port is not None:
            by_step[(e.src_port.xy, e.src_port.side)] = idx
    return _NetTraceContext(q, piece_by_cell, pin_contacts, opening, edges, by_step, pin_in, pin_out)


def _trace_and_accumulate_net(
    n_i: int,
    net: Net,
    ctx: _NetTraceContext,
    accum: dict[int, tuple[str, int]],
) -> None:
    if net.item not in ITEMS or type(net.rate) is not int or not (1 <= net.rate <= RATE) or not net.path:
        raise ValueError(f"Net #{n_i} 货种、速率或路径非法")
    src_kind, src_id = _resolve_net_endpoint(net.src, True, net.item, ctx.opening, ctx.pin_contacts)
    dst_kind, dst_id = _resolve_net_endpoint(net.dst, False, net.item, ctx.opening, ctx.pin_contacts)

    pts = list(net.path)
    traversed: list[int] = []
    if src_kind == "pin":
        pin, contact, _, _ = ctx.pin_contacts[src_id]
        if pts[0] == ctx.q.frame.outside(pin.side, contact.slot):
            pts = pts[1:]
        if not pts or pts[0] != ctx.q.frame.cell(pin.side, contact.slot):
            raise ValueError(f"Net #{n_i} 起点未对齐进口 #{src_id}")
        traversed.append(ctx.pin_in_edge[src_id])
    elif ctx.piece_by_cell.get(pts[0]) is None or ctx.piece_by_cell[pts[0]].index != src_id:
        raise ValueError(f"Net #{n_i} 路径首格 {pts[0]} 不属于起点单位 {net.src!r}")

    if dst_kind == "pin":
        pin, contact, _, _ = ctx.pin_contacts[dst_id]
        if pts[-1] == ctx.q.frame.outside(pin.side, contact.slot):
            pts = pts[:-1]
        if not pts or pts[-1] != ctx.q.frame.cell(pin.side, contact.slot):
            raise ValueError(f"Net #{n_i} 终点未对齐出口 #{dst_id}")
        end_pin_edge: int | None = ctx.pin_out_edge[dst_id]
    else:
        end_pin_edge = None
        if ctx.piece_by_cell.get(pts[-1]) is None or ctx.piece_by_cell[pts[-1]].index != dst_id:
            raise ValueError(f"Net #{n_i} 路径末格 {pts[-1]} 不属于终点单位 {net.dst!r}")

    traversed.extend(_walk_net_steps(n_i, pts, ctx))
    if end_pin_edge is not None:
        traversed.append(end_pin_edge)
    _accumulate_net_edges(n_i, net, traversed, ctx.edges, accum)


def _walk_net_steps(n_i: int, pts: list[Point], ctx: _NetTraceContext) -> list[int]:
    steps: list[int] = []
    for a, b in zip(pts, pts[1:]):
        sd = direction_between(a, b)
        pa, pb = ctx.piece_by_cell.get(a), ctx.piece_by_cell.get(b)
        if pa is None or pb is None or pa.index == pb.index or (a, sd) not in ctx.by_step:
            raise ValueError(f"Net #{n_i} 在 {a} -> {b} 处无合法物理通道")
        steps.append(ctx.by_step[(a, sd)])
    return steps


def _accumulate_net_edges(
    n_i: int,
    net: Net,
    traversed: list[int],
    edges: tuple[Edge, ...],
    accum: dict[int, tuple[str, int]],
) -> None:
    if not traversed or len(set(traversed)) != len(traversed):
        raise ValueError(f"Net #{n_i} 未经过任何物理通道或存在重复经过的环路边")
    for e1, e2 in zip(traversed, traversed[1:]):
        if edges[e1].dst != edges[e2].src:
            raise ValueError(f"Net #{n_i} 在通道节点 {edges[e1].dst} -> {edges[e2].src} 处窜轴或不连续")
    for e_idx in traversed:
        allow = edges[e_idx].allowed_items
        if allow is not None and net.item not in allow:
            raise ValueError(f"Net #{n_i} 货种 {net.item!r} 被物品准入口拦截")
        prev = accum.get(e_idx)
        if prev is not None and prev[0] != net.item:
            raise ValueError(f"同一物理通道混流不同货种: {prev[0]!r} 与 {net.item!r}")
        new_rate = (0 if prev is None else prev[1]) + net.rate
        if new_rate > RATE:
            raise ValueError(f"物理通道累计标注带速 {new_rate} 超过上限 {RATE}")
        accum[e_idx] = (net.item, new_rate)


def verify_annotated_nets(
    q: BlockContract,
    pieces: tuple[PlacedPiece, ...],
    piece_by_cell: dict[Point, PlacedPiece],
    pin_contacts: PinContacts,
    opening: OpeningState,
    edges: tuple[Edge, ...],
    nets: tuple[Net, ...],
) -> dict[int, tuple[str, int]]:
    ctx = _build_trace_context(q, piece_by_cell, pin_contacts, opening, edges)
    accum: dict[int, tuple[str, int]] = {}
    for n_i, net in enumerate(nets):
        _trace_and_accumulate_net(n_i, net, ctx, accum)
    _check_positive_flow_acyclic(pieces, edges, accum)
    return accum


def _check_positive_flow_acyclic(
    pieces: tuple[PlacedPiece, ...],
    edges: tuple[Edge, ...],
    accum: dict[int, tuple[str, int]],
) -> None:
    """用拓扑排序拦截一切正流量纯运输闭环（含挂靠在合法通路上的 sp->sp 环），并确认全通达终端。"""
    piece_map = {p.index: p for p in pieces}
    in_pos: dict[Node, list[Node]] = defaultdict(list)
    tr_adj: dict[Node, list[Node]] = defaultdict(list)
    tr_indeg: dict[Node, int] = defaultdict(int)
    tr_nodes: set[Node] = set()
    active_tr: set[Node] = set()
    seeds: list[Node] = []

    for e_idx, (_, rate) in accum.items():
        if rate <= 0:
            continue
        e = edges[e_idx]
        in_pos[e.dst].append(e.src)
        s_tr = e.src.kind == "piece" and piece_map[e.src.index].is_transport
        d_tr = e.dst.kind == "piece" and piece_map[e.dst.index].is_transport
        if s_tr:
            active_tr.add(e.src)
        if s_tr and d_tr:
            tr_nodes.update((e.src, e.dst))
            tr_adj[e.src].append(e.dst)
            tr_indeg[e.dst] += 1
        if e.dst.kind == "pin_out" or (e.dst.kind == "piece" and not piece_map[e.dst.index].is_transport):
            seeds.append(e.dst)

    queue = [nd for nd in tr_nodes if tr_indeg[nd] == 0]
    visited = 0
    while queue:
        cur = queue.pop()
        visited += 1
        for nxt in tr_adj[cur]:
            tr_indeg[nxt] -= 1
            if tr_indeg[nxt] == 0:
                queue.append(nxt)
    if visited < len(tr_nodes) or not (active_tr <= _walk_graph(seeds, in_pos)):
        raise ValueError("Net 标注中存在正流量纯运输闭环或无法通达终端的死流")
