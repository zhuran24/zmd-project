"""L2 只保留与运输有关的刚体投影。每个格的横、纵容量独立计。

先在原契约上按物料推导必过的截面，再把物料名擦掉。匹配新契约时重新
推导这些下界。已由 L1+ 检查的障碍和落脚格在这份附加证明里可以放开，
不从运输空间重复扣除。忽略分汇流器、桩和实际路径，只接受单向的证否。
"""

from __future__ import annotations
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import groupby
from time import monotonic
from ortools.sat.python import cp_model as cp

from .packing import SIZES3
from .spec import (
    ORES,
    RATE_UNIT,
    SPECS,
    UNIT_SIZES,
    section_loads,
    parse_core_ores,
    parse_core_sinks,
    spec_io_variants,
)


def fixed_bands(boxes, blocked):
    """固定框的截面分段。每条接缝取两侧都能用的格，在邻块一侧投影。

    (长度, 最窄可用截面, 完全在左/上方的邻块, 完全在右/下方的邻块)。
    跨过截面的接缝可以任选一侧，不贡献强制流量。
    """
    owner = {(x, y): i for i, (l, t, r, b) in enumerate(boxes)
             for x in range(l, r) for y in range(t, b) if (x, y) not in blocked}
    neighbors = defaultdict(list)
    free = Counter()
    for (x, y), i in owner.items():
        free[i, 0, x] += 1
        free[i, 1, y] += 1
        for pos in ((x+1, y), (x-1, y), (x, y+1), (x, y-1)):
            j = owner.get(pos)
            if j is not None and i != j:
                neighbors[i, j].append(pos)

    result = defaultdict(list)
    for i, rect in enumerate(boxes):
        for axis in (0, 1):
            spans = {}
            for (src, j), cells in neighbors.items():
                if src == i:
                    values = [cell[axis] for cell in cells]
                    spans[j] = min(values), max(values)

            def sides(k):
                return (tuple(sorted(j for j, (_, hi) in spans.items() if hi < k)),
                        tuple(sorted(j for j, (lo, _) in spans.items() if lo > k)))

            for (left, right), seq in groupby(range(rect[axis], rect[axis+2]), sides):
                if left and right:
                    capacities = [free[i, axis, k] for k in seq]
                    result[i, axis].append((len(capacities), min(capacities), left, right))
    return result


@lru_cache(maxsize=None)
def ports(name: str, mode: str, three: bool):
    """单个朝向在一面最多提供的有效直连接口数。宁可多留，不低估。"""
    data = SPECS[name]
    index = SIZES3.index(tuple(UNIT_SIZES[data["机型"]]))
    capacities = [0]
    for inbound, outbound in spec_io_variants(name, half_leaf_three_way=three):
        if mode == "both":
            capacities.append(len(inbound))
        if mode in ("both", "out_only"):
            capacities.append(len(outbound))
    return index, max(capacities)


def _through(q):
    internal = set(ORES) if q.get("墙口") else set()
    for name, n in q["规格"].items():
        if not n:
            continue
        for key in ("进货", "出货"):
            internal.update(row[0] for row in SPECS[name][key])
    for box in q.get("成品箱") or []:
        internal.update(item for item, rate in box.get("带", ()))
    core = q.get("核心") or {}
    internal.update(item for _, item, _ in parse_core_ores(core.get("出矿", ())))
    internal.update(item for item, _ in parse_core_sinks(core.get("收货", ())))
    net = Counter()
    for p in q.get("过界带", ()):
        net[p["货"]] += p["速"] if p["向"] == "进" else -p["速"]
    return {k for k, v in net.items() if not v and k not in internal}


def without_transit(q: dict) -> dict | None:
    remove = _through(q)
    if not remove:
        return None
    return dict(
        q,
        过界带=[
            dict(p, id=i) for i, p in enumerate(p for p in q["过界带"] if p["货"] not in remove)
        ],
    )


def project(q):
    x, y, w, h = q["框"]
    br = q.get("边界规则") or {}
    mode = br.get("direct_mode", "both")
    bodies = Counter()
    for name, n in q["规格"].items():
        if n:
            bodies[ports(name, mode, bool(br.get("half_leaf_three_way", True)))] += n
    if q.get("成品箱"):
        bodies[0, 3] += len(q["成品箱"])
    limits, edges = section_loads(q)
    for side, ranges in edges.items():
        length = w if side in ("上", "下") else h
        for a, b in sorted(set(ranges) | {(0, length - 1)}):
            need = sum(a <= i and j <= b for i, j in ranges)
            # 单个机身投影最多挡六格。松窗口不会限制一个机身的候选位置。
            if need and b - a + 1 - need < max(max(z) for z in SIZES3):
                limits.append([side, a, b, need])
    return dict(
        kind="L2",
        static_only=True,
        w=w,
        h=h,
        fixture={"core": None, "walls": [], "reserves": []},
        bodies=[[i, k, n] for (i, k), n in sorted(bodies.items())],
        limits=sorted(limits),
    )


