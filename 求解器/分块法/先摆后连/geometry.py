"""只枚举几何件、逐口标签和分隔容量。普通矩形、框内供电。"""

import sys
from collections import Counter, defaultdict
from functools import cached_property
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "精确块"))
from model import Block, roles, cp
from common import SIDES, SIZES, step, edge, rect_cells
from problem import validate


def shape(kind, d):
    a, b = SIZES[kind]
    return (b, a) if d % 2 else (a, b)


def face(rect, d):
    return [(edge(rect, SIDES[d], t), d) for t in range(rect[3 if d % 2 else 2])]


class Instance:
    def __init__(self, p, tier=4):
        self.tier = tier
        validate(p)
        extra = set(p) - {"版本", "框", "规格", "过界带"}
        if extra:
            raise ValueError(f"此入口只支持普通矩形制造块，不支持 {sorted(extra)}")
        self.p = p
        self.grid = sorted(rect_cells(p["框"]))
        self.cells = set(self.grid)
        self.roles = {
            key: (count, ins, outs, f) for key, count, ins, outs, f in roles(p)
        }
        self.pins = defaultdict(list)
        for r in p["过界带"]:
            self.pins[r["边"], r["向"], (r["货"], r["速"]), r.get("格")].append(r)
        self.groups = []
        for (side, io, tag, slot), rows in self.pins.items():
            d = SIDES.index(side)
            options = [
                c
                for c, _ in face(p["框"], d)
                if (slot is None or c == edge(p["框"], side, slot))
                and all(0 <= n < 70 for n in step(c, d))
            ]
            self.groups.append((io == "进", d, Counter({tag: len(rows)}), options))
        self.lines = Counter()
        for n, _, outs, _ in self.roles.values():
            for tag, k in Counter(outs).items():
                self.lines[tag] += n * k
        for src, _, counts, _ in self.groups:
            if src:
                self.lines.update(counts)

    def rect(self, pose):
        key, x, y, d = pose
        return (x, y, *shape(self.roles[key][3]["kind"], d))

    def ports(self, pose):
        key, _, _, d = pose
        _, ins, outs, _ = self.roles[key]
        for src, labels, side in ((True, outs, d), (False, ins, (d + 2) % 4)):
            landing = [step(c, side) for c, _ in face(self.rect(pose), side)]
            yield src, (side + 2) % 4, Counter(labels), [
                c for c in landing if c in self.cells
            ]

    @cached_property
    def poses(self):
        x, y, w, h = self.p["框"]
        result = []
        for key, (_, ins, outs, fields) in self.roles.items():
            for d in range(4):
                a, b = shape(fields["kind"], d)
                for i in range(x, x + w - a + 1):
                    for j in range(y, y + h - b + 1):
                        pose = key, i, j, d
                        if self.tier == 1 or all(
                            sum(q.values()) <= len(cs)
                            for _, _, q, cs in self.ports(pose)
                        ):
                            result.append(pose)
        return result


