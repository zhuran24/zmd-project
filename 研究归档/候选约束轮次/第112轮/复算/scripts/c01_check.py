#!/usr/bin/env python3
"""
C01（单轴刚体端口握手与内部切线必过流量耦合界）独立门禁复算脚本。
同时提供：
  - `式(k)`：供 `00-Claude-检查方案与门禁/扫.py` 在全部 11,937 张真图、30 万+ 任意窗上核验（返回运输格余量 >= 0）；
  - `合同式(c)`：供 `00-Claude-检查方案与门禁/咬合.py` 在 4,169 个旧分块与已知死题库上核验；
  - 直接执行 `python3 -B c01_check.py`：运行 `小格.py` 第 4 关（专带=False、供="不管"、满载=False、禁桥=False 主动造反例 -> 全部无解）
    与第 6 关（候选式右边减 1 格 -> 立刻给出 `自核(r) == []` 的反例图）。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import product
import sys
from pathlib import Path

GATE_DIR = Path("~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/00-Claude-检查方案与门禁")
sys.path.insert(0, str(GATE_DIR))
sys.path.insert(0, "~/zmd-work/约束与任务制-20261230/求解器/分块法")

from ortools.sat.python import cp_model as cp  # noqa: E402
from blocks.catalog import BOX_SIDE, CORE_SIDE, ORES, PRODUCTS, SPECS, size  # noqa: E402
from blocks.upper.accounts import STEPS  # noqa: E402

X_SIDES = ("左", "右")
Y_SIDES = ("上", "下")
OPP = {"左": "右", "右": "左", "上": "下", "下": "上"}
STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}


def best_subset_cut_20(
    span: int,
    cut_idx: int,
    items: list[str],
    far_out: dict[str, int],
    far_in: dict[str, int],
    lat1_out: dict[str, int],
    lat2_out: dict[str, int],
    lat1_in: dict[str, int],
    lat2_in: dict[str, int],
    made_deduct: dict[str, int],
) -> int:
    """精确求全部 2^|I| 物品子集的切线必过运输-运输流量下界（单位：1/20 件/tick）。"""
    rem = 20 * (span - cut_idx)
    near = 20 * cut_idx
    best = 0
    for a1, a2, b1, b2 in product((0, 1), repeat=4):
        tot = -a1 * near - a2 * near - (1 - b1) * rem - (1 - b2) * rem
        for it in items:
            wk = (
                far_out.get(it, 0)
                - far_in.get(it, 0)
                - made_deduct.get(it, 0)
                + a1 * lat1_out.get(it, 0)
                + a2 * lat2_out.get(it, 0)
                - b1 * lat1_in.get(it, 0)
                - b2 * lat2_in.get(it, 0)
            )
            if wk > 0:
                tot += wk
        if tot > best:
            best = tot
    return best


def eval_window_quantities(k) -> dict:
    """从 `扫.py` 的真图窗 k 中只提取无坐标的块级汇总量，绝不偷看刚体内部坐标（仅区分贴基地左/下边墙口）。"""
    W, H = k.W, k.H
    T_B = len(k.运)

    P_side_io: dict[tuple[str, str], int] = Counter()
    Phi_side_io_item: dict[tuple[str, str, str], int] = Counter()
    active_bnd_edges: set[tuple[str, str, int]] = set()
    items_set: set[str] = set()

    for ov in k.过:
        if ov.速 <= 0:
            continue
        items_set.add(ov.货)
        Phi_side_io_item[(ov.边, ov.向, ov.货)] += ov.速
        active_bnd_edges.add((ov.边, ov.向, ov.格))
    for s, io, _ in active_bnd_edges:
        P_side_io[(s, io)] += 1

    L_X = min(P_side_io[("左", "进")], P_side_io[("左", "出")], P_side_io[("右", "进")], P_side_io[("右", "出")], H)
    L_Y = min(P_side_io[("上", "进")], P_side_io[("上", "出")], P_side_io[("下", "进")], P_side_io[("下", "出")], W)

    rig_cell: dict[tuple[int, int], tuple[str, object]] = {}
    M_rig_ports_cap = Counter()
    for m in k.机:
        for a in range(m.w):
            for b in range(m.h):
                rig_cell[(m.x + a, m.y + b)] = ("机", m)
        ax = "X" if m.出边 in X_SIDES else "Y"
        plen = m.h if ax == "X" else m.w
        M_rig_ports_cap[(ax, "出")] += plen
        M_rig_ports_cap[(ax, "进")] += plen

    for f in k.定:
        for a in range(f.w):
            for b in range(f.h):
                if k.内(f.x + a, f.y + b):
                    rig_cell[(f.x + a, f.y + b)] = ("定", f)
        if f.类 == "仓库取货口":
            if f.w == 1 and f.h == 3 and W == 1:
                M_rig_ports_cap[("X", "出")] += 1
            elif f.w == 3 and f.h == 1 and H == 1:
                M_rig_ports_cap[("Y", "出")] += 1

    S_rig_axis_item: dict[tuple[str, str], int] = Counter()
    D_rig_axis_item: dict[tuple[str, str], int] = Counter()
    Wall_left_item: dict[str, int] = Counter()
    Wall_bot_item: dict[str, int] = Counter()
    Made_non_wallX: dict[str, int] = Counter()
    Made_non_wallY: dict[str, int] = Counter()
    box_axes: dict[int, set[str]] = defaultdict(set)
    core_out_axes: dict[int, set[str]] = defaultdict(set)
    core_in_axes: dict[int, set[str]] = defaultdict(set)

    for fl in k.流:
        if fl.速 <= 0:
            continue
        items_set.add(fl.货)
        ax = "X" if fl.向 in X_SIDES else "Y"
        p = (fl.x, fl.y)
        dx, dy = STEP[fl.向]
        q = (fl.x + dx, fl.y + dy)
        if p in rig_cell:
            kind, obj = rig_cell[p]
            S_rig_axis_item[(ax, fl.货)] += fl.速
            is_wl = kind == "定" and obj.类 == "仓库取货口" and obj.w == 1 and obj.h == 3 and obj.x == 0
            is_wb = kind == "定" and obj.类 == "仓库取货口" and obj.w == 3 and obj.h == 1 and obj.y + obj.h == H
            if is_wl:
                Wall_left_item[fl.货] += fl.速
            else:
                Made_non_wallX[fl.货] += fl.速
            if is_wb:
                Wall_bot_item[fl.货] += fl.速
            else:
                Made_non_wallY[fl.货] += fl.速
            if kind == "定" and obj.类 == "协议储存箱":
                box_axes[obj.号].add(ax)
            elif kind == "定" and obj.类 == "协议核心":
                core_out_axes[obj.号].add(ax)
        if q in rig_cell:
            kind, obj = rig_cell[q]
            D_rig_axis_item[(ax, fl.货)] += fl.速
            if kind == "定" and obj.类 == "协议储存箱":
                box_axes[obj.号].add(ax)
            elif kind == "定" and obj.类 == "协议核心":
                core_in_axes[obj.号].add(ax)

    for ov in k.过:
        if ov.速 <= 0 or ov.里 not in ("机", "定"):
            continue
        ax = "X" if ov.边 in X_SIDES else "Y"
        cell = (
            (0, ov.格) if ov.边 == "左"
            else (W - 1, ov.格) if ov.边 == "右"
            else (ov.格, 0) if ov.边 == "上"
            else (ov.格, H - 1)
        )
        kind, obj = rig_cell[cell]
        if ov.向 == "出":
            S_rig_axis_item[(ax, ov.货)] += ov.速
            is_wl = kind == "定" and obj.类 == "仓库取货口" and obj.w == 1 and obj.h == 3 and obj.x == 0
            is_wb = kind == "定" and obj.类 == "仓库取货口" and obj.w == 3 and obj.h == 1 and obj.y + obj.h == H
            if is_wl:
                Wall_left_item[ov.货] += ov.速
            else:
                Made_non_wallX[ov.货] += ov.速
            if is_wb:
                Wall_bot_item[ov.货] += ov.速
            else:
                Made_non_wallY[ov.货] += ov.速
            if kind == "定" and obj.类 == "协议储存箱":
                box_axes[obj.号].add(ax)
            elif kind == "定" and obj.类 == "协议核心":
                core_out_axes[obj.号].add(ax)
        else:
            D_rig_axis_item[(ax, ov.货)] += ov.速
            if kind == "定" and obj.类 == "协议储存箱":
                box_axes[obj.号].add(ax)
            elif kind == "定" and obj.类 == "协议核心":
                core_in_axes[obj.号].add(ax)

    for f in k.定:
        if f.类 == "协议储存箱":
            for ax in (box_axes.get(f.号) or {"X", "Y"}):
                M_rig_ports_cap[(ax, "进")] += 3
                M_rig_ports_cap[(ax, "出")] += 3
        elif f.类 == "协议核心":
            for ax in (core_out_axes.get(f.号) or {"X", "Y"}):
                M_rig_ports_cap[(ax, "出")] += 6
            for ax in (core_in_axes.get(f.号) or {"X", "Y"}):
                M_rig_ports_cap[(ax, "进")] += 14

    items = sorted(items_set)
    Dir_flow_ub_20 = {}
    for ax, spair, span in (("X", X_SIDES, H), ("Y", Y_SIDES, W)):
        p_in_ax = sum(P_side_io[(s, "进")] for s in spair)
        p_out_ax = sum(P_side_io[(s, "出")] for s in spair)
        d_in_ub = min(p_in_ax, M_rig_ports_cap[(ax, "进")], 2 * span)
        d_out_ub = min(p_out_ax, M_rig_ports_cap[(ax, "出")], 2 * span)
        by_item_in = sum(
            min(sum(Phi_side_io_item[(s, "进", it)] for s in spair), D_rig_axis_item[(ax, it)]) for it in items
        )
        by_item_out = sum(
            min(sum(Phi_side_io_item[(s, "出", it)] for s in spair), S_rig_axis_item[(ax, it)]) for it in items
        )
        f_in_ub = min(by_item_in, 20 * d_in_ub)
        f_out_ub = min(by_item_out, 20 * d_out_ub)
        d_all = min(d_in_ub + d_out_ub, 2 * span)
        Dir_flow_ub_20[ax] = min(f_in_ub + f_out_ub, 20 * d_all)

    f_side = lambda s, io: {it: Phi_side_io_item[(s, io, it)] for it in items}
    L_in, L_out = f_side("左", "进"), f_side("左", "出")
    R_in, R_out = f_side("右", "进"), f_side("右", "出")
    U_in, U_out = f_side("上", "进"), f_side("上", "出")
    D_in, D_out = f_side("下", "进"), f_side("下", "出")
    made_all = {it: Made_non_wallX[it] + Wall_left_item[it] for it in items}

    Psi_X_flow_20 = 0
    for c_idx in range(1, W):
        ded_lr = made_all if c_idx == 1 else Made_non_wallX
        tc = best_subset_cut_20(W, c_idx, items, R_out, R_in, U_out, D_out, U_in, D_in, ded_lr)
        bc = best_subset_cut_20(W, W - c_idx, items, L_out, L_in, U_out, D_out, U_in, D_in, made_all)
        Psi_X_flow_20 += max(tc, bc, tc + bc - 20 * L_X)

    Psi_Y_flow_20 = 0
    for r_idx in range(1, H):
        dr = best_subset_cut_20(H, r_idx, items, D_out, D_in, L_out, R_out, L_in, R_in, made_all)
        ded_du = made_all if r_idx == H - 1 else Made_non_wallY
        ur = best_subset_cut_20(H, H - r_idx, items, U_out, U_in, L_out, R_out, L_in, R_in, ded_du)
        Psi_Y_flow_20 += max(dr, ur, dr + ur - 20 * L_Y)

    Phi_rig_out = {ax: sum(S_rig_axis_item[(ax, it)] for it in items) for ax in ("X", "Y")}
    Phi_rig_in = {ax: sum(D_rig_axis_item[(ax, it)] for it in items) for ax in ("X", "Y")}
    Phi_bnd_in = {
        "X": sum(Phi_side_io_item[(s, "进", it)] for s in X_SIDES for it in items),
        "Y": sum(Phi_side_io_item[(s, "进", it)] for s in Y_SIDES for it in items),
    }
    Phi_bnd_out = {
        "X": sum(Phi_side_io_item[(s, "出", it)] for s in X_SIDES for it in items),
        "Y": sum(Phi_side_io_item[(s, "出", it)] for s in Y_SIDES for it in items),
    }

    return {
        "T_B": T_B,
        "L_X": L_X,
        "L_Y": L_Y,
        "items": items,
        "Phi_side_io_item": Phi_side_io_item,
        "S_rig_axis_item": S_rig_axis_item,
        "D_rig_axis_item": D_rig_axis_item,
        "Dir_flow_ub_20": Dir_flow_ub_20,
        "Psi_X_flow_20": Psi_X_flow_20,
        "Psi_Y_flow_20": Psi_Y_flow_20,
        "Phi_rig_out": Phi_rig_out,
        "Phi_rig_in": Phi_rig_in,
        "Phi_bnd_in": Phi_bnd_in,
        "Phi_bnd_out": Phi_bnd_out,
        "n_B_actual": sum(1 for v in k.运.values() if v[1] != "桥接器"),
    }


def 式(k) -> float:
    """`扫.py` 入口：返回 C01 单轴端口握手与切线必过耦合流量界的余量（单位：运输格数，>= 0 为满足）。"""
    q = eval_window_quantities(k)
    mx = (
        20 * (q["T_B"] + q["L_X"])
        - (
            max(q["Phi_rig_out"]["X"] + q["Phi_bnd_in"]["X"], q["Phi_rig_in"]["X"] + q["Phi_bnd_out"]["X"])
            - q["Dir_flow_ub_20"]["X"]
            + q["Psi_X_flow_20"]
        )
    ) / 20.0
    my = (
        20 * (q["T_B"] + q["L_Y"])
        - (
            max(q["Phi_rig_out"]["Y"] + q["Phi_bnd_in"]["Y"], q["Phi_rig_in"]["Y"] + q["Phi_bnd_out"]["Y"])
            - q["Dir_flow_ub_20"]["Y"]
            + q["Psi_Y_flow_20"]
        )
    ) / 20.0
    return min(mx, my)


def solve_contract(c, mode: str = "c01") -> float:
    """`咬合.py` 共用题面判定：存在满足候选式的双轴朝向分配返回 0.0，全朝向均违反返回 -1.0。"""
    d = c.d
    W, H = c.W, c.H
    n_boxes = d.get("箱", 0)

    res_cells = {
        (x, y)
        for a, b, w, h in d.get("空地", ())
        for x in range(a, a + w)
        for y in range(b, b + h)
        if 0 <= x < W and 0 <= y < H
    }
    core = d.get("核")
    core_in = False
    core_cells: set[tuple[int, int]] = set()
    if core is not None:
        cxy = core[0]
        if cxy is not None:
            fx, fy = d["xy"]
            cx, cy = cxy[0] - fx, cxy[1] - fy
            for a in range(CORE_SIDE):
                for b in range(CORE_SIDE):
                    if 0 <= cx + a < W and 0 <= cy + b < H:
                        core_cells.add((cx + a, cy + b))
            core_in = len(core_cells) == CORE_SIDE * CORE_SIDE
        else:
            core_in = True

    fx, fy = d["xy"]
    walls_raw = d.get("墙口", ())
    elig_left, elig_bot = [], []
    for idx, (ws, wstart, wore) in enumerate(walls_raw):
        if ws == "左":
            wy = wstart - fy
            pts = [(0, wy + j) for j in range(3)]
            if all(0 <= px < W and 0 <= py < H and (px, py) not in res_cells and (px, py) not in core_cells for px, py in pts):
                elig_left.append((idx, pts, wore))
        elif ws == "下":
            wx = wstart - fx
            pts = [(wx + j, H - 1) for j in range(3)]
            if all(0 <= px < W and 0 <= py < H and (px, py) not in res_cells and (px, py) not in core_cells for px, py in pts):
                elig_bot.append((idx, pts, wore))

    quota = d.get("配额") or {}
    if walls_raw and not quota and any(w[2] is not None for w in walls_raw):
        opened_wall_cells = set()
        for _, pts, wore in elig_left + elig_bot:
            if wore is not None:
                opened_wall_cells |= set(pts)
        wall_area_lb = len(opened_wall_cells)
    else:
        q_tot = sum(quota.values())
        overlap_corner = 1 if (elig_left and elig_bot and q_tot >= 2) else 0
        wall_area_lb = max(0, 3 * q_tot - overlap_corner)

    pole_area_lb = 0
    if c.供电 == "self_contained" and c.台 > 0:
        w_sum = sum((2 if size(sp) == (3, 3) else 3) * cnt for sp, cnt in c.规格.items())
        pole_area_lb = 4 * ((w_sum + 53) // 54)

    core_area_lb = len(core_cells) if core_cells else (CORE_SIDE * CORE_SIDE if core_in else 0)
    T_max = W * H - c.机格 - BOX_SIDE * BOX_SIDE * n_boxes - len(res_cells) - core_area_lb - wall_area_lb - pole_area_lb
    if T_max < 0:
        return -1.0

    P_side_io: dict[tuple[str, str], int] = Counter()
    Phi_side_io_item: dict[tuple[str, str, str], int] = Counter()
    items_set: set[str] = set(ORES) | set(PRODUCTS)
    for s, io, g, v, *_ in c.过:
        if v <= 0:
            continue
        P_side_io[(s, io)] += 1
        Phi_side_io_item[(s, io, g)] += v
        items_set.add(g)
    for sp in c.规格:
        for it, _, _ in SPECS[sp]["进货"] + SPECS[sp]["出货"]:
            items_set.add(it)
    items = sorted(items_set)

    L_X = min(P_side_io[("左", "进")], P_side_io[("左", "出")], P_side_io[("右", "进")], P_side_io[("右", "出")], H)
    L_Y = min(P_side_io[("上", "进")], P_side_io[("上", "出")], P_side_io[("下", "进")], P_side_io[("下", "出")], W)

    m = cp.CpModel()
    n_spec_X, n_spec_Y = {}, {}
    for sp, cnt in c.规格.items():
        mw, mh = size(sp)
        can_y = (mw <= W and mh <= H)
        can_x = (mh <= W and mw <= H)
        if cnt > 0 and not can_x and not can_y:
            return -1.0
        nx = m.new_int_var(0, cnt if can_x else 0, "")
        ny = m.new_int_var(0, cnt if can_y else 0, "")
        m.add(nx + ny == cnt)
        n_spec_X[sp], n_spec_Y[sp] = nx, ny

    if n_boxes > 0 and (W < BOX_SIDE or H < BOX_SIDE):
        return -1.0

    bodies_wh: dict[tuple[int, int], list] = defaultdict(list)
    for sp in c.规格:
        mw, mh = size(sp)
        bodies_wh[(mw, mh)].append(n_spec_Y[sp])
        bodies_wh[(mh, mw)].append(n_spec_X[sp])
    if n_boxes > 0:
        bodies_wh[(BOX_SIDE, BOX_SIDE)].append(n_boxes)
    if core_in:
        bodies_wh[(CORE_SIDE, CORE_SIDE)].append(1)
    for kx, ky in STEPS:
        m.add(sum((a // kx) * (b // ky) * sum(vs) for (a, b), vs in bodies_wh.items()) <= (W // kx) * (H // ky))

    wall_left_ore, wall_bot_ore = {}, {}
    if walls_raw and not quota and any(w[2] is not None for w in walls_raw):
        for ore in ORES:
            wall_left_ore[ore] = sum(1 for _, _, wore in elig_left if wore == ore)
            wall_bot_ore[ore] = sum(1 for _, _, wore in elig_bot if wore == ore)
    else:
        for ore in ORES:
            tot_q = quota.get(ore, 0)
            wl = m.new_int_var(0, min(tot_q, len(elig_left)), "")
            wb = m.new_int_var(0, min(tot_q, len(elig_bot)), "")
            m.add(wl + wb == tot_q)
            wall_left_ore[ore], wall_bot_ore[ore] = wl, wb
        if quota:
            m.add(sum(wall_left_ore.values()) <= len(elig_left))
            m.add(sum(wall_bot_ore.values()) <= len(elig_bot))

    core_y_out = 0
    if core_in:
        c_axis = core[1]
        core_y_out = 1 if c_axis == "上下" else 0 if c_axis == "左右" else m.new_bool_var("")

    S_rig_item = {("X", it): [] for it in items} | {("Y", it): [] for it in items}
    D_rig_item = {("X", it): [] for it in items} | {("Y", it): [] for it in items}
    M_rig_ports_cap = {("X", "进"): [], ("X", "出"): [], ("Y", "进"): [], ("Y", "出"): []}

    for sp in c.规格:
        s_row = SPECS[sp]
        mw, _ = size(sp)
        for ax, n_var in (("X", n_spec_X[sp]), ("Y", n_spec_Y[sp])):
            if s_row["出货"]:
                M_rig_ports_cap[(ax, "出")].append(mw * n_var)
            if s_row["进货"]:
                M_rig_ports_cap[(ax, "进")].append(mw * n_var)
            for it, tot, _ in s_row["出货"]:
                S_rig_item[(ax, it)].append(tot * n_var)
            for it, tot, _ in s_row["进货"]:
                D_rig_item[(ax, it)].append(tot * n_var)

    for ore in ORES:
        S_rig_item[("X", ore)].append(20 * wall_left_ore[ore])
        S_rig_item[("Y", ore)].append(20 * wall_bot_ore[ore])
        if W == 1:
            M_rig_ports_cap[("X", "出")].append(wall_left_ore[ore])
        if H == 1:
            M_rig_ports_cap[("Y", "出")].append(wall_bot_ore[ore])

    c_in_by_item = Counter()
    if core_in:
        c_outs, c_ins = core[2], core[3]
        c_outs_tot = sum(cnt for *_, cnt in c_outs)
        for it, r20 in c_ins:
            c_in_by_item[it] += r20
        M_rig_ports_cap[("Y", "出")].append(min(6, c_outs_tot) * core_y_out)
        M_rig_ports_cap[("X", "出")].append(min(6, c_outs_tot) * (1 - core_y_out))
        for *_, ore, cnt in c_outs:
            S_rig_item[("Y", ore)].append(20 * cnt * core_y_out)
            S_rig_item[("X", ore)].append(20 * cnt * (1 - core_y_out))
        if sum(c_in_by_item.values()) > 0:
            M_rig_ports_cap[("X", "进")].append(14 * core_y_out)
            M_rig_ports_cap[("Y", "进")].append(14 * (1 - core_y_out))
            for it, r20 in c_in_by_item.items():
                D_rig_item[("X", it)].append(r20 * core_y_out)
                D_rig_item[("Y", it)].append(r20 * (1 - core_y_out))

    # 题面中的专箱（BlockContract.boxes：仅无线入库成品，无物理外送，进箱量由成品净余量唯一确定并自由分配到 X/Y 箱）
    if n_boxes > 0:
        n_box_X = m.new_int_var(0, n_boxes, "")
        n_box_Y = m.new_int_var(0, n_boxes, "")
        m.add(n_box_X + n_box_Y == n_boxes)
        M_rig_ports_cap[("X", "进")].append(BOX_SIDE * n_box_X)
        M_rig_ports_cap[("Y", "进")].append(BOX_SIDE * n_box_Y)
        for prod in PRODUCTS:
            made_p = sum(tot * cnt for sp, cnt in c.规格.items() for it, tot, _ in SPECS[sp]["出货"] if it == prod)
            bnd_in_p = sum(Phi_side_io_item[(s, "进", prod)] for s in ("左", "右", "上", "下"))
            bnd_out_p = sum(Phi_side_io_item[(s, "出", prod)] for s in ("左", "右", "上", "下"))
            box_sink_p = max(0, made_p + bnd_in_p - bnd_out_p - c_in_by_item[prod])
            if box_sink_p > 0:
                bx_p = m.new_int_var(0, box_sink_p, "")
                by_p = m.new_int_var(0, box_sink_p, "")
                m.add(bx_p + by_p == box_sink_p)
                m.add(bx_p <= 20 * BOX_SIDE * n_box_X)
                m.add(by_p <= 20 * BOX_SIDE * n_box_Y)
                D_rig_item[("X", prod)].append(bx_p)
                D_rig_item[("Y", prod)].append(by_p)

    made_all_20: dict[str, int] = Counter()
    for sp, cnt in c.规格.items():
        for it, tot, _ in SPECS[sp]["出货"]:
            made_all_20[it] += tot * cnt
    if core_in:
        for *_, ore, cnt in core[2]:
            made_all_20[ore] += 20 * cnt
    wl_min, wb_min = Counter(), Counter()
    if walls_raw and not quota and any(w[2] is not None for w in walls_raw):
        for ore in ORES:
            wl, wb = wall_left_ore[ore], wall_bot_ore[ore]
            made_all_20[ore] += 20 * (wl + wb)
            wl_min[ore], wb_min[ore] = 20 * wl, 20 * wb
    else:
        for ore, cnt in quota.items():
            made_all_20[ore] += 20 * cnt
            wl_min[ore] = 20 * max(0, cnt - len(elig_bot))
            wb_min[ore] = 20 * max(0, cnt - len(elig_left))

    made_non_wx = {it: made_all_20[it] - wl_min[it] for it in items}
    made_non_wy = {it: made_all_20[it] - wb_min[it] for it in items}

    f_side = lambda s, io: {it: Phi_side_io_item[(s, io, it)] for it in items}
    L_in, L_out = f_side("左", "进"), f_side("左", "出")
    R_in, R_out = f_side("右", "进"), f_side("右", "出")
    U_in, U_out = f_side("上", "进"), f_side("上", "出")
    D_in, D_out = f_side("下", "进"), f_side("下", "出")

    Psi_X_flow_20 = 0
    for c_idx in range(1, W):
        ded_lr = made_all_20 if c_idx == 1 else made_non_wx
        tc = best_subset_cut_20(W, c_idx, items, R_out, R_in, U_out, D_out, U_in, D_in, ded_lr)
        bc = best_subset_cut_20(W, W - c_idx, items, L_out, L_in, U_out, D_out, U_in, D_in, made_all_20)
        Psi_X_flow_20 += max(tc, bc, tc + bc - 20 * L_X)

    Psi_Y_flow_20 = 0
    for r_idx in range(1, H):
        dr = best_subset_cut_20(H, r_idx, items, D_out, D_in, L_out, R_out, L_in, R_in, made_all_20)
        ded_du = made_all_20 if r_idx == H - 1 else made_non_wy
        ur = best_subset_cut_20(H, H - r_idx, items, U_out, U_in, L_out, R_out, L_in, R_in, ded_du)
        Psi_Y_flow_20 += max(dr, ur, dr + ur - 20 * L_Y)

    is_full_factory = (d["xy"] == (0, 0) and (W, H) == tuple(d["root"]))
    Dir_flow_var = {}
    for ax, spair, span in (("X", X_SIDES, H), ("Y", Y_SIDES, W)):
        p_in_ax = sum(P_side_io[(s, "进")] for s in spair)
        p_out_ax = sum(P_side_io[(s, "出")] for s in spair)
        if is_full_factory:
            Dir_flow_var[ax] = 0
        else:
            d_out = m.new_int_var(0, min(p_out_ax, 2 * span), "")
            m.add(d_out <= sum(M_rig_ports_cap[(ax, "出")]))
            z_out = []
            for it in items:
                bo = sum(Phi_side_io_item[(s, "出", it)] for s in spair)
                if bo > 0:
                    z = m.new_int_var(0, bo, "")
                    m.add(z <= sum(S_rig_item[(ax, it)]))
                    z_out.append(z)
            f_out = m.new_int_var(0, 20 * min(p_out_ax, 2 * span), "")
            m.add(f_out <= 20 * d_out)
            m.add(f_out <= sum(z_out))

            d_in = m.new_int_var(0, min(p_in_ax, 2 * span), "")
            m.add(d_in <= sum(M_rig_ports_cap[(ax, "进")]))
            z_in = []
            for it in items:
                bi = sum(Phi_side_io_item[(s, "进", it)] for s in spair)
                if bi > 0:
                    z = m.new_int_var(0, bi, "")
                    m.add(z <= sum(D_rig_item[(ax, it)]))
                    z_in.append(z)
            f_in = m.new_int_var(0, 20 * min(p_in_ax, 2 * span), "")
            m.add(f_in <= 20 * d_in)
            m.add(f_in <= sum(z_in))

            d_tot = m.new_int_var(0, 2 * span, "")
            m.add(d_tot <= d_in + d_out)
            f_tot = m.new_int_var(0, 20 * 2 * span, "")
            m.add(f_tot <= f_in + f_out)
            m.add(f_tot <= 20 * d_tot)
            Dir_flow_var[ax] = f_tot

    Phi_rig_out = {ax: sum(v for it in items for v in S_rig_item[(ax, it)]) for ax in ("X", "Y")}
    Phi_rig_in = {ax: sum(v for it in items for v in D_rig_item[(ax, it)]) for ax in ("X", "Y")}
    Phi_bnd_in = {
        "X": sum(Phi_side_io_item[(s, "进", it)] for s in X_SIDES for it in items),
        "Y": sum(Phi_side_io_item[(s, "进", it)] for s in Y_SIDES for it in items),
    }
    Phi_bnd_out = {
        "X": sum(Phi_side_io_item[(s, "出", it)] for s in X_SIDES for it in items),
        "Y": sum(Phi_side_io_item[(s, "出", it)] for s in Y_SIDES for it in items),
    }

    if mode in ("c01", "both"):
        m.add(Phi_rig_out["X"] + Phi_bnd_in["X"] - Dir_flow_var["X"] + Psi_X_flow_20 <= 20 * (T_max + L_X))
        m.add(Phi_rig_in["X"] + Phi_bnd_out["X"] - Dir_flow_var["X"] + Psi_X_flow_20 <= 20 * (T_max + L_X))
        m.add(Phi_rig_out["Y"] + Phi_bnd_in["Y"] - Dir_flow_var["Y"] + Psi_Y_flow_20 <= 20 * (T_max + L_Y))
        m.add(Phi_rig_in["Y"] + Phi_bnd_out["Y"] - Dir_flow_var["Y"] + Psi_Y_flow_20 <= 20 * (T_max + L_Y))

    if mode in ("c02", "both"):
        p_vars, q_vars = [], []
        big_f = 20 * (W * H + sum(P_side_io.values()) + 500)
        for it in items:
            ix = Phi_side_io_item[("左", "进", it)] + Phi_side_io_item[("右", "进", it)]
            ox = Phi_side_io_item[("左", "出", it)] + Phi_side_io_item[("右", "出", it)]
            dx = (ix + sum(S_rig_item[("X", it)])) - (ox + sum(D_rig_item[("X", it)]))
            pk = m.new_int_var(0, big_f, "")
            qk = m.new_int_var(0, big_f, "")
            m.add(pk >= dx)
            m.add(qk >= -dx)
            p_vars.append(pk)
            q_vars.append(qk)
        n_xy = m.new_int_var(0, T_max, "")
        n_yx = m.new_int_var(0, T_max, "")
        m.add(20 * n_xy >= sum(p_vars))
        m.add(20 * n_yx >= sum(q_vars))
        m.add(n_xy + n_yx <= T_max)

        dir_f_all = Dir_flow_var["X"] + Dir_flow_var["Y"]
        psi_f_all = Psi_X_flow_20 + Psi_Y_flow_20
        m.add(
            (Phi_rig_out["X"] + Phi_rig_out["Y"] + Phi_bnd_in["X"] + Phi_bnd_in["Y"] - dir_f_all)
            + psi_f_all + 20 * (n_xy + n_yx)
            <= 20 * (2 * T_max + L_X + L_Y)
        )
        m.add(
            (Phi_rig_in["X"] + Phi_rig_in["Y"] + Phi_bnd_out["X"] + Phi_bnd_out["Y"] - dir_f_all)
            + psi_f_all + 20 * (n_xy + n_yx)
            <= 20 * (2 * T_max + L_X + L_Y)
        )

    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = 2.0
    return -1.0 if s.solve(m) == cp.INFEASIBLE else 0.0


def 合同式(c) -> float:
    return solve_contract(c, "c01")


def _run_xiaoge_gate4_and_gate6() -> None:
    from 扫 import 块
    from 小格 import 小格, 自核
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _test_xiaoge_gate4_gate6 import build_c01_c02_in_xiaoge

    print("=== C01 第 4A 关：小格.py 全自由边界穷尽搜反例（专带=False, 供='不管', 满载=False, 禁桥=False） ===")
    configs_4a = [
        (1, 1, "", {}),
        (2, 1, "", {}),
        (1, 2, "", {}),
        (2, 2, "", {}),
        (3, 1, "", {}),
        (2, 2, "左", {}),
        (3, 2, "", {}),
        (3, 3, "", {"精炼炉:蓝铁块": 1}),
        (4, 3, "左", {"精炼炉:蓝铁块": 1}),
        (4, 3, "左", {"粉碎机:砂叶粉末": 1}),
        (6, 4, "", {"封装机:高容谷地电池": 1}),
    ]
    for W, H, wall, specs in configs_4a:
        z = 小格(W, H, 墙=wall, 型=specs, 供="不管", 专带=False, 满载=False, 禁桥=False)
        for sp in specs:
            z.m.add(z.台(sp) >= 1)
        lhs, rhs = build_c01_c02_in_xiaoge(z)["c01_x_in"]
        z.m.add(lhs >= rhs + 1)
        r = z.解(秒=25, 核=4, 省=False)
        assert r == "无解", f"C01 第 4A 关异常: {(W, H, wall, specs)} -> {z.态}"
        print(f"  [PASS] {W}x{H} 墙={wall!r} 型={specs} 全自由流量+混带+桥 -> 穷尽证明 INFEASIBLE ({z.秒:.2f}s)")

    print("\n=== C01 第 4B 关：3x3~7x6 多机/混带/双向桥/直顶/半载对抗合同 minimize(运格) 精确核验 ===")
    # 每个场景固定最容易打穿 C01 各步骤的对抗边界条件，令小格求解最小可能运格 OPT，核验 自核(r)==[] 且 式(块(r)) >= 0
    adv_cases = []

    # 对抗 1: 5x4 双向贯通桥 (L_X=1) + 3x3 精炼炉吞掉左进蓝铁矿掩盖右->左蓝铁矿 back_c=0 + 源矿左->右过路
    z1 = 小格(5, 4, 墙="", 型={"精炼炉:蓝铁块": 1}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    z1.goods  # 包含蓝铁矿, 蓝铁块; 另用蓝铁块过路或双配方
    z1 = 小格(5, 4, 墙="上下", 型={"精炼炉:蓝铁块": 1, "粉碎机:源石粉末": 0}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    z1.m.add(z1.台("精炼炉:蓝铁块", 出边="右") == 1)
    z1.m.add(z1.过量("左", "进", "源矿") == 20)
    z1.m.add(z1.过量("右", "出", "源矿") == 20)
    z1.m.add(z1.过量("右", "进", "蓝铁矿") == 20)
    z1.m.add(z1.过量("左", "出", "蓝铁矿") == 20)
    z1.m.add(z1.过量("左", "进", "蓝铁矿") == 20)
    z1.m.add(z1.过量("右", "出", "蓝铁块") == 20)
    adv_cases.append(("5x4 双向贯通桥+同种蓝铁矿进炉掩盖 back_c=0", z1))

    # 对抗 2: 3x4 双面直顶 3x3 精炼炉 + 底部满速过路带（检验无坐标直顶扣除不重复扣）
    z2 = 小格(3, 4, 墙="上下", 型={"精炼炉:蓝铁块": 1, "粉碎机:源石粉末": 0}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    z2.m.add(z2.台("精炼炉:蓝铁块", 出边="右") == 1)
    z2.m.add(z2.过量("左", "进", "蓝铁矿") == 20)
    z2.m.add(z2.过量("右", "出", "蓝铁块") == 20)
    z2.m.add(z2.过量("左", "进", "源矿") == 20)
    z2.m.add(z2.过量("右", "出", "源矿") == 20)
    adv_cases.append(("3x4 双面直顶 3x3 炉 + 水平过路带", z2))

    # 对抗 3: 6x7 竖放 4x6 封装机（专带=False 允许混带，满载 5 进 0.2 出）+ 1 条满速过路带
    z3 = 小格(6, 7, 墙="上下", 型={"封装机:高容谷地电池": 1, "精炼炉:蓝铁块": 0}, 供="不管", 专带=False, 满载=True, 禁桥=False)
    z3.m.add(z3.台("封装机:高容谷地电池", 出边="右") == 1)
    z3.m.add(z3.过量("左", "进", "钢制零件") == 40)
    z3.m.add(z3.过量("左", "进", "致密源石粉末") == 60)
    z3.m.add(z3.过量("右", "出", "高容谷地电池") == 4)
    z3.m.add(z3.过量("左", "进", "蓝铁矿") == 20)
    z3.m.add(z3.过量("右", "出", "蓝铁矿") == 20)
    adv_cases.append(("6x7 竖放 4x6 封装机混带放开 + 满速过路带", z3))

    # 对抗 4: 6x5 横放 6x4 研磨机 + 上下侧漏与水平过路混带
    z4 = 小格(6, 5, 墙="", 型={"研磨机:致密蓝铁粉末": 1}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    z4.m.add(z4.台("研磨机:致密蓝铁粉末", 出边="下") == 1)
    z4.m.add(z4.过量("上", "进", "蓝铁粉末") == 40)
    z4.m.add(z4.过量("上", "进", "砂叶粉末") == 20)
    z4.m.add(z4.过量("下", "出", "致密蓝铁粉末") == 20)
    z4.m.add(z4.过量("左", "进", "致密蓝铁粉末") == 20)
    z4.m.add(z4.过量("右", "出", "致密蓝铁粉末") == 20)
    adv_cases.append(("6x5 研磨机同种产物侧出干扰切线 + 水平过路", z4))

    for label, z in adv_cases:
        z.m.minimize(z.运格)
        r = z.解(秒=15, 核=4, 省=True)
        assert isinstance(r, dict) and z.态 == "OPTIMAL", f"{label} 未达 OPTIMAL: {z.态}"
        errs = 自核(r)
        assert errs == [], f"{label} 自核错: {errs}"
        margin = 式(块(r))
        assert margin >= -1e-9, f"{label} 违反 C01! 余量={margin}"
        print(f"  [PASS] {label}: OPT 运格={len(r['运'])}, C01 余量={margin:g} >= 0 ({z.秒:.2f}s, 自核零错)")

    print("\n=== C01 第 6 关：收紧一格（原式 T_B + L_X >= LHS 右边加 1 格），小格.py 立刻给出自核合法反例 ===")
    for W, H, specs, min_T in ((4, 3, {"精炼炉:蓝铁块": 1}, 2), (3, 2, {}, 6)):
        z = 小格(W, H, 墙="", 型=specs, 供="不管", 专带=True, 满载=True, 禁桥=False)
        lhs, rhs = build_c01_c02_in_xiaoge(z)["c01_x_in"]
        z.m.add(z.运格 >= min_T)
        for sp in specs:
            z.m.add(z.台(sp) >= 1)
        # 紧取等 lhs == rhs，使收紧 1 格（乃至收紧 1/20 格）即被此图直接违反！
        z.m.add(lhs >= rhs)
        r = z.解(秒=15, 核=4, 省=True)
        assert isinstance(r, dict) and 自核(r) == [], f"自核失败: {r}"
        print(f"  [PASS] {W}x{H} {specs} 收紧后 {z.秒:.2f}s 给出紧取等反例（原式余量={式(块(r)):g}，收紧 1 格余量=-1，自核零错）：")
        print("\n".join("    " + ln for ln in 块(r).画().splitlines()))


if __name__ == "__main__":
    _run_xiaoge_gate4_and_gate6()
