"""大区内定法 A。自由整数刀位、叶库存与带向带速共用同一 CP 模型。"""

from collections import Counter, defaultdict
from math import ceil
from functools import lru_cache
import os
from time import monotonic
from common_u import (
    SIDES,
    SPECS,
    SHAPE,
    SIZES3,
    OK,
    cp,
    solve,
    real_neighbours,
    edge,
    step,
    geometry,
    rect_cells,
    walls,
    recipes,
    demand_rows,
    validate_contract,
    count,
    digest,
    fixed_key,
    wall_cells,
)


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
        dx = dy = 1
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
        q[ax] == parent[ax] if side in "上左" else q[ax] + q[ax + 2] == parent[ax] + parent[ax + 2]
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
                    q, s, [t - delta for t in r["slots"] if 0 <= t - delta < q["框"][ax + 2]]
                )
                if slots:
                    caps[i, a, "outer"] = len(slots)
                    seg[i, a, "outer"] = slots
    return caps, seg


from allocation import Allocation
from layout import Layout
from geometry import fixture_capacity

LEAF_CAP = 6


@lru_cache(None)
def envelopes(shape, number):
    """同形机的行列投影。留出进、出两侧落脚带，此条件只用于上层选案。"""
    a, b = SIZES3[shape]
    proposals = set()
    for u, v in {(a, b), (b, a)}:
        for cols in range(1, number + 1):
            rows = ceil(number / cols)
            proposals.update(((cols * u + 2, rows * v), (cols * u, rows * v + 2)))
    return sorted(
        (w, h)
        for w, h in proposals
        if not any(W <= w and H <= h and (W, H) != (w, h) for W, H in proposals)
    )


class LeafLayout(Layout):
    def __init__(self, parent, m, method):
        self.transpose = method.endswith("转")
        super().__init__(parent, m, method.removesuffix("转"))

    def visit(self, tree, ids):
        if self.transpose and ids == (-1, -2, -3, -4):

            def swap(t):
                return (1 - t[0], swap(t[1]), swap(t[2])) if t else None

            tree = self.tree = swap(tree)
        super().visit(tree, ids)


