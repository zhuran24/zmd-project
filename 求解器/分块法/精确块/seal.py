"""在块外各边的可用条带中摆放试箱、接带和外桩。"""

from common import SIDES, D, step, edge, direction, FixtureFailure, InvalidCandidate, rect_cells
from fixture import fixture
from certify import certify


def compact_fixture(frame, side, pins, poles, direct_pins, root_size=(70, 70)):
    """Place boxes per lane in the full strip. A stem can turn along the edge."""
    root_w, root_h = root_size
    x, y, w, h = frame
    d = SIDES.index(side)
    depth = (y, root_w - x - w, root_h - y - h, x)[d]
    length = h if d % 2 else w

    def point(t, n):
        a, b = edge(frame, side, t)
        dx, dy = D[d]
        return a + n * dx, b + n * dy

    def choices(pin):
        t = pin["格"]
        # A straight box may abut an ordinary pin. A non-transport port needs a belt.
        for n in range(1, depth + 1):
            stem = [point(t, z) for z in range(n + 1)]
            if n + 2 <= depth and (n > 1 or pin["线"] not in direct_pins):
                for lo in range(max(0, t - 2), min(length - 3, t) + 1):
                    yield stem, lo, n, d
            # Turn at tier n. The box presents a side face to the last belt.
            for sign in (-1, 1):
                face = direction(point(t, n), point(t + sign, n))
                path = stem.copy()
                for end in range(t + sign, length if sign > 0 else -1, sign):
                    path.append(point(end, n))
                    lo = min(end, end + 2 * sign)
                    if not 0 <= lo <= length - 3:
                        break
                    for near in range(max(1, n - 2), min(depth - 2, n) + 1):
                        yield path, lo, near, face

    first_cells = {point(pin["格"], 1) for pin in pins}
    receivers = {point(pin["格"], 1) for pin in pins if pin["线"] in direct_pins}

    def pack(i, occupied, boxes):
        if i == len(pins):
            return [], {}
        pin = pins[i]
        for path, lo, near, face in choices(pin):
            box = {point(t, n) for t in range(lo, lo + 3) for n in range(near, near + 3)}
            forward = face if pin["向"] == "出" else (face + 2) % 4
            key = (lo, near, forward, pin["向"], pin["货"], pin["速"])
            wire = set(path[1:-1])
            if wire & (occupied | (first_cells - {path[1]})) or box & receivers:
                continue
            shared = key in boxes
            if not shared and box & occupied:
                continue
            rest = pack(i + 1, occupied | box | wire, boxes | {key})
            if rest is None:
                continue
            pieces, tails = rest
            if not shared:
                pieces.append({
                    "种类": ["协议储存箱", SIDES[forward]],
                    "位置": [min(a for a, b in box), min(b for a, b in box)],
                })
            for prev, pos, nxt in zip(path, path[1:], path[2:]):
                inc, out = direction(pos, prev), direction(pos, nxt)
                if pin["向"] == "进":
                    inc, out = out, inc
                pieces.append({"种类": ["传送带", SIDES[inc], SIDES[out]], "位置": list(pos)})
            tails[pin["线"]] = path
            return pieces, tails
        return None

    result = pack(0, poles, set())
    if result is None:
        raise FixtureFailure(f"{side}侧完整条带 {length}×{depth}，保留桩位及逐口接带后未封通")
    return result


def pole_fixture(poles, direct_pins):
    def seal(p, pins, seed):
        root_w, root_h = p.get("根框", [70, 70])
        pieces = [
            {"种类": ["供电桩"], "名": pole["name"], "位置": [pole["x"], pole["y"]]}
            for pole in poles
        ]
        tails = {}
        occupied = {
            (u["x"] + i, u["y"] + j) for u in poles for i in range(2) for j in range(2)
        }
        for side, (dx, dy) in zip(SIDES, D):
            group = [r for r in pins if r["边"] == side]
            if not group:
                continue
            # Shift the sealing face outward; preserve the original strip width.
            x, y, w, h = p["框"]
            d = SIDES.index(side)
            strip = h if dx else w
            beside = any(
                step(edge(p["框"], side, t), d) in occupied for t in range(strip)
            )
            offset = (
                2 if beside else int(any(pin["线"] in direct_pins for pin in group))
            )
            face_frame = [x, y, w, h]
            if strip < 3:
                axis = int(bool(dx))
                limit = (root_h if axis == 1 else root_w) - 3
                face_frame[axis] = max(0, min(face_frame[axis] - 1, limit))
                face_frame[axis + 2] = 3
                group = [dict(r, 格=r["位置"][axis] - face_frame[axis]) for r in group]
            frame = list(face_frame)
            frame[0] += offset * dx
            frame[1] += offset * dy
            try:
                caps, paths = fixture({**p, "框": frame}, group, seed)
                cap_cells = {
                    pt
                    for c in caps
                    for pt in rect_cells(
                        [*c["位置"], *( (3, 3) if c["种类"][0] == "协议储存箱" else (1, 1) )]
                    )
                }
                if cap_cells & occupied:
                    raise FixtureFailure("外桩与默认试箱碰撞")
            except FixtureFailure:
                caps, paths = compact_fixture(
                    face_frame, side, group, occupied, direct_pins, (root_w, root_h)
                )
                pieces.extend(caps)
                tails.update(paths)
                continue
            pieces.extend(caps)
            for pin in group:
                start = tuple(pin["位置"])
                forward = d if pin["向"] == "出" else (d + 2) % 4
                stem = [start]
                for _ in range(offset):
                    stem.append(step(stem[-1], d))
                    pieces.append(
                        {
                            "种类": [
                                "传送带",
                                SIDES[(forward + 2) % 4],
                                SIDES[forward],
                            ],
                            "位置": list(stem[-1]),
                        }
                    )
                tail = paths[pin["线"]]
                assert stem[-1] == tail[0]
                tails[pin["线"]] = stem[:-1] + tail
        return pieces, tails

    return seal


