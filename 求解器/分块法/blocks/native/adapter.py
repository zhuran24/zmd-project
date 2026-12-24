"""和独立布线引擎交换数据。它只看局部坐标和候选网络，不能替代原题验收。"""

from collections import Counter, defaultdict

from ..catalog import CORE_OUTLET_OFFSETS
from ..contract import (
    BlockContract,
    GridLayout,
    Unit,
    OPPOSITE,
    SIDES,
    direction_between,
    pole_body,
)
from ..lower.shared import assemble_layout


class BadCandidate(ValueError):
    """原生搜索返回了不能按本题解释的摆法。"""


def to_router(q: BlockContract) -> dict:
    """设备和保留地用全局格，边口与墙口从各自左端或上端起算。"""
    data = q.to_dict()
    data.pop("临时限制", None)  # 实际约束都已在外口、边界规则和供电中
    for p in data["过界带"]:
        first = q.frame.span(p["边"])[0]
        p["局段"] = [v - first for v in p["段"]]
        if p["格"] is not None:
            p["格"] -= first
    walls = []
    for w in q.walls:
        if q.quota is None and w.ore is None:
            data["空地"].append(list(w.rect(q.root)))
        else:
            walls.append(dict(边=w.side, 起=w.start - q.frame.span(w.side)[0], 数=1, 矿=w.ore))
    data["墙口"] = walls
    for pt in q.power.fixed:
        overlap = q.frame.intersect(pole_body(pt))
        if overlap:
            data["空地"].append(list(overlap))
    data["成品箱"] = [
        {"收货": [dict(货=b.item, 速=s, 数=n) for s, n in Counter(b.rates).items()]}
        for b in q.boxes
    ]
    if q.core:
        core = data["核心"]
        core["位置"] = core.pop("左上")
        core["出矿轴"] = core.pop("取货轴")
    return data


def _bodies(bodies):
    units = []
    opening = []
    for body in bodies:
        kind = body["kind"]
        if not body.get("active", True) or kind in ("边口", "禁放区"):
            continue
        name = body["name"]
        xy = (body["x"], body["y"])
        side = SIDES[body["d"]]
        if kind == "核口":
            if body["output"]:
                index = CORE_OUTLET_OFFSETS.index(body["offset"]) + 1
                opening.append(("指向", "核心", f'{body["side"]} {index}', body["item"]))
            continue
        if kind == "协议核心":
            unit = Unit((kind, body["axis"]), xy, "核心")
        elif kind == "供电桩":
            unit = Unit((kind,), xy, name)
        elif kind == "仓库取货口":
            if not body.get("item"):
                continue
            unit = Unit((kind, side), xy, name)
            opening.append(("指向", name, 1, body["item"]))
        elif "spec" in body:
            spec = body["spec"]
            unit = Unit(("制造", kind, side), xy, name, spec)
        else:
            unit = Unit((kind, OPPOSITE[side] if kind == "分流器" else side), xy, name)
        units.append(unit)
    return units, opening


def _route_contacts(q, bodies, paths):
    tracks = defaultdict(list)
    slots = {}
    for a, b, _, _, path in paths:
        if len(path) < 2 or not 0 <= a < len(bodies) or not 0 <= b < len(bodies):
            raise BadCandidate("线路缺少端点")
        points = [tuple(p) for p in path]
        for cur, nxt in zip(points, points[1:]):
            direction_between(cur, nxt)
        for prev, cell, nxt in zip(points, points[1:], points[2:]):
            tracks[cell].append((direction_between(cell, prev), direction_between(cell, nxt)))
        for idx, inside in ((a, points[1]), (b, points[-2])):
            u = bodies[idx]
            if not u.get("virtual"):
                continue
            if not 0 <= u["pin"] < len(q.pins):
                raise BadCandidate("原生边口索引越界")
            pin = q.pins[u["pin"]]
            if pin.id in slots:
                raise BadCandidate("同一边口被使用两次")
            slots[pin.id] = inside[1] if pin.side in ("左", "右") else inside[0]
    if set(slots) != {p.id for p in q.pins}:
        raise BadCandidate("没有兑现全部边口")
    return tracks, slots


def from_router(q: BlockContract, bodies, paths) -> GridLayout:
    try:
        units, opening = _bodies(bodies)
        tracks, slots = _route_contacts(q, bodies, paths)
        for cell, turns in sorted(tracks.items()):
            if len(turns) > 1 and any(OPPOSITE[a] != b for a, b in turns):
                raise BadCandidate("桥接器不能转弯")
            kind = ("传送带", *turns[0]) if len(turns) == 1 else ("桥接器", "右")
            units.append(Unit(kind, cell))
        poles = tuple(sorted((*q.power.fixed, *(u.xy for u in units if u.kind[0] == "供电桩"))))
        non_poles = [u for u in units if u.kind[0] != "供电桩"]
        result = assemble_layout(q, non_poles, poles, slots, opening, "cpp")
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise BadCandidate(f"无法解释原生摆法 {exc}") from exc
    if result is None:
        raise BadCandidate("边界接点缺少摆件")
    return result
