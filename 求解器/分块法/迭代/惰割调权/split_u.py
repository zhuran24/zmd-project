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
        pieces.append(("核心", q["核心"], [x,y,9,9]))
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


from allocation import Allocation
from layout import Layout, topology as make_tree
from geometry import Features, fixture_capacity

LEAF_CAP = 6



from balance import sample, penalty, target_pct, plant_cost, flow_balance, soft_pair
from common_u import body_area


def base_count(parent):
    return max(2, ceil(count(parent) / LEAF_CAP),
               ceil(body_area(parent) / 125)) + int("核心" in parent) + int("空地" in parent)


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
    if method in ("横带","竖带"):
        return partition([None]*m, int(method=="横带"))
    base, _, index = method.partition("flip")
    tree = mirrors(make_tree(m, base.removesuffix("转")))[int(index or 0)]
    def transpose(t):
        return (1-t[0], transpose(t[1]), transpose(t[2])) if t else None
    return transpose(tree) if base.endswith("转") else tree


def topologies(parent):
    base = base_count(parent)
    options = []
    seen = set()
    for m in sorted({base, min(8,base+1)}):
        for method in ("A1", "A2", "A1转", "A2转"):
            for j in range(len(mirrors(make_tree(m, method.removesuffix("转"))))):
                choice = m, method + (f"flip{j}" if j else "")
                tree = tree_for(*choice)
                if tree not in seen:
                    options.append(choice)
                    seen.add(tree)
    from itertools import zip_longest
    groups = [[c for c in options if c[0]==m] for m in sorted({c[0] for c in options})]
    return [c for pair in zip_longest(*groups) for c in pair if c]


def topology(parent, turn):
    choices = topologies(parent)
    return choices[turn % len(choices)]


def complete_proof(parent, evidence):
    expected = {f"{m}/{method}" for m, method in topologies(parent)}
    return set(evidence) == expected and all(
        e["status"] == "INFEASIBLE" and e["clean"]
        and not e.get("local") and not e.get("retained") for e in evidence.values())


@lru_cache(None)
def geometry_clauses(totals, minimum_count=0):
    from pretable import table, blocked

    rows = table()
    clauses = []
    for shape, row in rows.items():
        if any(a > b for a, b in zip(shape, totals)):
            continue
        body = sum(n * a * b for n, (a, b) in zip(shape, SIZES3))
        # Conservation and the other leaves' caps may force extra bodies here.
        needed = max(0, minimum_count - sum(shape))
        for t in sorted(range(3), key=lambda t: SIZES3[t][0] * SIZES3[t][1]):
            extra = min(needed, totals[t] - shape[t])
            body += extra * SIZES3[t][0] * SIZES3[t][1]
            needed -= extra
        for w, h in row["impossible"]:
            if w * h < body:
                continue
            if any(
                blocked(tuple(n - int(i == j) for j, n in enumerate(shape)), w, h)
                for i, num in enumerate(shape)
                if num
            ):
                continue
            clauses.append((shape, w, h))
    return clauses


@lru_cache(None)
def frontier_clauses(totals, amount):
    from wall import bare_table
    from pretable import table
    rows = (bare_table() if amount == 2 else
            {s: row["impossible"] for s, row in table().items()})
    clauses = []
    for shape, bounds in rows.items():
        if any(a > n for a, n in zip(shape, totals)):
            continue
        smaller = [tuple(v - (i == j) for i, v in enumerate(shape))
                   for j, n in enumerate(shape) if n]
        for w, h in bounds:
            if not any(W >= w and H >= h for s in smaller for W,H in rows.get(s, ())):
                clauses.append((shape, w, h))
    return clauses


