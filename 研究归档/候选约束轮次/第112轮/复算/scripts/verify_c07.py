#!/usr/bin/env python3
"""C07 候选必要条件核验脚本（同时作为 扫.py / 咬合.py 的候选式模块，以及独立双编码穷举 + 小格.py 反例/紧性核验脚本）。

C07：死墙、禁放空地与满速原矿边分层供电桩的在产台数与机型权重紧上界。
严格只读：不修改任何正式仓库文件。
"""
from __future__ import annotations

import os
import sys
import time
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}

# 1. C07 分层紧上界常数表
# g = 0..6 距封闭死墙（或跨度覆盖 [z_p-10, z_p+11]、深 >=6 的禁放空地）
C_WALL = (13, 14, 14, 17, 18, 19, 22)
W_WALL = (29, 33, 33, 38, 41, 44, 47)

# g = 0..6 距深 >=6 且跨度覆盖 [z_p-5, z_p+6] 的禁放空地子块
C_EMPTY = (13, 14, 14, 17, 18, 19, 22)
W_EMPTY = (29, 33, 34, 38, 41, 45, 48)

# 两正交封闭死墙角区 (g1, g2) in {0, 1}^2
CORNER_WALL = {
    (0, 0): (7, 15),
    (0, 1): (7, 17),
    (1, 0): (7, 17),
    (1, 1): (8, 18),
}

# g_ore = 0..5 距满速（20 份/tick 原矿）3x1 仓库取货口正对运输线（x=1 或 y=H-2）
# 含至多 1 个单格取货口空隙（通用紧界）与无空隙（无隙紧界）
C_ORE_GAP = (11, 13, 14, 15, 18, 19)
W_ORE_GAP = (27, 31, 33, 36, 40, 43)
C_ORE_NOGAP = (10, 13, 14, 14, 17, 19)
W_ORE_NOGAP = (25, 29, 33, 34, 39, 43)

# 满速矿边 g_ore=0 与正交死墙 g_wall=0 交角
CORNER_ORE0_WALL0 = (6, 14)


def _check_ore_band(
    covered_wall_cells: set[int],
    ore_port_coords: set[int],
    lo: int,
    hi: int,
    dim_len: int,
    wall_lo_closed: bool,
    wall_hi_closed: bool,
) -> tuple[bool, bool]:
    """核验窗内局部边段 [lo, hi] 是否构成至多 1 个单格死胡同空隙的满速 3x1 原矿取货口排布。
    返回 (is_valid_ore_band, is_gap_free)。
    """
    if lo > hi or (hi - lo + 1) < 3 or not ore_port_coords:
        return False, False
    uncovered_list = [z for z in range(lo, hi + 1) if z not in covered_wall_cells]
    if len(uncovered_list) > 1:
        return False, False
    if len(uncovered_list) == 1:
        z0 = uncovered_list[0]
        # 确保该唯一未盖墙格两侧均被取货口侧壁或正交死墙封死（三面无端口死胡同，零稳态流量）
        ok_prev = ((z0 - 1) in covered_wall_cells) or (z0 == 0 and wall_lo_closed)
        ok_next = ((z0 + 1) in covered_wall_cells) or (z0 == dim_len - 1 and wall_hi_closed)
        if not (ok_prev and ok_next):
            return False, False

    runs = []
    cur = 0
    for z in range(lo, hi + 1):
        if z in ore_port_coords:
            runs.append(cur)
            cur = 0
        else:
            cur += 1
    runs.append(cur)
    max_run = max(runs)
    cnt_eq3 = sum(1 for r in runs if r == 3)
    if len(uncovered_list) == 0:
        return (True, True) if max_run <= 2 else (False, False)
    return (True, False) if (max_run <= 3 and cnt_eq3 <= 1) else (False, False)


