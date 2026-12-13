"""无桩装箱与匿名端口。所有坐标以合同左上角为原点。"""

from collections import Counter, defaultdict
from time import monotonic
from common_u import cp, solve, SHAPE, SPECS, SIZES3, SIDES, geometry
from contracts import loads as recipe_ports, shape_counts

ROLE = {
    k: (SHAPE[k], len(recipe_ports(s["进货"])), len(recipe_ports(s["出货"])))
    for k, s in SPECS.items()
}
CLASSES = sorted(set(ROLE.values()))


def roles(q):
    groups = Counter()
    for k, n in q["规格"].items():
        groups[ROLE[k]] += n
    return [groups[t] for t in CLASSES]


def loads(q):
    c = Counter((p["边"], p["向"]) for p in q["过界带"])
    return [c[s, io] for s in SIDES for io in ("进", "出")]


def half(q):
    return any(n and "半圈种植" in k for k, n in q["规格"].items())


def obstacles(q):
    x, y = q["框"][:2]
    return [[a - x, b - y, w, h] for _, (a, b, w, h) in geometry(q)]


def fixed_intervals(m, fixed):
    return [
        [m.new_fixed_size_interval_var(r[k], r[k + 2], "") for r in fixed]
        for k in (0, 1)
    ]


def wall_landings(m, xs, ys, w, h, wall_ports):
    var = lambda lo, hi: m.new_int_var(lo, hi, "")
    for side, t, _, depth in wall_ports:
        slot = var(0, 2)
        px, py = (1, t + slot) if side == "左" else (t + slot, depth - 1)
        for coord, limit in ((px, w), (py, h)):
            m.add(coord >= 0)
            m.add(coord < limit)
        gx = m.new_fixed_size_interval_var(px, 1, "")
        gy = m.new_fixed_size_interval_var(py, 1, "")
        m.add_no_overlap_2d([*xs, gx], [*ys, gy])


def free_pack(w, h, shapes, fixed=(), seconds=0.08, require_pole=False, wall_ports=()):
    end = monotonic() + seconds
    m = cp.CpModel()
    xs, ys = fixed_intervals(m, fixed)
    for (a, b), n in zip((*SIZES3, (2, 2)), (*shapes, int(require_pole)), strict=True):
        previous = None
        for _ in range(n):
            rot = m.new_bool_var("") if a != b else 0
            x, y = m.new_int_var(0, w, ""), m.new_int_var(0, h, "")
            u, v = m.new_int_var(0, w, ""), m.new_int_var(0, h, "")
            xs.append(m.new_interval_var(x, a + (b - a) * rot, u, ""))
            ys.append(m.new_interval_var(y, b + (a - b) * rot, v, ""))
            key = x * (h + 1) + y
            if previous is not None:
                m.add(key > previous)
            previous = key
    m.add_no_overlap_2d(xs, ys)
    wall_landings(m, xs, ys, w, h, wall_ports)
    return solve(m, end, first=True)[1]


