"""匿名放宽的建设性见证。失败时交给完整放宽 CP，绝不据此否证。"""

from random import Random
from macro_common import SIDES, SIZES3, edge, rect_cells, step


def pack(c, seed):
    w, h = c["size"]
    frame = (0, 0, w, h)
    occupied = set()
    landings = set()
    for side, t in c["walls"]:
        x, y = edge(frame, side, t)
        occupied.update(rect_cells((x, y, 1, 3) if side == "左" else (x, y, 3, 1)))
        landings.add(step(edge(frame, side, t + 1), (SIDES.index(side) + 2) % 4))
    core = c["core"]
    if core:
        rect = (*core[:2], 9, 9)
        occupied.update(rect_cells(rect))
        if core[2]:
            for out, n in ((True, core[3]), (False, core[4])):
                opts = [
                    step(edge(rect, s, t), SIDES.index(s))
                    for s in SIDES
                    if (s in core[2]) == out
                    for t in ((1, 4, 7) if out else range(1, 8))
                ]
                opts = [
                    pt for pt in opts if pt in rect_cells(frame) and pt not in occupied
                ]
                if len(opts) < n:
                    return None
                landings.update(opts[:n])
    if c["reserve"]:
        occupied.update(rect_cells((*c["reserve"], 6, 6)))
    cells = rect_cells(frame)
    fixed_area = 3 * len(c["walls"]) + 81 * bool(core) + 36 * bool(c["reserve"])
    if (
        len(occupied) != fixed_area
        or not occupied <= cells
        or landings & occupied
        or not landings <= cells
    ):
        return None
    fixed = occupied.copy()
    rng = Random(seed)
    slots = {}
    for side, io, ts, j, n in c["segments"]:
        group = tuple(edge(frame, side, t) for t in ts)
        if io == "进":
            opts = sorted(set(group) - occupied)
            rng.shuffle(opts)
            if len(opts) < n:
                return None
            landings.update(opts[:n])
        slots[group] = slots.get(group, 0) + n
    shapes = [(a, b) for (a, b), n in zip(SIZES3, c["shape"]) for _ in range(n)] + [
        (3, 3)
    ] * c["boxes"]
    rng.shuffle(shapes)
    if seed % 2:
        shapes.sort(key=lambda ab: -ab[0] * ab[1])
    rects = []
    sites = [(x, y) for y in range(h) for x in range(w)]
    if seed % 4 in (1, 2):
        sites.sort()
    if seed % 4 >= 2:
        sites.reverse()
    forbidden = occupied | landings
    seeds = []
    # Test legal pole sites near regularly spaced coverage centres before dense packing.
    # This is only a witness generator. No such grid appears in the proof model.
    from math import ceil

    nx, ny = ceil(w / 15), ceil(h / 15)
    for ix in range(nx):
        for iy in range(ny):
            cx = (ix + 0.5) * w / nx - 1
            cy = (iy + 0.5) * h / ny - 1
            opts = sorted(
                ((x, y) for x, y in sites if x + 2 <= w and y + 2 <= h),
                key=lambda xy: abs(xy[0] - cx) + abs(xy[1] - cy),
            )
            for x, y in opts:
                body = rect_cells((x, y, 2, 2))
                if not body & forbidden:
                    seeds.append((x, y))
                    forbidden.update(body)
                    occupied.update(body)
                    break
    for a, b in shapes:
        found = False
        for x, y in sites:
            if (x, y) in forbidden:
                continue
            for A, B in ((a, b), (b, a)):
                if x + A > w or y + B > h:
                    continue
                body = rect_cells((x, y, A, B))
                if not body & forbidden:
                    # Keep two opposite contact cells open, one for supply and one for demand.
                    # Anonymous square roles may turn; relaxing the facing of 6x4 is safe too.
                    land = None
                    for direction in range(4):
                        ends = []
                        for d in (direction, (direction + 2) % 4):
                            opts = [
                                step(edge((x, y, A, B), SIDES[d], t), d)
                                for t in range(B if d % 2 else A)
                            ]
                            choices = [
                                p for p in opts if p in cells and p not in occupied
                            ]
                            if not choices:
                                break
                            ends.append(choices[len(choices) // 2])
                        if len(ends) == 2:
                            land = ends
                            break
                    if land is None:
                        continue
                    forbidden.update(land)
                    occupied.update(body)
                    forbidden.update(body)
                    rects.append((x, y, A, B))
                    found = True
                    break
            if found:
                break
        if not found:
            return None
    poles = []
    need = set(rects)
    for x, y in seeds:
        body = rect_cells((x, y, 2, 2))
        occupied -= body
        covered = {
            r
            for r in need
            if r[0] - 6 <= x <= r[0] + r[2] + 4 and r[1] - 6 <= y <= r[1] + r[3] + 4
        }
        if covered:
            poles.append((x, y))
            fixed.update(body)
            need -= covered
    while need:
        best = set()
        for x, y in sites:
            if x + 2 > w or y + 2 > h or rect_cells((x, y, 2, 2)) & forbidden:
                continue
            covered = {
                r
                for r in need
                if r[0] - 6 <= x <= r[0] + r[2] + 4 and r[1] - 6 <= y <= r[1] + r[3] + 4
            }
            if len(covered) > len(best):
                best = covered
                pole = (x, y)
        if not best:
            return None
        need -= best
        poles.append(pole)
        body = rect_cells((*pole, 2, 2))
        fixed.update(body)
        forbidden.update(body)
    if any(len(set(group) - fixed) < n for group, n in slots.items()):
        return None
    total = sum(r[-1] for r in c["segments"] if r[1] == "进")
    if w * h - len(occupied) - 4 * len(poles) < max(
        (total + 1) // 2, (len(shapes) + 1) // 2
    ):
        return None
    return dict(rects=rects, poles=poles)
