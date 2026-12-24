"""每区分别核算机身、产耗、外口、过缝。守恒式仅约束数量，不决定具体线路。"""

from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations

from ortools.sat.python import cp_model as cp

from ..catalog import ORES, PRODUCTS, RATE, machine_balance, size, lanes
from ..contract import Lane
from .geometry import constrain_edge
from .rates import Bundle, Route, Total


@dataclass
class Transfer:
    count: cp.IntVar
    amount: cp.IntVar
    rates: dict[int, cp.IntVar]
    fixed: tuple[int, ...] | None = None

    def read(self, route, value):
        total = Total(value(self.count), value(self.amount))
        speeds = self.fixed
        if self.rates:
            speeds = tuple(r for r, v in self.rates.items() for _ in range(value(v)))
        return Bundle(route, total, speeds)


def _model_route(m, route, span, rates, encoding):
    name = f"{route.src}/{route.dst}/{route.item}"
    n = m.choose(0, span, f"count/{name}")
    amount = m.choose(0, RATE * span, f"amount/{name}")
    if encoding == "totals" and len(rates) == RATE:
        m.cp.add(n <= amount)
        m.cp.add(amount <= RATE * n)
        return Transfer(n, amount, {})
    explicit = {r: m.choose(0, span, f"speed/{name}/{r}") for r in rates}
    m.cp.add(n == sum(explicit.values()))
    m.cp.add(amount == sum(r * v for r, v in explicit.items()))
    return Transfer(n, amount, explicit)


def assign_machines(m, q, frames, cap):
    areas = [0 for _ in frames]
    amounts = [defaultdict(int) for _ in frames]
    assignments = [{} for _ in frames]
    for name, n in q.specs:
        w, h = size(name)
        per_unit = machine_balance(((name, 1),))
        for i, f in enumerate(frames):
            count = m.choose(0, n, f"machine/{i}/{name}")
            assignments[i][name] = count
            # 只在确有这种机身时才要求能放入至少一台。长方形允许旋转。
            used = m.le(1, count)
            m.cp.add(f.w >= min(w, h)).only_enforce_if(used)
            m.cp.add(f.h >= min(w, h)).only_enforce_if(used)
            if w != h:
                m.cp.add_bool_or([~used, m.le(max(w, h), f.w), m.le(max(w, h), f.h)])
            areas[i] += w * h * count
            for item, rate in per_unit.items():
                amounts[i][item] += rate * count
        m.cp.add(sum(row[name] for row in assignments) == n)
    if cap is not None:
        for row in assignments:
            m.cp.add(sum(row.values()) <= cap)
    return assignments, areas, amounts


def interface_lanes(q, all_rates):
    """研究约定的外口速率目录。只决定过缝可报的标签，不限制块内的中间速率。"""
    items = set()
    for name, _ in q.specs:
        for side in ("进货", "出货"):
            items.update(it for it, _ in lanes(name, side))
    if q.quota is not None:
        items.update(ore for ore in ORES if dict(q.quota).get(ore) or q.core)
    items.update(w.ore for w in q.walls if w.ore)
    if q.core:
        items.update(src.ore for src in q.core.outputs)
        items.update(p.item for p in q.core.inputs)
    items.update(b.item for b in q.boxes)
    items.update(p.item for p in q.pins)
    labels = {Lane(p.item, p.rate) for p in q.pins}
    for item in items:
        # 慢速成品允许分汇后的任何整数速率。全速、半速是当前非成品表示。
        speeds = range(1, RATE + 1) if all_rates or item in PRODUCTS else (RATE // 2, RATE)
        labels.update(Lane(item, r) for r in speeds)
    return tuple(sorted(labels))


def connect(m, q, frames, amounts, choices):
    outer = []
    for p in q.pins:
        owners = m.owner(len(frames), f"outer/{p.id}")
        outer.append(owners)
        for i, f in enumerate(frames):
            f.touch(m.cp, q.frame, p, owners[i])
            amounts[i][p.item] += (p.rate if p.io == "进" else -p.rate) * owners[i]

    lanes_by_item = defaultdict(list)
    for lane in interface_lanes(q, choices.all_rates):
        lanes_by_item[lane.item].append(lane.rate)
    transfers = {}
    crossings = []
    side_max = max(q.frame.w, q.frame.h)
    for i, j in combinations(range(len(frames)), 2):
        totals = []
        for a, b in ((i, j), (j, i)):
            counts = []
            for item, rates in lanes_by_item.items():
                key = Route(a, b, item)
                flow = _model_route(m, key, side_max, rates, choices.encoding)
                transfers[key] = flow
                amounts[a][item] -= flow.amount
                amounts[b][item] += flow.amount
                counts.append(flow.count)
            total = m.cp.new_int_var(0, side_max, f"crossings/{a}/{b}")
            m.cp.add(total == sum(counts))
            totals.append(total)
        constrain_edge(m, frames[i], frames[j], totals, q.rules.allow_boundary_bridge)
        crossings.extend(totals)

    for row in amounts:
        for amount in row.values():
            m.cp.add(amount == 0)
    return tuple(outer), transfers, tuple(crossings)