class SeamFeatures(Features):
    def compute(self, kind, i, *rest):
        if kind != "segment":
            return super().compute(kind, i, *rest)
        j,axis = rest
        a,b = self.bounds[i],self.bounds[j]
        tangent = 1-axis
        line = a[axis+2]
        lo = self.extreme([a[tangent], b[tangent]], True)
        hi = self.extreme([a[tangent+2], b[tangent+2]], False)
        # Only a wall mouth touching either side of this particular seam
        # blocks its endpoint. A sparse wall may leave a perfectly usable gap.
        starts = self.layout.wall_starts["左" if axis else "下"]
        if starts:
            occupied = [int(any(t <= k <= t+3 for t in starts))
                        for k in range((self.layout.h if axis else self.layout.w)+1)]
            on = self.flag()
            self.m.add_element(line,occupied,on)
            if axis:
                lo = self.extreme([lo,on],True)
            else:
                hi = self.extreme([hi,self.layout.h-on],False)
        return line,lo,hi


class LeafLayout(Layout):
    def __init__(self, parent, m, method):
        self._tree = tree_for(m, method)
        super().__init__(parent, m, method.partition("flip")[0].removesuffix("转"))

    def visit(self, tree, ids):
        if ids == (-1, -2, -3, -4):
            tree = self.tree = self._tree
        if tree is None:
            x,y,u,v = self.bounds(ids)
            self.model.add(u > x)
            self.model.add(v > y)
            for side, touches, start, end, depth in (
                    ("左",ids[0]==-1,y,v,u-x),("下",ids[3]==-4,x,u,v-y)):
                if touches:
                    for t in self.wall_starts[side]:
                        self.model.add(depth >= 2).only_enforce_if(
                            [self.ge(t,start),self.ge(end,t+3)])
            self.leaves.append(ids)
        else:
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
        self.literals = {}
        self.overloads = []
        self.net_rows = []
        super().__init__(LeafLayout(parent, m, method), LEAF_CAP)
        self.install_rules(cuts)
        from library_soft import literal
        from contracts import shape_counts
        for entry in local[-8:]:
            q = entry["q"]
            W,H = q["框"][2:]
            for i in self.rows:
                terms = [(self.width[i],"le",W), (self.height[i],"le",H),
                         (sum(self.wallcounts[i]),"ge",wall_cells(q))]
                terms.extend((z,"ge",n) for z,n in zip(self.shape[i],shape_counts(q)) if n)
                flags = [literal(self,*term) for term in terms]
                self.m.add_bool_or([1-z if isinstance(z,int) else ~z for z in flags])

    def atleast(self, v, k):
        key = v.index, k
        if key not in self.thresholds:
            self.thresholds[key] = self.ge(v, k)
        return self.thresholds[key]

    def machines(self):
        self.g = SeamFeatures(self.layout,self.m)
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

    def fit_walls(self):
        totals = tuple(sum(n for k, n in self.p["规格"].items() if SHAPE[k] == t)
                       for t in range(3))
        stones = list(walls(self.p))
        for i, (x, y, u, v) in enumerate(self.g.bounds):
            w, h = self.width[i], self.height[i]
            strips = []
            for side, touch, length in (("左", -x - self.ox, h),
                                        ("下", v + self.oy - 70, w)):
                slots = [(t, owner) for (s, t, _), owner
                         in zip(stones, self.wallcounts[i], strict=True) if s == side]
                if not slots:
                    strips.append(0)
                    continue
                owners = sum(owner for t, owner in slots)
                on = self.flag()
                conditions = [self.ge(touch, 0), self.ge(owners, 1),
                              self.ge(3 * owners, length - 1)]
                # With one uncovered cell, a three-cell gap between outlet
                # centers is possible only at an internal change of phase.
                # Such parents are rare; test the actual local windows there.
                starts = sorted(t for t, owner in slots)
                if len({t % 3 for t in starts}) > 1:
                    first, last = (y, v) if side == "左" else (x, u)
                    span = self.layout.h if side == "左" else self.layout.w
                    for j in range(span - 2):
                        if not any(j <= t + 1 < j + 3 for t in starts):
                            clear = self.flag()
                            self.m.add_max_equality(clear, [self.ge(first, j + 1),
                                                           self.ge(j + 2, last)])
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
                    terms = [~self.atleast(z, n) for z, n in zip(self.shape[i], inventory) if n]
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
        for box in self.p.get("成品箱",[]):
            owners = [self.flag() for _ in self.rows]
            self.m.add_exactly_one(owners)
            self.boxes.append(owners)
            for i,on in enumerate(owners):
                self.fixed[i] += 9*on
                for tag in demand_rows(box["收货"]):
                    self.demand[i][tag].append(on)
        self.fit_walls()
        for kind, box in geometry(self.p):
            if kind in ("协议核心", "禁放区"):
                self.objectlist.append((box[0] - self.ox, box[1] - self.oy, box[2]))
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
                    self,
                    self.g.get(("segment", i, j, axis)),
                    axis,
                    self.objectlist,
                    cap,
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
                    bounds[ax],
                    bounds[ax + 2],
                    slots,
                    (self.layout.w, self.layout.h)[ax],
                )
            )
        self.cross = sum(z for *_, z in self.arcs)

    def transport(self):
        target = target_pct(self.p)
        deficits, excesses, bypasses, terms = [], [], [], []
        for i, (x, y, u, v) in enumerate(self.g.bounds):
            area, slack, total, bypass = flow_balance(self, i)
            net_slack = slack - total
            n = sum(self.shape[i])
            man = self.ge(n, 1)
            d, o = soft_pair(self, slack, self.body[i], target, 6, 100*total + 200*bypass, man)
            deficits.append(d)
            excesses.append(o)
            bypasses.append(bypass)
            self.overloads.append(penalty(self, total - 10, man))
            terms.extend((1800 * plant_cost(self, i),
                          1200 * penalty(self, self.body[i] - 132),
                          1800 * penalty(self, self.shape[i][1] - 4),
                          1000 * penalty(self, 5 - net_slack, man)))
            ge2, ge3 = self.ge(n, 2), self.ge(n, 3)
            big = self.ge(self.shape[i][1] + self.shape[i][2], 1)
            w, h = self.width[i], self.height[i]
            for size in (w, h):
                terms.extend((1600 * penalty(self, 5 - size, ge2),
                              1600 * penalty(self, 6 - size, ge3),
                              1600 * penalty(self, 6 - size, big)))
            no_fac = [~man]
            core, res = self.has_core[i], self.has_reserve[i]
            if not isinstance(core, int):
                no_fac.append(~core)
                cx, cy = self.p["核心"]["位置"]
                cx -= self.ox
                cy -= self.oy
                terms.extend((2200 * penalty(self, n, core),
                              350 * penalty(self, area - 225, core)))
                for gap in (cx-x, u-cx-9, cy-y, v-cy-9):
                    terms.append(1800 * penalty(self, 3 - gap, core))
            if not isinstance(res, int):
                no_fac.append(~res)
                terms.extend((2000 * penalty(self, n, res),
                              450 * penalty(self, area - 72, res)))
            if self.wallcounts[i]:
                terms.append(2500 * penalty(self, sum(self.wallcounts[i]), no_fac))
            has_belt = self.ge(total, 1)
            corridor = [*no_fac, has_belt]
            terms.extend((1800 * penalty(self, 3 - w, corridor),
                          1800 * penalty(self, 3 - h, corridor),
                          2500 * penalty(self, area, [*no_fac, 1-has_belt if isinstance(has_belt, int) else ~has_belt])))
        peak = self.var(0, 4 * 70**2)
        self.m.add_max_equality(peak, deficits)
        self.m.minimize(1100*peak + 320*sum(deficits) + 220*sum(excesses) + sum(terms)
                        + 400*self.cross + 450*sum(bypasses) + 120*sum(self.overloads))

    def install_rules(self, rules):
        from library_soft import install

        install(self, rules)

    def leaf_decisions(self, i):
        return [*self.counts[i].values(),
                *(z for a, b, tag, z in self.arcs if i in (a, b)),
                *(z for (a, _), z in self.outer_arcs.items() if a == i)]

    def plan(self, solver):
        V = solver.value
        qs = []
        for i, bounds in enumerate(self.g.bounds):
            x, y, u, v = map(V, bounds)
            q = child_contract(self.p, [x + self.ox, y + self.oy, u - x, v - y])
            q["规格"] = {k: V(z) for k, z in self.counts[i].items() if V(z)}
            for box,owners in zip(self.p.get("成品箱",[]),self.boxes):
                if V(owners[i]):
                    q.setdefault("成品箱",[]).append(box)
            qs.append(q)
        _, actual = arcs_for(qs, self.p, self.outer)
        seg = [[] for q in qs]
        emitted = [
            ((i, j, "outer"), None, (self.outer[j]["item"], self.outer[j]["rate"]), z)
            for (i, j), z in self.outer_arcs.items()
        ]
        sides = {
            (i, j): "右" if axis == 0 else "下" for i, j, axis in self.layout.seams
        }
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
        return dict(
            blocks=qs,
            segments=seg,
            cross=used,
            target_pct=target_pct(self.p),
            knives=[V(v) for v in self.layout.cuts],
            topology=self.method,
            raw=[[V(z) for z in self.leaf_decisions(i)] for i in self.rows],
        )


