"""一次选择设施的位置与归属。跨缝空地只选一次，再按交集分配占地。"""

from dataclasses import dataclass, replace
from typing import Literal
from ..contract import BlockContract
from collections import Counter, defaultdict
from ortools.sat.python import cp_model as cp

from ..catalog import CORE_SIDE, CORE_OUTPUTS_MAX, ORES, RATE, WALL_LENGTH
from ..cases import wall_layouts, wall_order
from ..contract import Core, CoreOutput, Count, Lane, Rect, pole_body
from .geometry import Frame, intersection_area, Model, tile
from ..catalog import size
from .storage import place_storage


def _owner(m, frames, rect, name):
    owners = m.owner(len(frames), name)
    for f, flag in zip(frames, owners):
        f.contain(m.cp, *rect, flag)
    return owners


def _position(m, f, w, h, name):
    if w > f.w or h > f.h:
        m.cp.add(False)
        return f.x, f.y
    return (m.choose(f.x, f.right - w, f"{name}.x"), m.choose(f.y, f.bottom - h, f"{name}.y"))


def _wall_rects(m, q, gap):
    if gap is None:
        for wall in q.walls:
            yield wall.rect(q.root)
        return
    # 和 wall_layouts() 同一编号。缺口之后的口向前移一格。
    for j, (side, base) in enumerate(wall_order()):
        start = base + m.le(gap, j)
        if side == "左":
            yield 0, start, 1, WALL_LENGTH
        else:
            yield start, q.root[1] - 1, WALL_LENGTH, 1


def _nonoverlap(model, rects):
    xs, ys = [], []
    for x, y, w, h in rects:
        xs.append(model.new_fixed_size_interval_var(x, w, ""))
        ys.append(model.new_fixed_size_interval_var(y, h, ""))
    model.add_no_overlap_2d(xs, ys)


def _ore_allocation(m, q, owners, amounts, choices):
    """有矿种配额时只分配每区的数量。各口具体出哪种矿由下层选。"""
    if q.quota is None:
        for wall, flags in zip(q.walls, owners, strict=True):
            if wall.ore:
                for credits, flag in zip(amounts, flags):
                    credits[wall.ore] += RATE * flag
        return None, None

    totals = dict(q.quota)
    core_sources = None
    if choices.ore_split:
        # 全厂每种矿的供给量不变。核心分走多少，墙口就少供多少。
        for row in q.core.outputs:
            totals[row.ore] += row.count
        source = m.choose(0, CORE_OUTPUTS_MAX, "core/source")
        core_sources = {"源矿": source, "蓝铁矿": CORE_OUTPUTS_MAX - source}
        totals = {ore: n - core_sources[ore] for ore, n in totals.items()}
    quotas = []
    for i, credits in enumerate(amounts):
        here = {ore: m.choose(0, len(q.walls), f"wall/{i}/{ore}") for ore in ORES}
        m.cp.add(sum(here.values()) <= sum(v[i] for v in owners))
        quotas.append(here)
        for ore, n in here.items():
            credits[ore] += RATE * n
    for ore, n in totals.items():
        m.cp.add(sum(v[ore] for v in quotas) == n)
    return quotas, core_sources


