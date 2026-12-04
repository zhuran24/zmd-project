"""矩形覆盖、物料配平与一格邻域。"""

from collections import Counter, defaultdict
from copy import deepcopy
from leaf import SIDES, edge, rect_cells, step
from contracts import cases, SPECS
from model import loads

ORE, SAND, STEEL, POWDER = "蓝铁矿", "砂叶粉末", "钢块", "蓝铁粉末"
FRONT = {"炼蓝铁块": 2, "碎蓝铁块": 2}
BACK = {"研致密蓝铁": 1, "炼钢块": 1}
PLANT = {"砂叶整圈种植": 2, "砂叶满载采种": 1, "砂叶满载粉碎": 1}


def owners(p):
    return {c: k for k, v in p["叶"].items() for c in rect_cells(v["框"])}


def neighbours(p, k, who=None):
    own = who if who is not None else owners(p)
    f = p["叶"][k]["框"]
    seg = defaultdict(list)
    for d, side in enumerate(SIDES):
        for t in range(f[3 if d % 2 else 2]):
            other = own.get(step(edge(f, side, t), d), side)
            seg[other, side].append(t)
    return seg


def rebuild(p):
    qs = p["叶"]
    own = owners(p)
    if set(own) != rect_cells(p["父"]["框"]) or len(own) != sum(
        q["框"][2] * q["框"][3] for q in qs.values()
    ):
        raise ValueError("覆盖不合")
    for k, q in qs.items():
        x, y, w, h = q["框"]
        q["过界带"] = []
        q.pop("墙口", None)
        if x == 0:
            walls = [
                dict(r, 起=r["起"] - y)
                for r in p["父"].get("墙口", [])
                if y <= r["起"] and r["起"] + 3 <= y + h
            ]
            if walls:
                q["墙口"] = walls
    segments = {k: neighbours(p, k, own) for k in qs}
    for a, b, it, n in p["线路"]:
        for k, other, io in ((a, b, "出"), (b, a, "进")):
            if k not in qs:
                continue
            faces = [s for nb, s in segments[k] if nb == other]
            if len(faces) != 1:
                raise ValueError(f"相邻面不存在 {a},{b}")
            side = faces[0]
            qs[k]["过界带"].extend(dict(边=side, 向=io, 货=it, 速=20) for _ in range(n))
    return p


