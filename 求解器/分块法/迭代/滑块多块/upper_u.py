"""一级大区切分（支持归档 A1/A2 树切与 FreeUpper 自由长方形无缝铺满对比）。"""

from collections import Counter, defaultdict
from time import monotonic

from allocation import Allocation
from balance import sample
from common_u import (
    OK,
    SIDES,
    SIZES3,
    Upper as ArchivedUpper,
    body_area,
    cp,
    demand_rows,
    digest,
    solve,
    validate_contract,
    wall_cells,
    walls,
)
from geometry import fixture_capacity
from library_soft import literal
from split_u import (
    FreeFeatures,
    FreeRectLayout,
    LeafLayout,
    add_geometry_hints,
    arcs_for,
    classify_tiling,
    sample_free,
)


class Upper(ArchivedUpper):
    def __init__(self, parent, k, cap, method):
        self.parent = parent
        p = dict(parent, 框=[0, 0, *parent["框"][2:]])
        Allocation.__init__(self, LeafLayout(p, k, method), cap)

    def transport(self):
        tot_body = max(1, body_area(self.p))
        area = self.layout.w * self.layout.h
        tot_net = (
            area
            - tot_body
            - 4 * wall_cells(self.p)
            - 177 * int("核心" in self.p)
            - 36 * int("空地" in self.p)
        )
        self.target_pct = max(15, 100 * tot_net // tot_body)
        avg_body = tot_body // self.K
        self.max_deviation = self.var(0, area)
        self.count_deviation = self.var(0, tot_body)
        self.deficits = []
        self.load = []
        for i in self.rows:
            pins = self.ports[i]
            for tag in self.tags:
                net = sum(
                    sum(pins[tag, d, "进"]) - sum(pins[tag, d, "出"]) for d in range(4)
                )
                self.m.add(net + sum(self.supply[i][tag]) == sum(self.demand[i][tag]))
            x, y, u, v = self.g.bounds[i]
            for d in range(4):
                self.m.add(
                    sum(sum(vs) for (_, side, _), vs in pins.items() if side == d)
                    <= (v - y if d % 2 else u - x)
                )
            tot_pins = sum(sum(vs) for vs in pins.values())
            space = self.g.get(("area", i)) - self.body[i] - self.fixed[i]
            if "核心" in self.fixtures:
                space -= 96 * self.fixtures["核心"][3][i]
            self.load.append(self.body[i] + self.fixed[i] + tot_pins)
            di = self.var(0, area)
            self.deficits.append(di)
            self.m.add(
                100 * (space + di) >= self.target_pct * self.body[i] + 100 * tot_pins
            )
            self.m.add(self.max_deviation >= di)
            for delta in (self.body[i] - avg_body, avg_body - self.body[i]):
                self.m.add(self.count_deviation >= delta)
        self.m.minimize(
            500 * self.cross
            + 900 * self.max_deviation
            + 220 * sum(self.deficits)
            + 2 * self.count_deviation
        )


class FreeUpper(Allocation):
    """在一级 70×70 用 K 个自由长方形（含非贯通错缝/风车形）无缝铺满并分配大区。"""

    def __init__(self, parent, k, cap):
        self.parent = parent
        self.dir_arcs = []
        self.literals = {}
        p = dict(parent, 框=[0, 0, *parent["框"][2:]])
        layout = FreeRectLayout(p, k, envelope=False, min_dim=6)
        super().__init__(layout, cap)

    def machines(self):
        self.g = FreeFeatures(self.layout, self.m)
        super().machines()

    def facilities(self):
        p = self.p
        types = Counter(ore for _, _, ore in walls(p))
        self.wallcounts = [[] for _ in self.rows]

        # 贴左墙或下墙的自由块：起止坐标落在墙口允许格点上，且按覆盖区间精确计数墙口
        for side, ax, touch_idx in (("左", 1, 3), ("下", 0, 2)):
            starts = self.layout.wall_starts[side]
            if not starts:
                continue
            allowed_dom = cp.Domain.from_values(self.layout.allowed[ax])
            table = [(k_pos, sum(e + 3 <= k_pos for e in starts)) for k_pos in self.layout.allowed[ax]]
            for i in self.rows:
                touch = self.layout.touch_outer[i][touch_idx]
                x, y, u, v = self.g.bounds[i]
                lo_c, hi_c = (y, v) if ax == 1 else (x, u)
                # 当贴墙时，lo_c 与 hi_c 不可切穿任何 3 格取货口
                lo_al = self.m.new_int_var_from_domain(allowed_dom, "")
                hi_al = self.m.new_int_var_from_domain(allowed_dom, "")
                self.m.add(lo_c == lo_al).only_enforce_if(touch)
                self.m.add(hi_c == hi_al).only_enforce_if(touch)
                r_lo = self.var(0, len(starts))
                r_hi = self.var(0, len(starts))
                self.m.add_allowed_assignments([lo_al, r_lo], table)
                self.m.add_allowed_assignments([hi_al, r_hi], table)
                ores = {ore: self.var(0, n) for ore, n in types.items()}
                self.ores[i, side] = ores
                self.m.add(sum(ores.values()) == r_hi - r_lo).only_enforce_if(touch)
                self.m.add(sum(ores.values()) == 0).only_enforce_if(~touch)
                self.wallcounts[i].extend(ores.values())
                for ore, cnt in ores.items():
                    self.supply[i][ore, 20].append(cnt)
        for ore, n in types.items():
            self.m.add(sum(row[ore] for row in self.ores.values()) == n)

        self.fixed = [4 * sum(counts) for counts in self.wallcounts]
        W, H = p["框"][2:]
        for name, size in [("核心", 9), ("空地", 6)]:
            if name not in p:
                continue
            X, Y = self.var(0, W - size), self.var(0, H - size)
            axis = self.flag() if name == "核心" else None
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
                    self.m.add(expr).only_enforce_if(on)
                self.fixed[i] += size * size * on
                if name == "核心":
                    for r in p[name]["出矿"]:
                        self.supply[i][r["矿"], 20].append(r["数"] * on)
                    for tag in demand_rows(p[name]["收货"]):
                        self.demand[i][tag].append(on)
            self.m.add_exactly_one(owners)
            self.fixtures[name] = (X, Y, axis, owners)
        self.boxes = []

    def flow(self):
        tags = sorted(set().union(*(r.keys() for r in self.supply + self.demand)))
        target = Counter((r["货"], r["速"]) for r in self.p["过界带"])
        tags = sorted(set(tags) | set(target))
        self.tags = tags
        max_dim = max(self.layout.w, self.layout.h)
        wall_occ = {}
        for axis, side, lim in ((1, "左", self.layout.h), (0, "下", self.layout.w)):
            starts = self.layout.wall_starts[side]
            if starts:
                wall_occ[axis] = [
                    int(any(t <= k_pos <= t + 3 for t in starts))
                    for k_pos in range(lim + 1)
                ]

        for i in range(self.K):
            xi, yi, ui, vi = self.g.bounds[i]
            for j in range(i + 1, self.K):
                xj, yj, uj, vj = self.g.bounds[j]
                adjs = []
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
                    adjs.append(adj)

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
                        for tag in tags:
                            z = self.var(0, max_dim)
                            self.ports[a][tag, sa, "出"].append(z)
                            self.ports[b][tag, sb, "进"].append(z)
                            self.arcs.append((a, b, tag, z))
                            self.dir_arcs.append((i, j, SIDES[d], a, b, tag, z))
                            vs.append(z)
                    self.m.add(sum(vs) == 0).only_enforce_if(~adj)
                    self.m.add(sum(vs) <= ov).only_enforce_if(adj)
                self.m.add_at_most_one(adjs)

        for tag, n in target.items():
            for i in self.rows:
                t_right = self.layout.touch_outer[i][1]
                v = self.var(0, n)
                self.m.add(v == 0).only_enforce_if(~t_right)
                self.m.add(v <= self.layout.heights[i]).only_enforce_if(t_right)
                self.ports[i][tag, 1, "出"].append(v)
                self.exits[i, tag] = v
            self.m.add(sum(v for (_, t), v in self.exits.items() if t == tag) == n)
        self.cross = sum(v for *_, v in self.arcs)

    def transport(self):
        tot_body = max(1, body_area(self.p))
        area = self.layout.w * self.layout.h
        tot_net = (
            area
            - tot_body
            - 4 * wall_cells(self.p)
            - 177 * int("核心" in self.p)
            - 36 * int("空地" in self.p)
        )
        self.target_pct = max(15, 100 * tot_net // tot_body)
        self.max_deviation = self.var(0, area)
        self.deficits = []
        for i in self.rows:
            pins = self.ports[i]
            for tag in self.tags:
                net = sum(
                    sum(pins[tag, d, "进"]) - sum(pins[tag, d, "出"]) for d in range(4)
                )
                self.m.add(net + sum(self.supply[i][tag]) == sum(self.demand[i][tag]))
            w, h = self.layout.widths[i], self.layout.heights[i]
            for d in range(4):
                self.m.add(
                    sum(sum(vs) for (_, side, _), vs in pins.items() if side == d)
                    <= (h if d % 2 else w)
                )
            tot_pins = sum(sum(vs) for vs in pins.values())
            space = self.g.get(("area", i)) - self.body[i] - self.fixed[i]
            if "核心" in self.fixtures:
                space -= 96 * self.fixtures["核心"][3][i]
            di = self.var(0, area)
            self.deficits.append(di)
            self.m.add(
                100 * (space + di) >= self.target_pct * self.body[i] + 100 * tot_pins
            )
            self.m.add(self.max_deviation >= di)
            # 每个大区非空：要么有机器，要么有核心，要么有预留空地
            has_c = self.fixtures["核心"][3][i] if "核心" in self.fixtures else 0
            has_r = self.fixtures["空地"][3][i] if "空地" in self.fixtures else 0
            self.m.add(sum(self.shape[i]) + has_c + has_r >= 1)
        self.m.minimize(
            500 * self.cross + 900 * self.max_deviation + 220 * sum(self.deficits)
        )

    def plan(self, solver):
        V = solver.value
        ox, oy = self.parent["框"][:2]
        qs = []
        for i, rs in enumerate(self.g.bounds):
            x, y, u, v = map(V, rs)
            q = dict(
                版本=1,
                框=[x + ox, y + oy, u - x, v - y],
                规格={k: V(n) for k, n in self.counts[i].items() if V(n)},
                过界带=[],
            )
            for (j, s), ore in self.ores.items():
                if j != i or not sum(V(n) for n in ore.values()):
                    continue
                axis = int(s == "左")
                starts = [
                    t
                    for t in self.layout.wall_starts[s]
                    if (x, y)[axis] <= t < (u, v)[axis]
                ]
                labels = [name for name, n in ore.items() for _ in range(V(n))]
                for t, name in zip(starts, labels, strict=True):
                    q.setdefault("墙口", []).append(
                        dict(边=s, 起=t - (x, y)[axis], 数=1, 矿=name)
                    )
            for name, (X, Y, ax, owners) in self.fixtures.items():
                if V(owners[i]):
                    pos = [V(X) + ox, V(Y) + oy]
                    q[name] = (
                        dict(
                            self.p[name],
                            位置=pos,
                            出矿轴="上下" if V(ax) else "左右",
                        )
                        if name == "核心"
                        else pos
                    )
            qs.append(q)

        root = dict(self.parent)
        for key in ("核心", "空地"):
            if key in root:
                root[key] = next(q[key] for q in qs if key in q)
        from common_u import sections

        outer = sections(root)
        _, actual = arcs_for(qs, root, outer)
        seg = [[] for _ in qs]
        emitted = []
        for (i, (item, rate)), z in sorted(self.exits.items()):
            ext_j = next(
                j
                for j, r in enumerate(outer)
                if (r["side"], r["io"], r["item"], r["rate"]) == ("右", "出", item, rate)
            )
            emitted.append(((i, ext_j, "outer"), None, (item, rate), z))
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
                r = outer[j]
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
        used = sum(n for (_, pair, _, _), n in zip(emitted, amount) if pair)
        return dict(
            blocks=qs,
            segments=seg,
            cross=used,
            tiling=classify_tiling(root["框"], [q["框"] for q in qs]),
        )


def project_core(a):
    """Any accepted core leaf is a subset of its macro and needs four clear faces."""
    if "空地" in a.fixtures:
        sx, sy, _, _ = a.fixtures["空地"]
        a.m.add(sx >= 3)
        a.m.add(sy <= 61)
    if "核心" not in a.fixtures:
        return
    X, Y, axis, owners = a.fixtures["核心"]
    dx, dy = 2 - axis, 1 + axis
    a.m.add(X - dx >= 8)
    a.m.add(Y + 9 + dy <= 62)
    ring = (X - dx, Y - dy, 9 + 2 * dx, 9 + 2 * dy)
    for i, (x, y, u, v) in enumerate(a.g.bounds):
        for cond in (X >= x + dx, Y >= y + dy, X + 9 + dx <= u, Y + 9 + dy <= v):
            a.m.add(cond).only_enforce_if(owners[i])
    if "空地" in a.fixtures:
        sx, sy, _, _ = a.fixtures["空地"]
        a.disjoint(ring, (sx, sy, 6, 6))
    for side, t, _ in walls(a.p):
        fixture = (0, t, 2, 3) if side == "左" else (t, a.layout.h - 2, 3, 2)
        a.disjoint(ring, fixture)


def fixture_terms(a, i, f):
    """Local macro fixtures. Wall starts are fixed by the cutting grid; ore counts are decisions."""
    x, y, u, v = a.g.bounds[i]
    for key, name in (("core", "核心"), ("reserve", "空地")):
        if name not in a.fixtures:
            if f[key]:
                yield 0, "eq", 1
            continue
        X, Y, axis, owners = a.fixtures[name]
        yield owners[i], "eq", int(bool(f[key]))
        if key == "core" and f[key]:
            omit = {"位置", "出矿轴"}
            yield int(
                {k: val for k, val in a.p[name].items() if k not in omit}
                == {k: val for k, val in f[key].items() if k not in omit}
            ), "eq", 1
        if f[key]:
            pos = f[key]["位置"] if key == "core" else f[key]
            yield X - x, "eq", pos[0]
            yield Y - y, "eq", pos[1]
            if key == "core":
                yield axis, "eq", int(f[key]["出矿轴"] == "上下")
    for side in ("左", "下"):
        required = [(t, ore, depth) for s, t, ore, depth in f["walls"] if s == side]
        ores = a.ores.get((i, side), {})
        inventory = Counter(ore for t, ore, _ in required)
        if required and [o for _, o, _ in sorted(required)] != [
            o for o in ores for _ in range(inventory[o])
        ]:
            yield 0, "eq", 1
        for ore in set(ores) | set(inventory):
            yield ores.get(ore, 0), "eq", inventory[ore]
        for t, ore, depth in required:
            shift = y if side == "左" else x
            yield (v - y if side == "左" else u - x), "ge", t + 3
            offsets = [
                literal(a, start - shift, "eq", t)
                for start in a.layout.wall_starts[side]
            ]
            yield sum(offsets), "ge", 1
            if side == "下":
                yield v - y, "eq", depth + 1


def install_macro_guards(a, cuts, avoid):
    from district import orientations

    if not hasattr(a, "literals"):
        a.literals = {}

    def exclude(terms):
        flags = [literal(a, *t) for t in terms]
        a.m.add_bool_or([1 - f if isinstance(f, int) else ~f for f in flags])

    for i, (x, y, u, v) in enumerate(a.g.bounds):
        for cut in cuts:
            if cut["kind"] == "region_wide":
                # region_wide 只排除了可切分子树，单块直解仍须在节点内先试
                continue
            for r in orientations(cut["kind"], cut["rule"]):
                terms = list(fixture_terms(a, i, r["fixture"]))
                if cut["kind"] == "pack":
                    terms.extend(
                        (z, "ge", n) for z, n in zip(a.shape[i], r["shapes"]) if n
                    )
                    op = "le"
                else:
                    row = a.counts[i]
                    terms.extend((z, "eq", r["specs"].get(k, 0)) for k, z in row.items())
                    if set(r["specs"]) - row.keys():
                        continue
                    for side, io, item, rate, n in r["face"]:
                        terms.append(
                            (
                                sum(
                                    a.ports[i].get(
                                        ((item, rate), SIDES.index(side), io), ()
                                    )
                                ),
                                "eq",
                                n,
                            )
                        )
                    terms.append(
                        (
                            sum(sum(vs) for vs in a.ports[i].values()),
                            "eq",
                            sum(p[-1] for p in r["face"]),
                        )
                    )
                    boxes = Counter(digest(b) for b in r.get("boxes", []))
                    ids = [digest(b) for b in a.p.get("成品箱", [])]
                    for key in set(ids) | set(boxes):
                        terms.append(
                            (
                                sum(o[i] for k, o in zip(ids, a.boxes) if k == key),
                                "eq",
                                boxes[key],
                            )
                        )
                    op = "eq" if r["face"] else "le"
                terms.extend(
                    (z, op, n)
                    for z, n in ((u - x, r["w"]), (v - y, r["h"]))
                    if n is not None
                )
                exclude(terms)
        for r in avoid:
            terms = [
                (u - x, "le", r["w"]),
                (v - y, "le", r["h"]),
                (sum(a.wallcounts[i]), "ge", r["walls"]),
            ]
            terms.extend((z, "ge", n) for z, n in zip(a.shape[i], r["shapes"]) if n)
            exclude(terms)


def macro_free(parent, k, cap, cuts, avoid, seed, end, workers):
    start = monotonic()
    a = FreeUpper(parent, k, cap)
    project_core(a)
    install_macro_guards(a, [], avoid)
    wall_hulls = [
        (0, t, 2, 3) if s == "左" else (t, a.layout.h - 2, 3, 2)
        for s, t, _ in walls(a.p)
    ]
    hinted = sample_free(a.layout.w, a.layout.h, k, seed, hulls=wall_hulls, min_dim=12)
    pilot = a.m.clone()
    if hinted:
        for i, (bx, by, bu, bv) in enumerate(hinted):
            for var, val in zip(a.layout.rects[i], (bx, by, bu, bv)):
                pilot.add(pilot.get_int_var_from_proto_index(var.index) == val)
    ps, pr = solve(pilot, start + (end - start) * 0.35, seed, workers)
    hits = []
    if cuts and pr in OK:
        from district import guard_matches, orientations

        candidate = a.plan(ps)
        for i, q in enumerate(candidate["blocks"]):
            for c in cuts:
                if c["kind"] == "region_wide":
                    continue
                if any(
                    guard_matches(c["kind"], r, q)
                    for r in orientations(c["kind"], c["rule"])
                ):
                    hits.append(
                        dict(
                            id=digest(c["rule"]),
                            i=i,
                            box=q["框"],
                            source_i=c["source"]["i"],
                            source_box=c["source"]["q"]["框"],
                            source_method=c["source"]["method"],
                            method="自由",
                        )
                    )
    install_macro_guards(a, cuts, [])
    if pr in OK and not hits:
        for j, v in enumerate(ps.response_proto.solution):
            a.m.add_hint(a.m.get_int_var_from_proto_index(j), v)
    elif hinted:
        add_geometry_hints(a, hinted)
    s, st = solve(a.m, end, seed, workers)
    if pr in OK and not hits and (st not in OK or ps.objective_value < s.objective_value):
        s, st = ps, pr
    rec = dict(
        status=st,
        pilot=pr,
        pilot_hits=hits,
        seconds=monotonic() - start,
        method="自由",
        avoid=len(avoid),
        cuts=len(cuts),
    )
    if st not in OK:
        return None, None, rec
    plan = a.plan(s)
    rec["tiling"] = plan["tiling"]
    rec["cross"] = plan["cross"]
    rec["objective"] = s.objective_value
    return plan, None, rec


def macro(parent, k, cap, method, cuts, avoid, seed, end, workers):
    if method == "自由":
        return macro_free(parent, k, cap, cuts, avoid, seed, end, workers)
    start = monotonic()
    a = Upper(parent, k, cap, method)
    project_core(a)

    for i, j, axis in a.layout.seams:
        if a.objectlist:
            raw = a.g.get(("seam", i, j, axis))
            cap_var = fixture_capacity(
                a, a.g.get(("segment", i, j, axis)), axis, a.objectlist, raw
            )
            a.m.add(sum(z for u, v, _, z in a.arcs if {u, v} == {i, j}) <= cap_var)
    install_macro_guards(a, [], avoid)
    pilot = a.m.clone()
    for z, value in zip(a.layout.cuts, sample(a.layout, seed) or ()):
        pilot.add(z == value)
    ps, pr = solve(pilot, start + (end - start) * 0.35, seed, workers)
    hits = []
    if cuts and pr in OK:
        from district import guard_matches, orientations

        candidate = a.plan(ps)
        for i, q in enumerate(candidate["blocks"]):
            for c in cuts:
                if c["kind"] == "region_wide":
                    continue
                if any(
                    guard_matches(c["kind"], r, q)
                    for r in orientations(c["kind"], c["rule"])
                ):
                    hits.append(
                        dict(
                            id=digest(c["rule"]),
                            i=i,
                            box=q["框"],
                            source_i=c["source"]["i"],
                            source_box=c["source"]["q"]["框"],
                            source_method=c["source"]["method"],
                            method=method,
                        )
                    )
    install_macro_guards(a, cuts, [])
    if pr in OK and not hits:
        for j, v in enumerate(ps.response_proto.solution):
            a.m.add_hint(a.m.get_int_var_from_proto_index(j), v)
    s, st = solve(a.m, end, seed, workers)
    if pr in OK and not hits and (st not in OK or ps.objective_value < s.objective_value):
        s, st = ps, pr
    rec = dict(
        status=st,
        pilot=pr,
        pilot_hits=hits,
        seconds=monotonic() - start,
        method=method,
        avoid=len(avoid),
        cuts=len(cuts),
    )
    if st not in OK:
        return None, None, rec
    plan = a.plan(s)
    rec["tiling"] = classify_tiling(parent["框"], [q["框"] for q in plan["blocks"]])
    rec["cross"] = plan["cross"]
    rec["objective"] = s.objective_value
    return plan, None, rec