def _core(m, q, frames, areas, amounts, choices, core_sources):
    c = q.core
    if not c:
        return (), None, None
    xy = c.xy
    if xy is None or choices.move_core:
        xy = _position(m, q.frame, CORE_SIDE, CORE_SIDE, "core")
    owner = _owner(m, frames, (*xy, CORE_SIDE, CORE_SIDE), "core")
    vertical = m.choose(0, 1, "core/vertical") if choices.turn_core else int(c.axis == "上下")
    outputs = Counter()
    for source in c.outputs:
        outputs[source.ore] += source.count
    for i, flag in enumerate(owner):
        areas[i] += CORE_SIDE**2 * flag
        for ore, n in (core_sources if core_sources is not None else outputs).items():
            amounts[i][ore] += RATE * m.when(flag, n, CORE_OUTPUTS_MAX)
    # 六口全开时，每个出矿面都要留一格给运输件。面朝兄弟块也可以。
    if sum(outputs.values()) == CORE_OUTPUTS_MAX:
        x, y = xy
        m.cp.add(x >= 1 - vertical)
        m.cp.add(y >= vertical)
        m.cp.add(x + CORE_SIDE <= q.root[0] - (1 - vertical))
        m.cp.add(y + CORE_SIDE <= q.root[1] - vertical)
    # 已指定在某一面出矿，且不许直顶边界，该面和父框间必须留至少一列或一行。
    if q.rules.direct_mode == "none":
        x, y = xy
        interior = {
            "左": x > q.frame.x,
            "右": x + CORE_SIDE < q.frame.right,
            "上": y > q.frame.y,
            "下": y + CORE_SIDE < q.frame.bottom,
        }
        for source in c.outputs:
            if source.side:
                m.cp.add(interior[source.side])
    return owner, xy, vertical


@dataclass(frozen=True)
class Facilities:
    gap: object
    wall_owners: tuple
    quotas: list | None
    core_sources: dict | None
    core_xy: tuple | None
    vertical: object
    core_owner: tuple
    reserves: tuple
    boxes: list
    sinks: list

    def parent(self, q, value, *, fixed_storage):
        walls, quota, core = q.walls, q.quota, q.core
        if self.gap is not None:
            walls = wall_layouts()[value(self.gap)]
        if self.quotas is not None:
            quota = tuple(Count(ore, sum(value(row[ore]) for row in self.quotas)) for ore in ORES)
        if core:
            outputs = core.outputs
            if self.core_sources is not None:
                outputs = tuple(
                    CoreOutput(None, k, value(n)) for k, n in self.core_sources.items() if value(n)
                )
            inputs = (
                core.inputs
                if fixed_storage
                else tuple(Lane(it, r) for (it, r), n in self.sinks for _ in range(value(n)))
            )
            core = Core(
                tuple(map(value, self.core_xy)),
                "上下" if value(self.vertical) else "左右",
                outputs,
                inputs,
            )
        reserves = tuple(Rect(*map(value, r)) for r in self.reserves)
        boxes = tuple(b for b, owners in self.boxes for n in owners for _ in range(value(n)))
        return replace(
            q, core=core, walls=walls, quota=quota, reserves=reserves, boxes=boxes, target=None
        )


def _check_fixtures(m, q, solids, walls, reserves, owners, quotas):
    """保留地之间允许重叠。闲槽不能摆设备，可以留空。"""
    _nonoverlap(m.cp, [*solids, *walls])
    mandatory = [r for w, r in zip(q.walls, walls) if not q.may_be_idle(w)]
    for reserve in reserves:
        _nonoverlap(m.cp, [*solids, *mandatory, reserve])
    if not reserves or quotas is None or not any(q.may_be_idle(w) for w in q.walls):
        return
    # 被留空覆盖的候选槽不能计入可用取货口。
    available = [0] * len(quotas)
    for slot, flags in zip(walls, owners, strict=True):
        x, y, w, h = slot
        frame = Frame(x, y, w, h, x + w, y + h, w * h)
        overlap = sum(intersection_area(m.cp, frame, r, q.frame) for r in reserves)
        clear = m.le(overlap, 0)
        for i, owns in enumerate(flags):
            available[i] += m.when(owns, clear, 1)
    for n, quota in zip(available, quotas, strict=True):
        m.cp.add(sum(quota.values()) <= n)


def _space(m, q, frames, walls, owners, quotas, reserves, poles, areas):
    """机身禁占面积下界。多份留空可能相交，只取最强的单项，不重复扣格。"""
    for i, f in enumerate(frames):
        slots = sum(v[i] for v in owners)
        if quotas is not None:
            active = sum(quotas[i].values())
        else:
            active = sum(v[i] for wall, v in zip(q.walls, owners) if wall.ore)
        for r in poles:
            areas[i] += intersection_area(m.cp, f, r, q.frame)
        excluded = m.cp.new_int_var(0, q.frame.area, "")
        bounds = [WALL_LENGTH * slots]
        bounds.extend(
            WALL_LENGTH * active + intersection_area(m.cp, f, r, q.frame) for r in reserves
        )
        m.cp.add_max_equality(excluded, bounds)
        areas[i] += excluded


