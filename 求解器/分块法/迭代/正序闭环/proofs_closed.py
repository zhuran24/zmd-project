"""对精确块做显式放宽；只有放宽模型也证否才投影到多块。"""

from collections import Counter, defaultdict
from time import monotonic
from modules import (
    Block,
    SIDES,
    SPECS,
    SIZES3,
    cp,
    edge,
    step,
    rect_cells,
    fixed_geometry,
    packing,
    roles,
    shape_counts,
    solve,
)
from master import transit


def pack_with_poles(q, seconds=0.2):
    _, _, w, h = q["框"]
    # 旧 packing 先判三机身、再判含桩；平分两次 CP 上限。
    _, result = packing(w, h, tuple(shape_counts(q)), int(bool(q["规格"])), seconds / 2)
    return {"证无解": "INFEASIBLE", "摆出": "FEASIBLE", "超时": "UNKNOWN"}[result]


def loads(q):
    c = Counter((r["边"], r["向"]) for r in q["过界带"])
    return [c[s, d] for s in SIDES for d in ("进", "出")]


def wall(q):
    return sorted(
        [r["边"], r["起"] + 3 * j, r["矿"]] for r in q.get("墙口", []) for j in range(r["数"])
    )


class OwnWiring(Block):
    """自由四边，保留机器自身可从外界收发的所有组合。放松进出配对，不强制净额内消化。"""

    def boundary(self):
        limits = Counter()
        for _, n, ins, outs, _ in roles(self.p):
            for io, labels in (("进", ins), ("出", outs)):
                for tag in labels:
                    limits[io, tag] += n
        byface = defaultdict(list)
        for (io, tag), cap in limits.items():
            total = []
            label = self.tag(tag)
            for d, side in enumerate(SIDES):
                for t in range(self.p["框"][3 if d % 2 else 2]):
                    c = edge(self.p["框"], side, t)
                    z = self.m.new_bool_var("")
                    byface[c, d].append(z)
                    self.external[c, d, io].append(z)
                    if io == "进":
                        self.m.add(z <= self.track[c])
                    self.pins.append(([], c, d, io, label, z))
                    total.append(z)
            self.m.add(sum(total) <= cap)
        for vs in byface.values():
            self.m.add_at_most_one(vs)
        return 0


def own_proof(q, seconds):
    start = monotonic()
    _, _, w, h = q["框"]
    # 外移到基地内部，移除墙与全部借道来源。保留同货可能一进一出的机器连接。
    own = dict(版本=1, 框=[2, 2, w, h], 规格=q["规格"], 过界带=[])
    for _, n, ins, outs, _ in roles(q):
        for io, labels in (("进", ins), ("出", outs)):
            own["过界带"].extend(
                dict(向=io, 边="右", 货=t, 速=r) for t, r in labels for _ in range(n)
            )
    model = OwnWiring(own, False, True)
    left = seconds - (monotonic() - start)
    return solve(model.m, left)[1] if left > 0 else "UNKNOWN"


def edge_proof(q, seconds):
    """可旋转机身、供电桩、各机实际收发面及四面最低端口需求的匿名放置松弛。"""
    _, _, w, h = q["框"]
    f = [0, 0, w, h]
    cells = rect_cells(f)
    fixed = {c for _, r in fixed_geometry(dict(q, 框=f)) for c in rect_cells(r)}
    m = cp.CpModel()
    cover, inputs, outputs, direct = (defaultdict(list) for _ in range(4))

    def placements(a, b):
        for x in range(w - a + 1):
            for y in range(h - b + 1):
                r = [x, y, a, b]
                footprint = rect_cells(r)
                if not footprint & fixed:
                    z = m.new_bool_var("")
                    for c in footprint:
                        cover[c].append(z)
                    yield r, z

    for _, count, ins, outs, fields in roles(q):
        from config import SIZES

        a, b = SIZES[fields["kind"]]
        chosen = []
        for d in range(4):
            A, B = (b, a) if d % 2 else (a, b)
            for rect, on in placements(A, B):
                chosen.append(on)
                for direction, n, bycell in (
                    (d, len(outs), outputs),
                    ((d + 2) % 4, len(ins), inputs),
                ):
                    alternatives = []
                    for t in range(rect[3 if direction % 2 else 2]):
                        c = edge(rect, SIDES[direction], t)
                        dest = step(c, direction)
                        if dest in fixed or (dest not in cells and bycell is inputs):
                            continue
                        z = m.new_bool_var("")
                        alternatives.append(z)
                        if dest in cells:
                            bycell[dest, direction % 2].append(z)
                        else:
                            direct[c, direction].append(z)
                    m.add(sum(alternatives) == n * on)
        m.add(sum(chosen) == count)
    if q["规格"]:
        m.add(sum(v for _, v in placements(2, 2)) == 1)
    occupied = {c: m.new_bool_var("") for c in cells}
    for c in cells:
        m.add(occupied[c] == int(c in fixed) + sum(cover[c]))
        for axis in (0, 1):
            for requests in (inputs, outputs):
                m.add(sum(requests[c, axis]) <= 1 - occupied[c])
    wanted = loads(q)
    for d, side in enumerate(SIDES):
        entries, exits = [], []
        for t in range(h if d % 2 else w):
            c = edge(f, side, t)
            i, o = m.new_bool_var(""), m.new_bool_var("")
            entries.append(i)
            exits.append(o)
            m.add(i + o <= 1)
            m.add(i <= 1 - occupied[c])
            m.add(o <= 1 - occupied[c] + sum(direct[c, d]))
        m.add(sum(entries) >= wanted[d * 2])
        m.add(sum(exits) >= wanted[d * 2 + 1])
    return solve(m, seconds)[1]


def generalize(q, source, mode, seconds, details):
    def check(name, method):
        start = monotonic()
        status = method()
        details.append(dict(模型=name, CP=status, 秒=monotonic() - start))
        return status == "INFEASIBLE"

    base = dict(i=source["i"], size=q["框"][2:], specs=q["规格"], walls=wall(q))
    if mode == "wide":
        if check("裸机身含桩", lambda: pack_with_poles(q)):
            return dict(base, level=1, shapes=shape_counts(q))
        if transit(q) > 0 and check("机器自由四边", lambda: own_proof(q, min(seconds, 2.0))):
            return dict(base, level=2)
        if check("匿名四边最低负荷", lambda: edge_proof(q, min(seconds, 1.0))):
            return dict(base, level=3, loads=loads(q))
    # 松掉所有分段与满段钉格，独立证否后才允许只按四边分货禁。
    if check("原四边去段", lambda: solve(Block(q, False, True).m, min(seconds, 1.5))[1]):
        return dict(base, level="narrow", ports=port_counts(q), earth=earth(q))
    return dict(base, level="segmented", source=source)


def port_counts(q):
    c = Counter((r["货"], r["速"], SIDES.index(r["边"]), r["向"]) for r in q["过界带"])
    return [list(k) + [n] for k, n in sorted(c.items())]


def earth(q):
    x, y, w, h = q["框"]
    return [y == 0, x + w == 70, y + h == 70, x == 0]
