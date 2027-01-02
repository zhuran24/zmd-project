#!/usr/bin/env python3
"""
C12（化学计量反应链守恒与刚体有界跨距跳跃联立界）独立门禁复算脚本。
同时提供：
  - `式(k)`：供 `00-Claude-检查方案与门禁/扫.py` 在全部 11,937 张真图、303,885 个窗上核验（返回折合运输格余量 >= 0）；
  - `合同式(c)`：供 `00-Claude-检查方案与门禁/咬合.py` 在 4,169 个旧分块与已知死题库上核验（严格按条文第 2 节计算，不预设 closed=True）；
  - 直接执行 `python3 -B c12_check.py`：运行 `小格.py` 第 4 关（`专带=False, 供="不管", 满载=False, 禁桥=False` 主动穷尽搜反例 -> 全部证明 INFEASIBLE `无解`，外加反应链多机串联/对向双链/混带/桥对抗最优验证）
    与第 6 关（分别将单轴反应链跨距界与双轴拐弯反应链联立界右端收紧 1 格 -> `小格.py` 立刻给出 `自核(r) == []` 的紧取等合法图）。
"""
from __future__ import annotations

from collections import Counter, defaultdict
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

REPO = Path("~/zmd-work/约束与任务制-20261230")
GATE_DIR = Path("~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/00-Claude-检查方案与门禁")
sys.path.insert(0, str(GATE_DIR))
sys.path.insert(0, str(REPO / "求解器/分块法"))

from ortools.sat.python import cp_model as cp  # noqa: E402
from blocks.catalog import BOX_SIDE, CORE_SIDE, ORES, PRODUCTS, SPECS, size  # noqa: E402
from blocks.upper.accounts import STEPS  # noqa: E402

X_SIDES = ("左", "右")
Y_SIDES = ("上", "下")
AX = {"左": "X", "右": "X", "上": "Y", "下": "Y"}
STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}
OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}


def ceil20(v: int) -> int:
    return 0 if v <= 0 else (v + 19) // 20


