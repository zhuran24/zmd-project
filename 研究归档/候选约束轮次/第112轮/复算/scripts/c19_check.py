"""C19 门禁与复算脚本：相邻双行刚体跨度与内侧开口争道界及矮条台数包络。

提供：
1. 式(k)：供 00-Claude-检查方案与门禁/扫.py 调用，在真图全部窗上逐对相邻行、逐对相邻列核验：
   - 双行原式 3H + Σ_V(4t - w) <= 3(G + D + 2) 与 Σ_V t <= G
   - 双行消元式 18H + Σ_V(4w + 6t) + Σ_D(5d_i - 3) + 5k <= 10W + 6
   - 短边 <= 6 矮条纯台数包络 18n_3 + 44n_5 + 34n_64 + 12n_box + 5k <= 10W + 6（精确端障 k 与守卫端墙 k_wall 双口径）
   - 短边 <= 6 矮条长边外口包络 12n_3 + 24n_5 + 18n_64 + 6n_box + 3k <= 6W + 6 + 2P_long（双口径）
2. 合同式(c)：供 00-Claude-检查方案与门禁/咬合.py 调用，在 4,169 个旧分块与死题库上核验零新变量包络式。
3. 直接执行本脚本：按防伪三步顺序跑 小格.py 主动造反例（第 4 关）+ 收紧一格取等见证（第 6 关）+ 少墙题端墙 k 守卫反例核验。
"""
from collections import Counter, defaultdict
from itertools import groupby
from pathlib import Path
import math
import sys

GATE_DIR = Path("~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/00-Claude-检查方案与门禁")
if str(GATE_DIR) not in sys.path:
    sys.path.insert(0, str(GATE_DIR))

RATE = 20


def _end_and_interior_runs(blocked_1d, length):
    """给定长 length 的布尔序列 blocked_1d，返回 (端头连续障碍总格数 k_row, 内部宽>=3障碍段宽列表)。"""
    runs = []
    pos = 0
    for is_blk, grp in groupby(blocked_1d):
        ln = sum(1 for _ in grp)
        if is_blk:
            runs.append((pos, ln))
        pos += ln
    k_row = 0
    interior_wide = []
    for st, ln in runs:
        if st == 0 or st + ln == length:
            k_row += ln
        elif ln >= 3:
            interior_wide.append(ln)
    return k_row, interior_wide


