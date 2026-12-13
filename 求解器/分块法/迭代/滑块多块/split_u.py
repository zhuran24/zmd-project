"""自由长方形无缝铺满切块（FreeRectSplit，m = 2..5，含非贯通错缝与 5 块风车形）＋ 零均分惩罚。"""

from collections import Counter, defaultdict
from functools import lru_cache
from math import ceil
import os
from random import Random
from time import monotonic

from allocation import Allocation
from balance import empty_cells
from common_u import (
    OK,
    SHAPE,
    SIDES,
    SIZES3,
    SPECS,
    body_area,
    count,
    cp,
    demand_rows,
    digest,
    edge,
    fixed_key,
    geometry,
    real_neighbours,
    recipes,
    rect_cells,
    solve,
    step,
    validate_contract,
    wall_cells,
    walls,
)
from contracts import shape_counts
from geometry import Features, fixture_capacity
from layout import Layout, topology as make_tree


def contains(box, obj):
    x, y, w, h = box
    a, b, u, v = obj
    return x <= a and y <= b and a + u <= x + w and b + v <= y + h


def fixtures(q):
    pieces = []
    for side, t, ore in walls(q):
        x, y = edge(q["框"], side, t)
        hull = [x, y, 2, 3] if side == "左" else [x, y - 1, 3, 2]
        pieces.append(("wall", (side, t, ore), hull))
    if "核心" in q:
        x, y = q["核心"]["位置"]
        axis = q["核心"]["出矿轴"]
        dx, dy = (2, 1) if axis == "左右" else (1, 2)
        pieces.append(("核心", q["核心"], [x - dx, y - dy, 9 + 2 * dx, 9 + 2 * dy]))
    if "空地" in q:
        pieces.append(("空地", q["空地"], [*q["空地"], 6, 6]))
    return pieces


def child_contract(parent, box):
    q = dict(版本=1, 框=list(box), 规格={}, 过界带=[])
    for kind, item, hull in fixtures(parent):
        if contains(box, hull):
            if kind == "wall":
                side, t, ore = item
                axis = int(side == "左")
                q.setdefault("墙口", []).append(
                    dict(边=side, 起=t + parent["框"][axis] - box[axis], 矿=ore, 数=1)
                )
            else:
                q[kind] = item
    return q


def side_slots(q, side, allowed):
    d = SIDES.index(side)
    fixed = {p for _, f in geometry(q) for p in rect_cells(f)}
    return [
        t
        for t in allowed
        if edge(q["框"], side, t) not in fixed
        and all(0 <= a < 70 for a in step(edge(q["框"], side, t), d))
    ]


def within(q, parent, side):
    d = SIDES.index(side)
    ax = 1 - d % 2
    return (
        q[ax] == parent[ax]
        if side in "上左"
        else q[ax] + q[ax + 2] == parent[ax] + parent[ax + 2]
    )


def arcs_for(qs, parent, outer):
    caps, seg = {}, {}
    for i, q in enumerate(qs):
        for j in range(i + 1, len(qs)):
            pair = real_neighbours(q["框"], qs[j]["框"])
            if not pair:
                continue
            s, coords = pair
            d = SIDES.index(s)
            ax = d % 2
            opp = SIDES[(d + 2) % 4]
            aa = q["框"][ax]
            bb = qs[j]["框"][ax]
            A = side_slots(q, s, [c - aa for c in coords])
            B = side_slots(qs[j], opp, [c - bb for c in coords])
            legal = sorted({t + aa for t in A} & {t + bb for t in B})
            if legal:
                caps[i, j, s] = len(legal)
                seg[i, j, s] = ([t - aa for t in legal], [t - bb for t in legal])
        for a, r in enumerate(outer):
            s = r["side"]
            ax = int(s in "左右")
            if within(q["框"], parent["框"], s):
                delta = q["框"][ax] - parent["框"][ax]
                slots = side_slots(
                    q,
                    s,
                    [t - delta for t in r["slots"] if 0 <= t - delta < q["框"][ax + 2]],
                )
                if slots:
                    caps[i, a, "outer"] = len(slots)
                    seg[i, a, "outer"] = slots
    return caps, seg


@lru_cache(None)
def mirrors(tree):
    if tree is None:
        return (None,)
    axis, left, right = tree
    variants = {}
    for a in mirrors(left):
        for b in mirrors(right):
            variants[axis, a, b] = None
            variants[axis, b, a] = None
    return tuple(variants)


def tree_for(m, method):
    from layout import partition

    if method in ("横带", "竖带"):
        return partition([None] * m, int(method == "横带"))
    base, _, index = method.partition("flip")
    tree = mirrors(make_tree(m, base.removesuffix("转")))[int(index or 0)]

    def transpose(t):
        return (1 - t[0], transpose(t[1]), transpose(t[2])) if t else None

    return transpose(tree) if base.endswith("转") else tree


class LeafLayout(Layout):
    """供一级大区切分（Upper）复用的树布局。"""

    def __init__(self, parent, m, method, envelope=False):
        self.envelope = envelope
        self._tree = tree_for(m, method)
        super().__init__(parent, m, method.partition("flip")[0].removesuffix("转"))

    def bounds(self, ids, values=None):
        base = super().bounds(ids, values)
        if not self.envelope:
            return base
        if not hasattr(self, "width_bound"):
            self.width_bound = self.model.new_int_var(1, self.w, "proof_width")
            self.height_bound = (
                self.h
                if self.wall_starts["下"]
                else self.model.new_int_var(1, self.h, "proof_height")
            )
        return tuple(
            self.width_bound if k == -3 else self.height_bound if k == -4 else v
            for k, v in zip(ids, base)
        )

    def visit(self, tree, ids):
        if ids == (-1, -2, -3, -4):
            tree = self.tree = self._tree
        if tree is None:
            x, y, u, v = self.bounds(ids)
            self.model.add(u > x)
            self.model.add(v > y)
            for side, touches, start, end, depth in (
                ("左", ids[0] == -1, y, v, u - x),
                ("下", ids[3] == -4, x, u, v - y),
            ):
                if touches:
                    for t in self.wall_starts[side]:
                        self.model.add(depth >= 2).only_enforce_if(
                            [self.ge(t, start), self.ge(end, t + 3)]
                        )
            self.leaves.append(ids)
        else:
            super().visit(tree, ids)


