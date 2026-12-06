"""只从机器成员和实际矩形配流，生成原对格入口的放格合同。"""

from collections import Counter, defaultdict
from importlib.util import module_from_spec, spec_from_file_location
from itertools import combinations, pairwise
import json
from pathlib import Path

from ortools.graph.python import min_cost_flow


HERE = Path(__file__).resolve().parent
_GROUP_SPEC = spec_from_file_location(
    "_legacy_tree_grouping", HERE.parent / "树表" / "grouping.py"
)
_GROUPING = module_from_spec(_GROUP_SPEC)
_GROUP_SPEC.loader.exec_module(_GROUPING)
MEMBERS_SOURCE = (
    Path.home() / "zmd-work/runs/分块迭代-搜图分法/分法/44-28x36-53-护机/读图.json"
)
SIDES = ("左", "上", "右", "下")


def _read_members(path, units):
    assignments = json.loads(path.read_text())["机器归属"]
    groups = defaultdict(list)
    seen = set()
    for name, leaf in assignments.items():
        spec, copy = name.rsplit("/", 1)[-1].rsplit(".", 1)
        unit = f"{spec}/{int(copy)}"
        if unit in seen or unit not in units:
            raise ValueError(f"丁的机号无法对应到题目规格：{unit}")
        seen.add(unit)
        groups[leaf].append(unit)
    if seen != set(units) or len(groups) != 10 or any(len(g) > 6 for g in groups.values()):
        raise ValueError("丁的机器成员须恰好覆盖题目的十叶")
    return sorted(sorted(group) for group in groups.values())


def _ports(pairs, owner):
    """副本口只用于逐货清点，节点可为机器所属叶或父边、墙口。"""
    counts = defaultdict(lambda: [Counter(), Counter()])
    for a, b, item, _, _ in pairs:
        counts[item][0][owner.get(a, a)] += 1
        counts[item][1][owner.get(b, b)] += 1
    return counts


def _local_pairs(pairs, groups):
    """先匹配叶内同货口。余口暂按序配，只给树排序一个初始连接网。"""
    owner = {unit: index for index, group in enumerate(groups) for unit in group}
    ports = defaultdict(lambda: [defaultdict(list), defaultdict(list)])
    for a, b, item, i, j in pairs:
        ports[item][0][owner.get(a, -1)].append((a, i))
        ports[item][1][owner.get(b, -1)].append((b, j))
    result = []
    for item, (src, dst) in sorted(ports.items()):
        remaining = [[], []]
        for k in sorted(src.keys() | dst.keys()):
            a, b = src[k], dst[k]
            local = min(len(a), len(b)) if k != -1 else 0
            result.extend([u, v, item, i, j] for (u, i), (v, j) in zip(a[:local], b[:local]))
            remaining[0].extend(a[local:])
            remaining[1].extend(b[local:])
        result.extend(
            [u, v, item, i, j] for (u, i), (v, j) in zip(*remaining, strict=True)
        )
    return result


def group_for(n, mode, seed=17, members_path=None):
    if n not in (18, 24, 44) or (n != 44 and mode != "甲"):
        raise ValueError("二维树表只支持 18甲、24甲、44甲、44甲细和44丁")
    if mode == "甲":
        return _GROUPING.make(n, "甲", seed, 6)
    if mode == "甲细":
        parent, units, pairs = _GROUPING.network(n)
        groups, status = _GROUPING.min_cut(units, pairs, 5, seed)
        cap = 5
    elif mode == "丁":
        parent, units, pairs = _GROUPING.network(n)
        groups = _read_members(Path(members_path or MEMBERS_SOURCE), units)
        status = "指定机器成员"
        cap = 6
    else:
        raise ValueError(mode)
    return _GROUPING.describe(
        parent, units, _local_pairs(pairs, groups), groups, status, cap, seed
    )


