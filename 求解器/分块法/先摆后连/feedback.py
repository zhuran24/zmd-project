"""从几何投影上求分隔。重算必须穿过的条数后才把分隔送回主模型。"""

from collections import Counter
from itertools import combinations
import networkx as nx
from geometry import rect_cells, step


def projected(inst, geometry):
    poses, poles = geometry
    blocked = set()
    for pose in poses:
        blocked.update(rect_cells(inst.rect(pose)))
    for a, b in poles:
        blocked.update(rect_cells((a, b, 2, 2)))
    free = inst.cells - blocked
    groups = [
        (src, counts, set(cs) & free)
        for g in [inst.groups, *(inst.ports(pose) for pose in poses)]
        for src, _, counts, cs in g
    ]
    return free, groups


def deficit(free, groups, region):
    outside_cells = free - region
    cut = sum(step(c, d) in outside_cells for c in region & free for d in range(4))
    lo, hi = Counter(), Counter()
    for src, counts, opts in groups:
        inside = len(opts & region)
        outside = len(opts) - inside
        for t, n in counts.items():
            least, most = max(0, n - outside), min(n, inside)
            lo[t] += least if src else -most
            hi[t] += most if src else -least
    forced = {t: max(0, v, -hi[t]) for t, v in lo.items()}
    return cut, {str(t): n for t, n in forced.items() if n}


def separate(inst, geom, end):
    from time import monotonic

    free, groups = projected(inst, geom)
    found = {}

    def test(cells):
        region = frozenset(cells)
        if region and len(region) > len(inst.grid) // 2:
            region = frozenset(inst.cells - region)
        if not region or region in found:
            return
        cap, counts = deficit(free, groups, region)
        if sum(counts.values()) > cap:
            found[region] = dict(cells=sorted(region), capacity=cap, forced=counts)

    graph = nx.DiGraph()
    graph.add_nodes_from(free)
    for c in free:
        for d in (1, 2):
            q = step(c, d)
            if q in free:
                graph.add_edge(c, q, capacity=1)
                graph.add_edge(q, c, capacity=1)
    for component in nx.weakly_connected_components(graph):
        test(component)
    # Look for occupied pockets with a narrow neck even in a connected domain.
    tags = list(inst.lines)
    sets = [(t,) for t in tags] + list(combinations(tags, 2)) + [tuple(tags)]
    for subset in sets:
        if monotonic() >= end:
            break
        g = graph.copy()
        g.add_nodes_from(["src", "dst"])
        count = 0
        for j, (src, ns, cells) in enumerate(groups):
            n = sum(ns[t] for t in subset)
            if not n:
                continue
            if src:
                g.add_edge("src", j, capacity=n)
                count += n
            else:
                g.add_edge(j, "dst", capacity=n)
            for c in cells:
                a, b = (j, c) if src else (c, j)
                g.add_edge(a, b, capacity=1)
        value, (left, _) = nx.minimum_cut(g, "src", "dst")
        if value < count:
            test(left & free)
    return list(found.values())


def missing_ports(inst, geom):
    free, _ = projected(inst, geom)
    rules = []
    for pose in geom[0]:
        for _, _, counts, cells in inst.ports(pose):
            need = sum(counts.values())
            if len(free.intersection(cells)) < need:
                rules.append(dict(kind="机口净空", pose=pose, front=cells, need=need))
    for _, _, counts, cells in inst.groups:
        need = sum(counts.values())
        if len(free.intersection(cells)) < need:
            rules.append(dict(kind="边口净空", front=cells, need=need))
    return rules


def coefficient(groups, region, blocked, signs):
    """下界：在所述格仍堵住时，供方至少落入、需方至多落入多少有符号端点。"""
    total = 0
    for src, _, counts, options in groups:
        opts = set(options) - blocked
        inside = len(opts & region)
        outside = len(opts) - inside
        for tag, n in counts.items():
            sign = signs.get(tag, 0) * (1 if src else -1)
            if sign > 0:
                total += max(0, n - outside)
            elif sign < 0:
                total -= min(n, inside)
    return total


def geometry_certificate(inst, geom, cut):
    """把区域不等式投影到姿势与空格。所有档次都可以直接加，无需打开端点模型。"""
    region = set(map(tuple, cut["cells"]))
    free, groups = projected(inst, geom)
    lo, hi = Counter(), Counter()
    for src, counts, opts in groups:
        inside = len(opts & region)
        outside = len(opts) - inside
        for tag, n in counts.items():
            a, b = max(0, n - outside), min(n, inside)
            lo[tag] += a if src else -b
            hi[tag] += b if src else -a
    signs = {k: 1 if lo[k] > 0 else -1 for k in inst.lines if lo[k] > 0 or hi[k] < 0}
    mouths = list(inst.groups)
    for p in geom[0]:
        mouths.extend(inst.ports(p))
    blocked = {c for _, _, _, opts in mouths for c in opts if c not in free}
    for c in sorted(blocked):
        test = blocked - {c}
        if coefficient(mouths, region, test, signs) > cut["capacity"]:
            blocked = test
    assert coefficient(mouths, region, blocked, signs) > cut["capacity"]
    return dict(cut, blocked=sorted(blocked), signs=[[*t, v] for t, v in signs.items()])


def add_projected(master, cut):
    region = frozenset(map(tuple, cut["cells"]))
    blocked = frozenset(map(tuple, cut["blocked"]))
    signs = {(item, rate): v for item, rate, v in cut["signs"]}
    margin = 2 * sum(master.i.lines.values())
    cap = []
    for a in region:
        for d in range(4):
            b = step(a, d)
            if b not in master.free or b in region:
                continue
            pair = tuple(sorted((a, b)))
            if pair not in master.links:
                v = master.links[pair] = master.m.new_bool_var("")
                for c in pair:
                    master.m.add_implication(v, master.free[c])
            cap.append(master.links[pair])
    lhs = coefficient(master.i.groups, region, blocked, signs)
    for pose, v in master.poses.items():
        k = coefficient(master.i.ports(pose), region, blocked, signs)
        if k:
            lhs += k * v
    master.m.add(lhs <= sum(cap) + margin * sum(master.free[c] for c in blocked))
