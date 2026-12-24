"""Cold placement, with legal body packing as fallback on congested plots."""

from time import monotonic

import numpy as np
from common import SIZES, cells, SearchMiss
from min_assignment import min_cost_bipartite_assign


def positions(s, units, nets, fixed, seed, packtime):
    deadline = monotonic() + packtime
    # 初摆时间内既要有贪心尝试，也要能切到纯几何装箱。
    greedy_until = deadline - packtime / 2

    def remaining():
        left = deadline - monotonic()
        if left <= 0:
            raise SearchMiss("初摆时间用尽")
        return left

    x, y, X, Y = s["plot"]
    W, H = X - x + 1, Y - y + 1
    if fixed == len(units):
        return "全固定"
    rng = np.random.default_rng(seed)
    N = len(units)
    fixedgrid = np.zeros((H, W), np.int16)
    for b in units[:fixed]:
        # 边口代表框外的邻接边。即使只能选一格，也不占用框内落点。
        if b.get("virtual"):
            continue
        for i, j in cells(b):
            fixedgrid[j, i] = 1
    degree = np.zeros((N, 2), int)
    A = np.zeros((N, N))
    for i, j, item, q in nets:
        degree[i, 0] += 1
        degree[j, 1] += 1
        A[i, j] += 1
    initial = np.array([[b["x"], b["y"]] for b in units], float)
    edges = A + A.T
    initial[fixed:] = rng.random((N - fixed, 2)) * [W, H]
    for _ in range(45):
        loc = edges @ initial / np.maximum(edges.sum(axis=1, keepdims=True), 1)
        initial[fixed:] = 0.2 * initial[fixed:] + 0.8 * loc[fixed:]
    inds = np.arange(fixed, N)
    target = initial.copy()
    for d, length in enumerate((W, H)):
        ids = inds[np.argsort(initial[inds, d] + rng.normal(0, 0.45, len(inds)))]
        target[ids, d] = (np.arange(len(ids)) + 0.5) * length / len(ids)
    delta = A @ target / np.maximum(A.sum(1, keepdims=True), 1) - A.T @ target / np.maximum(
        A.sum(0)[:, None], 1
    )
    dims = np.array([b.get("dimensions") or SIZES[b["kind"]] for b in units])

    def integral(grid):
        return np.pad(grid, ((1, 0), (1, 0))).cumsum(0).cumsum(1)

    def sums(prefix, w, h):
        return prefix[h:, w:] - prefix[:-h, w:] - prefix[h:, :-w] + prefix[:-h, :-w]

    for trial in range(32):
        if monotonic() >= greedy_until:
            break
        occupied = fixedgrid.copy()
        clear = np.zeros_like(occupied)
        jitter = rng.random((N, 2)) - 0.5
        noise = 0.14 + (trial % 5) * 0.08
        prefer = target + jitter * [W * noise, H * noise]
        order = sorted(inds, key=lambda i: -np.prod(dims[i]) * rng.uniform(0.7, 1.3))
        for i in order:
            if monotonic() >= greedy_until:
                break
            bw, bh = dims[i]
            best = None
            occ = integral(occupied)
            clr = integral(clear)
            for d, (dx, dy) in enumerate([(0, -1), (1, 0), (0, 1), (-1, 0)]):
                w, h = (bh, bw) if d % 2 else (bw, bh)
                if W < w or H < h:
                    continue
                ok = sums(occ, w, h) == 0
                if not np.any(ok):
                    continue
                Yg, Xg = np.ogrid[: H - h + 1, : W - w + 1]
                face = sums(occ, 1, h) if d % 2 else sums(occ, w, 1)
                if d % 2:
                    f = np.pad(face, ((0, 0), (1, 1)), constant_values=h)
                    lo = h - f[:, : W - w + 1]
                    hi = h - f[:, w + 1 :]
                else:
                    f = np.pad(face, ((1, 1), (0, 0)), constant_values=w)
                    lo = w - f[: H - h + 1]
                    hi = w - f[h + 1 :]
                inp, out = (lo, hi) if d in (1, 2) else (hi, lo)
                # Preserve accessible faces without rejecting a dense body seed.
                cost = (
                    abs(Xg + w * 0.5 - prefer[i, 0])
                    + abs(Yg + h * 0.5 - prefer[i, 1])
                    + (8 if trial % 4 != 3 else 1)
                    * (np.maximum(0, degree[i, 0] - out) + np.maximum(0, degree[i, 1] - inp))
                    + (4 if trial % 3 == 0 else 0.9) * sums(clr, w, h)
                    - 0.2 * (delta[i, 0] * dx + delta[i, 1] * dy)
                    + rng.random(ok.shape) * 2
                )
                costs = np.where(ok, cost, 1e9)
                pos = int(costs.argmin())
                j, k = np.unravel_index(pos, costs.shape)
                score = costs[j, k]
                if best is None or score < best[0]:
                    best = (score, k, j, d, w, h)
            if best is None:
                break
            _, a, b, d, w, h = best
            a = int(a)
            b = int(b)
            units[i].update(x=a, y=b, d=d)
            occupied[b : b + h, a : a + w] = 1
            if d % 2:
                if a:
                    clear[b : b + h, a - 1] += 1
                if a + w < W:
                    clear[b : b + h, a + w] += 1
            else:
                if b:
                    clear[b - 1, a : a + w] += 1
                if b + h < H:
                    clear[b + h, a : a + w] += 1
        else:
            return "几何初排"
    remaining()
    from ortools.sat.python import cp_model as cp
    from common import rectangles

    m = cp.CpModel()
    sx = []
    sy = []
    choices = []
    for a, b, w, h in rectangles({(i, j) for j, i in zip(*np.nonzero(fixedgrid))}):
        sx.append(m.new_fixed_size_interval_var(int(a), int(w), ""))
        sy.append(m.new_fixed_size_interval_var(int(b), int(h), ""))
    prior = {}
    for i in inds:
        w, h = map(int, dims[i])
        rot = m.new_bool_var("") if w != h else 0
        a = m.new_int_var(0, W - min(w, h), "")
        b = m.new_int_var(0, H - min(w, h), "")
        e = m.new_int_var(0, W, "")
        f = m.new_int_var(0, H, "")
        sx.append(m.new_interval_var(a, w + (h - w) * rot, e, ""))
        sy.append(m.new_interval_var(b, h + (w - h) * rot, f, ""))
        # interchangeable bodies get a canonical order; assign recipes later by position.
        if (w, h) in prior:
            m.add(a + W * b > prior[w, h])
        prior[w, h] = a + W * b
        choices.append((i, a, b, rot))
    m.add_no_overlap_2d(sx, sy)
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = seed
    solver.parameters.max_time_in_seconds = remaining()
    status = solver.solve(m)
    if status not in (cp.FEASIBLE, cp.OPTIMAL):
        raise SearchMiss(
            "固定件与机身初排",
            dict(status=solver.status_name(status), seconds=round(solver.wall_time, 3)),
        )
    slots = {}
    for i, a, b, rot in choices:
        slots.setdefault(tuple(dims[i]), []).append(
            (solver.value(a), solver.value(b), 0 if isinstance(rot, int) else solver.value(rot))
        )
    for shape, locs in slots.items():
        remaining()
        ids = [i for i in inds if tuple(dims[i]) == shape]
        loc = np.array(locs)
        centers = loc[:, :2] + np.where(loc[:, 2:3], shape[::-1], shape) / 2
        costs = np.abs(target[ids, None, :] - centers).sum(2)
        assignment = min_cost_bipartite_assign(costs.tolist())
        if assignment is None:
            raise SearchMiss("同尺寸机身位置指派失败")
        for k, j in enumerate(assignment):
            i = ids[k]
            a, b, r = locs[j]
            d = 1 if r else 0
            if shape[0] == shape[1]:
                d = int(abs(delta[i, 0]) > abs(delta[i, 1]))
            if (d == 1 and delta[i, 0] < 0) or (d == 0 and delta[i, 1] > 0):
                d += 2
            units[i].update(x=a, y=b, d=d)
    return "CP机身初排"
