"""按施工清单的指令顺序还原开局状态，检查端口、存货与开关。"""
from __future__ import annotations

from dataclasses import dataclass

from ..catalog import BOX_SLOTS, DUAL_SLOT_MACHINES, ITEMS, ORES, SPECS, STOCK_PER_SLOT
from ..contract import SIDES
from .geometry import GridPort, PlacedPiece


@dataclass(frozen=True, slots=True)
class OpeningState:
    by_name: dict[str, PlacedPiece]
    targets: dict[tuple[int, int], str | None]
    gates: dict[int, str | None]
    storage: dict[int, bool]
    enabled: dict[int, bool]
    stocks: dict[int, dict[str, int]]
    box_slots: dict[int, list[tuple[str, int]]]


def reduce_opening(
    all_pieces: tuple[PlacedPiece, ...],
    opening: tuple[tuple[str | int, ...], ...],
) -> OpeningState:
    """按指令顺序归并开局最终状态（state.rs / action.rs / snapshot.rs 语义）。"""
    by_name: dict[str, PlacedPiece] = {}
    for p in all_pieces:
        if p.unit.name:
            if p.unit.name.startswith("pin:"):
                raise ValueError(f"摆件名称不得使用保留前缀 'pin:': {p.unit.name!r}")
            if p.unit.name in by_name:
                raise ValueError(f"摆件名称重复: {p.unit.name!r}")
            by_name[p.unit.name] = p

    state = OpeningState(
        by_name=by_name,
        targets={},
        gates={},
        storage={},
        enabled={p.index: True for p in all_pieces if p.category in ("制造", "协议储存箱")},
        stocks={},
        box_slots={},
    )
    for row in opening:
        _apply_opening_row(row, state)
    return state


def _apply_opening_row(row: tuple[str | int, ...], state: OpeningState) -> None:
    if not row or not isinstance(row[0], str):
        raise ValueError(f"开局指令格式错误: {row!r}")
    op = row[0]
    if op == "指向" and len(row) == 4:
        piece = _lookup_named(state.by_name, row[1], ("仓库取货口", "协议核心"), op)
        if row[3] is not None and row[3] not in ORES:
            raise ValueError(f"指向指令矿种无效: {row[3]!r}")
        gp = _select_output_port(piece, row[2])
        assert gp.outlet_index is not None
        state.targets[(piece.index, gp.outlet_index)] = row[3]
    elif op == "放行" and len(row) == 3:
        piece = _lookup_named(state.by_name, row[1], ("物品准入口",), op)
        if row[2] is not None and row[2] not in ITEMS:
            raise ValueError(f"放行指令货种无效: {row[2]!r}")
        state.gates[piece.index] = row[2]
    elif op == "仓储模式" and len(row) == 3 and type(row[2]) is bool:
        piece = _lookup_named(state.by_name, row[1], ("协议储存箱",), op)
        state.storage[piece.index] = row[2]
    elif op == "开关" and len(row) == 3 and type(row[2]) is bool:
        piece = _lookup_named(state.by_name, row[1], ("制造", "协议储存箱"), op)
        state.enabled[piece.index] = row[2]
    elif op == "放货" and len(row) == 4 and row[2] in ITEMS and type(row[3]) is int and row[3] > 0:
        piece = _lookup_named(state.by_name, row[1], ("制造", "协议储存箱"), op)
        _apply_put_stock(piece, str(row[2]), int(row[3]), state)
    else:
        raise ValueError(f"开局指令格式或参数无效: {row!r}")


