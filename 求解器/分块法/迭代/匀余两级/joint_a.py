"""带可动整数切线的两级定法 A。一级和子区通过整数库存、跨带与边界变量联立。"""

from collections import defaultdict, Counter
from time import monotonic
from allocation_a import (
    cp,
    SHAPE,
    SIZE,
    SIZES3,
    INS,
    OUT,
    TOTAL,
    PORTS,
    HALF,
    TAGS,
    FACTORY,
    SIDES,
    flows,
    endpoint,
    capacity,
    row,
    blanks,
    walls,
    OK,
)
from routes import emit, account
from regions import side_of, present
from shared import solve, rect_cells, demand_rows
from validation import flatten
from screen import screen


def bounds(f):
    x, y, w, h = f
    return x, y, x + w, y + h


class JointA:
    def __init__(
        self,
        bundle,
        learned,
        regions=None,
        focus=None,
        radius=3,
        free_macro=False,
        locked=(),
    ):
        self.m = m = cp.CpModel()
        self.bundle = bundle
        self.hints = {}
        self.old = [r for sub, _ in bundle["children"] for r in sub["块"]]
        self.oldq = [r["合同"] for r in self.old]
        self.region = [j for j, n in enumerate(bundle["budgets"]) for _ in range(n)]
        self.active = set(self.region) if regions is None else set(regions)
        self.locked = set(locked)
        self.free_macro = free_macro
        self.cap = bundle["cap"]
        self.rect = []
        self.indices = []
        self.seams = []
        self.stock = []
        self.avail = []
        self.loads = []
        self.radius = radius
        self.macros = [r["合同"] for r in bundle["macro"]["块"]]
        self.lines = self.seed_lines(bundle)
        self.macro_bounds = []
        root_anchors = self.anchors([q["框"] for q in self.macros], {}, free_macro)
        for j, p in enumerate(self.macros):
            mb = [root_anchors[k % 2, c] for k, c in enumerate(bounds(p["框"]))]
            self.macro_bounds.append(mb)
            inherited = {(k % 2, c): mb[k] for k, c in enumerate(bounds(p["框"]))}
            qs = [q for q, z in zip(self.oldq, self.region) if z == j]
            axis = self.anchors([q["框"] for q in qs], inherited, j in self.active)
            for q in qs:
                self.rect.append(
                    [axis[k % 2, c] for k, c in enumerate(bounds(q["框"]))]
                )
        self.floor = self.var(-4000, 4000, "最紧制造叶", None)
        self.root_floor = self.var(-4000, 4000, "最紧大区", None)
        for i, q in enumerate(self.oldq):
            if i in self.locked:
                for z, c in zip(self.rect[i], bounds(q["框"])):
                    m.add(z == c)
            self.add_leaf(i, q, learned)
        self.macro_stock = []
        for j, p in enumerate(self.macros):
            ids = [i for i, z in enumerate(self.region) if z == j]
            inv = {}
            for k in TOTAL:
                n = p["规格"].get(k, 0)
                z = self.var(0, TOTAL[k], k, n) if free_macro else n
                m.add(sum(self.stock[i].get(k, 0) for i in ids) == z)
                inv[k] = z
            self.macro_stock.append(inv)
        for k, n in TOTAL.items():
            m.add(sum(inv[k] for inv in self.macro_stock) == n)
        self.flow(free_macro)
        self.reserves(focus)
        self.total = sum(v for *_, v in self.seams)
        self.root_cross = sum(
            v for i, j, t, v in self.seams if self.region[i] != self.region[j]
        )

    def var(self, lo, hi, name, old):
        if lo == hi:
            return lo
        v = self.m.new_int_var(lo, hi, name)
        if old is not None:
            self.hints[v.index] = old
        return v

    def anchors(self, frames, inherited, active):
        d = dict(inherited)
        for axis in (0, 1):
            values = sorted(
                {v for f in frames for v in (f[axis], f[axis] + f[axis + 2])}
            )
            for t in values:
                if (axis, t) not in d:
                    d[axis, t] = (
                        self.var(
                            max(1, t - self.radius), min(69, t + self.radius), "刀", t
                        )
                        if active and t not in (0, 70)
                        else t
                    )
            for a, b in zip(values, values[1:]):
                self.m.add(d[axis, a] < d[axis, b])
        return d

    def sign(self, v, k):
        if isinstance(v, int):
            return v >= k
        z = self.m.new_bool_var("比较")
        self.m.add(v >= k).only_enforce_if(z)
        self.m.add(v < k).only_enforce_if(~z)
        return z

    def max0(self, v, limit=4900):
        if isinstance(v, int):
            return max(0, v)
        z = self.m.new_int_var(0, limit, "下界")
        self.m.add_max_equality(z, [0, v])
        return z

    def extremum(self, vs, maximize):
        if all(isinstance(v, int) for v in vs):
            return (max if maximize else min)(vs)
        z = self.m.new_int_var(0, 70, "段端")
        (self.m.add_max_equality if maximize else self.m.add_min_equality)(z, vs)
        return z

    def mul(self, a, b):
        if isinstance(a, int) or isinstance(b, int):
            return a * b
        v = self.m.new_int_var(0, 9800, "积")
        self.m.add_multiplication_equality(v, [a, b])
        return v

    def add_leaf(self, i, q, learned):
        m = self.m
        reg = self.region[i]
        active = reg in self.active and i not in self.locked
        x, y, u, v = self.rect[i]
        X, Y, W, H = q["框"]
        w = u - x
        h = v - y
        self.indices.append((w, h))
        # 原题每个墙口和出带格都须完整留在宿主。移动内区刀位依然是自由整数决策。
        for side, t, ore in walls(q):
            old = t + (Y if side == "左" else X)
            low, high = (y, v) if side == "左" else (x, u)
            m.add(low <= old)
            m.add(high >= old + 3)
            m.add((w if side == "左" else h) >= 2)
        fixed = "核心" in q or "空地" in q
        if fixed:
            self.stock.append({})
            self.avail.append(0)
            self.loads.append((0, 0))
            if "核心" in q:
                m.add(w == 15)
                m.add(h == 15)
                for z in [x, y, 70 - u, 70 - v]:
                    m.add(z >= 8)
            else:
                m.add(w >= 6)
                m.add(h >= 6)
                m.add(self.mul(w, h) <= 48)
            return
        st = {}
        self.stock.append(st)
        for k, n in TOTAL.items():
            old = q["规格"].get(k, 0)
            limit = min(
                self.cap, n if self.free_macro else self.macros[reg]["规格"].get(k, 0)
            )
            if limit or old:
                st[k] = self.var(0, limit, k, old) if active else old
        S = [sum(z for k, z in st.items() if SHAPE[k] == j) for j in range(3)]
        n = sum(S)
        m.add(n >= 3)
        m.add(n <= self.cap)
        body = sum(a * b * z for (a, b), z in zip(SIZES3, S))
        machine_ports = sum(PORTS[k] * z for k, z in st.items())
        wall = len(q.get("墙口", []))
        avail = self.mul(w, h) - body - 4 - 3 * wall
        self.avail.append(avail)
        self.loads.append((body + 3 * machine_ports + 2 * wall, wall))
        m.add(avail >= 2 * n + wall + 3)
        # 仅枚举刀位域内的宽与高，台数和线路仍在同一个 CP 中决定。
        caps = [self.m.new_int_var(0, self.cap, "走廊容量") for _ in S]
        ww = m.new_int_var(
            max(1, W - 2 * self.radius), min(70, W + 2 * self.radius), "宽"
        )
        hh = m.new_int_var(
            max(1, H - 2 * self.radius), min(70, H + 2 * self.radius), "高"
        )
        m.add(ww == w)
        m.add(hh == h)
        options = [
            (A, B, *[min(self.cap, z) for z in capacity(A, B)])
            for A in range(
                max(1, W - 2 * self.radius), min(70, W + 2 * self.radius) + 1
            )
            for B in range(
                max(1, H - 2 * self.radius), min(70, H + 2 * self.radius) + 1
            )
        ]
        m.add_allowed_assignments([ww, hh, *caps], options)
        # 不动区在局部轮保持原几何。一级切线解冻会同时移动其边，
        # 即使该区库存固定，也必须对新宽高重施全部容量约束。
        m.add(S[0] <= caps[0])
        if active or self.free_macro:
            for a, c in zip(S, caps):
                m.add(a <= c)
        if not active:
            return
        for cut in learned:
            a, b, c, d = cut["frame"]
            if abs(a - X) > self.radius or abs(b - Y) > self.radius:
                continue
            if abs(c - W) > self.radius * 2 or abs(d - H) > self.radius * 2:
                continue
            terms = []
            for expr, value in zip((x, y, w, h), cut["frame"]):
                terms.extend([self.sign(expr, value + 1), self.sign(-expr, 1 - value)])
            inv = (
                zip(S, cut["shape"])
                if "shape" in cut
                else ((st.get(k, 0), count) for k, count in cut["specs"].items())
            )
            terms.extend(self.sign(-expr, 1 - amount) for expr, amount in inv if amount)
            m.add_bool_or(terms)

    @staticmethod
    def seed_lines(b):
        off = 0
        counts = Counter()
        ends = defaultdict(dict)
        for reg, ((p, ass), tickets) in enumerate(zip(b["children"], b["tickets"])):
            for a, c, it, rt, n in p["线路"]:
                counts[off + a, off + c, (it, rt)] += n
            for j, (nb, side, io, it, rt, lo, hi, t) in zip(ass, tickets):
                a, c = (reg, nb) if io == "出" else (nb, reg)
                ends[a, c, it, rt, t][io] = off + j
            off += len(p["块"])
        for (_, _, it, rt, t), pair in ends.items():
            counts[pair["出"], pair["进"], (it, rt)] += 1
        return counts

    def flow(self, free_macro):
        m = self.m
        self.ports = defaultdict(list)
        old = self.oldq
        macro_flow = defaultdict(list)
        for i, q in enumerate(old):
            for j in range(i + 1, len(old)):
                try:
                    side, _, _ = side_of(q["框"], old[j]["框"])
                except ValueError:
                    continue
                if "空地" in q or "空地" in old[j]:
                    continue
                d = SIDES.index(side)
                k = d % 2
                a, b = self.rect[i], self.rect[j]
                lo = self.extremum(
                    [a[k], b[k], int(k == 0 and min(q["框"][0], old[j]["框"][0]) == 0)],
                    True,
                )
                hi = self.extremum(
                    [
                        a[k + 2],
                        b[k + 2],
                        (
                            69
                            if k == 1
                            and any(z["框"][1] + z["框"][3] == 70 for z in (q, old[j]))
                            else 70
                        ),
                    ],
                    False,
                )
                room = self.max0(hi - lo, 70)
                edgevars = []
                for a_id, b_id, f in [(i, j, d), (j, i, (d + 2) % 4)]:
                    active = (
                        a_id not in self.locked
                        and b_id not in self.locked
                        and self.region[a_id] in self.active
                        and self.region[b_id] in self.active
                        and (free_macro or self.region[a_id] == self.region[b_id])
                    )
                    # 局部轮仅用本大区库存可能产生或消费的标签和已有外口标签。
                    allowed = set(TAGS)
                    if not free_macro:
                        parent = self.macros[self.region[a_id]]
                        allowed = set().union(
                            *(set(INS[k]) | set(OUT[k]) for k in parent["规格"])
                        )
                        allowed.update(endpoint(parent))
                        allowed.update((p["货"], p["速"]) for p in parent["过界带"])
                    for t in TAGS:
                        v = self.lines[a_id, b_id, t]
                        limit = 14
                        for idx, face, io in (
                            (a_id, f, "出"),
                            (b_id, (f + 2) % 4, "进"),
                        ):
                            core = old[idx].get("核心")
                            if core:
                                out = SIDES[face] in core["出矿轴"]
                                cap = (
                                    Counter(
                                        {(r["矿"], 20): r["数"] for r in core["出矿"]}
                                    )
                                    if out
                                    else Counter(demand_rows(core["收货"]))
                                )
                                limit = min(limit, cap[t]) if out == (io == "出") else 0
                        if active and t in allowed and limit:
                            z = self.var(0, limit, "跨带", v)
                        else:
                            z = v
                        if isinstance(z, int) and not z:
                            continue
                        self.ports[a_id, t, f, "出"].append(z)
                        self.ports[b_id, t, (f + 2) % 4, "进"].append(z)
                        self.seams.append((a_id, b_id, t, z))
                        edgevars.append(z)
                        if self.region[a_id] != self.region[b_id]:
                            macro_flow[self.region[a_id], self.region[b_id], t].append(
                                z
                            )
                m.add(sum(edgevars) <= room)
                for idx in (i, j):
                    if "核心" not in old[idx]:
                        continue
                    origin = self.rect[idx][k] + 3
                    offsets = (
                        (1, 4, 7) if side in old[idx]["核心"]["出矿轴"] else range(1, 8)
                    )
                    available = []
                    for off in offsets:
                        f = self.m.new_bool_var("直道")
                        m.add(origin + off >= lo).only_enforce_if(f)
                        m.add(origin + off < hi).only_enforce_if(f)
                        available.append(f)
                    m.add(sum(edgevars) <= sum(available))
        self.macro_traffic = defaultdict(list)
        for (a, b, t), vs in macro_flow.items():
            # 一级线路与各子段投影严格相等。
            z = m.new_int_var(0, 70, "跨大区")
            m.add(z == sum(vs))
            self.macro_traffic[a, t, "出"].append(z)
            self.macro_traffic[b, t, "进"].append(z)
        for i, q in enumerate(self.macros):
            ep = endpoint(q)
            for t in TAGS:
                m.add(
                    ep[t]
                    + flows(self.macro_stock[i], t)
                    + sum(self.macro_traffic[i, t, "进"])
                    == sum(self.macro_traffic[i, t, "出"])
                )

    def reserves(self, focus):
        style = 0
        if isinstance(focus, tuple):
            focus, style = focus
        m = self.m
        min_before = min(
            (
                account(r)["margin"]
                for i, r in enumerate(self.old)
                if self.region[i] in self.active and r["合同"]["规格"]
            ),
            default=-4000,
        )
        for i, (q, st) in enumerate(zip(self.oldq, self.stock)):
            ep = endpoint(q)
            core = Counter(demand_rows(q.get("核心", {}).get("收货", [])))
            sinks = []
            incoming = []
            boundary = []
            via = []
            mid = []
            for t in TAGS:
                ins = [sum(self.ports[i, t, d, "进"]) for d in range(4)]
                outs = [sum(self.ports[i, t, d, "出"]) for d in range(4)]
                need = core[t] + sum(INS[k][t] * z for k, z in st.items())
                m.add(ep[t] + flows(st, t) + sum(ins) == sum(outs))
                if not q["规格"]:
                    continue
                sinks.append(need)
                incoming.extend(ins)
                boundary.extend(ins + outs)
                via.append(self.max0(sum(ins) - need))
                for d, z in enumerate(ins):
                    if isinstance(z, int) and not z:
                        continue
                    forced = self.max0(z - need - sum(outs) + outs[(d + 2) % 4], 70)
                    mid.append(self.mul(self.indices[i][1 - d % 2] - 2, forced))
            if not q["规格"]:
                continue
            load, wall = self.loads[i]
            avail = self.avail[i]
            inc = sum(incoming)
            tr = sum(via)
            m.add(avail - wall >= inc)
            cost = 2 * (inc + tr) + sum(mid)
            m.add(2 * (avail - wall) >= cost)
            m.add(2 * (avail - wall) >= cost + sum(sinks) - inc + tr)
            if self.region[i] in self.active:
                margin = 8 * avail - load - 2 * sum(boundary) - 4 * tr
                m.add(self.floor <= margin)
                m.add(margin >= min_before - 12)
            if i == focus:
                m.add(tr == 0)
                m.add(sum(boundary) <= 8)
                self.focus_merit = (
                    3 * avail
                    - 6 * sum(boundary)
                    - sum(PORTS[k] * v for k, v in st.items())
                )
                if style:
                    m.add(sum(self.sign(v, 1) for v in st.values()) <= 3)
                    m.add(sum(boundary) <= 6)
                    if style == 1:
                        m.add(sum(st.values()) <= 5)
                    else:
                        for io in ("进", "出"):
                            faces = [
                                sum(z for t in TAGS for z in self.ports[i, t, d, io])
                                for d in range(4)
                            ]
                            m.add(sum(self.sign(v, 1) for v in faces) <= 1)
                m.add(
                    4 * avail
                    >= sum(SIZE[k][0] * SIZE[k][1] * v for k, v in st.items())
                    + 3 * sum(boundary)
                )
        for j, q in enumerate(self.macros):
            ids = [
                i for i, z in enumerate(self.region) if z == j and self.oldq[i]["规格"]
            ]
            avail = sum(self.avail[i] for i in ids)
            load = sum(self.loads[i][0] for i in ids)
            boundary = sum(
                v
                for t in TAGS
                for d in ("进", "出")
                for v in self.macro_traffic[j, t, d]
            )
            via = sum(
                self.max0(
                    sum(self.macro_traffic[j, t, "进"])
                    - Counter(demand_rows(q.get("核心", {}).get("收货", [])))[t]
                    - sum(INS[k][t] * v for k, v in self.macro_stock[j].items())
                )
                for t in TAGS
            )
            if j in self.active:
                m.add(
                    self.root_floor * len(ids)
                    <= 8 * avail - load - 2 * boundary - 4 * via
                )

    def decode(self, s):
        V = s.value
        groups = []

        def box(rect):
            x, y, u, v = map(V, rect)
            return [x, y, u - x, v - y]

        for j, q in enumerate(self.macros):
            ids = [i for i, r in enumerate(self.region) if r == j]
            layouts = [
                (
                    box(self.rect[i]),
                    next((k for k in ("核心", "空地") if k in self.oldq[i]), None),
                )
                for i in ids
            ]
            qs = blanks(layouts, q.get("核心", {}).get("出矿轴", "左右"))
            groups.append(
                [
                    row(p, {k: V(z) for k, z in self.stock[i].items()})
                    for p, i in zip(qs, ids)
                ]
            )
        lines = [[i, j, *t, V(z)] for i, j, t, z in self.seams if V(z)]
        return emit(
            [box(rect) for rect in self.macro_bounds],
            self.bundle["budgets"],
            groups,
            lines,
            self.cap,
        )


