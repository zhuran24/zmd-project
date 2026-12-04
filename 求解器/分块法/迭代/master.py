"""一张覆盖上的可行性主问题。覆盖是外层离散变量，各轮重新求整套赋值。"""

from collections import Counter, defaultdict
from math import ceil

from ortools.sat.python import cp_model as cp
from contracts import (
    SIZES3,
    SHAPE,
    SPECS,
    SIDES,
    edge,
    rect_cells,
    slot_at,
    normalized,
    loads,
    demand_rows,
    validate_contract,
)


def contained(frame, point, size):
    x, y, w, h = frame
    return all(a <= b <= a + c - d for a, b, c, d in zip((x, y), point, (w, h), size))


def boundary(frame, rects):
    X, Y, W, H = frame
    for i, (x, y, w, h) in enumerate(rects):
        for side, on, lo, hi in (
            ("上", y == Y, x, x + w),
            ("下", y + h == Y + H, x, x + w),
            ("左", x == X, y, y + h),
            ("右", x + w == X + W, y, y + h),
        ):
            if on:
                yield [(i, side)], lo, hi
        for j, (a, b, c, d) in enumerate(rects[:i]):
            if x + w == a or a + c == x:
                s, t = ("右", "左") if x + w == a else ("左", "右")
                lo, hi = max(y, b), min(y + h, b + d)
            elif y + h == b or b + d == y:
                s, t = ("下", "上") if y + h == b else ("上", "下")
                lo, hi = max(x, a), min(x + w, a + c)
            else:
                continue
            if lo < hi:
                yield [(i, s), (j, t)], lo, hi