def q_min_240(flow_240: int) -> int:
    """
    单位换算：流量乘 20，整数权重 w_g in [0, 12]（对应有理权重 lambda_g = w_g / 12 in [0, 1]）=> 1 件/tick 满权对应 UNIT = 240。
    计算 Hardy-Littlewood 最小重排下界：
      Q_min(F) = min_{0 <= u(x) <= 240, sum_x u(x) = F} sum_{x >= 0} x * u(x) = 240 * m*(m-1)//2 + m * rem,
    其中 m = F // 240, rem = F % 240。
    """
    if flow_240 <= 0:
        return 0
    m, rem = divmod(flow_240, 240)
    return 240 * (m * (m - 1) // 2) + m * rem


def q_max_240(span: int, flow_240: int) -> int:
    """
    计算 Hardy-Littlewood 最大重排上界：
      Q_max(span, F) = max_{0 <= v(x) <= 240, sum_{x=0..span-1} v(x) <= F} sum_{x=0..span-1} x * v(x)
                     = (span - 1) * F' - Q_min(F'), 其中 F' = min(F, 240 * span)。
    """
    if flow_240 <= 0 or span <= 1:
        return 0
    f_clamped = min(flow_240, 240 * span)
    return (span - 1) * f_clamped - q_min_240(f_clamped)


# 显式有限化学计量权重基（每项均满足 0 <= w_g <= 12，即 0 <= lambda_g = w_g/12 <= 1，故对任意多货混带均无损成立！）
CHAIN_BASIS_12: dict[str, list[dict[str, int]]] = {
    "铁": [
        {},
        # 铁系全部配方（1->1 精炼/粉碎/炼钢/配件，2->1 研磨/塑形，2+3->0.2 封装，2+2->0.2 灌装）均为收缩型，全链满权 12 零净创生
        {"蓝铁矿": 12, "蓝铁块": 12, "蓝铁粉末": 12, "致密蓝铁粉末": 12, "钢块": 12, "钢制零件": 12, "钢质瓶": 12},
    ],
    "源": [
        {},
        # 源石系全部配方（1->1 粉碎，2+1->1 研磨，2+3->0.2 封装）均为收缩型，全链满权 12 零净创生
        {"源矿": 12, "源石粉末": 12, "致密源石粉末": 12},
    ],
    "荞": [
        {},
        # 采种 1(12)->2(6)、粉碎 1(12)->2(6)、研磨 2(6)->1(12) 全部零净创生（种植 1(6)->1(12) 按 surplus=+6 精确补偿）
        {"荞花种子": 6, "荞花": 12, "荞花粉末": 6, "细磨荞花粉末": 12},
        # 荞花粉末满权变体（在无荞花粉碎机的研磨/灌装块上满权无损；含粉碎机时自动按 surplus=+12 合法补偿）
        {"荞花种子": 6, "荞花": 12, "荞花粉末": 12, "细磨荞花粉末": 12},
    ],
    "砂": [
        {},
        # 采种 1(12)->2(6)、粉碎 1(12)->3(4) 全部零净创生
        {"砂叶种子": 6, "砂叶": 12, "砂叶粉末": 4},
        # 砂叶粉末满权变体（在仅外进砂叶粉末供研磨的子块上满权无损；含砂叶粉碎机时自动按 surplus=+24 合法补偿）
        {"砂叶种子": 6, "砂叶": 12, "砂叶粉末": 12},
    ],
    "成": [
        {},
        {"高容谷地电池": 12, "精选荞愈胶囊": 12},
    ],
}


def build_lambda_catalog_12() -> list[dict[str, int]]:
    cat: list[dict[str, int]] = []
    for a in CHAIN_BASIS_12["铁"]:
        for b in CHAIN_BASIS_12["源"]:
            for c in CHAIN_BASIS_12["荞"]:
                for d in CHAIN_BASIS_12["砂"]:
                    for e in CHAIN_BASIS_12["成"]:
                        if not (a or b or c or d or e):
                            continue
                        w: dict[str, int] = {}
                        w.update(a)
                        w.update(b)
                        w.update(c)
                        w.update(d)
                        w.update(e)
                        cat.append(w)
    return cat


LAMBDA_CATALOG_12 = build_lambda_catalog_12()


def extract_c12_window(k) -> dict:
    """在 `扫.py` 真图窗 k 上严格按条文第 2 节计算 C12 各分支余量。"""
    W, H = k.W, k.H
    T_B = len(k.运)

    active_bnd: set[tuple[str, str, int]] = set()
    Phi: dict[tuple[str, str, str], int] = Counter()
    pins_raw: list[tuple[str, str, str, int, int, int]] = []
    items_set: set[str] = set()

    for ov in k.过:
        if ov.速 <= 0:
            continue
        items_set.add(ov.货)
        active_bnd.add((ov.边, ov.向, ov.格))
        Phi[(ov.边, ov.向, ov.货)] += ov.速
        pins_raw.append((ov.边, ov.向, ov.货, ov.速, ov.格, ov.格))

    P_side_io: dict[tuple[str, str], int] = Counter()
    for s, io, _ in active_bnd:
        P_side_io[(s, io)] += 1

    L_X = min(P_side_io[("左", "进")], P_side_io[("左", "出")], P_side_io[("右", "进")], P_side_io[("右", "出")], H)
    L_Y = min(P_side_io[("上", "进")], P_side_io[("上", "出")], P_side_io[("下", "进")], P_side_io[("下", "出")], W)

    rig_cell: dict[tuple[int, int], int] = {}
    rigs: dict[int, dict] = {}
    uid = 0
    for m in k.机:
        uid += 1
        ax = "X" if m.出边 in X_SIDES else "Y"
        rigs[uid] = {"kind": "机", "w": m.w, "h": m.h, "ax": ax, "S": Counter(), "D": Counter(), "wl": False, "wb": False}
        for a in range(m.w):
            for b in range(m.h):
                rig_cell[(m.x + a, m.y + b)] = uid
    for f in k.定:
        uid += 1
        is_wl = f.类 == "仓库取货口" and f.w == 1 and f.h == 3 and f.x == 0
        is_wb = f.类 == "仓库取货口" and f.w == 3 and f.h == 1 and f.y + f.h == H
        rigs[uid] = {"kind": f.类, "w": f.w, "h": f.h, "ax": "MIX", "S": Counter(), "D": Counter(), "wl": is_wl, "wb": is_wb}
        for a in range(f.w):
            for b in range(f.h):
                if k.内(f.x + a, f.y + b):
                    rig_cell[(f.x + a, f.y + b)] = uid

    S_rig_ax: dict[tuple[str, str], int] = Counter()
    D_rig_ax: dict[tuple[str, str], int] = Counter()
    box_ax: dict[int, set[str]] = defaultdict(set)

    for fl in k.流:
        if fl.速 <= 0:
            continue
        items_set.add(fl.货)
        p = (fl.x, fl.y)
        dx, dy = STEP[fl.向]
        qpt = (fl.x + dx, fl.y + dy)
        ax = AX[fl.向]
        if fl.起 in ("机", "定") and p in rig_cell:
            u = rig_cell[p]
            rigs[u]["S"][fl.货] += fl.速
            S_rig_ax[(ax, fl.货)] += fl.速
            if rigs[u]["kind"] == "协议储存箱":
                box_ax[u].add(ax)
        if fl.止 in ("机", "定") and qpt in rig_cell:
            u = rig_cell[qpt]
            rigs[u]["D"][fl.货] += fl.速
            D_rig_ax[(ax, fl.货)] += fl.速
            if rigs[u]["kind"] == "协议储存箱":
                box_ax[u].add(ax)

    for ov in k.过:
        if ov.速 <= 0 or ov.里 not in ("机", "定"):
            continue
        cell = (
            (0, ov.格) if ov.边 == "左"
            else (W - 1, ov.格) if ov.边 == "右"
            else (ov.格, 0) if ov.边 == "上"
            else (ov.格, H - 1)
        )
        u = rig_cell[cell]
        ax = AX[ov.边]
        if ov.向 == "出":
            rigs[u]["S"][ov.货] += ov.速
            S_rig_ax[(ax, ov.货)] += ov.速
        else:
            rigs[u]["D"][ov.货] += ov.速
            D_rig_ax[(ax, ov.货)] += ov.速
        if rigs[u]["kind"] == "协议储存箱":
            box_ax[u].add(ax)

    for u, info in rigs.items():
        if info["kind"] == "协议储存箱":
            axs = box_ax.get(u, set())
            info["ax"] = next(iter(axs)) if len(axs) == 1 else "MIX"

    M_cap = Counter()
    for m in k.机:
        ax = AX[m.出边]
        plen = m.h if ax == "X" else m.w
        M_cap[(ax, "出")] += plen
        M_cap[(ax, "进")] += plen
    for f in k.定:
        for ax in ("X", "Y"):
            if f.类 == "协议储存箱":
                M_cap[(ax, "出")] += 3
                M_cap[(ax, "进")] += 3
            elif f.类 == "协议核心":
                M_cap[(ax, "出")] += 6
                M_cap[(ax, "进")] += 14
        if f.类 == "仓库取货口":
            if f.w == 1 and W == 1:
                M_cap[("X", "出")] += 1
            if f.h == 1 and H == 1:
                M_cap[("Y", "出")] += 1

    items = sorted(items_set)
    Dir_flow_20 = {}
    for ax, spair, span in (("X", X_SIDES, H), ("Y", Y_SIDES, W)):
        d_in = min(P_side_io[(spair[0], "进")] + P_side_io[(spair[1], "进")], M_cap[(ax, "进")], 2 * span)
        d_out = min(P_side_io[(spair[0], "出")] + P_side_io[(spair[1], "出")], M_cap[(ax, "出")], 2 * span)
        f_in = min(20 * d_in, sum(min(Phi[(spair[0], "进", g)] + Phi[(spair[1], "进", g)], D_rig_ax[(ax, g)]) for g in items))
        f_out = min(20 * d_out, sum(min(Phi[(spair[0], "出", g)] + Phi[(spair[1], "出", g)], S_rig_ax[(ax, g)]) for g in items))
        Dir_flow_20[ax] = min(f_in + f_out, 20 * min(d_in + d_out, 2 * span))

    Phi_rig_out = {ax: sum(S_rig_ax[(ax, g)] for g in items) for ax in ("X", "Y")}
    Phi_rig_in = {ax: sum(D_rig_ax[(ax, g)] for g in items) for ax in ("X", "Y")}
    Phi_bnd_in = {
        "X": sum(Phi[(s, "进", g)] for s in X_SIDES for g in items),
        "Y": sum(Phi[(s, "进", g)] for s in Y_SIDES for g in items),
    }
    Phi_bnd_out = {
        "X": sum(Phi[(s, "出", g)] for s in X_SIDES for g in items),
        "Y": sum(Phi[(s, "出", g)] for s in Y_SIDES for g in items),
    }

    hx_20 = max(0, Phi_rig_out["X"] + Phi_bnd_in["X"] - Dir_flow_20["X"], Phi_rig_in["X"] + Phi_bnd_out["X"] - Dir_flow_20["X"])
    hy_20 = max(0, Phi_rig_out["Y"] + Phi_bnd_in["Y"] - Dir_flow_20["Y"], Phi_rig_in["Y"] + Phi_bnd_out["Y"] - Dir_flow_20["Y"])

    there_max_240, back_max_240 = 0, 0
    down_max_240, up_max_240 = 0, 0

    if W >= 2 or H >= 2:
        for w_map in LAMBDA_CATALOG_12:
            if not any(g in w_map for g in items):
                continue
            wf = lambda s, io: sum(w_map.get(g, 0) * Phi[(s, io, g)] for g in items)
            fL_in, fL_out = wf("左", "进"), wf("左", "出")
            fR_in, fR_out = wf("右", "进"), wf("右", "出")
            fU_in, fU_out = wf("上", "进"), wf("上", "出")
            fD_in, fD_out = wf("下", "进"), wf("下", "出")

            if W >= 2:
                j_lr, j_rl = 0, 0
                for info in rigs.values():
                    lam_out = sum(w_map.get(g, 0) * v for g, v in info["S"].items())
                    lam_in = sum(w_map.get(g, 0) * v for g, v in info["D"].items())
                    if lam_out == 0:
                        continue
                    if info["wl"]:
                        j_lr += lam_out * 1
                        j_rl += lam_out * (W - 1)
                        continue
                    if info["kind"] in ("仓库取货口", "协议核心"):
                        j_lr += lam_out * (W - 1)
                        j_rl += lam_out * (W - 1)
                        continue
                    span_x = min(W - 1, (info["w"] + 1) if info["ax"] in ("X", "MIX") else (info["w"] - 1))
                    matched = min(lam_in, lam_out)
                    surplus = max(0, lam_out - lam_in)
                    jv = matched * span_x + surplus * (W - 1)
                    j_lr += jv
                    j_rl += jv

                u_out_r = max(q_min_240(fU_out), sum(w_map.get(g, 0) * v * lo for s, io, g, v, lo, _ in pins_raw if s == "上" and io == "出"))
                d_out_r = max(q_min_240(fD_out), sum(w_map.get(g, 0) * v * lo for s, io, g, v, lo, _ in pins_raw if s == "下" and io == "出"))
                u_in_r = min(q_max_240(W, fU_in), sum(w_map.get(g, 0) * v * min(W - 1, hi) for s, io, g, v, _, hi in pins_raw if s == "上" and io == "进"))
                d_in_r = min(q_max_240(W, fD_in), sum(w_map.get(g, 0) * v * min(W - 1, hi) for s, io, g, v, _, hi in pins_raw if s == "下" and io == "进"))

                u_out_l = max(q_min_240(fU_out), sum(w_map.get(g, 0) * v * max(0, (W - 1) - hi) for s, io, g, v, _, hi in pins_raw if s == "上" and io == "出"))
                d_out_l = max(q_min_240(fD_out), sum(w_map.get(g, 0) * v * max(0, (W - 1) - hi) for s, io, g, v, _, hi in pins_raw if s == "下" and io == "出"))
                u_in_l = min(q_max_240(W, fU_in), sum(w_map.get(g, 0) * v * min(W - 1, (W - 1) - lo) for s, io, g, v, lo, _ in pins_raw if s == "上" and io == "进"))
                d_in_l = min(q_max_240(W, fD_in), sum(w_map.get(g, 0) * v * min(W - 1, (W - 1) - lo) for s, io, g, v, lo, _ in pins_raw if s == "下" and io == "进"))

                there_max_240 = max(there_max_240, (W - 1) * (fR_out - fR_in) + u_out_r + d_out_r - u_in_r - d_in_r - j_lr)
                back_max_240 = max(back_max_240, (W - 1) * (fL_out - fL_in) + u_out_l + d_out_l - u_in_l - d_in_l - j_rl)

            if H >= 2:
                j_du, j_ud = 0, 0
                for info in rigs.values():
                    lam_out = sum(w_map.get(g, 0) * v for g, v in info["S"].items())
                    lam_in = sum(w_map.get(g, 0) * v for g, v in info["D"].items())
                    if lam_out == 0:
                        continue
                    if info["wb"]:
                        j_du += lam_out * (H - 1)
                        j_ud += lam_out * 1
                        continue
                    if info["kind"] in ("仓库取货口", "协议核心"):
                        j_du += lam_out * (H - 1)
                        j_ud += lam_out * (H - 1)
                        continue
                    span_y = min(H - 1, (info["h"] + 1) if info["ax"] in ("Y", "MIX") else (info["h"] - 1))
                    matched = min(lam_in, lam_out)
                    surplus = max(0, lam_out - lam_in)
                    jv = matched * span_y + surplus * (H - 1)
                    j_du += jv
                    j_ud += jv

                l_out_b = max(q_min_240(fL_out), sum(w_map.get(g, 0) * v * lo for s, io, g, v, lo, _ in pins_raw if s == "左" and io == "出"))
                r_out_b = max(q_min_240(fR_out), sum(w_map.get(g, 0) * v * lo for s, io, g, v, lo, _ in pins_raw if s == "右" and io == "出"))
                l_in_b = min(q_max_240(H, fL_in), sum(w_map.get(g, 0) * v * min(H - 1, hi) for s, io, g, v, _, hi in pins_raw if s == "左" and io == "进"))
                r_in_b = min(q_max_240(H, fR_in), sum(w_map.get(g, 0) * v * min(H - 1, hi) for s, io, g, v, _, hi in pins_raw if s == "右" and io == "进"))

                l_out_t = max(q_min_240(fL_out), sum(w_map.get(g, 0) * v * max(0, (H - 1) - hi) for s, io, g, v, _, hi in pins_raw if s == "左" and io == "出"))
                r_out_t = max(q_min_240(fR_out), sum(w_map.get(g, 0) * v * max(0, (H - 1) - hi) for s, io, g, v, _, hi in pins_raw if s == "右" and io == "出"))
                l_in_t = min(q_max_240(H, fL_in), sum(w_map.get(g, 0) * v * min(H - 1, (H - 1) - lo) for s, io, g, v, lo, _ in pins_raw if s == "左" and io == "进"))
                r_in_t = min(q_max_240(H, fR_in), sum(w_map.get(g, 0) * v * min(H - 1, (H - 1) - lo) for s, io, g, v, lo, _ in pins_raw if s == "右" and io == "进"))

                down_max_240 = max(down_max_240, (H - 1) * (fD_out - fD_in) + l_out_b + r_out_b - l_in_b - r_in_b - j_du)
                up_max_240 = max(up_max_240, (H - 1) * (fU_out - fU_in) + l_out_t + r_out_t - l_in_t - r_in_t - j_ud)

    psi_x_240 = max(there_max_240, back_max_240, there_max_240 + back_max_240 - 240 * max(0, W - 1) * L_X)
    psi_y_240 = max(down_max_240, up_max_240, down_max_240 + up_max_240 - 240 * max(0, H - 1) * L_Y)

    net_x = {
        g: Phi[("左", "进", g)] + Phi[("右", "进", g)] + S_rig_ax[("X", g)] - Phi[("左", "出", g)] - Phi[("右", "出", g)] - D_rig_ax[("X", g)]
        for g in items
    }
    turn = ceil20(sum(v for v in net_x.values() if v > 0)) + ceil20(sum(-v for v in net_x.values() if v < 0))

    mx_1 = (240 * (T_B + L_X) - (12 * hx_20 + psi_x_240)) / 240.0
    my_1 = (240 * (T_B + L_Y) - (12 * hy_20 + psi_y_240)) / 240.0
    tot_h_20 = max(
        0,
        Phi_rig_out["X"] + Phi_rig_out["Y"] + Phi_bnd_in["X"] + Phi_bnd_in["Y"] - (Dir_flow_20["X"] + Dir_flow_20["Y"]),
        Phi_rig_in["X"] + Phi_rig_in["Y"] + Phi_bnd_out["X"] + Phi_bnd_out["Y"] - (Dir_flow_20["X"] + Dir_flow_20["Y"]),
    )
    m_2 = (240 * (2 * T_B + L_X + L_Y) - (12 * tot_h_20 + psi_x_240 + psi_y_240 + 240 * turn)) / 480.0
    return {"mx_1": mx_1, "my_1": my_1, "m_2": m_2, "margin": min(mx_1, my_1, m_2)}


def 式(k) -> float:
    """`扫.py` 入口：返回 C12 折合运输格最小余量（>= 0 为满足）。"""
    return extract_c12_window(k)["margin"]


def solve_c12_contract(c, use_pin_win: bool = True, cheap_cut: bool = False) -> float:
    """
    `咬合.py` 入口：严格按 C12 条文第 2 节检验分块合同 c 是否存在满足 C12 的双轴朝向分配。
    绝不预设 closed=True。存在可行朝向返回 0.0，全部朝向均违反 C12 返回 -1.0。
    """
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
    Phi: dict[tuple[str, str, str], int] = Counter()
    items_set: set[str] = set(ORES) | set(PRODUCTS)
    pins_raw: list[tuple[str, str, str, int, int, int]] = []
    for row_p in c.过:
        s, io, g, v = row_p[:4]
        lo_p = row_p[4] if len(row_p) >= 6 else 0
        hi_p = row_p[5] if len(row_p) >= 6 else ((H - 1) if s in ("左", "右") else (W - 1))
        if v <= 0:
            continue
        P_side_io[(s, io)] += 1
        Phi[(s, io, g)] += v
        items_set.add(g)
        pins_raw.append((s, io, g, v, lo_p, hi_p))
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
    n_box_X = m.new_int_var(0, n_boxes, "") if n_boxes > 0 else 0
    n_box_Y = (n_boxes - n_box_X) if n_boxes > 0 else 0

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
        c_outs_cnt = sum(cnt for *_, cnt in c_outs)
        for it, r20 in c_ins:
            c_in_by_item[it] += r20
        M_rig_ports_cap[("Y", "出")].append(min(6, c_outs_cnt) * core_y_out)
        M_rig_ports_cap[("X", "出")].append(min(6, c_outs_cnt) * (1 - core_y_out))
        for *_, ore, cnt in c_outs:
            S_rig_item[("Y", ore)].append(20 * cnt * core_y_out)
            S_rig_item[("X", ore)].append(20 * cnt * (1 - core_y_out))
        if sum(c_in_by_item.values()) > 0:
            M_rig_ports_cap[("X", "进")].append(14 * core_y_out)
            M_rig_ports_cap[("Y", "进")].append(14 * (1 - core_y_out))
            for it, r20 in c_in_by_item.items():
                D_rig_item[("X", it)].append(r20 * core_y_out)
                D_rig_item[("Y", it)].append(r20 * (1 - core_y_out))

    if n_boxes > 0:
        M_rig_ports_cap[("X", "进")].append(BOX_SIDE * n_box_X)
        M_rig_ports_cap[("Y", "进")].append(BOX_SIDE * n_box_Y)
        for prod in PRODUCTS:
            made_p = sum(tot * cnt for sp, cnt in c.规格.items() for it, tot, _ in SPECS[sp]["出货"] if it == prod)
            bnd_in_p = sum(Phi[(s, "进", prod)] for s in ("左", "右", "上", "下"))
            bnd_out_p = sum(Phi[(s, "出", prod)] for s in ("左", "右", "上", "下"))
            box_sink_p = max(0, made_p + bnd_in_p - bnd_out_p - c_in_by_item[prod])
            if box_sink_p > 0:
                bx_p = m.new_int_var(0, box_sink_p, "")
                by_p = m.new_int_var(0, box_sink_p, "")
                m.add(bx_p + by_p == box_sink_p)
                m.add(bx_p <= 20 * BOX_SIDE * n_box_X)
                m.add(by_p <= 20 * BOX_SIDE * n_box_Y)
                D_rig_item[("X", prod)].append(bx_p)
                D_rig_item[("Y", prod)].append(by_p)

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
                bo = sum(Phi[(s, "出", it)] for s in spair)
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
                bi = sum(Phi[(s, "进", it)] for s in spair)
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
        "X": sum(Phi[(s, "进", it)] for s in X_SIDES for it in items),
        "Y": sum(Phi[(s, "进", it)] for s in Y_SIDES for it in items),
    }
    Phi_bnd_out = {
        "X": sum(Phi[(s, "出", it)] for s in X_SIDES for it in items),
        "Y": sum(Phi[(s, "出", it)] for s in Y_SIDES for it in items),
    }

    p_vars, q_vars = [], []
    big_f = 20 * (W * H + sum(P_side_io.values()) + 500)
    for it in items:
        ix = Phi[("左", "进", it)] + Phi[("右", "进", it)]
        ox = Phi[("左", "出", it)] + Phi[("右", "出", it)]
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

    hx_20 = m.new_int_var(0, 20 * W * H * 4 + 20000, "")
    m.add(hx_20 >= Phi_rig_out["X"] + Phi_bnd_in["X"] - Dir_flow_var["X"])
    m.add(hx_20 >= Phi_rig_in["X"] + Phi_bnd_out["X"] - Dir_flow_var["X"])
    hy_20 = m.new_int_var(0, 20 * W * H * 4 + 20000, "")
    m.add(hy_20 >= Phi_rig_out["Y"] + Phi_bnd_in["Y"] - Dir_flow_var["Y"])
    m.add(hy_20 >= Phi_rig_in["Y"] + Phi_bnd_out["Y"] - Dir_flow_var["Y"])

    psi_x_240 = m.new_int_var(0, 240 * W * H * 4 + 240000, "")
    psi_y_240 = m.new_int_var(0, 240 * W * H * 4 + 240000, "")
    there_max_240 = m.new_int_var(0, 240 * W * H * 4 + 240000, "")
    back_max_240 = m.new_int_var(0, 240 * W * H * 4 + 240000, "")
    down_max_240 = m.new_int_var(0, 240 * W * H * 4 + 240000, "")
    up_max_240 = m.new_int_var(0, 240 * W * H * 4 + 240000, "")

    for w_map in LAMBDA_CATALOG_12:
        if not any(it in w_map for it in items):
            continue
        wf = lambda s, io: sum(w_map.get(it, 0) * Phi[(s, io, it)] for it in items)
        fL_in, fL_out = wf("左", "进"), wf("左", "出")
        fR_in, fR_out = wf("右", "进"), wf("右", "出")
        fU_in, fU_out = wf("上", "进"), wf("上", "出")
        fD_in, fD_out = wf("下", "进"), wf("下", "出")

        if W >= 2:
            j_lr, j_rl = [], []
            for sp in c.规格:
                s_row = SPECS[sp]
                mw, mh = size(sp)
                lam_out = sum(w_map.get(it, 0) * tot for it, tot, _ in s_row["出货"])
                lam_in = sum(w_map.get(it, 0) * tot for it, tot, _ in s_row["进货"])
                if lam_out == 0:
                    continue
                matched = min(lam_in, lam_out)
                surplus = max(0, lam_out - lam_in)
                jx = matched * min(W - 1, mh + 1) + surplus * (W - 1)
                jy = matched * min(W - 1, mw - 1) + surplus * (W - 1)
                j_lr.append(jx * n_spec_X[sp] + jy * n_spec_Y[sp])
                j_rl.append(jx * n_spec_X[sp] + jy * n_spec_Y[sp])
            for ore in ORES:
                wo = w_map.get(ore, 0)
                if wo > 0:
                    j_lr.append(20 * wo * 1 * wall_left_ore[ore] + 20 * wo * (W - 1) * wall_bot_ore[ore])
                    j_rl.append(20 * wo * (W - 1) * wall_left_ore[ore] + 20 * wo * (W - 1) * wall_bot_ore[ore])
            if core_in:
                c_lam_out = sum(w_map.get(ore, 0) * 20 * cnt for *_, ore, cnt in core[2])
                if c_lam_out > 0:
                    j_lr.append(c_lam_out * (W - 1))
                    j_rl.append(c_lam_out * (W - 1))

            if cheap_cut:
                ct_const = (W - 1) * (fR_out - fR_in - fU_in - fD_in)
                cb_const = (W - 1) * (fL_out - fL_in - fU_in - fD_in)
            else:
                u_out_r, d_out_r = q_min_240(fU_out), q_min_240(fD_out)
                u_in_r, d_in_r = q_max_240(W, fU_in), q_max_240(W, fD_in)
                u_out_l, d_out_l = q_min_240(fU_out), q_min_240(fD_out)
                u_in_l, d_in_l = q_max_240(W, fU_in), q_max_240(W, fD_in)
                if use_pin_win:
                    u_out_r = max(u_out_r, sum(w_map.get(g, 0) * v * max(0, lo) for s, io, g, v, lo, hi in pins_raw if s == "上" and io == "出"))
                    d_out_r = max(d_out_r, sum(w_map.get(g, 0) * v * max(0, lo) for s, io, g, v, lo, hi in pins_raw if s == "下" and io == "出"))
                    u_in_r = min(u_in_r, sum(w_map.get(g, 0) * v * min(W - 1, hi) for s, io, g, v, lo, hi in pins_raw if s == "上" and io == "进"))
                    d_in_r = min(d_in_r, sum(w_map.get(g, 0) * v * min(W - 1, hi) for s, io, g, v, lo, hi in pins_raw if s == "下" and io == "进"))
                    u_out_l = max(u_out_l, sum(w_map.get(g, 0) * v * max(0, (W - 1) - hi) for s, io, g, v, lo, hi in pins_raw if s == "上" and io == "出"))
                    d_out_l = max(d_out_l, sum(w_map.get(g, 0) * v * max(0, (W - 1) - hi) for s, io, g, v, lo, hi in pins_raw if s == "下" and io == "出"))
                    u_in_l = min(u_in_l, sum(w_map.get(g, 0) * v * min(W - 1, (W - 1) - max(0, lo)) for s, io, g, v, lo, hi in pins_raw if s == "上" and io == "进"))
                    d_in_l = min(d_in_l, sum(w_map.get(g, 0) * v * min(W - 1, (W - 1) - max(0, lo)) for s, io, g, v, lo, hi in pins_raw if s == "下" and io == "进"))
                ct_const = (W - 1) * (fR_out - fR_in) + u_out_r + d_out_r - u_in_r - d_in_r
                cb_const = (W - 1) * (fL_out - fL_in) + u_out_l + d_out_l - u_in_l - d_in_l
            m.add(there_max_240 >= ct_const - sum(j_lr))
            m.add(back_max_240 >= cb_const - sum(j_rl))

        if H >= 2:
            j_du, j_ud = [], []
            for sp in c.规格:
                s_row = SPECS[sp]
                mw, mh = size(sp)
                lam_out = sum(w_map.get(it, 0) * tot for it, tot, _ in s_row["出货"])
                lam_in = sum(w_map.get(it, 0) * tot for it, tot, _ in s_row["进货"])
                if lam_out == 0:
                    continue
                matched = min(lam_in, lam_out)
                surplus = max(0, lam_out - lam_in)
                jy = matched * min(H - 1, mh + 1) + surplus * (H - 1)
                jx = matched * min(H - 1, mw - 1) + surplus * (H - 1)
                j_du.append(jx * n_spec_X[sp] + jy * n_spec_Y[sp])
                j_ud.append(jx * n_spec_X[sp] + jy * n_spec_Y[sp])
            for ore in ORES:
                wo = w_map.get(ore, 0)
                if wo > 0:
                    j_du.append(20 * wo * (H - 1) * wall_left_ore[ore] + 20 * wo * (H - 1) * wall_bot_ore[ore])
                    j_ud.append(20 * wo * (H - 1) * wall_left_ore[ore] + 20 * wo * 1 * wall_bot_ore[ore])
            if core_in:
                c_lam_out = sum(w_map.get(ore, 0) * 20 * cnt for *_, ore, cnt in core[2])
                if c_lam_out > 0:
                    j_du.append(c_lam_out * (H - 1))
                    j_ud.append(c_lam_out * (H - 1))

            if cheap_cut:
                cd_const = (H - 1) * (fD_out - fD_in - fL_in - fR_in)
                cu_const = (H - 1) * (fU_out - fU_in - fL_in - fR_in)
            else:
                l_out_b, r_out_b = q_min_240(fL_out), q_min_240(fR_out)
                l_in_b, r_in_b = q_max_240(H, fL_in), q_max_240(H, fR_in)
                l_out_t, r_out_t = q_min_240(fL_out), q_min_240(fR_out)
                l_in_t, r_in_t = q_max_240(H, fL_in), q_max_240(H, fR_in)
                if use_pin_win:
                    l_out_b = max(l_out_b, sum(w_map.get(g, 0) * v * max(0, lo) for s, io, g, v, lo, hi in pins_raw if s == "左" and io == "出"))
                    r_out_b = max(r_out_b, sum(w_map.get(g, 0) * v * max(0, lo) for s, io, g, v, lo, hi in pins_raw if s == "右" and io == "出"))
                    l_in_b = min(l_in_b, sum(w_map.get(g, 0) * v * min(H - 1, hi) for s, io, g, v, lo, hi in pins_raw if s == "左" and io == "进"))
                    r_in_b = min(l_in_b if False else r_in_b, sum(w_map.get(g, 0) * v * min(H - 1, hi) for s, io, g, v, lo, hi in pins_raw if s == "右" and io == "进"))
                    l_out_t = max(l_out_t, sum(w_map.get(g, 0) * v * max(0, (H - 1) - hi) for s, io, g, v, lo, hi in pins_raw if s == "左" and io == "出"))
                    r_out_t = max(r_out_t, sum(w_map.get(g, 0) * v * max(0, (H - 1) - hi) for s, io, g, v, lo, hi in pins_raw if s == "右" and io == "出"))
                    l_in_t = min(l_in_t, sum(w_map.get(g, 0) * v * min(H - 1, (H - 1) - max(0, lo)) for s, io, g, v, lo, hi in pins_raw if s == "左" and io == "进"))
                    r_in_t = min(r_in_t, sum(w_map.get(g, 0) * v * min(H - 1, (H - 1) - max(0, lo)) for s, io, g, v, lo, hi in pins_raw if s == "右" and io == "进"))
                cd_const = (H - 1) * (fD_out - fD_in) + l_out_b + r_out_b - l_in_b - r_in_b
                cu_const = (H - 1) * (fU_out - fU_in) + l_out_t + r_out_t - l_in_t - r_in_t
            m.add(down_max_240 >= cd_const - sum(j_du))
            m.add(up_max_240 >= cu_const - sum(j_ud))

    m.add(psi_x_240 >= there_max_240)
    m.add(psi_x_240 >= back_max_240)
    m.add(psi_x_240 >= there_max_240 + back_max_240 - 240 * max(0, W - 1) * L_X)
    m.add(psi_y_240 >= down_max_240)
    m.add(psi_y_240 >= up_max_240)
    m.add(psi_y_240 >= down_max_240 + up_max_240 - 240 * max(0, H - 1) * L_Y)

    m.add(12 * hx_20 + psi_x_240 <= 240 * (T_max + L_X))
    m.add(12 * hy_20 + psi_y_240 <= 240 * (T_max + L_Y))
    dir_f_all = Dir_flow_var["X"] + Dir_flow_var["Y"]
    m.add(12 * (Phi_rig_out["X"] + Phi_rig_out["Y"] + Phi_bnd_in["X"] + Phi_bnd_in["Y"] - dir_f_all) + psi_x_240 + psi_y_240 + 240 * (n_xy + n_yx) <= 240 * (2 * T_max + L_X + L_Y))
    m.add(12 * (Phi_rig_in["X"] + Phi_rig_in["Y"] + Phi_bnd_out["X"] + Phi_bnd_out["Y"] - dir_f_all) + psi_x_240 + psi_y_240 + 240 * (n_xy + n_yx) <= 240 * (2 * T_max + L_X + L_Y))

    s = cp.CpSolver()
    s.parameters.num_search_workers = 1
    s.parameters.max_time_in_seconds = 2.0
    return -1.0 if s.solve(m) == cp.INFEASIBLE else 0.0


