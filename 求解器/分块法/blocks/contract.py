"""跨模块的值对象。坐标均为全局格，矩形右下界不含，口位区间含两端。

上层交付的任务不会随试探改变。定口、禁格、借桩只通过 restrict 派生新任务。
输入输出格式集中在 codec，几何以外的整题条件由 validate 检查。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal, NamedTuple

from .catalog import (
    MIN_EMPTY_SIDE,
    ORES,
    BASE_SIDE,
    CORE_SIDE,
    WALL_LENGTH,
    POLE_SIDE,
    POLE_MARGIN,
    POLE_REACH,
    SIZES,
    MACHINE_SIZES,
    SPECS,
)


class Count(NamedTuple):
    name: str
    count: int


class CoreOutput(NamedTuple):
    side: str | None
    ore: str
    count: int


class Lane(NamedTuple):
    item: str
    rate: int


Point = tuple[int, int]
Mouth = tuple[int, int, str]
SIDES = ("上", "右", "下", "左")
STEP = dict(zip(SIDES, ((0, -1), (1, 0), (0, 1), (-1, 0))))
OPPOSITE = dict(zip(SIDES, ("下", "左", "上", "右")))


def pin_name(pin_id: int) -> str:
    """接线和缓存共用同一套边口名。"""
    if type(pin_id) is not int or pin_id < 0:
        raise ValueError("口编号须为非负整数")
    return f"pin:{pin_id}"


def parse_pin_name(label: str) -> int:
    """只接受 pin_name 能原样写出的名称。"""
    if isinstance(label, str) and label.startswith("pin:"):
        tail = label[4:]
        if tail.isascii() and tail.isdecimal():
            pin_id = int(tail)
            if pin_name(pin_id) == label:
                return pin_id
    raise ValueError(f"无效的边口端点 {label!r}")


def step(point: Point, side: str) -> Point:
    """沿给定方向前进一步。边界外的虚拟端点也保留全局坐标。"""
    dx, dy = STEP[side]
    return point[0] + dx, point[1] + dy


def direction_between(a: Point, b: Point) -> str:
    delta = b[0] - a[0], b[1] - a[1]
    for side, offset in STEP.items():
        if offset == delta:
            return side
    raise ValueError(f"两点不相邻 {a}、{b}")


class Rect(NamedTuple):
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def area(self) -> int:
        return self.w * self.h

    def cells(self):
        for x in range(self.x, self.right):
            for y in range(self.y, self.bottom):
                yield x, y

    def contains(self, p: Point) -> bool:
        x, y = p
        return self.x <= x < self.right and self.y <= y < self.bottom

    def intersect(self, other: Rect) -> Rect | None:
        x, y = max(self.x, other.x), max(self.y, other.y)
        w = min(self.right, other.right) - x
        h = min(self.bottom, other.bottom) - y
        return Rect(x, y, w, h) if min(w, h) > 0 else None

    def span(self, side: str) -> tuple[int, int]:
        if side in ("左", "右"):
            return self.y, self.bottom - 1
        if side in ("上", "下"):
            return self.x, self.right - 1
        raise ValueError(f"未知边 {side}")

    def cell(self, side: str, slot: int) -> Point:
        return {
            "上": (slot, self.y),
            "下": (slot, self.bottom - 1),
            "左": (self.x, slot),
            "右": (self.right - 1, slot),
        }[side]

    def on_edge(self, mouth: Mouth) -> bool:
        x, y, side = mouth
        if side not in SIDES or not self.contains((x, y)):
            return False
        slot = x if side in ("上", "下") else y
        return self.cell(side, slot) == (x, y)

    def outside(self, side: str, slot: int) -> Point:
        return step(self.cell(side, slot), side)


@dataclass(frozen=True, slots=True)
class Pin:
    id: int
    side: str
    io: str
    item: str
    rate: int
    lo: int
    hi: int
    slot: int | None = None

    @property
    def window(self) -> tuple[int, int]:
        return (self.lo, self.hi) if self.slot is None else (self.slot, self.slot)

    def at(self, slot: int) -> Pin:
        if type(slot) is not int:
            raise ValueError("定格须为整数")
        lo, hi = self.window
        if not lo <= slot <= hi:
            raise ValueError(f"过界带 {self.id} 已限于 [{lo}, {hi}]，不能改成 {slot}")
        return replace(self, slot=slot)


@dataclass(frozen=True, slots=True)
class Wall:
    side: str
    start: int
    ore: str | None = None

    def rect(self, root: Point) -> Rect:
        if self.side == "下":
            return Rect(self.start, root[1] - 1, WALL_LENGTH, 1)
        if self.side == "左":
            return Rect(0, self.start, 1, WALL_LENGTH)
        raise ValueError("取货口只能在左墙或底墙")

    def front(self, root: Point) -> Point:
        return (1, self.start + 1) if self.side == "左" else (self.start + 1, root[1] - 2)


@dataclass(frozen=True, slots=True)
class Core:
    xy: Point | None
    axis: str
    outputs: tuple[CoreOutput, ...] = ()
    inputs: tuple[Lane, ...] = ()

    @property
    def rect(self) -> Rect | None:
        return None if self.xy is None else Rect(*self.xy, CORE_SIDE, CORE_SIDE)


@dataclass(frozen=True, slots=True)
class Box:
    item: str
    rates: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Power:
    """self_contained 所有桩在内。fixed_shared 仅指定桩可在外。
    relaxed_shared_pool 可暂借外桩，最终在父题验证。relaxed_ignore 略去供电要求。
    """

    mode: str = "relaxed_shared_pool"
    fixed: tuple[Point, ...] = ()
    forbidden: tuple[Point, ...] = ()


@dataclass(frozen=True, slots=True)
class Rules:
    direct_mode: str = "both"
    allow_boundary_bridge: bool = True
    allow_product_merge: bool = True
    half_leaf_three_way: bool = True
    forbid_mouth_cells: tuple[Mouth, ...] = ()
    forbid_bridge_cells: tuple[Point, ...] = ()


def union(a: tuple, b: tuple) -> tuple:
    return tuple(sorted(set(a).union(b)))


@dataclass(frozen=True, slots=True)
class Restrictions:
    """一次额外试探的全部前提。每项都保留，不能凭失败把派生题升级为原题。"""

    pinned: tuple[tuple[int, int], ...] = ()
    forbidden_mouths: tuple[Mouth, ...] = ()
    forbidden_bridges: tuple[Point, ...] = ()
    forbidden_poles: tuple[Point, ...] = ()
    required_poles: tuple[Point, ...] = ()

    def __post_init__(self):
        for row in (
            self.pinned + self.forbidden_bridges + self.forbidden_poles + self.required_poles
        ):
            if len(row) != 2 or any(type(v) is not int or v < 0 for v in row):
                raise ValueError(f"临时限制中的坐标或编号无效 {row}")
        for x, y, side in self.forbidden_mouths:
            if type(x) is not int or type(y) is not int or side not in SIDES:
                raise ValueError("临时禁口无效")

    def __bool__(self):
        return bool(
            self.pinned
            or self.forbidden_mouths
            or self.forbidden_bridges
            or self.forbidden_poles
            or self.required_poles
        )

    def merge(self, other: Restrictions) -> Restrictions:
        return Restrictions(
            union(self.pinned, other.pinned),
            union(self.forbidden_mouths, other.forbidden_mouths),
            union(self.forbidden_bridges, other.forbidden_bridges),
            union(self.forbidden_poles, other.forbidden_poles),
            union(self.required_poles, other.required_poles),
        )


@dataclass(frozen=True, slots=True)
class BlockContract:
    frame: Rect
    root: Point = (BASE_SIDE, BASE_SIDE)
    specs: tuple[Count, ...] = ()
    pins: tuple[Pin, ...] = ()
    walls: tuple[Wall, ...] = ()
    quota: tuple[Count, ...] | None = None
    core: Core | None = None
    boxes: tuple[Box, ...] = ()
    reserves: tuple[Rect, ...] = ()
    power: Power = Power()
    rules: Rules = Rules()
    temporary: Restrictions = Restrictions()
    target: Point | None = None

    def __post_init__(self):
        # 配额按矿种命名，缺项代表零。不得在补零时合并冲突项或忽略未知矿种。
        if self.quota is not None:
            amounts = dict(self.quota)
            if len(amounts) == len(self.quota) and not amounts.keys() - set(ORES):
                object.__setattr__(self, "quota", tuple(Count(k, amounts.get(k, 0)) for k in ORES))

    @property
    def machines(self) -> int:
        return sum(n for _, n in self.specs)

    @property
    def is_factory(self) -> bool:
        return (
            self.frame == Rect(0, 0, BASE_SIDE, BASE_SIDE)
            and self.core is not None
            and not self.pins
        )

    @property
    def required_size(self) -> Point:
        if self.target:
            return self.target
        candidates = [r for r in self.reserves if min(r.w, r.h) >= MIN_EMPTY_SIDE]
        if candidates:
            r = max(candidates, key=lambda box: (box.area, min(box.w, box.h)))
            return r.w, r.h
        return MIN_EMPTY_SIDE, MIN_EMPTY_SIDE

    def is_idle(self, wall: Wall) -> bool:
        """已确定不会建造的槽位。槽位依然要留空。"""
        if self.quota is None:
            return wall.ore is None
        return not any(n for _, n in self.quota)

    def may_be_idle(self, wall: Wall) -> bool:
        if self.quota is None:
            return self.is_idle(wall)
        return sum(n for _, n in self.quota) < len(self.walls)

    def restrict(self, extra: Restrictions) -> BlockContract:
        t = self.temporary.merge(extra)
        by_id = dict(t.pinned)
        if len(by_id) != len(t.pinned) or by_id.keys() - {p.id for p in self.pins}:
            raise ValueError("同一口位指派冲突或编号不存在")
        power = Power(
            self.power.mode,
            union(self.power.fixed, t.required_poles),
            union(self.power.forbidden, t.forbidden_poles),
        )
        if set(power.fixed).intersection(power.forbidden):
            raise ValueError("同一供电桩被同时要求和禁止")
        rules = replace(
            self.rules,
            forbid_mouth_cells=union(self.rules.forbid_mouth_cells, t.forbidden_mouths),
            forbid_bridge_cells=union(self.rules.forbid_bridge_cells, t.forbidden_bridges),
        )
        pins = tuple(p.at(by_id[p.id]) if p.id in by_id else p for p in self.pins)
        narrowed = replace(self, pins=pins, power=power, rules=rules, temporary=t)
        from .validate import validate

        validate(narrowed)
        return narrowed

    @classmethod
    def from_dict(cls, data: dict) -> BlockContract:
        from .codec import read_contract

        return read_contract(data)

    def to_dict(self) -> dict:
        from .codec import write_contract

        return write_contract(self)


class Unit(NamedTuple):
    kind: tuple[str, ...]
    xy: Point
    name: str = ""
    spec: str = ""

    @property
    def seed_command(self) -> tuple[str | int, ...] | None:
        if not self.spec:
            return None
        seed = SPECS[self.spec].get("投种")
        return ("放货", self.name, *seed) if seed else None

    @property
    def rect(self) -> Rect:
        kind = self.kind[0]
        if kind == "制造":
            w, h = MACHINE_SIZES[self.kind[1]]
            if self.kind[2] in ("左", "右"):
                w, h = h, w
        elif kind == "仓库取货口":
            w, h = SIZES[kind]
            if self.kind[1] in ("左", "右"):
                w, h = h, w
        else:
            w, h = SIZES.get(kind, (1, 1))
        return Rect(*self.xy, w, h)


class Contact(NamedTuple):
    id: int
    slot: int
    kind: str


class Net(NamedTuple):
    src: str
    dst: str
    item: str
    rate: int
    path: tuple[Point, ...]


class Port(NamedTuple):
    xy: Point
    side: str
    io: str
    kind: str
    declared: bool


@dataclass(frozen=True, slots=True)
class GridLayout:
    """实际摆件和它们兑现的有向接线。只有交付模拟器时才编码成清单。"""

    units: tuple[Unit, ...]
    pins: tuple[Contact, ...]
    nets: tuple[Net, ...] = ()
    poles: tuple[Point, ...] = ()
    new_poles: tuple[Point, ...] = ()
    occupied_cells: tuple[Point, ...] = ()
    exposed_ports: tuple[Port, ...] = ()
    engine: str = ""
    opening: tuple[tuple[str | int, ...], ...] = ()

    @property
    def manifest(self) -> dict:
        from .codec import manifest

        return manifest(self)

    def to_dict(self) -> dict:
        from .codec import write_layout

        return write_layout(self)

    @classmethod
    def from_dict(cls, data: dict) -> GridLayout:
        from .codec import read_layout

        return read_layout(data)


def coverage(p: Point) -> Rect:
    """桩左上坐标对应的供电矩形，和桩实体占用的四格分开计算。"""
    return Rect(p[0] - POLE_MARGIN, p[1] - POLE_MARGIN, POLE_REACH, POLE_REACH)


def pole_body(p: Point) -> Rect:
    return Rect(*p, POLE_SIDE, POLE_SIDE)


def covering_pole_coords(device: Rect, bounds: Rect | None = None):
    """供电域触到设备即可。给定地界时，桩体本身须完全落在界内。"""
    def positions(start, stop, limits):
        lo = start - POLE_MARGIN - POLE_SIDE + 1
        hi = stop + POLE_MARGIN
        if limits:
            lo = max(lo, limits[0])
            hi = min(hi, limits[1] - POLE_SIDE + 1)
        return range(lo, hi)

    xs = positions(device.x, device.right, (bounds.x, bounds.right) if bounds else None)
    ys = positions(device.y, device.bottom, (bounds.y, bounds.bottom) if bounds else None)
    for x in xs:
        for y in ys:
            yield x, y


@dataclass(frozen=True, slots=True)
class Result:
    status: Literal["FEASIBLE", "INFEASIBLE", "UNKNOWN"]
    layout: GridLayout | None = None
    reason: str = ""
    scope: str = ""
    temporary: Restrictions = Restrictions()

    def __post_init__(self):
        if self.status not in ("FEASIBLE", "INFEASIBLE", "UNKNOWN"):
            raise ValueError(f"未知求解状态 {self.status}")
        if (self.status == "FEASIBLE") != (self.layout is not None):
            raise ValueError("只有可行结果必须携带图")