class Master:
    def __init__(self, inst, fixed=None, domain=None, skeleton=None):
        self.i = inst
        self.m = m = cp.CpModel()
        static = {c for rect in (skeleton or ()) for c in rect_cells(rect)}
        self.free = {
            c: (m.new_constant(0) if c in static else m.new_bool_var(""))
            for c in inst.grid
        }
        # Each terminal variable refers only to the first/last transport cell.
        self.terms = defaultdict(list)
        self.term = {}
        self.poses = {}
        self.poles = {}
        self.links = {}
        self.regions = set()
        cover = defaultdict(list)
        counted = defaultdict(list)
        groups = defaultdict(list)
        x, y, w, h = inst.p["框"]
        pole_cells = (
            fixed[1]
            if fixed is not None
            else ((a, b) for a in range(x, x + w - 1) for b in range(y, y + h - 1))
        )
        for a, b in pole_cells:
            if static.intersection(rect_cells((a, b, 2, 2))):
                continue
            v = self.poles[a, b] = m.new_bool_var("")
            if fixed is not None:
                m.add(v == 1)
            for c in rect_cells([a, b, 2, 2]):
                cover[c].append(v)
        powered = {}
        sites = defaultdict(list)
        for pose in (
            fixed[0]
            if fixed is not None
            else (inst.poses if domain is None else domain)
        ):
            key, a, b, d = pose
            if (
                static
                and inst.tier >= 2
                and any(
                    len(set(cs) - static) < sum(cnt.values())
                    for _, _, cnt, cs in inst.ports(pose)
                )
            ):
                continue
            v = self.poses[pose] = m.new_bool_var("")
            counted[key].append(v)
            rect = inst.rect(pose)
            sites[rect].append(v)
            if rect not in powered:
                supply = [
                    z
                    for (px, py), z in self.poles.items()
                    if a - 6 <= px <= a + rect[2] + 4 and b - 6 <= py <= b + rect[3] + 4
                ]
                z = powered[rect] = m.new_bool_var("")
                m.add_bool_or(supply).only_enforce_if(z)
            m.add_implication(v, powered[rect])
            for c in rect_cells(rect):
                cover[c].append(v)
            for src, side, counts, cells in (
                inst.ports(pose) if inst.tier >= 2 else ()
            ):
                if counts:
                    groups[
                        src,
                        side,
                        tuple(counts.items()),
                        tuple(c for c in cells if c not in static),
                    ].append(v)
        for rect in skeleton or ():
            m.add_exactly_one(sites[rect])
        for key, (n, *_) in inst.roles.items():
            m.add(sum(counted[key]) == n)
        for c in inst.grid:
            m.add_exactly_one([self.free[c], *cover[c]])

        if inst.tier == 1:
            return
        supports = defaultdict(list)
        for (src, side, counts, cells), vs in groups.items():
            active = m.new_bool_var("")
            m.add(active == sum(vs))
            for tag, n in counts:
                flags = []
                for c in cells:
                    k = c, side, src, tag
                    if k not in self.term:
                        self.term[k] = m.new_bool_var("")
                        self.terms[c, tag].append((1 if src else -1) * self.term[k])
                    flags.append(self.term[k])
                    supports[k].append(active)
                m.add(sum(flags) == n).only_enforce_if(active)
        for k, vs in supports.items():
            m.add_bool_or(vs).only_enforce_if(self.term[k])
        pins = defaultdict(list)
        for src, d, counts, cells in inst.groups:
            ((tag, n),) = counts.items()
            flags = []
            for c in cells:
                v = m.new_bool_var("")
                pins[c].append(v)
                self.terms[c, tag].append(v if src else -v)
                self.add_terminal(c, d, src, tag, v)
                flags.append(v)
            m.add(sum(flags) == n)
        for vs in pins.values():
            m.add_at_most_one(vs)
        for (c, d, src, tag), v in self.term.items():
            self.add_terminal(c, d, src, tag, v)
        for (c, d), flags in self.by_face.items():
            m.add(sum(flags) <= self.free[c])
        if inst.tier == 2:
            return
        for c in inst.grid:
            for src in ((True, False) if inst.tier == 4 else ()):
                flags = self.by_end[c, src]
                on_edge = any(step(c, d) not in inst.cells for d in range(4))
                m.add(sum(flags) <= (1 if on_edge else 2) * self.free[c])
            for d in (1, 2):
                other = step(c, d)
                if other in inst.cells:
                    e = m.new_bool_var("")
                    m.add_implication(e, self.free[c])
                    m.add_implication(e, self.free[other])
                    self.links[c, other] = e
        # A terminal must have a way onward on another face, even at a dead end.
        for (c, side, src, tag), flags in (
            self.by_label.items() if inst.tier == 4 else ()
        ):
            onward = [
                self.free[n]
                for d in range(4)
                if d != side and (n := step(c, d)) in inst.cells
            ]
            onward.extend(
                v
                for d in range(4)
                if d != side
                for v in self.by_label.get((c, d, not src, tag), ())
            )
            for v in flags:
                m.add_bool_or(onward).only_enforce_if(v)
        self.local = {
            (c, t): self.balance_cell(c, t) for c in inst.grid for t in inst.lines
        }
        distances = []
        for axis in (0, 1):
            prefix = {t: 0 for t in inst.lines}
            for at in range((x, y)[axis], (x + w - 1, y + h - 1)[axis]):
                stripe = [c for c in inst.grid if c[axis] == at]
                width = len(stripe)
                bounds = []
                for tag, n in inst.lines.items():
                    b = m.new_int_var(-n, n, "")
                    m.add(b == prefix[tag] + sum(self.local[c, tag] for c in stripe))
                    prefix[tag] = b
                    z = m.new_int_var(0, min(n, width), "")
                    m.add(z >= b)
                    m.add(z >= -b)
                    bounds.append(z)
                m.add(
                    sum(bounds)
                    <= sum(self.links[c, step(c, (1, 2)[axis])] for c in stripe)
                )
                distances.extend(bounds)
        axis_capacity = sum(
            (1 if any(step(c, d) not in inst.cells for d in range(4)) else 2) * v
            for c, v in self.free.items()
        )
        if inst.tier == 4:
            m.add(sum(inst.lines.values()) + sum(distances) <= axis_capacity)
        self.regions = set()

    @cached_property
    def by_end(self):
        return defaultdict(list)

    @cached_property
    def by_face(self):
        return defaultdict(list)

    @cached_property
    def by_label(self):
        return defaultdict(list)

    def add_terminal(self, c, d, src, tag, v):
        self.by_end[c, src].append(v)
        self.by_face[c, d].append(v)
        self.by_label[c, d, src, tag].append(v)

    def balance_cell(self, c, tag):
        terms = self.terms[c, tag]
        if not terms:
            return 0
        n = self.i.lines[tag]
        b = self.m.new_int_var(-n, n, "")
        self.m.add(b == sum(terms))
        return b

    def region(self, cells):
        cells = frozenset(cells)
        if cells in self.regions:
            return
        self.regions.add(cells)
        cap = sum(v for (a, b), v in self.links.items() if (a in cells) != (b in cells))
        amounts = []
        for tag, n in self.i.lines.items():
            b = sum(self.local[c, tag] for c in cells)
            z = self.m.new_int_var(0, n, "")
            self.m.add(z >= b)
            self.m.add(z >= -b)
            amounts.append(z)
        self.m.add(sum(amounts) <= cap)

    def block(self, poses, poles):
        # All machines are specified. Extra poles cannot open a route.
        if all(k in self.poses for k in poses) and all(k in self.poles for k in poles):
            self.m.add_bool_or(
                [self.poses[k].Not() for k in poses]
                + [self.poles[k].Not() for k in poles]
            )

    def result(self, solver):
        return (
            tuple(k for k, v in self.poses.items() if solver.value(v)),
            tuple(k for k, v in self.poles.items() if solver.value(v)),
        )


class FixedBlock(Block):
    """Reuse all exact transport and decoding constraints. Enumerate just the fixed poses."""

    def __init__(self, inst, poses, poles, ignore_power=False):
        self.ignore_power = ignore_power
        self.inst, self.selected, self.fixed_poles = inst, poses, set(poles)
        super().__init__(inst.p, order=False)

    def machines(self):
        for c, v in self.poles.items():
            self.m.add(v == int(c in self.fixed_poles))
        one = self.m.new_constant(1)
        for key, x, y, d in self.selected:
            _, ins, outs, fields = self.inst.roles[key]
            rect = self.inst.rect((key, x, y, d))
            if not self.ignore_power and not any(
                x - 6 <= px <= x + rect[2] + 4 and y - 6 <= py <= y + rect[3] + 4
                for px, py in self.fixed_poles
            ):
                self.m.add_bool_or([])
            for c in rect_cells(rect):
                self.cover[c].append(one)
            src = self.register(face(rect, d), True, outs, one)
            dst = self.register(face(rect, (d + 2) % 4), False, ins, one)
            self.places.append(
                (one, dict(fields, name=f"{key}@{x},{y}", x=x, y=y, d=d), src, dst)
            )
