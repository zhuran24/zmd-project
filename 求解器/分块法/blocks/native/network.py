"""从一份全局坐标的块合同建网。先放固定件和虚拟端口，再给可移动实体编号。"""

from collections import Counter, defaultdict
from dataclasses import replace
from random import Random

from ..catalog import RATE, SPECS, WALL_LENGTH, lanes
from ..contract import BlockContract, OPPOSITE, SIDES, Wall
from .core import core_bodies
from .flows import connect
from .state import Body, Network

NETWORK_VARIANTS = 2 * 3  # 两种半速接法与三种墙口余矿排列。


def _wall_ores(q: BlockContract, rng, variant):
    """优先给出矿边口匹配邻近墙槽，再放剩余矿和闲槽。"""
    quota = dict(q.quota)
    centers = [q.frame.cell(w.side, w.start + WALL_LENGTH // 2) for w in q.walls]
    free = list(range(len(q.walls)))
    assignments = [None] * len(q.walls)
    anchors = [pin for pin in q.pins if pin.io == "出" and quota.get(pin.item, 0) > 0]
    if variant:
        rng.shuffle(anchors)
    for pin in anchors:
        if not free or not quota[pin.item]:
            continue
        x, y = q.frame.cell(pin.side, sum(pin.window) // 2)
        nearest = min(
            free,
            key=lambda i: (
                abs(centers[i][0] - x) + abs(centers[i][1] - y),
                rng.random() if variant else i,
            ),
        )
        assignments[nearest] = pin.item
        quota[pin.item] -= 1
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


def _sites(q, rng, variant):
    """已知闲槽排在预留地后。配额选矿时全部墙槽按原序编号，保持种子可重放。"""
    if q.quota is None:
        yield from (wall for wall in q.walls if wall.ore is not None)
        yield from q.reserves
        yield from (wall for wall in q.walls if wall.ore is None)
    else:
        for wall, ore in zip(q.walls, _wall_ores(q, rng, variant)):
            yield replace(wall, ore=ore)
        yield from q.reserves


class _Builder:
    def __init__(self):
        self.bodies = []
        self.supply = defaultdict(list)
        self.demand = defaultdict(list)

    def add(self, body):
        index = len(self.bodies)
        self.bodies.append(body)
        return index

    def facilities(self, q, rng, variant):
        for i, site in enumerate(_sites(q, rng, variant)):
            rect = site.rect(q.root) if isinstance(site, Wall) else site
            xy = (rect.x, rect.y)
            if isinstance(site, Wall) and site.ore is not None:
                d = SIDES.index(OPPOSITE[site.side])
                src = self.add(Body.at(q.frame, xy, "仓库取货口", f"墙{i}.0", d, item=site.ore))
                self.supply[site.ore].append((src, RATE))
            else:
                self.add(Body.at(q.frame, xy, "禁放区", f"保留{i}", dimensions=(rect.w, rect.h)))
        if q.core:
            for body, rate in core_bodies(q, rng):
                index = self.add(body)
                if body.kind == "核口":
                    pool = self.supply if body.attributes["output"] else self.demand
                    pool[body.attributes["item"]].append((index, rate))

    def pins(self, q):
        for i, pin in enumerate(q.pins):
            start, end = pin.window
            incoming = pin.io == "进"
            facing = OPPOSITE[pin.side] if incoming else pin.side
            body = Body.at(
                q.frame,
                q.frame.cell(pin.side, start),
                "边口",
                f"界{i}",
                SIDES.index(facing),
                pin=i,
                virtual=True,
                dimensions=(end - start + 1, 1),
                incoming=incoming,
            )
            pool = self.supply if incoming else self.demand
            pool[pin.item].append((self.add(body), pin.rate))

    def machines(self, q):
        for name, count in q.specs:
            kind = SPECS[name]["机型"]
            for j in range(count):
                index = self.add(Body(kind, f"{name}.{j+1}", attributes={"spec": name}))
                for key, pool in (("进货", self.demand), ("出货", self.supply)):
                    for item, rate in lanes(name, key):
                        pool[item].append((index, rate))
        for i, box in enumerate(q.boxes):
            index = self.add(Body("协议储存箱", f"箱{i}"))
            # 按速率首次出现的次序分组，保留打乱需求前的带序。
            self.demand[box.item].extend((index, rate) for rate in Counter(box.rates).elements())


def network(q: BlockContract, seed: int) -> Network:
    variant = seed % NETWORK_VARIANTS
    rng = Random(seed)
    builder = _Builder()
    builder.facilities(q, rng, variant)
    builder.pins(q)
    fixed = len(builder.bodies)
    builder.machines(q)
    wires = connect(
        builder.bodies, builder.supply, builder.demand, q.rules.half_leaf_three_way, rng, variant
    )
    return Network(builder.bodies, wires, fixed)
