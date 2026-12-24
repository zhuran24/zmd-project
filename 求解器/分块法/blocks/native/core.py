"""为一次直摆挑选核心各面的出矿、收货口。窄边筛选仅影响这次构造。"""

from collections import Counter
from itertools import product

from ..catalog import CORE_OUTLET_OFFSETS, CORE_SIDE, RATE
from ..contract import OPPOSITE, SIDES, Rect
from .state import Body, SearchMiss


def _gap(frame, core, side):
    return {
        "上": core.y,
        "下": frame.h - core.bottom,
        "左": core.x,
        "右": frame.w - core.right,
    }[side]


def _has_capacity(frame, core, side, feeds, pins, mode):
    """不足三格的夹道只能从两端或本面出矿。"""
    gap = _gap(frame, core, side)
    need = Counter(item for face, item in feeds if face == side)
    if not need or gap > 2:
        return True
    outlets = [pin for pin in pins if pin["向"] == "出" and pin["货"] in need]
    exits = Counter()
    if gap or mode != "none":
        for pin in outlets:
            if pin["边"] == side:
                exits[pin["货"]] += pin["速"]
    direct = sum(min(n * RATE, exits[item]) for item, n in need.items())
    first, last = core.span(side)
    sides = ("左", "右") if side in "上下" else ("上", "下")
    inside = (first > 0, last < frame.span(side)[1])
    ends = sum(
        clear or any(pin["边"] == end for pin in outlets) for end, clear in zip(sides, inside)
    )
    return sum(need.values()) * RATE <= gap * ends * RATE + direct


def _feeds(frame, core, data, pins, mode):
    axis = data["出矿轴"]
    ores = [(r.get("边"), r["矿"]) for r in data["出矿"] for _ in range(r["数"])]
    options = []
    for faces in product(*[(s,) if s else axis for s, _ in ores]):
        if any(side not in axis for side in faces):
            continue
        if any(faces.count(s) > len(CORE_OUTLET_OFFSETS) for s in axis):
            continue
        feeds = tuple((side, item) for side, (_, item) in zip(faces, ores))
        if all(_has_capacity(frame, core, s, feeds, pins, mode) for s in axis):
            options.append(feeds)
    if not options:
        raise SearchMiss("核心几何无可用朝向")
    return options


def _mouth(core, side, offset, output, item):
    xy = core.cell(side, core.span(side)[0] + offset)
    facing = side if output else OPPOSITE[side]
    attrs = dict(side=side, output=output, item=item, offset=offset)
    return Body("核口", f"核{side}{offset}", *xy, SIDES.index(facing), attrs)


def _output_offset(frame, core, side, item, slots, pins, mode):
    if _gap(frame, core, side) == 0 and mode != "none":
        for pin in pins:
            if pin["格"] is None or pin["边"] != side or pin["向"] != "出":
                continue
            offset = pin["格"] - core.span(side)[0]
            if pin["货"] == item and pin["速"] == RATE and offset in slots:
                slots.remove(offset)
                return offset
    return slots.pop()


def _inputs(frame, core, axis, pins, mode):
    inward = {pin["边"] for pin in pins if pin["向"] == "进"}
    for side in SIDES:
        if side not in axis and (_gap(frame, core, side) or (mode == "both" and side in inward)):
            for offset in range(1, CORE_SIDE - 1):
                yield side, offset


def core_bodies(data, frame: Rect, rng):
    """先入核心本体，再按供、需顺序返回核口。所有位置均为框内坐标。"""
    core = data["核心"]
    x, y = core["位置"]
    area = Rect(x - data["框"][0], y - data["框"][1], CORE_SIDE, CORE_SIDE)
    axis = core["出矿轴"]
    pins = data["过界带"]
    mode = data["边界规则"]["direct_mode"]
    feeds = rng.choice(_feeds(frame, area, core, pins, mode))
    yield Body("协议核心", "核心", area.x, area.y, attributes={"axis": axis}), 0
    slots = {s: rng.sample(CORE_OUTLET_OFFSETS, len(CORE_OUTLET_OFFSETS)) for s in axis}
    for side, item in feeds:
        offset = _output_offset(frame, area, side, item, slots[side], pins, mode)
        yield _mouth(area, side, offset, True, item), RATE
    inputs = list(_inputs(frame, area, axis, pins, mode))
    rng.shuffle(inputs)
    for row in core["收货"]:
        for _ in range(row["数"]):
            if not inputs:
                raise SearchMiss("该朝向的核心存货口无可接格")
            yield _mouth(area, *inputs.pop(), False, row["货"]), row["速"]
