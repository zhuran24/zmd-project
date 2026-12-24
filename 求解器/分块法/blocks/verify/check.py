"""静态验图入口。逐格核实占地、电桩、设施和落口，再按实际接线验收。"""
from __future__ import annotations

from collections import defaultdict
from time import monotonic
from typing import Literal, NamedTuple

from ..contract import BlockContract, Contact, GridLayout, Pin, Point, Rect, coverage, pole_body
from ..validate import validate, validate_layout
from .geometry import GridPort, PlacedPiece, classify_wall_slots, find_empty_rect, parse_unit
from .opening import reduce_opening
from .channels import build_and_validate_channels, verify_annotated_nets, PinContacts
from .conservation import VerifyUndecidedError, check_node_conservation


class VerifyVerdict(NamedTuple):
    status: Literal["VALID", "INVALID", "UNDECIDED"]
    reason: str = ""


def verdict(
    q: BlockContract, layout: GridLayout, *, budget_s: float = 10.0
) -> VerifyVerdict:
    """返回三态静态核验结论（VALID / INVALID / UNDECIDED）；CP 模型错误直接抛 RuntimeError。"""
    try:
        _verify_impl(q, layout, budget_s=float(budget_s))
        return VerifyVerdict("VALID", "")
    except VerifyUndecidedError as exc:
        return VerifyVerdict("UNDECIDED", str(exc))
    except ValueError as exc:
        return VerifyVerdict("INVALID", str(exc))


def check(
    q: BlockContract, layout: GridLayout, *, budget_s: float = 10.0
) -> Literal["VALID"]:
    """校验 layout 是否满足 q 的全部静态条件：合格返回 'VALID'，不合格抛 ValueError，未决抛 VerifyUndecidedError。"""
    res = verdict(q, layout, budget_s=budget_s)
    if res.status == "VALID":
        return "VALID"
    if res.status == "UNDECIDED":
        raise VerifyUndecidedError(res.reason)
    raise ValueError(res.reason)


def _verify_impl(q: BlockContract, layout: GridLayout, *, budget_s: float) -> None:
    if budget_s <= 0:
        raise VerifyUndecidedError("静态核验预算已耗尽")
    deadline = monotonic() + budget_s
    validate(q)
    validate_layout(layout)
    if q.core is not None and q.core.xy is None:
        raise ValueError("核心尚未定位，无法核验具体摆法")

    all_pieces = tuple(parse_unit(i, u) for i, u in enumerate(layout.units))
    pieces = tuple(p for p in all_pieces if p.category != "供电桩")
    pole_pieces = tuple(p for p in all_pieces if p.category == "供电桩")

    active_poles = _resolve_poles(q, pole_pieces, layout)
    _check_footprints_and_facilities(q, pieces, active_poles)
    piece_by_cell = {cell: p for p in pieces for cell in p.rect.cells()}
    pin_contacts = _check_pins_and_mouths(q, pieces, piece_by_cell, active_poles, layout)
    opening = reduce_opening(all_pieces, layout.opening)
    edges = build_and_validate_channels(q, pieces, pin_contacts, opening)
    edge_flows = None
    if layout.nets:
        edge_flows = verify_annotated_nets(q, pieces, piece_by_cell, pin_contacts, opening, edges, layout.nets)
    check_node_conservation(q, pieces, pin_contacts, opening, edges, deadline, fixed_flows=edge_flows)


def _resolve_poles(
    q: BlockContract,
    pole_pieces: tuple[PlacedPiece, ...],
    layout: GridLayout,
) -> tuple[Point, ...]:
    """以施工实体中的供电桩为准，仅允许纯框外借桩通过 layout.poles 传入，侵入或骑框的桩须施工或属固定桩。"""
    field = Rect(0, 0, *q.root)
    f = q.frame
    built_list = [p.unit.xy for p in pole_pieces]
    if len(set(built_list)) != len(built_list) or len(set(layout.poles)) != len(layout.poles):
        raise ValueError("供电桩坐标存在重复")

    built_set = set(built_list)
    listed_set = set(layout.poles)
    if built_set and not (built_set <= listed_set):
        raise ValueError("施工清单中的供电桩必须完整记录于 layout.poles")

    extra_listed = listed_set - built_set
    fixed_set = set(q.power.fixed)
    for pt in extra_listed:
        if f.intersect(pole_body(pt)) is not None and pt not in fixed_set:
            raise ValueError(f"侵入或骑跨当前块的供电桩 {pt} 未写入施工 units")
    for pt in fixed_set:
        if f.intersect(pole_body(pt)) == pole_body(pt) and pt not in built_set:
            raise ValueError(f"框内固定供电桩 {pt} 未写入施工 units")

    if q.power.mode == "self_contained" and extra_listed:
        raise ValueError(f"self_contained 模式不允许外借未施工供电桩: {sorted(extra_listed)}")
    if q.power.mode == "fixed_shared" and (extra_listed - fixed_set):
        raise ValueError(f"fixed_shared 模式不允许借用非固定框外桩: {sorted(extra_listed - fixed_set)}")

    active_poles = tuple(sorted(built_set | extra_listed | fixed_set))
    if not (fixed_set <= set(active_poles)):
        raise ValueError("缺少必选固定供电桩")
    if set(active_poles).intersection(q.power.forbidden):
        raise ValueError(f"使用了被禁止的供电桩: {sorted(set(active_poles) & set(q.power.forbidden))}")

    for pt in active_poles:
        body = pole_body(pt)
        if field.intersect(body) != body:
            raise ValueError(f"供电桩 {pt} 越出基地根框 {q.root}")
        if q.power.mode == "self_contained" and f.intersect(body) != body:
            raise ValueError(f"self_contained 模式下供电桩 {pt} 越出当前块 {f}")
        if q.power.mode == "fixed_shared" and f.intersect(body) != body and pt not in fixed_set:
            raise ValueError(f"fixed_shared 模式下不允许新增框外供电桩 {pt}")
    return active_poles


