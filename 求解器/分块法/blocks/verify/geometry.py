"""同源几何与布局派生：摆件校验与端口展开、墙槽空地分类、目标尺寸方向规则及 GridLayout 派生。"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ..catalog import CORE_OUTLET_OFFSETS, CORE_SIDE, MACHINE_SIZES, ORES, SPECS, TRANSPORT
from ..contract import (
    BlockContract,
    Contact,
    GridLayout,
    OPPOSITE,
    Point,
    Port,
    Rect,
    SIDES,
    Unit,
    pole_body,
    step,
)


@dataclass(frozen=True, slots=True)
class GridPort:
    xy: Point
    side: str
    io: str
    sub_unit: int = 0
    outlet_index: int | None = None


@dataclass(frozen=True, slots=True)
class PlacedPiece:
    index: int
    unit: Unit
    category: str
    rect: Rect
    ports: tuple[GridPort, ...]

    @property
    def is_transport(self) -> bool:
        return self.category in TRANSPORT


@dataclass(frozen=True, slots=True)
class WallSlotClassification:
    """墙口槽与空地的单一事实来源：所有墙槽禁摆其他设备，但闲置墙槽允许与 reserves / target 空地重叠。"""
    wall_rects: tuple[Rect, ...]
    all_cells: frozenset[Point]
    mandatory_indices: frozenset[int]
    mandatory_cells: frozenset[Point]
    eligible_indices: frozenset[int]
    overlap_conflict: bool


def rect_satisfies_target(width: int, height: int, target: Point) -> bool:
    """目标空地尺寸方向唯一判据：按给定 (宽, 高) 轴向匹配，不暗中互换宽高（与 upper.choices / engine.realized 一致）。"""
    return width >= target[0] and height >= target[1]


def classify_wall_slots(q: BlockContract) -> WallSlotClassification:
    """统一判定固定启用、配额可选与确定闲置墙口槽（verify 与 lower 共用）。"""
    reserve_cells = frozenset(c for r in q.reserves for c in r.cells())
    rects: list[Rect] = []
    all_cells: set[Point] = set()
    mandatory_idx: set[int] = set()
    mandatory_cells: set[Point] = set()
    eligible_idx: set[int] = set()
    conflict = False

    for i, w in enumerate(q.walls):
        wr = w.rect(q.root)
        rects.append(wr)
        wcells = set(wr.cells())
        if wcells & all_cells:
            conflict = True
        all_cells.update(wcells)
        hits_res = bool(wcells & reserve_cells)
        if q.quota is None and not q.is_idle(w):
            mandatory_idx.add(i)
            mandatory_cells.update(wcells)
            if hits_res:
                conflict = True
        if not q.is_idle(w) and not hits_res:
            eligible_idx.add(i)

    return WallSlotClassification(
        tuple(rects), frozenset(all_cells), frozenset(mandatory_idx),
        frozenset(mandatory_cells), frozenset(eligible_idx), conflict,
    )


def candidate_target_rects(
    q: BlockContract,
    walls: WallSlotClassification,
    core_cells: set[Point] | frozenset[Point],
) -> tuple[Rect, ...]:
    """枚举 q.frame 内满足 rect_satisfies_target 且不撞核心与必建墙口槽的全部待选目标空地矩形。"""
    if q.target is None:
        return ()
    f = q.frame
    tw, th = q.target
    if not rect_satisfies_target(f.w, f.h, q.target):
        return ()
    hard_blocked = set(core_cells) | set(walls.mandatory_cells)
    out: list[Rect] = []
    for tx in range(f.x, f.right - tw + 1):
        for ty in range(f.y, f.bottom - th + 1):
            tr = Rect(tx, ty, tw, th)
            if not any(c in hard_blocked for c in tr.cells()):
                out.append(tr)
    return tuple(out)


def contract_items(q: BlockContract, extra: Iterable[str] = ()) -> tuple[str, ...]:
    """提取题目与附加标注涉及的全部活跃货种（verify 与 lower 共用单一来源）。"""
    items = (
        set(ORES)
        | set(extra)
        | {p.item for p in q.pins}
        | {b.item for b in q.boxes}
        | {it for c in q.specs for sd in ("进货", "出货") for it, _, _ in SPECS[c.name][sd]}
        | ({ln.item for ln in q.core.inputs} if q.core else set())
    )
    return tuple(sorted(items)) or (ORES[0],)


def parse_unit(index: int, unit: Unit) -> PlacedPiece:
    """先严格校验 Unit 参数与坐标合法性（非法统一抛 ValueError），再派生矩形与物理端口。"""
    _validate_unit_schema(index, unit)
    cat = unit.kind[0]
    rect = unit.rect
    ports = (
        _parse_transport_ports(unit, cat)
        if cat in TRANSPORT
        else _parse_facility_ports(unit, cat, rect)
    )
    return PlacedPiece(index, unit, cat, rect, ports)


def _validate_unit_schema(index: int, unit: Unit) -> None:
    if not isinstance(unit.xy, tuple) or len(unit.xy) != 2 or any(type(v) is not int for v in unit.xy):
        raise ValueError(f"摆件 #{index} 坐标非法: {unit.xy!r}")
    if not isinstance(unit.kind, tuple) or not unit.kind or any(not isinstance(s, str) for s in unit.kind):
        raise ValueError(f"摆件 #{index} 种类格式非法: {unit.kind!r}")
    cat = unit.kind[0]
    if cat == "传送带":
        if len(unit.kind) != 3 or unit.kind[1] not in SIDES or unit.kind[2] not in SIDES or unit.kind[1] == unit.kind[2]:
            raise ValueError(f"摆件 #{index} 传送带方向非法: {unit.kind}")
    elif cat in ("物品准入口", "分流器", "汇流器", "桥接器", "协议储存箱"):
        if len(unit.kind) != 2 or unit.kind[1] not in SIDES:
            raise ValueError(f"摆件 #{index} {cat}朝向非法: {unit.kind}")
    elif cat == "供电桩":
        if len(unit.kind) != 1:
            raise ValueError(f"摆件 #{index} 供电桩参数非法: {unit.kind}")
    elif cat == "仓库取货口":
        if len(unit.kind) != 2 or unit.kind[1] not in ("右", "上"):
            raise ValueError(f"摆件 #{index} 仓库取货口朝向非法: {unit.kind}")
    elif cat == "协议核心":
        if len(unit.kind) != 2 or unit.kind[1] not in ("上下", "左右"):
            raise ValueError(f"摆件 #{index} 协议核心取货轴非法: {unit.kind}")
    elif cat == "制造":
        if len(unit.kind) != 3 or unit.kind[1] not in MACHINE_SIZES or unit.kind[2] not in SIDES:
            raise ValueError(f"摆件 #{index} 制造机机型或朝向非法: {unit.kind}")
    else:
        raise ValueError(f"摆件 #{index} 未知种类: {unit.kind}")


def _parse_transport_ports(unit: Unit, cat: str) -> tuple[GridPort, ...]:
    x, y = unit.xy
    if cat == "传送带":
        return (GridPort((x, y), unit.kind[1], "进"), GridPort((x, y), unit.kind[2], "出"))
    if cat == "物品准入口":
        return (GridPort((x, y), OPPOSITE[unit.kind[1]], "进"), GridPort((x, y), unit.kind[1], "出"))
    if cat == "分流器":
        in_s = unit.kind[1]
        return (GridPort((x, y), in_s, "进"), *(GridPort((x, y), s, "出") for s in SIDES if s != in_s))
    if cat == "汇流器":
        out_s = unit.kind[1]
        return (*(GridPort((x, y), s, "进") for s in SIDES if s != out_s), GridPort((x, y), out_s, "出"))
    return tuple(
        gp
        for d_idx, in_s in enumerate(SIDES)
        for gp in (GridPort((x, y), in_s, "进", sub_unit=d_idx), GridPort((x, y), OPPOSITE[in_s], "出", sub_unit=d_idx))
    )


def _parse_facility_ports(unit: Unit, cat: str, rect: Rect) -> tuple[GridPort, ...]:
    x, y = unit.xy
    if cat == "供电桩":
        return ()
    if cat == "仓库取货口":
        pt = (x, y + 1) if unit.kind[1] == "右" else (x + 1, y)
        return (GridPort(pt, unit.kind[1], "出", outlet_index=0),)
    if cat == "协议核心":
        return _parse_core_ports(unit)
    orient = unit.kind[1] if cat == "协议储存箱" else unit.kind[2]
    return (*_face_ports(rect, OPPOSITE[orient], "进"), *_face_ports(rect, orient, "出"))


def _parse_core_ports(unit: Unit) -> tuple[GridPort, ...]:
    """按模拟器 geometry.rs:49-64 生成协议核心端口：出矿两面仅 1/4/7 共 6 出，另两面 1..7 共 14 进。"""
    x, y = unit.xy
    out_sides = ("上", "下") if unit.kind[1] == "上下" else ("左", "右")
    ports: list[GridPort] = []
    out_idx = 0
    for side in SIDES:
        for d in range(1, CORE_SIDE - 1):
            cell = (
                (x + d, y) if side == "上"
                else (x + d, y + CORE_SIDE - 1) if side == "下"
                else (x, y + d) if side == "左"
                else (x + CORE_SIDE - 1, y + d)
            )
            if side in out_sides:
                if d in CORE_OUTLET_OFFSETS:
                    ports.append(GridPort(cell, side, "出", outlet_index=out_idx))
                    out_idx += 1
            else:
                ports.append(GridPort(cell, side, "进"))
    return tuple(ports)


def _face_ports(rect: Rect, side: str, io: str) -> list[GridPort]:
    if side == "上":
        return [GridPort((px, rect.y), "上", io) for px in range(rect.x, rect.right)]
    if side == "下":
        return [GridPort((px, rect.bottom - 1), "下", io) for px in range(rect.x, rect.right)]
    if side == "左":
        return [GridPort((rect.x, py), "左", io) for py in range(rect.y, rect.bottom)]
    return [GridPort((rect.right - 1, py), "右", io) for py in range(rect.y, rect.bottom)]


def derive_grid_layout(
    q: BlockContract,
    non_pole_units: list[Unit],
    selected_poles: tuple[Point, ...],
    pin_slots: dict[int, int],
    opening: tuple[tuple[str | int, ...], ...] | list[tuple[str | int, ...]],
    engine: str,
) -> GridLayout | None:
    """从非桩实体、给定供电桩集合与口位统一派生施工桩、占格、外露端口与 GridLayout（shared 与 combine 共用）。"""
    f = q.frame
    fixed_set = set(q.power.fixed)
    poles_sorted = tuple(sorted(set(selected_poles)))
    units = list(non_pole_units)
    for pt in poles_sorted:
        body = pole_body(pt)
        if f.intersect(body) == body or (f.intersect(body) is not None and pt not in fixed_set):
            units.append(Unit(("供电桩",), pt))

    parsed = [parse_unit(i, u) for i, u in enumerate(units)]
    by_cell = {cell: p for p in parsed if p.category != "供电桩" for cell in p.rect.cells()}
    contacts: list[Contact] = []
    for pin in q.pins:
        sl = pin_slots[pin.id]
        bcell = f.cell(pin.side, sl)
        if bcell not in by_cell:
            return None
        contacts.append(Contact(pin.id, sl, by_cell[bcell].category))

    occupied = sorted(set(by_cell) | {c for pt in poles_sorted for c in pole_body(pt).cells() if f.contains(c)})
    pmap = {p.id: p for p in q.pins}
    decl = {(f.cell(pmap[c.id].side, c.slot), pmap[c.id].side, pmap[c.id].io) for c in contacts}
    exposed = [
        Port(gp.xy, gp.side, gp.io, p.category, (gp.xy, gp.side, gp.io) in decl)
        for p in parsed if p.category != "供电桩"
        for gp in p.ports if not f.contains(step(gp.xy, gp.side))
    ]
    return GridLayout(
        units=tuple(units),
        pins=tuple(sorted(contacts, key=lambda c: c.id)),
        poles=poles_sorted,
        new_poles=tuple(pt for pt in poles_sorted if pt not in fixed_set),
        occupied_cells=tuple(occupied),
        exposed_ports=tuple(exposed),
        engine=engine,
        opening=tuple(opening),
    )


def find_empty_rect(
    occupied: set[Point],
    frame: Rect,
    required_size: Point | None = None,
) -> Rect | None:
    """按模拟器 empty_rect.rs 与 rect_satisfies_target 找 (面积, 短边) 最优合法空矩形。"""
    target = required_size if required_size is not None else (1, 1)
    heights = [0] * frame.w
    best_key = (-1, -1)
    best_rect: Rect | None = None

    for row in range(frame.h):
        gy = frame.y + row
        for col in range(frame.w):
            heights[col] = 0 if (frame.x + col, gy) in occupied else (heights[col] + 1)
        stack: list[tuple[int, int]] = []
        for col in range(frame.w + 1):
            cur_h = heights[col] if col < frame.w else 0
            start = col
            while stack and stack[-1][1] > cur_h:
                c0, h0 = stack.pop()
                w0 = col - c0
                if rect_satisfies_target(w0, h0, target):
                    key = (w0 * h0, min(w0, h0))
                    if key > best_key:
                        best_key = key
                        best_rect = Rect(frame.x + c0, gy - h0 + 1, w0, h0)
                start = c0
            if not stack or stack[-1][1] < cur_h:
                stack.append((start, cur_h))
    return best_rect