def through_cuts(box, rects):
    x, y, w, h = box
    v_cuts = [
        c
        for c in range(x + 1, x + w)
        if all(c <= bx or c >= bx + bw for bx, by, bw, bh in rects)
    ]
    h_cuts = [
        r
        for r in range(y + 1, y + h)
        if all(r <= by or r >= by + bh for bx, by, bw, bh in rects)
    ]
    return v_cuts, h_cuts


def has_pinwheel(box, rects):
    if len(rects) <= 1:
        return False
    v_cuts, h_cuts = through_cuts(box, rects)
    if not v_cuts and not h_cuts:
        return True
    x, y, w, h = box
    if v_cuts:
        pts = [x, *v_cuts, x + w]
        for a, b in zip(pts, pts[1:]):
            sub = [r for r in rects if a <= r[0] and r[0] + r[2] <= b]
            if has_pinwheel([a, y, b - a, h], sub):
                return True
        return False
    pts = [y, *h_cuts, y + h]
    for a, b in zip(pts, pts[1:]):
        sub = [r for r in rects if a <= r[1] and r[1] + r[3] <= b]
        if has_pinwheel([x, a, w, b - a], sub):
            return True
    return False


def classify_tiling(parent_box, child_boxes):
    """严格区分：风车（非贯通无直刀）、错缝（T 字非全网格）、通切网格、直条。"""
    m = len(child_boxes)
    if m <= 1:
        return "单块"
    v_cuts, h_cuts = through_cuts(parent_box, child_boxes)
    if not v_cuts and not h_cuts:
        return "风车"
    if has_pinwheel(parent_box, child_boxes):
        return "风车"
    if len(v_cuts) == m - 1 or len(h_cuts) == m - 1:
        return "直条"
    if (len(v_cuts) + 1) * (len(h_cuts) + 1) == m:
        return "通切网格"
    return "错缝"


