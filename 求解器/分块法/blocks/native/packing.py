"""初摆的几何后备方案。仅排无重叠机身，同尺寸的配方再按牵引目标指派。"""

from time import monotonic

import numpy as np

from ..contract import Rect
from .min_assignment import min_cost_bipartite_assign
from .state import SearchMiss


def _remaining(deadline):
    left = deadline - monotonic()
    if left <= 0:
        raise SearchMiss("初摆时间用尽")
    return left


def _obstacles(occupied):
    """核心和核口可以重叠。先求占地并集，再纵向合并连续相同的行段。"""
    starts = {}
    for y, row in enumerate(occupied):
        edges = np.flatnonzero(np.diff(row, prepend=0, append=0))
        current = set(zip(edges[::2], edges[1::2]))
        for span, start in list(starts.items()):
            if span not in current:
                a, b = span
                yield Rect(a, start, b - a, y - start)
                del starts[span]
        for span in current:
            starts.setdefault(span, y)
    for (a, b), start in starts.items():
        yield Rect(a, start, b - a, len(occupied) - start)


def _intervals(model, occupied, bodies, ids):
    height, width = occupied.shape
    xs, ys = [], []
    choices = []
    for a, b, w, h in _obstacles(occupied):
        xs.append(model.new_fixed_size_interval_var(int(a), int(w), ""))
        ys.append(model.new_fixed_size_interval_var(int(b), int(h), ""))
    prior = {}
    for i in ids:
        w, h = bodies[i].size
        rot = model.new_bool_var("") if w != h else 0
        x = model.new_int_var(0, width - min(w, h), "")
        y = model.new_int_var(0, height - min(w, h), "")
        right = model.new_int_var(0, width, "")
        bottom = model.new_int_var(0, height, "")
        xs.append(model.new_interval_var(x, w + (h - w) * rot, right, ""))
        ys.append(model.new_interval_var(y, h + (w - h) * rot, bottom, ""))
        if (w, h) in prior:
            model.add(x + width * y > prior[w, h])
        prior[w, h] = x + width * y
        choices.append((i, x, y, rot))
    model.add_no_overlap_2d(xs, ys)
    return choices


def _assign(bodies, ids, slots, shape, target, delta):
    loc = np.array(slots)
    centers = loc[:, :2] + np.where(loc[:, 2:3], shape[::-1], shape) / 2
    costs = np.abs(target[ids, None, :] - centers).sum(2)
    assignment = min_cost_bipartite_assign(costs.tolist())
    if assignment is None:
        raise SearchMiss("同尺寸机身位置指派失败")
    for i, j in zip(ids, assignment):
        x, y, rotation = slots[j]
        if shape[0] == shape[1]:
            rotation = int(abs(delta[i, 0]) > abs(delta[i, 1]))
        if (rotation and delta[i, 0] < 0) or (not rotation and delta[i, 1] > 0):
            rotation += 2
        bodies[i].x, bodies[i].y, bodies[i].d = x, y, rotation


def pack(occupied, network, target, delta, seed, deadline):
    _remaining(deadline)
    # 仅贪心未完成时导入，避免在普通 worker 中加载 CP-SAT。
    from ortools.sat.python import cp_model as cp

    bodies = network.bodies
    ids = range(network.fixed, len(bodies))
    model = cp.CpModel()
    choices = _intervals(model, occupied, bodies, ids)
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = seed
    solver.parameters.max_time_in_seconds = _remaining(deadline)
    status = solver.solve(model)
    if status not in (cp.FEASIBLE, cp.OPTIMAL):
        raise SearchMiss(
            "固定件与机身初排",
            dict(status=solver.status_name(status), seconds=round(solver.wall_time, 3)),
        )
    slots = {}
    for i, x, y, rot in choices:
        pose = solver.value(x), solver.value(y), 0 if isinstance(rot, int) else solver.value(rot)
        slots.setdefault(bodies[i].size, []).append(pose)
    for shape, group in slots.items():
        _remaining(deadline)
        matches = [i for i in ids if bodies[i].size == shape]
        _assign(bodies, matches, group, shape, target, delta)
