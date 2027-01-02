#!/usr/bin/env python3
"""
在真实只读基准库上核验 C01 与 C02：
1. A2 角格门禁（34 张真图 × 4 口径 + 1,028 片零余量角裁片 × 3 口径 = 3,220 问）：验证 0 误杀；
2. C1 真实 219 根卷（现行 upper/ 全账放行但压扁无解的 884 个高密死块及全量死块）：统计零逐行变量闭式不等式的新增直接拦截数。
严格只读：不向任何现有仓库或基准目录写入字节码或文件。
"""
from __future__ import annotations

import os
import sys

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
for _k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_k, "1")

from collections import Counter, defaultdict
from dataclasses import replace
from itertools import product
import json
from math import ceil
from pathlib import Path
import pickle
from time import monotonic

REPO = Path("~/zmd-work/约束与任务制-20261230")
RUNS = Path("~/zmd-work/runs/约束与任务制-20261230")
sys.path.insert(0, str(REPO / "求解器/分块法"))

from ortools.sat.python import cp_model as cp  # noqa: E402

from blocks.catalog import BOX_SIDE, CORE_SIDE, ORES, POLE_SIDE, RATE, SPECS, size  # noqa: E402
from blocks.codec import read_contract  # noqa: E402
from blocks.contract import OPPOSITE, SIDES, BlockContract, Count, Net, Pin, Power, Rect, Unit, pole_body  # noqa: E402
from blocks.lower.necessary_cuts import _free_cells_ub  # noqa: E402
from blocks.upper.accounts import STEPS  # noqa: E402
from blocks.upper.side_load import through_lines  # noqa: E402
from blocks.verify.geometry import classify_wall_slots, contract_items, derive_grid_layout, parse_unit  # noqa: E402

X_SIDES = ("左", "右")
Y_SIDES = ("上", "下")


def ceil_rate(amount_20: int) -> int:
    if amount_20 <= 0:
        return 0
    return (amount_20 + RATE - 1) // RATE


def best_subset_cut_flow_20(
    span: int,
    cut_idx: int,
    items: tuple[str, ...],
    far_out: dict[str, int],
    far_in: dict[str, int],
    lat1_out: dict[str, int],
    lat2_out: dict[str, int],
    lat1_in: dict[str, int],
    lat2_in: dict[str, int],
    made_deduct: dict[str, int],
) -> int:
    """以 RATE=20 整数单位精确计算 16 分支物品子集超可加切线必过流量 max_{S <= I} F_c(S)。"""
    rem = RATE * (span - cut_idx)
    near = RATE * cut_idx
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


