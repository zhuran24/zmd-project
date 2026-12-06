"""两级矩形刀位搜索。边墙只在相邻取货口之间下刀。"""

from functools import lru_cache
from itertools import accumulate
from random import Random
from shared import problem
from base import walls


def divide(box, axis, length):
    x, y, w, h = box
    if axis == 0:
        return (x, y, length, h), (x + length, y, w - length, h)
    return (x, y, w, length), (x, y + length, w, h - length)


def legal(f, axis, cut):
    x, y, w, h = f
    return not (
        (axis == 0 and y + h == 70 and any(t < x + cut < t + 3 for t in WALL["下"]))
        or (axis == 1 and x == 0 and any(t < y + cut < t + 3 for t in WALL["左"]))
    )


WALL = {s: {t for side, t, _ in walls(problem(70)) if side == s} for s in ("左", "下")}


def macros(k, m, seed):
    """A1 列内横切，刀位按各列和各区的制造叶预算取整到合法域。"""
    budgets = [k // m + int(i < k % m) for i in range(m)]
    rng = Random(seed)
    rng.shuffle(budgets)
    cols = round(m**0.5)
    rows = [m // cols + int(i < m % cols) for i in range(cols)]
    rng.shuffle(rows)
    out = []

    def parts(box, axis, weights):
        for j, n in enumerate(weights[:-1]):
            length = box[axis + 2]
            ideal = length * n / sum(weights[j:]) + rng.uniform(-1.6, 1.6)
            cut = min(
                (t for t in range(4, length - 3) if legal(box, axis, t)),
                key=lambda t: abs(t - ideal),
            )
            a, box = divide(box, axis, cut)
            yield a
        yield box

    ends = [0, *accumulate(rows)]
    groups = [budgets[a:b] for a, b in zip(ends, ends[1:])]
    for col, group in zip(parts((0, 0, 70, 70), 0, [sum(g) for g in groups]), groups):
        out.extend(parts(col, 1, group))
    return out, budgets


def subgeometry(box, k, dedicated, seed, *, variant=False, fixed=None):
    """枚举有序二叉切线。按剩余目标面积裁剪刀域，输出最小偏差候选。"""
    special_area = {"核心": 225, "空地": 36, None: 0}[dedicated]
    target = (box[2] * box[3] - special_area) / (k - bool(dedicated))
    salt = Random(seed).randrange(100000)

    @lru_cache(None)
    def visit(f, n, sp):
        x, y, w, h = f
        if n == 1:
            if sp:
                if sp == "核心" and (
                    (w, h) != (15, 15) or min(x, y, 70 - x - w, 70 - y - h) < 8
                ):
                    return None
                if sp == "空地" and (
                    min(w, h) < 6 or w * h > 48 or x == 0 or y + h == 70
                ):
                    return None
                if fixed is not None:
                    pos = (
                        (x + (w - 9) // 2, y + (h - 9) // 2) if sp == "核心" else (x, y)
                    )
                    if tuple(fixed) != pos:
                        return None
                return (abs(w * h - special_area), [(f, sp)])
            if min(w, h) < 6 or not 72 <= w * h <= 185:
                return None
            cost = ((w * h - target) / 13) ** 2 + ((w - h) / 4) ** 2
            drift = ((x * 31 + y * 73 + w * 97 + h * 113 + salt) % 23) / 50
            if variant:
                drift = Random(
                    x * 371 + y * 1321 + w * 17 + h * 41 + salt * 131
                ).uniform(0, 14)
            return cost + drift, [(f, None)]
        best = None
        for a in range(1, n):
            for left in ([None, sp] if sp else [None]):
                right = None if left else sp
                area = target * (a - bool(left)) + special_area * bool(left)
                for ax, span in enumerate((w, h)):
                    ideal = area / (h, w)[ax]
                    candidates = set(range(round(ideal) - 2, round(ideal) + 3))
                    if left and a == 1:
                        candidates.update([6, 7, 8] if sp == "空地" else [15])
                    if right and n - a == 1:
                        candidates.update(
                            span - v for v in ([6, 7, 8] if sp == "空地" else [15])
                        )
                    for cut in sorted(candidates):
                        if cut < 6 or span - cut < 6 or not legal(f, ax, cut):
                            continue
                        f1, f2 = divide(f, ax, cut)
                        A = visit(f1, a, left)
                        if A is None or (best and A[0] >= best[0]):
                            continue
                        B = visit(f2, n - a, right)
                        if B is not None:
                            score = A[0] + B[0]
                            if best is None or score < best[0]:
                                best = score, A[1] + B[1]
        return best

    return visit(tuple(box), k, dedicated)


def geometry(k, m, seed):
    boxes, budgets = macros(k, m, seed)
    # 专用宿主按合法几何选择。核心优先取有足够外侧封口深度的内区。
    ordinary = [
        subgeometry(f, n, None, seed + i)
        for i, (f, n) in enumerate(zip(boxes, budgets))
    ]
    if any(z is None for z in ordinary):
        return None
    special = {}
    candidates = sorted(
        range(m),
        key=lambda i: sum(abs(boxes[i][j] + boxes[i][j + 2] / 2 - 35) for j in (0, 1)),
    )
    for name in ("核心", "空地"):
        opts = candidates if name == "核心" else list(reversed(candidates))
        for i in opts:
            if i in special:
                continue
            g = subgeometry(boxes[i], budgets[i], name, seed + i)
            if g:
                special[i] = g
                break
        else:
            return None
    return boxes, budgets, [special.get(i, g)[1] for i, g in enumerate(ordinary)]
