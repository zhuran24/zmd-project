#!/usr/bin/env python3
"""C08 候选必要条件核验脚本（同时作为 扫.py / 咬合.py 的候选式模块，以及 小格.py 反例与 +1 紧性核验脚本）。

C08：窄有效跨度下 6×4 大制造单位的朝向锁定、整桩正交分列占宽界与单排走廊流量守恒界。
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
RAW_ORES = ("源矿", "蓝铁矿")


def _max_free_run(lo: int, hi: int, blocked_1d: set[int]) -> int:
    best = 0
    cur = 0
    for z in range(lo, hi + 1):
        if z in blocked_1d:
            if cur > best:
                best = cur
            cur = 0
        else:
            cur += 1
    if cur > best:
        best = cur
    return best


def _max_k_disjoint_len6(vals: list[int], k: int) -> int | None:
    """在序列 vals[0..n-1]（对应起点 z = x_lo + i，占 [z, z+5]）中选取 k 个两两间隔 >=6 的下标，求最大和。"""
    n = len(vals)
    if k <= 0:
        return 0
    if n < 6 * (k - 1) + 1:
        return None
    NEG = -10**15
    prev = [0] * n
    for r in range(1, k + 1):
        cur = [NEG] * n
        start_i = 6 * (r - 1)
        for i in range(start_i, n):
            base = prev[i - 6] if r > 1 else 0
            cand = (base + vals[i]) if base > NEG // 2 else NEG
            cur[i] = cand if i == start_i else max(cur[i - 1], cand)
        prev = cur
    return prev[-1] if prev[-1] > NEG // 2 else None


def _eval_horizontal_strip(
    W: int,
    H: int,
    wall: dict[str, bool],
    empty_cells: set[tuple[int, int]],
    ore_L: list[tuple[int, str, int]],
    ore_B: list[tuple[int, str, int]],
    bnd_flow: dict[tuple[str, str, str], int],
    large_machs: list[tuple[dict[str, int], dict[str, int]]],
    M_cnt: int,
    known_poles: list[tuple[int, int]] | None,
    self_powered: bool,
) -> tuple[int | None, int | None]:
    """在原坐标系下评估横向窄有效跨度 H_eff <= 5 的两项 C08 余量：(span_slack, flow_slack)。"""
    L_cnt = len(large_machs)
    if L_cnt == 0:
        return None, None

    non_empty = [(x, y) for x in range(W) for y in range(H) if (x, y) not in empty_cells]
    if not non_empty:
        return -6 * L_cnt, -max(sum(nd.values()) for nd, _ in large_machs)

    x0 = min(x for x, _ in non_empty)
    x1 = max(x for x, _ in non_empty)
    y0 = min(y for _, y in non_empty)
    y1 = max(y for _, y in non_empty)

    # 左墙活跃取货口双列剥离
    cov_L0 = {y for (x, y) in empty_cells if x == 0}
    front_L1 = {y for (x, y) in empty_cells if x == 1}
    port_L_item: dict[int, tuple[str, int]] = {}
    if wall["左"]:
        for ys, item, rate in ore_L:
            if rate > 0:
                cov_L0.update((ys, ys + 1, ys + 2))
                front_L1.add(ys + 1)
                port_L_item[ys + 1] = (item, rate)

    dL = 0
    if x0 == 0 and wall["左"] and W >= 2:
        if _max_free_run(y0, y1, cov_L0) < 4 and _max_free_run(y0, y1, front_L1) < 4:
            dL = 2

    # 下墙活跃取货口双行剥离
    cov_BH1 = {x for (x, y) in empty_cells if y == H - 1}
    front_BH2 = {x for (x, y) in empty_cells if y == H - 2}
    port_B_item: dict[int, tuple[str, int]] = {}
    if wall["下"]:
        for xs, item, rate in ore_B:
            if rate > 0:
                cov_BH1.update((xs, xs + 1, xs + 2))
                front_BH2.add(xs + 1)
                port_B_item[xs + 1] = (item, rate)

    dB = 0
    if y1 == H - 1 and wall["下"] and H >= 2:
        if _max_free_run(x0, x1, cov_BH1) < 4 and _max_free_run(x0, x1, front_BH2) < 4:
            dB = 2

    x_lo, x_hi = x0 + dL, x1
    y_lo, y_hi = y0, y1 - dB
    W_eff = x_hi - x_lo + 1
    H_eff = y_hi - y_lo + 1

    if H_eff > 5:
        return None, None
    if H_eff < 4:
        return H_eff - 4, None
    if H_eff == 4 and M_cnt > 0:
        return H_eff - 5, None

    # 1) 正交占宽与整桩分列界
    ky_lo = y_lo + (H_eff - 4)
    ky_hi = y_hi - (H_eff - 4)

    forb_for_pole = set(empty_cells)
    if wall["左"]:
        for y in cov_L0:
            forb_for_pole.add((0, y))
        for y in port_L_item:
            forb_for_pole.add((1, y))
    if wall["下"]:
        for x in cov_BH1:
            forb_for_pole.add((x, H - 1))
        for x in port_B_item:
            forb_for_pole.add((x, H - 2))

    if known_poles is not None:
        pole_cols_set: set[int] = set()
        for px, py in known_poles:
            if max(py, ky_lo) <= min(py + 1, ky_hi):
                for xx in (px, px + 1):
                    if x_lo <= xx <= x_hi:
                        pole_cols_set.add(xx)
        pole_cols = len(pole_cols_set)
        span_slack = W_eff - (6 * L_cnt + 5 * M_cnt + pole_cols)
    else:
        pole_cols = 0
        if self_powered:
            valid_poles = [
                (px, py)
                for px in range(x0, x1)
                for py in range(y0, y1)
                if all((px + a, py + b) not in forb_for_pole for a in (0, 1) for b in (0, 1))
            ]
            if not valid_poles:
                return -2, None
            if all(max(py, ky_lo) <= min(py + 1, ky_hi) for _, py in valid_poles):
                pole_cols = min(
                    sum(1 for xx in (px, px + 1) if x_lo <= xx <= x_hi)
                    for px, _ in valid_poles
                )
        span_slack = W_eff - (6 * L_cnt + 5 * M_cnt + pole_cols)

    if W_eff < 6:
        return span_slack, W_eff - 6

    # 边界过量汇总辅助
    bnd_tot = Counter()
    for (s, io, _g), v in bnd_flow.items():
        bnd_tot[(s, io)] += v

    def lat_cap_row(xu: int, y_cor: int, io: str, item: str | None) -> int:
        """单排走廊 [xu, xu+5] x {y_cor} 左右两端在方向 io（进/出走廊）上的流量上限。"""
        # 左端 (xu-1, y_cor) <-> (xu, y_cor)
        if xu == 0:
            if wall["左"]:
                cap_l = 0
            else:
                cap_l = min(20, bnd_tot[("左", io)] if item is None else bnd_flow.get(("左", io, item), 0))
        elif (xu - 1, y_cor) in empty_cells:
            cap_l = 0
        elif xu == 1 and wall["左"] and (y_cor in cov_L0):
            if y_cor in port_L_item:
                p_it, p_rt = port_L_item[y_cor]
                if io == "出":
                    cap_l = 0
                else:
                    cap_l = min(20, p_rt) if (item in (None, p_it)) else 0
            else:
                cap_l = 0
        else:
            cap_l = 20

        # 右端 (xu+5, y_cor) <-> (xu+6, y_cor)
        xr = xu + 5
        if xr == W - 1:
            if wall["右"]:
                cap_r = 0
            else:
                cap_r = min(20, bnd_tot[("右", io)] if item is None else bnd_flow.get(("右", io, item), 0))
        elif (xr + 1, y_cor) in empty_cells:
            cap_r = 0
        else:
            cap_r = 20
        return cap_l + cap_r

    def leak_H1(xu: int, io: str, item: str | None) -> int:
        """当 dB == 2 且 y_u + 3 == H - 3 时，6x2 盒 [xu, xu+5] x {H-2, H-1} 在第 H-1 行的左右侧漏流量上限。"""
        # 左端 (xu-1, H-1) <-> (xu, H-1)
        if xu in cov_BH1 or (xu, H - 1) in empty_cells:
            lk_l = 0
        elif xu == 0:
            if wall["左"]:
                lk_l = 0
            else:
                lk_l = min(20, bnd_tot[("左", io)] if item is None else bnd_flow.get(("左", io, item), 0))
        elif (xu - 1) in cov_BH1 or (xu - 1, H - 1) in empty_cells:
            lk_l = 0
        else:
            lk_l = 20

        # 右端 (xu+5, H-1) <-> (xu+6, H-1)
        xr = xu + 5
        if xr in cov_BH1 or (xr, H - 1) in empty_cells:
            lk_r = 0
        elif xr == W - 1:
            if wall["右"]:
                lk_r = 0
            else:
                lk_r = min(20, bnd_tot[("右", io)] if item is None else bnd_flow.get(("右", io, item), 0))
        elif (xr + 1) in cov_BH1 or (xr + 1, H - 1) in empty_cells:
            lk_r = 0
        else:
            lk_r = 20
        return lk_l + lk_r

    def eval_top_face(xu: int, yu: int, io_top: str, phi_top: dict[str, int]) -> int:
        tot = sum(phi_top.values())
        if yu == y0:
            # 直顶 y0-1
            if y0 > 0 or wall["上"]:
                return -tot
            sl = 120 - tot
            for g, req in phi_top.items():
                if req > 0:
                    sl = min(sl, bnd_flow.get(("上", io_top, g), 0) - req)
            return sl
        else:
            # yu == y0 + 1：单排 6x1 走廊 [xu, xu+5] x {y0}
            y_cor = y0
            lat_all = lat_cap_row(xu, y_cor, io_top, None)
            if y0 > 0 or wall["上"]:
                sl = lat_all - tot
                for g, req in phi_top.items():
                    if req > 0:
                        sl = min(sl, lat_cap_row(xu, y_cor, io_top, g) - req)
                return sl
            else:
                # 顶部 6 格边可与窗外 "上" 交换
                ext_su = min(120, sum(bnd_flow.get(("上", io_top, g), 0) for g, req in phi_top.items() if req > 0))
                sl = (lat_all + ext_su) - tot
                for g, req in phi_top.items():
                    if req > 0:
                        ext_g = min(120, bnd_flow.get(("上", io_top, g), 0))
                        sl = min(sl, lat_cap_row(xu, y_cor, io_top, g) + ext_g - req)
                return sl

    def eval_bot_face(xu: int, yu: int, io_bot: str, phi_bot: dict[str, int]) -> int:
        tot = sum(phi_bot.values())
        yb = yu + 3
        if dB == 0:
            if yb == y1:
                if y1 < H - 1 or wall["下"]:
                    return -tot
                sl = 120 - tot
                for g, req in phi_bot.items():
                    if req > 0:
                        sl = min(sl, bnd_flow.get(("下", io_bot, g), 0) - req)
                return sl
            else:
                # yb == y1 - 1：单排 6x1 走廊 [xu, xu+5] x {y1}
                y_cor = y1
                lat_all = lat_cap_row(xu, y_cor, io_bot, None)
                if y1 < H - 1 or wall["下"]:
                    # 注意：即便 wall["下"]==True 时 y1==H-1 上有零星原矿取货口，6x4 大机配方均不耗不产原矿；
                    # 若有非原矿取货口则保守加上该口同货产量（对出边则扣减该口注入量）
                    if y1 == H - 1 and wall["下"] and port_B_item:
                        if io_bot == "出":
                            v_inj = sum(rt for px, (_it, rt) in port_B_item.items() if xu <= px <= xu + 5)
                            return lat_all - (tot + v_inj)
                        else:
                            sup_su = sum(rt for px, (it, rt) in port_B_item.items() if xu <= px <= xu + 5 and phi_bot.get(it, 0) > 0)
                            sl = (lat_all + sup_su) - tot
                            for g, req in phi_bot.items():
                                if req > 0:
                                    sup_g = sum(rt for px, (it, rt) in port_B_item.items() if xu <= px <= xu + 5 and it == g)
                                    sl = min(sl, lat_cap_row(xu, y_cor, io_bot, g) + sup_g - req)
                            return sl
                    sl = lat_all - tot
                    for g, req in phi_bot.items():
                        if req > 0:
                            sl = min(sl, lat_cap_row(xu, y_cor, io_bot, g) - req)
                    return sl
                else:
                    ext_su = min(120, sum(bnd_flow.get(("下", io_bot, g), 0) for g, req in phi_bot.items() if req > 0))
                    sl = (lat_all + ext_su) - tot
                    for g, req in phi_bot.items():
                        if req > 0:
                            ext_g = min(120, bnd_flow.get(("下", io_bot, g), 0))
                            sl = min(sl, lat_cap_row(xu, y_cor, io_bot, g) + ext_g - req)
                    return sl
        else:
            # dB == 2（wall["下"] == True 且 y1 == H - 1，y_hi == H - 3）
            if yb == H - 4:
                # H_eff == 5 且 yu == y_lo：底侧隔着 H-3 与 H-2 两行，仅受 6 口速率上限 120 约束
                return 120 - tot
            else:
                # yb == H - 3：6x2 盒 [xu, xu+5] x {H-2, H-1}
                lat_all = lat_cap_row(xu, H - 2, io_bot, None) + leak_H1(xu, io_bot, None)
                if io_bot == "出":
                    v_inj = sum(rt for px, (_it, rt) in port_B_item.items() if xu <= px <= xu + 5)
                    return lat_all - (tot + v_inj)
                else:
                    sup_su = sum(rt for px, (it, rt) in port_B_item.items() if xu <= px <= xu + 5 and phi_bot.get(it, 0) > 0)
                    sl = (lat_all + sup_su) - tot
                    for g, req in phi_bot.items():
                        if req > 0:
                            sup_g = sum(rt for px, (it, rt) in port_B_item.items() if xu <= px <= xu + 5 and it == g)
                            loc_g = lat_cap_row(xu, H - 2, io_bot, g) + leak_H1(xu, io_bot, g)
                            sl = min(sl, loc_g + sup_g - req)
                    return sl

    x_candidates = list(range(x_lo, x_hi - 4))
    y_candidates = list(range(y_lo, y_hi - 2))  # len 1 (H_eff=4) or 2 (H_eff=5)

    flow_slack = None
    forced_top_kiss: dict[str, list[dict[str, int]]] = {"进": [], "出": []}
    forced_bot_kiss: dict[str, list[dict[str, int]]] = {"进": [], "出": []}
    forced_bot_ore_out: list[int] = []

    for need_d, make_d in large_machs:
        best_u = None
        feas_modes = []
        for yu in y_candidates:
            for ori in (0, 1):  # 0: 上进下出, 1: 下进上出
                io_top, phi_top = ("进", need_d) if ori == 0 else ("出", make_d)
                io_bot, phi_bot = ("出", make_d) if ori == 0 else ("进", need_d)
                best_mode = max(
                    min(eval_top_face(xu, yu, io_top, phi_top), eval_bot_face(xu, yu, io_bot, phi_bot))
                    for xu in x_candidates
                )
                best_u = best_mode if best_u is None else max(best_u, best_mode)
                if best_mode >= 0:
                    feas_modes.append((yu, ori))
        flow_slack = best_u if flow_slack is None else min(flow_slack, best_u)

        if feas_modes:
            if y0 == 0 and not wall["上"]:
                if all(yu == y0 and ori == 0 for yu, ori in feas_modes):
                    forced_top_kiss["进"].append(need_d)
                elif all(yu == y0 and ori == 1 for yu, ori in feas_modes):
                    forced_top_kiss["出"].append(make_d)
            if dB == 0 and y1 == H - 1 and not wall["下"]:
                if all(yu + 3 == y1 and ori == 0 for yu, ori in feas_modes):
                    forced_bot_kiss["出"].append(make_d)
                elif all(yu + 3 == y1 and ori == 1 for yu, ori in feas_modes):
                    forced_bot_kiss["进"].append(need_d)
            if dB == 2 and all(yu + 3 == H - 3 and ori == 0 for yu, ori in feas_modes):
                forced_bot_ore_out.append(sum(make_d.values()))

    # 多台被迫共抢同一开边直顶过量
    for io_s, lst in forced_top_kiss.items():
        if len(lst) >= 2:
            tot_by_g = Counter()
            for d in lst:
                for g, v in d.items():
                    if v > 0:
                        tot_by_g[g] += v
            for g, req in tot_by_g.items():
                flow_slack = min(flow_slack, bnd_flow.get(("上", io_s, g), 0) - req)

    for io_s, lst in forced_bot_kiss.items():
        if len(lst) >= 2:
            tot_by_g = Counter()
            for d in lst:
                for g, v in d.items():
                    if v > 0:
                        tot_by_g[g] += v
            for g, req in tot_by_g.items():
                flow_slack = min(flow_slack, bnd_flow.get(("下", io_s, g), 0) - req)

    # 多台被迫共排 dB==2 矿前 6x2 盒出货走廊
    if len(forced_bot_ore_out) >= 2:
        gains = [
            lat_cap_row(xu, H - 2, "出", None)
            + leak_H1(xu, "出", None)
            - sum(rt for px, (_it, rt) in port_B_item.items() if xu <= px <= xu + 5)
            for xu in x_candidates
        ]
        max_gain_sum = _max_k_disjoint_len6(gains, len(forced_bot_ore_out))
        req_sum = sum(forced_bot_ore_out)
        if max_gain_sum is None:
            flow_slack = min(flow_slack, -req_sum)
        else:
            flow_slack = min(flow_slack, max_gain_sum - req_sum)

    return span_slack, flow_slack


def _eval_c08_both_axes(
    W: int,
    H: int,
    wall: dict[str, bool],
    empty_cells: set[tuple[int, int]],
    ore_L: list[tuple[int, str, int]],
    ore_B: list[tuple[int, str, int]],
    bnd_flow: dict[tuple[str, str, str], int],
    large_machs: list[tuple[dict[str, int], dict[str, int]]],
    M_cnt: int,
    known_poles: list[tuple[int, int]] | None,
    self_powered: bool,
) -> dict[str, int] | None:
    """同时核验原坐标（H_eff in {4,5}）与反对角线镜像（W_eff in {4,5}，即 (x',y')=(H-1-y, W-1-x)）。"""
    sp1, fl1 = _eval_horizontal_strip(
        W, H, wall, empty_cells, ore_L, ore_B, bnd_flow, large_machs, M_cnt, known_poles, self_powered
    )

    # 反对角线镜像 (x', y') = (H - 1 - y, W - 1 - x)：
    # 原 "右"(x=W-1) <-> 新 "上'"(y'=0)；原 "左"(x=0) <-> 新 "下'"(y'=W-1=H'-1)
    # 原 "下"(y=H-1) <-> 新 "左'"(x'=0)；原 "上"(y=0) <-> 新 "右'"(x'=H-1=W'-1)
    side_map = {"右": "上", "左": "下", "下": "左", "上": "右"}
    wall_t = {side_map[s]: v for s, v in wall.items()}
    empty_t = {(H - 1 - y, W - 1 - x) for (x, y) in empty_cells}
    ore_L_t = [(W - 3 - xs, it, rt) for (xs, it, rt) in ore_B]
    ore_B_t = [(H - 3 - ys, it, rt) for (ys, it, rt) in ore_L]
    bnd_t = {(side_map[s], io, g): v for (s, io, g), v in bnd_flow.items()}
    poles_t = [(H - 2 - py, W - 2 - px) for (px, py) in known_poles] if known_poles is not None else None

    sp2, fl2 = _eval_horizontal_strip(
        H, W, wall_t, empty_t, ore_L_t, ore_B_t, bnd_t, large_machs, M_cnt, poles_t, self_powered
    )

    spans = [v for v in (sp1, sp2) if v is not None]
    flows = [v for v in (fl1, fl2) if v is not None]
    if not spans and not flows:
        return None
    out = {}
    if spans:
        out["C08_窄带正交占宽与整桩分列界"] = min(spans)
    if flows:
        out["C08_窄带大机单排走廊与直顶流量界"] = min(flows)
    return out


def 式(k):
    """扫.py 接口：仅用窗 k 自身信息（绝不访问 k.r 窗外字段）评估 C08。"""
    if not k.机:
        return None

    # 统计整台在窗内的各机器实际进出口流量（单位 1/20 件/tick）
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

    in_flows = [Counter() for _ in wholly_in]
    out_flows = [Counter() for _ in wholly_in]

    for fl in k.流:
        if fl.速 <= 0:
            continue
        src = (fl.x, fl.y)
        dx, dy = STEP[fl.向]
        dst = (fl.x + dx, fl.y + dy)
        if src in cell_owner:
            out_flows[cell_owner[src]][fl.货] += fl.速
        if dst in cell_owner:
            in_flows[cell_owner[dst]][fl.货] += fl.速

    bnd_flow = Counter()
    for ov in k.过:
        if ov.速 <= 0:
            continue
        bnd_flow[(ov.边, ov.向, ov.货)] += ov.速
        c_in = (
            (0, ov.格) if ov.边 == "左"
            else (k.W - 1, ov.格) if ov.边 == "右"
            else (ov.格, 0) if ov.边 == "上"
            else (ov.格, k.H - 1)
        )
        if c_in in cell_owner:
            if ov.向 == "进":
                in_flows[cell_owner[c_in]][ov.货] += ov.速
            else:
                out_flows[cell_owner[c_in]][ov.货] += ov.速

    large_machs = []
    M_cnt = 0
    for idx, m in enumerate(wholly_in):
        nd, mk = dict(in_flows[idx]), dict(out_flows[idx])
        if not nd and not mk:
            continue
        if {m.w, m.h} == {6, 4}:
            large_machs.append((nd, mk))
        elif (m.w, m.h) == (5, 5):
            M_cnt += 1

    if not large_machs:
        return None

    # 提取窗内左、下墙活跃仓库取货口
    out_edge_map: dict[tuple[int, int, str], tuple[str, int]] = {}
    for fl in k.流:
        if fl.速 > 0:
            prev_it, prev_v = out_edge_map.get((fl.x, fl.y, fl.向), (fl.货, 0))
            out_edge_map[(fl.x, fl.y, fl.向)] = (prev_it, prev_v + fl.速)

    ore_L, ore_B = [], []
    for f in k.定:
        if f.类 != "仓库取货口":
            continue
        if k.墙["左"] and f.x == 0 and (f.w, f.h) == (1, 3) and 0 <= f.y and f.y + 3 <= k.H:
            it, rt = out_edge_map.get((0, f.y + 1, "右"), ("源矿", 0))
            if rt > 0:
                ore_L.append((f.y, it, rt))
        elif k.墙["下"] and f.y == k.H - 1 and (f.w, f.h) == (3, 1) and 0 <= f.x and f.x + 3 <= k.W:
            it, rt = out_edge_map.get((f.x + 1, k.H - 1, "上"), ("源矿", 0))
            if rt > 0:
                ore_B.append((f.x, it, rt))

    return _eval_c08_both_axes(
        W=k.W,
        H=k.H,
        wall=k.墙,
        empty_cells=set(k.空地格),
        ore_L=ore_L,
        ore_B=ore_B,
        bnd_flow=dict(bnd_flow),
        large_machs=large_machs,
        M_cnt=M_cnt,
        known_poles=list(k.内桩),
        self_powered=bool(k.自供),
    )


def 合同式(c):
    """咬合.py 接口：与 式(k) 调用同一套 _eval_c08_both_axes 闭式引擎。"""
    from blocks.catalog import SPECS, size

    large_machs = []
    M_cnt = 0
    for spec_name, cnt in c.规格.items():
        if cnt <= 0:
            continue
        sz = size(spec_name)
        if set(sz) == {6, 4}:
            sp = SPECS[spec_name]
            nd = {it: rt for it, rt, *_ in sp["进货"]}
            mk = {it: rt for it, rt, *_ in sp["出货"]}
            for _ in range(cnt):
                large_machs.append((nd, mk))
        elif sz == (5, 5):
            M_cnt += cnt

    if not large_machs:
        return None

    W, H = c.W, c.H
    empty_cells = {
        (xx, yy)
        for rx, ry, rw, rh in c.d.get("空地", ())
        for xx in range(max(0, rx), min(W, rx + rw))
        for yy in range(max(0, ry), min(H, ry + rh))
    }

    bnd_flow = Counter()
    for s, io, g, v, *_ in c.过:
        if v > 0:
            bnd_flow[(s, io, g)] += v

    walls = c.d.get("墙口", ())
    quota = c.d.get("配额", {})
    all_walls_active = bool(walls) and (
        (quota and sum(quota.values()) == len(walls) and all(k in RAW_ORES for k in quota if quota[k] > 0))
        or (not quota and all(w[2] in RAW_ORES for w in walls))
    )

    ore_L, ore_B = [], []
    if all_walls_active:
        x0, y0 = c.d["xy"]
        default_ore = next((k for k, v in quota.items() if v > 0), "源矿") if quota else "源矿"
        for side, st, item in walls:
            it = item if item is not None else default_ore
            if side == "左" and c.墙["左"]:
                ys = st - y0
                if 0 <= ys and ys + 3 <= H:
                    ore_L.append((ys, it, 20))
            elif side == "下" and c.墙["下"]:
                xs = st - x0
                if 0 <= xs and xs + 3 <= W:
                    ore_B.append((xs, it, 20))

    res = _eval_c08_both_axes(
        W=W,
        H=H,
        wall=c.墙,
        empty_cells=empty_cells,
        ore_L=ore_L,
        ore_B=ore_B,
        bnd_flow=dict(bnd_flow),
        large_machs=large_machs,
        M_cnt=M_cnt,
        known_poles=None,
        self_powered=c.供电 in ("self_contained", "自供"),
    )
    if res is None:
        return None
    return min(res.values())


def _run_xiaoge_checks():
    """第 4 关（主动造反例：混带、许桥、半载全放开）与第 6 关（+1 收紧立刻给图并过自核）。"""
    sys.path.insert(0, "~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/00-Claude-检查方案与门禁")
    from 小格 import 小格, 自核
    from 扫 import 块

    print("=== C08 小格.py 反例搜索与 +1 紧性核验（专带=False, 禁桥=False, 满载=False）===")
    t0 = time.time()

    # 1. 正交占宽与整桩分列界：7x5 自供放 1 台 6x4 大机（6*1 + 2 = 8 > 7）应无解；放宽 +1 到 8x5 立刻有解且自核零错
    g1_bad = 小格(7, 5, 墙="", 型={"研磨机:致密蓝铁粉末": 1}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g1_bad.m.add(g1_bad.台() >= 1)
    r1_bad = g1_bad.解(秒=20, 核=4)
    print(f"[1a 反例搜索] 7x5 自供 1 台研磨机 (余量 7-8=-1): {r1_bad} ({g1_bad.秒:.2f}s)")
    assert r1_bad == "无解", f"Expected 无解, got {r1_bad}"

    g1_tight = 小格(8, 5, 墙="", 型={"研磨机:致密蓝铁粉末": 1}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g1_tight.m.add(g1_tight.台() >= 1)
    r1_tight = g1_tight.解(秒=20, 核=4)
    errs1 = 自核(r1_tight)
    sl1 = 式(块(r1_tight))
    print(f"[1b +1紧性]   8x5 自供 1 台研磨机 (余量 8-8=0): 有解, 自核={errs1}, 式余量={sl1} ({g1_tight.秒:.2f}s)")
    assert errs1 == [] and sl1["C08_窄带正交占宽与整桩分列界"] == 0

    # 2. 正交占宽与 5x5 中机耦合：12x5 自供 1 大 + 1 中（6 + 5 + 2 = 13 > 12）应无解；放宽 +1 到 13x5 立刻有解
    g2_bad = 小格(12, 5, 墙="", 型={"研磨机:致密蓝铁粉末": 1, "采种机:砂叶种子": 1}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g2_bad.m.add(g2_bad.台("研磨机:致密蓝铁粉末") >= 1)
    g2_bad.m.add(g2_bad.台("采种机:砂叶种子") >= 1)
    r2_bad = g2_bad.解(秒=25, 核=4)
    print(f"[2a 反例搜索] 12x5 自供 1 研磨机 + 1 采种机 (余量 12-13=-1): {r2_bad} ({g2_bad.秒:.2f}s)")
    assert r2_bad == "无解", f"Expected 无解, got {r2_bad}"

    g2_tight = 小格(13, 5, 墙="", 型={"研磨机:致密蓝铁粉末": 1, "采种机:砂叶种子": 1}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g2_tight.m.add(g2_tight.台("研磨机:致密蓝铁粉末") >= 1)
    g2_tight.m.add(g2_tight.台("采种机:砂叶种子") >= 1)
    r2_tight = g2_tight.解(秒=25, 核=4)
    errs2 = 自核(r2_tight)
    sl2 = 式(块(r2_tight))
    print(f"[2b +1紧性]   13x5 自供 1 研磨机 + 1 采种机 (余量 13-13=0): 有解, 自核={errs2}, 式余量={sl2} ({g2_tight.秒:.2f}s)")
    assert errs2 == [] and sl2["C08_窄带正交占宽与整桩分列界"] == 0

    # 3. 窄带朝向锁定 + 6x1 走廊排除 -> 强迫直顶底边：
    # 8x5 墙="上" 自供 1 台满载封装机 (进料=100=40钢制零件+60致密源石粉末, 出料=4电池), 左/右/下三边全开！
    # 因 y=0 为上死墙，y_u=1 时顶部 6x1 走廊容量仅 40 < 100，故上边只能作出边，进边被迫直顶 y=4 底边，必须 过量("下","进") >= 100！
    g3_bad = 小格(8, 5, 墙="上", 型={"封装机:高容谷地电池": 1}, 供="自供", 专带=False, 满载=True, 禁桥=False)
    g3_bad.m.add(g3_bad.台() >= 1)
    g3_bad.m.add(g3_bad.过量("下", "进") <= 99)
    r3_bad = g3_bad.解(秒=25, 核=4)
    print(f"[3a 反例搜索] 8x5 墙='上' 自供 1 满载封装机且下边进量<=99 (左/右全开, 余量 99-100=-1): {r3_bad} ({g3_bad.秒:.2f}s)")
    assert r3_bad == "无解", f"Expected 无解, got {r3_bad}"

    g3_tight = 小格(8, 5, 墙="上", 型={"封装机:高容谷地电池": 1}, 供="自供", 专带=False, 满载=True, 禁桥=False)
    g3_tight.m.add(g3_tight.台() >= 1)
    g3_tight.m.add(g3_tight.过量("下", "进") <= 100)
    r3_tight = g3_tight.解(秒=25, 核=4)
    errs3 = 自核(r3_tight)
    sl3 = 式(块(r3_tight))
    print(f"[3b +1紧性]   8x5 墙='上' 自供 1 满载封装机且下边进量<=100 (余量 100-100=0): 有解, 自核={errs3}, 式余量={sl3} ({g3_tight.秒:.2f}s)")
    assert errs3 == [] and sl3["C08_窄带正交占宽与整桩分列界"] == 0 and sl3["C08_窄带大机单排走廊与直顶流量界"] == 0

    # 4. 单排 6x1 走廊两侧端 40 份/tick 容量直接取等：
    # 8x5 墙="上" 自供 1 台灌装机，下边进量=0（进料只能从左、右两侧端喂入 y=0 的 6x1 单排走廊）：
    # 负荷 t>=15 (进料 60 > 40, 出料 >=3) 应无解；负荷 t=10 (进料 40 == 40, 出料 2) 立刻有解且双项余量同时取 0！
    g4_bad = 小格(8, 5, 墙="上", 型={"灌装机:精选荞愈胶囊": 1}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g4_bad.m.add(g4_bad.台() >= 1)
    g4_bad.m.add(g4_bad.过量("下", "进") == 0)
    g4_bad.m.add(sum(g4_bad.load) >= 15)
    r4_bad = g4_bad.解(秒=25, 核=4)
    print(f"[4a 反例搜索] 8x5 墙='上' 下边零进料 1 台灌装机负荷t>=15 (进料60>走廊上限40): {r4_bad} ({g4_bad.秒:.2f}s)")
    assert r4_bad == "无解", f"Expected 无解, got {r4_bad}"

    g4_tight = 小格(8, 5, 墙="上", 型={"灌装机:精选荞愈胶囊": 1}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g4_tight.m.add(g4_tight.台() >= 1)
    g4_tight.m.add(g4_tight.过量("下", "进") == 0)
    g4_tight.m.add(sum(g4_tight.load) >= 10)
    r4_tight = g4_tight.解(秒=25, 核=4)
    errs4 = 自核(r4_tight)
    sl4 = 式(块(r4_tight))
    print(f"[4b +1紧性]   8x5 墙='上' 下边零进料 1 台灌装机负荷t=10 (进料40==走廊上限40): 有解, 自核={errs4}, 式余量={sl4} ({g4_tight.秒:.2f}s)")
    assert errs4 == [] and sl4["C08_窄带正交占宽与整桩分列界"] == 0 and sl4["C08_窄带大机单排走廊与直顶流量界"] == 0

    print("\n--- 取等紧致布局 3b 可视化 (8x5 墙='上' 自供 1 满载封装机, 占宽与直顶流量双项余量同时取 0) ---")
    print(块(r3_tight).画())
    print("\n--- 取等紧致布局 4b 可视化 (8x5 墙='上' 自供 1 半载灌装机, 占宽与 6x1 走廊 40 容量双项余量同时取 0) ---")
    print(块(r4_tight).画())
    print(f"C08 小格.py 全部核验通过，耗时 {time.time() - t0:.2f}s")


if __name__ == "__main__":
    _run_xiaoge_checks()
