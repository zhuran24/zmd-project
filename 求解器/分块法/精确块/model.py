"""点对点及局部分汇精确可行性模型。坐标与方向直接使用下层的绝对屏幕坐标。"""

from collections import Counter, defaultdict
from functools import lru_cache
from ortools.sat.python import cp_model as cp
from config import SPECS, SIZES
from irregular import FIELDS, interfaces
from common import PRODUCTS, SIDES, step, edge, rect_cells, demand_rows
from problem import geometry, core_options, normalize_core, normalize_boxes
from role_groups import role_groups

def loads(rows):
    return [(item, rate) for item, _, rates in rows for rate in rates]


def _wall_ore_quota(p):
    raw = p.get("墙口配额")
    if raw is None:
        br = p.get("边界规则")
        if isinstance(br, dict):
            raw = br.get("墙口配额")
    if raw is None:
        return None
    return {str(k): int(v) for k, v in raw.items() if int(v) > 0}


def _role_groups(p):
    br = p.get("边界规则", {})
    units = []
    balance = Counter()
    for key, n in p["规格"].items():
        if n:
            r = SPECS[key]
            units.append(
                (key, n, loads(r["进货"]), loads(r["出货"]), dict(kind=r["机型"], spec=key))
            )
    for r in interfaces(p):
        balance[r["货"], r["速"]] += 1 if r["向"] == "进" else -1
    core = normalize_core(p)
    wall_quota = _wall_ore_quota(p)
    if wall_quota is not None:
        for ore_name, cnt in wall_quota.items():
            balance[ore_name, 20] += cnt
    else:
        for r in p.get("墙口", []):
            if r.get("矿") is not None:
                balance[r["矿"], 20] += r.get("数", 1)
    for r in (core or {}).get("出矿", []):
        balance[r["矿"], 20] += r["数"]
    for i, box in enumerate(normalize_boxes(p)):
        ins = demand_rows(box["收货"])
        units.append((f"箱{i}", 1, ins, [], dict(kind="协议储存箱", box=i)))
    if core:
        balance.subtract(demand_rows(core.get("收货", [])))
    return role_groups(
        units,
        balance,
        PRODUCTS,
        half_three=br.get("half_leaf_three_way", False),
        allow_product_merge=br.get("allow_product_merge", True),
        allow_junctions=bool(br) or p.get("允许分汇", False),
        free_items=p.get("_free_junction_items", ()),
    )


def roles(p):
    """不附加可选分流器、优先一次汇入的基础角色，供旧题及占格下界使用。"""
    for mode, payload in _role_groups(p):
        if mode == "fixed":
            yield payload
        elif mode == "merge_options":
            yield payload[0]
        else:
            base, multi, _, n, k = payload
            yield multi[0], k, *multi[1:]
            if n > k:
                yield base[0], n - k, *base[1:]


def _flexible_role_groups(p):
    if p.get("边界规则") or p.get("允许分汇"):
        yield from _role_groups(p)
    else:
        for row in roles(p):
            yield "fixed", row


