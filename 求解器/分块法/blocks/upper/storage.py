"""成品去向只依赖总供货、取值范围和端口数，不能把三条源带当成唯一拆分。"""

from collections import Counter

from ..catalog import BOX_SIDE, CORE_INPUTS_MAX, PRODUCTS, RATE
from ..contract import Box, Lane
from .rates import distributions


def _volume(q):
    totals = Counter()
    for lane in q.core.inputs:
        totals[lane.item] += lane.rate
    for box in q.boxes:
        totals[box.item] += sum(box.rates)
    return totals


def _box_rates(total, limit):
    """一个专箱收 1 至 3 条带。只把同一箱内的速率排列视作同一种。"""
    for n in range(1, BOX_SIDE + 1):
        for amount in range(n, total + 1):
            yield from distributions(n, amount, limit)


def _choose_receivers(m, q, mode, count):
    sinks = []
    boxes = []
    for item, volume in sorted(_volume(q).items()):
        if item not in PRODUCTS:
            raise ValueError("整厂的自由收口只处理两种成品")
        terms = []
        if mode != "boxes":
            for speed in range(1, min(RATE, volume) + 1):
                ports = m.choose(0, min(CORE_INPUTS_MAX, volume // speed), f"core/{item}/{speed}")
                terms.append(speed * ports)
                sinks.append((Lane(item, speed), ports))
        if mode != "core":
            for rates in _box_rates(volume, RATE):
                owners = [
                    m.choose(0, volume // sum(rates), f"box/{item}/{rates}/{i}")
                    for i in range(count)
                ]
                boxes.append((Box(item, rates), owners))
                terms.append(sum(rates) * sum(owners))
        m.cp.add(sum(terms) == volume)
    return boxes, sinks


def place_storage(m, q, choices, areas, amounts, core_owner):
    """在上层只分配接收端。是否能接出这些速率由下层独立核实。"""
    if choices.product_sinks == "fixed":
        boxes = [(b, m.owner(len(areas), f"box{j}")) for j, b in enumerate(q.boxes)]
        sinks = list(Counter(q.core.inputs).items()) if q.core else []
    else:
        boxes, sinks = _choose_receivers(m, q, choices.product_sinks, len(areas))
    if sinks:
        m.cp.add(sum(n for _, n in sinks) <= CORE_INPUTS_MAX)
        for i, owned in enumerate(core_owner):
            for (item, speed), n in sinks:
                amounts[i][item] -= speed * m.when(owned, n, CORE_INPUTS_MAX)
    for box, owners in boxes:
        for i, n in enumerate(owners):
            areas[i] += BOX_SIDE**2 * n
            amounts[i][box.item] -= sum(box.rates) * n
    return boxes, sinks