def 合同式(c) -> float:
    return solve_c12_contract(c, use_pin_win=True, cheap_cut=False)


# ==============================================================================
# 小格.py 第 4 关与第 6 关精确线性见证编码（零松弛误差，兼容专带=False 混带与任意桥）
# ==============================================================================
def _bool_or_lp(m, lits: list):
    if not lits:
        return 0
    if len(lits) == 1:
        return lits[0]
    b = m.new_bool_var("")
    for u in lits:
        m.add(b >= u)
    m.add(b <= sum(lits))
    return b


def _exact_min_lp(m, exprs: list, ub: int):
    v = m.new_int_var(0, ub, "")
    sels = []
    for e in exprs:
        m.add(v <= e)
        s = m.new_bool_var("")
        m.add(v == e).only_enforce_if(s)
        sels.append(s)
    m.add_exactly_one(sels)
    return v


def _witness_max_ub_lp(m, exprs: list, ub: int):
    v = m.new_int_var(0, ub, "")
    sels = []
    for e in exprs:
        s = m.new_bool_var("")
        m.add(v <= e).only_enforce_if(s)
        sels.append(s)
    m.add_exactly_one(sels)
    return v


def _ceil20_ub_lp(m, expr, ub_int: int):
    v = m.new_int_var(0, ub_int, "")
    pos = m.new_bool_var("")
    m.add(v == 0).only_enforce_if(pos.negated())
    m.add(v >= 1).only_enforce_if(pos)
    m.add(expr >= 20 * v - 19).only_enforce_if(pos)
    return v


