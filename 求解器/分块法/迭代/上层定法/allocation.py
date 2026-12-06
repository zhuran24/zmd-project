"""A 和 B 共用同一份分配、面积、设施、逐标签流量模型。"""

from collections import Counter, defaultdict
from ortools.sat.python import cp_model as cp
from data import SPECS, SHAPE, SIZES3, SIDES, recipes, demand_rows, walls
from geometry import Arithmetic, Features, fixture_capacity


class Allocation(Arithmetic):
    def __init__(self, layout, cap, cuts=None, projection=False):
        m = layout.model if cuts is None else cp.CpModel()
        super().__init__(m, cuts is not None)
        self.g = Features(layout, m, cuts)
        self.layout, self.p, self.cap = layout, layout.p, cap
        self.projection = projection
        self.facts = {}
        self.K = len(layout.leaves)
        self.rows = range(self.K)
        self.shape = []
        self.poles = []
        self.body = []
        self.machines()
        if projection:
            return
        self.ins, self.outs = recipes(self.p)
        self.counts = []
        self.half = []
        self.supply = [defaultdict(list) for _ in self.rows]
        self.demand = [defaultdict(list) for _ in self.rows]
        self.ports = [defaultdict(list) for _ in self.rows]
        self.arcs = []
        self.objectlist = []
        self.fixtures = {}
        self.ores = {}
        self.exits = {}
        self.specs()
        self.facilities()
        self.flow()
        self.transport()

    def guarded(self, constraint, key, rel):
        if self.linear:
            fact = (key, rel)
            if fact not in self.facts:
                flag = self.flag()
                self.facts[fact] = flag
                self.m.add_assumption(flag)
            constraint.only_enforce_if(self.facts[fact])
        return constraint

    def bound(self, expr, key, rel="le"):
        val = self.g.get(key)
        return self.guarded(
            self.m.add(
                {"le": lambda: expr <= val, "eq": lambda: expr == val, "ge": lambda: expr >= val}[
                    rel
                ]()
            ),
            key,
            rel,
        )

    def machines(self):
        totals = Counter()
        for k, n in self.p["规格"].items():
            totals[SHAPE[k]] += n
        for i in self.rows:
            counts = [self.var(0, min(self.cap, totals[s])) for s in range(3)]
            self.shape.append(counts)
            n = sum(counts)
            self.m.add(n <= self.cap)
            poles = self.var(0, (self.cap + 7) // 8)
            self.m.add(8 * poles >= n)
            self.m.add(8 * poles <= n + 7)
            self.poles.append(poles)
            for s, num in enumerate(counts):
                if totals[s]:
                    self.guarded(
                        self.m.add(num <= self.cap * self.g.get(("fit", i, s))), ("fit", i, s), "le"
                    )
                    if s < 2:
                        self.bound(num, ("grid", i, SIZES3[s][0]))
            body = sum(a * b * c for (a, b), c in zip(SIZES3, counts))
            self.body.append(body + 4 * poles)
            self.bound(self.body[-1], ("area", i))
        for s in range(3):
            self.m.add(sum(row[s] for row in self.shape) == totals[s])
        # A redundant global bound lets presolve recognize topology-independent cores.
        self.m.add(self.K * self.cap >= sum(totals.values()))

    def specs(self):
        for i in self.rows:
            row = {k: self.var(0, min(n, self.cap)) for k, n in self.p["规格"].items()}
            self.counts.append(row)
            half = {}
            for k, v in row.items():
                for tag, n in self.ins[k].items():
                    self.demand[i][tag].append(n * v)
                for tag, n in self.outs[k].items():
                    self.supply[i][tag].append(n * v)
                if "半圈种植" in k:
                    split = self.var(0, self.cap)
                    self.m.add(split <= v)
                    item = SPECS[k]["配方"]
                    self.supply[i][item, 20].append(-split)
                    self.supply[i][item, 10].append(2 * split)
                    half[k] = split
            self.half.append(half)
            for s in range(3):
                self.m.add(self.shape[i][s] == sum(v for k, v in row.items() if SHAPE[k] == s))
        for k, n in self.p["规格"].items():
            self.m.add(sum(row[k] for row in self.counts) == n)

    def disjoint(self, a, b):
        x, y, w, h = a
        X, Y, W, H = b
        self.m.add_bool_or(
            [self.ge(X, x + w), self.ge(Y, y + h), self.ge(x, X + W), self.ge(y, Y + H)]
        )

    def facilities(self):
        p = self.p
        types = Counter(ore for side, t, ore in walls(p))
        self.wallcounts = [[] for _ in self.rows]
        for i, ids in enumerate(self.layout.leaves):
            for side, edge_id in [("左", ids[0]), ("下", ids[3])]:
                if edge_id != (-1 if side == "左" else -4) or not self.layout.wall_starts[side]:
                    continue
                ores = {ore: self.var(0, n) for ore, n in types.items()}
                self.ores[i, side] = ores
                self.bound(sum(ores.values()), ("wall", i, side), "eq")
                self.wallcounts[i].extend(ores.values())
                for ore, count in ores.items():
                    self.supply[i][ore, 20].append(count)
        for ore, n in types.items():
            self.m.add(sum(row[ore] for row in self.ores.values()) == n)
        self.fixed = [4 * sum(counts) for counts in self.wallcounts]
        W, H = p["框"][2:]
        for name, size in [("核心", 9), ("空地", 6)]:
            if name not in p:
                continue
            X, Y = self.var(0, W - size), self.var(0, H - size)
            axis = self.flag() if name == "核心" else None  # 1 = 上下
            for A, B, s in self.objectlist:
                self.disjoint((A, B, s, s), (X, Y, size, size))
            self.objectlist.append((X, Y, size))
            for side, t, _ in walls(p):
                if side == "左":
                    footprint, front = (0, t, 1, 3), (1, t + 1, 1, 1)
                else:
                    footprint, front = (t, H - 1, 3, 1), (t + 1, H - 2, 1, 1)
                self.disjoint((X, Y, size, size), footprint)
                self.disjoint((X, Y, size, size), front)
            owners = []
            for i, (x, y, u, v) in enumerate(self.g.bounds):
                on = self.flag()
                owners.append(on)
                padX = 1 - axis if name == "核心" else 0
                padY = axis if name == "核心" else 0
                for expr in [
                    X >= x + padX,
                    Y >= y + padY,
                    X + size + padX <= u,
                    Y + size + padY <= v,
                ]:
                    self.guarded(self.m.add(expr).only_enforce_if(on), ("rect", i), "eq")
                self.fixed[i] += size * size * on
                if name == "核心":
                    for r in p[name]["出矿"]:
                        self.supply[i][r["矿"], 20].append(r["数"] * on)
                    for tag in demand_rows(p[name]["收货"]):
                        self.demand[i][tag].append(on)
            self.m.add(sum(owners) == 1)
            self.fixtures[name] = (X, Y, axis, owners)

    def flow(self):
        tags = sorted(set().union(*(r.keys() for r in self.supply + self.demand)))
        self.tags = tags
        for i, j, axis in self.layout.seams:
            key = ("seam", i, j, axis)
            cap = self.g.get(key)
            edgevars = []
            for a, b, side, other in [
                (i, j, 1 if axis == 0 else 2, 3 if axis == 0 else 0),
                (j, i, 3 if axis == 0 else 0, 1 if axis == 0 else 2),
            ]:
                for tag in tags:
                    v = self.var(0, max(self.layout.w, self.layout.h))
                    self.ports[a][tag, side, "出"].append(v)
                    self.ports[b][tag, other, "进"].append(v)
                    self.arcs.append((a, b, tag, v))
                    edgevars.append(v)
            total = sum(edgevars)
            self.bound(total, key)
            if self.objectlist and not (isinstance(cap, int) and cap == 0):
                sk = ("segment", i, j, axis)
                avail = fixture_capacity(self, self.g.get(sk), axis, self.objectlist, cap)
                self.guarded(self.m.add(total <= avail), sk, "eq")
        target = Counter((r["货"], r["速"]) for r in self.p["过界带"])
        for tag, n in target.items():
            for i, ids in enumerate(self.layout.leaves):
                if ids[2] != -3:
                    continue
                v = self.var(0, n)
                self.bound(v, ("exit", i))
                self.ports[i][tag, 1, "出"].append(v)
                self.exits[i, tag] = v
            self.m.add(sum(v for (i, t), v in self.exits.items() if t == tag) == n)
        self.cross = sum(v for *_, v in self.arcs)

    def transport(self):
        for i in self.rows:
            groups = {k: sum(v) for k, v in self.ports[i].items()}
            incoming = sum(v for (t, s, d), v in groups.items() if d == "进")
            sinks = sum(sum(v) for v in self.demand[i].values())
            through = []
            middle = []
            shares = defaultdict(list)
            for tag in self.tags:
                ins = [groups.get((tag, s, "进"), 0) for s in range(4)]
                outs = [groups.get((tag, s, "出"), 0) for s in range(4)]
                demand = sum(self.demand[i][tag])
                self.m.add(sum(self.supply[i][tag]) + sum(ins) == demand + sum(outs))
                via = self.var(0, 280)
                self.m.add(via >= sum(ins) - demand)
                through.append(via)
                in_shared = defaultdict(list)
                out_shared = defaultdict(list)
                for s in range(4):
                    if isinstance(ins[s], int) and not ins[s]:
                        continue
                    opp = (s + 2) % 4
                    key = ("distance", i, int(s % 2 == 0))
                    # A forced opposite-face run needs the intervening cells.
                    req = self.var(0, 70)
                    self.m.add(req >= ins[s] - demand - sum(outs[:opp] + outs[opp + 1 :]))
                    length = self.g.get(key)
                    prod = self.product(length, req, 4900)
                    if self.linear:
                        floor = self.var(0, 4900)
                        self.guarded(self.m.add(floor >= prod), key, "ge")
                        prod = floor
                    middle.append(prod)
                    for t, send in enumerate(outs):
                        if t == s or (isinstance(send, int) and not send):
                            continue
                        a, b = sorted((s, t))
                        v = self.var(0, 70 if t == opp else 1)
                        in_shared[s].append(v)
                        out_shared[t].append(v)
                        shares[a, b].append(v)
                for side, vs in in_shared.items():
                    self.m.add(sum(vs) <= ins[side])
                for side, vs in out_shared.items():
                    self.m.add(sum(vs) <= outs[side])
            for (a, b), vs in shares.items():
                if b - a == 2:
                    self.bound(sum(vs), ("opposite", i, int(a == 0)))
                else:
                    self.m.add(sum(vs) <= 1)
            shared = sum(sum(vs) for vs in shares.values())
            avail = self.var(0, 4900)
            self.bound(avail + self.body[i] + self.fixed[i], ("area", i))
            self.m.add(avail >= incoming)
            self.m.add(2 * avail >= incoming + sinks)
            floor = 2 * (incoming + sum(through) - shared) + sum(middle)
            self.m.add(2 * avail >= floor)
            self.m.add(2 * avail >= floor + sinks - incoming + sum(through))

    def decode(self, solver):
        V = solver.value
        plans = []
        for i, rs in enumerate(self.g.bounds):
            x, y, u, v = map(V, rs)
            q = dict(
                版本=1,
                框=[x, y, u - x, v - y],
                规格={k: V(n) for k, n in self.counts[i].items() if V(n)},
                过界带=[],
            )
            for (j, s), ore in self.ores.items():
                if j != i:
                    continue
                axis = int(s == "左")
                starts = [t for t in self.layout.wall_starts[s] if (x, y)[axis] <= t < (u, v)[axis]]
                labels = [name for name, n in ore.items() for _ in range(V(n))]
                for t, name in zip(starts, labels, strict=True):
                    q.setdefault("墙口", []).append(dict(边=s, 起=t - (x, y)[axis], 数=1, 矿=name))
            for name, (X, Y, ax, owners) in self.fixtures.items():
                if V(owners[i]):
                    pos = [V(X), V(Y)]
                    q[name] = (
                        dict(self.p[name], 位置=pos, 出矿轴="上下" if V(ax) else "左右")
                        if name == "核心"
                        else pos
                    )
            plans.append(
                dict(
                    合同=q,
                    半圈拆分={k: V(v) for k, v in self.half[i].items()},
                    电桩=V(self.poles[i]),
                )
            )
        sides = {
            (a, b): s
            for i, j, ax in self.layout.seams
            for a, b, s in [(i, j, "右" if ax == 0 else "下"), (j, i, "左" if ax == 0 else "上")]
        }
        lines = []
        for a, b, (item, rate), v in self.arcs:
            n = V(v)
            if n:
                lines.append([a, b, item, rate, n])
                for i, j, d in [(a, b, "出"), (b, a, "进")]:
                    plans[i]["合同"]["过界带"].extend(
                        dict(边=sides[i, j], 向=d, 货=item, 速=rate) for _ in range(n)
                    )
        for (i, (item, rate)), v in self.exits.items():
            plans[i]["合同"]["过界带"].extend(
                dict(边="右", 向="出", 货=item, 速=rate) for _ in range(V(v))
            )
        return dict(块=plans, 线路=lines)
