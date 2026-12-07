"""机位 CP 与自由格图使用相同的端点约定。直送线在块内没有运输端点。"""

import subprocess
from collections import Counter, defaultdict
from itertools import combinations
from time import monotonic
import networkx as nx
from macro_common import (
    cp,
    BUILD,
    SIDES,
    SIZES,
    rolebook,
    pose_rect,
    geometry,
    rect_cells,
    face,
    edge,
    step,
    demand_rows,
    core_options,
)


class Domain:
    def __init__(self, q, seg, direct=True):
        self.q, self.seg, self.direct = q, seg, direct
        self.frame = q["框"]
        self.cells = rect_cells(self.frame)
        self.book = rolebook(q)
        self.blocked = {c for _, rect in geometry(q) for c in rect_cells(rect)}
        self.fixed_ok = self.blocked <= self.cells and len(self.blocked) == sum(
            a * b for _, (_, _, a, b) in geometry(q)
        )
        self.fixed_groups = []
        for row in q.get("墙口", []):
            side = row["边"]
            d = (SIDES.index(side) + 2) % 4
            for j in range(row["数"]):
                c = edge(self.frame, side, row["起"] + 3 * j + 1)
                self.fixed_groups.append(
                    (True, (row["矿"], 20), 1, [(step(c, d), d)], None)
                )
        self.axes = sorted({axis for axis, _ in core_options(q) if axis})
        if "核心" in q:
            core = q["核心"]
            rect = (*core["位置"], 9, 9)
            for axis in self.axes:
                for row in core["出矿"]:
                    opts = [
                        (step(edge(rect, s, t), SIDES.index(s)), SIDES.index(s))
                        for s in row.get("边", axis)
                        if s in axis
                        for t in (1, 4, 7)
                    ]
                    self.fixed_groups.append(
                        (True, (row["矿"], 20), row["数"], opts, axis)
                    )
                for tag, n in Counter(demand_rows(core["收货"])).items():
                    opts = [
                        (step(edge(rect, s, t), SIDES.index(s)), SIDES.index(s))
                        for s in SIDES
                        if s not in axis
                        for t in range(1, 8)
                    ]
                    self.fixed_groups.append((False, tag, n, opts, axis))
        self.boundary = []
        self.direct_slots = set()
        for r in seg:
            d = SIDES.index(r["side"])
            tag = (r["item"], r["rate"])
            cs = [edge(self.frame, r["side"], t) for t in r["slots"]]
            cs = [c for c in cs if all(0 <= v < 70 for v in step(c, d))]
            self.boundary.append((r["io"] == "进", tag, r["n"], cs, d))
            if direct and r["io"] == "出":
                self.direct_slots.update((c, d, tag) for c in cs)

    def machine_groups(self, p):
        key, x, y, d = p
        for src, labels, side in (
            (True, self.book[key][2], d),
            (False, self.book[key][1], (d + 2) % 4),
        ):
            for tag, n in Counter(labels).items():
                yield src, tag, n, [
                    (step(c, side), side)
                    for c, _ in face(pose_rect(self.book, p), side)
                    if step(c, side) in self.cells
                    or (src and (c, side, tag) in self.direct_slots)
                ]

    def proposal(self, seed, sec, warm=None, cuts=()):
        ox, oy, w, h = self.frame

        def cell(c):
            return (c[1] - oy) * w + c[0] - ox

        keys = []
        sizes = []
        groups = []
        tags = {}

        def add(j, d, tag, src, n, cs):
            opts = [cell(c) for c in cs if c in self.cells]
            groups.append(
                [j, d, tags.setdefault(tag, len(tags)), int(src), n, len(opts), *opts]
            )

        for k, (n, ins, outs, f) in self.book.items():
            size = SIZES[f["kind"]]
            if not any(a <= w and b <= h for a, b in (size, size[::-1])):
                return dict(poses=[], poles=[], stats={})
            for _ in range(n):
                for src, labels, d in ((True, outs, 0), (False, ins, 2)):
                    for tag, num in Counter(labels).items():
                        add(len(keys), d, tag, src, num, [])
                keys.append(k)
                sizes.append(size)
        axis = (warm or {}).get("axis") or next(iter(self.axes), None)
        for src, tag, n, opts, ax in self.fixed_groups:
            if not ax or ax == axis:
                add(-1, -1, tag, src, n, sorted({p for p, _ in opts}))
        for src, tag, n, cs, d in self.boundary:
            add(-1, d, tag, src, n, cs)
        regions = list(
            dict.fromkeys(
                frozenset(cell(tuple(c)) for c in cut["cells"])
                for cut in cuts
                if "cells" in cut
            )
        )
        direct = sorted((cell(c), d, tags[tag]) for c, d, tag in self.direct_slots)
        # This is the annealer's trial inventory. Units always retains every legal pole site.
        poles_warm = [] if warm is None else warm["poles"]
        npoles = max(
            len(poles_warm), min(len(keys), ((w + 11) // 12) * ((h + 11) // 12))
        )
        role_ids = {k: i for i, k in enumerate(self.book)}
        blocked = [g for g in cuts if "poses" in g and g.get("axis") == axis]
        rows = [
            [
                w,
                h,
                len(keys),
                len(groups),
                len(self.blocked),
                seed,
                sec,
                npoles,
                len(direct),
                len(regions),
                len(blocked),
            ],
            *([*size, role_ids[k]] for k, size in zip(keys, sizes)),
            [cell(c) for c in self.blocked],
            *groups,
            *direct,
            *([len(r), *sorted(r)] for r in regions),
        ]
        for g in blocked:
            rows.extend([role_ids[k], x - ox, y - oy, d] for k, x, y, d in g["poses"])
            rows.append([len(g["poles"]), *(cell(c) for c in g["poles"])])
        rows.append([int(warm is not None)])
        if warm is not None:
            by = defaultdict(list)
            for k, x, y, d in warm["poses"]:
                by[k].append([x - ox, y - oy, d])
            rows.extend(by[k].pop() for k in keys)
            rows.extend([x - ox, y - oy, 1] for x, y in poles_warm)
            rows.extend([w // 2, h // 2, 0] for _ in range(npoles - len(poles_warm)))
        data = "".join(" ".join(map(str, row)) + "\n" for row in rows)
        result = subprocess.run(
            [BUILD / "pose_search"],
            input=data,
            text=True,
            check=True,
            capture_output=True,
        )
        lines = result.stdout.splitlines()
        if len(lines) != len(keys) + npoles + 1:
            raise ValueError("原生提议行数不符")
        poses = []
        for k, line in zip(keys, lines[: len(keys)], strict=True):
            x, y, d = map(int, line.split())
            poses.append((k, x + ox, y + oy, d))
        poles = [
            (x + ox, y + oy)
            for line in lines[len(keys) : -1]
            for x, y, on in [map(int, line.split())]
            if on
        ]
        fields = (
            "overlap",
            "unpowered",
            "missing",
            "direct_pairs",
            "cut_excess",
            "direct_distance",
            "blocked",
            "score",
        )
        stats = dict(zip(fields, map(float, lines[-1].split()), strict=True))
        return dict(poses=poses, poles=poles, stats=stats, regions=len(regions))

    def candidates(self, proposal, near):
        x, y, w, h = self.frame
        if proposal is None:
            for key in self.book:
                for d in range(4):
                    _, _, a, b = pose_rect(self.book, (key, 0, 0, d))
                    for i in range(x, x + w - a + 1):
                        for j in range(y, y + h - b + 1):
                            yield key, i, j, d
        else:
            offsets = (
                [(0, 0)] if not near else [(0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)]
            )
            for k, i, j, d in proposal:
                for dx, dy in offsets:
                    for rot in (range(4) if near and not dx and not dy else (d,)):
                        yield k, i + dx, j + dy, rot


class Units:
    def __init__(
        self,
        dom,
        proposed=None,
        near=False,
        known=None,
        cuts=(),
        end=float("inf"),
        flexible=False,
        pole_hint=None,
    ):
        self.dom = dom
        m = self.m = cp.CpModel()
        if not dom.fixed_ok:
            m.add_bool_or([])
        self.free = {c: m.new_bool_var("") for c in dom.cells}
        self.poses = {}
        self.poles = {}
        self.axes = {s: m.new_bool_var("") for s in dom.axes}
        if self.axes:
            m.add_exactly_one(self.axes.values())
            if known and known.get("axis"):
                m.add(self.axes[known["axis"]] == 1)
        cover = defaultdict(list)
        counts = defaultdict(list)
        self.terms = defaultdict(list)
        self.ports = defaultdict(list)
        self.directs = defaultdict(list)
        self.ends = defaultdict(list)
        self.links = {}
        fixed = known is not None
        proposals = known["poses"] if fixed else proposed
        world = dom.cells - dom.blocked
        chosen = {tuple(p) for p in proposals or []}
        occupied = set()
        if (fixed or proposed is not None) and not near and not flexible:
            occupied = {c for p in chosen for c in rect_cells(pose_rect(dom.book, p))}
        anchors = []
        if near and not flexible and proposed:
            # For disjoint per-unit domains exactly one pose belongs to each anchor.
            # Its common footprint is unavailable to any pole or transport landing.
            groups = [set(dom.candidates([p], True)) for p in proposed]
            hits = Counter(p for group in groups for p in group)
            for group in groups:
                if all(hits[p] == 1 for p in group):
                    anchors.append(group)
                    occupied.update(
                        set.intersection(
                            *(rect_cells(pose_rect(dom.book, p)) for p in group)
                        )
                    )
        open_sites = world - occupied
        x, y, w, h = dom.frame
        candidates = (
            map(tuple, known["poles"])
            if fixed
            else ((i, j) for i in range(x, x + w - 1) for j in range(y, y + h - 1))
        )
        for i, j in candidates:
            cells = rect_cells((i, j, 2, 2))
            if cells - world or cells & occupied:
                if fixed:
                    m.add_bool_or([])
                continue
            z = self.poles[i, j] = m.new_bool_var("")
            if fixed:
                m.add(z == 1)
            for c in cells:
                cover[c].append(z)
        for pose in dict.fromkeys(dom.candidates(proposals, near)):
            if monotonic() > end:
                raise TimeoutError("单位建模时限")
            k, i, j, d = pose
            rect = pose_rect(dom.book, pose)
            cells = rect_cells(rect)
            if cells - world:
                continue
            z = self.poses[pose] = m.new_bool_var("")
            counts[k].append(z)
            for c in cells:
                cover[c].append(z)
            _, _, a, b = rect
            supply = [
                v
                for (px, py), v in self.poles.items()
                if i - 6 <= px <= i + a + 4 and j - 6 <= py <= j + b + 4
            ]
            m.add_bool_or(supply).only_enforce_if(z)
            for src, tag, n, opts in dom.machine_groups(pose):
                self.machine(src, tag, n, opts, z, open_sites, direct=dom.direct)
        for group in anchors:
            m.add_exactly_one(self.poses[p] for p in group if p in self.poses)
        if pole_hint is not None:
            hints = set(map(tuple, pole_hint))
            for pt, v in self.poles.items():
                m.add_hint(v, int(pt in hints))
            for p, v in self.poses.items():
                m.add_hint(v, int(p in chosen))
        for k, (n, *_) in dom.book.items():
            m.add(sum(counts[k]) == n)
        for c, v in self.free.items():
            m.add(v + sum(cover[c]) == int(c in world))
        for src, tag, n, opts, axis in dom.fixed_groups:
            self.machine(src, tag, n, opts, self.axes.get(axis, 1), world - occupied)
        boundary = defaultdict(list)
        for src, tag, n, cells, d in dom.boundary:
            flags = []
            for c in cells:
                v = m.new_bool_var("")
                flags.append(v)
                boundary[c, d].append(v)
                regular = m.new_bool_var("")
                m.add(regular <= self.free[c])
                self.terms[c, tag].append(regular if src else -regular)
                self.ends[c, src].append(regular)
                self.ports[c, d].append(regular)
                # A direct virtual source and sink cancel at the same external contact.
                direct = self.directs.get((c, d, tag), []) if not src else []
                m.add(v == regular + sum(direct))
            m.add(sum(flags) == n)
        for vs in [*boundary.values(), *self.ports.values()]:
            m.add_at_most_one(vs)
        for (c, src), vs in self.ends.items():
            m.add(sum(vs) <= 2 * self.free[c])
        total = sum(n * len(ins) for n, ins, outs, f in dom.book.values()) + len(
            demand_rows(dom.q.get("核心", {}).get("收货", []))
        )
        m.add(2 * sum(self.free.values()) >= total)
        self.tags = {t for c, t in self.terms}
        self.straight()
        for cut in cuts:
            if "cells" in cut:
                self.region(set(map(tuple, cut["cells"])))
            else:
                self.block(cut)
        m.minimize(
            4 * sum(self.poles.values())
            + sum(v for p, v in self.poses.items() if p not in chosen)
        )

    def machine(self, src, tag, n, opts, on, world, direct=False):
        m = self.m
        vs = []
        for c, d in opts:
            if c in world:
                v = m.new_bool_var("")
                m.add(v <= self.free[c])
                vs.append(v)
                self.terms[c, tag].append(v if src else -v)
                self.ends[c, src].append(v)
                self.ports[c, (d + 2) % 4].append(v)
            elif direct and c not in self.dom.cells and src:
                source = step(c, (d + 2) % 4)
                if (source, d, tag) in self.dom.direct_slots:
                    v = m.new_bool_var("")
                    vs.append(v)
                    self.directs[source, d, tag].append(v)
        m.add(sum(vs) == n * on)

    def link(self, c, p):
        pair = tuple(sorted((c, p)))
        if pair not in self.links:
            z = self.links[pair] = self.m.new_bool_var("")
            for t in pair:
                self.m.add(z <= self.free[t])
        return self.links[pair]

    def constrain(self, balances, links):
        loads = []
        for val in balances:
            k = self.m.new_int_var(0, len(links), "")
            self.m.add(k >= val)
            self.m.add(k >= -val)
            loads.append(k)
        self.m.add(sum(loads) <= sum(links))

    def straight(self):
        x, y, w, h = self.dom.frame
        for axis in (0, 1):
            prefix = Counter()
            for a in range((x, y)[axis], (x + w - 1, y + h - 1)[axis]):
                stripe = [c for c in self.free if c[axis] == a]
                for tag in self.tags:
                    vs = [z for c in stripe for z in self.terms.get((c, tag), ())]
                    if vs:
                        val = self.m.new_int_var(-len(stripe), len(stripe), "")
                        self.m.add(val == prefix[tag] + sum(vs))
                        prefix[tag] = val
                self.constrain(
                    prefix.values(), [self.link(c, step(c, 1 + axis)) for c in stripe]
                )

    def region(self, region):
        links = [
            self.link(c, n)
            for c in region
            for d in range(4)
            if (n := step(c, d)) in self.free and n not in region
        ]
        self.constrain(
            [
                sum(z for c in region for z in self.terms.get((c, t), ()))
                for t in self.tags
            ],
            links,
        )

    def block(self, geom):
        if all(tuple(p) in self.poses for p in geom["poses"]) and all(
            tuple(p) in self.poles for p in geom["poles"]
        ):
            vs = [self.poses[tuple(p)] for p in geom["poses"]] + [
                self.poles[tuple(p)] for p in geom["poles"]
            ]
            if geom.get("axis"):
                vs.append(self.axes[geom["axis"]])
            self.m.add_bool_or([~v for v in vs])

    def result(self, s):
        return dict(
            poses=[p for p, v in self.poses.items() if s.value(v)],
            poles=[p for p, v in self.poles.items() if s.value(v)],
            axis=next((a for a, v in self.axes.items() if s.value(v)), None),
        )


def projection(dom, g):
    free = dom.cells - dom.blocked
    for p in g["poses"]:
        free -= rect_cells(pose_rect(dom.book, p))
    for x, y in g["poles"]:
        free -= rect_cells((x, y, 2, 2))
    groups = []
    virtual = defaultdict(set)
    for p in g["poses"]:
        for src, tag, n, opts in dom.machine_groups(p):
            sites = set()
            for c, d in opts:
                if c in free:
                    sites.add(c)
                elif c not in dom.cells and src:
                    sites.add(c)
                    virtual[d, tag].add(c)
            groups.append((src, tag, n, sites))
    for src, tag, n, opts, axis in dom.fixed_groups:
        if axis in (None, g["axis"]):
            groups.append((src, tag, n, {c for c, _ in opts} & free))
    for src, tag, n, cs, d in dom.boundary:
        opts = set(cs) & free
        if not src:
            opts |= {step(c, d) for c in cs} & virtual[d, tag]
        groups.append((src, tag, n, opts))
    return free, groups


def geometry_certificate(free, groups, region):
    exterior = free - region
    cap = sum(step(c, d) in exterior for c in region & free for d in range(4))
    lo, hi = Counter(), Counter()
    for src, t, n, opts in groups:
        least = max(0, n - len(opts - region))
        most = min(n, len(opts & region))
        lo[t] += least if src else -most
        hi[t] += most if src else -least
    need = sum(max(0, lo[t], -hi[t]) for t in lo)
    if need > cap:
        return dict(cells=sorted(region), capacity=cap, deficit=need)


def separate(dom, g, end):
    free, groups = projection(dom, g)
    graph = nx.DiGraph()
    graph.add_nodes_from(free)
    for c in free:
        for d in range(4):
            n = step(c, d)
            if n in free:
                graph.add_edge(c, n, capacity=1)
    found = {}

    def test(region):
        region = frozenset(region & free)
        if region and region not in found:
            cut = geometry_certificate(free, groups, region)
            if cut:
                found[region] = cut

    for cc in nx.weakly_connected_components(graph):
        test(cc)
    tags = sorted({t for _, t, _, _ in groups})
    for subset in [*[(t,) for t in tags], *combinations(tags, 2), tags]:
        if monotonic() >= end:
            break
        net = graph.copy()
        net.add_nodes_from(("s", "t"))
        for i, (src, t, n, cs) in enumerate(groups):
            if t not in subset:
                continue
            if src:
                net.add_edge("s", i, capacity=n)
            else:
                net.add_edge(i, "t", capacity=n)
            for c in cs:
                a, b = (i, c) if src else (c, i)
                net.add_edge(a, b, capacity=1)
        _, (left, right) = nx.minimum_cut(net, "s", "t")
        test(left)
        test(right)
    return list(found.values())


def congested_neighbourhood(dom, geom, regions):
    """只松开拥堵区最近一组机位。全部历史割由 Units 再校验。"""
    free, groups = projection(dom, geom)
    if regions:
        region = set(
            map(
                tuple, max(regions, key=lambda r: r["deficit"] - r["capacity"])["cells"]
            )
        )
        rim = {
            c for c in region if any(step(c, d) in dom.cells - region for d in range(4))
        }
    else:
        # With no separating cut, score terminal pressure near cells of small free degree.
        loads = Counter()
        for _, _, n, sites in groups:
            for c in sites & free:
                loads[c] += n / max(1, len(sites))
        if not loads:
            return list(map(tuple, geom["poses"]))
        rim = {
            max(
                loads,
                key=lambda c: loads[c]
                / max(1, sum(step(c, d) in free for d in range(4))),
            )
        }
    if not rim:
        return list(map(tuple, geom["poses"]))
    poses = list(map(tuple, geom["poses"]))

    def distance(p):
        x, y, a, b = pose_rect(dom.book, p)
        return min(
            max(0, x - i, i - x - a + 1) + max(0, y - j, j - y - b + 1) for i, j in rim
        )

    nearby = sorted(poses, key=distance)[: max(2, (len(poses) + 2) // 3)]
    return list(dict.fromkeys([*poses, *dom.candidates(nearby, True)]))
