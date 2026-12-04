"""在一个精确模型内给两块分地。只有阶梯边的形状改变，桩、电、货、接口极性仍分块核账。"""

from collections import Counter, defaultdict
from leaf import SIDES, edge, rect_cells, step
from plans import owners
from common import cells


def territory(p, t, k, start, length, delta):
    members = sorted(set(p["叶"]) - set(t["叶"]))
    a, b = members
    f, g = p["叶"][a]["框"], p["叶"][b]["框"]
    axis = 0 if f[1] == g[1] and f[3] == g[3] else 1
    if g[axis] < f[axis]:
        a, b = b, a
        f, g = g, f
    x, y, w, h = t["叶"][k]["框"]
    split = g[axis] - [x, y][axis]
    assert f[axis] + f[axis + 2] == g[axis]
    # start is relative to the union's tangent origin.
    if length and not (0 < start and start + length < (h if axis == 0 else w)):
        raise ValueError("齿越过接缝端点")
    own = owners(p)
    outer = []
    for d, side in enumerate(SIDES):
        ts = []
        for j in range(h if d % 2 else w):
            pt = edge([x, y, w, h], side, j)
            v = own.get(step(pt, d), side)
            ts.append(v)
        outer.append(ts)
    remap = lambda z: ("甲叶" if z == a else "乙叶" if z == b else z)
    counts = Counter()
    for u, v, it, n in p["线路"]:
        if u in (a, b) or v in (a, b):
            counts[remap(u), remap(v), it] += n
    return dict(
        轴=axis,
        分割=split,
        起=start,
        长=length,
        凸=delta,
        宽=w,
        高=h,
        内容=[p["叶"][a]["规格"], p["叶"][b]["规格"]],
        外侧=outer,
        线路=[[*sig, n] for sig, n in sorted(counts.items())],
    ), [a, b]


def regions(x, y, v):
    axis = v["轴"]
    split = v.get("曲线")
    if split is None:
        length = v["高"] if axis == 0 else v["宽"]
        split = [
            v["分割"] + (v["凸"] if v["起"] <= t < v["起"] + v["长"] else 0)
            for t in range(length)
        ]
    return {
        (x + i, y + j): int((i, j)[axis] >= split[(j, i)[axis]])
        for i in range(v["宽"])
        for j in range(v["高"])
    }


def restrict(b, v):
    m = b.m
    x, y, w, h = b.p["框"]
    home = regions(x, y, v)
    labels = ["甲叶", "乙叶"]
    wanted = {(u, z, it): n for u, z, it, n in v["线路"]}
    choices = defaultdict(list)
    inside_poles = defaultdict(list)
    for c, z in b.poles.items():
        occ = {home[pt] for pt in rect_cells([*c, 2, 2])}
        if len(occ) > 1:
            m.add(z == 0)
        else:
            inside_poles[occ.pop()].append((c, z))
    units = defaultdict(list)
    for z, u, _, _ in b.places:
        if not u.get("spec"):
            continue
        occ = {home[c] for c in cells(u)}
        if len(occ) > 1:
            m.add(z == 0)
            continue
        i = occ.pop()
        units[i, u["spec"]].append(z)
        body = list(cells(u))
        xmin, ymin = map(min, zip(*body))
        xmax, ymax = map(max, zip(*body))
        options = [
            p
            for (px, py), p in inside_poles[i]
            if xmin - 6 <= px <= xmax + 5 and ymin - 6 <= py <= ymax + 5
        ]
        m.add_bool_or(options).only_enforce_if(z)
    for i in (0, 1):
        for spec in b.p["规格"]:
            m.add(sum(units[i, spec]) == v["内容"][i].get(spec, 0))
    for c, i in home.items():
        for d in (1, 2):
            n = step(c, d)
            if n not in home or i == home[n]:
                continue
            m.add(b.bridge[c] == 0)
            m.add(b.bridge[n] == 0)
            for src, dst, direction in ((c, n, d), (n, c, (d + 2) % 4)):
                options = []
                srcid, dstid = labels[home[src]], labels[home[dst]]
                if (direction % 2) == 1 - v["轴"]:
                    for a, z, it in wanted:
                        if (a, z) != (srcid, dstid):
                            continue
                        if (
                            "定格" in v
                            and [src[0] - x, src[1] - y, direction, it] not in v["定格"]
                        ):
                            continue
                        flag = m.new_bool_var("")
                        options.append(flag)
                        choices[a, z, it].append(flag)
                        m.add(
                            b.layers[dst, direction % 2] == b.tags[it, 20]
                        ).only_enforce_if(flag)
                arc = b.arc[src, direction]
                m.add(arc == sum(options))
                m.add(arc <= b.track[dst])
    for ids, c, d, io, tag, z in b.pins:
        side = SIDES[d]
        axis = int(side in "左右")
        other = v["外侧"][d][c[axis] - (x, y)[axis]]
        k = labels[home[c]]
        a, bk = (k, other) if io == "出" else (other, k)
        it = b.p["过界带"][ids[0]]["货"]
        choices[a, bk, it].append(z)
    for sig in wanted.keys() | choices.keys():
        m.add(sum(choices[sig]) == wanted.get(sig, 0))


