"""读取一个完整赋值。没有排序目标、消环、局部推理或可行性修补。"""

from ..contract import Count
from ..partition import Region, split
from .rates import all_exchanges


def variants(planner, value):
    facilities = planner.facilities
    parent = facilities.parent(
        planner.question, value, fixed_storage=planner.choices.product_sinks == "fixed"
    )
    planner.choices.check_selection(planner.question, parent)
    regions = []
    for i, f in enumerate(planner.frames):
        specs = tuple(Count(name, value(n)) for name, n in planner.machines[i].items() if value(n))
        boxes = tuple(b for b, counts in facilities.boxes for _ in range(value(counts[i])))
        quota = None
        if facilities.quotas is not None:
            quota = tuple(Count(k, value(n)) for k, n in facilities.quotas[i].items())
        regions.append(Region(f.read(value), specs, boxes, quota))
    receivers = tuple(next(i for i, flag in enumerate(row) if value(flag)) for row in planner.outer)
    bundles = tuple(
        flow.read(key, value) for key, flow in planner.transfers.items() if value(flow.count)
    )
    return (
        split(parent, tuple(regions), exchanges, receivers) for exchanges in all_exchanges(bundles)
    )
