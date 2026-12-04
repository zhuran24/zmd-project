"""保留原父合同的供电与合块对照。"""

from collections import Counter, defaultdict
from copy import deepcopy
from leaf import poses, rect_cells, translate
from plans import neighbours, rebuild


def cross_supply(old, ss, t, parity):
    """从一侧保留实桩，另一侧允许借电。桩始终落在提供者自己的新框。"""
    ks = sorted(t["叶"], key=lambda k: (t["叶"][k]["框"][1], t["叶"][k]["框"][0]))
    neighbors = {k: {n for n, _ in neighbours(t, k) if n in ks} for k in ks}
    # A maximal independent set gives every other block a neighboring donor.
    donors = set()
    for k in (ks if not parity else ks[::-1]):
        if not (neighbors[k] & donors):
            donors.add(k)
    claimed = defaultdict(set)
    supplied = defaultdict(set)
    for k in ks:
        if k in donors:
            continue
        x, y, w, h = t["叶"][k]["框"]
        for nb in sorted(neighbors[k] & donors):
            if nb not in ss:
                continue
            f = t["叶"][nb]["框"]
            u, v, a, b = f
            image = translate(ss[nb], old["叶"][nb]["框"], f)
            # Keep one actual 2x2 footprint per adjacent supplier, nearest to
            # the receiving block. A small movement inside its new frame is allowed.
            options = {
                (min(max(i, u), u + a - 2), min(max(j, v), v + b - 2))
                for i, j in poses(image)
            }
            if a < 2 or b < 2 or not options:
                continue
            dist = lambda c: max(x - c[0] - 2, 0, c[0] - x - w) + max(
                y - c[1] - 2, 0, c[1] - y - h
            )
            pos = min(
                options,
                key=lambda c: (
                    dist(c),
                    abs(c[0] + 1 - x - w / 2) + abs(c[1] + 1 - y - h / 2),
                ),
            )
            if dist(pos) > 5:
                continue
            claimed[nb].add(pos)
            supplied[k].add(pos)
    return {
        k: dict(donors=sorted(supplied[k]), anchors=sorted(claimed[k]))
        for k in ks
        if supplied[k] or claimed[k]
    }


def merges(p):
    for k, q in p["叶"].items():
        f = q["框"]
        for nb, _ in neighbours(p, k):
            if nb not in p["叶"] or nb <= k:
                continue
            g = p["叶"][nb]["框"]
            x = min(f[0], g[0])
            y = min(f[1], g[1])
            w = max(f[0] + f[2], g[0] + g[2]) - x
            h = max(f[1] + f[3], g[1] + g[3]) - y
            if w * h != f[2] * f[3] + g[2] * g[3]:
                continue
            t = deepcopy(p)
            name = k + "+" + nb
            qs = t["叶"]
            spec = dict(Counter(qs.pop(k)["规格"]) + Counter(qs.pop(nb)["规格"]))
            qs[name] = dict(版本=1, 框=[x, y, w, h], 规格=spec)
            mark = lambda v: name if v in (k, nb) else v
            flows = Counter()
            for a, b, it, n in p["线路"]:
                if mark(a) != mark(b):
                    flows[mark(a), mark(b), it] += n
            t["线路"] = [[*sig, n] for sig, n in flows.items()]
            yield "并块 " + name, rebuild(t)


def merge_witness(p, t, ss):
    """沿实际的有向接缝拼接逐货路径，给大块提供完整正例与占格提示。"""
    k = next(k for k in t["叶"] if k not in p["叶"])
    members = [a for a in p["叶"] if a not in t["叶"]]
    f = t["叶"][k]["框"]
    region = rect_cells(f)
    wires = []
    ps = []
    units = []
    opening = []
    for a in members:
        s = ss[a]

        def name(n):
            return f"块{f[0]},{f[1]}/{a}/" + n.split("/", 1)[-1]

        units.extend(
            dict(u, **({"名": name(u["名"])} if "名" in u else {}))
            for u in s["施工清单"]["施工"]
        )
        opening.extend([[v[0], name(v[1]), *v[2:]] for v in s["施工清单"]["开局"]])
        virtual = {v["名"] for v in s["实际格位"]}
        from leaf import SIDES, step

        for v in s["实际格位"]:
            c = v["位置"]
            side = v["边"]
            i = int(side in "左右")
            if step(c, SIDES.index(side)) not in region:
                ps.append(dict(v, 格=c[i] - f[i], 名=name(v["名"]), 线=len(ps)))
        for r in s["线路"]:
            path = r["路径"]
            internal1 = r["从"] in virtual and tuple(path[0]) in region
            internal2 = r["到"] in virtual and tuple(path[-1]) in region
            wires.append(
                (dict(r, 从=name(r["从"]), 到=name(r["到"])), internal1, internal2)
            )
    lookup = {
        (tuple(r["路径"][0]), tuple(r["路径"][1]), r["货"], r["速"]): (r, j)
        for r, i, j in wires
        if i
    }
    result = []
    for r, i, j in wires:
        if i:
            continue
        r = dict(r)
        while j:
            tail, j = lookup.pop((*map(tuple, r["路径"][-2:]), r["货"], r["速"]))
            r.update(到=tail["到"], 路径=r["路径"][:-2] + tail["路径"])
        result.append(r)
    assert not lookup
    return {a: ss[a] for a in t["叶"] if a != k} | {
        k: dict(
            施工清单=dict(版本=1, 施工=units, 开局=opening), 实际格位=ps, 线路=result
        )
    }