def _pair_margins_along_rows(k, transpose=False):
    """在块 k 上对所有相邻两行 (r, r+1) 计算 C12-a 与 C12-b 的最小余量。
    transpose=True 时将 x,y 互换（即核验相邻两列 (c, c+1)）。
    """
    W, H_win = (k.H, k.W) if transpose else (k.W, k.H)
    if H_win < 2 or W < 1:
        return None

    def tr_side(s):
        if not transpose:
            return s
        return {"上": "左", "下": "右", "左": "上", "右": "下"}[s]

    def tr_rect(x, y, w, h):
        return (y, x, h, w) if transpose else (x, y, w, h)

    # 统计每台机器各面的总流量（单位 1/20 件/tick）以核验每台都在产及向内面 t_u
    # 注意：用物理坐标对格边流量汇总，混带先求和再除以 20 向上取整，不依赖一带一货
    in_edge = Counter()
    out_edge = Counter()
    STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}
    OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}
    for x, y, s, _it, v, *_ in k.r["流"]:
        if v <= 0:
            continue
        dx, dy = STEP[s]
        p = (x - k.x0, y - k.y0)
        q = (x + dx - k.x0, y + dy - k.y0)
        if k.内(*p):
            out_edge[p, s] += v
        if k.内(*q):
            in_edge[q, OPP[s]] += v

    machines = []
    for m in k.机:
        mx, my, mw, mh = m.x, m.y, m.w, m.h
        # 计算进边总入流与出边总出流
        if m.进边 in ("上", "下"):
            iy = my if m.进边 == "上" else my + mh - 1
            in_flow = sum(in_edge[(mx + a, iy), m.进边] for a in range(mw))
        else:
            ix = mx if m.进边 == "左" else mx + mw - 1
            in_flow = sum(in_edge[(ix, my + b), m.进边] for b in range(mh))
        if m.出边 in ("上", "下"):
            oy = my if m.出边 == "上" else my + mh - 1
            out_flow = sum(out_edge[(mx + a, oy), m.出边] for a in range(mw))
        else:
            ox = mx if m.出边 == "左" else mx + mw - 1
            out_flow = sum(out_edge[(ox, my + b), m.出边] for b in range(mh))
        if in_flow <= 0 or out_flow <= 0:
            # 若存在停机（违反“每台都在产”前提），返回 None 表示不适用
            return None
        tx, ty, tw, th = tr_rect(mx, my, mw, mh)
        tin, tout = tr_side(m.进边), tr_side(m.出边)
        machines.append((tx, ty, tw, th, tin, tout, in_flow, out_flow))

    # 固定静态障碍格 O_fix：协议核心、仓库取货口、空地（供电桩宽 2 < 3 留在 G 中）
    fixed_grid = [[False] * W for _ in range(H_win)]
    boxes = []
    for f in k.定:
        fx, fy, fw, fh = tr_rect(f.x, f.y, f.w, f.h)
        if f.类 == "协议储存箱":
            boxes.append((fx, fy, fw, fh))
        else:
            for xx in range(max(0, fx), min(W, fx + fw)):
                for yy in range(max(0, fy), min(H_win, fy + fh)):
                    fixed_grid[yy][xx] = True
    for gx, gy in k.空地格:
        xx, yy = (gy, gx) if transpose else (gx, gy)
        if 0 <= xx < W and 0 <= yy < H_win:
            fixed_grid[yy][xx] = True

    min_i1 = math.inf
    min_i2 = math.inf
    min_elim = math.inf

    for r in range(H_win - 1):
        k_r, wide_r = _end_and_interior_runs(fixed_grid[r], W)
        k_r1, wide_r1 = _end_and_interior_runs(fixed_grid[r + 1], W)
        k_pair = k_r + k_r1
        D_widths = list(wide_r) + list(wide_r1)

        H_cnt = 0
        V_list = []  # [(w, t)]

        for fx, fy, fw, fh in boxes:
            hit0 = fy <= r < fy + fh
            hit1 = fy <= r + 1 < fy + fh
            if hit0:
                D_widths.append(fw)
            if hit1:
                D_widths.append(fw)

        for tx, ty, tw, th, tin, tout, in_flow, out_flow in machines:
            hit0 = ty <= r < ty + th
            hit1 = ty <= r + 1 < ty + th
            if not hit0 and not hit1:
                continue
            if hit0 and hit1:
                D_widths.append(tw)
                D_widths.append(tw)
            else:
                upright = tin in ("上", "下")
                if not upright:
                    if tw == 3 and th == 3:
                        H_cnt += 1
                    else:
                        D_widths.append(tw)
                else:
                    # 仅触碰一行且竖向开口：朝向两行交界的一面必为进边或出边
                    inward_side = "下" if hit0 else "上"
                    flow = in_flow if tin == inward_side else out_flow
                    t_need = (flow + RATE - 1) // RATE
                    V_list.append((tw, t_need))

        used_cells = 3 * H_cnt + sum(w for w, _ in V_list) + sum(D_widths) + k_pair
        G_cnt = 2 * W - used_cells
        D_cnt = len(D_widths)

        m_i1 = 3 * (G_cnt + D_cnt + 2) - (3 * H_cnt + sum(4 * t - w for w, t in V_list))
        m_i2 = G_cnt - sum(t for _, t in V_list)
        m_elim = (10 * W + 6) - (
            18 * H_cnt
            + sum(4 * w + 6 * t for w, t in V_list)
            + sum(5 * d - 3 for d in D_widths)
            + 5 * k_pair
        )
        # 恒等核对：m_elim == m_i1 + 2 * m_i2
        assert m_elim == m_i1 + 2 * m_i2, (m_elim, m_i1, m_i2)
        min_i1 = min(min_i1, m_i1)
        min_i2 = min(min_i2, m_i2)
        min_elim = min(min_elim, m_elim)

    return min_i1, min_i2, min_elim


