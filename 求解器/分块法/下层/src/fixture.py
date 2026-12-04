"""Seal both ends with real, zero-step storage boxes in the face's exterior strip."""

from common import *
from random import Random


def fixture(p, pins, seed):
    x, y, w, h = p["框"]
    pieces = []
    tails = {}
    for side in SIDES:
        group = [r for r in pins if r["边"] == side]
        if not group:
            continue
        length = h if side in "左右" else w
        depth = {"上": y, "下": 70 - y - h, "左": x, "右": 70 - x - w}[side]
        sd = SIDES.index(side)

        def point(t, n):
            a, b = edge(p["框"], side, t)
            dx, dy = D[sd]
            return (a + dx * n, b + dy * n)

        def put(kind, pos, name):
            pieces.append({"种类": kind, "名": name, "位置": list(pos)})

        pending = {r["格"]: r for r in group}
        occupied = set()
        # A straight stem ending on a box at tier n must have free cells at
        # all preceding tiers. A single box can serve up to three like lanes.
        first = len(pieces)
        while pending:
            choices = []
            for lo in range(length - 2):
                ts = [t for t in range(lo, lo + 3) if t in pending]
                if not ts:
                    continue
                if len({(pending[t]["向"], pending[t]["货"], pending[t]["速"]) for t in ts}) != 1:
                    continue
                for dist in range(1, depth - 1):
                    box = {(t, n) for t in range(lo, lo + 3) for n in range(dist, dist + 3)}
                    wire = {(t, n) for t in ts for n in range(1, dist)}
                    if (box | wire) & occupied:
                        continue
                    # Prefer a dedicated normal belt in front of each box.
                    choices.append((-len(ts), dist == 1, dist, lo, ts, box, wire))
                    if dist >= 2:
                        break
            if not choices:
                del pieces[first:]
                shared = trunk_stands(side, length, depth, group, point)
                rows, paths = shared or bent_stands(side, length, depth, group, point, seed)
                pieces.extend(rows)
                tails.update(paths)
                break
            _, _, dist, lo, ts, box, wire = min(choices, key=lambda c: c[:4])
            forward = sd if pending[ts[0]]["向"] == "出" else (sd + 2) % 4
            bx = [point(t, n) for t, n in box]
            put(
                ["协议储存箱", SIDES[forward]],
                (min(i for i, j in bx), min(j for i, j in bx)),
                f"试箱{side}{lo}.{dist}",
            )
            for t, n in sorted(wire):
                put(
                    ["传送带", SIDES[(forward + 2) % 4], SIDES[forward]],
                    point(t, n),
                    f"试带{side}{t}.{n}",
                )
            occupied.update(box | wire)
            for t in ts:
                tails[pending[t]["线"]] = [point(t, n) for n in range(dist + 1)]
                del pending[t]
    return pieces, tails