class Master:
    def __init__(
        self,
        p,
        rects,
        movable,
        threshold,
        cap=0,
        slot_policy="packed",
        one_way_tag=False,
        spread_outer=False,
    ):
        self.p = p
        self.rs = rects
        self.slot_policy = slot_policy
        self.one_way_tag = one_way_tag
        self.spread_outer = spread_outer
        self.outer_slots = defaultdict(list)
        self.m = m = cp.CpModel()
        K = len(rects)
        self.counts = [{} for _ in rects]
        self.balance = [defaultdict(list) for _ in rects]
        self.sinks = [[] for _ in rects]
        self.demand = [defaultdict(list) for _ in rects]
        self.inputs = [[] for _ in rects]
        self.fixed = [[] for _ in rects]
        self.pins = [defaultdict(list) for _ in rects]
        self.boxes = [[] for _ in rects]
        self.walls = [[] for _ in rects]
        self.feeds = [set() for _ in rects]
        self.objects = [{} for _ in rects]
        self.intervals = [([], []) for _ in rects]
        self.parent_counts = defaultdict(list)
        self.supply = Counter()
        self.shapes = []
        for name, n in p["规格"].items():
            vs = []
            for i in range(K):
                v = self.var(0, n)
                vs.append(v)
                self.counts[i][name] = v
                for tag in loads(SPECS[name]["进货"]):
                    self.consume(i, tag, v)
                for tag in loads(SPECS[name]["出货"]):
                    self.term(i, tag, v)
                if "半圈种植" in name:
                    item = SPECS[name]["配方"]
                    half = self.var(0, n)
                    m.add(half <= v)
                    self.term(i, (item, 20), -half)
                    self.term(i, (item, 10), 2 * half)
            m.add(sum(vs) == n)
            for tag in loads(SPECS[name]["出货"]):
                self.supply[tag] += n
            if "半圈种植" in name:
                self.supply[SPECS[name]["配方"], 10] += 2 * n
        for r in p["过界带"]:
            if r["向"] == "进":
                self.supply[r["货"], r["速"]] += 1
        self.facilities(movable)
        self.flow()
        if spread_outer:
            totals = Counter(r["边"] for r in p["过界带"])
            for side, slots in self.outer_slots.items():
                gap = p["框"][3 if side in "左右" else 2] // totals[side]
                if gap > 1:
                    m.add_no_overlap(
                        [
                            m.new_optional_fixed_size_interval_var(pos, gap, on, "")
                            for pos, on in slots
                        ]
                    )
        for i, rs in enumerate(rects):
            for terms in self.balance[i].values():
                m.add(sum(terms) == 0)
            # The strictly smaller rectangle already guarantees descent.
            n = sum(self.counts[i].values())
            if cap:
                m.add(n < sum(p["规格"].values()))
                m.add(n <= max(threshold, ceil(sum(p["规格"].values()) * cap / K)))
            sc = [
                sum(v for k, v in self.counts[i].items() if SHAPE[k] == j)
                for j in range(3)
            ]
            self.shapes.append(sc)
            w, h = rs[2:]
            for (a, b), count in zip(SIZES3, sc):
                # All manufacturing specs need an in-frame receiving cell on
                # the opposite face. For 6x4 the ports are on the long sides.
                if not ((w >= a and h >= b + 1) or (h >= a and w >= b + 1)):
                    m.add(count == 0)
                if a == b:
                    m.add(count <= (w // a) * (h // a))
            machine = sum(a * b * c for (a, b), c in zip(SIZES3, sc))
            boxes = sum(self.boxes[i])
            powered = self.bool_ge(n + boxes, 1)
            poles = self.var(0, max(1, ceil(sum(p["规格"].values()) / threshold)))
            m.add(poles >= powered)
            m.add(threshold * poles >= n)
            incoming = sum(self.inputs[i])
            sinks = sum(self.sinks[i])
            avail = w * h - machine - 9 * boxes - sum(self.fixed[i]) - 4 * poles
            m.add(avail >= len(self.feeds[i]))
            m.add(avail >= incoming)
            m.add(2 * (avail - incoming) >= sinks - incoming)
            shared = self.shared_ports(i)
            self.transport_floor(i, w, h, avail, incoming, sinks, shared)
            ix, iy = self.intervals[i]
            if ix:
                m.add_no_overlap_2d(ix, iy)

    def var(self, a, b):
        return self.m.new_int_var(a, b, "")

    def term(self, i, tag, v):
        self.balance[i][tag].append(v)

    def consume(self, i, tag, v):
        self.term(i, tag, -v)
        self.sinks[i].append(v)
        self.demand[i][tag].append(v)

    def shared_ports(self, i):
        """同一格面只许一个口。两面共格必须是同货同速的一进一出。"""
        rect = self.rs[i]
        faces = defaultdict(list)
        groups = defaultdict(list)
        tags = {}
        for (side, io, item, speed), runs in self.pins[i].items():
            tag = tags.setdefault((item, speed), len(tags) + 1)
            groups[side].append((io, tag, runs))
        for side in groups:
            axis = int(side in "左右")
            for t in range(rect[axis + 2]):
                faces[edge(rect, side, t)].append((side, t + rect[axis]))

        shared = []
        for sides in faces.values():
            if len(sides) < 2:
                continue
            counts = {"进": [], "出": []}
            labels = {"进": [], "出": []}
            for side, t in sides:
                # Consecutive packed runs share a boundary comparison.
                before = {}
                def started(pos):
                    if isinstance(pos, int):
                        return int(pos <= t)
                    if id(pos) not in before:
                        before[id(pos)] = self.bool_ge(t - pos, 0)
                    return before[id(pos)]
                for io, tag, runs in groups[side]:
                    active = sum(started(lo) - started(hi) for _, lo, hi in runs)
                    counts[io].append(active)
                    labels[io].append(tag * active)
            inc, out = sum(counts["进"]), sum(counts["出"])
            self.m.add(inc <= 1)
            self.m.add(out <= 1)
            both = self.bool_ge(inc + out, 2)
            self.m.add(sum(labels["进"]) == sum(labels["出"])).only_enforce_if(both)
            shared.append(both)
        return sum(shared)

    def transport_floor(self, i, w, h, available, inputs, sinks, shared):
        """中转线在不同格的两个端点各占一格，共用的端点只计一次。"""
        group = {
            (side, io, item, q): sum(v for v, _, _ in runs)
            for (side, io, item, q), runs in self.pins[i].items()
        }
        tags = {g[2:] for g in group}
        through = []
        middle = []
        for item, q in sorted(tags):
            receives = [group.get((s, "进", item, q), 0) for s in SIDES]
            sends = [group.get((s, "出", item, q), 0) for s in SIDES]
            demand = sum(self.demand[i][item, q])
            n = self.var(0, 2 * (w + h))
            self.m.add(n >= sum(receives) - demand)
            through.append(n)
            for j, load in enumerate(receives):
                if isinstance(load, int) and load == 0:
                    continue
                distance = (w if j % 2 else h) - 2
                if distance <= 0:
                    continue
                opposite = (j + 2) % 4
                required = self.var(0, 2 * (w + h))
                self.m.add(
                    required
                    >= load - demand - sum(sends[:opposite] + sends[opposite + 1 :])
                )
                middle.append(distance * required)
        # At least sinks - (inputs - through) lines join two local facilities.
        self.m.add(2 * available >= 2 * (inputs + sum(through) - shared) + sum(middle))
        self.m.add(
            2 * available
            >= 2 * (inputs + sum(through) - shared) + sum(middle) + sinks - inputs + sum(through)
        )

    def test(self, expr, op, b):
        if isinstance(expr, int):
            return int(expr == b if op == "=" else expr >= b)
        # OR-Tools linear expressions are not hashable by semantic equality.
        z = self.m.new_bool_var("")
        if op == "=":
            self.m.add(expr == b).only_enforce_if(z)
            self.m.add(expr != b).only_enforce_if(~z)
        else:
            self.m.add(expr >= b).only_enforce_if(z)
            self.m.add(expr < b).only_enforce_if(~z)
        return z

    def bool_ge(self, expr, b):
        return self.test(expr, ">=", b)

    def interval(self, i, X, Y, w, h, flag):
        for group, v, size in zip(self.intervals[i], (X, Y), (w, h)):
            group.append(self.m.new_optional_fixed_size_interval_var(v, size, flag, ""))

    def facilities(self, movable):
        p = self.p
        m = self.m
        iron = []
        for wall in p.get("墙口", []):
            side = wall["边"]
            for j in range(wall["数"]):
                pt = edge(p["框"], side, wall["起"] + 3 * j)
                size = (1, 3) if side == "左" else (3, 1)
                (i,) = [k for k, r in enumerate(self.rs) if contained(r, pt, size)]
                ore = m.new_bool_var("") if movable else int(wall["矿"] == "蓝铁矿")
                iron.append(ore)
                self.term(i, ("蓝铁矿", 20), ore)
                self.term(i, ("源矿", 20), 1 - ore)
                self.fixed[i].append(3)
                self.interval(i, *pt, *size, 1)
                self.walls[i].append((side, slot_at(self.rs[i], side, pt), ore))
                mouth = (
                    (pt[0] + 1, pt[1] + 1) if side == "左" else (pt[0] + 1, pt[1] - 1)
                )
                if not contained(self.rs[i], mouth, (1, 1)):
                    m.add(False)
                self.feeds[i].add(mouth)
        # Transport may share a bridge here, so reserve each distinct cell once.
        for i, feeds in enumerate(self.feeds):
            for pt in sorted(feeds):
                self.interval(i, *pt, 1, 1, 1)
        blue = sum(w["数"] for w in p.get("墙口", []) if w["矿"] == "蓝铁矿")
        m.add(sum(iron) == blue)
        self.supply["蓝铁矿", 20] += blue
        self.supply["源矿", 20] += len(iron) - blue
        for field, size in (("核心", 9), ("空地", 6)):
            if field not in p:
                continue
            flags = []
            pos = p[field]["位置"] if field == "核心" else p[field]
            for i, (x, y, w, h) in enumerate(self.rs):
                if movable:
                    if min(w, h) < size:
                        continue
                    z = m.new_bool_var("")
                    X = self.var(x, x + w - size)
                    Y = self.var(y, y + h - size)
                elif contained(self.rs[i], pos, (size, size)):
                    z = 1
                    X, Y = pos
                else:
                    continue
                flags.append(z)
                self.objects[i][field] = (z, X, Y)
                self.interval(i, X, Y, size, size, z)
                self.fixed[i].append(z * size * size)
                if field == "核心":
                    for row in p[field]["出矿"]:
                        self.term(i, (row["矿"], 20), z * row["数"])
                    for tag in demand_rows(p[field]["收货"]):
                        self.consume(i, tag, z)
                    # No direct output for a core. A core using all six outputs
                    # requires one in-frame transport row on both faces of its axis.
                    if sum(r["数"] for r in p[field]["出矿"]) == 6:
                        axis = m.new_bool_var("")
                        options = [
                            p[field].get("出矿轴"),
                            *(r.get("边") for r in p[field]["出矿"]),
                        ]
                        if any(s in ("上下", "上", "下") for s in options):
                            m.add(axis == 1)
                        if any(s in ("左右", "左", "右") for s in options):
                            m.add(axis == 0)
                        for cond, v, lo, hi in [
                            (axis, Y, y, y + h),
                            (~axis, X, x, x + w),
                        ]:
                            m.add(v > lo).only_enforce_if([z, cond])
                            m.add(v + 9 < hi).only_enforce_if([z, cond])
            m.add(sum(flags) == 1)
        for row in p.get("核心", {}).get("出矿", []):
            self.supply[row["矿"], 20] += row["数"]
        for box in p.get("成品箱", []):
            zs = [m.new_bool_var("") for _ in self.rs]
            m.add(sum(zs) == 1)
            for i, z in enumerate(zs):
                self.boxes[i].append(z)
                for tag in demand_rows(box["收货"]):
                    self.consume(i, tag, z)

    def register(self, i, side, io, tag, count, start, end):
        self.term(i, tag, count if io == "进" else -count)
        if io == "进":
            self.inputs[i].append(count)
        self.pins[i][(side, io, *tag)].append((count, start, end))

    def flow(self):
        p = self.p
        m = self.m
        outside = Counter(
            (r["边"], r["向"], r["货"], r["速"]) for r in p["过界带"] if "格" not in r
        )
        fixed = defaultdict(list)
        for r in p["过界带"]:
            if "格" in r:
                axis = int(r["边"] in "左右")
                fixed[r["边"]].append((p["框"][axis] + r["格"], r))
        for faces, lo, hi in boundary(p["框"], self.rs):
            i, side = faces[0]
            axis = int(side in "左右")
            groups = []
            singles = []
            if len(faces) == 1:
                for t, r in fixed[side]:
                    if lo <= t < hi:
                        tg = (r["货"], r["速"])
                        io = r["向"]
                        singles.append((t, r))
                        self.register(i, side, io, tg, 1, t, t + 1)
                for (s, io, item, q), n in outside.items():
                    if s != side:
                        continue
                    v = self.var(0, min(n, hi - lo))
                    self.parent_counts[s, io, item, q].append(v)
                    groups.append((v, (item, q), [io]))
            else:
                for tag, n in sorted(self.supply.items()):
                    if not n:
                        continue
                    cap = min(n, hi - lo) if self.one_way_tag else hi - lo
                    ab = self.var(0, cap)
                    ba = self.var(0, cap)
                    if self.one_way_tag:
                        sign = m.new_bool_var("")
                        m.add(ab == 0).only_enforce_if(sign)
                        m.add(ba == 0).only_enforce_if(~sign)
                    groups.extend([(ab, tag, ["出", "进"]), (ba, tag, ["进", "出"])])
            if len({t for t, _ in singles}) != len(singles):
                m.add(False)
            if self.slot_policy == "free":
                self.free_slots(faces, lo, hi, groups, singles)
                continue
            length = sum(g[0] for g in groups)
            start = self.var(lo, hi) if groups else lo
            m.add(start + length <= hi)
            # External contracts can have isolated fixed slots in addition to a
            # compact group. Enforce disjointness only for positive-length runs.
            active = self.bool_ge(length, 1)
            for t, _ in singles:
                m.add_bool_or(
                    [self.bool_ge(start, t + 1), self.bool_ge(t - start - length, 0)]
                ).only_enforce_if(active)
            current = start
            for v, tag, ios in groups:
                end = self.var(lo, hi)
                m.add(end == current + v)
                for (j, s), io in zip(faces, ios):
                    self.register(j, s, io, tag, v, current, end)
                current = end
            if not groups and not singles:
                continue
            for j, s in faces:
                f = self.rs[j]
                # Block both fixed and variable facilities on boundary lanes.
                for wallside, offset, _ in self.walls[j]:
                    pos = edge(f, wallside, offset)
                    dim = (1, 3) if wallside == "左" else (3, 1)
                    for cell in rect_cells([*pos, *dim]):
                        t = cell[axis]
                        if lo <= t < hi and edge(f, s, t - f[axis]) == cell:
                            if any(a == t for a, _ in singles):
                                m.add(False)
                            if groups:
                                m.add_bool_or(
                                    [
                                        self.bool_ge(start, t + 1),
                                        self.bool_ge(t - start - length, 0),
                                    ]
                                ).only_enforce_if(active)
                if self.objects[j]:
                    # Facilities can be interior; avoid a whole occupied seam
                    # interval with a single disjunction per rectangle.
                    for field, (z, X, Y) in self.objects[j].items():
                        size = 9 if field == "核心" else 6
                        tang = (X, Y)[axis]
                        norm = (X, Y)[1 - axis]
                        line = edge(f, s, 0)[1 - axis]
                        for begin, finish, gate in [
                            (start, start + length, active),
                            *((t, t + 1, 1) for t, _ in singles),
                        ]:
                            m.add_bool_or(
                                [
                                    self.bool_ge(norm, line + 1),
                                    self.bool_ge(line - norm, size),
                                    self.bool_ge(begin - tang, size),
                                    self.bool_ge(tang - finish, 0),
                                ]
                            ).only_enforce_if([z, gate])
        for k, n in outside.items():
            m.add(sum(self.parent_counts[k]) == n)

    def free_slots(self, faces, lo, hi, groups, singles):
        fixed = [(t, 1) for t, _ in singles]
        intervals = [self.m.new_fixed_size_interval_var(t, 1, "") for t, _ in singles]
        slots = list(fixed)
        for count, tag, ios in groups:
            maximum = min(hi - lo, max(count.proto.domain))
            last = None
            for j in range(maximum):
                on = self.bool_ge(count, j + 1)
                pos = self.var(lo, hi - 1)
                if last is not None:
                    self.m.add(pos > last).only_enforce_if(on)
                last = pos
                intervals.append(
                    self.m.new_optional_fixed_size_interval_var(pos, 1, on, "")
                )
                slots.append((pos, on))
                for (i, side), io in zip(faces, ios):
                    self.register(i, side, io, tag, on, pos, pos + on)
        self.m.add_no_overlap(intervals)
        if self.spread_outer and len(faces) == 1 and slots:
            self.outer_slots[faces[0][1]].extend(slots)
        for i, s in faces:
            rect = self.rs[i]
            axis = int(s in "左右")
            for pos, on in slots:
                for wallside, offset, _ in self.walls[i]:
                    pt = edge(rect, wallside, offset)
                    dim = (1, 3) if wallside == "左" else (3, 1)
                    for c in rect_cells([*pt, *dim]):
                        if (
                            lo <= c[axis] < hi
                            and edge(rect, s, c[axis] - rect[axis]) == c
                        ):
                            self.m.add(pos != c[axis]).only_enforce_if(on)
                for field, (flag, X, Y) in self.objects[i].items():
                    size = 9 if field == "核心" else 6
                    tang = (X, Y)[axis]
                    norm = (X, Y)[1 - axis]
                    line = edge(rect, s, 0)[1 - axis]
                    self.m.add_bool_or(
                        [
                            self.bool_ge(norm, line + 1),
                            self.bool_ge(line - norm, size),
                            self.bool_ge(pos - tang, size),
                            self.bool_ge(tang - pos, 1),
                        ]
                    ).only_enforce_if([on, flag])

    def and_(self, *vs):
        if any(isinstance(v, int) and not v for v in vs):
            return 0
        vs = [v for v in vs if not isinstance(v, int)]
        if not vs:
            return 1
        if len(vs) == 1:
            return vs[0]
        z = self.m.new_bool_var("")
        self.m.add_bool_and(vs).only_enforce_if(z)
        self.m.add_bool_or([~v for v in vs]).only_enforce_if(~z)
        return z

    def decode(self, solver):
        V = solver.value
        children = []
        for i, rect in enumerate(self.rs):
            x, y, w, h = rect
            q = dict(
                版本=1,
                框=list(rect),
                规格={k: V(v) for k, v in self.counts[i].items() if V(v)},
                过界带=[],
            )
            for (side, io, item, rate), runs in self.pins[i].items():
                base = y if side in "左右" else x
                for _, lo, hi in runs:
                    q["过界带"].extend(
                        dict(边=side, 向=io, 货=item, 速=rate, 格=t - base)
                        for t in range(V(lo), V(hi))
                    )
            if self.walls[i]:
                q["墙口"] = [
                    dict(边=s, 起=t, 数=1, 矿="蓝铁矿" if V(z) else "源矿")
                    for s, t, z in self.walls[i]
                ]
            for field, (z, X, Y) in self.objects[i].items():
                if V(z):
                    pos = [V(X), V(Y)]
                    q[field] = pos if field == "空地" else dict(self.p[field], 位置=pos)
            boxes = [b for z, b in zip(self.boxes[i], self.p.get("成品箱", [])) if V(z)]
            if boxes:
                q["成品箱"] = boxes
            q = normalized(q)
            validate_contract(q)
            children.append(q)
        return children

    def match(self, i, q, free):
        # CP comparisons reproduce the decoded child, including absent fields.
        f = self.rs[i]
        if tuple(q["框"]) != f:
            return 0
        fields = {k for k in ("核心", "空地") if k in q}
        if not fields <= self.objects[i].keys():
            return 0
        wall = q.get("墙口", [])
        if len(wall) != len(self.walls[i]) or any(
            k not in self.counts[i] for k in q["规格"]
        ):
            return 0
        eq = []
        for (side, t, z), r in zip(self.walls[i], wall):
            if side != r["边"] or t != r["起"]:
                return 0
            eq.append(self.test(z, "=", int(r["矿"] == "蓝铁矿")))
        for k, v in self.counts[i].items():
            eq.append(self.test(v, "=", q["规格"].get(k, 0)))
        for field, (z, X, Y) in self.objects[i].items():
            eq.append(self.test(z, "=", int(field in q)))
            if field in q:
                if field == "核心" and {
                    k: v for k, v in self.p[field].items() if k != "位置"
                } != {k: v for k, v in q[field].items() if k != "位置"}:
                    return 0
                a, b = q[field]["位置"] if field == "核心" else q[field]
                eq.extend([self.test(X, "=", a), self.test(Y, "=", b)])
        # Box order has no physical meaning; compare the multiplicity of each demand.
        boxes = q.get("成品箱", [])
        groups = defaultdict(list)
        for z, box in zip(self.boxes[i], self.p.get("成品箱", [])):
            groups[tuple(sorted(demand_rows(box["收货"])))].append(z)
        wanted = Counter(tuple(sorted(demand_rows(b["收货"]))) for b in boxes)
        if not wanted.keys() <= groups.keys():
            return 0
        for g, vs in groups.items():
            eq.append(self.test(sum(vs), "=", wanted[g]))
        req = defaultdict(list)
        for r in q["过界带"]:
            req[r["边"], r["向"], r["货"], r["速"]].append(r.get("格"))
        if not req.keys() <= self.pins[i].keys():
            return 0
        for g, runs in self.pins[i].items():
            slots = req.get(g, [])
            eq.append(self.test(sum(v for v, _, _ in runs), "=", len(slots)))
            if not free:
                base = f[int(g[0] in "左右")]
                for t in (t for t in slots if t is not None):
                    n = base + t
                    inside = [
                        self.and_(self.bool_ge(n - lo, 0), self.bool_ge(hi, n + 1))
                        for _, lo, hi in runs
                    ]
                    eq.append(self.test(sum(inside), "=", 1))
        return self.and_(*eq)
