"""根据原题全局坐标选核心的出矿和收货口。窄边筛选仅影响这次构造。"""

from collections import Counter
from itertools import product

from ..catalog import CORE_OUTLET_OFFSETS, CORE_SIDE, RATE
from ..contract import BlockContract, OPPOSITE, SIDES
from .state import Body, SearchMiss


def _gap(frame, core, side):
    return {
        "上": core.y - frame.y,
        "下": frame.bottom - core.bottom,
        "左": core.x - frame.x,
        "右": frame.right - core.right,
    }[side]


def _has_capacity(q, side, feeds):
    """不足三格的夹道只能从两端或本面出矿。"""
    core = q.core.rect
    gap = _gap(q.frame, core, side)
    need = Counter(item for face, item in feeds if face == side)
    if not need or gap > 2:
        return True
    outlets = [pin for pin in q.pins if pin.io == "出" and pin.item in need]
    exits = Counter()
    if gap or q.rules.direct_mode != "none":
        for pin in outlets:
            if pin.side == side:
                exits[pin.item] += pin.rate
    direct = sum(min(n * RATE, exits[item]) for item, n in need.items())
    first, last = core.span(side)
    start, end = q.frame.span(side)
    sides = ("左", "右") if side in "上下" else ("上", "下")
    ends = sum(
        clear or any(pin.side == lateral for pin in outlets)
        for lateral, clear in zip(sides, (first > start, last < end))
    )
    return sum(need.values()) * RATE <= gap * ends * RATE + direct


def _feeds(q):
    axis = q.core.axis
    ores = [(side, ore) for side, ore, count in q.core.outputs for _ in range(count)]
    options = []
    for faces in product(*[(s,) if s else axis for s, _ in ores]):
        if any(faces.count(s) > len(CORE_OUTLET_OFFSETS) for s in axis):
            continue
        feeds = tuple((side, item) for side, (_, item) in zip(faces, ores))
        if all(_has_capacity(q, side, feeds) for side in axis):
            options.append(feeds)
    if not options:
        raise SearchMiss("核心几何无可用朝向")
    return options


def _mouth(q, side, offset, output, item):
    core = q.core.rect
    xy = core.cell(side, core.span(side)[0] + offset)
    facing = side if output else OPPOSITE[side]
    return Body.at(
        q.frame,
        xy,
        "核口",
        f"核{side}{offset}",
        SIDES.index(facing),
        side=side,
        output=output,
        item=item,
        offset=offset,
    )


def _output_offset(q, side, item, slots):
    core = q.core.rect
    if _gap(q.frame, core, side) == 0 and q.rules.direct_mode != "none":
        for pin in q.pins:
            if pin.slot is None or pin.side != side or pin.io != "出":
                continue
            offset = pin.slot - core.span(side)[0]
            if pin.item == item and pin.rate == RATE and offset in slots:
                slots.remove(offset)
                return offset
    return slots.pop()


def _inputs(q):
    inward = {pin.side for pin in q.pins if pin.io == "进"}
    for side in SIDES:
        direct = q.rules.direct_mode == "both" and side in inward
        if side not in q.core.axis and (_gap(q.frame, q.core.rect, side) or direct):
            for offset in range(1, CORE_SIDE - 1):
                yield side, offset


def core_bodies(q: BlockContract, rng):
    """先入核心本体，再按供、需顺序返回核口。"""
    core = q.core
    feeds = rng.choice(_feeds(q))
    yield Body.at(q.frame, core.xy, "协议核心", "核心", axis=core.axis), 0
    slots = {s: rng.sample(CORE_OUTLET_OFFSETS, len(CORE_OUTLET_OFFSETS)) for s in core.axis}
    for side, item in feeds:
        offset = _output_offset(q, side, item, slots[side])
        yield _mouth(q, side, offset, True, item), RATE
    inputs = list(_inputs(q))
    rng.shuffle(inputs)
    for item, rate in core.inputs:
        if not inputs:
            raise SearchMiss("该朝向的核心存货口无可接格")
        yield _mouth(q, *inputs.pop(), False, item), rate