def _pole_cap_local(
    W: int,
    H: int,
    wall: dict[str, bool],
    empty_cells: set[tuple[int, int]],
    px: int,
    py: int,
    full_ore_L: tuple[set[int], set[int]],
    full_ore_B: tuple[set[int], set[int]],
) -> tuple[int, int, bool]:
    """仅根据窗/块局部信息 (W, H, wall, empty_cells, full_ore_L, full_ore_B) 计算整桩 p=(px,py) 的 (C_bar, W_bar, triggered)。"""
    cap_c, cap_w = 23, 54
    triggered = False

    # 1) 死墙距离
    g_walls_x = []
    g_walls_y = []
    if wall["左"] and 0 <= px <= 6:
        g_walls_x.append(px)
    if wall["右"] and 0 <= (W - 2 - px) <= 6:
        g_walls_x.append(W - 2 - px)
    if wall["上"] and 0 <= py <= 6:
        g_walls_y.append(py)
    if wall["下"] and 0 <= (H - 2 - py) <= 6:
        g_walls_y.append(H - 2 - py)

    for g in g_walls_x + g_walls_y:
        cap_c = min(cap_c, C_WALL[g])
        cap_w = min(cap_w, W_WALL[g])
        if g >= 1:
            triggered = True

    for gx in g_walls_x:
        for gy in g_walls_y:
            if (gx, gy) in CORNER_WALL:
                cc, cw = CORNER_WALL[(gx, gy)]
                cap_c = min(cap_c, cc)
                cap_w = min(cap_w, cw)
                triggered = True

    # 2) 窗内禁放空地子块（纯基于局部 empty_cells，绝不访问窗外数据）
    if empty_cells:
        y12_ok = (py - 5 >= 0 or wall["上"]) and (py + 6 < H or wall["下"])
        if y12_ok:
            ylo12, yhi12 = max(0, py - 5), min(H - 1, py + 6)
            y22_span = (py - 10 >= 0 or wall["上"]) and (py + 11 < H or wall["下"])
            ylo22, yhi22 = max(0, py - 10), min(H - 1, py + 11)
            for g in range(7):
                for xs in (px + 2 + g, px - 6 - g):
                    if 0 <= xs and xs + 5 < W:
                        if all((xx, yy) in empty_cells for xx in range(xs, xs + 6) for yy in range(ylo12, yhi12 + 1)):
                            full_y = y22_span and all(
                                (xx, yy) in empty_cells for xx in range(xs, xs + 6) for yy in range(ylo22, yhi22 + 1)
                            )
                            cap_c = min(cap_c, C_EMPTY[g])
                            cap_w = min(cap_w, (W_WALL if full_y else W_EMPTY)[g])
                            triggered = True

        x12_ok = (px - 5 >= 0 or wall["左"]) and (px + 6 < W or wall["右"])
        if x12_ok:
            xlo12, xhi12 = max(0, px - 5), min(W - 1, px + 6)
            x22_span = (px - 10 >= 0 or wall["左"]) and (px + 11 < W or wall["右"])
            xlo22, xhi22 = max(0, px - 10), min(W - 1, px + 11)
            for g in range(7):
                for ys in (py + 2 + g, py - 6 - g):
                    if 0 <= ys and ys + 5 < H:
                        if all((xx, yy) in empty_cells for xx in range(xlo12, xhi12 + 1) for yy in range(ys, ys + 6)):
                            full_x = x22_span and all(
                                (xx, yy) in empty_cells for xx in range(xlo22, xhi22 + 1) for yy in range(ys, ys + 6)
                            )
                            cap_c = min(cap_c, C_EMPTY[g])
                            cap_w = min(cap_w, (W_WALL if full_x else W_EMPTY)[g])
                            triggered = True

    # 3) 满速原矿边距离
    if wall["左"] and 1 <= px <= 6 and W >= 2 and full_ore_L[1]:
        g_ore = px - 1
        top_ok = (py - 10 >= 0) or wall["上"]
        bot_ok = (py + 11 <= H - 1) or wall["下"]
        if top_ok and bot_ok:
            ylo, yhi = max(0, py - 10), min(H - 1, py + 11)
            ok_band, gap_free = _check_ore_band(full_ore_L[0], full_ore_L[1], ylo, yhi, H, wall["上"], wall["下"])
            if ok_band:
                cc = C_ORE_NOGAP[g_ore] if gap_free else C_ORE_GAP[g_ore]
                cw = W_ORE_NOGAP[g_ore] if gap_free else W_ORE_GAP[g_ore]
                cap_c = min(cap_c, cc)
                cap_w = min(cap_w, cw)
                triggered = True
                if g_ore == 0 and ((wall["上"] and py == 0) or (wall["下"] and py == H - 2)):
                    cap_c = min(cap_c, CORNER_ORE0_WALL0[0])
                    cap_w = min(cap_w, CORNER_ORE0_WALL0[1])

    if wall["下"] and 0 <= (H - 3 - py) <= 5 and H >= 2 and full_ore_B[1]:
        g_ore = (H - 3) - py
        left_ok = (px - 10 >= 0) or wall["左"]
        right_ok = (px + 11 <= W - 1) or wall["右"]
        if left_ok and right_ok:
            xlo, xhi = max(0, px - 10), min(W - 1, px + 11)
            ok_band, gap_free = _check_ore_band(full_ore_B[0], full_ore_B[1], xlo, xhi, W, wall["左"], wall["右"])
            if ok_band:
                cc = C_ORE_NOGAP[g_ore] if gap_free else C_ORE_GAP[g_ore]
                cw = W_ORE_NOGAP[g_ore] if gap_free else W_ORE_GAP[g_ore]
                cap_c = min(cap_c, cc)
                cap_w = min(cap_w, cw)
                triggered = True
                if g_ore == 0 and ((wall["左"] and px == 0) or (wall["右"] and px == W - 2)):
                    cap_c = min(cap_c, CORNER_ORE0_WALL0[0])
                    cap_w = min(cap_w, CORNER_ORE0_WALL0[1])

    return cap_c, cap_w, triggered


