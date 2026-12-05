"""按组容量联合优化可交换的机口。组内先一一配，再配组间的剩余口。"""

from collections import Counter, defaultdict
from grouping import describe, network, SPECS
from model import cp, loads


def optimal_patterns(specs, cap, seconds):
    types = sorted(specs)
    io = {s: [Counter(loads(SPECS[s][end])) for end in ("进货", "出货")] for s in types}
    options = []

    def build(i, left, counts):
        if i == len(types):
            if not sum(counts):
                return
            ins = Counter()
            outs = Counter()
            for s, n in zip(types, counts):
                for tag, num in io[s][0].items():
                    ins[tag] += n * num
                for tag, num in io[s][1].items():
                    outs[tag] += n * num
            saved = sum((ins & outs).values())
            options.append((tuple(counts), saved))
            return
        for n in range(min(specs[types[i]], left) + 1):
            build(i + 1, left - n, counts + [n])

    build(0, cap, [])
    m = cp.CpModel()
    z = [
        m.new_int_var(0, min(specs[s] // n for s, n in zip(types, counts) if n), "")
        for counts, _ in options
    ]
    for i, s in enumerate(types):
        m.add(sum(counts[i] * v for v, (counts, _) in zip(z, options)) == specs[s])
    scale = 1 + sum(specs.values())
    m.maximize(sum((saved * scale - 1) * v for v, (_, saved) in zip(z, options)))
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    status = solver.solve(m)
    if status not in (cp.OPTIMAL, cp.FEASIBLE):
        raise RuntimeError(solver.status_name(status))
    patterns = [
        dict((s, n) for s, n in zip(types, counts) if n)
        for v, (counts, _) in zip(z, options)
        for _ in range(solver.value(v))
    ]
    return patterns, dict(
        CP=solver.status_name(status),
        候选组数=len(options),
        目标=int(solver.objective_value),
        最优上界=solver.best_objective_bound,
        工作线程=1,
        求解秒=solver.wall_time,
    )


def match(groups, source):
    owner = {u: i for i, g in enumerate(groups) for u in g}
    tag_ports = defaultdict(lambda: [[], []])
    for a, b, it, i, j in source:
        tag_ports[it][0].append((a, i))
        tag_ports[it][1].append((b, j))
    pairs = []
    for item, (left, right) in sorted(tag_ports.items()):
        src = defaultdict(list)
        dst = defaultdict(list)
        for u, pin in left:
            src[owner.get(u, -1)].append((u, pin))
        for u, pin in right:
            dst[owner.get(u, -1)].append((u, pin))
        spare = [[], []]
        for k in sorted(set(src) | set(dst)):
            a, b = src[k], dst[k]
            count = min(len(a), len(b)) if k != -1 else 0
            pairs.extend(
                [u, v, item, i, j] for (u, i), (v, j) in zip(a[:count], b[:count])
            )
            spare[0].extend(a[count:])
            spare[1].extend(b[count:])
        pairs.extend([u, v, item, i, j] for (u, i), (v, j) in zip(*spare, strict=True))
    for i in (0, 1):
        assert Counter((v[i], v[i + 3], v[2]) for v in source) == Counter(
            (v[i], v[i + 3], v[2]) for v in pairs
        )
    return pairs


def jointly(n, mode, seed, cap, existing=None):
    parent, units, pairs = network(n)
    certificate = None
    if mode == "甲":
        patterns, certificate = optimal_patterns(parent["规格"], cap, 45)
        pool = defaultdict(list)
        for u, s in units.items():
            pool[s].append(u)
        groups = [
            [pool[s].pop(0) for s, n in p.items() for _ in range(n)] for p in patterns
        ]
    else:
        seed = existing["种子"]
        groups = list(existing["成员"].values())
    result = describe(
        parent,
        units,
        match(groups, pairs),
        groups,
        certificate["CP"] if certificate else "给定组内优先配同货",
        cap,
        seed,
    )
    if certificate:
        result["机口可交换的覆盖证明"] = certificate
    if existing and existing.get("分组回话"):
        result["分组回话"] = existing["分组回话"]
    return result