def free_edge_proof(
    w, h, counts, wanted, fixed=(), double=False, seconds=0.20, certificate=False, wall_ports=()
):
    """身体和落脚格用坐标区间。直接贴边的出带可用机身边口。"""
    if certificate:
        from pretable import minimum_edges

        minima = ((0, 1, 1), (1, 1, 1), (2, 2, 1))
        assert double and not fixed and not any(wanted)
        assert all(not n or r in minima for r, n in zip(CLASSES, counts, strict=True))
        return minimum_edges(w, h, [counts[CLASSES.index(r)] for r in minima])
    end = monotonic() + seconds
    m = cp.CpModel()
    var = lambda lo, hi: m.new_int_var(lo, hi, "")
    xs, ys = fixed_intervals(m, fixed)
    groups = defaultdict(lambda: ([], []))
    cover = [[], [], [], []]
    direct = [[], [], [], []]
    for x, y, a, b in fixed:
        for d, (on, n) in enumerate(
            ((y == 0, a), (x + a == w, b), (y + b == h, a), (x == 0, b))
        ):
            if on:
                cover[d].append(n)
    for (t, ni, no), count in zip(CLASSES, counts, strict=True):
        a, b = SIZES3[t]
        previous = None
        for _ in range(count):
            face = [m.new_bool_var("") for d in range(4)]
            m.add_exactly_one(face)
            rot = m.new_bool_var("")
            m.add(rot == face[1] + face[3])
            x, y, u, v = var(0, w), var(0, h), var(0, w), var(0, h)
            xs.append(m.new_interval_var(x, a + (b - a) * rot, u, ""))
            ys.append(m.new_interval_var(y, b + (a - b) * rot, v, ""))
            key = x * (h + 1) + y
            if previous is not None:
                m.add(key > previous)
            previous = key
            for d, (edgepos, limit) in enumerate(((y, 0), (u, w), (v, h), (x, 0))):
                if not sum(wanted[2 * d : 2 * d + 2]):
                    continue
                on = m.new_bool_var("")
                m.add(edgepos == limit).only_enforce_if(on)
                m.add(edgepos != limit).only_enforce_if(~on)
                length = var(0, max(a, b))
                m.add(length == (u - x if d % 2 == 0 else v - y)).only_enforce_if(on)
                m.add(length == 0).only_enforce_if(~on)
                cover[d].append(length)
                out = m.new_bool_var("")
                m.add_min_equality(out, [on, face[d]])
                direct[d].append((max(2, no) if double and t == 1 else no) * out)
            for incoming, n in ((True, ni), (False, no)):
                last = None
                for _ in range(n):
                    # The tangential face always has length a for the real 4 rotations.
                    slot = var(0, a - 1)
                    if last is not None:
                        m.add(slot > last)
                    last = slot
                    px, py = var(0 if incoming else -1, w - 1 if incoming else w), var(
                        0 if incoming else -1, h - 1 if incoming else h
                    )
                    lane = m.new_bool_var("") if incoming and double else None
                    for d, (X, Y) in enumerate(
                        (
                            (x + slot, y - 1),
                            (u, y + slot),
                            (x + slot, v),
                            (x - 1, y + slot),
                        )
                    ):
                        f = face[(d + 2) % 4 if incoming else d]
                        m.add(px == X).only_enforce_if(f)
                        m.add(py == Y).only_enforce_if(f)
                    # Same-axis distinct landing cells, with two possible lanes for a splitter.
                    for axis in (0, 1):
                        for j in range(2 if lane is not None else 1):
                            active = m.new_bool_var("")
                            axis_on = face[axis] + face[axis + 2]
                            if lane is None:
                                m.add(active == axis_on)
                            else:
                                m.add_min_equality(
                                    active, [axis_on, lane if j else 1 - lane]
                                )
                            gx, gy = groups[incoming, axis, j]
                            gx.append(
                                m.new_optional_fixed_size_interval_var(
                                    px, 1, active, ""
                                )
                            )
                            gy.append(
                                m.new_optional_fixed_size_interval_var(
                                    py, 1, active, ""
                                )
                            )
    m.add_no_overlap_2d(xs, ys)
    # Each source needs one interior landing. It can also be a machine's
    # landing or a crossing, so it only conflicts with solid footprints.
    wall_landings(m, xs, ys, w, h, wall_ports)
    for gx, gy in groups.values():
        m.add_no_overlap_2d(xs + gx, ys + gy)
    for d in range(4):
        length = h if d % 2 else w
        m.add(wanted[2 * d] <= length - sum(cover[d]))
        m.add(sum(wanted[2 * d : 2 * d + 2]) <= length - sum(cover[d]) + sum(direct[d]))
    return solve(m, end, first=True)[1]


def fixture(q):
    """Keep the local physical signature, including bottom-wall depth for embedding."""
    from common_u import walls

    x, y, w, h = q["框"]
    core = q.get("核心")
    return dict(
        walls=sorted([s, t, ore, h - 1 if s == "下" else 0] for s, t, ore in walls(q)),
        core=(
            dict(core, 位置=[core["位置"][0] - x, core["位置"][1] - y])
            if core
            else None
        ),
        reserve=[q["空地"][0] - x, q["空地"][1] - y] if "空地" in q else None,
    )


def empty(f):
    return not any(f.values())


def quick(q, level, ablate=True, deadline=None):
    w, h = q["框"][2:]
    f = fixture(q)
    fixed = obstacles(q)
    shape = shape_counts(q)
    role = roles(q)
    edge = loads(q)
    if level == 2 and ("核心" in q or q.get("成品箱")):
        return "SKIPPED", None

    def test(W, H, counts, sec):
        if deadline is not None:
            sec = min(sec, deadline - monotonic())
            if sec <= 0:
                return "UNKNOWN"
        if level == 1:
            return free_pack(W, H, shape, fixed, sec, wall_ports=f["walls"])
        return free_edge_proof(W, H, role, counts, fixed, half(q), sec, wall_ports=f["walls"])

    st = test(w, h, edge, 0.08 if level == 1 else 0.20)
    if st != "INFEASIBLE" or not ablate:
        return st, None
    evidence = [dict(size=[w, h], loads=edge, status=st)]
    rule = dict(level=level, w=w, h=h, fixture=f)
    if level == 1:
        rule["shapes"] = shape
    else:
        rule.update(roles=role, double=half(q), loads=edge)
        zero = [0] * 8
        st0 = test(w, h, zero, 0.12)
        evidence.append(dict(size=[w, h], loads=zero, status=st0))
        if st0 == "INFEASIBLE":
            edge = zero
            rule["loads"] = edge
    # Both observations cannot be combined into an unconditional inventory ban.
    results = []
    for W, H in ((70, h), (w, 70)):
        check = test(W, H, edge, 0.05 if level == 1 else 0.10)
        evidence.append(dict(size=[W, H], loads=edge, status=check))
        results.append(check)
    if results[0] == "INFEASIBLE":
        rule["w"] = None
    elif results[1] == "INFEASIBLE":
        rule["h"] = None
    return st, (rule, evidence)
