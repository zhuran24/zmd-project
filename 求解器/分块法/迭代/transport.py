"""用最小代价逐线配对给出运输占格的必要下界；两单位代价等于一格。"""

from collections import defaultdict
from ortools.graph.python.linear_sum_assignment import SimpleLinearSumAssignment
from contracts import SIDES, area_account, demand_rows, edge, roles


def point(x, y):
    return x, y, x, y


def distance(a, b):
    return sum(max(0, a[j] - b[j + 2], b[j] - a[j + 2]) for j in range(2))


def lower_bound(p, free=False):
    sources = defaultdict(list)
    sinks = defaultdict(list)
    x, y, w, h = p["框"]
    for _, n, ins, outs, _ in roles(p):
        for tag in ins:
            sinks[tag].extend([("件", None)] * n)
        for tag in outs:
            sources[tag].extend([("机", None)] * n)
    for wall in p.get("墙口", []):
        for j in range(wall["数"]):
            c = edge(p["框"], wall["边"], wall["起"] + 3 * j + 1)
            sources[wall["矿"], 20].append(("件", point(*c)))
    if "核心" in p:
        core = p["核心"]
        a, b = core["位置"]
        bounds = (a, b, a + 8, b + 8)
        for row in core["出矿"]:
            sources[row["矿"], 20].extend([("件", bounds)] * row["数"])
        for tag in demand_rows(core["收货"]):
            sinks[tag].append(("件", bounds))
    for row in p["过界带"]:
        side = row["边"]
        length = h if side in "左右" else w
        if free or "格" not in row:
            box = (*edge(p["框"], side, 0), *edge(p["框"], side, length - 1))
        else:
            box = point(*edge(p["框"], side, row["格"]))
        target = sources if row["向"] == "进" else sinks
        target[row["货"], row["速"]].append((side, box))
    cost = 0
    by_tag = []
    for tag, starts in sources.items():
        ends = sinks[tag]
        assert len(starts) == len(ends)
        assignment = SimpleLinearSumAssignment()
        for i, (src, a) in enumerate(starts):
            for j, (dst, b) in enumerate(ends):
                d = distance(a, b) if a is not None and b is not None else 0
                if src in SIDES and dst in SIDES:
                    # Coincident endpoints can be the two faces of one belt.
                    v = 2 if d == 0 and src != dst else max(4, d + 3)
                elif src in SIDES:
                    v = max(2, d + 1)
                elif dst in SIDES:
                    v = 0 if src == "机" else max(2, d + 1)
                else:
                    v = max(1, d - 1)
                assignment.add_arc_with_cost(i, j, v)
        if starts:
            assert assignment.solve() == assignment.OPTIMAL
            v = assignment.optimal_cost()
            cost += v
            by_tag.append([*tag, v])
    a = area_account(p)
    pole = 4 * bool(a["机身"] or a["成品箱"])
    budget = a["框面积"] - a["机身"] - a["固定及预留"] - a["成品箱"] - pole
    return dict(运输格下界=(cost + 1) // 2, 可用格上界=budget, 各标签半格代价=by_tag)
