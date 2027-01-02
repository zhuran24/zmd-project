#!/usr/bin/env python3
"""
候选 C16（单轴供电带机身台数、高度子集背包与同线桩体折减紧界）独立门禁复算脚本。

接口：
1. `式(k)`：供 `00-Claude-检查方案与门禁/扫.py` 在全部 11,937 张真图及难例的任意切窗上核验（返回余量字典，>= 0 为满足）。
2. `合同式(c)`：供 `00-Claude-检查方案与门禁/咬合.py` 在 4,169 个旧分块与 45 道死活题库上核验条文中线必交推论。
3. 直接执行 `python3 -B verify_c16.py`：
   - 运行 `小格.py`（`专带=False, 禁桥=False, 满载=False`）第 4 关主动造反例（全部证出精确 `无解`）
     与第 6 关收紧一格紧致性自检（全部给出 `自核(r) == []` 且候选式余量恰为 `0` 的静态合法见证图）；
   - 核对 145 片下切叶与 75 道低占比题（含 31 道真图对照与 32 片已知成图叶）零误杀。
"""
from __future__ import annotations

import glob
import json
import sys
import time
from pathlib import Path

GATE_DIR = Path("~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/00-Claude-检查方案与门禁")
REPO_SOLVER = Path("~/zmd-work/约束与任务制-20261230/求解器/分块法")
sys.path.insert(0, str(GATE_DIR))
sys.path.insert(0, str(REPO_SOLVER))


def phi_pack(limit: int, heights: tuple[int, ...]) -> int:
    """子集可重复背包容量 Phi_L(S) = max { sum s_i <= limit : s_i in heights }。"""
    if limit <= 0 or not heights:
        return 0
    dp = [False] * (limit + 1)
    dp[0] = True
    for s in heights:
        if s <= 0:
            continue
        for v in range(s, limit + 1):
            if dp[v - s]:
                dp[v] = True
    return max(v for v in range(limit + 1) if dp[v])


PHI_CACHE: dict[tuple[int, ...], tuple[int, int, int]] = {}
for _mask in range(1, 16):
    _S = tuple(h for i, h in enumerate((3, 4, 5, 6)) if _mask & (1 << i))
    PHI_CACHE[_S] = (phi_pack(4, _S), phi_pack(5, _S), phi_pack(10, _S))


