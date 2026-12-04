"""枚举直接给坐标的长方形覆盖。独立核对覆盖；三种机身的放置表按需计算。"""

from functools import lru_cache
from math import ceil
import time

from ortools.sat.python import cp_model as cp
from contracts import SIZES3, edge


def layouts(frame, n, threshold):
    x, y, w, h = frame
    target = min(8, max(2, ceil(n / threshold)))

    def stripes(parts, length, delta):
        return [
            0,
            *(
                i * length // parts + (delta if i % 2 else -delta)
                for i in range(1, parts)
            ),
            length,
        ]

    entries = []

    def add(rs):
        if len(rs) < 2 or any(min(a, b) < 2 for i, j, a, b in rs):
            return
        rects = tuple(sorted((x + i, y + j, a, b) for i, j, a, b in rs))
        if rects not in seen:
            seen.add(rects)
            entries.append(rects)

    seen = set()
    order = sorted(range(2, 9), key=lambda k: abs(k - target))
    for delta in (0, 1, -1, 2, -2):
        for k in order:
            for swap in (False, True):
                a, b = (h, w) if swap else (w, h)

                def put(rs):
                    add([(j, i, t, s) for i, j, s, t in rs] if swap else rs)

                # Tier widths can differ, so T-junctions need no inserted corridors.
                for rows in sorted(
                    range(1, k + 1), key=lambda r: abs(r - (k * b / a) ** 0.5)
                ):
                    ys = stripes(rows, b, delta)
                    rs = []
                    for row in range(rows):
                        cols = k // rows + int(row < k % rows)
                        xs = stripes(cols, a, delta if row % 2 == 0 else -delta)
                        rs.extend(
                            (i, ys[row], j - i, ys[row + 1] - ys[row])
                            for i, j in zip(xs, xs[1:])
                        )
                    put(rs)
                if k == 5:
                    i, j = a // 3 + delta, 2 * a // 3 + delta
                    u, v = b // 3 - delta, 2 * b // 3 - delta
                    put(
                        [
                            (0, 0, j, u),
                            (j, 0, a - j, v),
                            (i, v, a - i, b - v),
                            (0, u, i, b - u),
                            (i, u, j - i, v - u),
                        ]
                    )
    return entries


def check_cover(frame, rects):
    x, y, w, h = frame
    assert 2 <= len(rects) <= 8 and sum(a * b for _, _, a, b in rects) == w * h
    for i, (j, k, a, b) in enumerate(rects):
        assert a > 0 and b > 0 and x <= j <= x + w - a and y <= k <= y + h - b
        for s, t, c, d in rects[:i]:
            assert j + a <= s or s + c <= j or k + b <= t or t + d <= k


@lru_cache(maxsize=30000)
def pack(w, h, counts, seconds):
    # A row construction is a positive certificate. Failing that, solve the
    # pure rectangle packing problem. UNKNOWN never enters the negative table.
    for W, H in ((w, h), (h, w)):
        for long_turn in (False, True):
            dims = [(b, a) if long_turn and a != b else (a, b) for a, b in SIZES3]
            ordered = sorted(zip(dims, counts), key=lambda t: -t[0][1])
            rows = []
            for (a, b), n in ordered:
                for _ in range(n):
                    for j, (used, height) in enumerate(rows):
                        if b <= height and used + a <= W:
                            rows[j] = (used + a, height)
                            break
                    else:
                        rows.append((a, b))
            if all(used <= W for used, _ in rows) and sum(ht for _, ht in rows) <= H:
                return "摆出"
    m = cp.CpModel()
    xs, ys = [], []
    for (a, b), n in zip(SIZES3, counts):
        last = None
        for _ in range(n):
            X = m.new_int_var(0, w, "")
            Y = m.new_int_var(0, h, "")
            if a != b:
                turn = m.new_bool_var("")
                A = a + (b - a) * turn
                B = b + (a - b) * turn
            else:
                A = a
                B = b
            ex = m.new_int_var(0, w, "")
            ey = m.new_int_var(0, h, "")
            xs.append(m.new_interval_var(X, A, ex, ""))
            ys.append(m.new_interval_var(Y, B, ey, ""))
            pos = Y * w + X
            if last is not None:
                m.add(last < pos)
            last = pos
    m.add_no_overlap_2d(xs, ys)
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = seconds
    st = s.solve(m)
    if st == cp.INFEASIBLE:
        return "证无解"
    if st in (cp.OPTIMAL, cp.FEASIBLE):
        return "摆出"
    return "超时"