class LeafAllocation(Allocation):
    def __init__(self, parent, outer, m, method, cuts=(), local=()):
        self.outer = outer
        self.method = method
        self.ox, self.oy = parent["框"][:2]
        self.outer_arcs = {}
        self.width = []
        self.height = []
        self.thresholds = {}
        super().__init__(LeafLayout(parent, m, method), LEAF_CAP)
        self.install_rules([*cuts, *local])
        # One crossing dominates the complete possible range of the tie breaker.
        self.m.minimize(101 * self.cross - self.floor)

    def atleast(self, v, k):
        key = v.index, k
        if key not in self.thresholds:
            self.thresholds[key] = self.ge(v, k)
        return self.thresholds[key]

    def machines(self):
        totals = Counter()
        for k, n in self.p["规格"].items():
            totals[SHAPE[k]] += n
        for i, (x, y, u, v) in enumerate(self.g.bounds):
            w, h = self.var(1, self.layout.w), self.var(1, self.layout.h)
            self.m.add(w == u - x)
            self.m.add(h == v - y)
            self.width.append(w)
            self.height.append(h)
            shape = [self.var(0, min(self.cap, totals[t])) for t in range(3)]
            self.shape.append(shape)
            self.m.add(sum(shape) <= self.cap)
            self.body.append(sum(a * b * z for (a, b), z in zip(SIZES3, shape)))
            # All bodies wider than half a strip must intersect its centre line.
            # Project their combined heights, including heterogeneous shapes.
            for span, depth in ((w, h), (h, w)):
                bands = {}
                for size in range(1, 2 * max(max(a, b) for a, b in SIZES3)):
                    load = []
                    for a, b in SIZES3:
                        fits = [(u, v) for u, v in {(a, b), (b, a)} if u <= size]
                        load.append(
                            min(v for _, v in fits)
                            if fits and all(2 * u > size for u, _ in fits)
                            else 0
                        )
                    if any(load):
                        bands[tuple(load)] = size
                for load, size in bands.items():
                    self.m.add(sum(v * q for v, q in zip(shape, load)) <= depth).only_enforce_if(
                        ~self.atleast(span, size + 1)
                    )
            for t, z in enumerate(shape):
                for j in range(1, min(totals[t], self.cap) + 1):
                    active = self.atleast(z, j)
                    steps = envelopes(t, j)
                    self.m.add(w >= steps[0][0]).only_enforce_if(active)
                    self.m.add(h >= steps[-1][1]).only_enforce_if(active)
                    for (_, H), (W, _) in zip(steps, steps[1:]):
                        self.m.add(h >= H).only_enforce_if([active, ~self.atleast(w, W)])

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
        for kind, box in geometry(self.p):
            if kind in ("协议核心", "禁放区"):
                self.objectlist.append((box[0] - self.ox, box[1] - self.oy, box[2]))
        if "核心" in self.p:
            # Three anonymous small bodies share the actual core leaf. Reserve all
            # four port faces and keep the bodies disjoint from each other and fixtures.
            xs, ys, active = [], [], []
            for j in range(3):
                on = self.flag()
                active.append(on)
                if j:
                    self.m.add(on <= active[j - 1])
                X, Y = self.var(0, self.layout.w - 3), self.var(0, self.layout.h - 3)
                xs.append(self.m.new_optional_fixed_size_interval_var(X, 3, on, "核心邻机横投影"))
                ys.append(self.m.new_optional_fixed_size_interval_var(Y, 3, on, "核心邻机纵投影"))
                for _, _, (fx, fy, fw, fh) in facilities:
                    fx -= self.ox
                    fy -= self.oy
                    self.m.add_bool_or(
                        [
                            self.ge(X, fx + fw),
                            self.ge(fx, X + 3),
                            self.ge(Y, fy + fh),
                            self.ge(fy, Y + 3),
                        ]
                    ).only_enforce_if(on)
                for i, (x, y, u, v) in enumerate(self.g.bounds):
                    for cond in (X >= x, Y >= y, X + 3 <= u, Y + 3 <= v):
                        self.m.add(cond).only_enforce_if([on, self.has_core[i]])
            self.m.add(active[0] == 1)
            self.m.add_no_overlap_2d(xs, ys)
            for i in self.rows:
                self.m.add(self.shape[i][0] == sum(active)).only_enforce_if(self.has_core[i])
                self.m.add(sum(self.shape[i][1:]) == 0).only_enforce_if(self.has_core[i])

    def span_capacity(self, lo, hi, slots, limit):
        if not slots:
            return 0
        # The count of a fixed, possibly perforated parent section in [lo,hi).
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
        for i, j, axis in self.layout.seams:
            cap = self.g.get(("seam", i, j, axis))
            if self.objectlist:
                cap = fixture_capacity(
                    self, self.g.get(("segment", i, j, axis)), axis, self.objectlist, cap
                )
            vs = []
            for a, b, d in ((i, j, axis + 1), (j, i, (axis + 3) % 4)):
                for tag in self.tags:
                    z = self.var(0, max_supply[tag])
                    self.ports[a][tag, d, "出"].append(z)
                    self.ports[b][tag, (d + 2) % 4, "进"].append(z)
                    self.arcs.append((a, b, tag, z))
                    vs.append(z)
            self.m.add(sum(vs) <= cap)
        quotas = defaultdict(list)
        shared = defaultdict(list)
        for j, r in enumerate(self.outer):
            side = r["side"]
            d = SIDES.index(side)
            ax = d % 2
            normal = (1, 2, 3, 0)[d]
            slots = tuple(side_slots(self.p, side, r["slots"]))
            for i, ids in enumerate(self.layout.leaves):
                if ids[normal] != -1 - normal:
                    continue
                z = self.var(0, r["n"])
                self.outer_arcs[i, j] = z
                shared[i, d, slots].append(z)
                quotas[j].append(z)
                self.ports[i][(r["item"], r["rate"]), d, r["io"]].append(z)
            self.m.add(sum(quotas[j]) == r["n"])
        for (i, d, slots), vs in shared.items():
            bounds = self.g.bounds[i]
            ax = d % 2
            self.m.add(
                sum(vs)
                <= self.span_capacity(
                    bounds[ax], bounds[ax + 2], slots, (self.layout.w, self.layout.h)[ax]
                )
            )
        self.cross = sum(z for *_, z in self.arcs)

    def transport(self):
        self.floor = self.var(0, 100)
        corridors = []
        for i in self.rows:
            n = sum(self.shape[i])
            pins = self.ports[i]
            total = sum(sum(vs) for vs in pins.values())
            for tag in self.tags:
                net = sum(sum(pins[tag, d, "进"]) - sum(pins[tag, d, "出"]) for d in range(4))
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
            self.m.add(n >= 2 - self.has_core[i]).only_enforce_if(man)
            self.m.add(self.has_core[i] <= man)
            self.m.add(pure <= self.has_reserve[i])
            self.m.add(self.width[i] == 6).only_enforce_if(pure)
            self.m.add(self.height[i] == 6).only_enforce_if(pure)
            self.m.add(total == 0).only_enforce_if(pure)
            self.m.add(total >= 4).only_enforce_if(corridor)
            self.m.add(self.has_reserve[i] + sum(self.wallcounts[i]) == 0).only_enforce_if(corridor)
            area = self.g.get(("area", i))
            slack = area - self.fixed[i] - self.body[i] - total
            self.m.add(100 * slack >= 5 * area).only_enforce_if(man)
            required = self.var(0, 100 * self.layout.w * self.layout.h)
            self.m.add_multiplication_equality(required, [area, self.floor])
            self.m.add(100 * slack >= required).only_enforce_if(man)
        self.m.add(sum(corridors) <= 2)

    def install_rules(self, rules):
        # Absolute position remains part of the proof. Width and height are live
        # CP variables, as are the inventory and the complete per-face quotas.
        for rule in rules:
            q = rule["q"]
            box = q["框"]
            if not contains(self.p["框"], box) or set(q["规格"]) - self.p["规格"].keys():
                continue
            if digest(fixed_key(child_contract(self.p, box))) != rule["fixed"]:
                continue
            X, Y, w, h = box
            for i, (x, y, u, v) in enumerate(self.g.bounds):
                if any(
                    isinstance(z, int) and z != value
                    for z, value in zip(
                        (x, y, u, v), (X - self.ox, Y - self.oy, X - self.ox + w, Y - self.oy + h)
                    )
                ):
                    continue
                pins = self.ports[i]
                expr = [x, y, self.width[i], self.height[i], *self.counts[i].values()]
                vals = [
                    X - self.ox,
                    Y - self.oy,
                    w,
                    h,
                    *(q["规格"].get(k, 0) for k in self.counts[i]),
                ]

                def aggregate(vs):
                    z = self.var(0, 280)
                    self.m.add(z == sum(vs))
                    return z

                for face, io, it, rate, n in rule["face"]:
                    expr.append(aggregate(pins[(it, rate), SIDES.index(face), io]))
                    vals.append(n)
                expr.append(aggregate(v for vs in pins.values() for v in vs))
                vals.append(len(q["过界带"]))
                self.m.add_forbidden_assignments(expr, [vals])

    def plan(self, solver):
        V = solver.value
        qs = []
        for i, bounds in enumerate(self.g.bounds):
            x, y, u, v = map(V, bounds)
            q = child_contract(self.p, [x + self.ox, y + self.oy, u - x, v - y])
            q["规格"] = {k: V(z) for k, z in self.counts[i].items() if V(z)}
            qs.append(q)
        _, actual = arcs_for(qs, self.p, self.outer)
        seg = [[] for q in qs]
        emitted = [
            ((i, j, "outer"), None, (self.outer[j]["item"], self.outer[j]["rate"]), z)
            for (i, j), z in self.outer_arcs.items()
        ]
        sides = {(i, j): "右" if axis == 0 else "下" for i, j, axis in self.layout.seams}
        for a, b, tag, z in self.arcs:
            i, j = sorted((a, b))
            emitted.append(((i, j, sides[i, j]), (a, b), tag, z))
        # Remove pure directed circulations of one cargo before counting any corridor.
        # This preserves boundary quotas and inventory conservation at every node.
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
        for (key, pair, t, z), n in zip(emitted, amount):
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
                qs[idx]["过界带"].extend(dict(边=side, 向=io, 货=t[0], 速=t[1]) for _ in range(n))
                seg[idx].append(
                    dict(
                        side=side, io=io, item=t[0], rate=t[1], n=n, slots=ss, peer=peer, outer=ext
                    )
                )
        for q in qs:
            validate_contract(q)
            leaf_kind(q)
        used = sum(n for (_, pair, _, _), n in zip(emitted, amount) if pair)
        return dict(
            blocks=qs,
            segments=seg,
            cross=used,
            floor=V(self.floor),
            knives=[V(v) for v in self.layout.cuts],
            topology=self.method,
        )


