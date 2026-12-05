"""逐口配对、连通子集精确覆盖、同工序及均匀随机对照。"""

from collections import Counter, defaultdict
from fractions import Fraction
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "挤"))
from leaf import key, output, read
from contracts import cases, SPECS, SIZES, body_area
from model import cp, loads

NAMES = {18: "甲3-17x17", 24: "甲4-23x24", 44: "乙26x36"}


def network(n):
    parent = dict(cases())[NAMES[n]]
    units = {}
    ports = defaultdict(lambda: [[], []])
    for s, count in sorted(parent["规格"].items()):
        for j in range(count):
            u = f"{s}/{j+1}"
            units[u] = s
            for end, side in enumerate(("出货", "进货")):
                for tag, m in Counter(loads(SPECS[s][side])).items():
                    for i in range(m):
                        # Interleave duplicate output and input slots by copy rank.
                        rank = Fraction(2 * (j * m + i) + 1, 2 * count * m)
                        ports[tag][end].append((rank, s, u, i))
    for j, r in enumerate(parent["过界带"]):
        end = int(r["向"] == "出")
        ports[r["货"], r["速"]][end].append((j, "", r["边"], j))
    for j, r in enumerate(parent.get("墙口", [])):
        ports[r["矿"], 20][0].append((j, "", "墙", j))
    pairs = []
    for (item, rate), (src, dst) in sorted(ports.items()):
        assert rate == 20 and len(src) == len(dst)
        for a, b in zip(sorted(src), sorted(dst), strict=True):
            pairs.append([a[2], b[2], item, a[3], b[3]])
    return parent, units, pairs


def min_cut(units, pairs, cap, seed):
    # Disconnected groups may be split into components at equal cut count.
    # Hence all connected subsets suffice for the primary optimum.
    adj = {u: set() for u in units}
    edges = []
    for a, b, _, _, _ in pairs:
        if a in adj and b in adj:
            edges.append((a, b))
            adj[a].add(b)
            adj[b].add(a)
    layer = {frozenset([u]) for u in units}
    subsets = []
    for _ in range(cap):
        subsets.extend(sorted(tuple(sorted(s)) for s in layer))
        layer = {s | {v} for s in layer for u in s for v in adj[u] - s}
    m = cp.CpModel()
    opts = [m.new_bool_var("") for _ in subsets]
    cover = defaultdict(list)
    for s, z in zip(subsets, opts):
        for u in s:
            cover[u].append(z)
    for row in cover.values():
        m.add_exactly_one(row)
    m.maximize(
        sum(
            z * ((len(units) + 1) * sum(a in s and b in s for a, b in edges) - 1)
            for s, z in zip(subsets, opts)
        )
    )
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = seed
    solver.parameters.max_time_in_seconds = 20
    status = solver.solve(m)
    if status not in (cp.OPTIMAL, cp.FEASIBLE):
        raise RuntimeError(solver.status_name(status))
    return [
        list(s) for s, z in zip(subsets, opts) if solver.value(z)
    ], solver.status_name(status)


def balanced(us, cap):
    count = (len(us) + cap - 1) // cap
    return [us[len(us) * i // count : len(us) * (i + 1) // count] for i in range(count)]


def make(n, mode, seed, cap=6):
    parent, units, pairs = network(n)
    status = "构造"
    if mode == "甲":
        groups, status = min_cut(units, pairs, cap, seed)
    elif mode == "乙":
        groups = []
        for s in sorted(set(units.values())):
            groups.extend(balanced([u for u in units if units[u] == s], cap))
    elif mode == "丙":
        order = list(units)
        random.Random(seed).shuffle(order)
        groups = balanced(order, cap)
    else:
        raise ValueError(mode)
    return describe(parent, units, pairs, groups, status, cap, seed)


def describe(parent, units, pairs, groups, status, cap, seed):
    assert all(1 <= len(g) <= cap for g in groups)
    members = {f"L{i:02}": g for i, g in enumerate(groups)}
    owner = {u: k for k, g in members.items() for u in g}
    assert set(owner) == set(units) and len(owner) == sum(map(len, groups))
    specs = {k: dict(Counter(units[u] for u in g)) for k, g in members.items()}
    edges = [
        [owner.get(a, a), owner.get(b, b), it]
        for a, b, it, _, _ in pairs
        if owner.get(a, a) != owner.get(b, b)
    ]
    cuts = sum(a in members and b in members for a, b, _ in edges)
    return dict(
        父=parent,
        逐口=pairs,
        成员=members,
        规格=specs,
        组间及外线=edges,
        组间切断=cuts,
        分组状态=status,
        叶上限=cap,
        种子=seed,
    )


def regroup(n, mode, seed, cap, previous, through_round):
    old = read(previous / "分组.json")
    rows = [json.loads(v) for v in (previous / "逐轮.jsonl").read_text().splitlines()]
    rows = [r for r in rows if r["轮"] <= through_round]
    parent, units, pairs = network(n)

    def ports(edges, end):
        return Counter((v[end], v[3 + end], v[2]) for v in edges)

    if (
        not rows
        or old["父"] != parent
        or any(ports(old["逐口"], e) != ports(pairs, e) for e in (0, 1))
    ):
        raise ValueError("回话须来自规格、机口和外边合同一致的非空轮账")
    pairs = old["逐口"]
    fails = Counter()
    for row in rows:
        fails.update(
            {k: 1 for k in {v.get("叶") for v in row["失败"]} if k in old["成员"]}
        )
    if not fails:
        raise ValueError("这些轮次没有点名受阻叶")
    k = max(fails, key=lambda v: (fails[v], v))
    if mode == "乙":
        bottleneck = old["成员"][k]
        groups = []
        for spec in sorted(set(units.values())):
            us = [u for u in units if units[u] == spec]
            local_cap = (
                min(cap, max(1, len(bottleneck) // 2))
                if spec == units[bottleneck[0]]
                else cap
            )
            groups.extend(balanced(us, local_cap))
        new = describe(parent, units, pairs, groups, "回话拆同工序", cap, seed)
    elif mode == "丙":
        # Keep the random control independent of tag, side and body shape.
        new = make(n, mode, old["种子"] + through_round, cap)
    else:
        new = make(n, mode, seed, max(2, min(cap, len(old["成员"][k]) - 1)))
    new["分组回话"] = dict(
        来源=previous.name,
        截至轮=rows[-1]["轮"],
        受阻轮数=dict(fails),
        最多受阻叶=k,
        原成员=old["成员"],
        原切断=old["组间切断"],
    )
    return new
