"""只使用框、障碍、可选落脚位置和五个计数的装箱放宽。"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import Any
from ortools.sat.python import cp_model as cp
from .spec import (
    CORE_OUTLET_OFFSETS,
    SIZES3,
    parse_core_ores,
    extract_wall_ore_quota,
    min_machine_io_channels,
)

Point = tuple[int, int]
Rect = tuple[int, int, int, int]
Demand = tuple[int, int, int, int, int]


@dataclass(frozen=True)
class Grid:
    w: int
    h: int
    obstacles: tuple[Rect, ...]
    free_squares: tuple[int, ...]
    core_points: tuple[Point, ...]
    wall_points: tuple[Point, ...]
    outside_core: int
    outside_walls: int

    def landings(self, core_ore: int, wall_ore: int) -> tuple[int, int]:
        return (
            max(0, min(len(self.core_points), core_ore - self.outside_core)),
            max(0, min(len(self.wall_points), wall_ore - self.outside_walls)),
        )


def _grid(w, h, walls, core_position, axis, reserves, squares=()):
    fixed = list(reserves)
    on_core = []
    on_wall = []
    if core_position is not None:
        x, y = core_position
        fixed.append((x, y, 9, 9))
        for t in CORE_OUTLET_OFFSETS:
            if axis == "上下":
                on_core.extend([(x + t, y - 1), (x + t, y + 9)])
            elif axis == "左右":
                on_core.extend([(x - 1, y + t), (x + 9, y + t)])
    for side, offset in walls:
        if side == "左":
            fixed.append((0, offset, 1, 3))
            on_wall.append((1, offset + 1))
        elif side == "下":
            fixed.append((offset, h - 1, 3, 1))
            on_wall.append((offset + 1, h - 2))
        else:
            raise ValueError("未知墙面")

    def inside(cells):
        return tuple(sorted({(x, y) for x, y in cells if 0 <= x < w and 0 <= y < h}))

    a, b = inside(on_core), inside(on_wall)
    # 框外落脚格和拐角处可共享的位置，不能重复向框内收取面积。
    return Grid(
        w,
        h,
        tuple(sorted(fixed)),
        tuple(squares),
        a,
        b,
        len(on_core) - len(a),
        len(on_wall) - len(b),
    )


def from_contract(q: dict) -> Grid:
    x, y, w, h = map(int, q["框"])
    core = q.get("核心") or {}
    pos = core.get("左上")
    movable = [9] if core and pos is None else []
    center = None if pos is None else (int(pos[0]) - x, int(pos[1]) - y)
    reserves = []
    for entry in q.get("空地") or []:
        if len(entry) == 2:
            if entry[0] == entry[1]:
                movable.append(int(entry[0]))
            continue
        rx, ry, rw, rh = map(int, entry)
        u, v = max(rx, x), max(ry, y)
        a, b = min(rx + rw, x + w) - u, min(ry + rh, y + h) - v
        if a > 0 and b > 0:
            reserves.append((u - x, v - y, a, b))
    walls = [
        (e["边"], int(e["起"]) - (y if e["边"] == "左" else x)) for e in q.get("墙口") or []
    ]
    return _grid(w, h, walls, center, core.get("取货轴"), reserves, movable)


def from_rule(rule: dict) -> Grid:
    w, h = rule["w"] or 70, rule["h"] or 70
    f = rule["fixture"]
    core = f.get("core") or {}
    walls = [(s, h - 1 - t if anchor == "左下" else t) for s, t, anchor in f["walls"]]
    return _grid(
        w, h, walls, core.get("rel_pos"), core.get("取货轴"), [tuple(r) for r in f["reserves"]]
    )


def demands(q: dict, grid: Grid, shapes) -> Demand:
    quota = extract_wall_ore_quota(q)
    wall_channels = sum(quota.values()) if quota is not None else min_machine_io_channels(q)[2]
    core_channels = sum(r[2] for r in parse_core_ores((q.get("核心") or {}).get("出矿", [])))
    return (*shapes, *grid.landings(core_channels, wall_channels))


def vector(rule: dict) -> Demand:
    return (*rule["shapes"], rule["core_cells"], rule["wall_cells"])


def solve(grid: Grid, demand: Demand, budget_s: float, workers: int = 1, *, work=None) -> str:
    """CP 只看到几何输入。允许落脚格共用，不能把配方和过界货物当作几何证据。"""
    end = monotonic() + budget_s
    if budget_s <= 0:
        return "UNKNOWN"
    m = cp.CpModel()
    w, h = grid.w, grid.h
    shapes = demand[:3]
    xs_iv = []
    ys_iv = []
    for x, y, a, b in grid.obstacles:
        xs_iv.append(m.new_fixed_size_interval_var(x, a, ""))
        ys_iv.append(m.new_fixed_size_interval_var(y, b, ""))
    for size in grid.free_squares:
        if min(w, h) < size:
            return "INFEASIBLE"
        xs_iv.append(m.new_fixed_size_interval_var(m.new_int_var(0, w - size, ""), size, ""))
        ys_iv.append(m.new_fixed_size_interval_var(m.new_int_var(0, h - size, ""), size, ""))
    used = {}
    for points, need in ((grid.core_points, demand[3]), (grid.wall_points, demand[4])):
        if not need:
            continue
        if need > len(points):
            raise ValueError("落脚格下界超过模型候选集")
        flags = []
        for x, y in points:
            if (x, y) not in used:
                lit = m.new_bool_var("")
                used[x, y] = lit
                xs_iv.append(m.new_optional_fixed_size_interval_var(x, 1, lit, ""))
                ys_iv.append(m.new_optional_fixed_size_interval_var(y, 1, lit, ""))
            flags.append(used[x, y])
        m.add(sum(flags) >= need)

    for s_idx, cnt in enumerate(shapes):
        cnt = int(cnt)
        if cnt <= 0:
            continue
        bw, bh = SIZES3[s_idx]
        prev_key = None
        for _ in range(cnt):
            if bw == bh:
                if w < bw or h < bh:
                    return "INFEASIBLE"
                xv = m.new_int_var(0, w - bw, "")
                yv = m.new_int_var(0, h - bh, "")
                xs_iv.append(m.new_fixed_size_interval_var(xv, bw, ""))
                ys_iv.append(m.new_fixed_size_interval_var(yv, bh, ""))
                key: Any = xv * h + yv
            else:
                can_0 = w >= bw and h >= bh
                can_1 = w >= bh and h >= bw
                if not can_0 and not can_1:
                    return "INFEASIBLE"
                r0 = m.new_bool_var("")
                r1 = ~r0
                xv = m.new_int_var(0, w - min(bw, bh), "")
                yv = m.new_int_var(0, h - min(bw, bh), "")
                if can_0:
                    m.add(xv <= w - bw).only_enforce_if(r0)
                    m.add(yv <= h - bh).only_enforce_if(r0)
                    xs_iv.append(m.new_optional_fixed_size_interval_var(xv, bw, r0, ""))
                    ys_iv.append(m.new_optional_fixed_size_interval_var(yv, bh, r0, ""))
                else:
                    m.add(r0 == 0)
                if can_1:
                    m.add(xv <= w - bh).only_enforce_if(r1)
                    m.add(yv <= h - bw).only_enforce_if(r1)
                    xs_iv.append(m.new_optional_fixed_size_interval_var(xv, bh, r1, ""))
                    ys_iv.append(m.new_optional_fixed_size_interval_var(yv, bw, r1, ""))
                else:
                    m.add(r0 == 1)
                key = (xv * h + yv) * 2 + r0
            if prev_key is not None:
                m.add(prev_key <= key)
            prev_key = key

    m.add_no_overlap_2d(xs_iv, ys_iv)
    remaining = end - monotonic()
    if remaining <= 0:
        return "UNKNOWN"
    solver = cp.CpSolver()
    solver.parameters.max_time_in_seconds = remaining
    solver.parameters.num_workers = max(1, int(workers))
    st = solver.solve(m) if work is None else work.solve("packing", solver, m)
    if st == cp.MODEL_INVALID:
        raise ValueError(solver.response_stats())
    if st == cp.INFEASIBLE:
        return "INFEASIBLE"
    return "FEASIBLE" if st in (cp.OPTIMAL, cp.FEASIBLE) else "UNKNOWN"


def dominates(a, b):
    return all(x <= y for x, y in zip(a, b))


def reduce_failure(
    grid: Grid, initial: Demand, deadline: float, *, confirmed=False
) -> list[Demand]:
    """从两端依次删除前提。任何超时均保留已有证明，去掉被另一条包含的结论。"""
    cache = {initial: "INFEASIBLE"} if confirmed else {}

    def dead(vector):
        if vector not in cache:
            rem = deadline - monotonic()
            if rem <= 0:
                return False
            cache[vector] = solve(grid, vector, rem)
        return cache[vector] == "INFEASIBLE"

    if not dead(initial):
        return []
    frontier = []
    for order in ((0, 1, 2, 4, 3), (4, 3, 2, 1, 0)):
        best = initial
        for i in order:
            high = best[i]
            low = -1
            while high - low > 1 and monotonic() < deadline:
                mid = 0 if low < 0 else (low + high) // 2
                candidate = best[:i] + (mid,) + best[i + 1 :]
                if dead(candidate):
                    best = candidate
                    high = mid
                else:
                    low = mid
        if not any(dominates(old, best) for old in frontier):
            frontier = [old for old in frontier if not dominates(best, old)]
            frontier.append(best)
    return frontier


def expandable_axis(fixture: dict) -> str | None:
    if fixture.get("core") or fixture["reserves"]:
        return None
    sides = {t[0] for t in fixture["walls"]}
    if sides == {"左"}:
        return "h"
    if sides == {"下"}:
        return "w"
    return None


def validate(rule):
    f = rule.get("fixture") or {}
    if set(f) != {"walls", "core", "reserves"} or any(len(r) != 3 for r in f["walls"]):
        raise ValueError("装箱前提仅可包含固定几何")
    if any(type(rule.get(k)) is not int or rule[k] < 0 for k in ("core_cells", "wall_cells")):
        raise ValueError("落脚格数必须是非负整数")
    if (
        not isinstance(rule.get("shapes"), list)
        or len(rule["shapes"]) != 3
        or any(type(n) is not int or n < 0 for n in rule["shapes"])
    ):
        raise ValueError("机身计数无效")
    for dim in ("w", "h"):
        if dim not in rule:
            raise ValueError("缺少框尺寸")
        if rule[dim] is None:
            if expandable_axis(f) != dim:
                raise ValueError("不能忽略该装箱轴")
        elif type(rule[dim]) is not int or not 1 <= rule[dim] <= 70:
            raise ValueError("框尺寸无效")
    if rule["core_cells"] and (f.get("core") or {}).get("取货轴") not in ("左右", "上下"):
        raise ValueError("核心落脚格需要取货轴")
    if rule.get("periodic_wall_axes"):
        raise ValueError("落脚点集必须固定")
    grid = from_rule(rule)
    if rule["core_cells"] > len(grid.core_points) or rule["wall_cells"] > len(grid.wall_points):
        raise ValueError("落脚格计数不可能")
    if any(
        x < 0 or y < 0 or a < 1 or b < 1 or x + a > grid.w or y + b > grid.h
        for x, y, a, b in grid.obstacles
    ):
        raise ValueError("固定物越界")