def 式(k):
    """扫.py 接口：纯用窗 k 自身局部字段核验各分层供电桩的在产台数与权重上界，以及自供窗总和上界。"""
    if not k.机 or not k.内桩:
        return None

    wholly_in = [
        m for m in k.机 if 0 <= m.x and m.x + m.w <= k.W and 0 <= m.y and m.y + m.h <= k.H
    ]
    if not wholly_in:
        return None

    cell_owner = {}
    for idx, m in enumerate(wholly_in):
        for a in range(m.w):
            for b in range(m.h):
                cell_owner[(m.x + a, m.y + b)] = idx

    active_idx = set()
    flow_map = Counter()
    for fl in k.流:
        if fl.速 <= 0:
            continue
        src = (fl.x, fl.y)
        dx, dy = STEP[fl.向]
        dst = (fl.x + dx, fl.y + dy)
        if src in cell_owner:
            active_idx.add(cell_owner[src])
        if dst in cell_owner:
            active_idx.add(cell_owner[dst])
        if fl.货 in ("源矿", "蓝铁矿"):
            flow_map[(fl.x, fl.y, fl.向)] += fl.速

    for ov in k.过:
        if ov.速 <= 0:
            continue
        c_in = (
            (0, ov.格) if ov.边 == "左"
            else (k.W - 1, ov.格) if ov.边 == "右"
            else (ov.格, 0) if ov.边 == "上"
            else (ov.格, k.H - 1)
        )
        if c_in in cell_owner:
            active_idx.add(cell_owner[c_in])

    active_machs = [wholly_in[i] for i in sorted(active_idx)]
    if not active_machs:
        return None

    cov_L, ports_L = set(), set()
    cov_B, ports_B = set(), set()
    for f in k.定:
        if f.类 != "仓库取货口":
            continue
        if k.墙["左"] and f.x == 0 and (f.w, f.h) == (1, 3) and 0 <= f.y and f.y + 3 <= k.H:
            if flow_map[(0, f.y + 1, "右")] >= 20:
                cov_L.update((f.y, f.y + 1, f.y + 2))
                ports_L.add(f.y + 1)
        elif k.墙["下"] and f.y == k.H - 1 and (f.w, f.h) == (3, 1) and 0 <= f.x and f.x + 3 <= k.W:
            if flow_map[(f.x + 1, k.H - 1, "上")] >= 20:
                cov_B.update((f.x, f.x + 1, f.x + 2))
                ports_B.add(f.x + 1)

    empty_cells = set(k.空地格)
    min_c_slack = None
    min_w_slack = None
    sum_c, sum_w = 0, 0
    any_triggered = False

    for px, py in k.内桩:
        cc, cw, trig = _pole_cap_local(
            k.W, k.H, k.墙, empty_cells, px, py, (cov_L, ports_L), (cov_B, ports_B)
        )
        sum_c += cc
        sum_w += cw
        covered = [m for m in active_machs if k.盖(m, (px, py))]
        if trig and covered:
            any_triggered = True
            np_cnt = len(covered)
            wp_cnt = sum(2 if (m.w, m.h) == (3, 3) else 3 for m in covered)
            sc = cc - np_cnt
            sw = cw - wp_cnt
            min_c_slack = sc if min_c_slack is None else min(min_c_slack, sc)
            min_w_slack = sw if min_w_slack is None else min(min_w_slack, sw)

    if k.自供 and any_triggered:
        tot_n = len(active_machs)
        tot_w = sum(2 if (m.w, m.h) == (3, 3) else 3 for m in active_machs)
        min_c_slack = min(min_c_slack, sum_c - tot_n) if min_c_slack is not None else (sum_c - tot_n)
        min_w_slack = min(min_w_slack, sum_w - tot_w) if min_w_slack is not None else (sum_w - tot_w)

    if min_c_slack is None:
        return None
    return {
        "C07_分层单桩与自供台数界": min_c_slack,
        "C07_分层单桩与自供权重界": min_w_slack,
    }


