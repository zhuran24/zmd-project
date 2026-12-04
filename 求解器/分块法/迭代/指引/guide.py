"""在原 Master 的当前覆盖上加目标。H2 是唯一额外的硬筛。"""

from collections import Counter
from itertools import product

from contracts import SIDES, SIZES3, SPECS, area_account, demand_rows, loads, roles

# 分档的最小余格比，百分数。末档以下还有无条件的兜底档。
THRESHOLDS = (-20, 0, 10, 20, 30, 40, 50, 60, 80, 100, 150, 200)
GROUPS = (
    {"炼蓝铁块": 2, "碎蓝铁块": 2, "研致密蓝铁": 1, "炼钢块": 1},
    *(
        {crop + "整圈种植": 2, crop + "满载采种": 1, crop + "满载粉碎": 1}
        for crop in ("砂叶", "荞花")
    ),
)


def features(q):
    """根据已解码合同独立计算，与 CP 表达式交叉核对。"""
    inc, out, supply, demand = (Counter() for _ in range(4))
    flags = set()
    for r in q["过界带"]:
        t = r["货"], r["速"]
        (inc if r["向"] == "进" else out)[t] += 1
        flags.add((r["边"], r["向"], t))
    for _, n, ins, outs, fields in roles(q):
        if "spec" in fields:
            for t in ins:
                demand[t] += n
            for t in outs:
                supply[t] += n
    sources, sinks = Counter(), Counter()
    for r in q.get("墙口", []) + q.get("核心", {}).get("出矿", []):
        sources[r["矿"], 20] += r["数"]
    for obj in [*q.get("成品箱", []), q.get("核心", {})]:
        sinks.update(demand_rows(obj.get("收货", [])))
    remaining = Counter(q["规格"])
    for recipe in GROUPS:
        n = min(remaining[k] // v for k, v in recipe.items())
        remaining.subtract({k: v * n for k, v in recipe.items()})
    whole = (
        bool(q["规格"])
        and not +remaining
        and (sources + inc == demand - supply and sinks + out == supply - demand)
    )
    w, h = q["框"][2:]
    overlaps = (
        min(inc.total(), out.total())
        if min(w, h) == 1
        else sum(
            any(
                (a, "进", t) in flags and (b, "出", t) in flags
                for t in inc.keys() & out.keys()
                for a, b in ((s, u), (u, s))
            )
            for s, u in zip(SIDES, SIDES[1:] + SIDES[:1])
        )
    )
    j = (demand + sinks - inc).total()
    floor = (
        4 * bool(q["规格"] or q.get("成品箱"))
        + inc.total()
        + max(0, (out - supply).total() - overlaps)
        + (j + 1) // 2
    )
    a = area_account(q)
    slack = w * h - a["机身"] - a["成品箱"] - a["固定及预留"] - floor
    return a["机身"], slack, whole


class Guide:
    def __init__(self, master, mode, h2):
        self.master = master
        self.rungs = []
        self.seams = sum(sum(vs) for vs in master.inputs) - sum(
            r["向"] == "进" for r in master.p["过界带"]
        )
        if mode in ("U2", "U3"):
            self.rungs = [master.m.new_bool_var("") for _ in THRESHOLDS]
            for lower, higher in zip(self.rungs, self.rungs[1:]):
                master.m.add(lower >= higher)
        for i, (_, _, w, h) in enumerate(master.rs):
            if not h2 and not self.rungs:
                continue
            boxes = sum(master.boxes[i])
            powered = master.bool_ge(sum(master.counts[i].values()) + boxes, 1)
            if h2:
                self.packing(i, w, h, boxes, powered)
            if self.rungs:
                self.balance(i, w, h, boxes, powered)
        if mode == "U1":
            master.m.minimize(self.seams)
        elif mode == "U2":
            master.m.maximize(sum(self.rungs))
        elif mode == "U3":
            master.m.minimize((1 + len(self.rungs)) * self.seams - sum(self.rungs))

    def packing(self, i, w, h, boxes, powered):
        g = self.master
        for a, b in product(range(1, 7), repeat=2):

            def weight(x, y):
                return (x // a) * (y // b)

            pieces = sum(
                min(weight(x, y), weight(y, x)) * count
                for (x, y), count in zip(SIZES3, g.shapes[i])
            )
            g.m.add(
                pieces + weight(3, 3) * boxes + weight(2, 2) * powered <= weight(w, h)
            )

    def balance(self, i, w, h, boxes, powered):
        g = self.master
        body = sum(x * y * n for (x, y), n in zip(SIZES3, g.shapes[i]))
        has_body = g.bool_ge(body, 1)
        counts = {k: sum(v for v, _, _ in rows) for k, rows in g.pins[i].items()}
        tags = {k[2:] for k in counts} | set(g.demand[i])
        # 域包括所有端口和父题中设施的所有货端。各项只需容纳单标签端数。
        bound = 2 * (w + h) + 10 * (
            sum(g.p["规格"].values()) + len(g.p.get("成品箱", [])) + 10
        )

        def positive(expr):
            v = g.var(0, bound)
            g.m.add_max_equality(v, [0, expr])
            return v

        presence = {k: g.bool_ge(v, 1) for k, v in counts.items()}
        local, mandatory = [], []
        for tag in sorted(tags):
            inc = sum(counts.get((s, "进", *tag), 0) for s in SIDES)
            demand = sum(g.demand[i][tag])
            # O-P = I + 固定供货 - L，由主模型的逐标签守恒得到，含半圈拆口。
            source = (
                sum(ore if tag[0] == "蓝铁矿" else 1 - ore for _, _, ore in g.walls[i])
                if tag in {("蓝铁矿", 20), ("源矿", 20)}
                else 0
            )
            if "核心" in g.objects[i]:
                z = g.objects[i]["核心"][0]
                source += z * sum(
                    r["数"] for r in g.p["核心"]["出矿"] if (r["矿"], 20) == tag
                )
            local.append(positive(demand - inc))
            mandatory.append(positive(source + inc - demand))
        inlet = sum(g.inputs[i])
        if min(w, h) == 1:
            overlap = g.var(0, 2 * (w + h))
            g.m.add_min_equality(
                overlap, [inlet, sum(v for k, v in counts.items() if k[1] == "出")]
            )
        else:
            corners = []
            for s, u in zip(SIDES, SIDES[1:] + SIDES[:1]):
                pairs = [
                    g.and_(presence[a, "进", *tag], presence[b, "出", *tag])
                    for a, b in ((s, u), (u, s))
                    for tag in sorted(tags)
                    if (a, "进", *tag) in presence and (b, "出", *tag) in presence
                ]
                if pairs:
                    flag = g.m.new_bool_var("")
                    g.m.add_max_equality(flag, pairs)
                    corners.append(flag)
            overlap = sum(corners)
        half = g.var(0, bound)
        g.m.add(2 * half >= sum(local))
        g.m.add(2 * half <= sum(local) + 1)
        slack = (
            w * h
            - body
            - 9 * boxes
            - sum(g.fixed[i])
            - 4 * powered
            - inlet
            - positive(sum(mandatory) - overlap)
            - half
        )
        for threshold, flag in zip(THRESHOLDS, self.rungs):
            g.m.add(100 * slack >= threshold * body).only_enforce_if([flag, has_body])
