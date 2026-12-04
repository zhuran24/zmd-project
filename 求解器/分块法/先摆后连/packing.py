"""第一步内部先枚举无名矩形。一个矩形集覆盖所有同形机互换、朝向和布桩。"""

from collections import defaultdict
from geometry import cp, rect_cells


class Packing:
    def __init__(self, inst):
        self.i = inst
        self.m = m = cp.CpModel()
        self.by_rect = defaultdict(list)
        for pose in inst.poses:
            self.by_rect[inst.rect(pose)].append(pose)
        cover = defaultdict(list)
        self.rects = {}
        shape_count = defaultdict(int)
        from geometry import SIZES

        for n, _, _, f in inst.roles.values():
            shape_count[tuple(sorted(SIZES[f["kind"]]))] += n
        shapes = defaultdict(list)
        self.free = free = {c: m.new_bool_var("") for c in inst.grid}
        for rect, poses in self.by_rect.items():
            v = self.rects[rect] = m.new_bool_var("")
            shapes[tuple(sorted(rect[2:]))].append(v)
            for c in rect_cells(rect):
                cover[c].append(v)
            # Equal geometric clearances (including reversed symmetric faces) share a disjunct.
            if inst.tier == 1:
                continue
            variants = set()
            for pose in poses:
                needs = tuple(
                    sorted(
                        (tuple(cells), sum(counts.values()))
                        for _, _, counts, cells in inst.ports(pose)
                        if counts
                    )
                )
                variants.add(needs)
            vs = []
            for needs in sorted(variants):
                ok = m.new_bool_var("")
                vs.append(ok)
                for cells, n in needs:
                    m.add(sum(free[c] for c in cells) >= n).only_enforce_if(ok)
            m.add_bool_or(vs).only_enforce_if(v)
        for size, n in shape_count.items():
            m.add(sum(shapes[size]) == n)
        poles = []
        x, y, w, h = inst.p["框"]
        for a in range(x, x + w - 1):
            for b in range(y, y + h - 1):
                v = m.new_bool_var("")
                for c in rect_cells((a, b, 2, 2)):
                    cover[c].append(v)
                poles.append(v)
        if sum(shape_count.values()):
            m.add_exactly_one(poles)
        else:
            m.add(sum(poles) == 0)
        for c in inst.grid:
            m.add_exactly_one([*cover[c], free[c]])
        if inst.tier == 1:
            return
        pins = defaultdict(list)
        for _, _, counts, cells in inst.groups:
            vs = []
            for c in cells:
                z = m.new_bool_var("")
                vs.append(z)
                pins[c].append(z)
            m.add(sum(vs) == sum(counts.values()))
        for c, vs in pins.items():
            m.add(sum(vs) <= free[c])

    def result(self, s):
        return tuple(k for k, v in self.rects.items() if s.value(v))

    def eliminate(self, rects):
        self.m.add_bool_or([self.rects[k].Not() for k in rects])

    def domain(self, rects):
        return [p for r in rects for p in self.by_rect[r]]
