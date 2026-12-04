"""零步试箱可以用不同口接不同货。复用原验收器逐段检查真实接通。"""

import argparse
from itertools import product
from pathlib import Path
from contracts import read, output, external_work, SIDES, edge, slot_at
from common import D
from certify import certify
from fixture import trunk_stands
from seal import pole_fixture


def joint_anchors(frame, side, pins):
    """为同一面上的供货与收货试箱一起选锚点，避免先选的一只堵死另一只。"""
    x, y, w, h = frame
    direction = SIDES.index(side)
    dx, dy = D[direction]
    length = h if dx else w
    depth = (y, 70 - x - w, 70 - y - h, x)[direction]
    groups = {}
    for r in pins:
        groups.setdefault((r["向"], r["货"]), []).append(r["格"])
    branches = len(pins) - len(groups)
    pitch = 2 if depth >= 4 + 2 * branches else 1
    if length < 3 * len(groups) or depth < 4 + pitch * branches:
        return None

    def point(t, n):
        a, b = edge(frame, side, t)
        return a + dx * n, b + dy * n

    options = []
    for ts in groups.values():
        pairs = [
            (lo, t) for t in ts for lo in range(max(0, t - 2), min(t, length - 3) + 1)
        ]
        options.append(
            sorted(
                pairs,
                key=lambda p: (sum(abs(k - p[1]) for k in ts), abs(p[1] - p[0] - 1)),
            )
        )
    for pairs in product(*options):
        if len(pairs) == 2 and abs(pairs[0][0] - pairs[1][0]) < 3:
            continue
        result = trunk_stands(
            side,
            length,
            depth,
            pins,
            point,
            anchors=dict(zip(groups, pairs)),
            pitch=pitch,
        )
        if result:
            return result
    return None


def mixed_fixture(p, pins, direct):
    seal = pole_fixture([], direct)
    # Only the disposable fixture planner sees this projection. The block, the
    # circuit and the returned interface records retain their original labels.
    physical = [dict(r, 货="零步试箱", 速=20) for r in pins]
    parts = []
    tails = {}
    for side in SIDES:
        group = [r for r in physical if r["边"] == side]
        if group:
            frame = list(p["框"])
            axis = int(side in "左右")
            minimum = 3 * len({r["向"] for r in group})
            if frame[axis + 2] < minimum:
                # Widen the disposable exterior face tangentially. Its normal
                # coordinate and all actual contacts remain fixed in the base.
                length = min(70, minimum + 4)
                frame[axis] = max(
                    0, min(frame[axis] - (length - frame[axis + 2]) // 2, 70 - length)
                )
                frame[axis + 2] = length
                group = [dict(r, 格=slot_at(frame, side, r["位置"])) for r in group]
            pieces, paths = joint_anchors(frame, side, group) or seal(
                dict(p, 框=frame), group, 17
            )
            parts.extend(pieces)
            tails.update(paths)
    return parts, tails


def retry(work):
    p = read(work / "题目.json")
    candidate = read(work / "candidate.json")
    bodies = candidate["bodies"]
    nets = []
    direct = set()
    for a, b, item, q, path in candidate["nets"]:
        if len(path) == 2:
            if not bodies[a].get("spec") or not bodies[b].get("virtual"):
                raise ValueError("直接跨口的两端不符")
            direct.add(bodies[b]["pin"])
        nets.append((a, b, item, q, [tuple(pt) for pt in path]))
    dest = work / "补验"
    dest.mkdir(exist_ok=True)
    r = certify(
        p,
        False,
        bodies,
        nets,
        dest,
        60,
        17,
        make_fixture=lambda p, pins, seed: mixed_fixture(p, pins, direct),
        allow_fixture_corners=True,
    )
    output(
        dest / "exact.json",
        dict(r, 状态="摆出", CP="FEASIBLE", 验收方式="逐格零步复验，多种货共用试箱"),
    )
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    retry(external_work(parser.parse_args().work))
