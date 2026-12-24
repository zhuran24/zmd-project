"""与区域内部怎样切无关的必要条件。只有严格判空才返回证据。

投影只用机身形状和数量、机身禁占格、每行和每列必须留下的空间。
投影里没有配方名和分割线，因此同一个证明可以安全复用于别的分配。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from itertools import accumulate, groupby
from time import monotonic

from ortools.sat.python import cp_model as cp

from .catalog import BOX_SIDE, CORE_OUTLET_OFFSETS, size
from .contract import BlockContract, Point, pole_body
from .catalog import RATE
from .flow import local_totals
from .contract import Pin


@dataclass(frozen=True)
class Axis:
    low: str
    high: str
    start: int
    length: int

    def span(self, pin: Pin):
        if pin.side == self.low:
            return 0, 0
        if pin.side == self.high:
            return self.length - 1, self.length - 1
        a, b = pin.window
        return a - self.start, b - self.start


def _direction(axis, pins, source, sink, reverse):
    # 先按物料算出必须从左向右通过量。翻转坐标即可求相反方向。
    amounts = [0] * axis.length
    for item, group in pins.items():
        # 对位置 k，前缀值 = 必在 k 左侧进入 - 可能在 k 左侧离开。
        # 反向从右端算：必在右侧离开 - 可能在右侧进入。
        left = [0] * axis.length
        right = [0] * axis.length
        for p in group:
            lo, hi = axis.span(p)
            if reverse:
                lo, hi = axis.length - 1 - hi, axis.length - 1 - lo
            if p.io == "进":
                left[hi] += p.rate
                right[hi] -= p.rate
            else:
                left[lo] -= p.rate
                right[lo] += p.rate
        prefix = list(accumulate(left))
        suffix = list(accumulate(reversed(right)))[::-1]
        for k in range(1, axis.length - 1):
            demand = max(0, prefix[k - 1] - sink[item], suffix[k + 1] - source[item])
            amounts[k] += demand
    return amounts[::-1] if reverse else amounts


def section_limits(q: BlockContract, axis: Axis) -> tuple[int, ...]:
    pins = defaultdict(list)
    for pin in q.pins:
        pins[pin.item].append(pin)
    source, sink = local_totals(q)
    forward = _direction(axis, pins, source, sink, False)
    backward = _direction(axis, pins, source, sink, True)
    # 桥允许双向，不能相加。一个方向每格每 tick 至多通过一件。
    return tuple((max(a, b) + RATE - 1) // RATE for a, b in zip(forward, backward))


@dataclass(frozen=True, slots=True)
class Demand:
    width: int
    height: int
    bodies: tuple[tuple[int, int], ...]
    blocked: frozenset[Point]
    rows: tuple[int, ...]
    columns: tuple[int, ...]

    @property
    def area(self):
        return sum(w * h for w, h in self.bodies)

    def covered_by(self, other: Demand) -> bool:
        """other 含有本题全部要求时，排不下本题也排不下 other。"""
        return (
            (self.width, self.height) == (other.width, other.height)
            and self.blocked <= other.blocked
            and Counter(self.bodies) <= Counter(other.bodies)
            and all(a <= b for a, b in zip(self.rows, other.rows, strict=True))
            and all(a <= b for a, b in zip(self.columns, other.columns, strict=True))
        )

    def matches(self, q: BlockContract) -> bool:
        return self.covered_by(projection(q))


def _fronts(q):
    """需要在本区落脚的取货口让出运输格。纯运输还可以占这些格。"""
    all_active = q.quota is not None and sum(n for _, n in q.quota) == len(q.walls)
    for wall in q.walls:
        if wall.ore or all_active:
            yield wall.front(q.root)
    if q.core and q.core.xy:
        c = q.core
        total = sum(s.count for s in c.outputs)
        for side in c.axis:
            fixed = sum(s.count for s in c.outputs if s.side == side)
            if total == 2 * len(CORE_OUTLET_OFFSETS) or fixed == len(CORE_OUTLET_OFFSETS):
                for d in CORE_OUTLET_OFFSETS:
                    yield c.rect.outside(side, c.rect.span(side)[0] + d)


def projection(q: BlockContract) -> Demand:
    f = q.frame
    fixtures = list(q.reserves)
    fixtures.extend(w.rect(q.root) for w in q.walls)
    fixtures.extend(pole_body(p) for p in q.power.fixed)
    if q.core and q.core.rect:
        fixtures.append(q.core.rect)
    occupied = {p for rect in fixtures for p in rect.cells() if f.contains(p)}
    blocked = occupied | {p for p in _fronts(q) if f.contains(p)}
    bodies = [(BOX_SIDE, BOX_SIDE)] * len(q.boxes)
    for name, n in q.specs:
        bodies.extend([size(name)] * n)

    def clearance(axis, index):
        count = Counter(p[index] - axis.start for p in occupied)
        return tuple(count[i] + need for i, need in enumerate(section_limits(q, axis)))

    return Demand(
        f.w,
        f.h,
        tuple(sorted(bodies)),
        frozenset((x - f.x, y - f.y) for x, y in blocked),
        clearance(Axis("上", "下", f.y, f.h), 1),
        clearance(Axis("左", "右", f.x, f.w), 0),
    )


def obvious(d: Demand) -> bool:
    if any(
        min(w, h) > min(d.width, d.height) or max(w, h) > max(d.width, d.height)
        for w, h in d.bodies
    ):
        return True
    if max(d.rows, default=0) > d.width or max(d.columns, default=0) > d.height:
        return True
    # 同一格可以同时属于横纵需求和必留格，只能取最大值。
    unavailable = max(len(d.blocked), sum(d.rows), sum(d.columns))
    return d.area + unavailable > d.width * d.height


def _packing_model(d: Demand):
    model = cp.CpModel()
    horizontal, vertical, widths, heights = [], [], [], []
    previous = {}
    for a, b in d.bodies:
        x = model.new_int_var(0, d.width - min(a, b), "x")
        y = model.new_int_var(0, d.height - min(a, b), "y")
        if a != b:
            rotate = model.new_bool_var("rotate")
            w, h = a + (b - a) * rotate, b + (a - b) * rotate
        else:
            w, h = a, b
        right = model.new_int_var(0, d.width, "right")
        bottom = model.new_int_var(0, d.height, "bottom")
        horizontal.append(model.new_interval_var(x, w, right, ""))
        vertical.append(model.new_interval_var(y, h, bottom, ""))
        widths.append(w)
        heights.append(h)
        order = x * d.height + y
        if (a, b) in previous:
            model.add(order > previous[a, b])
        previous[a, b] = order

    # 同行连续禁格合成一个区间，避免大空地逐格建模。
    fixed_x, fixed_y = [], []
    for row, cells in groupby(sorted((y, x) for x, y in d.blocked), key=lambda p: p[0]):
        columns = [x for _, x in cells]
        for _, run in groupby(enumerate(columns), key=lambda pair: pair[1] - pair[0]):
            points = [x for _, x in run]
            fixed_x.append(model.new_fixed_size_interval_var(points[0], len(points), ""))
            fixed_y.append(model.new_fixed_size_interval_var(row, 1, ""))
    model.add_no_overlap_2d(horizontal + fixed_x, vertical + fixed_y)

    def limit(intervals, sizes, clearance, capacity):
        reserved = [
            (model.new_fixed_size_interval_var(i, 1, ""), v) for i, v in enumerate(clearance) if v
        ]
        if reserved:
            model.add_cumulative(
                intervals + [x for x, _ in reserved], sizes + [v for _, v in reserved], capacity
            )

    limit(horizontal, heights, d.columns, d.height)
    limit(vertical, widths, d.rows, d.width)
    return model


def packing_status(d: Demand, budget_s: float) -> str:
    if obvious(d):
        return "INFEASIBLE"
    if not d.bodies:
        return "FEASIBLE"
    if budget_s <= 0:
        return "UNKNOWN"
    deadline = monotonic() + budget_s
    model = _packing_model(d)
    if monotonic() >= deadline:
        return "UNKNOWN"
    solver = cp.CpSolver()
    solver.parameters.max_time_in_seconds = max(0, deadline - monotonic())
    solver.parameters.num_search_workers = 1
    status = solver.solve(model)
    if status == cp.MODEL_INVALID:
        raise ValueError(solver.solution_info())
    if status in (cp.OPTIMAL, cp.FEASIBLE):
        return "FEASIBLE"
    return solver.status_name(status)


def prove_empty(d: Demand, budget_s: float) -> bool:
    return packing_status(d, budget_s) == "INFEASIBLE"


def inspect_block(q: BlockContract, budget_s: float) -> Demand | None:
    demand = projection(q)
    return demand if prove_empty(demand, budget_s) else None


def simplify(d: Demand, budget_s: float) -> Demand:
    """只保留重证过的放宽。用完预算时上一次证据仍有效。"""
    deadline = monotonic() + budget_s

    def attempt(smaller):
        nonlocal d
        if prove_empty(smaller, deadline - monotonic()):
            d = smaller
            return True
        return False

    attempt(replace(d, rows=(0,) * d.height, columns=(0,) * d.width))
    if d.blocked:
        attempt(replace(d, blocked=frozenset()))
    for shape in sorted(set(d.bodies)):
        while shape in d.bodies and monotonic() < deadline:
            fewer = list(d.bodies)
            fewer.remove(shape)
            if not attempt(replace(d, bodies=tuple(fewer))):
                break
    return d
