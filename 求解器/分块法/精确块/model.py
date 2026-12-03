"""点对点可行性模型。坐标与方向直接使用下层的绝对屏幕坐标。"""

from collections import Counter, defaultdict
from functools import lru_cache
from ortools.sat.python import cp_model as cp
from config import SPECS, SIZES
from irregular import FIELDS, interfaces
from common import SIDES, step, edge, rect_cells, demand_rows
from problem import geometry, core_options


def loads(rows):
    return [(item, rate) for item, _, rates in rows for rate in rates]


def roles(p):
    """计算逐标签收支。每株半圈种植可任选一个满口或两个半口。"""
    units = []
    balance = Counter()
    half = Counter()
    for key, n in p["规格"].items():
        r = SPECS[key]
        ins, outs = loads(r["进货"]), loads(r["出货"])
        if "半圈种植" in key:
            half[outs[0][0]] += n
        for _ in range(n):
            balance.update(outs)
            balance.subtract(ins)
        units.append((key, n, ins, outs, dict(kind=r["机型"], spec=key)))
    for r in interfaces(p):
        balance[r["货"], r["速"]] += 1 if r["向"] == "进" else -1
    for r in p.get("墙口", []) + p.get("核心", {}).get("出矿", []):
        balance[r["矿"], 20] += r["数"]
    for i, box in enumerate(p.get("成品箱", [])):
        ins = demand_rows(box["收货"])
        units.append((f"箱{i}", 1, ins, [], dict(kind="协议储存箱", box=i)))
        balance.subtract(ins)
    balance.subtract(demand_rows(p.get("核心", {}).get("收货", [])))
    split = {}
    for item, count in half.items():
        n = min(count, max(0, balance[item, 20]))
        split[item] = n
        balance[item, 20] -= n
        balance[item, 10] += 2 * n
    if any(balance.values()):
        raise ValueError(f"需要分汇，逐标签余量 {dict(balance)}")
    for key, n, ins, outs, fields in units:
        if "半圈种植" in key:
            item = outs[0][0]
            k = split[item]
            if k:
                yield key + "双口", k, ins, [(item, 10)] * 2, fields
            n -= k
        if n:
            yield key, n, ins, outs, fields


