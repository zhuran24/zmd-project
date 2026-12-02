from collections import Counter, defaultdict
from random import Random
from common import *
from problem import core_options, core_bound


def network(p, free, seed, variant):
    rng = Random(seed)
    x, y, w, h = p["框"]
    units = []
    supply = defaultdict(list)
    demand = defaultdict(list)

    def add(kind, name, px=0, py=0, d=0, **kw):
        i = len(units)
        units.append(dict(kind=kind, name=name, x=px, y=py, d=d, **kw))
        return i

    for k, r in enumerate(p.get("墙口", [])):
        for j in range(r["数"]):
            px, py = edge([0, 0, w, h], r["边"], r["起"] + 3 * j)
            i = add(
                "仓库取货口", f"墙{k}.{j}", px, py, (SIDES.index(r["边"]) + 2) % 4, item=r["矿"]
            )
            supply[r["矿"]].append((i, 20))
    if "空地" in p:
        a, b = p["空地"]
        add("禁放区", "保留", a - x, b - y)
    if c := p.get("核心"):
        a, b = c["位置"]
        a -= x
        b -= y
        opts = [o for o in core_options(p) if not core_bound(p, o)]
        axis, feeds = rng.choice(opts)
        add("协议核心", "核心", a, b, axis=axis)

        def mouth(side, offset, out, item):
            px, py = edge([a, b, 9, 9], side, offset)
            d = SIDES.index(side)
            return add(
                "核口",
                f"核{side}{offset}",
                px,
                py,
                d if out else (d + 2) % 4,
                side=side,
                output=out,
                item=item,
                offset=offset,
            )

        slots = {s: rng.sample([1, 4, 7], 3) for s in axis}
        for side, item in feeds:
            i = mouth(side, slots[side].pop(), True, item)
            supply[item].append((i, 20))
        inputs = [
            (s, t)
            for s in SIDES
            if s not in axis
            for t in range(1, 8)
            if 0 <= step(edge([a, b, 9, 9], s, t), SIDES.index(s))[0] < w
            and 0 <= step(edge([a, b, 9, 9], s, t), SIDES.index(s))[1] < h
        ]
        rng.shuffle(inputs)
        for item, q in demand_rows(c["收货"]):
            if not inputs:
                raise SearchMiss("该朝向的核心存货口无可接格")
            i = mouth(*inputs.pop(), False, item)
            demand[item].append((i, q))
    for j, r in enumerate(p["过界带"]):
        side = r["边"]
        sd = SIDES.index(side)
        incoming = r["向"] == "进"
        fixed = not free and "格" in r
        length = h if sd % 2 else w
        at = r["格"] if fixed else 0
        px, py = edge([0, 0, w, h], side, at)
        i = add(
            "边口",
            f"界{j}",
            px,
            py,
            (sd + 2) % 4 if incoming else sd,
            pin=j,
            virtual=True,
            pinned=fixed,
            dimensions=[1 if fixed else length, 1],
            incoming=incoming,
        )
        (supply if incoming else demand)[r["货"]].append((i, r["速"]))
    fixed = len(units)
    for k, count in p["规格"].items():
        r = SPECS[k]
        for j in range(count):
            i = add(r["机型"], f"{k}.{j+1}", spec=k)
            for key, pool in [("进货", demand), ("出货", supply)]:
                for item, _, rates in r[key]:
                    pool[item].extend((i, q) for q in rates)
    for j, b in enumerate(p.get("成品箱", [])):
        i = add("协议储存箱", f"箱{j}", box=j)
        for item, q in demand_rows(b["收货"]):
            demand[item].append((i, q))
    half_plants = [i for i, u in enumerate(units) if "半圈种植" in u.get("spec", "")]
    dual_ports = {
        i for n, i in enumerate(half_plants) if (variant if n == 0 else rng.randrange(2)) % 2 == 0
    }
    nets = []

    def junction(kind, item):
        return add(kind, f"{kind}.{len(units)}", item=item)

    for item in sorted(supply.keys() | demand.keys()):
        src = list(supply[item])
        dst = list(demand[item])
        rng.shuffle(src)
        rng.shuffle(dst)
        # Prefer intact full circles for full-rate sinks. A residual half-circle
        # producer can then choose its second machine port or a real splitter.
        src.sort(key=lambda v: "半圈种植" in units[v[0]].get("spec", ""))
        rem = []
        for i, q in src:
            j = next((n for n, (_, r) in enumerate(dst) if r == q), None)
            if j is None:
                rem.append((i, q))
            else:
                nets.append((i, dst.pop(j)[0], item, q))
        if not rem:
            continue
        # Match residual lane capacities, keeping each prescribed mouth intact
        # by placing branching and joining devices where the lane changes speed.
        parts = []
        bysrc = defaultdict(list)
        bydst = defaultdict(list)
        a = b = 0
        left = rem[0][1]
        right = dst[0][1]
        while a < len(rem):
            q = min(left, right)
            idx = len(parts)
            parts.append([rem[a][0], dst[b][0], item, q])
            bysrc[a].append(idx)
            bydst[b].append(idx)
            left -= q
            right -= q
            if not left:
                a += 1
                if a < len(rem):
                    left = rem[a][1]
            if not right:
                b += 1
                if b < len(dst):
                    right = dst[b][1]

        def branch(end, ids, root):
            kind = "分流器" if end == 0 else "汇流器"
            mid = junction(kind, item)
            ends = (root, mid) if end == 0 else (mid, root)
            nets.append((*ends, item, sum(parts[n][3] for n in ids)))
            for n in ids[:2] if len(ids) > 3 else ids:
                parts[n][end] = mid
            if len(ids) > 3:
                branch(end, ids[2:], mid)

        for end, groups, lanes in [(0, bysrc, rem), (1, bydst, dst)]:
            for lane, ids in groups.items():
                if len(ids) < 2:
                    continue
                root = lanes[lane][0]
                if end == 0 and root in dual_ports and [parts[n][3] for n in ids] == [10, 10]:
                    continue
                branch(end, ids, root)
        nets.extend(tuple(v) for v in parts)
    return units, nets, fixed