def variable(b, v):
    """沿原分界的每一行（或列）只选一个切点，两侧都连续。"""
    m = b.m
    x, y, w, h = b.p["框"]
    axis = v["轴"]
    span = (h, w)[axis]
    size = (w, h)[axis]
    initial = v["分割"]
    radius = v["曲线活动范围"]
    split = [
        m.new_int_var(max(1, initial - radius), min(size - 1, initial + radius), "")
        for _ in range(span)
    ]
    if v.get("固定两端"):
        m.add(split[0] == initial)
        m.add(split[-1] == initial)
    home = {}
    for c in b.grid:
        i, j = c[axis] - (x, y)[axis], c[1 - axis] - (x, y)[1 - axis]
        z = home[c] = m.new_bool_var("")
        m.add(split[j] <= i).only_enforce_if(z)
        m.add(split[j] > i).only_enforce_if(~z)

    def product(z, t):
        u = m.new_bool_var("")
        m.add(u <= z)
        m.add(u <= t)
        m.add(u >= z + t - 1)
        return u

    def assign(z, body):
        ref = home[min(body)]
        for c in body:
            m.add(home[c] == ref).only_enforce_if(z)
        bside = product(z, ref)
        return z - bside, bside

    opts = defaultdict(dict)
    for c, z in b.poles.items():
        for side, flag in enumerate(assign(z, rect_cells([*c, 2, 2]))):
            opts[side][c] = flag
    units = defaultdict(list)
    electric = {}
    for z, u, _, _ in b.places:
        body = set(cells(u))
        if u["kind"] == "仓库取货口":
            for c in body:
                m.add(home[c] == int(c[axis] - (x, y)[axis] >= initial))
        if not u.get("spec"):
            continue
        xmin, ymin = map(min, zip(*body))
        xmax, ymax = map(max, zip(*body))
        for side, flag in enumerate(assign(z, body)):
            units[side, u["spec"]].append(flag)
            sig = (xmin, ymin, xmax, ymax, side)
            if sig not in electric:
                hits = [
                    p
                    for (px, py), p in opts[side].items()
                    if xmin - 6 <= px <= xmax + 5 and ymin - 6 <= py <= ymax + 5
                ]
                # Some hits are affine z-bside, hence use a linear implication.
                power = electric[sig] = m.new_bool_var("")
                m.add(sum(hits) >= power)
            m.add(flag <= electric[sig])
    for side in (0, 1):
        for spec in b.p["规格"]:
            m.add(sum(units[side, spec]) == v["内容"][side].get(spec, 0))
    wanted = {(a, z, it): n for a, z, it, n in v["线路"]}
    flux = defaultdict(list)
    for c in b.grid:
        for di in (1, 2):
            n = step(c, di)
            if n not in home:
                continue
            for pt in (c, n):
                m.add(home[c] == home[n]).only_enforce_if(b.bridge[pt])
            if di % 2 != 1 - axis:
                for z in (b.arc[c, di], b.arc[n, (di + 2) % 4]):
                    m.add(home[c] == home[n]).only_enforce_if(z)
                continue
            diff = home[n] - home[c]
            for src, dst, d, a, z0 in (
                (c, n, di, "甲叶", "乙叶"),
                (n, c, (di + 2) % 4, "乙叶", "甲叶"),
            ):
                arc = b.arc[src, d]
                choices = []
                for u, vv, it in wanted:
                    if (u, vv) != (a, z0):
                        continue
                    select = m.new_bool_var("")
                    choices.append(select)
                    flux[u, vv, it].append(select)
                    m.add(b.layers[dst, d % 2] == b.tags[it, 20]).only_enforce_if(
                        select
                    )
                count = sum(choices)
                m.add(count <= diff)
                m.add(count <= arc)
                m.add(count >= arc + diff - 1)
                m.add(count <= b.track[dst])
    for ids, c, d, io, tag, z in b.pins:
        i = int(d % 2 == 1)
        other = v["外侧"][d][c[i] - (x, y)[i]]
        bside = product(z, home[c])
        it = b.p["过界带"][ids[0]]["货"]
        for leaf, flag in (("甲叶", z - bside), ("乙叶", bside)):
            sig = (leaf, other, it) if io == "出" else (other, leaf, it)
            flux[sig].append(flag)
    for sig in wanted.keys() | flux.keys():
        m.add(sum(flux[sig]) == wanted.get(sig, 0))
    b.partition_split = split