def _segments(frames):
    """生成一段共边或父外边的两侧方向和容量。"""
    if not frames or any(min(x, y) < 0 or min(w, h) <= 0 for x, y, w, h in frames.values()):
        raise ValueError("叶框须为正尺寸的父框内局部坐标")
    width = max(x + w for x, _, w, _ in frames.values())
    height = max(y + h for _, y, _, h in frames.values())
    if width > 70 or height > 70:
        raise ValueError("父框超出基地")
    if sum(w * h for _, _, w, h in frames.values()) != width * height:
        raise ValueError("叶框面积不覆盖父框")

    edges = {}
    for a, b in combinations(sorted(frames), 2):
        x, y, w, h = frames[a]
        u, v, aw, ah = frames[b]
        row_overlap = min(y + h, v + ah) - max(y, v)
        col_overlap = min(x + w, u + aw) - max(x, u)
        if row_overlap > 0 and col_overlap > 0:
            raise ValueError(f"叶框重叠：{a}、{b}")
        if row_overlap > 0 and (x + w == u or u + aw == x):
            side_a, side_b = ("右", "左") if x + w == u else ("左", "右")
            edges[a, b] = side_a, side_b, row_overlap
        if col_overlap > 0 and (y + h == v or v + ah == y):
            side_a, side_b = ("下", "上") if y + h == v else ("上", "下")
            edges[a, b] = side_a, side_b, col_overlap
    for k, (x, y, w, h) in sorted(frames.items()):
        for lies_on_side, side, length in (
            (x == 0, "左", h), (y == 0, "上", w),
            (x + w == width, "右", h), (y + h == height, "下", w),
        ):
            if lies_on_side:
                edges[k, side] = side, None, length
    return width, height, edges


def _wall_contracts(parent, frames, height):
    walls = parent.get("墙口", [])
    if not walls:
        return {}
    if height != 36 or sorted(r["起"] for r in walls) != list(range(0, height, 3)):
        raise ValueError("左墙须为 36 行、12 个连续的取货口")
    if any(r["边"] != "左" or r["数"] != 1 for r in walls):
        raise ValueError("每个左墙口须占独立的三行")
    result = {}
    for k, (x, y, _, h) in frames.items():
        if x == 0:
            if y % 3 or h % 3:
                raise ValueError(f"切断取货口：{k}")
            result[k] = [dict(r, 起=r["起"] - y) for r in walls if y <= r["起"] < y + h]
            if len(result[k]) != h // 3:
                raise ValueError(f"取货口数与叶高不符：{k}")
    if sum(map(len, result.values())) != len(walls):
        raise ValueError("左墙取货口归属不全")
    return result


def _arc_cost(a, b, frames, available):
    # 一段过界优先，同跳数再偏向中心短、余量大的路。
    if b not in frames:
        return 1_000
    x, y, w, h = frames[a]
    u, v, aw, ah = frames[b]
    distance = (abs(2 * x + w - 2 * u - aw) + abs(2 * y + h - 2 * v - ah)) // 2
    return 1_000 + distance + 5 * max(0, 5 - available)


def _route_cargo(supplies, demands, frames, remaining):
    net = {k: supplies[k] - demands[k] for k in supplies.keys() | demands.keys()}
    if sum(net.values()) != 0:
        raise ValueError("货速不配平")
    if not any(net.values()):
        return []
    indices = {k: i for i, k in enumerate(sorted(set(frames) | net.keys()))}
    flow = min_cost_flow.SimpleMinCostFlow()
    arcs = []
    for (a, b), available in remaining.items():
        if not available or b not in indices:
            continue
        cost = _arc_cost(a, b, frames, available)
        if b in frames or net.get(b, 0) < 0:
            flow.add_arc_with_capacity_and_unit_cost(indices[a], indices[b], available, cost)
            arcs.append((a, b, (a, b)))
        if b in frames or net.get(b, 0) > 0:
            flow.add_arc_with_capacity_and_unit_cost(indices[b], indices[a], available, cost)
            arcs.append((b, a, (a, b)))
    for k, quantity in net.items():
        flow.set_node_supply(indices[k], quantity)
    if flow.solve() != flow.OPTIMAL:
        return None
    result = []
    for i, (a, b, edge) in enumerate(arcs):
        amount = flow.flow(i)
        if amount:
            remaining[edge] -= amount
            if remaining[edge] < 0:
                raise AssertionError("同货最小费用流不应在同一段中反向抵消")
            result.append((a, b, amount))
    return result