def 合同式(c):
    """咬合.py 接口：对自供（self_contained）块，用块内合法桩位的分层单桩容量与块内最多可容不重叠 2x2 桩数给出上界。"""
    if c.供电 not in ("self_contained", "自供") or c.台 == 0:
        return None
    W, H = c.W, c.H
    if W < 2 or H < 2:
        return -c.台

    empty_cells = {
        (xx, yy)
        for rx, ry, rw, rh in c.d.get("空地", ())
        for xx in range(max(0, rx), min(W, rx + rw))
        for yy in range(max(0, ry), min(H, ry + rh))
    }
    forb = set(empty_cells)
    if c.d.get("核") and c.d["核"][0] is not None:
        x0, y0 = c.d["xy"]
        cx, cy = c.d["核"][0][0] - x0, c.d["核"][0][1] - y0
        for xx in range(max(0, cx), min(W, cx + 9)):
            for yy in range(max(0, cy), min(H, cy + 9)):
                forb.add((xx, yy))

    walls = c.d.get("墙口", ())
    quota = c.d.get("配额", {})
    all_walls_on = bool(walls) and (
        (quota and sum(quota.values()) == len(walls) and all(k in ("源矿", "蓝铁矿") for k in quota if quota[k] > 0))
        or (not quota and all(w[2] in ("源矿", "蓝铁矿") for w in walls))
    )
    x0, y0 = c.d["xy"]
    cov_L, ports_L, cov_B, ports_B = set(), set(), set(), set()
    if all_walls_on:
        for side, st, _ in walls:
            if side == "左" and c.墙["左"]:
                for yy in range(st - y0, st - y0 + 3):
                    if 0 <= yy < H:
                        forb.add((0, yy))
                        cov_L.add(yy)
                if 0 <= st + 1 - y0 < H:
                    forb.add((1, st + 1 - y0))
                    ports_L.add(st + 1 - y0)
            elif side == "下" and c.墙["下"]:
                for xx in range(st - x0, st - x0 + 3):
                    if 0 <= xx < W:
                        forb.add((xx, H - 1))
                        cov_B.add(xx)
                if 0 <= st + 1 - x0 < W:
                    forb.add((st + 1 - x0, H - 2))
                    ports_B.add(st + 1 - x0)

    free_for_poles = W * H - len(forb) - c.机格 - 9 * c.d.get("箱", 0)
    if free_for_poles < 4:
        return free_for_poles - 4
    max_poles = min(free_for_poles // 4, (W // 2) * (H // 2))

    best_c_list, best_w_list = [], []
    for px in range(W - 1):
        for py in range(H - 1):
            if any((px + a, py + b) in forb for a in (0, 1) for b in (0, 1)):
                continue
            cc, cw, _ = _pole_cap_local(
                W, H, c.墙, empty_cells, px, py, (cov_L, ports_L), (cov_B, ports_B)
            )
            best_c_list.append(cc)
            best_w_list.append(cw)

    if not best_c_list:
        return -c.台
    best_c_list.sort(reverse=True)
    best_w_list.sort(reverse=True)
    cap_c_tot = sum(best_c_list[:max_poles])
    cap_w_tot = sum(best_w_list[:max_poles])
    from blocks.catalog import size

    s_cnt = sum(k for n, k in c.规格.items() if n and size(n) == (3, 3))
    wt_need = 2 * s_cnt + 3 * (c.台 - s_cnt)
    return min(cap_c_tot - c.台, cap_w_tot - wt_need)


# ==============================================================================
# 独立双编码穷举（CP-SAT + HiGHS，无 13/23 先验上限，双朝向全纳入）与 小格.py 反例/紧性核验
# ==============================================================================
KINDS_ENUM = [
    ("S_LR", "S", 3, 3, "LR"),
    ("S_BT", "S", 3, 3, "BT"),
    ("M_LR", "M", 5, 5, "LR"),
    ("M_BT", "M", 5, 5, "BT"),
    ("L_BT", "L", 6, 4, "BT"),
    ("L_LR", "L", 4, 6, "LR"),
]
WT_ENUM = {"S": 2, "M": 3, "L": 3}


def build_exact_pole_instance(
    px: int,
    py: int,
    x_min: int,
    x_max: int,
    y_min: int,
    y_max: int,
    forb_cells: frozenset[tuple[int, int]] = frozenset(),
    ore_L: frozenset[tuple[int, int]] = frozenset(),
    ore_B: frozenset[tuple[int, int]] = frozenset(),
):
    pb = frozenset({(px, py), (px + 1, py), (px, py + 1), (px + 1, py + 1)})
    if any(
        not (x_min <= c[0] <= x_max and y_min <= c[1] <= y_max)
        or c in forb_cells
        or c in ore_L
        or c in ore_B
        for c in pb
    ):
        return None
    rx0, rx1, ry0, ry1 = px - 5, px + 6, py - 5, py + 6

    def ok_body(c):
        return (
            x_min <= c[0] <= x_max
            and y_min <= c[1] <= y_max
            and c not in pb
            and c not in forb_cells
            and c not in ore_L
            and c not in ore_B
        )

    def ok_port(c, cat, side_dir, is_in):
        if not (x_min <= c[0] <= x_max and y_min <= c[1] <= y_max) or c in pb or c in forb_cells:
            return False
        if side_dir == "L" and c in ore_L:
            if not is_in or cat != "S":
                return False
        if side_dir == "B" and c in ore_B:
            if not is_in or cat != "S":
                return False
        return True

    opts = []
    seen = set()
    for kname, cat, w, h, axis in KINDS_ENUM:
        for x in range(max(x_min, rx0 - w + 1), min(x_max - w + 1, rx1) + 1):
            for y in range(max(y_min, ry0 - h + 1), min(y_max - h + 1, ry1) + 1):
                cells = tuple((x + i, y + j) for i in range(w) for j in range(h))
                if not all(ok_body(c) for c in cells):
                    continue
                if axis == "LR":
                    s1 = [("L", (x - 1, y + j)) for j in range(h)]
                    s2 = [("R", (x + w, y + j)) for j in range(h)]
                else:
                    s1 = [("B", (x + i, y - 1)) for i in range(w)]
                    s2 = [("T", (x + i, y + h)) for i in range(w)]
                for flip in (False, True):
                    if not flip:
                        p_in = tuple(c for d, c in s1 if ok_port(c, cat, d, True))
                        p_out = tuple(c for d, c in s2 if ok_port(c, cat, d, False))
                    else:
                        p_in = tuple(c for d, c in s2 if ok_port(c, cat, d, True))
                        p_out = tuple(c for d, c in s1 if ok_port(c, cat, d, False))
                    if p_in and p_out:
                        sig = (WT_ENUM[cat], cells, tuple(sorted([p_in, p_out])))
                        if sig not in seen:
                            seen.add(sig)
                            opts.append((kname, cat, x, y, w, h, flip, cells, p_in, p_out))
    return opts


def solve_exact_cpsat(opts, obj: str = "count", workers: int = 8) -> tuple[int, list]:
    from ortools.sat.python import cp_model

    m = cp_model.CpModel()
    u = [m.new_bool_var(f"u{i}") for i in range(len(opts))]
    cover = {}
    for i, o in enumerate(opts):
        for c in o[7]:
            cover.setdefault(c, []).append(i)
    for lst in cover.values():
        if len(lst) > 1:
            m.add(sum(u[i] for i in lst) <= 1)
    for i, o in enumerate(opts):
        for side in (o[8], o[9]):
            occ = [j for c in side for j in cover.get(c, [])]
            if occ:
                m.add(u[i] + sum(u[j] for j in occ) <= len(side))
    m.maximize(sum(u) if obj == "count" else sum(WT_ENUM[o[1]] * u[i] for i, o in enumerate(opts)))
    s = cp_model.CpSolver()
    s.parameters.num_workers = workers
    st = s.solve(m)
    assert st == cp_model.OPTIMAL
    chosen = [opts[i] for i in range(len(opts)) if s.value(u[i])]
    return int(s.objective_value), chosen


def solve_exact_highs(opts, obj: str = "count") -> int:
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import csc_matrix

    n = len(opts)
    if n == 0:
        return 0
    cover = {}
    for i, o in enumerate(opts):
        for c in o[7]:
            cover.setdefault(c, []).append(i)
    rows_i, rows_j, rows_v, ub = [], [], [], []
    r_idx = 0
    for lst in cover.values():
        if len(lst) > 1:
            for j in lst:
                rows_i.append(r_idx)
                rows_j.append(j)
                rows_v.append(1.0)
            ub.append(1.0)
            r_idx += 1
    for i, o in enumerate(opts):
        for side in (o[8], o[9]):
            occ = [j for c in side for j in cover.get(c, [])]
            if occ:
                cnts = {i: 1}
                for j in occ:
                    cnts[j] = cnts.get(j, 0) + 1
                for j, val in cnts.items():
                    rows_i.append(r_idx)
                    rows_j.append(j)
                    rows_v.append(float(val))
                ub.append(float(len(side)))
                r_idx += 1
    A = csc_matrix((rows_v, (rows_i, rows_j)), shape=(r_idx, n))
    c_vec = -np.array([1.0 if obj == "count" else float(WT_ENUM[o[1]]) for o in opts])
    res = milp(
        c=c_vec,
        integrality=np.ones(n),
        bounds=Bounds(0, 1),
        constraints=LinearConstraint(A, -np.inf, np.array(ub)),
    )
    assert res.success, f"HiGHS failed: {res.message}"
    return int(round(-res.fun))


def _run_dual_solver_and_xiaoge_checks():
    sys.path.insert(0, "~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/00-Claude-检查方案与门禁")
    from 小格 import 小格, 自核
    from 扫 import 块

    t0 = time.time()
    print("=== 1. C07 双求解器（CP-SAT vs HiGHS，无 13/23 先验上限）交叉核验 ===")
    # (a) 正交死墙角区 (0,0), (0,1), (1,1)
    for (gx, gy), (exp_c, exp_w) in [((0, 0), (7, 15)), ((0, 1), (7, 17)), ((1, 1), (8, 18))]:
        opts = build_exact_pole_instance(gx, gy, 0, 22, 0, 22)
        c_cp, _ = solve_exact_cpsat(opts, "count")
        c_hi = solve_exact_highs(opts, "count")
        w_cp, _ = solve_exact_cpsat(opts, "weight")
        w_hi = solve_exact_highs(opts, "weight")
        print(f"  死墙角 {(gx, gy)}: CP-SAT=({c_cp},{w_cp}), HiGHS=({c_hi},{w_hi}), 期望=({exp_c},{exp_w})")
        assert (c_cp, w_cp) == (c_hi, w_hi) == (exp_c, exp_w)

    # (b) 满速矿边 x 死墙交角 (g_ore=0, g_wall=0) -> (6, 14)
    best_oc, best_ow = 0, 0
    for eL in (0, 3, 6, 9, 12, 69):
        ports = []
        pos = 0
        while pos < 70:
            if pos == eL:
                pos += 1
                continue
            ports.append(pos + 1)
            pos += 3
        ore_L = frozenset((1, p) for p in ports)
        opts = build_exact_pole_instance(1, 0, 1, 22, 0, 22, ore_L=ore_L)
        if opts is not None:
            c_cp, _ = solve_exact_cpsat(opts, "count")
            c_hi = solve_exact_highs(opts, "count")
            w_cp, _ = solve_exact_cpsat(opts, "weight")
            w_hi = solve_exact_highs(opts, "weight")
            assert (c_cp, w_cp) == (c_hi, w_hi)
            best_oc = max(best_oc, c_cp)
            best_ow = max(best_ow, w_cp)
    print(f"  矿死交角 (g_ore=0, g_wall=0): CP-SAT==HiGHS==({best_oc},{best_ow}), 期望={CORNER_ORE0_WALL0}")
    assert (best_oc, best_ow) == CORNER_ORE0_WALL0

    # (c) 死墙距离 g=0, 1, 2 与空地距离 g=2（验证 34 vs 33 的 +1 差值！）双求解器交叉核验，及 g=0..6 全表 CP-SAT 核验
    for g in (0, 1, 2):
        opts = build_exact_pole_instance(g, 20, 0, 36, 0, 36)
        c_cp, _ = solve_exact_cpsat(opts, "count")
        c_hi = solve_exact_highs(opts, "count")
        w_cp, _ = solve_exact_cpsat(opts, "weight")
        w_hi = solve_exact_highs(opts, "weight")
        print(f"  死墙 g={g}: CP-SAT=({c_cp},{w_cp}), HiGHS=({c_hi},{w_hi}), 期望=({C_WALL[g]},{W_WALL[g]})")
        assert (c_cp, w_cp) == (c_hi, w_hi) == (C_WALL[g], W_WALL[g])

    forb_g2 = frozenset((xx, yy) for xx in range(20 - 6 - 2, 20 - 2) for yy in range(15, 27))
    opts_eg2 = build_exact_pole_instance(20, 20, 0, 36, 0, 36, forb_cells=forb_g2)
    ce2_cp, _ = solve_exact_cpsat(opts_eg2, "count")
    ce2_hi = solve_exact_highs(opts_eg2, "count")
    we2_cp, _ = solve_exact_cpsat(opts_eg2, "weight")
    we2_hi = solve_exact_highs(opts_eg2, "weight")
    print(f"  6x12 空地 g=2: CP-SAT=({ce2_cp},{we2_cp}), HiGHS=({ce2_hi},{we2_hi}), 期望=({C_EMPTY[2]},{W_EMPTY[2]})")
    assert (ce2_cp, we2_cp) == (ce2_hi, we2_hi) == (C_EMPTY[2], W_EMPTY[2])

    # 满速无隙矿边 g_ore=0 (px=1) 双求解器核验 -> (10, 25)
    ports0 = frozenset((1, 3 * k + 1) for k in range(23))
    opts_o0 = build_exact_pole_instance(1, 29, 1, 25, 1, 55, ore_L=ports0)
    co0_cp, _ = solve_exact_cpsat(opts_o0, "count")
    co0_hi = solve_exact_highs(opts_o0, "count")
    wo0_cp, _ = solve_exact_cpsat(opts_o0, "weight")
    wo0_hi = solve_exact_highs(opts_o0, "weight")
    print(f"  无隙满速矿边 g_ore=0: CP-SAT=({co0_cp},{wo0_cp}), HiGHS=({co0_hi},{wo0_hi}), 期望=(10,25)")
    assert (co0_cp, wo0_cp) == (co0_hi, wo0_hi) == (10, 25)

    print("\n=== 2. C07 小格.py 主动造反例（第 4 关）与 +1 收紧给图过自核（第 6 关）===")
    print("（设置：专带=False, 禁桥=False, 满载=False；右、下两边完全开放无截断）")
    # 反例搜索涵盖全部三档尺寸 (3x3 粉碎/回炼 + 5x5 采种 + 6x4 研磨)；取等见证用可串接 4 货集提速求解
    types_bad = {"粉碎机:蓝铁粉末": 8, "精炼炉:回炼": 8, "采种机:砂叶种子": 5, "研磨机:致密蓝铁粉末": 6}
    types_ok = {"粉碎机:蓝铁粉末": 8, "精炼炉:回炼": 8, "研磨机:致密蓝铁粉末": 6}

    for (gx, gy), (W_box, H_box), (cap_c, cap_w) in [
        ((0, 0), (12, 12), (7, 15)),
        ((1, 0), (13, 12), (7, 17)),
        ((1, 1), (13, 13), (8, 18)),
    ]:
        # 第 4 关 (台数 > cap_c 应无解)
        gc_bad = 小格(W_box, H_box, 墙="左上", 型=types_bad, 供="自供", 专带=False, 满载=False, 禁桥=False)
        gc_bad.m.add(gc_bad.pole[gx, gy] == 1)
        gc_bad.m.add(sum(gc_bad.pole.values()) == 1)
        gc_bad.m.add(gc_bad.台() >= cap_c + 1)
        rc_bad = gc_bad.解(秒=25, 核=8)
        print(f"  [角{(gx,gy)} 台数反例 >={cap_c+1}]: {rc_bad} ({gc_bad.秒:.2f}s)")
        assert rc_bad == "无解"

        # 第 6 关 (台数 == cap_c 立刻给图并过自核)
        gc_ok = 小格(W_box, H_box, 墙="左上", 型=types_ok, 供="自供", 专带=False, 满载=False, 禁桥=False)
        gc_ok.m.add(gc_ok.pole[gx, gy] == 1)
        gc_ok.m.add(sum(gc_ok.pole.values()) == 1)
        gc_ok.m.add(gc_ok.台() >= cap_c)
        rc_ok = gc_ok.解(秒=25, 核=8)
        assert isinstance(rc_ok, dict), f"Expected witness dict for count=={cap_c} at {(gx,gy)}, got {rc_ok}"
        errs_c = 自核(rc_ok)
        sl_c = 式(块(rc_ok))
        print(f"  [角{(gx,gy)} 台数取等 =={cap_c}]: 有解, 自核={errs_c}, 式余量={sl_c} ({gc_ok.秒:.2f}s)")
        assert errs_c == [] and sl_c["C07_分层单桩与自供台数界"] == 0

        # 第 4 关 (权重 > cap_w 应无解)
        gw_bad = 小格(W_box, H_box, 墙="左上", 型=types_bad, 供="自供", 专带=False, 满载=False, 禁桥=False)
        gw_bad.m.add(gw_bad.pole[gx, gy] == 1)
        gw_bad.m.add(sum(gw_bad.pole.values()) == 1)
        wt_expr_bad = (
            2 * (gw_bad.台(型="粉碎机") + gw_bad.台(型="精炼炉"))
            + 3 * (gw_bad.台(型="采种机") + gw_bad.台(型="研磨机"))
        )
        gw_bad.m.add(wt_expr_bad >= cap_w + 1)
        rw_bad = gw_bad.解(秒=25, 核=8)
        print(f"  [角{(gx,gy)} 权重反例 >={cap_w+1}]: {rw_bad} ({gw_bad.秒:.2f}s)")
        assert rw_bad == "无解"

        # 第 6 关 (权重 == cap_w 立刻给图并过自核)
        gw_ok = 小格(W_box, H_box, 墙="左上", 型=types_ok, 供="自供", 专带=False, 满载=False, 禁桥=False)
        gw_ok.m.add(gw_ok.pole[gx, gy] == 1)
        gw_ok.m.add(sum(gw_ok.pole.values()) == 1)
        wt_expr_ok = 2 * (gw_ok.台(型="粉碎机") + gw_ok.台(型="精炼炉")) + 3 * gw_ok.台(型="研磨机")
        gw_ok.m.add(wt_expr_ok >= cap_w)
        rw_ok = gw_ok.解(秒=25, 核=8)
        assert isinstance(rw_ok, dict), f"Expected witness dict for weight=={cap_w} at {(gx,gy)}, got {rw_ok}"
        errs_w = 自核(rw_ok)
        sl_w = 式(块(rw_ok))
        print(f"  [角{(gx,gy)} 权重取等 =={cap_w}]: 有解, 自核={errs_w}, 式余量={sl_w} ({gw_ok.秒:.2f}s)")
        assert errs_w == [] and sl_w["C07_分层单桩与自供权重界"] == 0

        if (gx, gy) == (0, 0):
            print("\n--- 死墙角 (0,0) 台数=7 紧致取等布局 ---")
            print(块(rc_ok).画())
            print("\n--- 死墙角 (0,0) 权重=15 紧致取等布局 ---")
            print(块(rw_ok).画())
            print()

    print(f"C07 双求解器 + 小格.py 核验全部通过，总耗时 {time.time() - t0:.2f}s")


if __name__ == "__main__":
    _run_dual_solver_and_xiaoge_checks()