def start(n, w, h):
    q = dict(dict(cases())["甲3-17x17" if n == 3 else "乙26x36"])
    x, y = (22, 22) if n == 3 else (0, 0)
    q["框"] = [x, y, w, h]
    p = dict(父=q, 叶={}, 线路=[])

    def tile(k, u, v, a, b, spec):
        p["叶"][k] = dict(版本=1, 框=[x + u, y + v, a, b], 规格=spec)

    def flow(a, b, it, count):
        p["线路"].append([a, b, it, count])

    if n == 3:
        for j in range(3):
            k = f"L{j}"
            v = h * j // 3
            tile(k, 0, v, w, h * (j + 1) // 3 - v, {**FRONT, **BACK})
            flow("左", k, ORE, 2)
            flow(k, "右", STEEL, 1)
            flow("上" if j == 0 else f"L{j-1}", k, SAND, 3 - j)
    else:
        # One plant per three rows. Each steel row draws powder from the
        # right and returns one finished belt through its plant's rectangle.
        pw = max(9, min(15, w - 20))
        for j in range(2):
            t = f"田{j}"
            tile(t, w - pw, 18 * j, pw, 18, PLANT)
            for i in range(3):
                k = f"L{3*j+i}"
                tile(k, 0, 6 * (3 * j + i), w - pw, 6, {**FRONT, **BACK})
                flow(t, k, SAND, 1)
                flow(k, t, STEEL, 1)
            flow(t, "右", STEEL, 3)
    return rebuild(p)


def segments(p, k):
    wants = Counter()
    for a, b, it, n in p["线路"]:
        if a == k:
            wants[b, "出", it] += n
        if b == k:
            wants[a, "进", it] += n
    out = []
    q = p["叶"][k]
    for (nb, side), ts in neighbours(p, k).items():
        if len(ts) == q["框"][3 if side in "左右" else 2]:
            continue
        for r in {(v["向"], v["货"]) for v in q["过界带"] if v["边"] == side}:
            out.append((side, *r, min(ts), max(ts), wants[nb, *r]))
    return out


def cuts(p):
    """同一轴上穿过同一组叶的连续格，只保留一个等价几何。"""
    for axis, label in ((0, "列"), (1, "行")):
        if p["父"].get("墙口") and axis == 1:
            continue
        base = p["父"]["框"][axis]
        stops = sorted(
            {
                q["框"][axis] + z
                for q in p["叶"].values()
                for z in (0, q["框"][axis + 2])
            }
        )
        for a, b in zip(stops, stops[1:]):
            trial = deepcopy(p)
            trial["父"]["框"][axis + 2] -= 1
            for q in trial["叶"].values():
                f = q["框"]
                if f[axis] >= b:
                    f[axis] -= 1
                elif f[axis] <= a < f[axis] + f[axis + 2]:
                    f[axis + 2] -= 1
            if all(q["框"][axis + 2] > 0 for q in trial["叶"].values()):
                try:
                    rebuild(trial)
                except ValueError:
                    continue
                yield f"缩{label}[{a-base},{b-base-1}]", trial


def border_moves(p):
    for axis in (0, 1):
        if p["父"].get("墙口") and axis == 1:
            continue
        qs = p["叶"]
        for a, qa in qs.items():
            f = qa["框"]
            for b, qb in qs.items():
                g = qb["框"]
                if f[axis] + f[axis + 2] != g[axis] or (f[1 - axis], f[3 - axis]) != (
                    g[1 - axis],
                    g[3 - axis],
                ):
                    continue
                for v in (1, -1):
                    t = deepcopy(p)
                    u, w = [t["叶"][k]["框"] for k in (a, b)]
                    u[axis + 2] += v
                    w[axis] += v
                    w[axis + 2] -= v
                    if min(u[axis + 2], w[axis + 2]) <= 0:
                        continue
                    try:
                        rebuild(t)
                    except ValueError:
                        continue
                    yield f"挪边 {a}/{b} {v:+}", t


def compact(flows):
    c = Counter()
    for a, b, it, n in flows:
        c[a, b, it] += n
    for a, b, it in list(c):
        cancel = min(c[a, b, it], c[b, a, it])
        c[a, b, it] -= cancel
        c[b, a, it] -= cancel
    return [[*k, n] for k, n in sorted(c.items()) if n]


def machine_moves(p):
    for a, q in p["叶"].items():
        for b, _ in neighbours(p, a):
            if b not in p["叶"]:
                continue
            for spec, count in q["规格"].items():
                for n in sorted({1, count}):
                    t = deepcopy(p)
                    src = t["叶"][a]["规格"]
                    dst = t["叶"][b]["规格"]
                    src[spec] -= n
                    if not src[spec]:
                        del src[spec]
                    dst[spec] = dst.get(spec, 0) + n
                    for io, u, v in (("进货", a, b), ("出货", b, a)):
                        for it, rate in loads(SPECS[spec][io]):
                            if rate != 20:
                                raise ValueError("调整只支持满速线")
                            t["线路"].append([u, v, it, n])
                    t["线路"] = compact(t["线路"])
                    yield f"移机 {a}→{b} {spec}×{n}", rebuild(t)


def flow_moves(p):
    qs = p["叶"]
    near = {k: {nb for nb, _ in neighbours(p, k)} for k in qs}
    adj = lambda a, b: b in near.get(a, set()) or a in near.get(b, set())
    # Remove a detour first, then try a common neighbor as a new waypoint.
    for a, b, it, n in p["线路"]:
        for v, c, j, m in p["线路"]:
            if b == v and it == j and a != c and adj(a, c):
                t = deepcopy(p)
                t["线路"] = compact(
                    t["线路"] + [[a, b, it, -1], [b, c, it, -1], [a, c, it, 1]]
                )
                yield f"改边 {a}→{b}→{c} 改直达 {it}", rebuild(t)
        for c in qs:
            if c not in (a, b) and adj(a, c) and adj(c, b):
                t = deepcopy(p)
                t["线路"] = compact(
                    t["线路"] + [[a, b, it, -1], [a, c, it, 1], [c, b, it, 1]]
                )
                yield f"改边 {a}→{b} 经 {c} {it}", rebuild(t)


def wall_garden(w, garden):
    p = start(6, w, 36)
    p["线路"] = []
    for j in range(2):
        t = f"田{j}"
        p["叶"][t]["框"] = [0, j * 18, garden, 18]
        for i in range(3):
            k = f"L{j*3+i}"
            p["叶"][k]["框"] = [garden, (j * 3 + i) * 6, w - garden, 6]
            p["线路"].extend([[t, k, ORE, 2], [t, k, SAND, 1], [k, "右", STEEL, 1]])
    return rebuild(p)


def garden_corridors(front, funnel, plant, fan, back):
    """每 18 行的一圈植物在上部，六路蓝粉走下部的独立矩形。"""
    w = front + funnel + plant + fan + back
    p = start(6, w, 36)
    p.update(叶={}, 线路=[])

    def tile(k, x, y, w, h, s):
        p["叶"][k] = dict(版本=1, 框=[x, y, w, h], 规格=dict(s))

    def line(a, b, it, n):
        p["线路"].append([a, b, it, n])

    for g in range(2):
        y = 18 * g
        fl, cr, tu, fa = [f"{z}{g}" for z in ("收", "田", "道", "配")]
        tile(fl, front, y, funnel, 18, {})
        tile(cr, front + funnel, y, plant, 12, PLANT)
        tile(tu, front + funnel, y + 12, plant, 6, {})
        tile(fa, front + funnel + plant, y, fan, 18, {})
        line(fl, tu, POWDER, 6)
        line(tu, fa, POWDER, 6)
        line(cr, fa, SAND, 3)
        for j in range(3):
            a, b = f"前{3*g+j}", f"后{3*g+j}"
            tile(a, 0, y + 6 * j, front, 6, FRONT)
            tile(b, w - back, y + 6 * j, back, 6, BACK)
            line(a, fl, POWDER, 2)
            line(fa, b, POWDER, 2)
            line(fa, b, SAND, 1)
            line(b, "右", STEEL, 1)
    return rebuild(p)