def bent_stands(side, length, depth, pins, point, seed):
    """A crowded face can spread stems tangentially, crossing only straight axes."""
    sd = SIDES.index(side)
    rng = Random(211 + sd + seed)
    for trial in range(5):
        solid = set()
        arcs = defaultdict(list)
        boxes = []
        receivers = {}
        paths = {}
        order = sorted(pins, key=lambda r: r["格"])
        if trial:
            rng.shuffle(order)
        for r in order:
            t0 = r["格"]
            candidates = []
            load = (r["向"], r["货"], r["速"])
            for shift in sorted(range(-7, 8), key=abs):
                t = t0 + shift
                if not 0 <= t < length:
                    continue
                for n in range(3, min(depth - 2, 4 + 3 * len(pins), 24) + 1):
                    for lo in range(max(0, t - 2), min(length - 3, t) + 1):
                        previous = receivers.get((lo, n))
                        if previous and (previous[0] != load or t in previous[1]):
                            continue
                        score = abs(n - (4 + trial)) + 1.4 * abs(shift) + rng.random() * (trial + 2)
                        if previous:
                            score -= 30
                        candidates.append((score, t, n, lo))
            for _, t, n, lo in sorted(candidates):
                box = {point(k, z) for k in range(lo, lo + 3) for z in range(n, n + 3)}
                previous = receivers.get((lo, n))
                if not previous and any(cell in solid or cell in arcs for cell in box):
                    continue
                for bend in sorted({2, n - 1, (n + 1) // 2}):
                    poly = [point(t0, z) for z in range(bend + 1)]
                    sign = 1 if t > t0 else -1
                    if t != t0:
                        poly.extend(point(k, bend) for k in range(t0 + sign, t + sign, sign))
                    poly.extend(point(t, z) for z in range(bend + 1, n + 1))
                    wire = []
                    for a, b, c in zip(poly, poly[1:], poly[2:]):
                        inc = direction(b, a)
                        out = direction(b, c)
                        if r["向"] == "进":
                            inc, out = out, inc
                        existing = arcs.get(b, [])
                        if b in solid or (
                            existing
                            and not (
                                len(existing) == 1
                                and (inc + 2) % 4 == out
                                and (existing[0][0] + 2) % 4 == existing[0][1]
                                and existing[0][0] % 2 != inc % 2
                            )
                        ):
                            break
                        wire.append((b, (inc, out)))
                    else:
                        paths[r["线"]] = poly
                        solid.update(box)
                        for pos, arc in wire:
                            arcs[pos].append(arc)
                        facing = side if r["向"] == "出" else SIDES[(sd + 2) % 4]
                        if previous:
                            previous[1].add(t)
                            break
                        receivers[lo, n] = (load, {t})
                        boxes.append(
                            {
                                "种类": ["协议储存箱", facing],
                                "名": f"折线试箱{r['线']}",
                                "位置": [min(i for i, j in box), min(j for i, j in box)],
                            }
                        )
                        break
                if r["线"] in paths:
                    break
            else:
                break
        else:
            for pos, v in sorted(arcs.items()):
                kind = (
                    ["桥接器", "上"] if len(v) == 2 else ["传送带", SIDES[v[0][0]], SIDES[v[0][1]]]
                )
                boxes.append({"种类": kind, "位置": list(pos)})
            return boxes, paths
    raise FixtureFailure(f"{side}侧可用条带 {length}×{depth}，直线与错开试箱均未封通")


def trunk_stands(side, length, depth, pins, point, *, anchors=None, pitch=2):
    """At zero steps, like inputs may share a source, like outputs a receiver."""
    groups = defaultdict(list)
    for r in pins:
        groups[r["向"], r["货"]].append(r)
    if 3 * len(groups) > length:
        return None
    # Each group has a separate box. Select an existing stem on its near face.
    chosen = []
    used = set()
    for key, lanes in sorted(groups.items(), key=lambda kv: len(kv[1])):
        options = []
        for r in lanes:
            t = r["格"]
            for lo in range(max(0, t - 2), min(length - 3, t) + 1):
                if anchors is not None and anchors[key] != (lo, t):
                    continue
                if used.isdisjoint(range(lo, lo + 3)):
                    options.append((sum(abs(v["格"] - t) for v in lanes), abs(t - lo - 1), lo, t))
        if not options:
            return None
        _, _, lo, t = min(options)
        used.update(range(lo, lo + 3))
        chosen.append((key, lanes, lo, t))
    level = 2
    dist = 2 + pitch * (len(pins) - len(groups))
    if dist + 2 > depth:
        return None
    pieces = []
    tails = {}
    junctions = {}
    arcs = defaultdict(set)
    for (io, item), lanes, lo, t in chosen:
        box = [point(lo + i, dist + j) for i in range(3) for j in range(3)]
        facing = side if io == "出" else SIDES[(SIDES.index(side) + 2) % 4]
        pieces.append(
            {
                "名": f"试总箱{side}{t}",
                "位置": [min(x for x, y in box), min(y for x, y in box)],
                "种类": ["协议储存箱", facing],
            }
        )
        for r in lanes:
            a = r["格"]
            if a == t:
                path = [point(t, n) for n in range(dist + 1)]
            else:
                delta = 1 if t > a else -1
                path = [point(a, n) for n in range(level + 1)]
                path.extend(point(k, level) for k in range(a + delta, t + delta, delta))
                path.extend(point(t, n) for n in range(level + 1, dist + 1))
                junctions[point(t, level)] = ["汇流器" if io == "出" else "分流器", side]
                level += pitch
            tails[r["线"]] = path
            for prev, pos, nxt in zip(path, path[1:], path[2:]):
                inc, out = direction(pos, prev), direction(pos, nxt)
                arcs[pos].add((inc, out) if io == "出" else (out, inc))
    for pos, edges in sorted(arcs.items()):
        if pos in junctions:
            kind = junctions[pos]
        elif len(edges) == 1:
            a, b = next(iter(edges))
            kind = ["传送带", SIDES[a], SIDES[b]]
        elif (
            len(edges) == 2
            and all((a + 2) % 4 == b for a, b in edges)
            and len({a % 2 for a, b in edges}) == 2
        ):
            kind = ["桥接器", "上"]
        else:
            return None
        pieces.append({"位置": list(pos), "种类": kind})
    return pieces, tails