def leaf_kind(q, cap=LEAF_CAP):
    n = count(q)
    w, h = q["框"][2:]
    shapes = Counter()
    for k, v in q["规格"].items():
        shapes[SHAPE[k]] += v
    from pretable import blocked

    if blocked([shapes[t] for t in range(3)], w, h):
        raise ValueError("制造叶落入严格预证包络")
    if not 0 <= n <= cap:
        raise ValueError("超过制造叶台数上限")
    if "核心" in q:
        return "核心"
    if n:
        return "制造"
    return "走廊" if q["过界带"] else "空块"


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


def separate(parent, outer, pool, local, active, choice, seed, end, workers):
    from library_soft import install
    start = monotonic()
    m, method = choice
    initial = pool.preload(parent, active)
    joint = LeafAllocation(parent, outer, m, method, initial.values(), local)
    hulls = [(x-joint.ox, y-joint.oy, w, h) for _,_,(x,y,w,h) in fixtures(parent)]
    for z, pos in zip(joint.layout.cuts, sample(joint.layout, seed, hulls) or ()):
        joint.m.add_hint(z, pos)
    installed = set(initial)
    rounds = []
    solve_start = monotonic()
    record = dict(m=m, method=method, local=len(local), clean=not local, workers=workers,
                  build=solve_start-start, preloaded=len(initial), pool=len(pool.rules), rounds=rounds)
    plan = None
    until = min(end, solve_start + 1.10)
    for iteration in range(9):  # first solve plus up to eight incremental re-solves
        solver, status = soft_solve(joint.m, until, seed, workers)
        trial = dict(status=status, budget=max(0, until-solve_start), solve=monotonic()-solve_start)
        rounds.append(trial)
        if status not in OK:
            break
        candidate = joint.plan(solver)
        tick = monotonic()
        violated = set(key for _, key in pool.violations(candidate["blocks"]))
        trial.update(check=monotonic()-tick, violated=sorted(violated))
        if not violated:
            plan = candidate
            break
        active.update(violated)
        new = sorted(violated - installed)
        if iteration == 8 or not new or monotonic() >= end:
            status = "UNKNOWN"
            break
        install(joint, [pool.rules[key] for key in new])
        installed.update(new)
        joint.m.clear_hints()
        for z in joint.layout.cuts:
            joint.m.add_hint(z, solver.value(z))
        solve_start = monotonic()
        until = min(end, solve_start + .45)
    record.update(installed=sorted(installed), status=status, seconds=monotonic()-start)
    return plan, record


def leaves(parent, outer, cuts, local, seed, turn, end, choice=None, active=None):
    from library_soft import CutPool
    pool = cuts if isinstance(cuts, CutPool) else CutPool((digest(r), r) for r in cuts)
    if active is None:
        active = set()
    choices = topologies(parent)
    idx = choices.index(choice) if choice else turn % len(choices)
    trace = []
    workers = min(3, len(os.sched_getaffinity(0)))
    for offset in range(min(3, len(choices))):
        choice = choices[(idx + offset) % len(choices)]
        plan, rec = separate(parent, outer, pool, local, active, choice, seed, end, workers)
        trace.append(rec)
        if plan or (rec["clean"] and rec["status"] == "INFEASIBLE") or monotonic() >= end:
            break
    return plan, dict(rec, trials=trace, active=sorted(active))
