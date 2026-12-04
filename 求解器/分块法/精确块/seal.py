"""在块外各边的可用条带中摆放试箱、接带和外桩。"""

from common import SIDES, D, step, edge, direction, FixtureFailure, InvalidCandidate
from fixture import fixture
from certify import certify


def compact_fixture(frame, side, pins, poles, direct_pins):
    """Place boxes per lane in the full strip. A stem can turn along the edge."""
    x, y, w, h = frame
    d = SIDES.index(side)
    depth = (y, 70 - x - w, 70 - y - h, x)[d]
    length = h if d % 2 else w

    def point(t, n):
        a, b = edge(frame, side, t)
        dx, dy = D[d]
        return a + n * dx, b + n * dy

    def choices(pin):
        t = pin["格"]
        # A straight box may abut an ordinary pin. A machine needs a belt.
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
                face_frame[axis] = max(0, min(face_frame[axis] - 1, 67))
                face_frame[axis + 2] = 3
                group = [dict(r, 格=r["位置"][axis] - face_frame[axis]) for r in group]
            frame = list(face_frame)
            frame[0] += offset * dx
            frame[1] += offset * dy
            try:
                caps, paths = fixture({**p, "框": frame}, group, seed)
            except FixtureFailure:
                caps, paths = compact_fixture(face_frame, side, group, occupied, direct_pins)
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


def certify_exact(p, bodies, nets, work, direct=False, outside=False):
    options = {}
    direct_pins = set()
    for a, b, _, _, path in nets:
        if len(path) == 2:
            start, end = bodies[a], bodies[b]
            if not (direct and start.get("spec") and end.get("virtual")):
                raise InvalidCandidate("零运输格线路必须从允许顶线的制造机出口出界")
            direct_pins.add(end["pin"])
    narrow_face = any(p["框"][3 if r["边"] in "左右" else 2] < 3 for r in p["过界带"])
    if outside or direct or narrow_face:
        poles = [u for u in bodies if outside and u["kind"] == "供电桩"]
        if outside:
            x, y, w, h = p["框"]
            for u in poles:
                i, j = u["x"], u["y"]
                if not (
                    (i in (x - 2, x + w) and y <= j <= y + h - 2)
                    or (j in (y - 2, y + h) and x <= i <= x + w - 2)
                ):
                    raise InvalidCandidate("框外供电桩未紧贴本框")
            # Keep endpoint indices stable when moving poles into the fixture.
            bodies = [
                {**u, "active": False} if u["kind"] == "供电桩" else u for u in bodies
            ]
        options["make_fixture"] = pole_fixture(poles, direct_pins)
        options["allow_fixture_corners"] = narrow_face
    return certify(p, False, bodies, nets, work, 60, 17, **options)
