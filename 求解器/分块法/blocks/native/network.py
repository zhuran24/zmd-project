"""按 adapter.to_router 的局部口位和全局设施坐标建网，稳定分配实体编号。"""

from collections import defaultdict
from random import Random

from ..catalog import RATE, SPECS, WALL_LENGTH, lanes
from ..contract import OPPOSITE, SIDES, Rect
from .core import core_bodies
from .flows import connect
from .state import Body, Network

NETWORK_VARIANTS = 2 * 3  # 两种半速接法与三种墙口余矿排列。


def _pin_span(pin):
    slot = pin["格"]
    return pin["局段"] if slot is None else (slot, slot)


def _wall_ores(data, frame, rng, variant):
    """有配额时优先给出矿边口匹配邻近墙槽，再放剩余矿和闲槽。"""
    walls = data["墙口"]
    if "墙口配额" not in data:
        return [wall["矿"] for wall in walls]
    quota = data["墙口配额"].copy()
    centers = [frame.cell(w["边"], w["起"] + WALL_LENGTH // 2) for w in walls]
    free = list(range(len(walls)))
    assignments = [None] * len(walls)
    anchors = [pin for pin in data["过界带"] if pin["向"] == "出" and quota.get(pin["货"], 0) > 0]
    if variant:
        rng.shuffle(anchors)
    for pin in anchors:
        ore = pin["货"]
        if not free or not quota[ore]:
            continue
        x, y = frame.cell(pin["边"], sum(_pin_span(pin)) // 2)
        nearest = min(
            free,
            key=lambda i: (
                abs(centers[i][0] - x) + abs(centers[i][1] - y),
                rng.random() if variant else i,
            ),
        )
        assignments[nearest] = ore
        quota[ore] -= 1
        free.remove(nearest)
    pool = [ore for ore in sorted(quota) for _ in range(quota[ore])]
    pool.extend([None] * (len(free) - len(pool)))
    if variant % 3 == 1:
        pool.reverse()
    elif variant % 3 == 2:
        rng.shuffle(pool)
    for i, ore in zip(free, pool):
        assignments[i] = ore
    return assignments


class _Builder:
    def __init__(self):
        self.bodies = []
        self.supply = defaultdict(list)
        self.demand = defaultdict(list)

    def add(self, body):
        index = len(self.bodies)
        self.bodies.append(body)
        return index

    def walls(self, walls, ores, frame):
        for i, (wall, ore) in enumerate(zip(walls, ores)):
            side = wall["边"]
            xy = frame.cell(side, wall["起"])
            if ore is None:
                size = [1, WALL_LENGTH] if side == "左" else [WALL_LENGTH, 1]
                self.add(Body("禁放区", f"闲墙{i}.0", *xy, attributes={"dimensions": size}))
            else:
                d = SIDES.index(OPPOSITE[side])
                src = self.add(Body("仓库取货口", f"墙{i}.0", *xy, d, {"item": ore}))
                self.supply[ore].append((src, RATE))

    def facilities(self, data, frame, rng):
        x, y = data["框"][:2]
        for i, (rx, ry, w, h) in enumerate(data["空地"]):
            attrs = dict(dimensions=[w, h], reserve_index=i)
            name = f"保留{i}" if i else "保留"
            self.add(Body("禁放区", name, rx - x, ry - y, attributes=attrs))
        if data.get("核心"):
            for body, rate in core_bodies(data, frame, rng):
                index = self.add(body)
                if body.kind == "核口":
                    pool = self.supply if body.attributes["output"] else self.demand
                    pool[body.attributes["item"]].append((index, rate))

    def pins(self, pins, frame):
        for i, pin in enumerate(pins):
            start, end = _pin_span(pin)
            side = pin["边"]
            incoming = pin["向"] == "进"
            facing = OPPOSITE[side] if incoming else side
            attrs = dict(
                pin=i,
                virtual=True,
                pinned=pin["格"] is not None,
                dimensions=[end - start + 1, 1],
                incoming=incoming,
            )
            xy = frame.cell(side, start)
            index = self.add(Body("边口", f"界{i}", *xy, SIDES.index(facing), attrs))
            pool = self.supply if incoming else self.demand
            pool[pin["货"]].append((index, pin["速"]))

    def machines(self, specs, boxes):
        for name, count in specs.items():
            kind = SPECS[name]["机型"]
            for j in range(count):
                index = self.add(Body(kind, f"{name}.{j+1}", attributes={"spec": name}))
                for key, pool in (("进货", self.demand), ("出货", self.supply)):
                    for item, rate in lanes(name, key):
                        pool[item].append((index, rate))
        for i, box in enumerate(boxes):
            index = self.add(Body("协议储存箱", f"箱{i}", attributes={"box": i}))
            for row in box["收货"]:
                self.demand[row["货"]].extend([(index, row["速"])] * row["数"])


def network(data, seed: int) -> Network:
    variant = seed % NETWORK_VARIANTS
    rng = Random(seed)
    frame = Rect(0, 0, *data["框"][2:])
    builder = _Builder()
    builder.walls(data["墙口"], _wall_ores(data, frame, rng, variant), frame)
    builder.facilities(data, frame, rng)
    builder.pins(data["过界带"], frame)
    fixed = len(builder.bodies)
    builder.machines(data["规格"], data["成品箱"])
    half_three = data["边界规则"]["half_leaf_three_way"]
    wires = connect(builder.bodies, builder.supply, builder.demand, half_three, rng, variant)
    return Network(builder.bodies, wires, fixed)
