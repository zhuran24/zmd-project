"""为一次直摆连接有速率的端口。这是构造顺序，不向证明模型提供下界。"""

from collections import defaultdict

from ..catalog import RATE
from .state import Body, Wire


def _dual_ports(bodies, half_three, rng, variant):
    candidates = [
        i
        for i, body in enumerate(bodies)
        if "半圈种植" in body.spec or (half_three and body.spec == "砂叶半载粉碎")
    ]
    return {
        i for n, i in enumerate(candidates) if (variant if n == 0 else rng.randrange(2)) % 2 == 0
    }


def _match_rates(bodies, item, sources, sinks, rng, wires):
    """优先将整圈生产接给满速需求，留下半圈设备尝试双口。"""
    rng.shuffle(sources)
    rng.shuffle(sinks)
    sources.sort(key=lambda lane: "半圈种植" in bodies[lane[0]].spec)
    remaining = []
    for src, rate in sources:
        match = next((j for j, (_, r) in enumerate(sinks) if r == rate), None)
        if match is None:
            remaining.append((src, rate))
        else:
            wires.append(Wire(src, sinks.pop(match)[0], item, rate))
    return remaining


def _fragments(item, sources, sinks):
    """按每条原始带的序号分组。同一机身上的两个口也各自保留。"""
    parts = []
    groups = (defaultdict(list), defaultdict(list))
    sink_index = 0
    wanted = sinks[0][1]
    for source_index, (src, left) in enumerate(sources):
        while left:
            rate = min(left, wanted)
            groups[0][source_index].append(len(parts))
            groups[1][sink_index].append(len(parts))
            parts.append(Wire(src, sinks[sink_index][0], item, rate))
            left -= rate
            wanted -= rate
            if not wanted:
                sink_index += 1
                if sink_index < len(sinks):
                    wanted = sinks[sink_index][1]
    return parts, groups


def _branch(bodies, wires, parts, ids, root, split):
    """三叉口超过三条时接前两条，第三口留给下一级。"""
    kind = "分流器" if split else "汇流器"
    item = parts[ids[0]].item
    while ids:
        mid = len(bodies)
        bodies.append(Body(kind, f"{kind}.{mid}", attributes={"item": item}))
        ends = (root, mid) if split else (mid, root)
        wires.append(Wire(*ends, item, sum(parts[i].rate for i in ids)))
        take = 2 if len(ids) > 3 else len(ids)
        for i in ids[:take]:
            parts[i] = parts[i]._replace(src=mid) if split else parts[i]._replace(dst=mid)
        ids, root = ids[take:], mid


def _junctions(bodies, wires, item, sources, sinks, dual):
    parts, groups = _fragments(item, sources, sinks)
    for end, lanes in enumerate((sources, sinks)):
        for lane, ids in groups[end].items():
            if len(ids) < 2:
                continue
            root = lanes[lane][0]
            if end == 0 and root in dual and [parts[i].rate for i in ids] == [RATE // 2] * 2:
                continue
            _branch(bodies, wires, parts, ids, root, split=(end == 0))
    wires.extend(parts)


def connect(bodies, supply, demand, half_three, rng, variant):
    """给已核平的供需建网，必要时在实体表尾部追加分汇器。"""
    dual = _dual_ports(bodies, half_three, rng, variant)
    wires = []
    for item in sorted(supply.keys() | demand.keys()):
        sinks = list(demand[item])
        rest = _match_rates(bodies, item, list(supply[item]), sinks, rng, wires)
        if rest:
            _junctions(bodies, wires, item, rest, sinks, dual)
    return wires