TYPES = {
    "仓库取货口": 0,
    "供电桩": 2,
    "禁放区": 5,
    "协议核心": 6,
    "核口": 7,
    "分流器": 8,
    "汇流器": 9,
}


def save_state(path, p, units, nets):
    w, h = p["框"][2:]
    rows = [[w, 0, h, len(units), len(nets)]]
    for b in units:
        typ = (10 if b["incoming"] else 11) if b.get("virtual") else TYPES.get(b["kind"], 1)
        rows.append([typ, b["x"], b["y"], *(b.get("dimensions") or SIZES[b["kind"]]), b["d"]])
    mats = []
    for a, b, item, q in nets:
        if (item, q) not in mats:
            mats.append((item, q))
        rows.append([a, b, mats.index((item, q)), 0])
    path.write_text("".join(" ".join(map(str, row)) + "\n" for row in rows))
    return mats


def solution(path, p, units, mats):
    rows = iter(path.read_text().splitlines())
    _, _, _, n, m = map(int, next(rows).split())
    bodies = []
    for i in range(n):
        typ, x, y, _, _, d = map(int, next(rows).split())
        body = units[i].copy() if i < len(units) else dict(kind="供电桩", name=f"桩{i}")
        body.update(x=x + p["框"][0], y=y + p["框"][1], d=d, active=typ != 3)
        bodies.append(body)
    nets = []
    for _ in range(m):
        a, b, mat, l, *coords = map(int, next(rows).split())
        if len(coords) != l * 2 or l < 3:
            raise InvalidCandidate("走线长度不足")
        pts = [(x + p["框"][0], y + p["框"][1]) for x, y in zip(coords[::2], coords[1::2])]
        nets.append((a, b, *mats[mat], pts))
    return bodies, nets