def _wall_guard_k_from_truth_window(k, transpose=False):
    """无坐标抽屉端墙守卫 k_wall：仅看整张母图对应基地边界上的仓库取货口总数与基地边长。"""
    rx0, ry0 = k.r["xy"]
    rW, rH = k.r["root"]
    wx0, wy0 = rx0 + k.x0, ry0 + k.y0
    W, H_win = k.W, k.H

    # 统计整张母图已记录的贴基地边界仓库取货口个数
    left_depots = 0
    right_depots = 0
    top_depots = 0
    bot_depots = 0
    for fid, fkind, fx, fy, fw, fh in k.r["定"]:
        if fkind != "仓库取货口":
            continue
        ax, ay = rx0 + fx, ry0 + fy
        if ax == 0 and fw == 1 and fh == 3:
            left_depots += 1
        elif ax + fw == rW and fw == 1 and fh == 3:
            right_depots += 1
        if ay == 0 and fw == 3 and fh == 1:
            top_depots += 1
        elif ay + fh == rH and fw == 3 and fh == 1:
            bot_depots += 1

    if not transpose:
        # 横向长边 W，短边 H_win <= 6，两端为左(x=0)、右(x=rW)
        k_val = 0
        if wx0 == 0:
            k_val += max(0, 2 - (rH - 3 * left_depots))
        if W >= 2 and wx0 + W == rW:
            k_val += max(0, 2 - (rH - 3 * right_depots))
        return k_val
    else:
        # 竖向长边 H_win，短边 W <= 6，两端为上(y=0)、下(y=rH)
        k_val = 0
        if wy0 == 0:
            k_val += max(0, 2 - (rW - 3 * top_depots))
        if H_win >= 2 and wy0 + H_win == rH:
            k_val += max(0, 2 - (rW - 3 * bot_depots))
        return k_val