class Block:
    def __init__(self, p, order, direct=False, outside=False, minimize=False):
        self.direct = direct
        self.outside = outside and FIELDS.isdisjoint(p)
        self.p = p
        self.m = m = cp.CpModel()
        self.blocked = set(map(tuple, p.get("禁用格", [])))
        self.grid = sorted(rect_cells(p["框"]) - self.blocked)
        self.places = []
        self.pins = []
        self.mouths = defaultdict(list)
        self.cover = defaultdict(list)
        self.tags = {}
        self.core_choices = []
        self.arc = {}
        self.color = {}
        self.belt, self.bridge, self.track = {}, {}, {}
        for c in self.grid:
            for d in range(4):
                self.arc[c, d] = m.new_bool_var("")
            self.belt[c], self.bridge[c], self.track[c] = [
                m.new_bool_var("") for _ in range(3)
            ]
            m.add(self.track[c] == self.belt[c] + self.bridge[c])
        self.existing = p.get("现有桩", [])
        self.existing_cells = {
            c for x, y in self.existing for c in rect_cells([x, y, 2, 2])
        }
        self.external = defaultdict(list)
        shared_cells = self.boundary()
        fixed = set()
        for _, rect in geometry(p):
            occ = rect_cells(rect)
            if fixed & occ or not occ.issubset(self.grid):
                m.add_bool_or([])
            fixed |= occ
        self.fixed = fixed | self.blocked
        self.facilities()
        self.poles = {}
        x, y, w, h = p["框"]
        positions = ((i, j) for i in range(x, x + w - 1) for j in range(y, y + h - 1))
        if self.outside:
            positions = sorted(
                {(i, j) for i in range(x, x + w - 1) for j in (y - 2, y + h)}
                | {(i, j) for i in (x - 2, x + w) for j in range(y, y + h - 1)}
            )
        for i, j in positions if p.get("允许新桩", True) else ():
            if rect_cells([i, j, 2, 2]) & (self.blocked | self.existing_cells):
                continue
            if not (0 <= i <= 68 and 0 <= j <= 68):
                continue
            v = m.new_bool_var("")
            self.poles[i, j] = v
            for c in rect_cells([i, j, 2, 2]):
                self.cover[c].append(v)
        if self.outside:
            # The first cell across an active interface must be available to its belt.
            for _, c, d, _, _, pin in self.pins:
                self.cover[step(c, d)].append(pin)
            for vs in self.cover.values():
                m.add_at_most_one(vs)
        self.machines()
        for c in self.grid:
            m.add(sum(self.cover[c]) + self.track[c] <= int(c not in fixed))
        self.transport(order)
        if minimize:
            # A belt can serve one input and one output on different faces.
            # Each remaining internal route uses at least one of two transport axes.
            inputs = sum(r["向"] == "进" for r in interfaces(p))
            sinks = sum(n * len(ins) for _, n, ins, _, _ in roles(p))
            sinks += len(demand_rows(p.get("核心", {}).get("收货", [])))
            internal = max(0, sinks - inputs)
            outputs = len(interfaces(p)) - inputs
            pairs = min(shared_cells, inputs, outputs)
            boundary_tracks = inputs if direct else inputs + outputs - pairs
            track_floor = boundary_tracks + (internal + 1) // 2
            m.add(sum(self.track.values()) >= track_floor)
            powered_units = any(p["规格"].values()) or bool(p.get("成品箱"))
            needs_pole = powered_units and not self.outside and not p.get("现有桩")
            if needs_pole:
                m.add(sum(self.poles.values()) >= 1)
            self.cost_floor = track_floor + (4 if needs_pole else 0)
            m.minimize(
                sum(self.track.values())
                + (0 if self.outside else 4 * sum(self.poles.values()))
            )

    def tag(self, label):
        return self.tags.setdefault(label, len(self.tags) + 1)

    def boundary(self):
        p, m = self.p, self.m
        x, y, w, h = p["框"]
        candidates = defaultdict(list)
        bycell = defaultdict(list)
        internal_cells = {tuple(r["位置"]) for r in p.get("内部口", [])}
        for i, r in enumerate(interfaces(p)):
            s = r["边"]
            label = self.tag((r["货"], r["速"]))
            group = (s, r["向"], label, r.get("格"), tuple(r.get("位置", ())))
            candidates[group].append(i)
        for (s, io, label, slot, pos), ids in candidates.items():
            d = SIDES.index(s)
            opts = []
            for t in (range(1) if pos else range(h if d % 2 else w)):
                if slot is not None and t != slot:
                    continue
                c = pos or edge(p["框"], s, t)
                if c not in self.track:
                    continue
                n = step(c, d)
                if n in self.existing_cells or not all(0 <= a < 70 for a in n):
                    continue
                v = m.new_bool_var("")
                bycell[c].append((d, io, bool(pos), v))
                self.external[c, d, io].append(v)
                if not self.direct or io == "进":
                    m.add(v <= self.track[c])
                self.pins.append((ids, c, d, io, label, v))
                opts.append(v)
            m.add(sum(opts) == len(ids))
        shared_cells = 0
        for c, pins in bycell.items():
            by_face = defaultdict(list)
            for d, io, internal, v in pins:
                by_face[d].append(v)
            if c not in internal_cells or len(by_face) == 1:
                m.add_at_most_one(v for _, _, _, v in pins)
                continue
            for vs in by_face.values():
                m.add_at_most_one(vs)
            # Ordinary frame slots retain their one-per-cell convention.
            frame_pins = [v for _, _, internal, v in pins if not internal]
            if len(frame_pins) > 1:
                m.add_at_most_one(frame_pins)
            if len({io for _, io, _, _ in pins}) == 2:
                shared_cells += 1
        return shared_cells

    def register(self, ports, outgoing, labels, active, direct=False):
        """把真实端口（含未指派的口）登记给桥。按端口组精确计各标签。"""
        m = self.m
        ports = [
            (c, d)
            for c, d in ports
            if (c, d) in self.arc
            and (
                (step(c, d), 0) in self.arc
                or (direct and self.external.get((c, d, "出")))
            )
        ]
        for c, d in ports:
            self.mouths[c, d, outgoing].append(active)
        arcs = [((c, d) if outgoing else (step(c, d), (d + 2) % 4)) for c, d in ports]
        m.add(sum(self.arc[a] for a in arcs) == len(labels)).only_enforce_if(active)
        for l, k in Counter(labels).items():
            tag = self.tag(l)
            flags = [self.is_color(a, tag) for a in arcs]
            m.add(sum(flags) == k).only_enforce_if(active)
        return [(a, self.arc[a]) for a in arcs]

    def is_color(self, a, tag):
        if (a, tag) not in self.color:
            self.color[a, tag] = self.m.new_bool_var("")
        return self.color[a, tag]

    def facilities(self):
        m, p = self.m, self.p
        for k, r in enumerate(p.get("墙口", [])):
            d = (SIDES.index(r["边"]) + 2) % 4
            for j in range(r["数"]):
                c = edge(p["框"], r["边"], r["起"] + 3 * j)
                mouth = edge(p["框"], r["边"], r["起"] + 3 * j + 1)
                v = m.new_constant(1)
                body = dict(
                    kind="仓库取货口",
                    name=f"墙{k}.{j}",
                    x=c[0],
                    y=c[1],
                    d=d,
                    item=r["矿"],
                )
                self.places.append(
                    (v, body, self.register([(mouth, d)], True, [(r["矿"], 20)], v), [])
                )
        if "核心" not in p:
            return
        core = p["核心"]
        rect = [*core["位置"], 9, 9]
        for axis, feeds in core_options(p):
            v = m.new_bool_var("")
            self.core_choices.append(v)
            core_body = (
                v,
                dict(
                    kind="协议核心", name="核心", x=rect[0], y=rect[1], d=0, axis=axis
                ),
                [],
                [],
            )
            self.places.append(core_body)
            inputs = []
            for s in SIDES:
                d = SIDES.index(s)
                if s not in axis:
                    inputs.extend((edge(rect, s, t), d) for t in range(1, 8))
                    continue
                slots = defaultdict(list)
                for t in (1, 4, 7):
                    c = edge(rect, s, t)
                    assignments = []
                    for item in sorted({item for side, item in feeds if side == s}):
                        z = m.new_bool_var("")
                        slots[item].append(z)
                        assignments.append(z)
                        a = self.register([(c, d)], True, [(item, 20)], z)
                        body = dict(
                            kind="核口",
                            name=f"核{s}{t}",
                            x=c[0],
                            y=c[1],
                            d=d,
                            side=s,
                            output=True,
                            item=item,
                            offset=t,
                        )
                        self.places.append((z, body, a, []))
                    idle = m.new_bool_var("")
                    m.add(sum(assignments) + idle == v)
                    self.register([(c, d)], True, [], idle)
                for item, vs in slots.items():
                    m.add(sum(vs) == feeds.count((s, item)) * v)
            ins = self.register(inputs, False, demand_rows(core["收货"]), v)
            core_body[3].extend(ins)
        m.add_exactly_one(self.core_choices)

    def machines(self):
        x, y, w, h = self.p["框"]
        m = self.m

        @lru_cache(None)
        def powered(i, j, a, b):
            if any(
                i - 6 <= px <= i + a + 4 and j - 6 <= py <= j + b + 4
                for px, py in self.existing
            ):
                return m.new_constant(1)
            options = [
                v
                for (px, py), v in self.poles.items()
                if i - 6 <= px <= i + a + 4 and j - 6 <= py <= j + b + 4
            ]
            z = m.new_bool_var("")
            m.add_bool_or(options).only_enforce_if(z)
            return z

        for key, count, ins, outs, fields in roles(self.p):
            vs = []
            for d in range(4):
                a, b = SIZES[fields["kind"]]
                if d % 2:
                    a, b = b, a
                for i in range(x, x + w - a + 1):
                    for j in range(y, y + h - b + 1):
                        rect = [i, j, a, b]
                        footprint = rect_cells(rect)
                        if self.fixed & footprint:
                            continue
                        faces = [
                            [
                                (edge(rect, SIDES[side], t), side)
                                for t in range(b if side % 2 else a)
                            ]
                            for side in (d, (d + 2) % 4)
                        ]
                        if any(
                            len(labels)
                            > sum(
                                (
                                    (step(c, side), 0) in self.arc
                                    and step(c, side) not in self.fixed
                                )
                                or bool(
                                    self.direct
                                    and outgoing
                                    and self.external.get((c, side, "出"))
                                )
                                for c, side in ports
                            )
                            for outgoing, labels, ports in zip(
                                (True, False), (outs, ins), faces
                            )
                        ):
                            continue
                        v = m.new_bool_var("")
                        vs.append(v)
                        m.add_implication(v, powered(i, j, a, b))
                        for c in footprint:
                            self.cover[c].append(v)
                        src = self.register(faces[0], True, outs, v, self.direct)
                        dst = self.register(faces[1], False, ins, v)
                        self.places.append(
                            (
                                v,
                                dict(fields, name=f"{key}@{i},{j}", x=i, y=j, d=d),
                                src,
                                dst,
                            )
                        )
            m.add(sum(vs) == count)

    def transport(self, order):
        m = self.m
        # Every edge has one directed Boolean per direction, each axis one integer label.
        layers = {
            (c, k): m.new_int_var(0, len(self.tags), "")
            for c in self.grid
            for k in (0, 1)
        }
        rank = (
            {
                (c, k): m.new_int_var(0, 2 * len(self.grid), "")
                for c in self.grid
                for k in (0, 1)
            }
            if order
            else {}
        )
        for c in self.grid:
            belt, br, T = self.belt[c], self.bridge[c], self.track[c]
            m.add(layers[c, 0] == layers[c, 1]).only_enforce_if(belt)
            if order:
                m.add(rank[c, 0] == rank[c, 1]).only_enforce_if(belt)
            incoming, outgoing = [], []
            for d in range(4):
                n, opp = step(c, d), (d + 2) % 4
                a = self.arc[c, d]
                outgoing.append(a)
                if (n, opp) not in self.arc:
                    m.add(a == sum(self.external[c, d, "出"]))
                    if self.direct:
                        m.add(a <= T + sum(self.mouths[c, d, True]))
                    incoming.append(sum(self.external[c, d, "进"]))
                    # On a public interface a real bridge exposes both port directions.
                    if all(0 <= i < 70 for i in n):
                        m.add(br == 0)
                    continue
                rev = self.arc[n, opp]
                incoming.append(rev)
                if d < 2:
                    m.add(a + rev <= 1)
                m.add(a <= T + self.track[n])
                for out, arc in ((True, a), (False, rev)):
                    mouths = self.mouths[c, d, out]
                    port = m.new_bool_var("")
                    m.add(port == sum(mouths))
                    m.add(arc <= T + port)
                    m.add(arc >= port + self.bridge[n] - 1)
                m.add(layers[c, d % 2] == layers[n, d % 2]).only_enforce_if(
                    [a, T, self.track[n]]
                )
                if order:
                    m.add(rank[c, d % 2] < rank[n, d % 2]).only_enforce_if(
                        [a, T, self.track[n]]
                    )
            m.add(sum(incoming) == 1).only_enforce_if(belt)
            m.add(sum(outgoing) == 1).only_enforce_if(belt)
            # Only two-axis crossings need a bridge. One straight axis is a belt.
            for k in (0, 1):
                m.add(incoming[k] + incoming[k + 2] == 1).only_enforce_if(br)
            for d in range(4):
                m.add(incoming[d] == outgoing[(d + 2) % 4]).only_enforce_if(br)
        self.layers = layers
        for (a, tag), z in self.color.items():
            c, d = a
            n = step(c, d)
            m.add(z <= self.arc[a])
            # A directed edge touching a machine reads its transport neighbour's label.
            if n not in self.track:
                m.add(layers[c, d % 2] == tag).only_enforce_if(z)
                m.add(layers[c, d % 2] != tag).only_enforce_if([z.Not(), self.arc[a]])
                continue
            for cell in (c, n):
                t = self.track[cell]
                m.add(layers[cell, d % 2] == tag).only_enforce_if([z, t])
                m.add(layers[cell, d % 2] != tag).only_enforce_if(
                    [z.Not(), t, self.arc[a]]
                )
        for _, c, d, _, tag, v in self.pins:
            m.add(layers[c, d % 2] == tag).only_enforce_if(v)
