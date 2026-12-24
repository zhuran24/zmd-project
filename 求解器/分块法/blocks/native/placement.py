"""固定锚点牵引到目标区域，积分图贪心尝试初摆。剩余窗口交给几何装箱。"""

from time import monotonic
from typing import NamedTuple

import numpy as np

from ..contract import SIDES, STEP, Rect
from .packing import pack
from .state import Network


class _Targets(NamedTuple):
    center: np.ndarray
    delta: np.ndarray
    degree: np.ndarray


def _fixed_grid(frame, network):
    grid = np.zeros((frame.h, frame.w), np.int16)
    for body in network.bodies[: network.fixed]:
        # 虚拟边口代表框外邻接边，定格也不占框内地面。
        if body.kind != "边口":
            r = body.rect
            grid[r.y : r.bottom, r.x : r.right] = 1
    return grid


def _attract(network, size, rng):
    bodies, wires, fixed = network
    count = len(bodies)
    degree = np.zeros((count, 2), int)
    directed = np.zeros((count, count))
    for src, dst, _, _ in wires:
        degree[src, 0] += 1
        degree[dst, 1] += 1
        directed[src, dst] += 1
    points = np.array([[b.x, b.y] for b in bodies], float)
    edges = directed + directed.T
    weight = np.maximum(edges.sum(axis=1, keepdims=True), 1)
    points[fixed:] = rng.random((count - fixed, 2)) * size
    for _ in range(45):
        neighbors = edges @ points / weight
        points[fixed:] = 0.2 * points[fixed:] + 0.8 * neighbors[fixed:]
    ids = np.arange(fixed, count)
    target = points.copy()
    for d, length in enumerate(size):
        order = ids[np.argsort(points[ids, d] + rng.normal(0, 0.45, len(ids)))]
        target[order, d] = (np.arange(len(ids)) + 0.5) * length / len(ids)
    out = directed @ target / np.maximum(directed.sum(1, keepdims=True), 1)
    incoming = directed.T @ target / np.maximum(directed.sum(0)[:, None], 1)
    return _Targets(target, out - incoming, degree)


def _integral(grid):
    return np.pad(grid, ((1, 0), (1, 0))).cumsum(0).cumsum(1)


def _sums(prefix, w, h):
    return prefix[h:, w:] - prefix[:-h, w:] - prefix[h:, :-w] + prefix[:-h, :-w]


def _face_space(occupied, w, h, direction):
    """对每个候选左上角，计算机身进、出两面仍可接线的格数。"""
    if direction % 2:
        used = np.pad(_sums(occupied, 1, h), ((0, 0), (1, 1)), constant_values=h)
        lo, hi = h - used[:, : -w - 1], h - used[:, w + 1 :]
    else:
        used = np.pad(_sums(occupied, w, 1), ((1, 1), (0, 0)), constant_values=w)
        lo, hi = w - used[: -h - 1], w - used[h + 1 :]
    return (lo, hi) if direction in (1, 2) else (hi, lo)


def _best_pose(occupied, clear, size, prefer, delta, degree, trial, rng):
    height, width = occupied.shape
    occ, clr = _integral(occupied), _integral(clear)
    best = None
    for d, side in enumerate(SIDES):
        w, h = size[::-1] if d % 2 else size
        if width < w or height < h:
            continue
        free = _sums(occ, w, h) == 0
        if not np.any(free):
            continue
        ys, xs = np.ogrid[: height - h + 1, : width - w + 1]
        incoming, out = _face_space(occ, w, h, d)
        dx, dy = STEP[side]
        # 留面和通道是初摆偏好，密块也可从不理想的朝向起步。
        cost = (
            abs(xs + w * 0.5 - prefer[0])
            + abs(ys + h * 0.5 - prefer[1])
            + (8 if trial % 4 != 3 else 1)
            * (np.maximum(0, degree[0] - out) + np.maximum(0, degree[1] - incoming))
            + (4 if trial % 3 == 0 else 0.9) * _sums(clr, w, h)
            - 0.2 * (delta[0] * dx + delta[1] * dy)
            + rng.random(free.shape) * 2
        )
        costs = np.where(free, cost, 1e9)
        y, x = np.unravel_index(costs.argmin(), costs.shape)
        if best is None or costs[y, x] < best[0]:
            best = costs[y, x], int(x), int(y), d
    return best


def _place(body, pose, occupied, clear):
    _, body.x, body.y, body.d = pose
    rect = body.rect
    occupied[rect.y : rect.bottom, rect.x : rect.right] = 1
    if body.d % 2:
        for x in (rect.x - 1, rect.right):
            if 0 <= x < occupied.shape[1]:
                clear[rect.y : rect.bottom, x] += 1
    else:
        for y in (rect.y - 1, rect.bottom):
            if 0 <= y < occupied.shape[0]:
                clear[y, rect.x : rect.right] += 1


def _greedy(network, fixed_grid, target, rng, until):
    bodies, _, fixed = network
    height, width = fixed_grid.shape
    sizes = np.array([body.size for body in bodies])
    for trial in range(32):
        if monotonic() >= until:
            return False
        occupied = fixed_grid.copy()
        clear = np.zeros_like(occupied)
        jitter = rng.random((len(bodies), 2)) - 0.5
        noise = 0.14 + (trial % 5) * 0.08
        prefer = target.center + jitter * [width * noise, height * noise]
        ids = range(fixed, len(bodies))
        order = sorted(ids, key=lambda i: -np.prod(sizes[i]) * rng.uniform(0.7, 1.3))
        for i in order:
            if monotonic() >= until:
                return False
            pose = _best_pose(
                occupied, clear, sizes[i], prefer[i], target.delta[i], target.degree[i], trial, rng
            )
            if pose is None:
                break
            _place(bodies[i], pose, occupied, clear)
        else:
            return True
    return False


def positions(frame: Rect, network: Network, seed: int, packtime: float):
    deadline = monotonic() + packtime
    if network.fixed == len(network.bodies):
        return "全固定"
    rng = np.random.default_rng(seed)
    grid = _fixed_grid(frame, network)
    target = _attract(network, (frame.w, frame.h), rng)
    if _greedy(network, grid, target, rng, deadline - packtime / 2):
        return "几何初排"
    pack(grid, network, target.center, target.delta, seed, deadline)
    return "CP机身初排"