def _check_footprints_and_facilities(
    q: BlockContract,
    pieces: tuple[PlacedPiece, ...],
    active_poles: tuple[Point, ...],
) -> None:
    f = q.frame
    unit_cells: set[Point] = set()
    for p in pieces:
        if f.intersect(p.rect) != p.rect:
            raise ValueError(f"摆件 #{p.index} ({p.category}@{p.unit.xy}) 越出块边界 {f}")
        for cell in p.rect.cells():
            if cell in unit_cells:
                raise ValueError(f"格 {cell} 出现摆件重叠")
            unit_cells.add(cell)

    pole_cells: set[Point] = set()
    for pt in active_poles:
        for cell in pole_body(pt).cells():
            if cell in pole_cells or cell in unit_cells:
                raise ValueError(f"供电桩 {pt} 在格 {cell} 发生占格重叠")
            pole_cells.add(cell)

    _check_reserves_walls_and_core(q, pieces, unit_cells, pole_cells)
    _check_power_and_target(q, pieces, active_poles, unit_cells, pole_cells)


def _check_reserves_walls_and_core(
    q: BlockContract,
    pieces: tuple[PlacedPiece, ...],
    unit_cells: set[Point],
    pole_cells: set[Point],
) -> None:
    for res in q.reserves:
        for cell in res.cells():
            if cell in unit_cells or cell in pole_cells:
                raise ValueError(f"保留空地 {res} 在格 {cell} 被占用")

    walls = classify_wall_slots(q)
    if walls.overlap_conflict:
        raise ValueError("题目墙口槽重叠或必建墙口与保留空地冲突")
    wall_index = {(w.rect(q.root), "右" if w.side == "左" else "上"): i for i, w in enumerate(q.walls)}
    placed_idx: set[int] = set()
    for p in pieces:
        if p.category == "仓库取货口":
            idx = wall_index.get((p.rect, p.unit.kind[1]))
            if idx is None or idx not in walls.eligible_indices:
                raise ValueError(f"仓库取货口@{p.unit.xy} 不属于可启用的墙口槽")
            placed_idx.add(idx)

    for idx in walls.mandatory_indices:
        if idx not in placed_idx:
            raise ValueError(f"必建墙口 {q.walls[idx]} 未摆放仓库取货口")
    for idx, wr in enumerate(walls.wall_rects):
        if idx not in placed_idx and any(c in unit_cells or c in pole_cells for c in wr.cells()):
            raise ValueError(f"闲置墙口槽 {wr} 被设备或供电桩非法占用")

    cores = [p for p in pieces if p.category == "协议核心"]
    if q.core is None:
        if cores:
            raise ValueError("题目不含协议核心，但图中摆放了协议核心")
    elif len(cores) != 1 or cores[0].unit.xy != q.core.xy or cores[0].unit.kind[1] != q.core.axis:
        raise ValueError("协议核心位置、数量或取货轴与题目不符")


def _check_power_and_target(
    q: BlockContract,
    pieces: tuple[PlacedPiece, ...],
    active_poles: tuple[Point, ...],
    unit_cells: set[Point],
    pole_cells: set[Point],
) -> None:
    forbid_bridges = set(q.rules.forbid_bridge_cells)
    for p in pieces:
        if p.category == "桥接器" and p.unit.xy in forbid_bridges:
            raise ValueError(f"禁桥格 {p.unit.xy} 上摆了桥接器")

    if q.target is not None:
        actual_occ = unit_cells | {c for c in pole_cells if q.frame.contains(c)}
        if find_empty_rect(actual_occ, q.frame, q.target) is None:
            raise ValueError(f"块 {q.frame} 内不存在满足尺寸 {q.target} 的空矩形")

    if q.power.mode != "relaxed_ignore":
        cov_rects = tuple(coverage(pt) for pt in active_poles)
        for p in pieces:
            if p.category in ("制造", "协议储存箱"):
                if not any(c.intersect(p.rect) is not None for c in cov_rects):
                    raise ValueError(f"{p.category}@{p.unit.xy} 未被任何合法供电桩覆盖")