def cap_schedule(n):
    """从粗到细按比例递减的天花板滑块序列 C（1 <= C <= n - 1；n >= 4 时 C <= n - 2 杜绝假切）。"""
    if n <= 1:
        return [1]
    if n == 2:
        return [1]
    if n == 3:
        return [2, 1]
    upper = n - 2
    raw = [
        min(upper, max(1, (82 * n) // 100)),
        min(upper, ceil(0.55 * n)),
        min(upper, max(6, ceil(0.38 * n)) if n >= 18 else ceil(0.38 * n)),
        min(upper, ceil(0.27 * n)),
    ]
    out = []
    for c in raw:
        if 1 <= c <= upper and c not in out:
            out.append(c)
    return out or [1]


def m_candidates(q, cap):
    """给定当前滑块天花板 C，自动选择要尝试的子块数 m in 2..5。"""
    n = count(q)
    allow_corridor = int(n >= 5 and "核心" not in q and "空地" not in q)
    max_valid = min(5, n + int("核心" in q) + int("空地" in q) + allow_corridor)
    if max_valid < 2:
        return []
    m_base = min(max_valid, max(2, ceil(n / max(1, cap))))
    choices = [m_base]
    if m_base < max_valid:
        choices.append(m_base + 1)
    return choices


@lru_cache(None)
def frontier_clauses(totals, amount):
    from pretable import table
    from wall import bare_table

    rows = (
        bare_table()
        if amount == 2
        else {s: row["impossible"] for s, row in table().items()}
    )
    clauses = []
    for shape, bounds in rows.items():
        if any(a > n for a, n in zip(shape, totals)):
            continue
        smaller = [
            tuple(v - (i == j) for i, v in enumerate(shape))
            for j, n in enumerate(shape)
            if n
        ]
        for w, h in bounds:
            if not any(W >= w and H >= h for s in smaller for W, H in rows.get(s, ())):
                clauses.append((shape, w, h))
    return clauses


class FreeRectLayout:
    """m 个自由长方形互不重叠且 100% 无缝铺满 [0, W] × [0, H]，行主序严格递增消去 m! 对称。"""

    def __init__(self, parent, m, envelope=False, min_dim=1):
        self.p = parent
        self.w, self.h = parent["框"][2:]
        self.m_count = m
        self.envelope = envelope
        self.model = cp.CpModel()
        self.leaves = list(range(m))
        self.wall_starts = {
            s: [t for side, t, _ in walls(parent) if side == s] for s in ("左", "下")
        }
        self.allowed = {}
        for axis, side, end in [(0, "下", self.w), (1, "左", self.h)]:
            self.allowed[axis] = [
                v
                for v in range(end + 1)
                if not any(t < v < t + 3 for t in self.wall_starts[side])
            ]
        if envelope:
            self.width_bound = self.model.new_int_var(1, self.w, "proof_width")
            self.height_bound = (
                self.h
                if self.wall_starts["下"]
                else self.model.new_int_var(1, self.h, "proof_height")
            )
            lo_w = lo_h = 1
        else:
            self.width_bound = self.w
            self.height_bound = self.h
            lo_w = min_dim if self.w >= m * min_dim or self.w >= 2 * min_dim else 1
            lo_h = min_dim if self.h >= m * min_dim or self.h >= 2 * min_dim else 1

        self.rects = []
        self.widths = []
        self.heights = []
        self.areas = []
        self.positions = []
        self.touch_outer = []
        x_ints, y_ints = [], []

        for i in range(m):
            if i == 0:
                x = self.model.new_int_var(0, 0, "x0")
                y = self.model.new_int_var(0, 0, "y0")
            else:
                x = self.model.new_int_var(0, max(0, self.w - lo_w), f"x{i}")
                y = self.model.new_int_var(0, max(0, self.h - lo_h), f"y{i}")
            u = self.model.new_int_var(lo_w, self.w, f"u{i}")
            v = self.model.new_int_var(lo_h, self.h, f"v{i}")
            w = self.model.new_int_var(lo_w, self.w, f"w{i}")
            h = self.model.new_int_var(lo_h, self.h, f"h{i}")
            self.model.add(w == u - x)
            self.model.add(h == v - y)
            if envelope:
                self.model.add(u <= self.width_bound)
                self.model.add(v <= self.height_bound)
            xi = self.model.new_interval_var(x, w, u, f"xi{i}")
            yi = self.model.new_interval_var(y, h, v, f"yi{i}")
            area = self.model.new_int_var(lo_w * lo_h, self.w * self.h, f"area{i}")
            self.model.add_multiplication_equality(area, [w, h])

            pos = y * self.w + x
            if i > 0:
                self.model.add(self.positions[-1] < pos)
            self.positions.append(pos)
            self.rects.append((x, y, u, v))
            self.widths.append(w)
            self.heights.append(h)
            self.areas.append(area)
            x_ints.append(xi)
            y_ints.append(yi)

            t_top = self.model.new_bool_var(f"top{i}")
            self.model.add(y == 0).only_enforce_if(t_top)
            self.model.add(y >= 1).only_enforce_if(~t_top)

            t_right = self.model.new_bool_var(f"right{i}")
            self.model.add(u == self.width_bound).only_enforce_if(t_right)
            self.model.add(u <= self.width_bound - 1).only_enforce_if(~t_right)

            t_bottom = self.model.new_bool_var(f"bot{i}")
            self.model.add(v == self.height_bound).only_enforce_if(t_bottom)
            self.model.add(v <= self.height_bound - 1).only_enforce_if(~t_bottom)

            t_left = self.model.new_bool_var(f"left{i}")
            self.model.add(x == 0).only_enforce_if(t_left)
            self.model.add(x >= 1).only_enforce_if(~t_left)

            self.touch_outer.append((t_top, t_right, t_bottom, t_left))

        self.model.add_no_overlap_2d(x_ints, y_ints)
        if envelope:
            if isinstance(self.height_bound, int):
                total_area = self.width_bound * self.height_bound
            else:
                total_area = self.model.new_int_var(1, self.w * self.h, "tot_area")
                self.model.add_multiplication_equality(
                    total_area, [self.width_bound, self.height_bound]
                )
            self.model.add(sum(self.areas) == total_area)
        else:
            self.model.add(sum(self.areas) == self.w * self.h)

        # 四条父块外周长守恒与一维可选边界区间互斥（恒等冗余约束，显著加速 CP-SAT 传播）
        for d, spans, starts, ends, target, hi_len in (
            (0, self.widths, [r[0] for r in self.rects], [r[2] for r in self.rects], self.width_bound, self.w),
            (2, self.widths, [r[0] for r in self.rects], [r[2] for r in self.rects], self.width_bound, self.w),
            (3, self.heights, [r[1] for r in self.rects], [r[3] for r in self.rects], self.height_bound, self.h),
            (1, self.heights, [r[1] for r in self.rects], [r[3] for r in self.rects], self.height_bound, self.h),
        ):
            contribs = []
            edge_ints = []
            for i in range(m):
                touch = self.touch_outer[i][d]
                c = self.model.new_int_var(0, hi_len, "")
                self.model.add(c == spans[i]).only_enforce_if(touch)
                self.model.add(c == 0).only_enforce_if(~touch)
                contribs.append(c)
                edge_ints.append(
                    self.model.new_optional_interval_var(
                        starts[i], spans[i], ends[i], touch, ""
                    )
                )
            self.model.add(sum(contribs) == target)
            self.model.add_no_overlap(edge_ints)

    def bounds(self, idx, values=None):
        if values is not None:
            return tuple(values[idx])
        return self.rects[idx]


class FreeFeatures(Features):
    def compute(self, kind, i, *rest):
        if kind == "area":
            return self.layout.areas[i]
        return super().compute(kind, i, *rest)


def _clear_line(axis, val, box, hulls):
    along = 1 - axis
    lo_b, hi_b = box[along], box[along + 2]
    return not any(
        hx < val < hx + hw and hy < hi_b and lo_b < hy + hh
        for hx, hy, hw, hh in (
            (f[axis], f[along], f[axis + 2], f[along + 2]) for f in hulls
        )
    )


def sample_free(w, h, m, seed, hulls=(), min_dim=2):
    """生成满足互不重叠铺满、避开固定设施且按 pos 升序排列的初始几何提示（含 5/6/8 块风车形与错缝）。"""
    rng = Random(seed)

    def valid_rects(rects):
        if len(rects) != m:
            return False
        if any(u - x < min_dim or v - y < min_dim for x, y, u, v in rects):
            return False
        for fx, fy, fw, fh in hulls:
            if not any(
                x <= fx and y <= fy and u >= fx + fw and v >= fy + fh
                for x, y, u, v in rects
            ):
                return False
        return sum((u - x) * (v - y) for x, y, u, v in rects) == w * h

    candidates = []
    # 1) m >= 5 时优先尝试构造含 5 块风车核的非贯通几何（m > 5 时对最大外叶再错缝细分）
    if m >= 5 and w >= 3 * min_dim and h >= 3 * min_dim:
        xs_ok = [
            c
            for c in range(min_dim, w - min_dim + 1)
            if _clear_line(0, c, (0, 0, w, h), hulls)
        ] or list(range(min_dim, w - min_dim + 1))
        ys_ok = [
            r
            for r in range(min_dim, h - min_dim + 1)
            if _clear_line(1, r, (0, 0, w, h), hulls)
        ] or list(range(min_dim, h - min_dim + 1))
        for _ in range(36):
            x_lows = [c for c in xs_ok if c <= w - 2 * min_dim]
            y_lows = [r for r in ys_ok if r <= h - 2 * min_dim]
            if not x_lows or not y_lows:
                break
            x1 = rng.choice(x_lows)
            x_highs = [c for c in xs_ok if c >= x1 + min_dim]
            y1 = rng.choice(y_lows)
            y_highs = [r for r in ys_ok if r >= y1 + min_dim]
            if not x_highs or not y_highs:
                continue
            x2 = rng.choice(x_highs)
            y2 = rng.choice(y_highs)
            cw = [
                (0, 0, x2, y1),
                (x2, 0, w, y2),
                (x1, y1, x2, y2),
                (0, y1, x1, h),
                (x1, y2, w, h),
            ]
            ccw = [
                (0, 0, x1, y2),
                (x1, 0, w, y1),
                (x1, y1, x2, y2),
                (x2, y1, w, h),
                (0, y2, x2, h),
            ]
            for base in (cw, ccw) if seed % 2 == 0 else (ccw, cw):
                boxes = list(base)
                ok = True
                while len(boxes) < m:
                    boxes.sort(
                        key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True
                    )
                    picked = False
                    for idx, box in enumerate(boxes):
                        bx, by, bu, bv = box
                        for ax in ([0, 1] if (bu - bx) >= (bv - by) else [1, 0]):
                            lo = (bx if ax == 0 else by) + min_dim
                            hi = (bu if ax == 0 else bv) - min_dim
                            opts = [
                                k
                                for k in range(lo, hi + 1)
                                if _clear_line(ax, k, box, hulls)
                            ]
                            if not opts:
                                continue
                            mid = (lo + hi) // 2
                            cut = min(opts, key=lambda k: abs(k - mid))
                            b1 = (bx, by, cut, bv) if ax == 0 else (bx, by, bu, cut)
                            b2 = (cut, by, bu, bv) if ax == 0 else (bx, cut, bu, bv)
                            boxes = boxes[:idx] + [b1, b2] + boxes[idx + 1 :]
                            picked = True
                            break
                        if picked:
                            break
                    if not picked:
                        ok = False
                        break
                if ok and valid_rects(boxes):
                    candidates.append(boxes)
                    break
            if candidates:
                break

    # 2) T 字错缝与随机递归切分兜底
    for _ in range(32):
        if candidates:
            break
        boxes = [(0, 0, w, h)]
        ok = True
        while len(boxes) < m:
            boxes.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
            picked = False
            for idx, box in enumerate(boxes):
                bx, by, bu, bv = box
                axes = [0, 1] if (bu - bx) >= (bv - by) else [1, 0]
                if rng.random() < 0.45:
                    axes.reverse()
                for ax in axes:
                    lo = (bx if ax == 0 else by) + min_dim
                    hi = (bu if ax == 0 else bv) - min_dim
                    if lo > hi:
                        continue
                    mid = (lo + hi) // 2 + rng.randint(-2, 2)
                    opts = [
                        k
                        for k in range(lo, hi + 1)
                        if _clear_line(ax, k, (bx, by, bu, bv), hulls)
                    ]
                    if not opts:
                        continue
                    cut = min(opts, key=lambda k: abs(k - mid))
                    b1 = (bx, by, cut, bv) if ax == 0 else (bx, by, bu, cut)
                    b2 = (cut, by, bu, bv) if ax == 0 else (bx, cut, bu, bv)
                    boxes = boxes[:idx] + [b1, b2] + boxes[idx + 1 :]
                    picked = True
                    break
                if picked:
                    break
            if not picked:
                ok = False
                break
        if ok and valid_rects(boxes):
            candidates.append(boxes)

    if not candidates:
        return None
    chosen = sorted(candidates[0], key=lambda r: r[1] * w + r[0])
    return chosen


class FreeRectSplit(Allocation):
    """自由长方形多块无缝铺满 + 天花板滑块 C + 零均分惩罚。"""

    def __init__(
        self, parent, outer, m, cap, cuts=(), local=(), proof_mode=False
    ):
        self.proof_mode = proof_mode
        self.outer = outer
        self.ox, self.oy = parent["框"][:2]
        self.outer_arcs = {}
        self.dir_arcs = []
        self.adjacencies = {}
        self.width = []
        self.height = []
        self.thresholds = {}
        self.literals = {}
        self.overloads = []
        self.pair_nets = {}
        allow_corridor = count(parent) >= 5 and "核心" not in parent and "空地" not in parent
        min_dim = 1 if proof_mode else (2 if allow_corridor else 3)
        eff_cap = count(parent) if proof_mode else max(0, cap)
        layout = FreeRectLayout(
            parent, m, envelope=(proof_mode and not outer), min_dim=min_dim
        )
        super().__init__(layout, eff_cap)
        self.install_rules(cuts)
        for entry in local:
            if entry["kind"] == "child":
                self.avoid_child(entry["q"])
                continue
            if entry["kind"] != "seam":
                raise ValueError("未知的退刀原因")
            if entry["m"] == self.K:
                terms = []
                for i, box_vals in enumerate(entry["boxes"]):
                    for expr, val in zip(self.g.bounds[i], box_vals, strict=True):
                        terms.append((expr, "eq", val))
                for i, raw_vals in enumerate(entry["raw"]):
                    for expr, val in zip(self.leaf_decisions(i), raw_vals, strict=True):
                        terms.append((expr, "eq", val))
                self.exclude(terms)

    def exclude(self, terms):
        from library_soft import literal

        flags = [literal(self, *term) for term in terms]
        self.m.add_bool_or([1 - z if isinstance(z, int) else ~z for z in flags])

    def delivered_ports(self, i):
        # 在非证明模式下已按每种货附加有向无环拓扑序，不存在反向对冲虚流，ports 即实交配额
        return {key: sum(vs) for key, vs in self.ports[i].items()}

    def avoid_child(self, q):
        w, h = q["框"][2:]
        dims = [(w, h)]
        if w != h and not any(
            q.get(name) for name in ("墙口", "核心", "空地", "成品箱")
        ):
            dims.append((h, w))
        for j in self.rows:
            terms = [
                (sum(self.wallcounts[j]), "ge", wall_cells(q)),
                (sum(self.delivered_ports(j).values()), "ge", len(q["过界带"])),
            ]
            terms.extend(
                (v, "ge", n) for v, n in zip(self.shape[j], shape_counts(q)) if n
            )
            if "核心" in q:
                terms.append((self.has_core[j], "eq", 1))
            if "空地" in q:
                terms.append((self.has_reserve[j], "eq", 1))
            for W, H in dims:
                self.exclude([*terms, (self.width[j], "le", W), (self.height[j], "le", H)])

    def install_district(self, i, r):
        from library_soft import local_terms

        terms = list(local_terms(self, i, r["fixture"]))
        op = "eq" if r["face"] else "le"
        terms.extend(((self.width[i], op, r["w"]), (self.height[i], op, r["h"])))
        row = self.counts[i]
        terms.extend((row.get(k, 0), "eq", v) for k, v in r["specs"].items())
        terms.append((sum(row.values()), "eq", sum(r["specs"].values())))
        wanted = Counter(map(digest, r["boxes"]))
        boxes = defaultdict(list)
        for b, owners in zip(self.p.get("成品箱", []), self.boxes, strict=True):
            boxes[digest(b)].append(owners[i])
        terms.extend(
            (sum(boxes[k]), "eq", wanted[k]) for k in boxes.keys() | wanted.keys()
        )
        ports = self.delivered_ports(i)
        for side, io, item, rate, n in r["face"]:
            terms.append((ports.get(((item, rate), SIDES.index(side), io), 0), "eq", n))
        terms.append((sum(ports.values()), "eq", sum(p[-1] for p in r["face"])))
        self.exclude(terms)

    def atleast(self, v, k):
        key = v.index, k
        if key not in self.thresholds:
            self.thresholds[key] = self.ge(v, k)
        return self.thresholds[key]

    def machines(self):
        self.g = FreeFeatures(self.layout, self.m)
        totals = Counter()
        for k, n in self.p["规格"].items():
            totals[SHAPE[k]] += n
        for i in range(self.K):
            self.width.append(self.layout.widths[i])
            self.height.append(self.layout.heights[i])
            shape = [self.var(0, min(self.cap, totals[t])) for t in range(3)]
            self.m.add(sum(shape) <= self.cap)
            self.shape.append(shape)
            self.body.append(sum(a * b * z for (a, b), z in zip(SIZES3, shape)))
        for s in range(3):
            self.m.add(sum(row[s] for row in self.shape) == totals[s])

    def fit_walls(self):
        totals = tuple(
            sum(n for k, n in self.p["规格"].items() if SHAPE[k] == t) for t in range(3)
        )
        stones = list(walls(self.p))
        for i, (x, y, u, v) in enumerate(self.g.bounds):
            w, h = self.width[i], self.height[i]
            strips = []
            for side, touch, length in (
                ("左", -x - self.ox, h),
                ("下", v + self.oy - 70, w),
            ):
                slots = [
                    (t, owner)
                    for (s, t, _), owner in zip(stones, self.wallcounts[i], strict=True)
                    if s == side
                ]
                if not slots or self.proof_mode:
                    strips.append(0)
                    continue
                owners = sum(owner for t, owner in slots)
                on = self.flag()
                conditions = [
                    self.ge(touch, 0),
                    self.ge(owners, 1),
                    self.ge(3 * owners, length - 1),
                ]
                starts = sorted(t for t, owner in slots)
                if len({t % 3 for t in starts}) > 1:
                    first, last = (y, v) if side == "左" else (x, u)
                    span = self.layout.h if side == "左" else self.layout.w
                    for j in range(span - 2):
                        if not any(j <= t + 1 < j + 3 for t in starts):
                            clear = self.flag()
                            self.m.add_max_equality(
                                clear, [self.ge(first, j + 1), self.ge(j + 2, last)]
                            )
                            conditions.append(clear)
                self.m.add_min_equality(on, conditions)
                strips.append(on)

            def reduced(size, cut, amount, maximum):
                if isinstance(cut, int):
                    return size
                value = self.var(0, maximum)
                self.m.add(value == size - amount * cut)
                return value

            for amount in (1, 2):
                if amount == 2 and all(isinstance(z, int) for z in strips):
                    continue
                width = reduced(w, strips[0], amount, self.layout.w)
                height = reduced(h, strips[1], amount, self.layout.h)
                for inventory, W, H in frontier_clauses(totals, amount):
                    terms = [
                        ~self.atleast(z, n)
                        for z, n in zip(self.shape[i], inventory)
                        if n
                    ]
                    if W < self.layout.w:
                        terms.append(self.atleast(width, W + 1))
                    if H < self.layout.h:
                        terms.append(self.atleast(height, H + 1))
                    self.m.add_bool_or(terms)

    def facilities(self):
        self.fixed = [0] * self.K
        self.has_core = [0] * self.K
        self.has_reserve = [0] * self.K
        self.wallcounts = [[] for _ in self.rows]
        facilities = fixtures(self.p)
        for kind, item, (X, Y, w, h) in facilities:
            X -= self.ox
            Y -= self.oy
            owners = []
            for i, (x, y, u, v) in enumerate(self.g.bounds):
                on = self.flag()
                owners.append(on)
                for condition in (x <= X, y <= Y, u >= X + w, v >= Y + h):
                    self.m.add(condition).only_enforce_if(on)
                if kind == "wall":
                    self.wallcounts[i].append(on)
                    self.supply[i][item[2], 20].append(on)
                    self.fixed[i] += 4 * on
                elif kind == "核心":
                    self.has_core[i] = on
                    self.fixed[i] += 81 * on
                    for r in item["出矿"]:
                        self.supply[i][r["矿"], 20].append(r["数"] * on)
                    for tag in demand_rows(item["收货"]):
                        self.demand[i][tag].append(on)
                else:
                    self.has_reserve[i] = on
                    self.fixed[i] += 36 * on
            self.m.add_exactly_one(owners)
        self.boxes = []
        for box in self.p.get("成品箱", []):
            owners = [self.flag() for _ in self.rows]
            self.m.add_exactly_one(owners)
            self.boxes.append(owners)
            for i, on in enumerate(owners):
                self.fixed[i] += 9 * on
                for tag in demand_rows(box["收货"]):
                    self.demand[i][tag].append(on)
        self.fit_walls()
        for kind, box in geometry(self.p):
            if kind in ("协议核心", "禁放区"):
                self.objectlist.append((box[0] - self.ox, box[1] - self.oy, box[2]))

    def span_capacity(self, lo, hi, slots, limit):
        if not slots:
            return 0
        prefix = [0]
        positions = set(slots)
        for t in range(limit):
            prefix.append(prefix[-1] + int(t in positions))

        def rank(pos):
            if isinstance(pos, int):
                return prefix[pos]
            z = self.var(0, len(positions))
            self.m.add_element(pos, prefix, z)
            return z

        return rank(hi) - rank(lo)

    def flow(self):
        from library_soft import literal

        tags = set().union(*(r.keys() for r in self.supply + self.demand))
        tags.update((r["item"], r["rate"]) for r in self.outer)
        self.tags = sorted(tags)
        max_supply = Counter()
        for k, n in self.p["规格"].items():
            max_supply.update({t: v * n for t, v in self.outs[k].items()})
            if "半圈种植" in k:
                max_supply[SPECS[k]["配方"], 10] += 2 * n
        max_supply.update((ore, 20) for _, _, ore in walls(self.p))
        for r in self.p.get("核心", {}).get("出矿", []):
            max_supply[r["矿"], 20] += r["数"]
        for r in self.outer:
            if r["io"] == "进":
                max_supply[r["item"], r["rate"]] += r["n"]

        max_dim = max(self.layout.w, self.layout.h)
        wall_occ = {}
        for axis, side, lim in ((1, "左", self.layout.h), (0, "下", self.layout.w)):
            starts = self.layout.wall_starts[side]
            if starts:
                wall_occ[axis] = [
                    int(any(t <= k <= t + 3 for t in starts)) for k in range(lim + 1)
                ]

        # 对每对 0 <= i < j < m：因 pos[i] < pos[j]，y[i] == v[j] (d == 0) 必不成立，
        # 检查全部其余三个接触方向 d in (1="右", 2="下", 3="左")（注：y[i] < y[j] 时 x[i] == u[j] 即 d=3 可成立）
        for i in range(self.K):
            xi, yi, ui, vi = self.g.bounds[i]
            for j in range(i + 1, self.K):
                xj, yj, uj, vj = self.g.bounds[j]
                pair_adjs = []
                pair_tag_net = Counter()
                for d, lhs, rhs, axis in (
                    (1, ui, xj, 0),
                    (2, vi, yj, 1),
                    (3, xi, uj, 0),
                ):
                    eq_norm = literal(self, lhs - rhs, "eq", 0)
                    tang = 1 - axis
                    lo0 = self.g.extreme(
                        [self.g.bounds[i][tang], self.g.bounds[j][tang]], True
                    )
                    hi0 = self.g.extreme(
                        [self.g.bounds[i][tang + 2], self.g.bounds[j][tang + 2]], False
                    )
                    pos_ov = self.ge(hi0 - lo0, 1)
                    adj = self.flag()
                    self.m.add_min_equality(adj, [eq_norm, pos_ov])
                    self.adjacencies[i, j, d] = adj
                    pair_adjs.append(adj)

                    lo, hi = lo0, hi0
                    if axis in wall_occ:
                        on = self.flag()
                        self.m.add_element(lhs, wall_occ[axis], on)
                        if axis == 1:
                            lo = self.g.extreme([lo, on], True)
                        else:
                            hi = self.g.extreme([hi, self.layout.h - on], False)
                    ov = self.g.extreme([0, hi - lo], True)
                    if self.objectlist:
                        ov = fixture_capacity(
                            self, (lhs, lo, hi), axis, self.objectlist, ov
                        )

                    opp = (d + 2) % 4
                    vs = []
                    for a, b, sa, sb in ((i, j, d, opp), (j, i, opp, d)):
                        for tag in self.tags:
                            ub = min(max_supply[tag], max_dim)
                            z = self.var(0, ub)
                            self.ports[a][tag, sa, "出"].append(z)
                            self.ports[b][tag, sb, "进"].append(z)
                            self.arcs.append((a, b, tag, z))
                            self.dir_arcs.append((i, j, SIDES[d], a, b, tag, z))
                            vs.append(z)
                            pair_tag_net[tag] += z if a == i else -z
                    self.m.add(sum(vs) == 0).only_enforce_if(~adj)
                    self.m.add(sum(vs) <= ov).only_enforce_if(adj)
                self.m.add_at_most_one(pair_adjs)
                self.pair_nets[i, j] = [pair_tag_net[tag] for tag in self.tags]

        if not self.proof_mode:
            by_tag = defaultdict(list)
            for a, b, tag, z in self.arcs:
                by_tag[tag].append((a, b, z))
            for tag, edges in by_tag.items():
                order = [self.var(0, self.K - 1) for _ in self.rows]
                for a, b, z in edges:
                    active = self.ge(z, 1)
                    self.m.add(order[a] + 1 <= order[b]).only_enforce_if(active)

        quotas = defaultdict(list)
        shared = defaultdict(list)
        side_all_slots = defaultdict(set)
        side_all_vars = defaultdict(list)
        for ext_j, r in enumerate(self.outer):
            side = r["side"]
            d = SIDES.index(side)
            slots = tuple(
                r["slots"] if self.proof_mode else side_slots(self.p, side, r["slots"])
            )
            side_all_slots[d].update(slots)
            for i in self.rows:
                touch = self.layout.touch_outer[i][d]
                z = self.var(0, r["n"])
                self.m.add(z == 0).only_enforce_if(~touch)
                self.outer_arcs[i, ext_j] = z
                shared[i, d, slots].append(z)
                side_all_vars[i, d].append(z)
                quotas[ext_j].append(z)
                self.ports[i][(r["item"], r["rate"]), d, r["io"]].append(z)
            self.m.add(sum(quotas[ext_j]) == r["n"])

        for (i, d, slots), vs in shared.items():
            bounds = self.g.bounds[i]
            ax = d % 2
            cap_expr = self.span_capacity(
                bounds[ax],
                bounds[ax + 2],
                slots,
                (self.layout.w, self.layout.h)[ax],
            )
            self.m.add(sum(vs) <= cap_expr)
        for (i, d), vs in side_all_vars.items():
            if len(vs) > 1:
                bounds = self.g.bounds[i]
                ax = d % 2
                union_slots = tuple(sorted(side_all_slots[d]))
                self.m.add(
                    sum(vs)
                    <= self.span_capacity(
                        bounds[ax],
                        bounds[ax + 2],
                        union_slots,
                        (self.layout.w, self.layout.h)[ax],
                    )
                )

        self.cross = sum(z for *_, z in self.arcs)

    def transport(self):
        self.deficits = []
        net_empty = max(0, empty_cells(self.p) - len(self.p["过界带"]))
        self.target = max(12, 95 * net_empty // max(1, body_area(self.p)))
        corridors = []
        for i in self.rows:
            n = sum(self.shape[i])
            pins = self.ports[i]
            total = sum(sum(vs) for vs in pins.values())
            for tag in self.tags:
                net = sum(
                    sum(pins[tag, d, "进"]) - sum(pins[tag, d, "出"]) for d in range(4)
                )
                self.m.add(net + sum(self.supply[i][tag]) == sum(self.demand[i][tag]))
            for d in range(4):
                self.m.add(
                    sum(sum(z) for (_, side, _), z in pins.items() if side == d)
                    <= (self.width[i] if d % 2 == 0 else self.height[i])
                )
            man, corridor, pure = self.flag(), self.flag(), self.flag()
            corridors.append(corridor)
            self.m.add_exactly_one(man, corridor, pure)
            self.m.add(n == 0).only_enforce_if(~man)
            self.m.add(n >= 1 - self.has_core[i]).only_enforce_if(man)
            self.m.add(self.has_core[i] <= man)
            self.m.add(pure <= self.has_reserve[i])
            self.m.add(sum(self.wallcounts[i]) == 0).only_enforce_if(pure)
            self.m.add(
                sum(owners[i] for owners in self.boxes) == 0
            ).only_enforce_if(pure)
            self.m.add(self.width[i] >= 6).only_enforce_if(pure)
            self.m.add(self.height[i] >= 6).only_enforce_if(pure)
            self.m.add(total == 0).only_enforce_if(pure)
            self.m.add(total >= 4).only_enforce_if(corridor)
            self.m.add(
                self.has_reserve[i] + sum(self.wallcounts[i]) == 0
            ).only_enforce_if(corridor)
            self.m.add(self.width[i] >= 2).only_enforce_if(corridor)
            self.m.add(self.height[i] >= 2).only_enforce_if(corridor)
            area = self.g.get(("area", i))
            incoming = sum(sum(vs) for (_, _, io), vs in pins.items() if io == "进")
            self.m.add(
                area - self.fixed[i] + sum(self.wallcounts[i]) - self.body[i]
                >= incoming
            )
            slack = area - self.fixed[i] - self.body[i] - total
            over = self.var(0, 280)
            self.m.add(over >= total - (4 + 2 * n)).only_enforce_if(man)
            self.overloads.append(over)
            di = self.var(0, 70 * 70 + 280)
            if not self.proof_mode:
                self.m.add(
                    100 * (slack + di) >= self.target * self.body[i]
                ).only_enforce_if(man)
            self.deficits.append(di)
        self.m.add(
            sum(corridors)
            <= int(
                count(self.p) >= 5 and "核心" not in self.p and "空地" not in self.p
            )
        )

        self.peak = self.var(0, 70 * 70 + 280)
        self.m.add_max_equality(self.peak, self.deficits)
        # 彻底去掉机身均分惩罚，仅保留跨缝流量、端口过载与局部空间余量亏损
        self.m.minimize(
            500 * self.cross
            + 120 * sum(self.overloads)
            + 350 * self.peak
            + 100 * sum(self.deficits)
        )

    def install_rules(self, rules):
        from library_soft import install

        install(self, rules)

    def leaf_decisions(self, i):
        boxes = defaultdict(list)
        for spec, owners in zip(self.p.get("成品箱", []), self.boxes, strict=True):
            boxes[digest(spec)].append(owners[i])
        pair_terms = [
            expr
            for j in range(i + 1, self.K)
            for expr in self.pair_nets[i, j]
        ]
        return [
            *self.counts[i].values(),
            *(sum(group) for group in boxes.values()),
            *pair_terms,
            *(z for (a, _), z in sorted(self.outer_arcs.items()) if a == i),
        ]

    def proof_blocks(self, solver):
        blocks = []
        for i, bounds in enumerate(self.g.bounds):
            x, y, u, v = map(solver.value, bounds)
            q = child_contract(self.p, [x + self.ox, y + self.oy, u - x, v - y])
            q["规格"] = {
                k: solver.value(z) for k, z in self.counts[i].items() if solver.value(z)
            }
            for (tag, side, io), arcs in self.ports[i].items():
                q["过界带"].extend(
                    dict(边=SIDES[side], 向=io, 货=tag[0], 速=tag[1])
                    for _ in range(solver.value(sum(arcs)))
                )
            blocks.append(q)
        return blocks

    def plan(self, solver):
        V = solver.value
        qs = []
        local_boxes = []
        for i, bounds in enumerate(self.g.bounds):
            x, y, u, v = map(V, bounds)
            local_boxes.append([x, y, u, v])
            q = child_contract(self.p, [x + self.ox, y + self.oy, u - x, v - y])
            q["规格"] = {k: V(z) for k, z in self.counts[i].items() if V(z)}
            for box, owners in zip(self.p.get("成品箱", []), self.boxes):
                if V(owners[i]):
                    q.setdefault("成品箱", []).append(box)
            qs.append(q)
        _, actual = arcs_for(qs, self.p, self.outer)
        seg = [[] for _ in qs]
        emitted = [
            (
                (i, ext_j, "outer"),
                None,
                (self.outer[ext_j]["item"], self.outer[ext_j]["rate"]),
                z,
            )
            for (i, ext_j), z in sorted(self.outer_arcs.items())
        ]
        for i, j, s_i, a, b, tag, z in self.dir_arcs:
            emitted.append(((i, j, s_i), (a, b), tag, z))

        import networkx as nx

        amount = [V(z) for _, _, _, z in emitted]
        for tag in self.tags:
            graph = nx.DiGraph()
            for idx, (_, pair, t, _) in enumerate(emitted):
                if t == tag and pair and amount[idx]:
                    graph.add_edge(*pair, idx=idx)
            while not nx.is_directed_acyclic_graph(graph):
                ring = nx.find_cycle(graph)
                ids = [graph[a][b]["idx"] for a, b in ring]
                n = min(amount[idx] for idx in ids)
                for pair, idx in zip(ring, ids):
                    amount[idx] -= n
                    if not amount[idx]:
                        graph.remove_edge(*pair)
        for (key, pair, t, _), n in zip(emitted, amount):
            if not n:
                continue
            i, j, s = key
            slots = actual[key]
            if pair is None:
                r = self.outer[j]
                entries = [(i, r["side"], r["io"], slots, None, j)]
            else:
                a, b = pair
                entries = [
                    (
                        idx,
                        s if idx == i else SIDES[(SIDES.index(s) + 2) % 4],
                        "出" if idx == a else "进",
                        slots[int(idx != i)],
                        b if idx == a else a,
                        None,
                    )
                    for idx in (a, b)
                ]
            for idx, side, io, ss, peer, ext in entries:
                qs[idx]["过界带"].extend(
                    dict(边=side, 向=io, 货=t[0], 速=t[1]) for _ in range(n)
                )
                seg[idx].append(
                    dict(
                        side=side,
                        io=io,
                        item=t[0],
                        rate=t[1],
                        n=n,
                        slots=ss,
                        peer=peer,
                        outer=ext,
                    )
                )
        for q in qs:
            validate_contract(q)
            leaf_kind(q)
        used = sum(n for (_, pair, _, _), n in zip(emitted, amount) if pair)
        tiling = classify_tiling(self.p["框"], [q["框"] for q in qs])
        return dict(
            blocks=qs,
            segments=seg,
            cross=used,
            target_pct=self.target,
            m=self.K,
            cap=self.cap,
            tiling=tiling,
            topology=f"{self.K}块/{tiling}",
            local_boxes=local_boxes,
            knives=local_boxes,
            raw=[[V(z) for z in self.leaf_decisions(i)] for i in self.rows],
        )


def leaf_kind(q):
    n = count(q)
    w, h = q["框"][2:]
    shapes = Counter()
    for k, v in q["规格"].items():
        shapes[SHAPE[k]] += v
    from pretable import blocked

    if blocked([shapes[t] for t in range(3)], w, h):
        raise ValueError("制造叶落入严格预证包络")
    if "核心" in q:
        if 0 <= n <= 2 and shapes[0] == n:
            return "核心"
        return "含核心的子树"
    if "空地" in q and min(w, h) >= 6 and n == 0 and not q["过界带"]:
        return "空块"
    if (
        min(w, h) >= 2
        and n == 0
        and not any(k in q for k in ("空地", "墙口"))
        and len(q["过界带"]) >= 4
    ):
        return "走廊"
    if n >= 1:
        return "制造"
    raise ValueError("叶台数、设施或走廊最低流量不合")


def soft_solve(model, end, seed, workers, first=False):
    begin = monotonic()
    solver = cp.CpSolver()
    solver.parameters.random_seed = seed
    solver.parameters.num_workers = workers
    solver.parameters.cp_model_probing_level = 0
    solver.parameters.stop_after_first_solution = first
    if end <= begin:
        return solver, "UNKNOWN"
    solver.parameters.max_time_in_seconds = end - begin
    status = solver.solve(model)
    if status == cp.MODEL_INVALID:
        raise ValueError(model.validate())
    return solver, solver.status_name(status)


def add_geometry_hints(joint, boxes):
    if not boxes:
        return
    for i, (x, y, u, v) in enumerate(boxes):
        for var, val in zip(joint.layout.rects[i], (x, y, u, v)):
            joint.m.add_hint(var, val)
        joint.m.add_hint(joint.layout.widths[i], u - x)
        joint.m.add_hint(joint.layout.heights[i], v - y)
        joint.m.add_hint(joint.layout.areas[i], (u - x) * (v - y))


def separate(
    parent,
    outer,
    pool,
    local,
    active,
    choice,
    seed,
    end,
    workers,
    proof_mode=False,
    region_rules=(),
):
    """在滑块天花板 cap 与子块数 m 下求解 FreeRectSplit，带 0.01s 惰性永久割与大区割分离。"""
    from district import district_hits
    from library_soft import install

    if proof_mode and (local or region_rules):
        raise ValueError("严格证明模式只允许已溯源永久叶割")
    start = monotonic()
    m, cap = choice
    initial = pool.preload(parent, active)
    joint = FreeRectSplit(parent, outer, m, cap, initial.values(), local, proof_mode)
    if proof_mode:
        joint.m.clear_objective()
    else:
        hulls = [
            (x - joint.ox, y - joint.oy, w, h)
            for _, _, (x, y, w, h) in fixtures(parent)
        ]
        allow_corridor = (
            count(parent) >= 5 and "核心" not in parent and "空地" not in parent
        )
        hinted = sample_free(
            joint.layout.w,
            joint.layout.h,
            m,
            seed,
            hulls,
            min_dim=2 if allow_corridor else 3,
        )
        add_geometry_hints(joint, hinted)

    installed = set(initial)
    district_installed = set()
    rounds = []
    solve_start = monotonic()
    record = dict(
        m=m,
        cap=cap,
        method=f"自由{m}块(C={cap})",
        local=len(local),
        clean=not local,
        workers=workers,
        build=solve_start - start,
        preloaded=len(initial),
        pool=len(pool.rules),
        rounds=rounds,
    )
    plan = None
    first_budget = 0.85 if m <= 2 else (1.10 if m <= 4 else 1.35)
    until = min(end, solve_start + first_budget)
    for iteration in range(9):
        solver, status = soft_solve(joint.m, until, seed, workers, first=proof_mode)
        trial = dict(
            status=status,
            budget=max(0, until - solve_start),
            solve=monotonic() - solve_start,
        )
        rounds.append(trial)
        if status not in OK:
            break
        if proof_mode:
            candidate = dict(blocks=joint.proof_blocks(solver))
        else:
            try:
                candidate = joint.plan(solver)
            except ValueError as exc:
                if str(exc) != "叶台数、设施或走廊最低流量不合":
                    raise
                status = "去环后走廊流量不足"
                break
        tick = monotonic()
        violated = set(key for _, key in pool.violations(candidate["blocks"]))
        hits = list(district_hits(region_rules, candidate["blocks"]))
        trial.update(
            check=monotonic() - tick,
            violated=sorted(violated),
            region_hits=[(i, c["kind"], digest(r)) for i, c, r in hits],
        )
        if not violated and not hits:
            candidate["objective"] = solver.objective_value
            plan = candidate
            break
        active.update(violated)
        new = sorted(violated - installed)
        pending = [
            (i, c, r)
            for i, c, r in hits
            if (i, c["kind"], digest(r)) not in district_installed
        ]
        if iteration == 8 or not (new or pending) or monotonic() >= end:
            status = "UNKNOWN"
            break
        install(joint, [pool.rules[key] for key in new])
        installed.update(new)
        for i, c, r in pending:
            if c["kind"] == "pack":
                install(joint, [c["rule"]])
            else:
                joint.install_district(i, r)
            district_installed.add((i, c["kind"], digest(r)))
        joint.m.clear_hints()
        prev_boxes = [
            tuple(solver.value(z) for z in joint.layout.rects[i]) for i in joint.rows
        ]
        add_geometry_hints(joint, prev_boxes)
        solve_start = monotonic()
        until = min(end, solve_start + 0.50)
    record.update(
        installed=sorted(installed),
        status=status,
        tiling=plan.get("tiling") if plan else None,
        cross=plan.get("cross") if plan else None,
        seconds=monotonic() - start,
    )
    return plan, record
