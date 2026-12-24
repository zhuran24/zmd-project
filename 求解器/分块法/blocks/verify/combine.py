"""将同序子块布局与给定共享供电桩逐格合并为父块布局，同步子块实体命名空间与开局指令并对父题重验。"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import NamedTuple

from ..contract import BlockContract, GridLayout, OPPOSITE, Point, Unit, step
from ..validate import validate_layout
from .check import check
from .geometry import PlacedPiece, derive_grid_layout, parse_unit


class _PinEntry(NamedTuple):
    child_idx: int
    pin_id: int
    side: str
    io: str
    item: str
    rate: int
    slot: int
    bcell: Point
    ocell: Point


class _ImportedChildren(NamedTuple):
    non_pole_units: list[Unit]
    built_pole_pts: set[Point]
    opening_rows: list[tuple[str | int, ...]]
    pin_entries: dict[int, list[_PinEntry]]
    parsed_by_child: list[list[PlacedPiece]]


def combine(
    q: BlockContract,
    children: tuple[BlockContract, ...],
    layouts: tuple[GridLayout, ...],
    poles: tuple[Point, ...] | None = None,
    *,
    budget_s: float = 10.0,
) -> GridLayout:
    """合并子块图（poles 显式传入如 () 时严格照用，仅 None 时自动继承子块桩），最后以原父题 check 守门。"""
    if len(children) != len(layouts) or not children:
        raise ValueError("children 与 layouts 数量不匹配或为空")

    imported = _import_children(q, children, layouts)
    pin_slots, expected_crossings = _pair_pins(q, imported.pin_entries)
    _verify_cross_seam_channels(children, imported.parsed_by_child, expected_crossings)
    chosen_poles = (
        tuple(sorted(imported.built_pole_pts | set(q.power.fixed)))
        if poles is None
        else tuple(poles)
    )
    merged = derive_grid_layout(
        q, imported.non_pole_units, chosen_poles, pin_slots, imported.opening_rows, "verify.combine",
    )
    if merged is None:
        raise ValueError("父块外口落格缺少实体")
    check(q, merged, budget_s=budget_s)
    return merged


def _import_children(
    q: BlockContract,
    children: tuple[BlockContract, ...],
    layouts: tuple[GridLayout, ...],
) -> _ImportedChildren:
    non_pole_units: list[Unit] = []
    built_pole_pts: set[Point] = set()
    opening_rows: list[tuple[str | int, ...]] = []
    pin_entries: dict[int, list[_PinEntry]] = defaultdict(list)
    parsed_by_child: list[list[PlacedPiece]] = []
    for lay in layouts:
        validate_layout(lay)
    reserved_core_name = _find_unique_core_name(layouts)
    global_names: set[str] = {reserved_core_name} if reserved_core_name else set()
    seen_frames = []

    for idx, (child, lay) in enumerate(zip(children, layouts)):
        if q.frame.intersect(child.frame) != child.frame:
            raise ValueError(f"子块 #{idx} ({child.frame}) 越出父块 {q.frame}")
        if any(prev.intersect(child.frame) is not None for prev in seen_frames):
            raise ValueError(f"子块 #{idx} 与其他子块发生区域重叠")
        seen_frames.append(child.frame)

        c_pieces, rename_map = _collect_and_namespace_units(idx, child, lay, global_names, non_pole_units, built_pole_pts)
        parsed_by_child.append(c_pieces)
        opening_rows.extend(_translate_child_opening(idx, lay.opening, rename_map))
        _collect_child_pins(idx, child, lay, pin_entries)

    if sum(cf.area for cf in seen_frames) != q.frame.area:
        raise ValueError("子块面积之和不等于父块面积")
    return _ImportedChildren(non_pole_units, built_pole_pts, opening_rows, pin_entries, parsed_by_child)


def _find_unique_core_name(layouts: tuple[GridLayout, ...]) -> str:
    cores = [u for lay in layouts for u in lay.units if u.kind and u.kind[0] == "协议核心"]
    if len(cores) > 1:
        raise ValueError("多个子块重复包含协议核心")
    return cores[0].name if cores else ""


def _collect_and_namespace_units(
    idx: int,
    child: BlockContract,
    lay: GridLayout,
    global_names: set[str],
    non_pole_units: list[Unit],
    built_pole_pts: set[Point],
) -> tuple[list[PlacedPiece], dict[str, str]]:
    child_pieces: list[PlacedPiece] = []
    local_names: set[str] = set()
    rename_map: dict[str, str] = {}

    for u_i, u in enumerate(lay.units):
        p = parse_unit(u_i, u)
        if p.category == "供电桩":
            if u.name:
                if u.name in local_names:
                    raise ValueError(f"子块 #{idx} 内部摆件名称重复: {u.name!r}")
                local_names.add(u.name)
            built_pole_pts.add(u.xy)
            continue
        if child.frame.intersect(p.rect) != p.rect:
            raise ValueError(f"子块 #{idx} 内的摆件 {u} 越出子块边界 {child.frame}")
        new_u = u
        if u.name:
            if u.name.startswith("pin:") or u.name in local_names:
                raise ValueError(f"子块 #{idx} 内部摆件名称非法或重复: {u.name!r}")
            local_names.add(u.name)
            new_name = u.name if p.category == "协议核心" else _allocate_merged_name(idx, u.name, global_names)
            rename_map[u.name] = new_name
            if new_name != u.name:
                new_u = u._replace(name=new_name)
                p = parse_unit(u_i, new_u)
        non_pole_units.append(new_u)
        child_pieces.append(p)
    return child_pieces, rename_map


def _allocate_merged_name(idx: int, raw_name: str, global_names: set[str]) -> str:
    cand = raw_name
    seq = 0
    while cand in global_names:
        cand = f"c{idx}_{raw_name}" if seq == 0 else f"c{idx}_{seq}_{raw_name}"
        seq += 1
    global_names.add(cand)
    return cand


def _translate_child_opening(
    idx: int,
    opening: tuple[tuple[str | int, ...], ...],
    rename_map: dict[str, str],
) -> list[tuple[str | int, ...]]:
    translated: list[tuple[str | int, ...]] = []
    for row in opening:
        if len(row) < 2 or not isinstance(row[0], str) or not isinstance(row[1], str):
            raise ValueError(f"子块 #{idx} 开局指令格式非法: {row!r}")
        if row[1] not in rename_map:
            raise ValueError(f"子块 #{idx} 开局指令引用了本块不存在的非桩单位 {row[1]!r}: {row!r}")
        translated.append((row[0], rename_map[row[1]], *row[2:]))
    return translated


def _collect_child_pins(
    idx: int,
    child: BlockContract,
    lay: GridLayout,
    pin_entries: dict[int, list[_PinEntry]],
) -> None:
    if len(lay.pins) != len(child.pins):
        raise ValueError(f"子块 #{idx} 边口数量不符")
    cmap = {c.id: c for c in lay.pins}
    if len(cmap) != len(lay.pins):
        raise ValueError(f"子块 #{idx} 存在重复口编号")
    used_dir_slots: set[tuple[str, str, int]] = set()
    for pin in child.pins:
        if pin.id not in cmap:
            raise ValueError(f"子块 #{idx} 缺少边口 #{pin.id} 的落位记录")
        slot = cmap[pin.id].slot
        if not (pin.window[0] <= slot <= pin.window[1]):
            raise ValueError(f"子块 #{idx} 边口 #{pin.id} 落格 {slot} 越出窗口 {pin.window}")
        dir_slot = (pin.side, pin.io, slot)
        if dir_slot in used_dir_slots:
            raise ValueError(f"子块 #{idx} 边 {pin.side} 格 {slot} 方向 {pin.io} 重复分配了多条同向口")
        used_dir_slots.add(dir_slot)
        pin_entries[pin.id].append(
            _PinEntry(
                idx, pin.id, pin.side, pin.io, pin.item, pin.rate, slot,
                child.frame.cell(pin.side, slot), child.frame.outside(pin.side, slot),
            )
        )


def _pair_pins(
    q: BlockContract, pin_entries: dict[int, list[_PinEntry]]
) -> tuple[dict[int, int], Counter[tuple[Point, Point]]]:
    parent_pin_map = {p.id: p for p in q.pins}
    parent_slots: dict[int, int] = {}
    expected_crossings: Counter[tuple[Point, Point]] = Counter()

    for pid, entries in sorted(pin_entries.items()):
        if pid in parent_pin_map:
            if len(entries) != 1:
                raise ValueError(f"父块外口 #{pid} 在子块中出现了 {len(entries)} 次")
            e, pp = entries[0], parent_pin_map[pid]
            if (e.side, e.io, e.item, e.rate) != (pp.side, pp.io, pp.item, pp.rate):
                raise ValueError(f"父块外口 #{pid} 属性与子块不一致")
            if e.bcell != q.frame.cell(pp.side, e.slot) or not (pp.window[0] <= e.slot <= pp.window[1]):
                raise ValueError(f"父块外口 #{pid} 落格 {e.slot} 与父块边界或窗口不符")
            parent_slots[pid] = e.slot
            continue

        if len(entries) != 2:
            raise ValueError(f"内部缝口 #{pid} 必须在恰好两个子块中配对，实际出现 {len(entries)} 次")
        a, b = entries
        if a.child_idx == b.child_idx or {a.io, b.io} != {"进", "出"} or a.side != OPPOSITE[b.side]:
            raise ValueError(f"内部缝口 #{pid} 方向或所属子块配对非法")
        if a.item != b.item or a.rate != b.rate or a.bcell != b.ocell or b.bcell != a.ocell:
            raise ValueError(f"内部缝口 #{pid} 货速或格坐标未对齐: {a.bcell} vs {b.bcell}")
        src_cell, dst_cell = (a.bcell, b.bcell) if a.io == "出" else (b.bcell, a.bcell)
        expected_crossings[(src_cell, dst_cell)] += 1

    if len(parent_slots) != len(q.pins):
        raise ValueError("父块外口未能由子块完整覆盖")
    return parent_slots, expected_crossings


def _verify_cross_seam_channels(
    children: tuple[BlockContract, ...],
    parsed_by_child: list[list[PlacedPiece]],
    expected_crossings: Counter[tuple[Point, Point]],
) -> None:
    """从各子块边界实际物理端口反推跨缝有向通道多重集，与声明跨缝口精确比对。"""
    out_ports: dict[tuple[Point, str], tuple[int, PlacedPiece]] = {}
    in_ports: dict[tuple[Point, str], tuple[int, PlacedPiece]] = {}

    for c_idx, (child, c_pieces) in enumerate(zip(children, parsed_by_child)):
        for p in c_pieces:
            for gp in p.ports:
                nc = step(gp.xy, gp.side)
                if not child.frame.contains(nc):
                    (out_ports if gp.io == "出" else in_ports)[(gp.xy, gp.side)] = (c_idx, p)

    actual_crossings: Counter[tuple[Point, Point]] = Counter()
    for (cell, side), (c_idx, src_p) in out_ports.items():
        nc = step(cell, side)
        hit = in_ports.get((nc, OPPOSITE[side]))
        if hit is None:
            continue
        dst_idx, dst_p = hit
        if dst_idx != c_idx and (src_p.is_transport or dst_p.is_transport):
            actual_crossings[(cell, nc)] += 1

    if actual_crossings != expected_crossings:
        extra = sorted((actual_crossings - expected_crossings).elements())
        missing = sorted((expected_crossings - actual_crossings).elements())
        raise ValueError(f"跨缝实际物理通道与声明不符: 意外接通={extra}, 缺失或重数不足={missing}")