def _apply_put_stock(piece: PlacedPiece, item: str, count: int, state: OpeningState) -> None:
    """按模拟器 model.rs / snapshot.rs 校验制造存货格数、配方物种与单格上限 50，及专箱 6×50 容量。"""
    if piece.category == "制造":
        m_type = piece.unit.kind[1]
        max_slots = 2 if m_type in DUAL_SLOT_MACHINES else 1
        cur = state.stocks.setdefault(piece.index, {})
        new_cnt = cur.get(item, 0) + count
        if new_cnt > STOCK_PER_SLOT:
            raise ValueError(f"制造单位 {piece.unit.name!r} 的 {item} 放货累计 {new_cnt} 超过单格上限 {STOCK_PER_SLOT}")
        cur[item] = new_cnt
        if len(cur) > max_slots:
            raise ValueError(f"制造单位 {piece.unit.name!r} 放货物种数 {len(cur)} 超过存货格数 {max_slots}")
        recipes = [
            {it for it, _, _ in row["进货"]}
            for s_name, row in SPECS.items()
            if row["机型"] == m_type and (not piece.unit.spec or s_name == piece.unit.spec)
        ]
        if not any(set(cur) <= r_set for r_set in recipes):
            raise ValueError(f"制造单位 {piece.unit.name!r} 放货物种 {sorted(cur)} 与机型配方用料不符")
        return

    slots = state.box_slots.setdefault(piece.index, [])
    rem = count
    for idx, (s_it, s_cnt) in enumerate(slots):
        if s_it == item and s_cnt < STOCK_PER_SLOT and rem > 0:
            add_n = min(rem, STOCK_PER_SLOT - s_cnt)
            slots[idx] = (s_it, s_cnt + add_n)
            rem -= add_n
    while rem > 0 and len(slots) < BOX_SLOTS:
        add_n = min(rem, STOCK_PER_SLOT)
        slots.append((item, add_n))
        rem -= add_n
    if rem > 0:
        raise ValueError(f"协议储存箱 {piece.unit.name!r} 放货超出 {BOX_SLOTS}×{STOCK_PER_SLOT} 容量上限")


def _lookup_named(
    by_name: dict[str, PlacedPiece],
    name: object,
    allowed_categories: tuple[str, ...],
    op_label: str,
) -> PlacedPiece:
    if not isinstance(name, str) or name not in by_name:
        raise ValueError(f"{op_label}指令引用了未知单位名: {name!r}")
    piece = by_name[name]
    if piece.category not in allowed_categories:
        raise ValueError(f"{op_label}指令不能作用于 {piece.category} ({name!r})")
    return piece


def _select_output_port(piece: PlacedPiece, selector: str | int) -> GridPort:
    out_ports = [p for p in piece.ports if p.io == "出"]
    if isinstance(selector, str):
        words = selector.split()
        if not (1 <= len(words) <= 2) or words[0] not in SIDES:
            raise ValueError(f"{piece.unit.name} 的端口选择器非法: {selector!r}")
        on_side = sorted([p for p in out_ports if p.side == words[0]], key=lambda p: p.xy)
        if len(words) == 2:
            if not words[1].isdigit():
                raise ValueError(f"端口序号非法: {selector!r}")
            idx = int(words[1])
        elif len(on_side) == 1:
            idx = 1
        else:
            raise ValueError(f"{piece.unit.name} 在 {words[0]} 边有多个出口，须指明序号")
        if not (1 <= idx <= len(on_side)):
            raise ValueError(f"{piece.unit.name} 端口序号越界: {selector!r}")
        return on_side[idx - 1]

    if type(selector) is not int or len({p.side for p in out_ports}) > 1:
        raise ValueError(f"{piece.unit.name} 端口选择器无效或存在多边歧义: {selector!r}")
    ordered = sorted(out_ports, key=lambda p: p.xy)
    if not (1 <= selector <= len(ordered)):
        raise ValueError(f"{piece.unit.name} 端口序号越界: {selector!r}")
    return ordered[selector - 1]


def check_facility_opening_states(
    pieces: tuple[PlacedPiece, ...], opening: OpeningState
) -> None:
    """核验机器与专箱的最终开局状态（step.rs:139 storage=True 停止无线传输，正常入仓须为 False）。"""
    for p in pieces:
        if p.category in ("制造", "协议储存箱") and not opening.enabled.get(p.index, True):
            raise ValueError(f"{p.category}@{p.unit.xy} 在开局最终状态处于关停状态")
        if p.category == "协议储存箱" and opening.storage.get(p.index, False):
            raise ValueError(f"协议储存箱@{p.unit.xy} 在开局最终状态开启了仓储模式，停止无线入仓")