def _eval_window_axis(k, axis: str, wholly_in: list) -> tuple[int, int] | None:
    """在窗 k 的单轴（axis='X' 逐列，axis='Y' 逐行）上计算 C16 台数界与背包高度界的最小余量。"""
    W, H = (k.W, k.H) if axis == "X" else (k.H, k.W)
    wl = k.墙["左"] if axis == "X" else k.墙["上"]
    wr = k.墙["右"] if axis == "X" else k.墙["下"]
    wt = k.墙["上"] if axis == "X" else k.墙["左"]
    wb = k.墙["下"] if axis == "X" else k.墙["右"]
    full = bool(k.自供)

    machs = [
        (m.x, m.y, m.w, m.h) if axis == "X" else (m.y, m.x, m.h, m.w)
        for m in wholly_in
    ]
    # 仅读取与窗 R 至少共享 1 个桩格的桩（-1 <= px <= W-1 且 -1 <= py <= H-1；自供时只计整桩 0..W-2 x 0..H-2）
    lo_min = 0 if (full or wl) else -1
    hi_max = (W - 2) if (full or wr) else (W - 1)
    if lo_min > hi_max or H < 2:
        p_inner = []
        p_top_strad = []
        p_bot_strad = []
    else:
        raw_poles = [
            (px, py) if axis == "X" else (py, px)
            for px, py in (k.内桩 if full else k.桩)
        ]
        p_inner = [(px, py) for px, py in raw_poles if lo_min <= px <= hi_max and 0 <= py <= H - 2]
        p_top_strad = (
            [(px, py) for px, py in raw_poles if lo_min <= px <= hi_max and py == -1]
            if (not full and not wt)
            else []
        )
        p_bot_strad = (
            [(px, py) for px, py in raw_poles if lo_min <= px <= hi_max and py == H - 1]
            if (not full and not wb)
            else []
        )

    beta_ext = (0 if (full or wt) else 1) + (0 if (full or wb) else 1)

    best_cnt: int | None = None
    best_h: int | None = None

    for col in range(W):
        cands: list[tuple[int, int, int]] = []
        for mx, _my, mw, mh in machs:
            if not (mx <= col < mx + mw):
                continue
            if not full:
                if (not wl and mx <= 4) or (not wr and mx + mw >= W - 4):
                    continue
            cands.append((max(lo_min, mx - 6), min(hi_max, mx + mw + 4), mh))
        if not cands:
            continue

        los = sorted({c[0] for c in cands})
        his = sorted({c[1] for c in cands})
        for a in los:
            for b in his:
                if a > b:
                    continue
                sub = [mh for ell, rrr, mh in cands if ell >= a and rrr <= b]
                if not sub:
                    continue
                S = tuple(sorted(set(sub)))
                p4, p5, p10 = PHI_CACHE.get(S) or (phi_pack(4, S), phi_pack(5, S), phi_pack(10, S))
                h_min, h_max = S[0], S[-1]

                pin_ab = [(px, py) for px, py in p_inner if a <= px <= b]
                K_in = len(pin_ab)
                I_in = sum(1 for px, _ in pin_ab if px <= col <= px + 1)
                j_top = sum(1 for px, _ in p_top_strad if a <= px <= b and px <= col <= px + 1)
                j_bot = sum(1 for px, _ in p_bot_strad if a <= px <= b and px <= col <= px + 1)
                J_end = j_top + j_bot

                delta_cnt_in = (10 // h_min) - 2 * (4 // h_min)
                delta_cnt_ext = (5 // h_min) - (4 // h_min)
                rhs_cnt = (2 + (10 // h_min)) * K_in + (1 + (5 // h_min)) * beta_ext
                lhs_cnt = len(sub) + delta_cnt_in * I_in + delta_cnt_ext * J_end
                sl_cnt = rhs_cnt - lhs_cnt

                delta_h_in = p10 - 2 * p4
                delta_h_ext = p5 - p4
                rhs_h = (p10 + 2 * h_max) * K_in + (p5 + h_max) * beta_ext
                lhs_h = sum(sub) + delta_h_in * I_in + delta_h_ext * J_end
                sl_h = rhs_h - lhs_h

                if best_cnt is None or sl_cnt < best_cnt:
                    best_cnt = sl_cnt
                if best_h is None or sl_h < best_h:
                    best_h = sl_h

    if best_cnt is None or best_h is None:
        return None
    return best_cnt, best_h


def 式(k) -> dict[str, int] | None:
    """`扫.py` 门禁接口：核验窗内供电机器在双轴各列/各行供电带上的台数紧界与背包高度紧界。"""
    if not k.机 or not k.有电:
        return None
    wholly_in = [
        m for m in k.机 if 0 <= m.x and m.x + m.w <= k.W and 0 <= m.y and m.y + m.h <= k.H
    ]
    if not wholly_in:
        return None

    vals = [v for v in (_eval_window_axis(k, "X", wholly_in), _eval_window_axis(k, "Y", wholly_in)) if v is not None]
    if not vals:
        return None
    return {
        "C16_单轴供电带台数界": min(v[0] for v in vals),
        "C16_单轴供电带背包高度界": min(v[1] for v in vals),
    }


def 合同式(c) -> dict[str, int] | None:
    """`咬合.py` 门禁接口：核验条文中线必交与块内可容整桩上限推论（与条文第 2 节推论严格逐项一致）。"""
    from blocks.catalog import BOX_SIDE, CORE_SIDE, size

    if c.供电 in ("relaxed_ignore", "不管") or c.台 == 0:
        return None
    d = c.d
    W, H = c.W, c.H
    wl, wr, wt, wb = c.墙["左"], c.墙["右"], c.墙["上"], c.墙["下"]
    full = c.供电 in ("self_contained", "自供")

    obs: set[tuple[int, int]] = {
        (xx, yy)
        for rx, ry, rw, rh in d.get("空地", ())
        for xx in range(max(0, rx), min(W, rx + rw))
        for yy in range(max(0, ry), min(H, ry + rh))
    }
    has_core = False
    if d.get("核"):
        has_core = True
        if d["核"][0] is not None:
            x0, y0 = d["xy"]
            cx, cy = d["核"][0][0] - x0, d["核"][0][1] - y0
            for xx in range(max(0, cx), min(W, cx + CORE_SIDE)):
                for yy in range(max(0, cy), min(H, cy + CORE_SIDE)):
                    obs.add((xx, yy))

    x0, y0 = d["xy"]
    walls = d.get("墙口", ())
    quota = d.get("配额") or {}
    wall_cells: set[tuple[int, int]] = set()
    if walls and not quota and any(w[2] is not None for w in walls):
        for ws, st, ore in walls:
            if ore is None:
                continue
            pts = (
                [(0, st - y0 + i) for i in range(3)]
                if (ws == "左" and wl)
                else ([(st - x0 + i, H - 1) for i in range(3)] if (ws == "下" and wb) else [])
            )
            for px, py in pts:
                if 0 <= px < W and 0 <= py < H:
                    wall_cells.add((px, py))
        obs_area = len(obs | wall_cells)
    else:
        q_tot = sum(quota.values()) if quota else 0
        wall_extra = max(0, 3 * q_tot - (1 if (q_tot >= 2 and wl and wb) else 0))
        obs_area = len(obs) + wall_extra

    core_extra = (CORE_SIDE * CORE_SIDE) if (has_core and d["核"][0] is None) else 0
    box_area = BOX_SIDE * BOX_SIDE * d.get("箱", 0)
    free_for_poles = W * H - c.机格 - box_area - obs_area - core_extra
    if free_for_poles < 0:
        return {"C16_中线供电带台数推论": free_for_poles, "C16_中线供电带高度推论": free_for_poles}

    m3 = sum(k for n, k in c.规格.items() if size(n) == (3, 3))
    m5 = sum(k for n, k in c.规格.items() if size(n) == (5, 5))
    m6 = sum(k for n, k in c.规格.items() if sorted(size(n)) == [4, 6])

    best_cnt: int | None = None
    best_h: int | None = None

    for w_perp, l_para, c_wl, c_wr, c_wt, c_wb in (
        (W, H, wl, wr, wt, wb),
        (H, W, wt, wb, wl, wr),
    ):
        if not (full or (c_wl and c_wr)):
            continue
        f5 = m5 if (w_perp >= 5 and w_perp <= 9 and l_para >= 5) else (m5 if w_perp < 5 else 0)
        f6 = m6 if w_perp <= 7 else 0
        f3 = m3 if w_perp <= 5 else 0
        n_forced = f5 + f6 + f3
        if n_forced == 0:
            continue
        if w_perp < 3 or l_para < 3 or (f5 > 0 and (w_perp < 5 or l_para < 5)) or (f6 > 0 and (min(w_perp, l_para) < 4 or max(w_perp, l_para) < 6)):
            return {"C16_中线供电带台数推论": -1, "C16_中线供电带高度推论": -1}

        h_sum_min = 5 * f5 + (6 * f6 if w_perp < 6 else 4 * f6) + 3 * f3
        s_poss: set[int] = set()
        if f3 > 0:
            s_poss.add(3)
        if f5 > 0:
            s_poss.add(5)
        if f6 > 0:
            if w_perp < 6:
                s_poss.add(6)
            elif l_para < 6:
                s_poss.add(4)
            else:
                s_poss.update((4, 6))
        S = tuple(sorted(s_poss))
        p4, p5, p10 = PHI_CACHE[S]
        h_min, h_max = S[0], S[-1]

        k_avail = 0 if (w_perp < 2 or l_para < 2) else min(free_for_poles // 4, (w_perp // 2) * (l_para // 2))
        beta = (0 if (full or c_wt) else 1) + (0 if (full or c_wb) else 1)

        # 若 w_perp in {2, 3}，所有 0 <= px <= w_perp - 2 的整桩均必覆盖中线 x_c = 1，故 I_{x_c} = K_in
        if w_perp <= 3:
            per_pole_cnt = 2 + 2 * (4 // h_min)
            per_pole_h = 2 * p4 + 2 * h_max
        else:
            per_pole_cnt = 2 + (10 // h_min)
            per_pole_h = p10 + 2 * h_max

        sl_cnt = per_pole_cnt * k_avail + (1 + (5 // h_min)) * beta - n_forced
        sl_h = per_pole_h * k_avail + (p5 + h_max) * beta - h_sum_min

        if best_cnt is None or sl_cnt < best_cnt:
            best_cnt = sl_cnt
        if best_h is None or sl_h < best_h:
            best_h = sl_h

    if best_cnt is None or best_h is None:
        return None
    return {
        "C16_中线供电带台数推论": best_cnt,
        "C16_中线供电带高度推论": best_h,
    }


def _run_xiaoge_gates() -> None:
    """运行《检查方案.md》第 4 关（主动造反例 -> 精确无解）与第 6 关（收紧一格 -> 自核零错取等见证）。"""
    from 扫 import 块
    from 小格 import 小格, 自核

    print("=== 运行 小格.py 第 4 关（混带+许桥+半载全放开主动造反例）与第 6 关（取等见证 + 自核） ===")

    # 1. 自供 h=3 旁侧供电带（无同线遮挡 I=0）：单桩最多覆盖 5 台、总高 Phi_10({3})+2*3 = 15（严于 wt-44 的 16）
    t0 = time.time()
    g1_bad = 小格(5, 18, 墙="", 型={"精炼炉:蓝铁块": 6}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g1_bad.m.add(g1_bad.台() >= 6)
    g1_bad.m.add(g1_bad.桩格 <= 4)  # K_in <= 1；W=5 内每台 3x3 必过中列 x=2
    r1_bad = g1_bad.解(秒=20, 核=4)
    print(f"  [1a 第4关 自供 5x18 单桩 3x3 >=6台(高18)] -> {r1_bad} ({time.time()-t0:.2f}s)")
    assert r1_bad == "无解", f"预期无解，实得 {r1_bad}"

    t0 = time.time()
    g1_ok = 小格(5, 15, 墙="", 型={"精炼炉:蓝铁块": 5}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g1_ok.m.add(g1_ok.台() >= 5)
    g1_ok.m.add(g1_ok.桩格 <= 4)
    r1_ok = g1_ok.解(秒=20, 核=4)
    assert isinstance(r1_ok, dict), f"预期有解，实得 {r1_ok}"
    err1 = 自核(r1_ok)
    sl1 = 式(块(r1_ok))
    print(f"  [1b 第6关 自供 5x15 单桩 3x3 ==5台(高15)] -> 有解, 自核={err1}, 式={sl1} ({time.time()-t0:.2f}s)")
    assert err1 == [] and sl1["C16_单轴供电带台数界"] == 0 and sl1["C16_单轴供电带背包高度界"] == 0

    # 2. 自供 h=3 同列桩体折减（W=3 时整桩必压列 x=1，I_1=1：delta_台=1, delta_高=3 => 最多 4 台、高 12）
    t0 = time.time()
    g2_bad = 小格(3, 18, 墙="", 型={"精炼炉:蓝铁块": 5}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g2_bad.m.add(g2_bad.台() >= 5)
    g2_bad.m.add(g2_bad.桩格 <= 4)
    r2_bad = g2_bad.解(秒=20, 核=4)
    print(f"  [2a 第4关 自供 3x18 同列遮挡单桩 3x3 >=5台] -> {r2_bad} ({time.time()-t0:.2f}s)")
    assert r2_bad == "无解", f"预期无解，实得 {r2_bad}"

    t0 = time.time()
    g2_ok = 小格(3, 14, 墙="", 型={"精炼炉:蓝铁块": 4}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g2_ok.m.add(g2_ok.台() >= 4)
    g2_ok.m.add(g2_ok.桩格 <= 4)
    r2_ok = g2_ok.解(秒=20, 核=4)
    assert isinstance(r2_ok, dict), f"预期有解，实得 {r2_ok}"
    err2 = 自核(r2_ok)
    sl2 = 式(块(r2_ok))
    print(f"  [2b 第6关 自供 3x14 同列遮挡单桩 3x3 ==4台(高12)] -> 有解, 自核={err2}, 式={sl2} ({time.time()-t0:.2f}s)")
    assert err2 == [] and sl2["C16_单轴供电带台数界"] == 0 and sl2["C16_单轴供电带背包高度界"] == 0

    # 3. 自供 h=5 (5x5) 同列桩体折减（W=5 时 5x5 必满跨 0..4，在桩所在列 I_x=1：delta_台=2, delta_高=10 => 最多 2 台、高 10！）
    t0 = time.time()
    g3_bad = 小格(5, 17, 墙="", 型={"种植机:砂叶": 3}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g3_bad.m.add(g3_bad.台() >= 3)
    g3_bad.m.add(g3_bad.桩格 <= 4)
    r3_bad = g3_bad.解(秒=20, 核=4)
    print(f"  [3a 第4关 自供 5x17 同列遮挡单桩 5x5 >=3台(高15+桩2=17)] -> {r3_bad} ({time.time()-t0:.2f}s)")
    assert r3_bad == "无解", f"预期无解，实得 {r3_bad}"

    t0 = time.time()
    g3_ok = 小格(5, 12, 墙="", 型={"种植机:砂叶": 2}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g3_ok.m.add(g3_ok.台() >= 2)
    g3_ok.m.add(g3_ok.桩格 <= 4)
    r3_ok = g3_ok.解(秒=20, 核=4)
    assert isinstance(r3_ok, dict), f"预期有解，实得 {r3_ok}"
    err3 = 自核(r3_ok)
    sl3 = 式(块(r3_ok))
    print(f"  [3b 第6关 自供 5x12 同列遮挡单桩 5x5 ==2台(高10)] -> 有解, 自核={err3}, 式={sl3} ({time.time()-t0:.2f}s)")
    assert err3 == [] and sl3["C16_单轴供电带台数界"] == 0 and sl3["C16_单轴供电带背包高度界"] == 0

    # 4. 自供 h=6 (4x6 研磨机，W=4 时只能竖成宽4高6，且桩必压某列 I_x=1：Phi_10({6})+12=18 而非 wt-44 的 22，折减 delta_高=6 => 最多 2 台、高 12）
    t0 = time.time()
    g4_bad = 小格(4, 20, 墙="", 型={"研磨机:致密蓝铁粉末": 3}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g4_bad.m.add(g4_bad.台() >= 3)
    g4_bad.m.add(g4_bad.桩格 <= 4)
    r4_bad = g4_bad.解(秒=20, 核=4)
    print(f"  [4a 第4关 自供 4x20 同列遮挡单桩 4x6 >=3台(高18+桩2=20)] -> {r4_bad} ({time.time()-t0:.2f}s)")
    assert r4_bad == "无解", f"预期无解，实得 {r4_bad}"

    t0 = time.time()
    g4_ok = 小格(4, 14, 墙="", 型={"研磨机:致密蓝铁粉末": 2}, 供="自供", 专带=False, 满载=False, 禁桥=False)
    g4_ok.m.add(g4_ok.台() >= 2)
    g4_ok.m.add(g4_ok.桩格 <= 4)
    r4_ok = g4_ok.解(秒=20, 核=4)
    assert isinstance(r4_ok, dict), f"预期有解，实得 {r4_ok}"
    err4 = 自核(r4_ok)
    sl4 = 式(块(r4_ok))
    print(f"  [4b 第6关 自供 4x14 同列遮挡单桩 4x6 ==2台(高12)] -> 有解, 自核={err4}, 式={sl4} ({time.time()-t0:.2f}s)")
    assert err4 == [] and sl4["C16_单轴供电带台数界"] == 0 and sl4["C16_单轴供电带背包高度界"] == 0

    # 5. 可借外桩（供="借桩"，墙="左右下"，仅上边开放 beta=1，K_in=0 无行带内桩）：
    #    W=5 内每台 3x3 必过 x=2 且左右贴死墙不可借；仅靠上边外桩/骑缝桩至多 2 台、高 Phi_5({3})+3 = 6（严于 wt-44 的 5+3=8）
    t0 = time.time()
    g5_bad = 小格(5, 10, 墙="左右下", 型={"精炼炉:蓝铁块": 3}, 供="借桩", 专带=False, 满载=False, 禁桥=False)
    g5_bad.m.add(g5_bad.台() >= 3)
    for (px, py), pv in g5_bad.pole.items():
        if 0 <= py <= 8:
            g5_bad.m.add(pv == 0)
    r5_bad = g5_bad.解(秒=20, 核=4)
    print(f"  [5a 第4关 借桩 5x10 墙=左右下 K_in=0 仅靠上端借电 3x3 >=3台] -> {r5_bad} ({time.time()-t0:.2f}s)")
    assert r5_bad == "无解", f"预期无解，实得 {r5_bad}"

    t0 = time.time()
    g5_ok = 小格(5, 10, 墙="左右下", 型={"精炼炉:蓝铁块": 2}, 供="借桩", 专带=False, 满载=False, 禁桥=False)
    g5_ok.m.add(g5_ok.台() >= 2)
    g5_ok.m.add(g5_ok.桩格 == 0)
    g5_ok.m.add(sum(g5_ok.pole.values()) <= 1)
    r5_ok = g5_ok.解(秒=10, 核=4)
    assert isinstance(r5_ok, dict), f"预期有解，实得 {r5_ok}"
    err5 = 自核(r5_ok)
    sl5 = 式(块(r5_ok))
    print(f"  [5b 第6关 借桩 5x10 墙=左右下 零内桩格纯靠上端外桩 3x3 ==2台(高6)] -> 有解, 自核={err5}, 式={sl5} ({time.time()-t0:.2f}s)")
    assert err5 == [] and sl5["C16_单轴供电带台数界"] == 0 and sl5["C16_单轴供电带背包高度界"] == 0


def _run_extra_benchmarks() -> None:
    """在 145 片下切叶与 75 道低占比题（含真图对照与已知成图叶）上核验合同式零误杀与触发情况。"""
    from 咬合 import 题
    from blocks.contract import BlockContract

    run_dir = Path("~/zmd-work/runs")

    def plain(c, **more):
        f = c.frame
        off = lambda p: f.y if p.side in "左右" else f.x
        return dict(
            W=f.w,
            H=f.h,
            xy=(f.x, f.y),
            root=tuple(c.root),
            规格=dict(c.specs),
            箱=len(c.boxes),
            供电=c.power.mode,
            过=[(p.side, p.io, p.item, p.rate, p.window[0] - off(p), p.window[1] - off(p)) for p in c.pins],
            墙口=[(w.side, w.start, w.ore) for w in c.walls],
            配额=dict(c.quota or ()),
            核=None
            if not c.core
            else (
                c.core.xy,
                c.core.axis,
                [tuple(o) for o in c.core.outputs],
                [tuple(l) for l in c.core.inputs],
            ),
            空地=[(r.x - f.x, r.y - f.y, r.w, r.h) for r in c.reserves],
            **more,
        )

    live_leaf_keys: set[str] = set()
    for jf in sorted((run_dir / "lbbd-双线攻坚-20261229/Claude-v4/下切").glob("叶子试摆*.jsonl")):
        for line in open(jf):
            rec = json.loads(line)
            if rec.get("果") == "成" and "key" in rec:
                w, fn, idx = rec["key"]
                live_leaf_keys.add(f"{w}/{fn}.叶子.jsonl#{idx}")

    leaf_app = leaf_kill = leaf_live_kill = 0
    for where in ("取样_步长", "取样_顶点", "取样_现解", "取样_压价"):
        for fpath in sorted(glob.glob(str(run_dir / f"lbbd-双线攻坚-20261229/Claude-v4/下切/{where}/*.叶子.jsonl"))):
            for idx, line in enumerate(open(fpath)):
                key = f"{where}/{Path(fpath).name}#{idx}"
                q = BlockContract.from_dict(json.loads(line)["q"])
                res = 合同式(题(plain(q, 号=key)))
                if res is not None:
                    leaf_app += 1
                    if min(res.values()) < 0:
                        leaf_kill += 1
                        if key in live_leaf_keys:
                            leaf_live_kill += 1

    low_app = low_kill = low_ctrl_kill = 0
    for line in open(run_dir / "约束与任务制-20261230/C2/低占比/题.jsonl"):
        rec = json.loads(line)
        q = BlockContract.from_dict(rec["题"])
        res = 合同式(题(plain(q, 号=str(rec["键"]))))
        if res is not None:
            low_app += 1
            if min(res.values()) < 0:
                low_kill += 1
                if rec["组"] == "对照":
                    low_ctrl_kill += 1

    print("\n=== 附加题集复核（145 下切叶 + 75 低占比含真图对照） ===")
    print(f"  145 下切叶：适用 {leaf_app}/145，判死 {leaf_kill}，已知成图叶误杀 {leaf_live_kill}")
    print(f"  75 低占比题：适用 {low_app}/75，判死 {low_kill}，31 真图对照误杀 {low_ctrl_kill}")
    assert leaf_live_kill == 0 and low_ctrl_kill == 0


if __name__ == "__main__":
    _run_xiaoge_gates()
    _run_extra_benchmarks()
    print("\nALL C16 GATES PASSED.")
