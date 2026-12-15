"""精确摆图与割库共用的接线选择。只依赖物料、带速和题面许可。"""

from collections import Counter, defaultdict


class UnbalancedFlow(ValueError):
    """某种物料的总进出不匹配，不能靠分流和汇流补齐。"""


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
    units, external, products, *, half_three, allow_product_merge, allow_junctions=True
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
    for row in _synthesize_junctions(balance):
        fields = row[-1]
        if fields["kind"] == "汇流器" and fields["item"] in products:
            choices = _product_choices(row, allow_product_merge)
            if len(choices) != 1:
                yield "merge_options", (row, choices)
                continue
        yield "fixed", row