def leaf_kind(q, cap=LEAF_CAP):
    n = count(q)
    w, h = q["框"][2:]
    shapes = Counter()
    for k, v in q["规格"].items():
        shapes[SHAPE[k]] += v
    for t, num in shapes.items():
        if not any(w >= W and h >= H for W, H in envelopes(t, num)):
            raise ValueError("机身或进出落脚排布不合")
    if "核心" in q:
        if 1 <= n <= 3 and shapes[0] == n:
            return "核心"
        raise ValueError("核心叶只混装一至三台小机")
    if "空地" in q and [w, h] == [6, 6] and n == 0 and not q["过界带"]:
        return "空块"
    if n == 0 and not any(k in q for k in ("空地", "墙口")) and len(q["过界带"]) >= 4:
        return "走廊"
    if 2 <= n <= min(cap, LEAF_CAP):
        return "制造"
    raise ValueError("叶台数、设施或走廊最低流量不合")


def leaves(parent, outer, cuts, local, seed, turn, end):
    begin = monotonic()
    m = max(2, ceil(2 * count(parent) / 11))
    if "核心" in parent:
        m = max(m, 1 + ceil((count(parent) - 3) / LEAF_CAP))
    method = ("A1", "A2", "A1转", "A2转")[turn % 4]
    joint = LeafAllocation(parent, outer, m, method, cuts, local)
    for z, pos in zip(joint.layout.cuts, joint.layout.sample(seed, True)):
        joint.m.add_hint(z, pos)
    start = monotonic()
    workers = min(3, len(os.sched_getaffinity(0)))
    # The first enquiry is the requested short free-knife solve. When it
    # times out, fund a longer free-knife search before discarding this topology.
    solver, status = solve(joint.m, min(end, start + 0.5), seed, workers)
    quick = status
    fallback = 0.0
    if status == "UNKNOWN" and end > monotonic() + 0.1:
        retry = monotonic()
        solver, status = solve(
            joint.m, min(end, retry + (4 if turn % 2 == 0 else 8)), seed, workers
        )
        fallback = monotonic() - retry
    rec = dict(
        m=m,
        method=method,
        status=status,
        quick=quick,
        fallback=fallback,
        workers=workers,
        build=start - begin,
        cut_variables=len(joint.layout.cuts),
        solve=monotonic() - start,
    )
    plan = None
    if status in OK:
        try:
            plan = joint.plan(solver)
        except ValueError as exc:
            if str(exc) != "叶台数、设施或走廊最低流量不合":
                raise
            rec["status"] = "去环后走廊流量不足"
    rec["seconds"] = monotonic() - begin
    return plan, rec