def compatible_layouts(p, n, threshold, movable=False):
    x, y, w, h = p["框"]
    forbidden = [set(), set()]
    for wall in p.get("墙口", []):
        axis = int(wall["边"] == "左")
        for k in range(wall["数"]):
            t = wall["起"] + 3 * k + (x, y)[axis]
            forbidden[axis].update([t + 1, t + 2])
    seen = set()
    for rects in layouts(p["框"], n, threshold):
        maps = []
        for axis, start, end in ((0, x, x + w), (1, y, y + h)):
            vals = sorted(
                {r[axis] for r in rects} | {r[axis] + r[axis + 2] for r in rects}
            )
            allowed = [i for i in range(start + 1, end) if i not in forbidden[axis]]
            maps.append(
                {
                    v: (
                        v
                        if v in (start, end) or v not in forbidden[axis] or not allowed
                        else min(allowed, key=lambda i: (abs(i - v), i))
                    )
                    for v in vals
                }
            )
        X, Y = maps
        rs = tuple(
            (X[i], Y[j], X[i + a] - X[i], Y[j + b] - Y[j]) for i, j, a, b in rects
        )
        if rs in seen or any(min(a, b) < 2 for _, _, a, b in rs):
            continue
        seen.add(rs)
        check_cover(p["框"], rs)
        fixed = (
            []
            if movable
            else [
                (p[k]["位置"] if k == "核心" else p[k], s)
                for k, s in (("核心", 9), ("空地", 6))
                if k in p
            ]
        )
        if all(
            any(
                i <= pt[0] <= i + a - s and j <= pt[1] <= j + b - s for i, j, a, b in rs
            )
            for pt, s in fixed
        ):
            yield rs


def every_cover(frame, checkpoints=False):
    """以第一个未覆盖格为新矩形左上角，每张无序矩形覆盖恰有一种生成次序。"""
    x, y, w, h = frame
    full = (1 << w) - 1
    rows = [0] * h
    chosen = []
    visited = 0

    def extend():
        nonlocal visited
        visited += 1
        if checkpoints and visited % 512 == 0:
            yield ()
        j = next((k for k, row in enumerate(rows) if row != full), h)
        if j == h:
            if len(chosen) >= 2:
                yield tuple(sorted(chosen))
            return
        if len(chosen) == 8:
            return
        empty = full ^ rows[j]
        i = (empty & -empty).bit_length() - 1
        maxw = w - i
        # Last tile is uniquely determined by the remaining region.
        if len(chosen) == 7:
            band = empty
            if ((band >> i) + 1) & (band >> i):
                return
            b = 0
            while j + b < h and full ^ rows[j + b] == band:
                b += 1
            if any(row != full for row in rows[j + b :]):
                return
            yield tuple(sorted([*chosen, (x + i, y + j, band.bit_count(), b)]))
            return
        for b in range(1, h - j + 1):
            available = (full ^ rows[j + b - 1]) >> i
            span = ((available + 1) & ~available).bit_length() - 1
            maxw = min(maxw, span)
            if not maxw:
                break
            for a in range(maxw, 0, -1):
                bits = ((1 << a) - 1) << i
                for k in range(j, j + b):
                    rows[k] |= bits
                chosen.append((x + i, y + j, a, b))
                yield from extend()
                chosen.pop()
                for k in range(j, j + b):
                    rows[k] ^= bits

    yield from extend()


class Covers:
    def __init__(self, p, n, threshold, movable, complete):
        self.items = list(compatible_layouts(p, n, threshold, movable))
        self.initial = set(self.items)
        self.done = not complete
        self.generator = every_cover(p["框"], checkpoints=True)
        self.walls = []
        for r in p.get("墙口", []):
            side = r["边"]
            for j in range(r["数"]):
                self.walls.append(
                    (
                        edge(p["框"], side, r["起"] + 3 * j),
                        (1, 3) if side == "左" else (3, 1),
                    )
                )
        self.fixed = self.walls.copy()
        if not movable:
            if "核心" in p:
                self.fixed.append((p["核心"]["位置"], (9, 9)))
            if "空地" in p:
                self.fixed.append((p["空地"], (6, 6)))

    def get(self, index, deadline):
        while (
            not self.done and index >= len(self.items) and time.monotonic() < deadline
        ):
            r = next(self.generator, None)
            if r is None:
                self.done = True
                break
            if not r or r in self.initial:
                continue
            if all(
                any(x <= i <= x + w - a and y <= j <= y + h - b for x, y, w, h in r)
                for (i, j), (a, b) in self.fixed
            ):
                self.items.append(r)
        if index < len(self.items):
            return self.items[index]
        return None