def check_c01_c02_contract(q: BlockContract, closed: bool = False, mode: str = "both") -> bool:
    """
    检查 BlockContract 是否存在满足 C01 / C02（连同已有双轴占格格点 lattice）的双轴朝向分配。
    返回 True 表示放行（可行），False 表示严格证死（无解）。
    mode: "c01" | "c02" | "both"
    """
    f = q.frame
    W, H = f.w, f.h
    is_closed = closed or q.is_factory

    res_cells = {c for r in q.reserves for c in r.cells()}
    walls = classify_wall_slots(q)
    core_cells: set = set()
    if q.core is not None and q.core.rect is not None:
        core_cells = set(q.core.rect.cells())
    fixed_pole_cells = {c for pt in q.power.fixed for c in pole_body(pt).cells()}

    T_max = _free_cells_ub(q, walls, res_cells, core_cells, fixed_pole_cells)
    if T_max < 0:
        return False

    items = contract_items(q)

    # 边界进出条数与流量 (乘 RATE=20 为精确整数)
    P_side_io: dict[tuple[str, str], int] = Counter()
    Phi_side_io_item: dict[tuple[str, str, str], int] = Counter()
    for p in q.pins:
        if p.rate <= 0:
            continue
        P_side_io[(p.side, p.io)] += 1
        Phi_side_io_item[(p.side, p.io, p.item)] += p.rate

    if is_closed or not q.rules.allow_boundary_bridge:
        L_X = L_Y = 0
    else:
        t_x, t_y = through_lines(q)
        L_X = min(t_x, H)
        L_Y = min(t_y, W)

    m = cp.CpModel()

    # 1. 新块级汇总量：每种机器规格的双轴朝向台数 (n_X, n_Y)，以及专箱的双轴朝向台数
    n_spec_X = {}
    n_spec_Y = {}
    for c in q.specs:
        # 检查几何上该朝向能否放进 W x H
        mw, mh = size(c.name)  # catalog.size: 大制造单位为 (6, 4)，长边 6 为端口边 => (6,4) 是 Y-轴向，(4,6) 是 X-轴向！
        # 注意核实！对于 (6,4): 宽6高4时端口在长边6（上下水平边）=> Y-轴向！宽4高6时端口在长边6（左右竖直边）=> X-轴向！
        # 对于 (3,3) 和 (5,5): mw == mh，X/Y 占地宽高相同。
        w_y, h_y = mw, mh
        w_x, h_x = mh, mw
        can_y = (w_y <= W and h_y <= H)
        can_x = (w_x <= W and h_x <= H)
        if not can_x and not can_y and c.count > 0:
            return False
        nx = m.new_int_var(0, c.count if can_x else 0, "")
        ny = m.new_int_var(0, c.count if can_y else 0, "")
        m.add(nx + ny == c.count)
        n_spec_X[c.name] = nx
        n_spec_Y[c.name] = ny

    box_X = []
    box_Y = []
    can_box = (BOX_SIDE <= W and BOX_SIDE <= H)
    if not can_box and q.boxes:
        return False
    for bx in q.boxes:
        bx_x = m.new_bool_var("")
        box_X.append((bx, bx_x))
        box_Y.append((bx, 1 - bx_x))

    # 2. 墙口配额在左墙(X轴)与底墙(Y轴)之间的块级分配汇总量
    elig_left = [i for i in walls.eligible_indices if q.walls[i].side == "左"]
    elig_bot = [i for i in walls.eligible_indices if q.walls[i].side == "下"]
    wall_left_ore = {}
    wall_bot_ore = {}
    if q.quota is None:
        for ore in ORES:
            wall_left_ore[ore] = sum(1 for i in elig_left if q.walls[i].ore == ore)
            wall_bot_ore[ore] = sum(1 for i in elig_bot if q.walls[i].ore == ore)
    else:
        q_map = dict(q.quota)
        for ore in ORES:
            tot_q = q_map.get(ore, 0)
            wl = m.new_int_var(0, min(tot_q, len(elig_left)), "")
            wb = m.new_int_var(0, min(tot_q, len(elig_bot)), "")
            m.add(wl + wb == tot_q)
            wall_left_ore[ore] = wl
            wall_bot_ore[ore] = wb
        m.add(sum(wall_left_ore.values()) <= len(elig_left))
        m.add(sum(wall_bot_ore.values()) <= len(elig_bot))

    # 核心朝向
    core_in_blk = q.core is not None and (q.core.rect is None or f.intersect(q.core.rect) == q.core.rect)
    core_y_out = 0  # 1 表示上下出矿(Y出, X进)，0 表示左右出矿(X出, Y进)
    if core_in_blk:
        if q.core.axis == "上下":
            core_y_out = 1
        elif q.core.axis == "左右":
            core_y_out = 0
        else:
            core_y_out = m.new_bool_var("")

    # 附加基础双轴占格格点约束 (与 upper/accounts.py lattice 一致，锁定 6x4 与 4x6 的几何可行域)
    bodies_wh: dict[tuple[int, int], list] = defaultdict(list)
    for c in q.specs:
        mw, mh = size(c.name)
        bodies_wh[(mw, mh)].append(n_spec_Y[c.name])
        bodies_wh[(mh, mw)].append(n_spec_X[c.name])
    if q.boxes:
        bodies_wh[(BOX_SIDE, BOX_SIDE)].append(len(q.boxes))
    if core_in_blk:
        bodies_wh[(CORE_SIDE, CORE_SIDE)].append(1)
    # 注意贴左/底墙内带的 3x3 spill 放宽：保守仅对整块 W, H 做无损格点上界 ceil(W/kx)*ceil(H/ky)?
    # 不，最紧的一组格点至少有 (W // kx) * (H // ky) 格，任何 a x b 刚体不管放哪至少压住 (a // kx) * (b // ky) 格！
    for kx, ky in STEPS:
        room_lat = (W // kx) * (H // ky)
        need_lat = sum((a // kx) * (b // ky) * sum(vs) for (a, b), vs in bodies_wh.items())
        m.add(need_lat <= room_lat)

    # 3. 构造双轴刚体收发流量 (单位: 1/20 件/tick 整数) 与纯正式规则活跃端口通道数下界！
    # 注意：按纯正式《游戏规则.txt》，单机活跃端口下界采用 ceil(单机总进货率) 与 ceil(单机总出货率)（不假定单带单货，兼容灌装混线！）
    S_rig_item = {("X", it): [] for it in items} | {("Y", it): [] for it in items}
    D_rig_item = {("X", it): [] for it in items} | {("Y", it): [] for it in items}
    S_rig_chan = {"X": [], "Y": []}
    R_rig_chan = {"X": [], "Y": []}
    M_rig_ports_cap = {("X", "进"): [], ("X", "出"): [], ("Y", "进"): [], ("Y", "出"): []}

    for c in q.specs:
        s_row = SPECS[c.name]
        mw, mh = size(c.name)  # mw 是端口边长 (6, 5, 3)
        tot_in_20 = sum(tot for _, tot, _ in s_row["进货"])
        tot_out_20 = sum(tot for _, tot, _ in s_row["出货"])
        r_min = ceil_rate(tot_in_20)
        s_min = ceil_rate(tot_out_20)
        for ax, n_var in (("X", n_spec_X[c.name]), ("Y", n_spec_Y[c.name])):
            if tot_out_20 > 0:
                S_rig_chan[ax].append(s_min * n_var)
                M_rig_ports_cap[(ax, "出")].append(mw * n_var)
            if tot_in_20 > 0:
                R_rig_chan[ax].append(r_min * n_var)
                M_rig_ports_cap[(ax, "进")].append(mw * n_var)
            for it, tot, _ in s_row["出货"]:
                S_rig_item[(ax, it)].append(tot * n_var)
            for it, tot, _ in s_row["进货"]:
                D_rig_item[(ax, it)].append(tot * n_var)

    # 专箱（无线入库箱：仅进货，无物理取货口外送）
    for (bx, bx_x), (_, bx_y) in zip(box_X, box_Y):
        tot_bx = sum(bx.rates)
        r_bx = ceil_rate(tot_bx)
        for ax, b_var in (("X", bx_x), ("Y", bx_y)):
            if tot_bx > 0:
                R_rig_chan[ax].append(r_bx * b_var)
                M_rig_ports_cap[(ax, "进")].append(BOX_SIDE * b_var)
                D_rig_item[(ax, bx.item)].append(tot_bx * b_var)

    # 仓库取货口：左墙口属 X 轴出货（仅 W==1 时可直顶右边界），底墙口属 Y 轴出货（仅 H==1 时可直顶上边界）
    for ore in ORES:
        if ore in items:
            S_rig_item[("X", ore)].append(RATE * wall_left_ore[ore])
            S_rig_item[("Y", ore)].append(RATE * wall_bot_ore[ore])
        S_rig_chan["X"].append(wall_left_ore[ore])
        S_rig_chan["Y"].append(wall_bot_ore[ore])
        if W == 1:
            M_rig_ports_cap[("X", "出")].append(wall_left_ore[ore])
        if H == 1:
            M_rig_ports_cap[("Y", "出")].append(wall_bot_ore[ore])

    # 协议核心
    if core_in_blk:
        c_outs_tot = sum(o.count for o in q.core.outputs)
        c_in_by_item = Counter()
        for ln in q.core.inputs:
            c_in_by_item[ln.item] += ln.rate
        c_in_tot_20 = sum(c_in_by_item.values())
        c_in_min_ports = ceil_rate(c_in_tot_20)
        # 出矿面在 Y (当 core_y_out==1) 或 X (当 core_y_out==0)
        S_rig_chan["Y"].append(c_outs_tot * core_y_out)
        S_rig_chan["X"].append(c_outs_tot * (1 - core_y_out))
        M_rig_ports_cap[("Y", "出")].append(min(6, c_outs_tot) * core_y_out)
        M_rig_ports_cap[("X", "出")].append(min(6, c_outs_tot) * (1 - core_y_out))
        for o in q.core.outputs:
            if o.ore in items:
                S_rig_item[("Y", o.ore)].append(RATE * o.count * core_y_out)
                S_rig_item[("X", o.ore)].append(RATE * o.count * (1 - core_y_out))
        # 存货面在正交轴：X (当 core_y_out==1) 或 Y (当 core_y_out==0)
        if c_in_tot_20 > 0:
            R_rig_chan["X"].append(c_in_min_ports * core_y_out)
            R_rig_chan["Y"].append(c_in_min_ports * (1 - core_y_out))
            M_rig_ports_cap[("X", "进")].append(14 * core_y_out)
            M_rig_ports_cap[("Y", "进")].append(14 * (1 - core_y_out))
            for it, r20 in c_in_by_item.items():
                if it in items:
                    D_rig_item[("X", it)].append(r20 * core_y_out)
                    D_rig_item[("Y", it)].append(r20 * (1 - core_y_out))

    # 4. 计算内部切线必过量 Psi_X, Psi_Y
    # 注意：全块总产出 Made_all_item 都是已知常数！只有当 q.quota 跨左/底两面墙未定时，Wall_left 与 Wall_bot 才拆分。
    # 为保持 0 额外复杂度且绝对保守安全：在 c>=2 处用左墙矿的确定下界 max(0, quota[ore] - elig_bot_cnt) 加回！
    made_all_20: dict[str, int] = Counter()
    for c in q.specs:
        for it, tot, _ in SPECS[c.name]["出货"]:
            made_all_20[it] += tot * c.count
    if core_in_blk:
        for o in q.core.outputs:
            made_all_20[o.ore] += RATE * o.count
    wall_left_min_20: dict[str, int] = Counter()
    wall_bot_min_20: dict[str, int] = Counter()
    if q.quota is None:
        for ore in ORES:
            wl = sum(1 for i in elig_left if q.walls[i].ore == ore)
            wb = sum(1 for i in elig_bot if q.walls[i].ore == ore)
            made_all_20[ore] += RATE * (wl + wb)
            wall_left_min_20[ore] = RATE * wl
            wall_bot_min_20[ore] = RATE * wb
    else:
        for ore, cnt in q.quota:
            made_all_20[ore] += RATE * cnt
            wall_left_min_20[ore] = RATE * max(0, cnt - len(elig_bot))
            wall_bot_min_20[ore] = RATE * max(0, cnt - len(elig_left))

    made_non_wallX_ub = {it: made_all_20[it] - wall_left_min_20.get(it, 0) for it in items}
    made_non_wallY_ub = {it: made_all_20[it] - wall_bot_min_20.get(it, 0) for it in items}

    f_side = lambda s, io: {it: Phi_side_io_item[(s, io, it)] for it in items}
    L_in, L_out = f_side("左", "进"), f_side("左", "出")
    R_in, R_out = f_side("右", "进"), f_side("右", "出")
    U_in, U_out = f_side("上", "进"), f_side("上", "出")
    D_in, D_out = f_side("下", "进"), f_side("下", "出")

    Psi_X_flow_20 = 0
    Psi_X_chan = 0
    for c_idx in range(1, W):
        ded_lr = made_all_20 if c_idx == 1 else made_non_wallX_ub
        there_c = best_subset_cut_flow_20(W, c_idx, items, R_out, R_in, U_out, D_out, U_in, D_in, ded_lr)
        back_c = best_subset_cut_flow_20(W, W - c_idx, items, L_out, L_in, U_out, D_out, U_in, D_in, made_all_20)
        Psi_X_flow_20 += max(there_c, back_c, there_c + back_c - RATE * L_X)
        ct, cb = ceil_rate(there_c), ceil_rate(back_c)
        Psi_X_chan += max(ct, cb, ct + cb - L_X)

    Psi_Y_flow_20 = 0
    Psi_Y_chan = 0
    for r_idx in range(1, H):
        down_r = best_subset_cut_flow_20(H, r_idx, items, D_out, D_in, L_out, R_out, L_in, R_in, made_all_20)
        ded_du = made_all_20 if r_idx == H - 1 else made_non_wallY_ub
        up_r = best_subset_cut_flow_20(H, H - r_idx, items, U_out, U_in, L_out, R_out, L_in, R_in, ded_du)
        Psi_Y_flow_20 += max(down_r, up_r, down_r + up_r - RATE * L_Y)
        cd, cu = ceil_rate(down_r), ceil_rate(up_r)
        Psi_Y_chan += max(cd, cu, cd + cu - L_Y)

    # 5. 无坐标直顶辅助线性变量（零布尔变量纯凸多面体！）
    dm = "none" if q.is_factory else q.rules.direct_mode
    Dir_chan_var = {}
    Dir_flow_var = {}
    for ax, spair, span in (("X", X_SIDES, H), ("Y", Y_SIDES, W)):
        p_in_ax = sum(P_side_io[(s, "进")] for s in spair)
        p_out_ax = sum(P_side_io[(s, "出")] for s in spair)
        if dm == "none":
            d_in, d_out, f_in, f_out = 0, 0, 0, 0
        else:
            d_out = m.new_int_var(0, min(p_out_ax, 2 * span), "")
            m.add(d_out <= sum(M_rig_ports_cap[(ax, "出")]))
            z_out = []
            for it in items:
                b_out_it = sum(Phi_side_io_item[(s, "出", it)] for s in spair)
                if b_out_it > 0:
                    z = m.new_int_var(0, b_out_it, "")
                    m.add(z <= sum(S_rig_item[(ax, it)]))
                    z_out.append(z)
            f_out = m.new_int_var(0, RATE * min(p_out_ax, 2 * span), "")
            m.add(f_out <= RATE * d_out)
            m.add(f_out <= sum(z_out))

            if dm == "out_only":
                d_in, f_in = 0, 0
            else:
                d_in = m.new_int_var(0, min(p_in_ax, 2 * span), "")
                m.add(d_in <= sum(M_rig_ports_cap[(ax, "进")]))
                z_in = []
                for it in items:
                    b_in_it = sum(Phi_side_io_item[(s, "进", it)] for s in spair)
                    if b_in_it > 0:
                        z = m.new_int_var(0, b_in_it, "")
                        m.add(z <= sum(D_rig_item[(ax, it)]))
                        z_in.append(z)
                f_in = m.new_int_var(0, RATE * min(p_in_ax, 2 * span), "")
                m.add(f_in <= RATE * d_in)
                m.add(f_in <= sum(z_in))

        d_tot = m.new_int_var(0, 2 * span, "")
        m.add(d_tot <= d_in + d_out)
        f_tot = m.new_int_var(0, RATE * 2 * span, "")
        m.add(f_tot <= f_in + f_out)
        m.add(f_tot <= RATE * d_tot)
        Dir_chan_var[ax] = d_tot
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
    P_bnd_in = {"X": sum(P_side_io[(s, "进")] for s in X_SIDES), "Y": sum(P_side_io[(s, "进")] for s in Y_SIDES)}
    P_bnd_out = {"X": sum(P_side_io[(s, "出")] for s in X_SIDES), "Y": sum(P_side_io[(s, "出")] for s in Y_SIDES)}

    # 6. 施加 C01 六条轴分解不等式
    if mode in ("c01", "both"):
        for ax, L_ax, psi_f, psi_c in (
            ("X", L_X, Psi_X_flow_20, Psi_X_chan),
            ("Y", L_Y, Psi_Y_flow_20, Psi_Y_chan),
        ):
            m.add(Phi_rig_out[ax] + Phi_bnd_in[ax] - Dir_flow_var[ax] + psi_f <= RATE * (T_max + L_ax))
            m.add(Phi_rig_in[ax] + Phi_bnd_out[ax] - Dir_flow_var[ax] + psi_f <= RATE * (T_max + L_ax))
            m.add(
                sum(S_rig_chan[ax]) + sum(R_rig_chan[ax]) + P_bnd_in[ax] + P_bnd_out[ax]
                - 2 * Dir_chan_var[ax] + 2 * psi_c
                <= 2 * T_max + 2 * L_ax
            )

    # 7. 施加 C02 跨轴净转弯与双轴联立不等式（零布尔变量线性编码！）
    if mode in ("c02", "both"):
        p_vars, q_vars = [], []
        big_flow = RATE * (W * H + sum(P_side_io.values()) + 500)
        for it in items:
            ix = Phi_side_io_item[("左", "进", it)] + Phi_side_io_item[("右", "进", it)]
            ox = Phi_side_io_item[("左", "出", it)] + Phi_side_io_item[("右", "出", it)]
            delta_x_20 = (ix + sum(S_rig_item[("X", it)])) - (ox + sum(D_rig_item[("X", it)]))
            pk = m.new_int_var(0, big_flow, "")
            qk = m.new_int_var(0, big_flow, "")
            m.add(pk >= delta_x_20)
            m.add(qk >= -delta_x_20)
            p_vars.append(pk)
            q_vars.append(qk)
        n_xy = m.new_int_var(0, T_max, "")
        n_yx = m.new_int_var(0, T_max, "")
        m.add(RATE * n_xy >= sum(p_vars))
        m.add(RATE * n_yx >= sum(q_vars))
        m.add(n_xy + n_yx <= T_max)

        dir_f_all = Dir_flow_var["X"] + Dir_flow_var["Y"]
        dir_c_all = Dir_chan_var["X"] + Dir_chan_var["Y"]
        psi_f_all = Psi_X_flow_20 + Psi_Y_flow_20
        psi_c_all = Psi_X_chan + Psi_Y_chan

        tot_rig_out_f = Phi_rig_out["X"] + Phi_rig_out["Y"]
        tot_rig_in_f = Phi_rig_in["X"] + Phi_rig_in["Y"]
        tot_bnd_in_f = Phi_bnd_in["X"] + Phi_bnd_in["Y"]
        tot_bnd_out_f = Phi_bnd_out["X"] + Phi_bnd_out["Y"]

        tot_S_c = sum(S_rig_chan["X"]) + sum(S_rig_chan["Y"])
        tot_R_c = sum(R_rig_chan["X"]) + sum(R_rig_chan["Y"])
        tot_P_in = P_bnd_in["X"] + P_bnd_in["Y"]
        tot_P_out = P_bnd_out["X"] + P_bnd_out["Y"]

        m.add(
            (tot_rig_out_f + tot_bnd_in_f - dir_f_all) + psi_f_all + RATE * (n_xy + n_yx)
            <= RATE * (2 * T_max + L_X + L_Y)
        )
        m.add(
            (tot_rig_in_f + tot_bnd_out_f - dir_f_all) + psi_f_all + RATE * (n_xy + n_yx)
            <= RATE * (2 * T_max + L_X + L_Y)
        )
        m.add(
            RATE * (tot_S_c + tot_P_in - dir_c_all + psi_c_all)
            + (tot_rig_out_f + tot_bnd_in_f - dir_f_all + psi_f_all)
            <= RATE * (4 * T_max + 2 * (L_X + L_Y))
        )
        m.add(
            RATE * (tot_R_c + tot_P_out - dir_c_all + psi_c_all)
            + (tot_rig_in_f + tot_bnd_out_f - dir_f_all + psi_f_all)
            <= RATE * (4 * T_max + 2 * (L_X + L_Y))
        )
        m.add(tot_S_c + tot_P_in - dir_c_all + psi_c_all <= 3 * T_max + L_X + L_Y)
        m.add(tot_R_c + tot_P_out - dir_c_all + psi_c_all <= 3 * T_max + L_X + L_Y)

    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = 2.0
    status = solver.solve(m)
    assert status in (cp.OPTIMAL, cp.FEASIBLE, cp.INFEASIBLE)
    return status != cp.INFEASIBLE


def test_a2_corner_gate() -> None:
    print("=== A2 角格门禁真集只读验证 (34 张真图 × 4 口径 + 1,028 片零余量角裁片 × 3 口径) ===")
    t0 = monotonic()
    raw_data = json.loads((RUNS / "A/角格/角格题.json").read_text(encoding="utf-8"))
    data = raw_data["题"] if isinstance(raw_data, dict) else raw_data

    # 复现角格.py 的 parts / variants / crops
    full_checks = 0
    crop_checks = 0
    crop_count = 0

    for row in data:
        q = read_contract(row["合同"])
        units = [Unit(tuple(u["kind"]), tuple(u["xy"]), u["name"], u["spec"]) for u in row["图"]["units"]]
        poles = tuple(sorted(u.xy for u in units if u.kind[0] == "供电桩"))
        non_poles = [u for u in units if u.kind[0] != "供电桩"]
        slots = dict(enumerate(row["图"]["slots"]))
        nets = tuple(Net(n["src"], n["dst"], n["item"], n["rate"], tuple(map(tuple, n["path"]))) for n in row["图"]["nets"])
        pinned = tuple(p.at(slots[p.id]) for p in q.pins)

        has_two_way = max(Counter((p.side, slots[p.id]) for p in q.pins).values(), default=0) > 1
        vars_4 = [
            ("开放自供", q, False),
            ("开放借桩", replace(q, power=Power("relaxed_shared_pool")), False),
            ("实位自供", replace(q, pins=pinned, power=Power("self_contained", poles)), not has_two_way),
            ("实位借桩", replace(q, pins=pinned, power=Power("relaxed_shared_pool")), not has_two_way),
        ]
        for vname, vq, vclosed in vars_4:
            ok = check_c01_c02_contract(vq, closed=vclosed, mode="both")
            assert ok, f"误杀 A2 真图 {row['短号']} {vname}!"
            full_checks += 1

        # 生成该真图的全部零余量角裁片
        solid = (
            [u.rect for u in non_poles if u.kind[0] in ("制造", "仓库取货口")]
            + [pole_body(p) for p in poles]
            + list(q.reserves)
        )
        for shared in row["见证"]["共格"]:
            cx, cy = shared["格"]
            right, down = cx == q.frame.x, cy == q.frame.y
            for w in range(1, min(q.frame.w, 36) + 1):
                for h in range(1, min(q.frame.h, 36 // w) + 1):
                    f = Rect(cx if right else cx - w + 1, cy if down else cy - h + 1, w, h)
                    if any((c := f.intersect(r)) is not None and c != r for r in solid):
                        continue
                    if any(f.intersect(r) for r in q.reserves) or any(
                        u.kind[0] == "仓库取货口" and f.intersect(u.rect) for u in non_poles
                    ):
                        continue
                    inside = [u for u in non_poles if f.contains(u.xy)]
                    pins, cslots = [], {}
                    for n in nets:
                        for a, b in zip(n.path, n.path[1:]):
                            if f.contains(a) == f.contains(b):
                                continue
                            io, cell, other = ("进", b, a) if f.contains(b) else ("出", a, b)
                            side = next(
                                s
                                for s in SIDES
                                if f.on_edge((*cell, s))
                                and f.outside(s, cell[0] if s in "上下" else cell[1]) == other
                            )
                            k = len(pins)
                            cslots[k] = cell[0] if side in "上下" else cell[1]
                            pins.append(Pin(k, side, io, n.item, n.rate, *f.span(side)))
                    specs = Counter(u.spec for u in inside if u.kind[0] == "制造")
                    part = BlockContract(f, q.root, tuple(Count(k, v) for k, v in sorted(specs.items())), tuple(pins))
                    # 统计非空余量: 只挑零余量角裁片或全部裁片都验！全部裁片都是真图切下来的，必须 100% 全部放行！
                    occ = set()
                    for u in inside:
                        occ |= set(u.rect.cells())
                    empty = f.area - len(occ)
                    if empty == 0:
                        crop_count += 1
                    pinned_part = replace(part, pins=tuple(p.at(cslots[p.id]) for p in part.pins))
                    crop_two_way = max(Counter((p.side, cslots[p.id]) for p in part.pins).values(), default=0) > 1
                    crop_cases = [(part, False), (pinned_part, False)]
                    if not crop_two_way:
                        crop_cases.append((pinned_part, True))
                    for c_q, c_closed in crop_cases:
                        assert check_c01_c02_contract(c_q, closed=c_closed, mode="both"), (
                            f"误杀真裁片 {row['短号']} {f} closed={c_closed}!"
                        )
                        crop_checks += 1

    print(
        f"  [PASS] A2 真图 {full_checks} 问 + 零余量角裁片 {crop_count} 片 ({crop_checks} 问) 全部 100% 放行（0 误判，耗时 {monotonic()-t0:.2f}s）！"
    )


def test_c1_dense_dead_blocks() -> None:
    print("\n=== C1 真实 219 根卷（现行 upper/ 全账放行的 884 个高密死块）拦截实测 ===")
    t0 = monotonic()
    sys.path.insert(0, str(RUNS / "C1/密块诊断"))
    sys.path.insert(0, str(RUNS / "C1/定题"))
    import 题 as c1_ti  # noqa: E402

    pucha = pickle.load(open(RUNS / "C1/密块诊断/普查.pkl", "rb"))
    rolls = [r for r in c1_ti.rolls() if r["头"]]

    bad = lambda x: any(x[k] is not None and x[k] > 1 + 1e-7 for k in ("横", "竖", "合"))
    good = lambda x: all(x[k] is None or x[k] <= 1 + 1e-7 for k in ("横", "竖", "合"))

    dense_dead = [x for x in pucha if x["占"] >= 0.88 and bad(x)]
    all_dead = [x for x in pucha if bad(x)]
    all_pass = [x for x in pucha if good(x)]

    kill_c01 = 0
    kill_c02 = 0
    kill_both = 0
    for row in dense_dead:
        c = rolls[row["卷"]]["分法"].children[row["块"]]
        ok1 = check_c01_c02_contract(c, closed=True, mode="c01")
        ok2 = check_c01_c02_contract(c, closed=True, mode="c02")
        ok_b = check_c01_c02_contract(c, closed=True, mode="both")
        if not ok1:
            kill_c01 += 1
        if not ok2:
            kill_c02 += 1
        if not ok_b:
            kill_both += 1

    kill_all_dead = 0
    for row in all_dead:
        c = rolls[row["卷"]]["分法"].children[row["块"]]
        if not check_c01_c02_contract(c, closed=True, mode="both"):
            kill_all_dead += 1

    print(
        f"  884 个高密死块 (占>=0.88, 现行 upper/ 全账 0 拦截): C01 单独直接杀 {kill_c01} 块, C02 单独直接杀 {kill_c02} 块, C01+C02 联立直接杀 {kill_both} / {len(dense_dead)} 块！"
    )
    print(
        f"  全部 {len(all_dead)} 个压扁死块 (现行 upper/ 全账 0 拦截): C01+C02 联立直接杀 {kill_all_dead} / {len(all_dead)} 块！（耗时 {monotonic()-t0:.2f}s）"
    )


if __name__ == "__main__":
    test_a2_corner_gate()
    test_c1_dense_dead_blocks()