def _check_forbidden_mouths(q: BlockContract, pieces: tuple[PlacedPiece, ...]) -> None:
    forbid_mouths = set(q.rules.forbid_mouth_cells)
    if not forbid_mouths:
        return
    for p in pieces:
        if not p.is_transport:
            for gp in p.ports:
                mouth = (gp.xy[0], gp.xy[1], gp.side)
                if q.frame.on_edge(mouth) and mouth in forbid_mouths:
                    raise ValueError(f"禁口 {mouth} 上出现了非运输刚体端口 ({p.category})")


def _resolve_single_pin(
    q: BlockContract,
    pin: Pin,
    contact: Contact,
    piece_by_cell: dict[Point, PlacedPiece],
    pole_cells: set[Point],
) -> tuple[PlacedPiece, GridPort]:
    lo, hi = pin.window
    if not (lo <= contact.slot <= hi):
        raise ValueError(f"边口 #{pin.id} 落格 {contact.slot} 超出允许窗口 [{lo}, {hi}]")
    bcell = q.frame.cell(pin.side, contact.slot)
    if q.frame.outside(pin.side, contact.slot) in pole_cells:
        raise ValueError(f"边口 #{pin.id} 的框外邻格被供电桩占用，无法接带")

    piece = piece_by_cell.get(bcell)
    if piece is None:
        raise ValueError(f"边口 #{pin.id} 所在边格 {bcell} 为空")
    if contact.kind and contact.kind != piece.category:
        raise ValueError(f"边口 #{pin.id} 记录种类 {contact.kind!r} 与实际摆件 {piece.category!r} 不符")
    if piece.category == "桥接器" and not q.rules.allow_boundary_bridge:
        raise ValueError(f"边界规则禁止桥接器在边口 #{pin.id} ({bcell}) 直接贴边")
    if not piece.is_transport:
        if q.rules.direct_mode == "none" or (q.rules.direct_mode == "out_only" and pin.io == "进"):
            raise ValueError(f"direct_mode={q.rules.direct_mode!r} 禁止边口 #{pin.id} 顶线直连")

    matching = [gp for gp in piece.ports if gp.xy == bcell and gp.side == pin.side and gp.io == pin.io]
    if len(matching) != 1:
        raise ValueError(f"边口 #{pin.id} 在 {bcell} 边 {pin.side} 缺少匹配的 {pin.io} 端口")
    return piece, matching[0]


def _check_pins_and_mouths(
    q: BlockContract,
    pieces: tuple[PlacedPiece, ...],
    piece_by_cell: dict[Point, PlacedPiece],
    active_poles: tuple[Point, ...],
    layout: GridLayout,
) -> PinContacts:
    _check_forbidden_mouths(q, pieces)
    if len(layout.pins) != len(q.pins):
        raise ValueError(f"边口数量不符: 题目 {len(q.pins)} 个，图 {len(layout.pins)} 个")
    contact_by_id = {c.id: c for c in layout.pins}
    if len(contact_by_id) != len(layout.pins):
        raise ValueError("layout.pins 存在重复口编号")

    pole_cells = {cell for pt in active_poles for cell in pole_body(pt).cells()}
    same_dir_used: set[tuple[str, str, int]] = set()
    by_side_slot: dict[tuple[str, int], list[PlacedPiece]] = defaultdict(list)
    resolved: PinContacts = {}

    for pin in q.pins:
        if pin.id not in contact_by_id:
            raise ValueError(f"缺少边口 #{pin.id} 的落位记录")
        contact = contact_by_id[pin.id]
        dir_key = (pin.side, pin.io, contact.slot)
        if dir_key in same_dir_used:
            raise ValueError(f"边 {pin.side} 格 {contact.slot} 方向 {pin.io} 重复分配了多条同向过界带")
        same_dir_used.add(dir_key)

        piece, gp = _resolve_single_pin(q, pin, contact, piece_by_cell, pole_cells)
        by_side_slot[(pin.side, contact.slot)].append(piece)
        resolved[pin.id] = (pin, contact, piece, gp)

    for (side, slot), pcs in by_side_slot.items():
        if len(pcs) > 1 and (len(pcs) > 2 or any(pc.category != "桥接器" for pc in pcs)):
            raise ValueError(f"边 {side} 格 {slot} 双向共用同一边格，但该格不是桥接器")
    return resolved