def _decompose(rows, supplies, demands):
    left = demands - supplies
    successors = defaultdict(Counter)
    for a, b, quantity in rows:
        successors[a][b] = quantity
    for src, n in sorted((supplies - demands).items()):
        for _ in range(n):
            path = [src]
            while not left[path[-1]]:
                active = successors[path[-1]]
                dst = next(iter(active))
                active[dst] -= 1
                if not active[dst]:
                    del active[dst]
                path.append(dst)
            left[path[-1]] -= 1
            yield path
    if +left or any(successors.values()):
        raise AssertionError("逐货流量未完全拆为源汇路径")


def _routes(counts, frames, edges):
    order = sorted(
        counts, key=lambda item: (-sum((counts[item][0] - counts[item][1]).values()), item)
    )
    # 先布线量较大的货。缝容量冲突时换先走的货，仍使用真实余量。
    for shift in range(len(order) or 1):
        remaining = {ab: row[2] for ab, row in edges.items()}
        routes = []
        for item in order[shift:] + order[:shift]:
            supplies, demands = counts[item]
            rows = _route_cargo(supplies, demands, frames, remaining)
            if rows is None:
                break
            routes.extend([item, path] for path in _decompose(rows, supplies, demands))
        else:
            return routes
    raise ValueError("已试货种顺序无法在真实共边容量内配平")


def materialize(group, frames):
    """把一组真实局部矩形变成旧放格合同、货路列表和逐叶路过次数。"""
    if frames.keys() != group["规格"].keys():
        raise ValueError("叶框与机器分组不一致")
    width, height, edges = _segments(frames)
    parent = group["父"]
    wall = _wall_contracts(parent, frames, height)
    origin_x, origin_y = (0, 0) if wall else ((70 - width) // 2, (70 - height) // 2)
    owner = {unit: k for k, units in group["成员"].items() for unit in units}
    counts = _ports(group["逐口"], owner)
    routes = []
    for k, mouths in wall.items():
        for r in mouths:
            supplies, demands = counts[r["矿"]]
            supplies["墙"] -= 1
            if supplies[k] < demands[k]:
                routes.append([r["矿"], [k]])
            supplies[k] += 1
    if any(src["墙"] or dst["墙"] for src, dst in counts.values()):
        raise ValueError("左墙供矿与题目机口的货种或数量不符")
    for src, dst in counts.values():
        src.pop("墙", None)
        dst.pop("墙", None)
    routes.extend(_routes(counts, frames, edges))
    streams = Counter((a, b, item) for item, path in routes for a, b in pairwise(path))
    transits = Counter(k for _, path in routes for k in path[1:-1])

    leaves = {
        k: dict(版本=1, 框=[origin_x + x, origin_y + y, w, h],
                规格=dict(group["规格"][k]), 过界带=[])
        for k, (x, y, w, h) in sorted(frames.items())
    }
    for k, mouths in wall.items():
        leaves[k]["墙口"] = mouths
    for (a, b, item), amount in sorted(streams.items()):
        side_a, side_b, _ = edges[a, b] if (a, b) in edges else edges[b, a]
        if (a, b) not in edges:
            side_a, side_b = side_b, side_a
        for k, side, io in ((a, side_a, "出"), (b, side_b, "进")):
            if side is not None:
                leaves[k]["过界带"].extend(
                    dict(边=side, 向=io, 货=item, 速=20) for _ in range(amount)
                )
    plan = dict(
        父=dict(parent, 框=[origin_x, origin_y, width, height]),
        叶=leaves,
        线路=[[*ab, amount] for ab, amount in sorted(streams.items())],
    )
    return plan, routes, dict(transits)