def certify_exact(
    p,
    bodies,
    nets,
    work,
    direct=False,
    outside=False,
    *,
    direct_mode=None,
    power_mode=None,
    allow_boundary_bridge=None,
):
    br = p.get("边界规则", {})
    pwr = p.get("供电", {})
    if direct_mode is None:
        direct_mode = br.get("direct_mode", "out_only" if direct else "none")
    direct_out = direct_mode in ("out_only", "both")
    direct_in = direct_mode == "both"
    if power_mode is None:
        power_mode = pwr.get("mode", "outside_strip" if outside else "self_contained")
    if allow_boundary_bridge is None:
        allow_boundary_bridge = bool(br.get("allow_boundary_bridge", False))

    options = {"allow_boundary_bridge": allow_boundary_bridge}
    direct_pins = set()
    for a, b, _, _, path in nets:
        if len(path) == 2:
            start, end = bodies[a], bodies[b]
            if not start.get("virtual") and end.get("virtual"):
                if not direct_out:
                    raise InvalidCandidate("零运输格出界线路未开启出向顶线")
                if start["kind"] not in ("分流器", "汇流器"):
                    direct_pins.add(end["pin"])
            elif start.get("virtual") and not end.get("virtual"):
                if not direct_in:
                    raise InvalidCandidate("零运输格进界线路未开启进向顶线")
                if end["kind"] not in ("分流器", "汇流器"):
                    direct_pins.add(start["pin"])
            elif start["kind"] in ("分流器", "汇流器") or end["kind"] in ("分流器", "汇流器"):
                continue
            else:
                raise InvalidCandidate("非法零运输格内部直连")

    frame_cells = rect_cells(p["框"])
    ext_poles = []
    new_bodies = []
    seen_ext_poles = set()
    for px, py in pwr.get("fixed_poles", []):
        pcells = rect_cells([px, py, 2, 2])
        if pcells <= frame_cells:
            new_bodies.append(
                dict(kind="供电桩", name=f"定桩{px},{py}", x=px, y=py, d=0, active=True)
            )
        else:
            ext_poles.append(dict(kind="供电桩", name=f"共桩{px},{py}", x=px, y=py, d=0))
            seen_ext_poles.add((px, py))

    for u in bodies:
        if u.get("active", True) and u["kind"] == "供电桩":
            pt = (u["x"], u["y"])
            pcells = rect_cells([pt[0], pt[1], 2, 2])
            if outside or not (pcells <= frame_cells):
                if outside:
                    x, y, w, h = p["框"]
                    i, j = pt
                    if not (
                        (i in (x - 2, x + w) and y <= j <= y + h - 2)
                        or (j in (y - 2, y + h) and x <= i <= x + w - 2)
                    ):
                        raise InvalidCandidate("框外供电桩未紧贴本框")
                if pt not in seen_ext_poles:
                    ext_poles.append(u)
                    seen_ext_poles.add(pt)
                new_bodies.append({**u, "active": False})
                continue
        new_bodies.append(u)

    narrow_face = any(p["框"][3 if r["边"] in "左右" else 2] < 3 for r in p["过界带"])
    if ext_poles or direct_pins or narrow_face:
        options["make_fixture"] = pole_fixture(ext_poles, direct_pins)
        options["allow_fixture_corners"] = narrow_face or bool(ext_poles)
    return certify(p, False, new_bodies, nets, work, 60, 17, **options)