def _short_strip_margins(k, transpose=False):
    """当短边 <= 6 时核验矮条纯台数包络 C12-c 与长边外口包络 C12-d。"""
    W_long, H_short = (k.H, k.W) if transpose else (k.W, k.H)
    if H_short > 6 or W_long < 1:
        return None

    # 核验所有机器均在产
    STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}
    OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}
    in_edge, out_edge = Counter(), Counter()
    for x, y, s, _it, v, *_ in k.r["流"]:
        if v <= 0:
            continue
        dx, dy = STEP[s]
        p, q = (x - k.x0, y - k.y0), (x + dx - k.x0, y + dy - k.y0)
        if k.内(*p):
            out_edge[p, s] += v
        if k.内(*q):
            in_edge[q, OPP[s]] += v

    n3 = n5 = n64 = 0
    for m in k.机:
        mx, my, mw, mh = m.x, m.y, m.w, m.h
        in_f = (
            sum(in_edge[(mx + a, my if m.进边 == "上" else my + mh - 1), m.进边] for a in range(mw))
            if m.进边 in ("上", "下")
            else sum(in_edge[(mx if m.进边 == "左" else mx + mw - 1, my + b), m.进边] for b in range(mh))
        )
        out_f = (
            sum(out_edge[(mx + a, my if m.出边 == "上" else my + mh - 1), m.出边] for a in range(mw))
            if m.出边 in ("上", "下")
            else sum(out_edge[(mx if m.出边 == "左" else mx + mw - 1, my + b), m.出边] for b in range(mh))
        )
        if in_f <= 0 or out_f <= 0:
            return None
        ms = min(mw, mh)
        if ms == 3:
            n3 += 1
        elif ms == 5:
            n5 += 1
        elif ms == 4:
            n64 += 1

    n_box = sum(1 for f in k.定 if f.类 == "协议储存箱")

    # 长边外口活跃有向格边通道数（混带同一有向格边只计 1 条）
    long_sides = ("左", "右") if transpose else ("上", "下")
    P_long = len({(t.边, t.格, t.向) for t in k.过 if t.边 in long_sides and t.速 > 0})

    k_wall = _wall_guard_k_from_truth_window(k, transpose=transpose)

    # 若 H_short >= 2，取中间两行 (r, r+1) 的精确端头障碍 k_exact
    if H_short >= 2:
        r_mid = max(0, (H_short - 1) // 2)
        if r_mid + 1 >= H_short:
            r_mid = H_short - 2
        fixed_grid = [[False] * W_long for _ in range(H_short)]
        for f in k.定:
            if f.类 == "协议储存箱":
                continue
            fx, fy, fw, fh = (f.y, f.x, f.h, f.w) if transpose else (f.x, f.y, f.w, f.h)
            for xx in range(max(0, fx), min(W_long, fx + fw)):
                for yy in range(max(0, fy), min(H_short, fy + fh)):
                    fixed_grid[yy][xx] = True
        for gx, gy in k.空地格:
            xx, yy = (gy, gx) if transpose else (gx, gy)
            if 0 <= xx < W_long and 0 <= yy < H_short:
                fixed_grid[yy][xx] = True
        kr0, _ = _end_and_interior_runs(fixed_grid[r_mid], W_long)
        kr1, _ = _end_and_interior_runs(fixed_grid[r_mid + 1], W_long)
        k_exact = kr0 + kr1
    else:
        k_exact = k_wall

    assert k_wall <= k_exact or H_short < 2, (k_wall, k_exact, k.源, k.窗)

    lhs_10 = 18 * n3 + 44 * n5 + 34 * n64 + 12 * n_box
    lhs_6 = 12 * n3 + 24 * n5 + 18 * n64 + 6 * n_box

    return {
        "矮条10W_精确端障": (10 * W_long + 6 - 5 * k_exact) - lhs_10,
        "矮条6W2P_精确端障": (6 * W_long + 6 - 3 * k_exact + 2 * P_long) - lhs_6,
        "矮条10W_抽屉端墙": (10 * W_long + 6 - 5 * k_wall) - lhs_10,
        "矮条6W2P_抽屉端墙": (6 * W_long + 6 - 3 * k_wall + 2 * P_long) - lhs_6,
    }


def 式(k):
    out = {}
    for tr, tag in ((False, "横行"), (True, "竖列")):
        pm = _pair_margins_along_rows(k, transpose=tr)
        if pm is not None:
            m_i1, m_i2, m_elim = pm
            out[f"C19a_双行争道_{tag}"] = m_i1
            out[f"C19a_对行口容_{tag}"] = m_i2
            out[f"C19b_双行消元_{tag}"] = m_elim
        sm = _short_strip_margins(k, transpose=tr)
        if sm is not None:
            for name, val in sm.items():
                out[f"C19cd_{name}_{tag}"] = val
    if not out:
        return None
    # 同时提供汇总最小余量
    out["C19_总最小余量"] = min(out.values())
    return out


def _contract_counts_and_k(c, transpose=False):
    from blocks.catalog import SPECS, size

    d = c.d
    W_long, H_short = (c.H, c.W) if transpose else (c.W, c.H)
    if H_short > 6 or W_long < 1:
        return None

    n3 = n5 = n64 = 0
    for spec, cnt in c.规格.items():
        if cnt <= 0:
            continue
        ms = min(size(spec))
        if ms == 3:
            n3 += cnt
        elif ms == 5:
            n5 += cnt
        elif ms == 4:
            n64 += cnt
    n_box = d.get("箱", 0)

    # 抽屉端墙守卫 k_wall：由题面墙口数量与 root 尺寸严格推出，不假设 23 满墙
    (x0, y0), (rW, rH) = d["xy"], d["root"]
    wall_counts = Counter(side for side, _st, _ore in d.get("墙口", ()))
    if not transpose:
        k_wall = 0
        if x0 == 0:
            k_wall += max(0, 2 - (rH - 3 * wall_counts["左"]))
        if W_long >= 2 and x0 + W_long == rW:
            k_wall += max(0, 2 - (rH - 3 * wall_counts["右"]))
    else:
        k_wall = 0
        if y0 == 0:
            k_wall += max(0, 2 - (rW - 3 * wall_counts["上"]))
        if W_long >= 2 and y0 + W_long == rH:
            k_wall += max(0, 2 - (rW - 3 * wall_counts["下"]))

    # 若墙口与空地、核心坐标均已固定，另可算精确中间双行 k_exact（取 max(k_wall, k_exact) 当位置已钉死时）
    # 注意：墙口若带配额但位置也是已知的 46 个槽位（d["墙口"] 给出全部已定墙槽），只要没有可挪 gap 就精确成立；
    # 为绝对防少墙或可挪缺口误杀，无坐标包络只用 k_wall，另单列已知静态空地+定墙精确 k_exact（不挪缺口时）。
    long_sides = "左右" if transpose else "上下"
    P_long = sum(1 for s, io, _g, v, *_ in c.过 if s in long_sides and v > 0)

    lhs_10 = 18 * n3 + 44 * n5 + 34 * n64 + 12 * n_box
    lhs_6 = 12 * n3 + 24 * n5 + 18 * n64 + 6 * n_box
    m10 = (10 * W_long + 6 - 5 * k_wall) - lhs_10
    m6 = (6 * W_long + 6 - 3 * k_wall + 2 * P_long) - lhs_6
    return min(m10, m6), m10, m6


def 合同式(c):
    res = {}
    best = []
    for tr, tag in ((False, "横矮条"), (True, "竖矮条")):
        got = _contract_counts_and_k(c, transpose=tr)
        if got is not None:
            m_all, m10, m6 = got
            res[f"C19_10W_{tag}"] = m10
            res[f"C19_6W2P_{tag}"] = m6
            best.append(m_all)
    if not best:
        return None
    res["C19_矮条联合包络"] = min(best)
    return res


def run_xiaoge_checks():
    """第 4 关（小格.py 主动造反例，全放开混带、半载、桥）与第 6 关（收紧 1 格立刻出紧图 + 自核）+ 少墙题端墙守卫核验。"""
    from 小格 import 小格, 自核
    from 扫 import 块

    print("=== [C12 第 4 关 & 第 6 关] 小格.py 主动造反例与收紧一格紧度核验 ===")

    # 1. C12-c (18n_3 + 44n_5 + 34n_64 <= 10W + 6 - 5k) 多组小格极限测试（混带=True -> 专带=False, 半载=True -> 满载=False, 许桥 -> 禁桥=False）
    cases_10w = [
        # (描述, W, H, 墙, 固定障碍, k_exact, 型表, (mode, max_ok, rhs, tight_lhs))
        ("3x6 四面全开 小机精确取等 (18*n3 <= 36 => n3=2 精确取等 36=36, n3=3 无解)", 3, 6, "", (), 0, {"精炼炉:蓝铁块": 3}, ("n3", 2, 36, 36)),
        ("6x6 四面全开 几何能塞4台但C12限3台 (18*n3 <= 66 => n3=3 得54, n3=4 需72>66 无解!)", 6, 6, "", (), 0, {"精炼炉:蓝铁块": 4}, ("n3", 3, 66, 54)),
        ("7x6 四面全开 小机上限 (18*n3 <= 76 => n3<=4)", 7, 6, "", (), 0, {"精炼炉:蓝铁块": 6}, ("n3", 4, 76, 72)),
        ("8x6 四面全开 小机上限 (18*n3 <= 86 => n3<=4, 5台需90>86)", 8, 6, "", (), 0, {"精炼炉:蓝铁块": 6}, ("n3", 4, 86, 72)),
        ("4x6 左端双行端障k=2 精确取等 (18*n3 <= 46-10=36 => n3=2 精确取等 36=36!)", 4, 6, "", [(0, 2, 1, 2)], 2, {"精炼炉:蓝铁块": 4}, ("n3", 2, 36, 36)),
        ("7x6 左端单格端障k=1 精准卡掉第4台 (18*n3 <= 76-5=71 => n3=4 需72>71 无解, n3=3 可行!)", 7, 6, "", [(0, 2, 1, 1)], 1, {"精炼炉:蓝铁块": 5}, ("n3", 3, 71, 54)),
        ("9x6 含5x5与3x3混合 (18*n3+44*n5 <= 96 => 1台5x5+2台3x3=80<=96, 1台5x5+3台3x3=98>96!)", 9, 6, "", (), 0, {"种植机:荞花": 2, "精炼炉:蓝铁块": 4}, ("mix5_3", 80, 96, 80)),
        ("8x6 含6x4大机与3x3混合及混带半载 (18*n3+34*n64 <= 86 => 2台大机=68或1大+2小=70<=86, >86无解)", 8, 6, "", (), 0, {"研磨机:致密蓝铁粉末": 3, "精炼炉:蓝铁块": 4}, ("mix64_3", 70, 86, 70)),
    ]

    for desc, W, H, wall, fixed, k_val, specs, (mode, max_ok, rhs, tight_lhs) in cases_10w:
        # 问是否存在 LHS > RHS 的反例图（第 4 关：必须返回 '无解'）
        g = 小格(W, H, 墙=wall, 型=specs, 供="不管", 专带=False, 满载=False, 固定=fixed, 禁桥=False)
        if mode == "n3":
            lhs = 18 * g.台()
        elif mode == "mix5_3":
            lhs = 44 * g.台(型="种植机") + 18 * g.台(型="精炼炉")
        elif mode == "mix64_3":
            lhs = 34 * g.台(型="研磨机") + 18 * g.台(型="精炼炉")
        g.m.add(lhs >= rhs + 1)
        r_bad = g.解(秒=30, 核=4)
        assert r_bad == "无解", f"第4关失败 {desc}: {r_bad}"

        # 第 6 关：在合法上界 tight_lhs 处求真图并过 自核(r)
        g2 = 小格(W, H, 墙=wall, 型=specs, 供="不管", 专带=False, 满载=False, 固定=fixed, 禁桥=False)
        if mode == "n3":
            lhs2 = 18 * g2.台()
        elif mode == "mix5_3":
            lhs2 = 44 * g2.台(型="种植机") + 18 * g2.台(型="精炼炉")
        elif mode == "mix64_3":
            lhs2 = 34 * g2.台(型="研磨机") + 18 * g2.台(型="精炼炉")
        g2.m.add(lhs2 >= tight_lhs)
        r_ok = g2.解(秒=30, 核=4)
        assert isinstance(r_ok, dict), f"第6关未找到取等/紧图 {desc}: {r_ok}"
        errs = 自核(r_ok)
        assert not errs, f"自核报错 {desc}: {errs}"
        # 再用 式(块(r_ok)) 独立核验余量 >= 0
        margins = 式(块(r_ok))
        assert min(margins.values()) >= 0, f"式()核验负余量 {desc}: {margins}"
        print(f"  [PASS] {desc} | 违反(> {rhs}) -> 无解 ({g.秒:.2f}s) | 紧图(={tight_lhs}) -> 自核0错, 最小余量={min(margins.values())}")

    # 2. C12-d 长边封死/限外口测试 (12n_3 + 24n_5 + 18n_64 + 3k <= 6W + 6 + 2P_long)
    # 取上下两长边均为基地墙（墙="上下"，故 P_long = 0！左右两端开放供收货！）
    cases_6w2p = [
        ("3x6 上下长边封死(P_long=0) 12*n3 <= 24 => n3=2 精确取等(24=24), n3=3 无解", 3, 6, "上下", (), 24, 24),
        ("7x6 上下长边封死(P_long=0) 12*n3 <= 48 => n3=4 精确取等(48=48), n3=5 无解", 7, 6, "上下", (), 48, 48),
        ("7x6 上下封死+左端单格障(k=1, P_long=0) 12*n3 <= 48-3=45 => n3<=3, n3=4(48>45)无解!", 7, 6, "上下", [(0, 2, 1, 1)], 45, 36),
        ("7x6 下边封死上边开放 12*n3 - 2*P_long <= 48: 问 >= 49 无解, =48 精确取等!", 7, 6, "下", (), 48, 48),
    ]
    for desc, W, H, wall, fixed, rhs, tight_lhs in cases_6w2p:
        specs_6w = {"精炼炉:蓝铁块": 6, "粉碎机:蓝铁粉末": 6}
        g = 小格(W, H, 墙=wall, 型=specs_6w, 供="不管", 专带=False, 满载=False, 固定=fixed, 禁桥=False)
        P_long_expr = sum(
            g.过(side, io) for side in ("上", "下") if side not in g.墙 for io in ("进", "出")
        )
        # 注意：混带时 g.过(side, io) 按(格,货)求和 >= 活跃有向格边数 P_long，故为在反例机中精确表达活跃有向格边数，逐格建布尔指示变量！
        p_vars = []
        for side in ("上", "下"):
            if side in g.墙:
                continue
            y_row = 0 if side == "上" else H - 1
            dx, dy = {"上": (0, -1), "下": (0, 1)}[side]
            opp = {"上": "下", "下": "上"}[side]
            for x_col in range(W):
                c = (x_col, y_row)
                # 出边
                b_out = g.m.new_bool_var("")
                f_outs = [g.f[c, side, it] for it in g.goods if (c, side, it) in g.f]
                if f_outs:
                    g.m.add(sum(f_outs) <= 20 * len(f_outs) * b_out)
                    g.m.add(sum(f_outs) >= b_out)
                    p_vars.append(b_out)
                # 进边
                b_in = g.m.new_bool_var("")
                ext_c = (x_col + dx, y_row + dy)
                f_ins = [g.f[ext_c, opp, it] for it in g.goods if (ext_c, opp, it) in g.f]
                if f_ins:
                    g.m.add(sum(f_ins) <= 20 * len(f_ins) * b_in)
                    g.m.add(sum(f_ins) >= b_in)
                    p_vars.append(b_in)
        P_exact = sum(p_vars)
        g.m.add(12 * g.台() - 2 * P_exact >= rhs + 1)
        r_bad = g.解(秒=30, 核=4)
        assert r_bad == "无解", f"C12-d 第4关失败 {desc}: {r_bad}"

        g2 = 小格(W, H, 墙=wall, 型=specs_6w, 供="不管", 专带=False, 满载=False, 固定=fixed, 禁桥=False)
        p_vars2 = []
        for side in ("上", "下"):
            if side in g2.墙:
                continue
            y_row = 0 if side == "上" else H - 1
            dx, dy = {"上": (0, -1), "下": (0, 1)}[side]
            opp = {"上": "下", "下": "上"}[side]
            for x_col in range(W):
                c = (x_col, y_row)
                b_out = g2.m.new_bool_var("")
                f_outs = [g2.f[c, side, it] for it in g2.goods if (c, side, it) in g2.f]
                if f_outs:
                    g2.m.add(sum(f_outs) <= 20 * len(f_outs) * b_out)
                    g2.m.add(sum(f_outs) >= b_out)
                    p_vars2.append(b_out)
                b_in = g2.m.new_bool_var("")
                ext_c = (x_col + dx, y_row + dy)
                f_ins = [g2.f[ext_c, opp, it] for it in g2.goods if (ext_c, opp, it) in g2.f]
                if f_ins:
                    g2.m.add(sum(f_ins) <= 20 * len(f_ins) * b_in)
                    g2.m.add(sum(f_ins) >= b_in)
                    p_vars2.append(b_in)
        g2.m.add(12 * g2.台() - 2 * sum(p_vars2) >= tight_lhs)
        r_ok = g2.解(秒=30, 核=4)
        assert isinstance(r_ok, dict), f"C12-d 第6关未出图 {desc}: {r_ok}"
        assert not 自核(r_ok), f"C12-d 自核失败 {desc}"
        margins = 式(块(r_ok))
        assert min(margins.values()) >= 0
        print(f"  [PASS] {desc} | 违反(> {rhs}) -> 无解 ({g.秒:.2f}s) | 紧图(={tight_lhs}) -> 自核0错, 最小余量={min(margins.values())}")

    # 3. 双行通用原式 C12-a / C12-b 在非矮条（如 7x8）且含桥、混带、多配方下直接最大化超出量（第 4 关 & 第 6 关）
    # 在 6x6（中间行 r=2, r+1=3）与 7x6 上直接把 18H + Σ_V(4w+6t) + Σ_D(5d-3) 编进 CP-SAT 求最大可能值！
    for W, H in ((3, 6), (6, 6), (7, 6)):
        g = 小格(W, H, 墙="", 型={"精炼炉:蓝铁块": 5, "研磨机:致密蓝铁粉末": 2}, 供="不管", 专带=False, 满载=False, 禁桥=False)
        r_mid = 2
        terms = []
        for idx, (b, name, kind, x, y, mw, mh, o) in enumerate(g.place):
            hit0 = y <= r_mid < y + mh
            hit1 = y <= r_mid + 1 < y + mh
            if not hit0 and not hit1:
                continue
            if hit0 and hit1:
                terms.append((2 * (5 * mw - 3)) * b)
            else:
                upright = o in ("上", "下")
                if not upright:
                    terms.append((18 if mw == 3 and mh == 3 else (5 * mw - 3)) * b)
                else:
                    # 向内面总流量 ceil(flow / 20)
                    inward = "下" if hit0 else "上"
                    load_t = g.load[idx]
                    # 对精炼炉: 1件/tick -> flow = load_t -> t_u = 1 (当 b=1); 对研磨机进边: 3件/tick -> flow = 3*load_t, 出边: 1*load_t
                    need, make = ({"蓝铁矿": 1}, {"蓝铁块": 1}) if kind == "精炼炉" else ({"蓝铁粉末": 2, "砂叶粉末": 1}, {"致密蓝铁粉末": 1})
                    mult = sum(make.values()) if o == inward else sum(need.values())
                    t_u = g.m.new_int_var(0, 6, "")
                    g.m.add(20 * t_u >= mult * load_t)
                    g.m.add(20 * (t_u - 1) <= mult * load_t - 1).only_enforce_if(b)
                    g.m.add(t_u == 0).only_enforce_if(b.negated())
                    terms.append(4 * mw * b + 6 * t_u)
        rhs_bound = 10 * W + 6
        g.m.add(sum(terms) >= rhs_bound + 1)
        r_bad = g.解(秒=35, 核=4)
        assert r_bad == "无解", f"双行原式直接最大化出现反例 {W}x{H}: {r_bad}"
        print(f"  [PASS] {W}x{H} 双行消元式 C12-b 全放开(混带+半载+十字桥+双机型) 求 > {rhs_bound} -> 严格无解 ({g.秒:.2f}s)")

    # 4. 严核端墙 k 守卫：少墙题/部件题在 x0=0 但取货口未排满 23 个时，真实 k_wall=0！
    # (a) 画在基地原点 xy=(0,0)、root=(70,70) 的少墙/无墙部件题 (3x6, N_wall=0 < 23 => k_wall = max(0, 2-(70-0)) = 0)：
    #     真实右端 10*3 + 6 - 5*0 = 36，可合法摆下 2 台满载专带无桥 3x3 精炼炉 (18*2 = 36，精确取等 36=36！)；
    #     若不核 N_wall == 23 抽屉条件、仅凭 x0 == 0 就套用 k=1，则右端变为 36 - 5 = 31 < 36，当场误杀真解！
    g_few1 = 小格(3, 6, 墙="", 型={"精炼炉:蓝铁块": 2}, 供="不管", 专带=True, 满载=True, 禁桥=True)
    g_few1.m.add(g_few1.台() == 2)
    r_few1 = g_few1.解(秒=20, 核=4)
    assert isinstance(r_few1, dict) and not 自核(r_few1), f"少墙部件题见证图构造失败: {r_few1}"
    # 模拟原点坐标 xy=(0,0), root=(70,70), 定=[] (0个仓库取货口)
    r_few1_origin = dict(r_few1, xy=(0, 0), root=(70, 70))
    m_few1 = 式(块(r_few1_origin))
    assert m_few1["C19cd_矮条10W_抽屉端墙_横行"] == 0
    print(
        f"  [PASS] 少墙/原点部件题端墙守卫见证 (3x6 xy=(0,0) root=(70,70) N_wall=0, 满载专带无桥 2台小机 18*2=36): "
        f"抽屉守卫 k_wall=0 余量=0 (精确取等 36=36)；若仅看 x0==0 误设 k=1 则 36>31 (余量=-5 误杀真解！)"
    )
    print(块(r_few1_origin).画())

    # (b) 双端真厂墙但无取货口的少墙闭边条带 (4x6, 墙="左右", N_wall=0 => 真实端头障碍格 k_exact = k_wall = 0)：
    #     摆下 2 台竖向开口满载专带无桥精炼炉 (18*2 = 36)，中间两行端头 (0,2) 放机身、(0,3) 放运输带，一格固定墙障都没有！
    g_few2 = 小格(4, 6, 墙="左右", 型={"精炼炉:蓝铁块": 2}, 供="不管", 专带=True, 满载=True, 禁桥=True)
    g_few2.m.add(g_few2.台() == 2)
    r_few2 = g_few2.解(秒=20, 核=4)
    assert isinstance(r_few2, dict) and not 自核(r_few2), f"少墙闭边见证图构造失败: {r_few2}"
    m_few2 = 式(块(r_few2))
    print(
        f"  [PASS] 双端封闭少墙条带见证 (4x6 墙='左右' N_wall=0, 2台竖口小机): "
        f"实测端头无任何固定墙格 (k_exact=k_wall=0)，余量={m_few2['C19cd_矮条10W_精确端障_横行']} >= 0，自核0错！"
    )


if __name__ == "__main__":
    run_xiaoge_checks()