def run_joint(
    b,
    cuts,
    regions,
    seed,
    seconds=6,
    radius=2,
    free_macro=False,
    focus=None,
    workers=1,
    locked=(),
):
    start = monotonic()
    a = JointA(b, cuts, regions, focus, radius, free_macro, locked)
    m = a.m
    for i, old in a.hints.items():
        m.add_hint(m.get_int_var_from_proto_index(i), old)
    # 自动种子的跨带是可重算的上限。允许 15% 增幅，优先最紧的标准化余量。
    cross = sum(a.lines.values())
    fixed_cross = sum(v for *_, v in a.seams if isinstance(v, int))
    m.add(a.total <= fixed_cross + ((cross - fixed_cross) * 115 + 99) // 100)
    m.minimize(a.total)
    # 固定自动起点仅为补齐派生变量；正式求解始终释放刀位、台数和线路。
    probe = m.clone()
    for i, v in a.hints.items():
        probe.add(probe.get_int_var_from_proto_index(i) == v)
    pre, pr = solve(probe, min(0.8, seconds * 0.15), 1, seed)
    if pr["status"] in OK:
        m.clear_hints()
        for i, v in enumerate(pre.response_proto.solution):
            m.add_hint(m.get_int_var_from_proto_index(i), v)
    build = monotonic() - start
    first_s, first = solve(m, seconds * 0.40, workers, seed)
    baseline = min(cross, first_s.value(a.total)) if first["status"] in OK else cross
    limit = fixed_cross + ((baseline - fixed_cross) * 110 + 99) // 100
    m.add(a.total <= limit)
    if first["status"] in OK:
        m.clear_hints()
        for i, v in enumerate(first_s.response_proto.solution):
            m.add_hint(m.get_int_var_from_proto_index(i), v)
    quality = 8 * a.floor + a.root_floor + 4 * getattr(a, "focus_merit", 0)
    m.maximize(512 * quality - a.total)
    s, rec = solve(m, seconds * 0.60, workers, seed)
    second_status = rec["status"]
    if (
        first["status"] in OK
        and first_s.value(a.total) <= limit
        and (
            rec["status"] not in OK
            or first_s.value(512 * quality - a.total) > s.value(512 * quality - a.total)
        )
    ):
        s = first_s
        rec = dict(rec, status=first["status"])
    rec.update(first=first, second_status=second_status)
    rec.update(
        hint=pr["status"],
        build=build,
        cross_limit=limit,
        free_macro=free_macro,
        regions=sorted(a.active),
        radius=radius,
        total=monotonic() - start,
    )
    if rec["status"] not in OK:
        return None, rec
    plan = a.decode(s)
    rec.update(
        cross=s.value(a.total),
        macro_cross=s.value(a.root_cross),
        floor=min(
            account(r)["margin"]
            for j, (sub, _) in enumerate(plan["children"])
            if j in a.active
            for r in sub["块"]
            if r["合同"]["规格"]
        ),
        macro_floor=s.value(a.root_floor),
    )
    return plan, rec