def _capacities(rule):
    w, h = rule["w"], rule["h"]
    # x 处一列最多被机身占去的格数，y 处一行同理。
    free = {"x": [h] * w, "y": [w] * h}
    edges = defaultdict(list)
    for axis, lo, hi, need in rule["limits"]:
        if axis in free:
            span = h if axis == "x" else w
            for k in range(lo, hi + 1):
                free[axis][k] = min(free[axis][k], span - need)
        else:
            edges[axis].append((lo, hi, hi - lo + 1 - need))
    return free, edges


def _edge_allows(edges, pos, width, cap):
    return all(
        min(pos + width, hi + 1) - max(pos, lo) <= slack + cap for lo, hi, slack in edges
    )


def _orientations(size, cap, w, h, free, edges):
    # 从候选开始坐标中删去单独放这一台就必然堵塞截面或边界的位置。
    a, b = SIZES3[size]
    for width, height in dict.fromkeys(((a, b), (b, a))):
        if width > w or height > h:
            continue
        top = cap if width >= height else 0
        left = cap if height >= width else 0
        xs = [x for x in range(w - width + 1) if min(free["x"][x : x + width]) >= height]
        ys = [y for y in range(h - height + 1) if min(free["y"][y : y + height]) >= width]
        # 两个轴分别投影，忽略起点间尚未确定的耦合只会放宽。
        for y, side in ((0, "上"), (h - height, "下")):
            if y in ys and edges.get(side):
                ok = [x for x in xs if _edge_allows(edges[side], x, width, top)]
                if not ok:
                    ys.remove(y)
                elif len(ys) == 1:
                    xs = ok
        for x, side in ((0, "左"), (w - width, "右")):
            if x in xs and edges.get(side):
                ok = [y for y in ys if _edge_allows(edges[side], y, height, left)]
                if not ok:
                    xs.remove(x)
                elif len(xs) == 1:
                    ys = ok
        if xs and ys:
            yield width, height, xs, ys


def _overlap(pos, extent, lo, end):
    return max(0, min(pos + extent, end) - max(pos, lo))