class Block:
    def __init__(
        self,
        p,
        order=False,
        direct=False,
        outside=False,
        minimize=False,
        *,
        direct_mode=None,
        allow_boundary_bridge=None,
        power_mode=None,
    ):
        self.p = p
        self.root_w, self.root_h = p.get("根框", [70, 70])
        br = p.get("边界规则", {})
        pwr = p.get("供电", {})

        if direct_mode is None:
            direct_mode = br.get("direct_mode", "out_only" if direct else "none")
        if direct_mode not in ("none", "out_only", "both"):
            raise ValueError(f"非法 direct_mode: {direct_mode}")
        self.direct_mode = direct_mode
        self.direct_out = direct_mode in ("out_only", "both")
        self.direct_in = direct_mode == "both"
        self.direct = self.direct_out

        if allow_boundary_bridge is None:
            allow_boundary_bridge = bool(br.get("allow_boundary_bridge", False))
        self.allow_boundary_bridge = bool(allow_boundary_bridge)

        self.forbid_mouths = {
            ((int(gx), int(gy)), SIDES.index(str(sd)))
            for gx, gy, sd in br.get("forbid_mouth_cells", [])
        }

        if power_mode is None:
            if "mode" in pwr:
                power_mode = pwr["mode"]
            elif outside and FIELDS.isdisjoint(p):
                power_mode = "outside_strip"
            else:
                power_mode = "self_contained"
        elif power_mode == "outside_strip" and not FIELDS.isdisjoint(p):
            power_mode = "self_contained"
        self.power_mode = power_mode
        self.outside = power_mode == "outside_strip"

        self.m = m = cp.CpModel()
        self.blocked = set(map(tuple, p.get("禁用格", [])))
        self.grid = sorted(rect_cells(p["框"]) - self.blocked)
        self.places = []
        self.pins = []
        self.mouths = defaultdict(list)
        self.junc_mouths = defaultdict(list)
        self.phys_mouths = defaultdict(list)
        self.nontrans_phys_mouths = defaultdict(list)
        self.junction_at = defaultdict(list)
        self.junction_checks = []
        self.max_optional_junctions = 0
        self.cover = defaultdict(list)
        self.ext_cover = defaultdict(list)
        self.tags = {}
        self.core_choices = []
        self.arc = {}
        self.color = {}
        self.belt, self.bridge, self.track = {}, {}, {}
        for c in self.grid:
            for d in range(4):
                self.arc[c, d] = m.new_bool_var("")
            self.belt[c], self.bridge[c], self.track[c] = [
                m.new_bool_var("") for _ in range(3)
            ]
            m.add(self.track[c] == self.belt[c] + self.bridge[c])

        for cell in br.get("forbid_bridge_cells", ()):
            bridge = self.bridge.get(tuple(cell))
            if bridge is not None:
                m.add(bridge == 0)

        raw_existing = (
            []
            if self.power_mode == "relaxed_ignore"
            else [*p.get("现有桩", []), *pwr.get("fixed_poles", [])]
        )
        self.existing = []
        self.existing_cells = set()
        for pt in raw_existing:
            tpt = (int(pt[0]), int(pt[1]))
            if tpt in self.existing:
                continue
            pcells = rect_cells([tpt[0], tpt[1], 2, 2])
            if self.existing_cells & pcells:
                m.add_bool_or([])
            self.existing.append(tpt)
            self.existing_cells |= pcells
        self.forbidden_poles = {
            (int(a), int(b)) for a, b in pwr.get("forbidden_poles", [])
        }

        fixed = set()
        self.reserved_cells = set()
        for kind, rect in geometry(p):
            occ = rect_cells(rect)
            if fixed & occ or not occ.issubset(self.grid):
                m.add_bool_or([])
            fixed |= occ
            if kind == "禁放区":
                self.reserved_cells |= occ
        in_grid_poles = self.existing_cells & set(self.grid)
        if fixed & in_grid_poles:
            m.add_bool_or([])
        fixed |= in_grid_poles
        self.fixed_pole_grid_cells = in_grid_poles
        self.fixed = fixed | self.blocked

        self.external = defaultdict(list)
        shared_cells = self.boundary()
        self.facilities()
        self.poles = {}
        x, y, w, h = p["框"]
        allow_new = bool(p.get("允许新桩", True)) and bool(
            pwr.get("allow_new_poles", True)
        )
        if self.power_mode == "relaxed_ignore" or not allow_new:
            positions = ()
        elif self.power_mode == "outside_strip":
            positions = sorted(
                {(i, j) for i in range(x, x + w - 1) for j in (y - 2, y + h)}
                | {(i, j) for i in (x - 2, x + w) for j in range(y, y + h - 1)}
            )
        elif self.power_mode == "relaxed_shared_pool":
            positions = sorted(
                (
                    (i, j)
                    for i in range(x - 6, x + w + 5)
                    for j in range(y - 6, y + h + 5)
                ),
                key=lambda pt: (
                    max(0, x - pt[0], pt[0] + 2 - (x + w))
                    + max(0, y - pt[1], pt[1] + 2 - (y + h)),
                    pt[0],
                    pt[1],
                ),
            )
        else:
            positions = (
                (i, j)
                for i in range(x, x + w - 1)
                for j in range(y, y + h - 1)
            )
        for i, j in positions:
            if (i, j) in self.forbidden_poles:
                continue
            if not (0 <= i <= self.root_w - 2 and 0 <= j <= self.root_h - 2):
                continue
            pcells = rect_cells([i, j, 2, 2])
            if pcells & (self.fixed | self.existing_cells):
                continue
            if self.power_mode in ("self_contained", "fixed_shared") and not pcells.issubset(
                self.track
            ):
                continue
            v = m.new_bool_var("")
            self.poles[i, j] = v
            for c in pcells:
                if c in self.track:
                    self.cover[c].append(v)
                else:
                    self.ext_cover[c].append(v)
        if self.power_mode in ("outside_strip", "relaxed_shared_pool"):
            # The first cell across an active interface cannot be blocked by a pole.
            for _, c, d, _, _, pin in self.pins:
                n = step(c, d)
                if n not in self.track:
                    self.ext_cover[n].append(pin)
            for vs in self.ext_cover.values():
                if len(vs) > 1:
                    m.add_at_most_one(vs)
        self.machines()
        for c, d in self.forbid_mouths:
            for mv in (
                self.nontrans_phys_mouths[c, d, True]
                + self.nontrans_phys_mouths[c, d, False]
            ):
                m.add(mv == 0)
        for c in self.grid:
            m.add(sum(self.cover[c]) + self.track[c] <= int(c not in fixed))
        self.transport(order)
        if minimize:
            all_roles = list(roles(p))
            junction_count = sum(
                n
                for _, n, _, _, f in all_roles
                if f["kind"] in ("分流器", "汇流器")
            )
            inputs = sum(r["向"] == "进" for r in interfaces(p))
            sinks = sum(
                n * len(ins)
                for _, n, ins, _, f in all_roles
                if f["kind"] not in ("分流器", "汇流器")
            )
            core = normalize_core(p)
            if core:
                sinks += len(demand_rows(core.get("收货", [])))
            internal = max(0, sinks - inputs - 3 * (junction_count + self.max_optional_junctions))
            outputs = len(interfaces(p)) - inputs
            pairs = min(shared_cells, inputs, outputs)
            if self.direct_in and self.direct_out:
                boundary_tracks = 0
            elif self.direct_out:
                boundary_tracks = inputs
            else:
                boundary_tracks = inputs + outputs - pairs
            track_floor = boundary_tracks + (internal + 1) // 2
            m.add(sum(self.track.values()) >= track_floor)
            powered_units = any(p["规格"].values()) or bool(p.get("成品箱"))
            needs_pole = (
                powered_units
                and self.power_mode == "self_contained"
                and not self.existing
            )
            if needs_pole:
                m.add(sum(self.poles.values()) >= 1)
            self.cost_floor = track_floor + junction_count + (4 if needs_pole else 0)
            pole_term = (
                4 * sum(self.poles.values())
                if self.power_mode in ("self_contained", "fixed_shared")
                else 0
            )
            junc_term = sum(v for vs in self.junction_at.values() for v in vs)
            m.minimize(sum(self.track.values()) + junc_term + pole_term)

    def tag(self, label):
        return self.tags.setdefault(label, len(self.tags) + 1)

    def boundary(self):
        p, m = self.p, self.m
        x, y, w, h = p["框"]
        candidates = defaultdict(list)
        bycell = defaultdict(list)
        for i, r in enumerate(interfaces(p)):
            s = r["边"]
            label = self.tag((r["货"], r["速"]))
            seg = tuple(r["段"]) if r.get("段") is not None else None
            lseg = tuple(r["局段"]) if r.get("局段") is not None else None
            group = (
                s,
                r["向"],
                label,
                r.get("格"),
                seg,
                lseg,
                tuple(r.get("位置", ())),
            )
            candidates[group].append(i)
        for (s, io, label, slot, seg, lseg, pos), ids in candidates.items():
            d = SIDES.index(s)
            opp = (d + 2) % 4
            opts = []
            for t in (range(1) if pos else range(h if d % 2 else w)):
                c = pos or edge(p["框"], s, t)
                if c not in self.track:
                    continue
                if c in self.reserved_cells or c in self.fixed_pole_grid_cells:
                    continue
                g_coord = c[1] if d % 2 else c[0]
                if lseg is not None and not (lseg[0] <= t <= lseg[1]):
                    continue
                if seg is not None and not (seg[0] <= g_coord <= seg[1]):
                    continue
                if slot is not None:
                    if seg is not None and lseg is None:
                        if g_coord != slot:
                            continue
                    elif t != slot:
                        continue
                n = step(c, d)
                if n in self.existing_cells or not (
                    0 <= n[0] < self.root_w and 0 <= n[1] < self.root_h
                ):
                    continue
                if io == "进" and (n, opp) not in self.arc:
                    self.arc[n, opp] = m.new_bool_var("")
                v = m.new_bool_var("")
                bycell[c].append((d, io, v))
                self.external[c, d, io].append(v)
                self.pins.append((ids, c, d, io, label, v))
                opts.append(v)
            m.add(sum(opts) == len(ids))
        shared_cells = 0
        for c, pins in bycell.items():
            by_face = defaultdict(list)
            for d, io, v in pins:
                by_face[d].append(v)
            for vs in by_face.values():
                m.add_at_most_one(vs)
            if len(by_face) > 1 and len({io for _, io, _ in pins}) == 2:
                shared_cells += 1
        return shared_cells

    def register(
        self, ports, outgoing, labels, active, direct=False, *, is_transport=False
    ):
        """把真实端口（含未指派的口）登记给桥与边界。按端口组精确计各标签。"""
        m = self.m
        for c, d in ports:
            if c in self.track:
                self.phys_mouths[c, d, outgoing].append(active)
                if not is_transport:
                    self.nontrans_phys_mouths[c, d, outgoing].append(active)
        io_key = "出" if outgoing else "进"
        valid_ports = [
            (c, d)
            for c, d in ports
            if c in self.track
            and (
                step(c, d) in self.track
                or (
                    bool(self.external.get((c, d, io_key)))
                    if is_transport
                    else (
                        direct
                        and (c, d) not in self.forbid_mouths
                        and bool(self.external.get((c, d, io_key)))
                    )
                )
            )
        ]
        for c, d in valid_ports:
            self.mouths[c, d, outgoing].append(active)
            if is_transport:
                self.junc_mouths[c, d, outgoing].append(active)
        arcs = [
            ((c, d) if outgoing else (step(c, d), (d + 2) % 4))
            for c, d in valid_ports
        ]
        m.add(sum(self.arc[a] for a in arcs) == len(labels)).only_enforce_if(active)
        for l, k in Counter(labels).items():
            tag = self.tag(l)
            flags = [self.is_color(a, tag) for a in arcs]
            m.add(sum(flags) == k).only_enforce_if(active)
        return [(a, self.arc[a]) for a in arcs]

    def is_color(self, a, tag):
        if (a, tag) not in self.color:
            self.color[a, tag] = self.m.new_bool_var("")
        return self.color[a, tag]

    def facilities(self):
        m, p = self.m, self.p
        wall_quota = _wall_ore_quota(p)
        if wall_quota is None:
            for k, r in enumerate(p.get("墙口", [])):
                d = (SIDES.index(r["边"]) + 2) % 4
                for j in range(r.get("数", 1)):
                    c = edge(p["框"], r["边"], r["起"] + 3 * j)
                    mouth = edge(p["框"], r["边"], r["起"] + 3 * j + 1)
                    v = m.new_constant(1)
                    body = dict(
                        kind="仓库取货口",
                        name=f"墙{k}.{j}",
                        x=c[0],
                        y=c[1],
                        d=d,
                        item=r["矿"],
                    )
                    self.places.append(
                        (
                            v,
                            body,
                            self.register(
                                [(mouth, d)], True, [(r["矿"], 20)], v, self.direct_out
                            ),
                            [],
                        )
                    )
        else:
            wall_slots = defaultdict(list)
            active_ores = sorted(wall_quota)
            for k, r in enumerate(p.get("墙口", [])):
                d = (SIDES.index(r["边"]) + 2) % 4
                for j in range(r.get("数", 1)):
                    c = edge(p["框"], r["边"], r["起"] + 3 * j)
                    mouth = edge(p["框"], r["边"], r["起"] + 3 * j + 1)
                    assignments = []
                    for ore_name in active_ores:
                        z = m.new_bool_var("")
                        wall_slots[ore_name].append(z)
                        assignments.append(z)
                        body = dict(
                            kind="仓库取货口",
                            name=f"墙{k}.{j}",
                            x=c[0],
                            y=c[1],
                            d=d,
                            item=ore_name,
                        )
                        self.places.append(
                            (
                                z,
                                body,
                                self.register(
                                    [(mouth, d)], True, [(ore_name, 20)], z, self.direct_out
                                ),
                                [],
                            )
                        )
                    # 几何层已经预留槽位，未选矿种时没有实体和物理端口。
                    m.add_at_most_one(assignments)
            for ore_name, cnt in wall_quota.items():
                m.add(sum(wall_slots[ore_name]) == cnt)
        core = normalize_core(p)
        if not core:
            return
        rect = [*core["位置"], 9, 9]
        for axis, feeds in core_options(p):
            v = m.new_bool_var("")
            self.core_choices.append(v)
            core_body = (
                v,
                dict(
                    kind="协议核心", name="核心", x=rect[0], y=rect[1], d=0, axis=axis
                ),
                [],
                [],
            )
            self.places.append(core_body)
            inputs = []
            for s in SIDES:
                d = SIDES.index(s)
                if s not in axis:
                    inputs.extend((edge(rect, s, t), d) for t in range(1, 8))
                    continue
                slots = defaultdict(list)
                for t in (1, 4, 7):
                    c = edge(rect, s, t)
                    assignments = []
                    for item in sorted({item for side, item in feeds if side == s}):
                        z = m.new_bool_var("")
                        slots[item].append(z)
                        assignments.append(z)
                        a = self.register(
                            [(c, d)], True, [(item, 20)], z, self.direct_out
                        )
                        body = dict(
                            kind="核口",
                            name=f"核{s}{t}",
                            x=c[0],
                            y=c[1],
                            d=d,
                            side=s,
                            output=True,
                            item=item,
                            offset=t,
                        )
                        self.places.append((z, body, a, []))
                    idle = m.new_bool_var("")
                    m.add(sum(assignments) + idle == v)
                    self.register([(c, d)], True, [], idle, self.direct_out)
                for item, vs in slots.items():
                    m.add(sum(vs) == feeds.count((s, item)) * v)
            ins = self.register(
                inputs, False, demand_rows(core["收货"]), v, self.direct_in
            )
            core_body[3].extend(ins)
        m.add_exactly_one(self.core_choices)

    def machines(self):
        x, y, w, h = self.p["框"]
        m = self.m

        @lru_cache(None)
        def powered(i, j, a, b):
            if self.power_mode == "relaxed_ignore" or getattr(
                self, "ignore_power", False
            ):
                return m.new_constant(1)
            if any(
                i - 6 <= px <= i + a + 4 and j - 6 <= py <= j + b + 4
                for px, py in self.existing
            ):
                return m.new_constant(1)
            options = [
                v
                for (px, py), v in self.poles.items()
                if i - 6 <= px <= i + a + 4 and j - 6 <= py <= j + b + 4
            ]
            z = m.new_bool_var("")
            m.add_bool_or(options).only_enforce_if(z)
            return z

        def build_role_poses(key, ins, outs, fields):
            vs = []
            is_junction = fields["kind"] in ("分流器", "汇流器")
            for d in range(4):
                a, b = SIZES[fields["kind"]]
                if d % 2:
                    a, b = b, a
                for i in range(x, x + w - a + 1):
                    for j in range(y, y + h - b + 1):
                        rect = [i, j, a, b]
                        footprint = rect_cells(rect)
                        if self.fixed & footprint:
                            continue
                        if is_junction:
                            c = (i, j)
                            if fields["kind"] == "分流器":
                                faces = [
                                    [(c, e) for e in range(4) if e != (d + 2) % 4],
                                    [(c, (d + 2) % 4)],
                                ]
                            else:
                                faces = [
                                    [(c, d)],
                                    [(c, e) for e in range(4) if e != d],
                                ]
                        else:
                            faces = [
                                [
                                    (edge(rect, SIDES[side], t), side)
                                    for t in range(b if side % 2 else a)
                                ]
                                for side in (d, (d + 2) % 4)
                            ]
                        if any(
                            len(labels)
                            > sum(
                                (
                                    step(c, side) in self.track
                                    and (
                                        is_junction
                                        or step(c, side) not in self.fixed
                                    )
                                )
                                or (
                                    bool(
                                        self.external.get(
                                            (c, side, "出" if outgoing else "进")
                                        )
                                    )
                                    if is_junction
                                    else bool(
                                        (
                                            self.direct_out
                                            if outgoing
                                            else self.direct_in
                                        )
                                        and (c, side) not in self.forbid_mouths
                                        and self.external.get(
                                            (c, side, "出" if outgoing else "进")
                                        )
                                    )
                                )
                                for c, side in ports
                            )
                            for outgoing, labels, ports in zip(
                                (True, False), (outs, ins), faces
                            )
                        ):
                            continue
                        v = m.new_bool_var("")
                        vs.append(v)
                        if not is_junction:
                            m.add_implication(v, powered(i, j, a, b))
                        for c in footprint:
                            self.cover[c].append(v)
                            if is_junction:
                                self.junction_at[c].append(v)
                        src = self.register(
                            faces[0],
                            True,
                            outs,
                            v,
                            self.direct_out,
                            is_transport=is_junction,
                        )
                        dst = self.register(
                            faces[1],
                            False,
                            ins,
                            v,
                            self.direct_in,
                            is_transport=is_junction,
                        )
                        if is_junction:
                            self.junction_checks.append(
                                (v, fields["kind"], (i, j), d)
                            )
                        self.places.append(
                            (
                                v,
                                dict(
                                    fields,
                                    name=f"{key}@{i},{j}",
                                    x=i,
                                    y=j,
                                    d=d,
                                ),
                                src,
                                dst,
                            )
                        )
            return vs

        for mode, payload in _flexible_role_groups(self.p):
            if mode == "fixed":
                key, count, ins, outs, fields = payload
                vs = build_role_poses(key, ins, outs, fields)
                m.add(sum(vs) == count)
            elif mode == "optional":
                build_role_poses(*payload)
            elif mode == "unit_options":
                count, alternatives = payload
                m.add(sum(v for r in alternatives for v in build_role_poses(*r)) == count)
            elif mode == "merge_options":
                _, choices = payload
                modes = [m.new_bool_var("") for _ in choices]
                m.add_exactly_one(modes)
                for use, roles_for_choice in zip(modes, choices):
                    for role in roles_for_choice:
                        m.add(sum(build_role_poses(*role)) == use)
                self.max_optional_junctions += max((len(row) - 1 for row in choices), default=0)
            else:
                base_r, multi_r, split_r, total_count, split_k = payload
                vs_base = build_role_poses(*base_r)
                vs_multi = build_role_poses(*multi_r)
                vs_split = build_role_poses(*split_r)
                m.add(sum(vs_base) + sum(vs_multi) == total_count)
                m.add(sum(vs_multi) + sum(vs_split) == split_k)
                self.max_optional_junctions += split_k

    def transport(self, order):
        m = self.m
        # Enforce unused 3rd port safety on 1x1 splitters / mergers.
        for v, jkind, c, d in self.junction_checks:
            if jkind == "分流器":
                multi_faces = [(e, True) for e in range(4) if e != (d + 2) % 4]
            else:
                multi_faces = [(e, False) for e in range(4) if e != d]
            for e, out in multi_faces:
                n, opp = step(c, e), (e + 2) % 4
                arc_var = (
                    self.arc.get((c, e)) if out else self.arc.get((n, opp))
                )
                if n not in self.track:
                    has_decl = bool(
                        self.external.get((c, e, "出" if out else "进"))
                    )
                    if not has_decl and (c, e) in self.forbid_mouths:
                        m.add(v == 0)
                else:
                    opp_mouths = self.phys_mouths[n, opp, not out]
                    if opp_mouths:
                        m.add(arc_var >= v + sum(opp_mouths) - 1)

        layers = {
            (c, k): m.new_int_var(0, len(self.tags), "")
            for c in self.grid
            for k in (0, 1)
        }
        rank = (
            {
                (c, k): m.new_int_var(0, 2 * len(self.grid), "")
                for c in self.grid
                for k in (0, 1)
            }
            if order
            else {}
        )
        for c in self.grid:
            belt, br, T = self.belt[c], self.bridge[c], self.track[c]
            junc_c = sum(self.junction_at[c]) if self.junction_at[c] else 0
            m.add(layers[c, 0] == layers[c, 1]).only_enforce_if(belt)
            if order:
                m.add(rank[c, 0] == rank[c, 1]).only_enforce_if(belt)
            incoming, outgoing = [], []
            for d in range(4):
                n, opp = step(c, d), (d + 2) % 4
                a = self.arc[c, d]
                outgoing.append(a)
                if n not in self.track:
                    m.add(a == sum(self.external[c, d, "出"]))
                    if self.direct_out and (c, d) not in self.forbid_mouths:
                        m.add(a <= T + sum(self.mouths[c, d, True]))
                    else:
                        m.add(a <= T + sum(self.junc_mouths[c, d, True]))
                    in_ext = sum(self.external[c, d, "进"])
                    if (n, opp) in self.arc:
                        rev = self.arc[n, opp]
                        m.add(rev == in_ext)
                        if self.direct_in and (c, d) not in self.forbid_mouths:
                            m.add(rev <= T + sum(self.mouths[c, d, False]))
                        else:
                            m.add(rev <= T + sum(self.junc_mouths[c, d, False]))
                        incoming.append(rev)
                    else:
                        incoming.append(in_ext)
                    # On a public interface a real bridge exposes both port directions.
                    if not self.allow_boundary_bridge and (
                        0 <= n[0] < self.root_w and 0 <= n[1] < self.root_h
                    ):
                        m.add(br == 0)
                    continue
                rev = self.arc[n, opp]
                incoming.append(rev)
                if d < 2:
                    m.add(a + rev <= 1)
                junc_n = sum(self.junction_at[n]) if self.junction_at[n] else 0
                m.add(a <= T + junc_c + self.track[n] + junc_n)
                for out, arc in ((True, a), (False, rev)):
                    mouths = self.mouths[c, d, out]
                    port = m.new_bool_var("")
                    m.add(port == sum(mouths))
                    m.add(arc <= T + port)
                    m.add(arc >= port + self.bridge[n] - 1)
                m.add(layers[c, d % 2] == layers[n, d % 2]).only_enforce_if(
                    [a, T, self.track[n]]
                )
                if order:
                    m.add(rank[c, d % 2] < rank[n, d % 2]).only_enforce_if(
                        [a, T, self.track[n]]
                    )
            m.add(sum(incoming) == 1).only_enforce_if(belt)
            m.add(sum(outgoing) == 1).only_enforce_if(belt)
            # Only two-axis crossings need a bridge. One straight axis is a belt.
            for k in (0, 1):
                m.add(incoming[k] + incoming[k + 2] == 1).only_enforce_if(br)
            for d in range(4):
                m.add(incoming[d] == outgoing[(d + 2) % 4]).only_enforce_if(br)
        self.layers = layers
        colors_by_arc = defaultdict(list)
        for (a, tag), z in self.color.items():
            c, d = a
            n = step(c, d)
            m.add(z <= self.arc[a])
            colors_by_arc[a].append(z)
            if c not in self.track:
                # Inbound arc from outside grid into c_dst = n
                m.add(layers[n, d % 2] == tag).only_enforce_if(
                    [z, self.track[n]]
                )
                m.add(layers[n, d % 2] != tag).only_enforce_if(
                    [z.Not(), self.track[n], self.arc[a]]
                )
                continue
            if n not in self.track:
                # Outbound arc from c in grid to outside n
                m.add(layers[c, d % 2] == tag).only_enforce_if(
                    [z, self.track[c]]
                )
                m.add(layers[c, d % 2] != tag).only_enforce_if(
                    [z.Not(), self.track[c], self.arc[a]]
                )
                continue
            for cell in (c, n):
                t = self.track[cell]
                m.add(layers[cell, d % 2] == tag).only_enforce_if([z, t])
                m.add(layers[cell, d % 2] != tag).only_enforce_if(
                    [z.Not(), t, self.arc[a]]
                )
        for a, zs in colors_by_arc.items():
            if len(zs) > 1:
                m.add(sum(zs) <= self.arc[a])
        for _, c, d, io, tag, v in self.pins:
            m.add(layers[c, d % 2] == tag).only_enforce_if([v, self.track[c]])
            pin_arc = (c, d) if io == "出" else (step(c, d), (d + 2) % 4)
            if pin_arc in self.arc:
                z_pin = self.is_color(pin_arc, tag)
                m.add(z_pin <= self.arc[pin_arc])
                m.add(z_pin >= v).only_enforce_if(self.track[c].Not())
                if len(colors_by_arc[pin_arc]) == 0 or z_pin not in colors_by_arc[pin_arc]:
                    all_zs = [*colors_by_arc[pin_arc], z_pin]
                    if len(all_zs) > 1:
                        m.add(sum(all_zs) <= self.arc[pin_arc])
