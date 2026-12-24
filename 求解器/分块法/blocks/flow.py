"""按物料核算供给和需求，区分区内产耗与过界流。"""

from collections import Counter

from .catalog import RATE, SPECS
from .contract import BlockContract


def local_totals(q: BlockContract) -> tuple[Counter, Counter]:
    source, sink = Counter(), Counter()
    for name, n in q.specs:
        for side, totals in (("进货", sink), ("出货", source)):
            for item, rate, _ in SPECS[name][side]:
                totals[item] += n * rate
    for box in q.boxes:
        sink[box.item] += sum(box.rates)
    if q.core:
        for out in q.core.outputs:
            source[out.ore] += RATE * out.count
        for line in q.core.inputs:
            sink[line.item] += line.rate
    if q.quota is not None:
        for ore, n in q.quota:
            source[ore] += RATE * n
    else:
        for wall in q.walls:
            if wall.ore:
                source[wall.ore] += RATE
    return source, sink


def balance(q: BlockContract) -> Counter:
    """供货为正、耗货为负。固定墙口和未指定口位的矿种份额只计一遍。"""
    source, sink = local_totals(q)
    for pin in q.pins:
        totals = source if pin.io == "进" else sink
        totals[pin.item] += pin.rate
    source.subtract(sink)
    return Counter({k: n for k, n in source.items() if n})