def conflict(rule):
    """逐轴取每个刚体在中心带至少覆盖的面积，得到可以直接相加的下界。"""
    if not rule["limits"]:
        return False
    w, h = rule["w"], rule["h"]
    free, edges = _capacities(rule)
    if min(min(free["x"]), min(free["y"])) < 0:
        return True
    if any(slack < 0 for values in edges.values() for _, _, slack in values):
        return True
    groups = []
    for kind, cap, n in rule["bodies"]:
        options = list(_orientations(kind, cap, w, h, free, edges))
        if not options:
            return True
        groups.append((n, options))
    for axis, span in (("x", w), ("y", h)):
        # 只有两端都避不开的截面才会贡献正下界，检查中线和由最早/最晚起点确定的临界带。
        axis_groups = []
        bands = {(0, span), ((span - 1) // 2, span // 2 + 1)}
        for n, options in groups:
            col = [(a, b, x) if axis == "x" else (b, a, y) for a, b, x, y in options]
            axis_groups.append((n, col))
            for extent, _, starts in col:
                lo = starts[-1]
                end = starts[0] + extent
                if lo < end:
                    bands.add((lo, end))
        for lo, end in bands:
            minimum = 0
            for n, options in axis_groups:
                least = min(
                    cross
                    * min(
                        _overlap(first, length, lo, end)
                        for first in (positions[0], positions[-1])
                    )
                    for length, cross, positions in options
                )
                minimum += n * least
            if minimum > sum(free[axis][lo:end]):
                return True
    return False


def prove(rule, budget_s):
    """只对需要保留的证据重建整数装箱，并在两轴分别使用累计容量。"""
    end = monotonic() + budget_s
    if budget_s <= 0:
        return "UNKNOWN"
    w, h = rule["w"], rule["h"]
    free, edges = _capacities(rule)
    m = cp.CpModel()
    xs = []
    ys = []
    height = []
    width = []
    if any(slack < 0 for values in edges.values() for _, _, slack in values):
        m.add(False)
    for kind, cap, n in rule["bodies"]:
        options = list(_orientations(kind, cap, w, h, free, edges))
        for _ in range(n):
            flags = []
            for a, b, x, y in options:
                use = m.new_bool_var("")
                i = m.new_int_var_from_domain(cp.Domain.from_values(x), "")
                j = m.new_int_var_from_domain(cp.Domain.from_values(y), "")
                xs.append(m.new_optional_fixed_size_interval_var(i, a, use, ""))
                ys.append(m.new_optional_fixed_size_interval_var(j, b, use, ""))
                flags.append(use)
                height.append(b)
                width.append(a)
            m.add(sum(flags) == 1)
    m.add_no_overlap_2d(xs, ys)
    for axis, ivs, demands, capacity in (("x", xs, height, h), ("y", ys, width, w)):
        extra = []
        loads = []
        for i, value in enumerate(free[axis]):
            if value < capacity:
                extra.append(m.new_fixed_size_interval_var(i, 1, ""))
                loads.append(capacity - value)
        m.add_cumulative(ivs + extra, demands + loads, capacity)
    remaining = end - monotonic()
    if remaining <= 0:
        return "UNKNOWN"
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = remaining
    state = s.solve(m)
    if state == cp.MODEL_INVALID:
        raise ValueError(s.response_stats())
    if state == cp.INFEASIBLE:
        return "INFEASIBLE"
    return "FEASIBLE" if state in (cp.FEASIBLE, cp.OPTIMAL) else "UNKNOWN"


def validate(rule):
    w, h = rule.get("w"), rule.get("h")
    if not all(type(t) is int and 1 <= t <= 70 for t in (w, h)):
        raise ValueError("截面割必须给定宽和高")
    if rule.get("fixture") != {"walls": [], "core": None, "reserves": []}:
        raise ValueError("截面证据不带额外设施")
    if not isinstance(rule.get("bodies"), list) or not isinstance(rule.get("limits"), list):
        raise ValueError("缺少截面前提")
    for item in rule["bodies"]:
        if (
            not isinstance(item, list)
            or len(item) != 3
            or not all(type(x) is int for x in item)
        ):
            raise ValueError("刚体端口数据无效")
        kind, cap, n = item
        if not (0 <= kind < 3 and 0 <= cap <= max(SIZES3[kind]) and n > 0):
            raise ValueError("刚体端口超出范围")
    for item in rule["limits"]:
        if (
            not isinstance(item, list)
            or len(item) != 4
            or not all(type(x) is int for x in item[1:])
        ):
            raise ValueError("截面数据无效")
        side, a, b, n = item
        if (
            side not in ("上", "下", "左", "右", "x", "y")
            or not 0 <= a <= b < (w if side in ("x", "上", "下") else h)
            or n <= 0
        ):
            raise ValueError("截面超出范围")


def implies(rule, actual):
    if (rule["w"], rule["h"]) != (actual["w"], actual["h"]):
        return False
    for i, cap, _ in rule["bodies"]:

        def available(projection):
            return sum(
                n for kind, slots, n in projection["bodies"] if kind == i and slots <= cap
            )

        if available(actual) < available(rule):
            return False
    f, _ = _capacities(actual)
    for side, a, b, n in rule["limits"]:
        if side in f:
            span = rule["w"] if side == "y" else rule["h"]
            if max(f[side][a : b + 1]) > span - n:
                return False
        elif not any(
            s == side and lo >= a and hi <= b and count >= n
            for s, lo, hi, count in actual["limits"]
        ):
            return False
    return True


def matches(rule, q):
    if [rule["w"], rule["h"]] != list(q["框"][2:]):
        return False
    return implies(rule, project(q))


def reduce_failure(rule, deadline):
    """先删边口/截面前提，再减台数。最终证明必须由独立的区间装箱给出。"""
    if not conflict(rule):
        return None
    candidate = rule
    for key in ("limits", "bodies"):
        for i in reversed(range(len(candidate[key]))):
            if monotonic() >= deadline:
                return None
            rows = candidate[key]
            low, high = -1, rows[i][-1]
            while high - low > 1:
                n = 0 if low < 0 else (low + high) // 2
                item = [*rows[i][:-1], n]
                small = {**candidate, key: rows[:i] + ([item] if n else []) + rows[i + 1 :]}
                if conflict(small):
                    high = n
                    candidate = small
                else:
                    low = n
    return candidate if prove(candidate, deadline - monotonic()) == "INFEASIBLE" else None


def full_edge_rule(rule):
    return all(
        side not in ("x", "y")
        and lo == 0
        and hi + 1 == (rule["w"] if side in ("上", "下") else rule["h"])
        for side, lo, hi, n in rule["limits"]
    )


def full_span_rule(rule):
    """整面边口和贯穿全轴的截面可以直接编译。局部窗口仍逐题验证。"""
    return all(
        start == 0 and end + 1 == (rule["w"] if side in ("上", "下", "x") else rule["h"])
        for side, start, end, _ in rule["limits"]
    )
