"""已定单位的寻路提示。窄域搜空须退回原整域模型，在精确模型中选择带与桥。"""

from collections import defaultdict, deque
from random import Random
from time import monotonic
from scipy.optimize import linear_sum_assignment
from macro_common import step, solve, OK
from unit_model import projection


def corridor(dom, g, seed):
    free, groups = projection(dom, g)
    rng = Random(seed)
    lane = defaultdict(lambda: [[], []])
    for src, tag, n, sites in groups:
        for _ in range(n):
            lane[tag][int(not src)].append(sites)
    adjacency = {c: [q for d in range(4) if (q := step(c, d)) in free] for c in free}
    occupied = set()
    paths = set()
    items = list(lane.values())
    rng.shuffle(items)

    def flood(opts):
        prev = {c: None for c in sorted(opts)}
        dist = dict.fromkeys(prev, 0)
        queue = deque(prev)
        extra = deque()
        while queue or extra:
            if not queue:
                queue, extra = extra, queue
            c = queue.popleft()
            for q in adjacency.get(c, ()):
                if q in prev:
                    continue
                prev[q] = c
                dist[q] = dist[c] + 1
                (extra if q in occupied else queue).append(q)
        return prev, dist

    for sources, demands in items:
        trees = [flood(opts) for opts in sources]
        costs = []
        targets = []
        for _, dist in trees:
            best = [
                min(((dist[q], q) for q in opts if q in dist), default=(9999, None))
                for opts in demands
            ]
            costs.append([k for k, _ in best])
            targets.append([q for _, q in best])
        if not sources or len(sources) != len(demands):
            return None
        rows, cols = linear_sum_assignment(costs)
        for i, j in zip(rows, cols):
            c = targets[i][j]
            if c is None:
                return None
            while c is not None:
                if c in free:
                    paths.add(c)
                    occupied.add(c)
                c = trees[i][0][c]
    return paths


def probe(block, dom, g, seed, end, workers):
    start = monotonic()
    paths = corridor(dom, g, seed)
    trials = []
    if paths is not None:
        allowed = set(paths)
        for radius in range(3):
            if monotonic() >= end:
                break
            m = block.m.clone()
            for c, z in block.track.items():
                if c not in allowed:
                    m.add(z == 0)
            s, st = solve(m, min(end, monotonic() + 0.4 * (1 + radius)), seed, workers)
            trials.append(dict(radius=radius, status=st))
            if st in OK:
                return s, st, trials
            allowed |= {step(c, d) for c in allowed for d in range(4)}
    return None, None, trials