def _build_c12_in_xiaoge(z, which: str = "x1") -> dict[str, tuple[object, object]]:
    """
    在 `小格` 模型内部精确无损编码 C12：
      - "x1": 单轴 X 化学计量反应链跨距界 (12*hx_20 + psi_x_240, 240*(T_B + L_X))
      - "m2": 双轴拐弯反应链联立界 (12*tot_h_20 + psi_x_240 + psi_y_240 + 240*turn, 240*(2*T_B + L_X + L_Y))
    注意：在具体布局图上每个侧边跨界口坐标 x_p 精确已知，由 Hardy-Littlewood 重排恒等式
      sum_x x * u(x) >= Q_min(sum u) 且 sum_x x * v(x) <= Q_max(W, sum v) 恒成立，
    故侧边加权矩精确化为纯线性表达式，无任何分段非线性误差！
    """
    from 小格 import RECIPE

    m = z.m
    W, H = z.W, z.H
    goods = z.goods

    edge_us: dict[tuple[tuple[int, int], str], list] = defaultdict(list)
    for (c, s, g), u in z.on.items():
        edge_us[(c, s)].append(u)
    act_var = {k: _bool_or_lp(m, us) for k, us in edge_us.items()}

    def edge_flow(cell, s, io, g):
        if io == "出":
            return z.f.get((cell, s, g), 0)
        dx, dy = STEP[s]
        return z.f.get(((cell[0] + dx, cell[1] + dy), OPP[s], g), 0)

    P_side_io, Phi = {}, {}
    for s in ("上", "下", "左", "右"):
        bcells = (
            [(x, 0) for x in range(W)] if s == "上"
            else [(x, H - 1) for x in range(W)] if s == "下"
            else [(0, y) for y in range(H)] if s == "左"
            else [(W - 1, y) for y in range(H)]
        )
        out_acts = [act_var[(c, s)] for c in bcells if (c, s) in act_var]
        in_acts = [act_var[((c[0] + STEP[s][0], c[1] + STEP[s][1]), OPP[s])] for c in bcells if ((c[0] + STEP[s][0], c[1] + STEP[s][1]), OPP[s]) in act_var]
        P_side_io[(s, "出")] = sum(out_acts) if out_acts else 0
        P_side_io[(s, "进")] = sum(in_acts) if in_acts else 0
        for g in goods:
            Phi[(s, "出", g)] = z.过量(s, "出", g)
            Phi[(s, "进", g)] = z.过量(s, "进", g)

    L_X = 0 if (z.墙 & {"左", "右"}) else _exact_min_lp(m, [P_side_io[("左", "进")], P_side_io[("左", "出")], P_side_io[("右", "进")], P_side_io[("右", "出")], H], H)
    L_Y = 0 if (z.墙 & {"上", "下"}) else _exact_min_lp(m, [P_side_io[("上", "进")], P_side_io[("上", "出")], P_side_io[("下", "进")], P_side_io[("下", "出")], W], W)

    S_rig_ax = {("X", g): 0 for g in goods} | {("Y", g): 0 for g in goods}
    D_rig_ax = {("X", g): 0 for g in goods} | {("Y", g): 0 for g in goods}
    M_cap = {("X", "进"): 0, ("X", "出"): 0, ("Y", "进"): 0, ("Y", "出"): 0}
    place_k = {}

    for idx, (b, name, kind, x, y, w, h, o) in enumerate(z.place):
        t = z.load[idx]
        need, make = RECIPE[name]
        ax = AX[o]
        plen = h if ax == "X" else w
        M_cap[(ax, "出")] = M_cap[(ax, "出")] + plen * b
        M_cap[(ax, "进")] = M_cap[(ax, "进")] + plen * b
        five = 0.2 in make.values()
        k_var = None
        if five:
            k_var = m.new_int_var(0, 4, "")
            m.add(t == 5 * k_var)
        place_k[idx] = k_var
        for g, mult in need.items():
            if g in goods:
                D_rig_ax[(ax, g)] = D_rig_ax[(ax, g)] + int(round(mult)) * t
        for g, mult in make.items():
            if g in goods:
                S_rig_ax[(ax, g)] = S_rig_ax[(ax, g)] + (k_var if five else int(round(mult)) * t)

    Dir_flow_20 = {}
    for ax, spair, span in (("X", X_SIDES, H), ("Y", Y_SIDES, W)):
        if ax == "Y" and which == "x1":
            continue
        d_in = _exact_min_lp(m, [P_side_io[(spair[0], "进")] + P_side_io[(spair[1], "进")], M_cap[(ax, "进")], 2 * span], 2 * span)
        d_out = _exact_min_lp(m, [P_side_io[(spair[0], "出")] + P_side_io[(spair[1], "出")], M_cap[(ax, "出")], 2 * span], 2 * span)
        d_tot = _exact_min_lp(m, [d_in + d_out, 2 * span], 2 * span)
        min_in_gs = [_exact_min_lp(m, [Phi[(spair[0], "进", g)] + Phi[(spair[1], "进", g)], D_rig_ax[(ax, g)]], 40 * span) for g in goods]
        min_out_gs = [_exact_min_lp(m, [Phi[(spair[0], "出", g)] + Phi[(spair[1], "出", g)], S_rig_ax[(ax, g)]], 40 * span) for g in goods]
        f_in = _exact_min_lp(m, [20 * d_in, sum(min_in_gs)], 40 * span)
        f_out = _exact_min_lp(m, [20 * d_out, sum(min_out_gs)], 40 * span)
        Dir_flow_20[ax] = _exact_min_lp(m, [f_in + f_out, 20 * d_tot], 40 * span)

    # 在当前 z.goods 上对 LAMBDA_CATALOG_12 去重，消除完全等价的权重向量以加速穷尽证明！
    seen_w = set()
    uniq_w_maps: list[dict[str, int]] = []
    for w_map in LAMBDA_CATALOG_12:
        proj = tuple((g, w_map.get(g, 0)) for g in goods if w_map.get(g, 0) > 0)
        if proj and proj not in seen_w:
            seen_w.add(proj)
            uniq_w_maps.append(dict(proj))

    max_mach = sum(z.型.values()) if z.型 else 0

    def build_axis_psi_240(is_x: bool):
        span = W if is_x else H
        other_len = H if is_x else W
        if span < 2 or not uniq_w_maps:
            return 0
        ub_ax_240 = 240 * (span - 1) * (other_len + 2 * span)
        s_near, s_far = ("左", "右") if is_x else ("上", "下")
        lat1, lat2 = ("上", "下") if is_x else ("左", "右")
        L_var = L_X if is_x else L_Y

        there_branches = [0]
        back_branches = [0]
        for w_map in uniq_w_maps:
            f_near_in = sum(w_map.get(g, 0) * Phi[(s_near, "进", g)] for g in w_map)
            f_near_out = sum(w_map.get(g, 0) * Phi[(s_near, "出", g)] for g in w_map)
            f_far_in = sum(w_map.get(g, 0) * Phi[(s_far, "进", g)] for g in w_map)
            f_far_out = sum(w_map.get(g, 0) * Phi[(s_far, "出", g)] for g in w_map)

            lat_r_out, lat_r_in, lat_l_out, lat_l_in = 0, 0, 0, 0
            for pos in range(span):
                c1 = (pos, 0) if is_x else (0, pos)
                c2 = (pos, H - 1) if is_x else (W - 1, pos)
                for g, wg in w_map.items():
                    fo_p = edge_flow(c1, lat1, "出", g) + edge_flow(c2, lat2, "出", g)
                    fi_p = edge_flow(c1, lat1, "进", g) + edge_flow(c2, lat2, "进", g)
                    if pos > 0:
                        lat_r_out = lat_r_out + (wg * pos) * fo_p
                        lat_r_in = lat_r_in + (wg * pos) * fi_p
                    if (span - 1 - pos) > 0:
                        lat_l_out = lat_l_out + (wg * (span - 1 - pos)) * fo_p
                        lat_l_in = lat_l_in + (wg * (span - 1 - pos)) * fi_p

            j_terms = []
            for idx, (b, name, kind, x, y, w, h, o) in enumerate(z.place):
                need, make = RECIPE[name]
                five = 0.2 in make.values()
                # 以单批基础速率（t=20 对应满载）核对系数比例：因所有进出均与 t 成正比，matched/surplus 对任意负荷 t in [0..20] 严格线性正齐次！
                base_in_20 = sum(w_map.get(g, 0) * int(round(mult * 20)) for g, mult in need.items())
                base_out_20 = sum(w_map.get(g, 0) * int(round(mult * 20)) for g, mult in make.items())
                if base_out_20 == 0:
                    continue
                ax_m = AX[o]
                body_len = w if is_x else h
                same_ax = (ax_m == "X") if is_x else (ax_m == "Y")
                sp_m = min(span - 1, (body_len + 1) if same_ax else (body_len - 1))
                m_20 = min(base_in_20, base_out_20)
                s_20 = max(0, base_out_20 - base_in_20)
                full_j = m_20 * sp_m + s_20 * (span - 1)
                if five:
                    # t = 5 * k_var, full load t=20 corresponds to k_var = 4
                    assert full_j % 4 == 0
                    j_terms.append((full_j // 4) * place_k[idx])
                else:
                    assert full_j % 20 == 0
                    j_terms.append((full_j // 20) * z.load[idx])

            j_sum = sum(j_terms) if j_terms else 0
            there_branches.append((span - 1) * (f_far_out - f_far_in) + lat_r_out - lat_r_in - j_sum)
            back_branches.append((span - 1) * (f_near_out - f_near_in) + lat_l_out - lat_l_in - j_sum)

        th_v = _witness_max_ub_lp(m, there_branches, ub_ax_240)
        bk_v = _witness_max_ub_lp(m, back_branches, ub_ax_240)
        return _witness_max_ub_lp(m, [th_v, bk_v, th_v + bk_v - 240 * (span - 1) * L_var], 2 * ub_ax_240)

    psi_x_240 = build_axis_psi_240(True)
    out = {}

    if which == "x1":
        p_out_x = sum(S_rig_ax[("X", g)] for g in goods) + sum(Phi[(s, "进", g)] for s in X_SIDES for g in goods) - Dir_flow_20["X"]
        p_in_x = sum(D_rig_ax[("X", g)] for g in goods) + sum(Phi[(s, "出", g)] for s in X_SIDES for g in goods) - Dir_flow_20["X"]
        hx_20 = _witness_max_ub_lp(m, [0, p_out_x, p_in_x], 40 * (H + 3 * max_mach))
        out["x1"] = (12 * hx_20 + psi_x_240, 240 * (z.运格 + L_X))
    elif which == "m2":
        psi_y_240 = build_axis_psi_240(False)
        pos_gs, neg_gs = [], []
        ub_net = 20 * (2 * H + 6 * max_mach)
        for g in goods:
            nx_g = Phi[("左", "进", g)] + Phi[("右", "进", g)] + S_rig_ax[("X", g)] - Phi[("左", "出", g)] - Phi[("右", "出", g)] - D_rig_ax[("X", g)]
            pg = m.new_int_var(0, ub_net, "")
            sp_b = m.new_bool_var("")
            m.add(pg == 0).only_enforce_if(sp_b.negated())
            m.add(pg <= nx_g).only_enforce_if(sp_b)
            pos_gs.append(pg)

            ng = m.new_int_var(0, ub_net, "")
            sn_b = m.new_bool_var("")
            m.add(ng == 0).only_enforce_if(sn_b.negated())
            m.add(ng <= -nx_g).only_enforce_if(sn_b)
            neg_gs.append(ng)
        turn_v = _ceil20_ub_lp(m, sum(pos_gs), W * H) + _ceil20_ub_lp(m, sum(neg_gs), W * H)
        tot_out = sum(S_rig_ax[("X", g)] + S_rig_ax[("Y", g)] for g in goods) + sum(Phi[(s, "进", g)] for s in ("左", "右", "上", "下") for g in goods) - Dir_flow_20["X"] - Dir_flow_20["Y"]
        tot_in = sum(D_rig_ax[("X", g)] + D_rig_ax[("Y", g)] for g in goods) + sum(Phi[(s, "出", g)] for s in ("左", "右", "上", "下") for g in goods) - Dir_flow_20["X"] - Dir_flow_20["Y"]
        tot_h_20 = _witness_max_ub_lp(m, [0, tot_out, tot_in], 40 * (W + H + 3 * max_mach))
        out["m2"] = (12 * tot_h_20 + psi_x_240 + psi_y_240 + 240 * turn_v, 240 * (2 * z.运格 + L_X + L_Y))

    return out


def _run_xiaoge_gate4_and_gate6() -> None:
    from 扫 import 块
    from 小格 import 小格, 自核

    print("=== C12 第 4A 关：小格.py 全自由边界穷尽搜反例（专带=False, 供='不管', 满载=False, 禁桥=False） ===")
    configs_4a = [
        ("x1", 1, 1, "", {}),
        ("x1", 2, 1, "", {}),
        ("x1", 2, 2, "", {}),
        ("x1", 3, 2, "左", {}),
        ("x1", 3, 3, "", {"精炼炉:蓝铁块": 1}),
        ("x1", 4, 3, "左", {"精炼炉:蓝铁块": 1}),
        ("x1", 4, 3, "左", {"粉碎机:砂叶粉末": 1}),
        ("x1", 4, 3, "", {"塑形机:钢质瓶": 1}),
        ("m2", 1, 1, "", {}),
        ("m2", 2, 1, "", {}),
        ("m2", 2, 2, "", {}),
        ("m2", 3, 2, "左", {}),
        ("m2", 3, 3, "", {"精炼炉:蓝铁块": 1}),
    ]
    for br_name, W, H, wall, specs in configs_4a:
        z = 小格(W, H, 墙=wall, 型=specs, 供="不管", 专带=False, 满载=False, 禁桥=False)
        for sp in specs:
            z.m.add(z.台(sp) >= 1)
        lhs, rhs = _build_c12_in_xiaoge(z, which=br_name)[br_name]
        z.m.add(lhs >= rhs + 1)
        r = z.解(秒=30, 核=8, 省=False)
        assert r == "无解", f"C12 第 4A 关异常: {(br_name, W, H, wall, specs)} -> {z.态}"
        print(f"  [PASS] 分支={br_name:<4s} {W}x{H} 墙={wall!r} 型={specs} 混带+桥+半载全放开 -> 穷尽证明 INFEASIBLE ({z.秒:.2f}s)")

    print("\n=== C12 第 4B 关：多级反应链串联/对向双链(铁+源)/收缩配方(研磨+塑形)/植物增殖链对抗合同 minimize(运格) 核验 ===")
    adv_cases = []

    # 对抗 1: 8x3 铁链两级串联（左进蓝铁矿 -> 精炼炉 -> 蓝铁块 -> 粉碎机 -> 右出蓝铁粉末！C01 的 Psi_X=0，C12 精确卡紧跨距！）
    z1 = 小格(8, 3, 墙="上下", 型={"精炼炉:蓝铁块": 1, "粉碎机:蓝铁粉末": 1}, 供="不管", 专带=False, 满载=True, 禁桥=False)
    z1.m.add(z1.台("精炼炉:蓝铁块") == 1)
    z1.m.add(z1.台("粉碎机:蓝铁粉末") == 1)
    z1.m.add(z1.过量("左", "进", "蓝铁矿") == 20)
    z1.m.add(z1.过量("右", "出", "蓝铁粉末") == 20)
    adv_cases.append(("8x3 蓝铁矿->蓝铁块->蓝铁粉末两级反应链串联 (C01 Psi=0 而 C12 紧取等!)", z1))

    # 对抗 2: 7x4 对向双链（铁链左->右：蓝铁矿->蓝铁块；源链右->左：源矿->源石粉末）无双向桥对穿
    z2 = 小格(7, 4, 墙="上下", 型={"精炼炉:蓝铁块": 1, "粉碎机:源石粉末": 1}, 供="不管", 专带=False, 满载=True, 禁桥=False)
    z2.m.add(z2.台("精炼炉:蓝铁块") == 1)
    z2.m.add(z2.台("粉碎机:源石粉末") == 1)
    z2.m.add(z2.过量("左", "进", "蓝铁矿") == 20)
    z2.m.add(z2.过量("右", "出", "蓝铁块") == 20)
    z2.m.add(z2.过量("右", "进", "源矿") == 20)
    z2.m.add(z2.过量("左", "出", "源石粉末") == 20)
    adv_cases.append(("7x4 铁链左->右 + 源链右->左 对向双反应链独立权重耦合", z2))

    # 对抗 3: 6x6 收缩配方研磨机 (2 蓝铁粉末 + 1 砂叶粉末 -> 1 致密蓝铁粉末) + 跨轴转弯混带
    z3 = 小格(6, 6, 墙="", 型={"研磨机:致密蓝铁粉末": 1}, 供="不管", 专带=False, 满载=True, 禁桥=False)
    z3.m.add(z3.台("研磨机:致密蓝铁粉末") == 1)
    z3.m.add(z3.过量("左", "进", "蓝铁粉末") == 40)
    z3.m.add(z3.过量("上", "进", "砂叶粉末") == 20)
    z3.m.add(z3.过量("右", "出", "致密蓝铁粉末") == 20)
    adv_cases.append(("6x6 2:1 收缩研磨机满权零创生 + 跨轴进料", z3))

    # 对抗 4: 6x5 植物增殖种植机 (1 荞花种子(w=6) -> 1 荞花(w=12), surplus=+6 合法补偿核验)
    z4 = 小格(6, 5, 墙="上下", 型={"种植机:荞花": 1}, 供="不管", 专带=False, 满载=True, 禁桥=False)
    z4.m.add(z4.台("种植机:荞花") == 1)
    z4.m.add(z4.过量("左", "进", "荞花种子") == 20)
    z4.m.add(z4.过量("右", "出", "荞花") == 20)
    adv_cases.append(("6x5 5x5 种植机 1:1 增权 surplus=+6 精确跨距补偿", z4))

    for label, z in adv_cases:
        z.m.minimize(z.运格)
        r = z.解(秒=15, 核=4, 省=True)
        assert isinstance(r, dict) and z.态 == "OPTIMAL", f"{label} 未达 OPTIMAL: {z.态}"
        errs = 自核(r)
        assert errs == [], f"{label} 自核错: {errs}"
        res = extract_c12_window(块(r))
        assert res["margin"] >= -1e-9, f"{label} 违反 C12: {res}"
        print(f"  [PASS] {label}: OPT 运格={len(r['运'])}, C12 余量={res['margin']:.3g} (X1={res['mx_1']:.2g}, Y1={res['my_1']:.2g}, M2={res['m_2']:.2g}, 自核零错)")

    print("\n=== C12 第 6 关：收紧一格（分别对单轴反应链界与双轴拐弯反应链联立界右端减 1 格），小格.py 立刻给出紧取等图 ===")
    # 紧例 1: 5x4 精炼炉反应链跨距 + 桥行混合（C01 单轴松弛 4.0 格，而 C12 单轴 mx_1 精确取等 0.0！）
    z_g1 = 小格(5, 4, 墙="", 型={"精炼炉:蓝铁块": 1}, 供="不管", 专带=False, 满载=True, 禁桥=False)
    z_g1.m.add(z_g1.台("精炼炉:蓝铁块") == 1)
    z_g1.m.add(z_g1.过量("左", "进", "蓝铁矿") == 20)
    z_g1.m.add(z_g1.过量("右", "出", "蓝铁块") == 20)
    lhs1, rhs1 = _build_c12_in_xiaoge(z_g1, which="x1")["x1"]
    z_g1.m.add(lhs1 >= rhs1)
    r_g1 = z_g1.解(秒=15, 核=8, 省=True)
    assert isinstance(r_g1, dict) and 自核(r_g1) == [], "C12 第 6 关紧例 1 自核失败"
    res_g1 = extract_c12_window(块(r_g1))
    assert abs(res_g1["mx_1"]) < 1e-9, f"紧例 1 未取等: {res_g1}"
    print(f"  [PASS] 紧例 1 (5x4 反应链有界跨距紧取等 mx_1=0，{z_g1.秒:.2f}s，自核零错):")
    print("\n".join("    " + ln for ln in 块(r_g1).画().splitlines()))

    # 紧例 2: 8x3 两级铁链串联（精炼炉:蓝铁块 -> 粉碎机:蓝铁粉末，mx_1 精确取等 0.0！）
    z_g2 = 小格(8, 3, 墙="", 型={"精炼炉:蓝铁块": 1, "粉碎机:蓝铁粉末": 1}, 供="不管", 专带=False, 满载=True, 禁桥=False)
    z_g2.m.add(z_g2.台("精炼炉:蓝铁块", 出边="右") == 1)
    z_g2.m.add(z_g2.台("粉碎机:蓝铁粉末", 出边="右") == 1)
    z_g2.m.add(z_g2.运格 >= 2)
    z_g2.m.add(z_g2.过量("右", "出", "蓝铁粉末") == 20)
    lhs2, rhs2 = _build_c12_in_xiaoge(z_g2, which="x1")["x1"]
    z_g2.m.add(lhs2 >= rhs2)
    r_g2 = z_g2.解(秒=15, 核=8, 省=True)
    assert isinstance(r_g2, dict) and 自核(r_g2) == [], "C12 第 6 关紧例 2 自核失败"
    res_g2 = extract_c12_window(块(r_g2))
    assert abs(res_g2["mx_1"]) < 1e-9, f"紧例 2 未取等: {res_g2}"
    print(f"  [PASS] 紧例 2 (8x3 两级铁链串联 精炼炉->粉碎机 紧取等 mx_1=0，{z_g2.秒:.2f}s，自核零错):")
    print("\n".join("    " + ln for ln in 块(r_g2).画().splitlines()))

    # 紧例 3: 4x3 双轴拐弯+反应链联立紧取等 m_2 = 0.0
    z_g3 = 小格(4, 3, 墙="", 型={"精炼炉:蓝铁块": 1}, 供="不管", 专带=False, 满载=True, 禁桥=False)
    z_g3.m.add(z_g3.台("精炼炉:蓝铁块") == 1)
    z_g3.m.add(z_g3.运格 >= 2)
    lhs3, rhs3 = _build_c12_in_xiaoge(z_g3, which="m2")["m2"]
    z_g3.m.add(lhs3 >= rhs3)
    r_g3 = z_g3.解(秒=15, 核=8, 省=True)
    assert isinstance(r_g3, dict) and 自核(r_g3) == [], "C12 第 6 关紧例 3 自核失败"
    res_g3 = extract_c12_window(块(r_g3))
    assert abs(res_g3["m_2"]) < 1e-9, f"紧例 3 未取等: {res_g3}"
    print(f"  [PASS] 紧例 3 (4x3 双轴拐弯反应链联立紧取等 m_2=0，{z_g3.秒:.2f}s，自核零错):")
    print("\n".join("    " + ln for ln in 块(r_g3).画().splitlines()))


if __name__ == "__main__":
    _run_xiaoge_gate4_and_gate6()