def place(m, q, frames, areas, amounts, choices):
    gap = m.choose(0, len(wall_layouts()) - 1, "wall/gap") if choices.wall_gap else None
    walls = tuple(_wall_rects(m, q, gap))
    owners = tuple(_owner(m, frames, w, f"wall/{j}") for j, w in enumerate(walls))
    quotas, sources = _ore_allocation(m, q, owners, amounts, choices)
    core_owner, xy, vertical = _core(m, q, frames, areas, amounts, choices, sources)
    boxes, sinks = place_storage(m, q, choices, areas, amounts, core_owner)

    reserves = list(q.reserves)
    if choices.move_reserve:
        reserves = []
        target = q.reserves[0].w, q.reserves[0].h
    else:
        target = q.target
    if target:
        reserves.append((*_position(m, q.frame, *target, "reserve"), *target))
    poles = [pole_body(p) for p in q.power.fixed]
    obstacles = list(poles)
    if xy is not None:
        obstacles.append((*xy, CORE_SIDE, CORE_SIDE))
    _check_fixtures(m, q, obstacles, walls, reserves, owners, quotas)
    _space(m, q, frames, walls, owners, quotas, reserves, poles, areas)
    return Facilities(
        gap, owners, quotas, sources, xy, vertical, tuple(core_owner), tuple(reserves), boxes, sinks
    )


@dataclass(frozen=True, slots=True)
class Position:
    status: Literal["CHOSEN", "UNKNOWN", "EXHAUSTED"]
    question: BlockContract | None = None


class PositionSearch:
    """直摆只做一份模型。核心的具体坐标被证否后，继续保留其他取值。

    不需要选择核心时，直接把空地的尺寸交给逐格层，允许联合选择最佳位置。
    """

    def __init__(self, q, choices):
        if choices.move_reserve:
            r = q.reserves[0]
            q = replace(q, reserves=(), target=(r.w, r.h))
            choices = replace(choices, move_reserve=False)
        self.q = q
        self.choices = choices
        self.model = None
        if q.core is None or (
            q.core.xy is not None and not (choices.move_core or choices.turn_core)
        ):
            return
        self.model = m = Model()
        frames = tile(m, q.frame, 1)
        areas = [sum(n * size(name)[0] * size(name)[1] for name, n in q.specs)]
        self.sites = place(m, q, frames, areas, [defaultdict(int)], choices)
        m.cp.add(areas[0] <= q.frame.area)

    def choose(self, budget_s, seed):
        if budget_s <= 0:
            return Position("UNKNOWN")
        if self.model is None:
            return Position("CHOSEN", self.q)
        solver = cp.CpSolver()
        solver.parameters.max_time_in_seconds = max(0, budget_s)
        solver.parameters.num_search_workers = 1
        solver.parameters.random_seed = seed
        status = solver.solve(self.model.cp)
        if status == cp.MODEL_INVALID:
            raise ValueError(solver.solution_info())
        if status == cp.INFEASIBLE:
            return Position("EXHAUSTED")
        if status == cp.UNKNOWN:
            return Position("UNKNOWN")
        self._last = [solver.value(v) for v in self.model.decisions]
        chosen = self.sites.parent(
            self.q, solver.value, fixed_storage=self.choices.product_sinks == "fixed"
        )
        return Position("CHOSEN", chosen)

    def reject_current(self):
        """只在原题对应的具体摆位已有否决时排除，未定不会调用。"""
        if self.model is None:
            return False
        self.model.cp.add_forbidden_assignments(self.model.decisions, [self._last])
        return True
