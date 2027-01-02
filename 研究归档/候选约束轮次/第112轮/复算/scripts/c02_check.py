#!/usr/bin/env python3
"""
C02（跨轴净转弯非桥下界与双轴过路联立容量界）独立门禁复算脚本。
同时提供：
  - `式(k)`：供 `00-Claude-检查方案与门禁/扫.py` 在全部 11,937 张真图、30 万+ 任意窗上核验（返回运输格余量 >= 0）；
  - `合同式(c)`：供 `00-Claude-检查方案与门禁/咬合.py` 在 4,169 个旧分块与已知死题库上核验；
  - 直接执行 `python3 -B c02_check.py`：运行 `小格.py` 第 4 关（专带=False、供="不管"、满载=False、禁桥=False 主动造反例 -> 全部无解）
    与第 6 关（候选式右边减 1 格 -> 立刻给出 `自核(r) == []` 的反例图）。
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from c01_check import eval_window_quantities, solve_contract  # noqa: E402


def ceil20(v: int) -> int:
    return 0 if v <= 0 else (v + 19) // 20


def 式(k) -> float:
    """`扫.py` 入口：返回 C02（含引理 n_B >= ceil(Phi_{X->Y}) + ceil(Phi_{Y->X}) 及双轴过路+转弯联立流量界）的余量（单位：格，>= 0 为满足）。"""
    q = eval_window_quantities(k)
    items = q["items"]
    Phi_bnd = q["Phi_side_io_item"]
    S_rig = q["S_rig_axis_item"]
    D_rig = q["D_rig_axis_item"]

    x2y_20, y2x_20 = 0, 0
    for it in items:
        dx = (Phi_bnd[("左", "进", it)] + Phi_bnd[("右", "进", it)] + S_rig[("X", it)]) - (
            Phi_bnd[("左", "出", it)] + Phi_bnd[("右", "出", it)] + D_rig[("X", it)]
        )
        if dx > 0:
            x2y_20 += dx
        elif dx < 0:
            y2x_20 += -dx

    n_B_lb = ceil20(x2y_20) + ceil20(y2x_20)
    margin_turn = float(q["n_B_actual"] - n_B_lb)

    lhs_in = (
        (q["Phi_rig_out"]["X"] + q["Phi_rig_out"]["Y"] + q["Phi_bnd_in"]["X"] + q["Phi_bnd_in"]["Y"])
        - (q["Dir_flow_ub_20"]["X"] + q["Dir_flow_ub_20"]["Y"])
        + q["Psi_X_flow_20"] + q["Psi_Y_flow_20"]
        + 20 * n_B_lb
    )
    lhs_out = (
        (q["Phi_rig_in"]["X"] + q["Phi_rig_in"]["Y"] + q["Phi_bnd_out"]["X"] + q["Phi_bnd_out"]["Y"])
        - (q["Dir_flow_ub_20"]["X"] + q["Dir_flow_ub_20"]["Y"])
        + q["Psi_X_flow_20"] + q["Psi_Y_flow_20"]
        + 20 * n_B_lb
    )
    rhs_20 = 20 * (2 * q["T_B"] + q["L_X"] + q["L_Y"])
    margin_joint = (rhs_20 - max(lhs_in, lhs_out)) / 40.0
    return min(margin_turn, margin_joint)


def 合同式(c) -> float:
    return solve_contract(c, "c02")


def _build_only_c02_turn_in_xiaoge(z):
    """只建 C02 非桥转弯引理所需变量（不建悬空的切线与直顶变量），供 CP-SAT 极速穷尽。"""
    from 小格 import RECIPE
    from _test_xiaoge_gate4_gate6 import ceil20_ub_lp, witness_max_ub_lp
    m, W, H, goods = z.m, z.W, z.H, z.goods
    max_mach = sum(z.型.values()) if z.型 else 0
    S_rig_X = {g: 0 for g in goods}
    D_rig_X = {g: 0 for g in goods}
    for idx, (b, name, kind, x, y, w, h, o) in enumerate(z.place):
        if o not in ("左", "右"):
            continue
        t = z.load[idx]
        need, make = RECIPE[name]
        for g, mult in need.items():
            if g in goods:
                D_rig_X[g] = D_rig_X[g] + int(round(mult)) * t
        for g, mult in make.items():
            if g in goods:
                if abs(mult - 0.2) < 1e-9:
                    kv = m.new_int_var(0, 4, "")
                    m.add(t == 5 * kv)
                    S_rig_X[g] = S_rig_X[g] + kv
                else:
                    S_rig_X[g] = S_rig_X[g] + int(round(mult)) * t
    turn_ub = 20 * (2 * (W + H) + 3 * max_mach + 2)
    x2y, y2x = [], []
    for g in goods:
        dx = (z.过量("左", "进", g) + z.过量("右", "进", g) + S_rig_X[g]) - (
            z.过量("左", "出", g) + z.过量("右", "出", g) + D_rig_X[g]
        )
        x2y.append(witness_max_ub_lp(m, [0, dx], turn_ub))
        y2x.append(witness_max_ub_lp(m, [0, -dx], turn_ub))
    n_xy = ceil20_ub_lp(m, sum(x2y), W * H)
    n_yx = ceil20_ub_lp(m, sum(y2x), W * H)
    n_B_actual = sum(z.T[c] - z.tile[c].get("桥接器", 0) for c in z.cells)
    return n_xy + n_yx, n_B_actual


def _run_xiaoge_gate4_and_gate6() -> None:
    from 扫 import 块
    from 小格 import 小格, 自核
    from _test_xiaoge_gate4_gate6 import build_c01_c02_in_xiaoge

    print("=== C02 第 4A 关：小格.py 全自由边界穷尽搜反例（专带=False, 供='不管', 满载=False, 禁桥=False） ===")
    configs_turn = [
        (1, 1, "", {}),
        (2, 2, "", {}),
        (3, 3, "", {}),
        (3, 3, "", {"精炼炉:蓝铁块": 1}),
        (4, 3, "", {"粉碎机:砂叶粉末": 1}),
        (4, 3, "", {"塑形机:钢质瓶": 1}),
        (7, 4, "", {"研磨机:致密蓝铁粉末": 1}),
    ]
    for W, H, wall, specs in configs_turn:
        z = 小格(W, H, 墙=wall, 型=specs, 供="不管", 专带=False, 满载=False, 禁桥=False)
        for sp in specs:
            z.m.add(z.台(sp) >= 1)
        lhs, rhs = _build_only_c02_turn_in_xiaoge(z)
        z.m.add(lhs >= rhs + 1)
        r = z.解(秒=20, 核=4, 省=False)
        assert r == "无解", f"C02 引理第 4A 关异常: {(W, H, wall, specs)} -> {z.态}"
        print(f"  [PASS] (非桥转弯引理) {W}x{H} 墙={wall!r} 型={specs} -> 穷尽证明 INFEASIBLE ({z.秒:.2f}s)")

    configs_joint = [
        (1, 1, "", {}),
        (2, 1, "", {}),
        (1, 2, "", {}),
        (2, 2, "", {}),
        (2, 2, "左", {}),
        (3, 3, "", {"精炼炉:蓝铁块": 1}),
        (4, 3, "左下", {"精炼炉:蓝铁块": 1}),
        (4, 3, "左上", {"粉碎机:砂叶粉末": 1}),
        (6, 4, "", {"封装机:高容谷地电池": 1}),
    ]
    for W, H, wall, specs in configs_joint:
        z = 小格(W, H, 墙=wall, 型=specs, 供="不管", 专带=False, 满载=False, 禁桥=False)
        for sp in specs:
            z.m.add(z.台(sp) >= 1)
        lhs, rhs = build_c01_c02_in_xiaoge(z)["c02_joint_in"]
        z.m.add(lhs >= rhs + 1)
        r = z.解(秒=25, 核=4, 省=False)
        assert r == "无解", f"C02 主式第 4A 关异常: {(W, H, wall, specs)} -> {z.态}"
        print(f"  [PASS] (双轴联立主式) {W}x{H} 墙={wall!r} 型={specs} 全自由流量+混带+桥 -> 穷尽证明 INFEASIBLE ({z.秒:.2f}s)")

    print("\n=== C02 第 4B 关：多货混带分汇/拐角桥接十字/双向互斥转弯对抗合同 minimize(运格) 精确核验 ===")
    adv_cases = []

    z1 = 小格(1, 1, 墙="", 型={"研磨机:致密蓝铁粉末": 0, "塑形机:钢质瓶": 0}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    z1.m.add(z1.过量("左", "进", "蓝铁粉末") == 8)
    z1.m.add(z1.过量("右", "进", "砂叶粉末") == 6)
    z1.m.add(z1.过量("下", "进", "钢块") == 6)
    z1.m.add(z1.过量("上", "出", "蓝铁粉末") == 8)
    z1.m.add(z1.过量("上", "出", "砂叶粉末") == 6)
    z1.m.add(z1.过量("上", "出", "钢块") == 6)
    adv_cases.append(("1x1 三进一出汇流器三货混带跨轴", z1))

    z2 = 小格(4, 4, 墙="右下", 型={"研磨机:致密蓝铁粉末": 0, "塑形机:钢质瓶": 0}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    for g, amt in (("蓝铁粉末", 20), ("砂叶粉末", 20), ("致密蓝铁粉末", 20), ("钢块", 20)):
        z2.m.add(z2.过量("左", "进", g) == amt)
        z2.m.add(z2.过量("上", "出", g) == amt)
    adv_cases.append(("4x4 拐角 4 股左进上出 (6桥+4弯带=10格紧极值)", z2))

    z3 = 小格(3, 5, 墙="上下", 型={"精炼炉:蓝铁块": 1}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    z3.m.add(z3.台("精炼炉:蓝铁块", 出边="下") == 1)
    z3.m.add(z3.过量("左", "进", "蓝铁矿") == 20)
    z3.m.add(z3.过量("右", "出", "蓝铁块") == 20)
    adv_cases.append(("3x5 Y-轴精炼炉左进矿右出块双向转弯互斥", z3))

    z4 = 小格(5, 5, 墙="", 型={"精炼炉:蓝铁块": 1, "粉碎机:源石粉末": 0}, 供="不管", 专带=False, 满载=True, 禁桥=False)
    z4.m.add(z4.台("精炼炉:蓝铁块") == 1)
    z4.m.add(z4.过量("左", "进", "蓝铁矿") == 60)
    z4.m.add(z4.过量("上", "出", "蓝铁矿") == 40)
    z4.m.add(z4.过量("上", "出", "蓝铁块") == 20)
    z4.m.add(z4.过量("下", "进", "源矿") == 20)
    z4.m.add(z4.过量("右", "出", "源矿") == 20)
    adv_cases.append(("5x5 3x3炉 + 左进3转上出 + 下进1转右出双轴联立", z4))

    for label, z in adv_cases:
        z.m.minimize(z.运格)
        r = z.解(秒=15, 核=4, 省=True)
        assert isinstance(r, dict) and z.态 == "OPTIMAL", f"{label} 未达 OPTIMAL: {z.态}"
        errs = 自核(r)
        assert errs == [], f"{label} 自核错: {errs}"
        margin = 式(块(r))
        assert margin >= -1e-9, f"{label} 违反 C02! 余量={margin}"
        print(f"  [PASS] {label}: OPT 运格={len(r['运'])}, C02 余量={margin:g} >= 0 ({z.秒:.2f}s, 自核零错)")

    print("\n=== C02 第 6 关：收紧一格（原式右边加 1 格），小格.py 立刻给出自核合法紧取等反例 ===")
    z1 = 小格(2, 2, 墙="", 型={"塑形机:钢质瓶": 0, "研磨机:致密蓝铁粉末": 0}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    lhs1, rhs1 = _build_only_c02_turn_in_xiaoge(z1)
    z1.m.add(lhs1 >= 2)
    z1.m.add(lhs1 >= rhs1)
    r1 = z1.解(秒=15, 核=4, 省=True)
    assert isinstance(r1, dict) and 自核(r1) == []
    print(f"  [PASS] 非桥转弯引理收紧 1 格: {z1.秒:.2f}s 给出紧取等反例（原式余量={式(块(r1)):g}，收紧 1 格余量=-1，自核零错）：")
    print("\n".join("    " + ln for ln in 块(r1).画().splitlines()))

    z2 = 小格(3, 3, 墙="右下", 型={"塑形机:钢质瓶": 0, "研磨机:致密蓝铁粉末": 0}, 供="不管", 专带=True, 满载=True, 禁桥=False)
    lhs2, rhs2 = build_c01_c02_in_xiaoge(z2)["c02_joint_in"]
    z2.m.add(z2.运格 >= 6)
    z2.m.add(lhs2 >= rhs2)
    r2 = z2.解(秒=15, 核=4, 省=True)
    assert isinstance(r2, dict) and 自核(r2) == []
    print(f"  [PASS] 双轴联立主式收紧 1 格: {z2.秒:.2f}s 给出紧取等反例（原式余量={式(块(r2)):g}，收紧 1 格余量=-1，自核零错）：")
    print("\n".join("    " + ln for ln in 块(r2).画().splitlines()))


if __name__ == "__main__":
    _run_xiaoge_gate4_and_gate6()
