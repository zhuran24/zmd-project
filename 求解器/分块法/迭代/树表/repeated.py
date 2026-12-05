"""从数量公因子发现可重复的横行。按组间流量确定每行左右次序，禁止把墙口或满速线拆开。"""

from collections import Counter, defaultdict
from itertools import permutations
from math import gcd
from functools import reduce
import random
from grouping import network, balanced, describe
from pairing import match
from geometry import tree


def generate(n, mode, seed, cap, limit):
    p, units, original = network(n)
    if not p.get("墙口") or any(r["边"] not in ("左", "右") for r in p["过界带"]):
        raise ValueError("此目录要求左墙和左右外口")
    wall = len(p["墙口"])
    external = Counter((v["边"], v["货"], v["向"]) for v in p["过界带"])
    parts = reduce(gcd, [*p["规格"].values(), wall, *external.values()])
    if parts < 2 or p["框"][3] % parts:
        raise ValueError("机数、墙口或外口不能等分")
    pitches = p["框"][3] // parts
    bins = [[] for _ in range(parts)]
    for spec in sorted(p["规格"]):
        us = [k for k, s in units.items() if s == spec]
        for i in range(parts):
            bins[i].extend(us[len(us) * i // parts : len(us) * (i + 1) // parts])
    row_id = {u: i for i, bs in enumerate(bins) for u in bs}
    per = [[] for _ in bins]
    for a, b, it, sa, sb in original:
        i = row_id[a] if a in row_id else row_id[b]
        if b in row_id and row_id[b] != i:
            raise ValueError("同货配对尚有跨行的机器口")
        per[i].append([a, b, it, sa, sb])
    all_groups = []
    pairs = []
    row_keys = []
    for i, us in enumerate(bins):
        if mode == "乙":
            groups = [
                group
                for s in sorted({units[u] for u in us})
                for group in balanced([u for u in us if units[u] == s], cap)
            ]
        elif mode == "丙":
            us = list(us)
            random.Random(seed + i).shuffle(us)
            groups = balanced(us, cap)
        else:
            from grouping import min_cut

            groups, _ = min_cut({u: units[u] for u in us}, per[i], cap, seed)
        row_keys.append(
            [f"L{j:02d}" for j in range(len(all_groups), len(all_groups) + len(groups))]
        )
        all_groups.extend(groups)
        pairs.extend(match(groups, per[i]))
    g = describe(p, units, pairs, all_groups, mode + "·数量公因子内分组", cap, seed)
    g["重复行"] = dict(行数=parts, 每行高=pitches, 每行成员=row_keys)
    best = []
    for keys in row_keys:
        edges = Counter(
            (a, b) for a, b, it in g["组间及外线"] if a in keys or b in keys
        )
        results = []
        sampler = random.Random(seed)
        orderings = (
            permutations(keys)
            if len(keys) <= 8
            else (tuple(sampler.sample(keys, len(keys))) for _ in range(45000))
        )
        for order in orderings:
            pos = {k: j for j, k in enumerate(order)}
            pos.update(墙=0, 左=-1, 右=len(order))
            crossing = [0] * (len(order) - 1)
            load = [0] * len(order)
            for (a, b), count in edges.items():
                lo, hi = sorted((pos[a], pos[b]))
                for j in range(max(lo, 0), min(hi, len(crossing))):
                    crossing[j] += count
                for j in range(lo + 1, hi):
                    load[j] += count
            if max(crossing, default=0) > pitches:
                continue
            value = (
                sum(crossing)
                + 0.10 * sum(z * z for z in load)
                + 0.18 * max(crossing, default=0)
            )
            results.append((value, order))
        if not results:
            raise ValueError("候选行次序均超过共边容量")
        best.append(sorted(results)[:limit])
    layouts = []
    # Combine like-ranked row orders first, preserving a shared column width
    # but allowing different contents in the random-control rows.
    variants = [tuple(i % len(z) for z in best) for i in range(limit)]
    variants += [
        tuple(i if j == k else 0 for j in range(parts))
        for k, z in enumerate(best)
        for i in range(1, min(len(z), 4))
    ]
    seen = set()
    for indices in variants:
        if indices in seen:
            continue
        seen.add(indices)
        chosen = [z[i] for z, i in zip(best, indices)]
        bands = [list(band) for band in zip(*(o for v, o in chosen), strict=True)]
        layouts.append(
            dict(
                轴=0,
                带=bands,
                树=tree([tree(b, 1) for b in bands], 0),
                初评分=sum(v for v, o in chosen),
                行内次序排名=indices,
            )
        )
    return g, sorted(layouts, key=lambda l: l["初评分"])[:limit]


def regular(g, seed, limit, quantity_rows=False):
    """保留整题抽出的原组，只在无丁字边的整行整列矩形网格内换座。"""
    from heapq import nsmallest
    from geometry import rectangles, route

    keys = list(g["成员"])
    n = len(keys)
    h = g["父"]["框"][3]
    if not g["父"].get("墙口"):
        raise ValueError("此邻域使用左墙实口配额")
    idx = {k: i for i, k in enumerate(keys)}
    pairs = Counter((a, b) for a, b, item in g["组间及外线"])
    inner = [
        (idx[a], idx[b], c) for (a, b), c in pairs.items() if a in idx and b in idx
    ]
    ore = [pairs["墙", k] for k in keys]
    steel = [pairs[k, "右"] for k in keys]
    rng = random.Random(seed)
    buckets = []
    quantities = [
        *g["父"]["规格"].values(),
        len(g["父"]["墙口"]),
        *Counter((r["货"], r["边"], r["向"]) for r in g["父"]["过界带"]).values(),
    ]
    row_range = [gcd(n, reduce(gcd, quantities))] if quantity_rows else range(1, n + 1)
    for count in row_range:
        if n % count or h % (3 * count) or h // count < 5:
            continue
        columns = n // count
        source_rows = [j for j in range(count) for _ in range(h // (3 * count))]

        def score(order):
            loc = [None] * n
            for i, k in enumerate(order):
                loc[k] = divmod(i, count)
            dist = sum(
                c * (abs(loc[a][0] - loc[b][0]) + abs(loc[a][1] - loc[b][1]))
                for a, b, c in inner
            )
            dist += sum(
                (columns - 1 - x) * steel[i] + x * ore[i]
                for i, (x, y) in enumerate(loc)
            )
            wanted = sorted(y for i, (x, y) in enumerate(loc) for _ in range(ore[i]))
            return dist + sum(
                abs(a - b) for a, b in zip(source_rows, wanted, strict=True)
            )

        indices = list(range(n))
        orderings = (
            permutations(indices)
            if n <= 8
            else (tuple(rng.sample(indices, n)) for _ in range(45000))
        )
        candidates = nsmallest(max(limit * 8, 100), ((score(o), o) for o in orderings))
        layouts = []
        seen = set()
        for estimate, order in candidates:
            if order in seen:
                continue
            seen.add(order)
            bands = [
                [keys[k] for k in order[i : i + count]] for i in range(0, n, count)
            ]
            frames = rectangles(bands, 0, h, [9] * columns, True)
            flows, transit, _ = route(g, frames)
            rating = estimate + sum(v * v for v in transit.values()) * 0.14
            layouts.append(
                dict(
                    轴=0,
                    带=bands,
                    树=tree([tree(b, 1) for b in bands], 0),
                    初评分=rating,
                    整行数=count,
                    预计路过=sum(transit.values()),
                )
            )
        if layouts:
            buckets.append(sorted(layouts, key=lambda l: l["初评分"]))
    return [bucket[j] for j in range(limit) for bucket in buckets if j < len(bucket)][
        :limit
    ]


def rematch(g, layout):
    """保持全部随机成员，在一张程序选中的网格上以最少跳数匹配可互换的口。"""
    from scipy.optimize import linear_sum_assignment
    from geometry import rectangles, graph

    frames = rectangles(
        layout["带"], 0, g["父"]["框"][3], [9] * len(layout["带"]), True
    )
    adj, sides = graph(frames)
    distances = {}
    for k in frames:
        q = [k]
        dist = {k: 0}
        for u in q:
            for v in adj[u]:
                if v not in dist:
                    dist[v] = dist[u] + 1
                    q.append(v)
        distances[k] = dist
    members = g["成员"]
    owner = {u: k for k, us in members.items() for u in us}

    def hosts(endpoint):
        u, pin = endpoint
        if u in owner:
            return [owner[u]]
        if u == "墙":
            y = g["父"]["墙口"][pin]["起"]
            return [
                k
                for k in sides["左"]
                if frames[k][1] <= y < frames[k][1] + frames[k][3]
            ]
        return sides[u]

    ports = defaultdict(lambda: [[], []])
    for a, b, item, i, j in g["逐口"]:
        ports[item][0].append((a, i))
        ports[item][1].append((b, j))
    pairs = []
    for item, (src, dst) in sorted(ports.items()):
        costs = []
        for a in src:
            row = []
            for b in dst:
                hops = min(distances[u][v] for u in hosts(a) for v in hosts(b))
                cross = a[0] in owner and b[0] in owner and owner[a[0]] != owner[b[0]]
                row.append(1000 * hops + int(cross))
            costs.append(row)
        aa, bb = linear_sum_assignment(costs)
        for i, j in zip(aa, bb):
            a, sa = src[i]
            b, sb = dst[j]
            pairs.append([a, b, item, sa, sb])
    for e in (0, 1):
        assert Counter((v[e], v[3 + e], v[2]) for v in pairs) == Counter(
            (v[e], v[3 + e], v[2]) for v in g["逐口"]
        )
    _, units, _ = network(len(owner))
    result = describe(
        g["父"],
        units,
        pairs,
        list(members.values()),
        "保持成员按网格跳数复配",
        g["叶上限"],
        g["种子"],
    )
    result["配对据树"] = layout
    result["改配前切断"] = g["组间切断"]
    assert result["成员"] == members
    return result
