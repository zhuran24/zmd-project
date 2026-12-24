"""精确摆图与割库共用的接线选择。只依赖物料、带速和题面许可。"""

from collections import Counter, defaultdict, deque
from functools import lru_cache
from itertools import combinations


class UnbalancedFlow(ValueError):
    """某种物料的总进出不匹配，不能靠分流和汇流补齐。"""


def _lane_moves(lanes):
    """一步对应一个 1 进 2/3 出或 2/3 进 1 出的运输件。"""
    for k in (2, 3):
        for group in set(combinations(lanes, k)):
            rest = list(lanes)
            for rate in group:
                rest.remove(rate)
            combined = sum(group)
            yield tuple(sorted(rest + [combined])), (group, (combined,))
    for total in set(lanes):
        rest = list(lanes)
        rest.remove(total)
        for a in range(1, total // 2 + 1):
            group = (a, total - a)
            yield tuple(sorted(rest + list(group))), ((total,), group)
            for b in range(a, (total - a) // 2 + 1):
                group = (a, b, total - a - b)
                yield tuple(sorted(rest + list(group))), ((total,), group)


@lru_cache(maxsize=512)
def minimum_junction_plan(supply, demand):
    """总速不超过一条满带时，在整数分拆图上找分汇数最少的接法。

    跳过同速直连后仍有多种分组。只在速率总和不超过 20 时展开
    （最多 627 个状态），不让大题的流量变成指数枚举。
    """
    if sum(supply) > 20 or sum(supply) != sum(demand):
        return None
    queue = deque([supply])
    plans = {supply: ()}
    while queue:
        current = queue.popleft()
        if current == demand:
            return plans[current]
        for nxt, move in _lane_moves(current):
            if nxt not in plans:
                plans[nxt] = (*plans[current], move)
                queue.append(nxt)
    return None


def _connect_rates(supply, demand):
    """顺次匹配剩余流量，给出每个输入和输出实际连接的各支路速率。"""
    outgoing = [[] for _ in supply]
    incoming = [[] for _ in demand]
    sink = 0
    missing = demand[0]
    for branches, available in zip(outgoing, supply):
        while available:
            flow = min(available, missing)
            branches.append(flow)
            incoming[sink].append(flow)
            available -= flow
            missing -= flow
            if not missing:
                sink += 1
                if sink < len(demand):
                    missing = demand[sink]
    return outgoing, incoming


def _synthesize_junctions(balance):
    by_item = defaultdict(list)
    for (item, rate), count in balance.items():
        if count:
            by_item[item].append((rate, count))
    number = 0
    for item, entries in sorted(by_item.items()):
        difference = sum(rate * count for rate, count in entries)
        if difference:
            raise UnbalancedFlow(f"物料收支不守恒 {item}: {difference}")
        rates = sorted(entries, reverse=True)
        supply = [r for r, n in rates for _ in range(n)]
        demand = [r for r, n in rates for _ in range(-n)]
        if min(len(supply), len(demand)) > 1:
            plan = minimum_junction_plan(tuple(sorted(supply)), tuple(sorted(demand)))
            if plan is not None:
                for ins, outs in plan:
                    kind = "分流器" if len(ins) == 1 else "汇流器"
                    yield (f"{kind[:-1]}{number}", 1,
                           [(item, r) for r in ins], [(item, r) for r in outs],
                           dict(kind=kind, item=item))
                    number += 1
                continue
        outgoing, incoming = _connect_rates(supply, demand)
        for kind, groups in (("分流器", outgoing), ("汇流器", incoming)):
            for lanes in groups:
                # 每件至多接三股。超过三股时前两股直连，其余交给下一级。
                while len(lanes) > 1:
                    trunk = [(item, sum(lanes))]
                    split_rates = lanes if len(lanes) <= 3 else [*lanes[:2], sum(lanes[2:])]
                    branches = [(item, rate) for rate in split_rates]
                    ins, outs = (trunk, branches) if kind == "分流器" else (branches, trunk)
                    yield f"{kind[:-1]}{number}", 1, ins, outs, dict(kind=kind, item=item)
                    number += 1
                    lanes = lanes[2:]


def _product_choices(junction, enabled):
    """给定必须合并的成品带，返回互斥的接法。空集表示题面不允许此次合流。"""
    if not enabled:
        return ()
    name, _, ins, outs, fields = junction
    choices = [[(name, ins, outs, fields)]]
    if len(ins) == 3:
        for last in sorted(set(ins)):
            first = list(ins)
            first.remove(last)
            mid = (fields["item"], sum(rate for _, rate in first))
            choices.append(
                [(name + "甲", first, [mid], fields), (name + "乙", [mid, last], outs, fields)]
            )
    return tuple(choices)


def role_groups(
    units, external, products, *, half_three, allow_product_merge, allow_junctions=True,
    free_items=(),
):
    """从机器与外部收支生成固定角色、设备多口选择和汇流拓扑选择。

    units 含机器和成品箱。external 只计墙口、核心和跨块带，正号表示供给。
    每个选择内的全部角色一起生效。
    """
    balance = Counter(external)
    for _, count, ins, outs, _ in units:
        for tag in outs:
            balance[tag] += count
        for tag in ins:
            balance[tag] -= count
    for row in units:
        key, count, ins, outs, fields = row
        if "半圈种植" in key:
            item = outs[0][0]
            suffix, lanes = "双口", 2
        elif half_three and key == "砂叶半载粉碎":
            item = "砂叶粉末"
            suffix, lanes = "三口", 3
        else:
            yield "fixed", row
            continue
        if item in free_items:
            yield "unit_options", (
                count,
                [(key, ins, outs, fields),
                 (key + suffix, ins, [(item, 10)] * lanes, fields)],
            )
            continue
        k = min(count, max(0, balance[item, 20]))
        if not k:
            yield "fixed", row
            continue
        balance[item, 20] -= k
        balance[item, 10] += 2 * k
        yield "flex_split", (
            (key, ins, outs, fields),
            (key + suffix, ins, [(item, 10)] * lanes, fields),
            ("选分流_" + key, [(item, 20)], [(item, 10)] * 2, dict(kind="分流器", item=item)),
            count,
            k,
        )
    if not allow_junctions and any(balance.values()):
        raise ValueError(f"需要分汇，逐标签余量 {dict(balance)}")
    # 补证时端口守恒决定分汇器个数。允许多对，也允许机器直接出半带。
    for item in sorted(free_items):
        for branches in free_items[item]:
            trunk = [(item, sum(branches))]
            lanes = [(item, r) for r in branches]
            for kind, ins, outs in (("分流器", trunk, lanes), ("汇流器", lanes, trunk)):
                if kind == "汇流器" and item in products and not allow_product_merge:
                    continue
                yield "optional", (kind + item, ins, outs, dict(kind=kind, item=item))
    remaining = {tag: n for tag, n in balance.items() if tag[0] not in free_items}
    for row in _synthesize_junctions(remaining):
        fields = row[-1]
        if fields["kind"] == "汇流器" and fields["item"] in products:
            choices = _product_choices(row, allow_product_merge)
            if len(choices) != 1:
                yield "merge_options", (row, choices)
                continue
        yield "fixed", row
