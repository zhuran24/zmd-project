"""两级定刀与每机净空使用相同的面积口径。"""
from random import Random
from common_u import body_area, wall_cells, count
from layout import lengths


def empty_cells(q):
    _, _, w, h = q["框"]
    return (w*h - body_area(q) - (81+48)*("核心" in q) - 36*("空地" in q)
            - 4*wall_cells(q) - 9*len(q.get("成品箱", [])))


def sample(layout, seed, fixtures=()):
    """在局部矩形中按叶数分摊跨度，避开与本刀实际相交的固定设施。"""
    rng = Random(seed)
    remaining = 4096
    def visit(tree, box):
        nonlocal remaining
        remaining -= 1
        if remaining <= 0:
            return None
        if tree is None:
            return []
        axis, left, right = tree
        a, b = lengths(left), lengths(right)
        low, high = box[axis], box[axis+2]
        target = low + (high-low)*a[2]/(a[2]+b[2]) + rng.randint(-2, 2)
        along = 1-axis
        touching = axis == 1 and box[0] == 0 or axis == 0 and box[3] == layout.h
        allowed = layout.allowed[axis] if touching else range(low, high)
        options = [k for k in allowed if low+a[axis] <= k <= high-b[axis]
                   and not any(f[axis] < k < f[axis]+f[axis+2]
                               and f[along] < box[along+2]
                               and box[along] < f[along]+f[along+2] for f in fixtures)]
        for cut in sorted(options, key=lambda k: abs(k-target)):
            l, r = list(box), list(box)
            l[axis+2] = r[axis] = cut
            lc = visit(left, l)
            if lc is not None:
                rc = visit(right, r)
                if rc is not None:
                    return [cut, *lc, *rc]
        return None
    return visit(layout.tree, (0, 0, layout.w, layout.h))


def target_pct(q):
    _, _, w, h = q["框"]
    body = body_area(q)
    net = w*h - 5*wall_cells(q) - 225*("核心" in q) - 36*("空地" in q)
    return max(20, 100*(net-body)//max(1, body))


def penalty(a, expr, when=()):
    # At most 4900 cells/region, 280 edge ports and 4900 reference
    # surplus cells in the whole factory. No physical assignment reaches this bound.
    z = a.var(0, 4 * 70**2)
    a.m.add(z >= expr).only_enforce_if(when)
    return z


def plant_cost(a, i):
    row = a.counts[i]
    cost = []
    for plant in ("荞花", "砂叶"):
        whole = row.get(plant+"整圈种植", 0)
        half = row.get(plant+"半圈种植", 0)
        for delta in (whole - 2*row.get(plant+"满载采种", 0),
                      half - row.get(plant+"半载采种", 0),
                      half - row.get(plant+"半载粉碎", 0)):
            z = a.var(0, 2*a.cap)
            a.m.add_abs_equality(z, delta)
            cost.append(z)
    return sum(cost)


def flow_balance(a, i):
    pins = a.ports[i]
    bypasses = []
    for tag in a.tags:
        outgoing = sum(sum(pins[tag,d,"出"]) for d in range(4))
        incoming = sum(sum(pins[tag,d,"进"]) for d in range(4))
        supply = sum(a.supply[i][tag])
        a.m.add(incoming + supply == outgoing + sum(a.demand[i][tag]))
        byp = a.var(0, 280)
        a.m.add_max_equality(byp, [0, outgoing - supply])
        bypasses.append(byp)
    x,y,u,v = a.g.bounds[i]
    for d in range(4):
        a.m.add(sum(sum(z) for (_,side,_),z in pins.items() if side==d)
                <= (v-y if d%2 else u-x))
    incoming = sum(sum(z) for (_,_,io),z in pins.items() if io=="进")
    total = sum(sum(z) for z in pins.values())
    area = a.g.get(("area",i))
    walls = sum(a.wallcounts[i])
    a.m.add(area - a.fixed[i] + walls - a.body[i] >= incoming)
    return area, area - a.fixed[i] - 2*walls - a.body[i], total, sum(bypasses)


def soft_pair(a, slack, body, target, margin, extra, active=()):
    deficit, excess = (a.var(0, 4*70**2) for _ in range(2))
    a.m.add(100*(slack + deficit) >= target*body + extra).only_enforce_if(active)
    a.m.add(100*excess >= 100*slack - (target+margin)*body).only_enforce_if(active)
    return deficit, excess
