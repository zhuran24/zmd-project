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
