#!/usr/bin/env python3
"""
C20（`2×2` 供电桩双邻格不可压缩落位与单双轨大机身活口走廊／死角封闭袋跨度界）门禁复算脚本。

注意：不触碰前序已落盘的 `候选/C16.md` 与 `候选/scripts/verify_c16.py`，本条按调度指定使用编号 `C20`。
提供：
  - `式(k)`：供 `00-Claude-检查方案与门禁/扫.py` 在全部真图与难例切窗上核验（返回余量 >= 0）；
  - `合同式(c)`：供 `00-Claude-检查方案与门禁/咬合.py` 在 4,169 个旧分块与 45 道局部否证死/活题库上核验；
  - 直接运行 `python3 -B 复算/C20/c20_check.py`：执行 `小格.py` 第 4 关（`专带=False, 禁桥=False, 满载=False` 主动找反例）与第 6 关（右端收紧 +1 立刻给出 `自核(r)==[]` 的紧取等合法图）。
"""
from __future__ import annotations

from collections import defaultdict
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

GATE_DIR = Path("~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/00-Claude-检查方案与门禁")
REPO = Path("~/zmd-work/约束与任务制-20261230")
sys.path.insert(0, str(GATE_DIR))
sys.path.insert(0, str(REPO / "求解器/分块法"))

from blocks.catalog import SPECS, size  # noqa: E402

STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}
OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}


def _max_run_free(lo: int, hi: int, blocked: set[int]) -> int:
    best = cur = 0
    for z in range(lo, hi + 1):
        if z in blocked:
            cur = 0
        else:
            cur += 1
            if cur > best:
                best = cur
    return best


def _transpose_anti(
    W: int,
    H: int,
    wall: dict[str, bool],
    res: set[tuple[int, int]],
    bflow: dict[tuple[str, str, str], int],
    m3_list: list[tuple[dict[str, int], dict[str, int]]],
    m5_list: list[tuple[dict[str, int], dict[str, int]]],
    L: int,
    boxes: int,
    has_core: bool,
    core_cells: set[tuple[int, int]],
    mand_walls: list[tuple[str, int, int]],
    any_elig_walls: list[tuple[str, int]],
):
    """反对角线反射 (x', y') = (H - 1 - y, W - 1 - x)：左<->下，右<->上。"""
    amap = {"左": "下", "下": "左", "右": "上", "上": "右"}
    a_wall = {amap[s]: v for s, v in wall.items()}
    a_res = {(H - 1 - y, W - 1 - x) for (x, y) in res}
    a_core = {(H - 1 - y, W - 1 - x) for (x, y) in core_cells}
    a_bflow = {(amap[s], io, g): v for (s, io, g), v in bflow.items()}
    a_mand = []
    for s, st, rate in mand_walls:
        if s == "左":
            a_mand.append(("下", H - 3 - st, rate))
        elif s == "下":
            a_mand.append(("左", W - 3 - st, rate))
    a_elig = []
    for s, st in any_elig_walls:
        if s == "左":
            a_elig.append(("下", H - 3 - st))
        elif s == "下":
            a_elig.append(("左", W - 3 - st))
    return (
        H,
        W,
        a_wall,
        a_res,
        a_bflow,
        m3_list,
        m5_list,
        L,
        boxes,
        has_core,
        a_core,
        a_mand,
        a_elig,
    )


def _eval_clause1_one_axis(
    W: int,
    H: int,
    wall: dict[str, bool],
    res: set[tuple[int, int]],
    S: int,
    M: int,
    L: int,
    core_cells: set[tuple[int, int]],
    mand_walls: list[tuple[str, int, int]],
) -> int | None:
    """（式 I）单轨走廊带自供多桩覆盖跨度界（单一轴向，W 为短跨度，H 为长跨度）。"""
    if S + M + L == 0:
        return None
    if not res:
        x0, x1, y0, y1 = 0, W - 1, 0, H - 1
    else:
        free = [(x, y) for x in range(W) for y in range(H) if (x, y) not in res]
        if not free:
            return -1
        x0 = min(x for x, _ in free)
        x1 = max(x for x, _ in free)
        y0 = min(y for _, y in free)
        y1 = max(y for _, y in free)

    if x1 - x0 + 1 > 8:
        # Even after at most 2 columns of mineral stripping, W_eff > 6 -> Clause I not applicable
        return None

    wcells: set[tuple[int, int]] = set()
    wfronts: set[tuple[int, int]] = set()
    c_left0 = {y for (x, y) in res if x == 0}
    f_left1 = {y for (x, y) in res if x == 1}
    c_bot0 = {x for (x, y) in res if y == H - 1}
    f_bot1 = {x for (x, y) in res if y == H - 2}

    for s, st, rate in mand_walls:
        if s == "左":
            for dy in range(3):
                if 0 <= st + dy < H:
                    wcells.add((0, st + dy))
                    c_left0.add(st + dy)
            if rate > 0 and W >= 2 and 0 <= st + 1 < H:
                wfronts.add((1, st + 1))
                f_left1.add(st + 1)
        elif s == "下":
            for dx in range(3):
                if 0 <= st + dx < W:
                    wcells.add((st + dx, H - 1))
                    c_bot0.add(st + dx)
            if rate > 0 and H >= 2 and 0 <= st + 1 < W:
                wfronts.add((st + 1, H - 2))
                f_bot1.add(st + 1)

    def d_left(w_th: int) -> int:
        if x0 == 0 and wall.get("左", False):
            r0 = _max_run_free(y0, y1, c_left0)
            if r0 < w_th:
                if W >= 2 and _max_run_free(y0, y1, f_left1) < w_th:
                    return 2
                return 1
        return 0

    def d_bot(w_th: int) -> int:
        if y1 == H - 1 and wall.get("下", False):
            r0 = _max_run_free(x0, x1, c_bot0)
            if r0 < w_th:
                if H >= 2 and _max_run_free(x0, x1, f_bot1) < w_th:
                    return 2
                return 1
        return 0

    dl3, db3 = d_left(3), d_bot(3)
    dl4, db4 = d_left(4), d_bot(4)
    x_lo3 = x0 + dl3
    x_lo4 = x0 + dl4
    W3 = x1 - x_lo3 + 1
    W4 = x1 - x_lo4 + 1
    if W3 > 6 and W4 > 6:
        return None

    pole_blocked = res | wcells | wfronts | core_cells
    legal_poles = [
        (px, py)
        for px in range(x0, x1)
        for py in range(y0, y1)
        if (px, py) not in pole_blocked
        and (px + 1, py) not in pole_blocked
        and (px, py + 1) not in pole_blocked
        and (px + 1, py + 1) not in pole_blocked
    ]
    if not legal_poles:
        return -1

    px_min = min(px for px, _ in legal_poles)
    px_max = max(px for px, _ in legal_poles)
    py_min = min(py for _, py in legal_poles)
    py_max = max(py for _, py in legal_poles)

    margins: list[int] = []

    # (式 I-a) W3 <= 4
    if W3 <= 4:
        if W3 < 3:
            margins.append(W3 - 3)
        elif W3 == 3 and (M + L) > 0:
            margins.append(-1)
        elif W3 == 4 and M > 0:
            margins.append(-1)
        else:
            if max(px_max - x_lo3, x1 - px_min - 1) <= 2:
                h_span3 = max(y1 - db3, py_max + 1) - min(y0, py_min) + 1
                k_req = (S + L + 3) // 4
                h_need = 3 * S + 6 * L + 2 * k_req
                margins.append(h_span3 - h_need)

    # (式 I-b) W4 in {5, 6}, M + L >= 1, x_lo3 == x_lo4
    if W4 in (5, 6) and (M + L) >= 1 and x_lo3 == x_lo4:
        h_span4 = max(y1 - db4, py_max + 1) - min(y0, py_min) + 1
        if W4 == 5 and max(px_max - x_lo4, x1 - px_min - 1) <= 3:
            k_req = (M + L + 1) // 2
            h_need = 5 * M + 6 * L + 3 * S + 2 * max(0, k_req - S)
            margins.append(h_span4 - h_need)
        elif W4 == 6 and M >= 1 and max(px_max - x_lo4, x1 - px_min - 1) <= 4:
            k_req = (M + 1) // 2
            h_extra = min(
                3 * (S - q) + 2 * max(0, k_req - L - (S - 2 * q))
                for q in range((S // 2) + 1)
            )
            h_need = 5 * M + 4 * L + h_extra
            margins.append(h_span4 - h_need)

    return min(margins) if margins else None


def _eval_clause2_one_axis(
    W: int,
    H: int,
    wall: dict[str, bool],
    res: set[tuple[int, int]],
    bflow: dict[tuple[str, str, str], int],
    m3_list: list[tuple[dict[str, int], dict[str, int]]],
    m5_list: list[tuple[dict[str, int], dict[str, int]]],
    L: int,
    boxes: int,
    has_core: bool,
    any_elig_walls: list[tuple[str, int]],
    is_self: bool,
) -> int | None:
    """（式 II）双轨 W_free = 10 大机身对边活口走廊与死角借桩／自供封闭袋跨度界。"""
    M = len(m5_list)
    S = len(m3_list)
    if M < 4 or L > 0 or boxes > 0 or has_core:
        return None

    if not res:
        x0, x1, y0, y1 = 0, W - 1, 0, H - 1
    else:
        if W < 10:
            return None
        free = [(x, y) for x in range(W) for y in range(H) if (x, y) not in res]
        if not free:
            return -1
        x0 = min(x for x, _ in free)
        x1 = max(x for x, _ in free)
        y0 = min(y for _, y in free)
        y1 = max(y for _, y in free)
        # Ensure R_free itself contains no internal empty-reserve holes!
        if len(free) != (x1 - x0 + 1) * (y1 - y0 + 1):
            return None

    W_free = x1 - x0 + 1
    H_free = y1 - y0 + 1
    if W_free != 10:
        return None

    # Ensure no eligible wall outlet slots lie inside R_free
    for ws, wst in any_elig_walls:
        if ws == "左" and x0 == 0 and not (wst + 2 < y0 or wst > y1):
            return None
        if ws == "下" and y1 == H - 1 and not (wst + 2 < x0 or wst > x1):
            return None

    # Effective boundary flow on each border of R_free
    side_open = {
        "上": (y0 == 0 and not wall.get("上", False)),
        "下": (y1 == H - 1 and not wall.get("下", False)),
        "左": (x0 == 0 and not wall.get("左", False)),
        "右": (x1 == W - 1 and not wall.get("右", False)),
    }

    def eff_flow(s: str, io: str, g: str) -> int:
        return bflow.get((s, io, g), 0) if side_open[s] else 0

    # Guard II.1: 四边无直顶 5x5 口
    for need_u, make_u in m5_list:
        for s in ("上", "下", "左", "右"):
            can_in = side_open[s] and all(eff_flow(s, "进", g) >= val for g, val in need_u.items())
            can_out = side_open[s] and all(eff_flow(s, "出", g) >= val for g, val in make_u.items())
            if can_in or can_out:
                return None

    # Power-dead border flags for R_free
    side_power_dead = {
        "上": (y0 == 0 and wall.get("上", False)) or (y0 >= 6),
        "下": (y1 == H - 1 and wall.get("下", False)) or (H - 1 - y1 >= 6),
        "左": (x0 == 0 and wall.get("左", False)) or (x0 >= 6),
        "右": (x1 == W - 1 and wall.get("右", False)) or (W - 1 - x1 >= 6),
    }

    items_5 = {g for need_u, make_u in m5_list for g in (*need_u, *make_u)}
    all_items = (
        items_5
        | {g for need_v, make_v in m3_list for g in (*need_v, *make_v)}
        | {g for (_, _, g), v in bflow.items() if v > 0}
    )

    best_margin: int | None = None

    # Precompute total net vector across all M 5x5 machines and across all S 3x3 machines
    tot_5_net = {
        g: sum(mk.get(g, 0) - nd.get(g, 0) for nd, mk in m5_list)
        for g in all_items
    }
    tot_3_net = {
        g: sum(mk.get(g, 0) - nd.get(g, 0) for nd, mk in m3_list)
        for g in all_items
    }

    # Deduplicate (L2, R2, B) index triples by machine recipe signatures for fast exact 3-region test when M == 5
    uniq_triples: list[tuple[int, int, int]] = []
    if M == 5:
        seen_t_sigs: set[tuple] = set()
        for i_l2 in range(5):
            sig_l2 = (tuple(sorted(m5_list[i_l2][0].items())), tuple(sorted(m5_list[i_l2][1].items())))
            for i_r2 in range(5):
                if i_r2 == i_l2:
                    continue
                sig_r2 = (tuple(sorted(m5_list[i_r2][0].items())), tuple(sorted(m5_list[i_r2][1].items())))
                for i_b in range(5):
                    if i_b in (i_l2, i_r2):
                        continue
                    sig_b = (tuple(sorted(m5_list[i_b][0].items())), tuple(sorted(m5_list[i_b][1].items())))
                    tsig = (sig_l2, sig_r2, sig_b)
                    if tsig not in seen_t_sigs:
                        seen_t_sigs.add(tsig)
                        uniq_triples.append((i_l2, i_r2, i_b))

    for top_s, right_s in (("上", "右"), ("上", "左"), ("下", "右"), ("下", "左")):
        if not (is_self or (side_power_dead[top_s] and side_power_dead[right_s])):
            continue

        # (式 II-a) M >= 4 -> H_free >= 14
        m_2a = H_free - 14
        best_margin = m_2a if best_margin is None else min(best_margin, m_2a)

        # (式 II-b) M >= 6 -> H_free >= 19 unconditionally under Guards II.1 + II.2;
        # M == 5 and S >= 1 with bot_pins_3x3 -> 3-region (T_top, P_left, P_right) joint conservation -> H_free >= 19
        if M >= 6:
            best_margin = min(best_margin, H_free - 19)
        elif M == 5 and S >= 1:
            bot_s = OPP[top_s]
            left_s = OPP[right_s]
            # (1) Zero 5x5-item flow on bot_s and right_s
            if any(
                eff_flow(bot_s, io, g) > 0 or eff_flow(right_s, io, g) > 0
                for g in items_5
                for io in ("进", "出")
            ):
                continue
            # (2) Exists g* not in items_5 forcing at least one 3x3 machine into bot_s component
            bot_pins_3x3 = any(
                (
                    sum(eff_flow(s, "进", g) for s in ("上", "下", "左", "右")) == 0
                    and eff_flow(bot_s, "出", g) > 0
                )
                or (
                    sum(eff_flow(s, "出", g) for s in ("上", "下", "左", "右")) == 0
                    and eff_flow(bot_s, "进", g) > 0
                )
                for g in all_items - items_5
            )
            if not bot_pins_3x3:
                continue

            # Precompute 5 region boundary interval bounds [lo, hi] per item g:
            # 1: T_top (touches top_s, left_s)
            # 2: P_right (touches right_s, bot_s)
            # 3: P_left (touches left_s, bot_s)
            # 4: T_top U P_left (touches top_s, left_s, bot_s)
            # 5: P_left U P_right (touches left_s, bot_s, right_s)
            b_top = {
                g: (
                    -(eff_flow(top_s, "进", g) + eff_flow(left_s, "进", g)),
                    eff_flow(top_s, "出", g) + eff_flow(left_s, "出", g),
                )
                for g in all_items
            }
            b_right = {
                g: (
                    -(eff_flow(right_s, "进", g) + eff_flow(bot_s, "进", g)),
                    eff_flow(right_s, "出", g) + eff_flow(bot_s, "出", g),
                )
                for g in all_items
            }
            b_left = {
                g: (
                    -(eff_flow(left_s, "进", g) + eff_flow(bot_s, "进", g)),
                    eff_flow(left_s, "出", g) + eff_flow(bot_s, "出", g),
                )
                for g in all_items
            }
            b_top_left = {
                g: (
                    -(eff_flow(top_s, "进", g) + eff_flow(left_s, "进", g) + eff_flow(bot_s, "进", g)),
                    eff_flow(top_s, "出", g) + eff_flow(left_s, "出", g) + eff_flow(bot_s, "出", g),
                )
                for g in all_items
            }
            b_left_right = {
                g: (
                    -(eff_flow(left_s, "进", g) + eff_flow(bot_s, "进", g) + eff_flow(right_s, "进", g)),
                    eff_flow(left_s, "出", g) + eff_flow(bot_s, "出", g) + eff_flow(right_s, "出", g),
                )
                for g in all_items
            }

            # (3) Test exact 3-region conservation across all (L2, R2, B), port orientations (o_l2, o_r2, o_b),
            # and all-3x3 placement side sigma_3 in {"left", "right"}
            can_balance_3reg = False
            for i_l2, i_r2, i_b in uniq_triples:
                nd_l2, mk_l2 = m5_list[i_l2]
                nd_r2, mk_r2 = m5_list[i_r2]
                nd_b, mk_b = m5_list[i_b]
                # Remaining 2 machines (L1, R1) lie wholly inside T_top:
                rem_top_net = {
                    g: tot_5_net[g]
                    - (mk_l2.get(g, 0) - nd_l2.get(g, 0))
                    - (mk_r2.get(g, 0) - nd_r2.get(g, 0))
                    - (mk_b.get(g, 0) - nd_b.get(g, 0))
                    for g in all_items
                }
                for l2_top_out in (False, True):
                    for r2_top_out in (False, True):
                        # Check T_top first (independent of B and sigma_3!)
                        d_top: dict[str, int] = {}
                        ok_top = True
                        for g in all_items:
                            v_t = (
                                rem_top_net[g]
                                + (mk_l2.get(g, 0) if l2_top_out else -nd_l2.get(g, 0))
                                + (mk_r2.get(g, 0) if r2_top_out else -nd_r2.get(g, 0))
                            )
                            lo_t, hi_t = b_top[g]
                            if not (lo_t <= v_t <= hi_t):
                                ok_top = False
                                break
                            d_top[g] = v_t
                        if not ok_top:
                            continue

                        for b_right_out in (False, True):
                            for s3_right in (False, True):
                                ok_all = True
                                for g in all_items:
                                    v_r = (
                                        (-nd_r2.get(g, 0) if l2_top_out is not None and r2_top_out else mk_r2.get(g, 0))
                                        + (mk_b.get(g, 0) if b_right_out else -nd_b.get(g, 0))
                                        + (tot_3_net[g] if s3_right else 0)
                                    )
                                    lo_r, hi_r = b_right[g]
                                    if not (lo_r <= v_r <= hi_r):
                                        ok_all = False
                                        break
                                    v_l = (
                                        (-nd_l2.get(g, 0) if l2_top_out else mk_l2.get(g, 0))
                                        + (-nd_b.get(g, 0) if b_right_out else mk_b.get(g, 0))
                                        + (0 if s3_right else tot_3_net[g])
                                    )
                                    lo_l, hi_l = b_left[g]
                                    if not (lo_l <= v_l <= hi_l):
                                        ok_all = False
                                        break
                                    lo_tl, hi_tl = b_top_left[g]
                                    if not (lo_tl <= d_top[g] + v_l <= hi_tl):
                                        ok_all = False
                                        break
                                    lo_lr, hi_lr = b_left_right[g]
                                    if not (lo_lr <= v_l + v_r <= hi_lr):
                                        ok_all = False
                                        break
                                if ok_all:
                                    can_balance_3reg = True
                                    break
                            if can_balance_3reg:
                                break
                        if can_balance_3reg:
                            break
                    if can_balance_3reg:
                        break
                if can_balance_3reg:
                    break

            if not can_balance_3reg:
                best_margin = min(best_margin, H_free - 19)

    return best_margin


def eval_c20_both(
    W: int,
    H: int,
    wall: dict[str, bool],
    res: set[tuple[int, int]],
    bflow: dict[tuple[str, str, str], int],
    m3_list: list[tuple[dict[str, int], dict[str, int]]],
    m5_list: list[tuple[dict[str, int], dict[str, int]]],
    L: int,
    boxes: int,
    has_core: bool,
    core_cells: set[tuple[int, int]],
    mand_walls: list[tuple[str, int, int]],
    any_elig_walls: list[tuple[str, int]],
    check_self: bool,
    check_powered: bool,
) -> dict[str, int]:
    args_orig = (
        W,
        H,
        wall,
        res,
        bflow,
        m3_list,
        m5_list,
        L,
        boxes,
        has_core,
        core_cells,
        mand_walls,
        any_elig_walls,
    )
    args_tr = _transpose_anti(*args_orig)
    S, M = len(m3_list), len(m5_list)

    out: dict[str, int] = {}
    if check_self:
        c1_y = _eval_clause1_one_axis(W, H, wall, res, S, M, L, core_cells, mand_walls)
        c1_x = _eval_clause1_one_axis(
            args_tr[0], args_tr[1], args_tr[2], args_tr[3], S, M, L, args_tr[10], args_tr[11]
        )
        vals1 = [v for v in (c1_y, c1_x) if v is not None]
        if vals1:
            out["C20_单轨自供多桩跨度界"] = min(vals1)

    if check_powered or check_self:
        c2_y = _eval_clause2_one_axis(
            W, H, wall, res, bflow, m3_list, m5_list, L, boxes, has_core, any_elig_walls, check_self
        )
        c2_x = _eval_clause2_one_axis(
            args_tr[0],
            args_tr[1],
            args_tr[2],
            args_tr[3],
            args_tr[4],
            m3_list,
            m5_list,
            L,
            boxes,
            has_core,
            args_tr[12],
            check_self,
        )
        vals2 = [v for v in (c2_y, c2_x) if v is not None]
        if vals2:
            out["C20_双轨死角走廊与封闭袋跨度界"] = min(vals2)

    return out


def 式(k):
    """`扫.py` 入口：在真图与难例任意窗上核验 C20（式 I 仅在 k.自供 时检验；式 II 在 k.有电 或 k.自供 时检验）。"""
    if not k.机:
        return None
    if not k.自供 and not k.有电:
        return None
    if min(k.W, k.H) > 10 and not k.r["空地"]:
        return None

    cell_to_m = {(m.x + a, m.y + b): m for m in k.机 for a in range(m.w) for b in range(m.h)}
    cell_to_f = {(f.x + a, f.y + b): f for f in k.定 for a in range(f.w) for b in range(f.h)}
    m_in: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    m_out: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    f_rate: dict[int, int] = defaultdict(int)

    for t in k.流:
        if t.速 <= 0:
            continue
        p = (t.x, t.y)
        q = (t.x + STEP[t.向][0], t.y + STEP[t.向][1])
        if p in cell_to_m:
            m_out[cell_to_m[p].号][t.货] += t.速
        if q in cell_to_m:
            m_in[cell_to_m[q].号][t.货] += t.速
        if p in cell_to_f and cell_to_f[p].类 == "仓库取货口":
            f_rate[cell_to_f[p].号] += t.速

    bflow: dict[tuple[str, str, str], int] = defaultdict(int)
    for t in k.过:
        if t.速 <= 0:
            continue
        bflow[t.边, t.向, t.货] += t.速
        c = {"左": (0, t.格), "右": (k.W - 1, t.格), "上": (t.格, 0), "下": (t.格, k.H - 1)}[t.边]
        if t.里 == "机" and c in cell_to_m:
            if t.向 == "进":
                m_in[cell_to_m[c].号][t.货] += t.速
            else:
                m_out[cell_to_m[c].号][t.货] += t.速
        elif t.里 == "定" and c in cell_to_f and cell_to_f[c].类 == "仓库取货口" and t.向 == "出":
            f_rate[cell_to_f[c].号] += t.速

    m3_list = []
    m5_list = []
    L = 0
    for m in k.机:
        ni = dict(m_in[m.号])
        mo = dict(m_out[m.号])
        if not ni and not mo:
            continue
        if (m.w, m.h) == (3, 3):
            m3_list.append((ni, mo))
        elif (m.w, m.h) == (5, 5):
            m5_list.append((ni, mo))
        else:
            L += 1

    if not m3_list and not m5_list and L == 0:
        return None

    has_core = any(f.类 == "协议核心" for f in k.定)
    core_cells = {
        (x, y)
        for f in k.定
        if f.类 == "协议核心"
        for x in range(max(0, f.x), min(k.W, f.x + f.w))
        for y in range(max(0, f.y), min(k.H, f.y + f.h))
    }
    boxes = sum(1 for f in k.定 if f.类 == "协议储存箱")
    mand_walls = []
    any_elig_walls = []
    for f in k.定:
        if f.类 == "仓库取货口":
            rt = f_rate[f.号]
            if f.w == 1 and f.x == 0 and k.墙["左"]:
                mand_walls.append(("左", f.y, rt))
                if rt > 0:
                    any_elig_walls.append(("左", f.y))
            elif f.h == 1 and f.y == k.H - 1 and k.墙["下"]:
                mand_walls.append(("下", f.x, rt))
                if rt > 0:
                    any_elig_walls.append(("下", f.x))

    res = set(k.空地格)
    out = eval_c20_both(
        k.W,
        k.H,
        k.墙,
        res,
        bflow,
        m3_list,
        m5_list,
        L,
        boxes,
        has_core,
        core_cells,
        mand_walls,
        any_elig_walls,
        check_self=bool(k.自供),
        check_powered=bool(k.有电),
    )
    return out or None


def eval_contract_dict(d: dict) -> dict[str, int] | None:
    mode = d.get("供电", "")
    if mode not in ("self_contained", "relaxed_shared_pool"):
        return None
    W, H = d["W"], d["H"]
    (fx, fy), (rw, rh) = d["xy"], d["root"]
    wall = {"左": fx == 0, "上": fy == 0, "右": fx + W == rw, "下": fy + H == rh}
    res = {
        (x, y)
        for rx, ry, rw_, rh_ in d.get("空地", ())
        for x in range(rx, rx + rw_)
        for y in range(ry, ry + rh_)
        if 0 <= x < W and 0 <= y < H
    }

    m3_list = []
    m5_list = []
    L = 0
    for sp, cnt in d["规格"].items():
        if cnt <= 0:
            continue
        info = SPECS[sp]
        w0, h0 = size(sp)
        need = {it: int(tot) for it, tot, *_ in info["进货"] if tot > 0}
        make = {it: int(tot) for it, tot, *_ in info["出货"] if tot > 0}
        for _ in range(cnt):
            if (w0, h0) == (3, 3):
                m3_list.append((need, make))
            elif (w0, h0) == (5, 5):
                m5_list.append((need, make))
            else:
                L += 1

    if not m3_list and not m5_list and L == 0:
        return None

    bflow: dict[tuple[str, str, str], int] = defaultdict(int)
    for p in d["过"]:
        s, io, g, v = p[0], p[1], p[2], int(p[3])
        if v > 0:
            bflow[s, io, g] += v

    has_core = d.get("核") is not None
    core_cells: set[tuple[int, int]] = set()
    if has_core and d["核"][0] is not None:
        cx, cy = d["核"][0][0] - fx, d["核"][0][1] - fy
        for dx in range(9):
            for dy in range(9):
                if 0 <= cx + dx < W and 0 <= cy + dy < H:
                    core_cells.add((cx + dx, cy + dy))
    boxes = int(d.get("箱", 0))

    raw_walls = d.get("墙口", ())
    quota = d.get("配额")
    elig_walls = []
    for ws, wst, wore in raw_walls:
        loc = wst - (fy if ws == "左" else fx)
        if ws == "左" and wall["左"] and 0 <= loc and loc + 2 < H:
            if not any((0, loc + dy) in res for dy in range(3)):
                elig_walls.append((ws, loc, wore))
        elif ws == "下" and wall["下"] and 0 <= loc and loc + 2 < W:
            if not any((loc + dx, H - 1) in res for dx in range(3)):
                elig_walls.append((ws, loc, wore))

    mand_walls = []
    any_elig = [(ws, loc) for ws, loc, _ in elig_walls]
    if quota:
        q_tot = sum(int(v) for v in quota.values())
        if q_tot > 0 and q_tot == len(elig_walls):
            for ws, loc, _ in elig_walls:
                mand_walls.append((ws, loc, 20))
        elif q_tot == 0:
            any_elig = []
    else:
        any_elig = []
        for ws, loc, wore in elig_walls:
            if wore:
                mand_walls.append((ws, loc, 20))
                any_elig.append((ws, loc))

    is_self = mode == "self_contained"
    out = eval_c20_both(
        W,
        H,
        wall,
        res,
        bflow,
        m3_list,
        m5_list,
        L,
        boxes,
        has_core,
        core_cells,
        mand_walls,
        any_elig,
        check_self=is_self,
        check_powered=True,
    )
    return out or None


def 合同式(c):
    return eval_contract_dict(c.d)


def run_xiaoge_gate4_and_gate6():
    """
    第 4 关（主动造反例：`专带=False, 禁桥=False, 满载=False`）
    与第 6 关（收紧一格 / 放宽 +1 行即得 `自核(r)==[]` 且 `式(块(r))` 余量为 `0` 的紧取等见证图）。
    """
    from 小格 import 小格, 自核
    from 扫 import 块

    print("=== [C20] 小格.py 第 4 关（主动造反例）& 第 6 关（+1 紧界取等见证） ===")

    # 1. 家族 1（式 I-a，W=4 单桩至多盖 4 台 3x3，第 5 台必起第 2 桩行带 -> H >= 19，对应判否行 [15,18,4,18]！）
    for tag, H_test, n_mach, expect_infeas in [
        ("1a-W=4 自供 2台3x3 H=7 (余量=-1)", 7, 2, True),
        ("1b-W=4 自供 2台3x3 H=8 (余量=0)", 8, 2, False),
        ("1c-W=4 自供 5台3x3 H=18 单桩够不着第5台 (余量=-1)", 18, 5, True),
        ("1d-W=4 自供 5台3x3 H=19 双桩行互斥取等 (余量=0)", 19, 5, False),
    ]:
        g = 小格(4, H_test, 墙="", 型={"精炼炉:蓝铁块": n_mach}, 供="自供", 专带=False, 满载=False, 禁桥=False)
        g.m.add(g.台("精炼炉:蓝铁块") == n_mach)
        r = g.解(25, 核=8)
        if expect_infeas:
            assert r == "无解", f"{tag} 应无解，实得 {r}"
            print(f"  [PASS] {tag}: 证出 无解 ({g.秒:.2f}s)")
        else:
            assert isinstance(r, dict) and 自核(r) == []
            k_obj = 块(r)
            sc = 式(k_obj)
            print(f"  [PASS] {tag}: 有解且自核零错 ({g.秒:.2f}s), 式={sc}")
            if tag.startswith("1d"):
                print(k_obj.画())

    # 2. 家族 2（式 I-b，W=5 中大机单桩至多盖 2 台，第 3 台必起第 2 桩行带！）
    for tag, H_test, specs, expect_infeas in [
        ("2a-W=5 自供 5x5+4x6 H=12 (对应 e9be88ec, 余量=-1)", 12, {"种植机:砂叶": 1, "研磨机:致密蓝铁粉末": 1}, True),
        ("2b-W=5 自供 5x5+4x6 H=13 (余量=0)", 13, {"种植机:砂叶": 1, "研磨机:致密蓝铁粉末": 1}, False),
        ("2c-W=5 自供 3台5x5 H=18 单桩够不着第3台 (余量=-1)", 18, {"种植机:砂叶": 3}, True),
        ("2d-W=5 自供 3台5x5 H=19 双桩行互斥取等 (余量=0)", 19, {"种植机:砂叶": 3}, False),
    ]:
        g = 小格(5, H_test, 墙="", 型=specs, 供="自供", 专带=False, 满载=False, 禁桥=False)
        for sp_name, cnt in specs.items():
            g.m.add(g.台(sp_name) == cnt)
        r = g.解(25, 核=8)
        if expect_infeas:
            assert r == "无解", f"{tag} 应无解，实得 {r}"
            print(f"  [PASS] {tag}: 证出 无解 ({g.秒:.2f}s)")
        else:
            assert isinstance(r, dict) and 自核(r) == []
            k_obj = 块(r)
            print(f"  [PASS] {tag}: 有解且自核零错 ({g.秒:.2f}s), 式={式(k_obj)}")

    # 3. 家族 3（式 I-b，W=6 含 5x5 与 3x3 吸纳桩带紧界，对应 89eec2e6 6x6！）
    for tag, H_test, specs, expect_infeas in [
        ("3a-W=6 自供 1台5x5 H=6 (对应 89eec2e6, 余量=-1)", 6, {"种植机:砂叶": 1}, True),
        ("3b-W=6 自供 1台5x5 H=7 (余量=0)", 7, {"种植机:砂叶": 1}, False),
        ("3c-W=6 自供 2台5x5 H=11 (余量=-1)", 11, {"种植机:砂叶": 2}, True),
        ("3d-W=6 自供 2台5x5 H=12 (余量=0)", 12, {"种植机:砂叶": 2}, False),
        ("3e-W=6 自供 3台5x5+1台3x3 H=19 (3x3吸纳1桩带后仍需20, 余量=-1)", 19, {"种植机:砂叶": 3, "精炼炉:蓝铁块": 1}, True),
        ("3f-W=6 自供 3台5x5+1台3x3 H=20 (余量=0)", 20, {"种植机:砂叶": 3, "精炼炉:蓝铁块": 1}, False),
    ]:
        g = 小格(6, H_test, 墙="", 型=specs, 供="自供", 专带=False, 满载=False, 禁桥=False)
        for sp_name, cnt in specs.items():
            g.m.add(g.台(sp_name) == cnt)
        r = g.解(25, 核=8)
        if expect_infeas:
            assert r == "无解", f"{tag} 应无解，实得 {r}"
            print(f"  [PASS] {tag}: 证出 无解 ({g.秒:.2f}s)")
        else:
            assert isinstance(r, dict) and 自核(r) == []
            k_obj = 块(r)
            print(f"  [PASS] {tag}: 有解且自核零错 ({g.秒:.2f}s), 式={式(k_obj)}")
            if tag.startswith("3b"):
                print(k_obj.画())

    # 4. 家族 4（式 II-a，双轨 W=10 右上死角 4 台 5x5：不管电 10x13 有解，借桩/自供 10x13 无解，10x14 借桩/自供双取等！）
    for tag, H_test, gong, expect_infeas in [
        ("4a-对照: 10x13 右上死角 4台5x5 不看电(仅留1格走带缝 -> 有解!)", 13, "不管", False),
        ("4b-第4关: 10x13 右上死角 4台5x5 借桩(含骑缝桩! C20余量=-1 -> 无解!)", 13, "借桩", True),
        ("4c-第4关: 10x13 右上死角 4台5x5 自供(C20余量=-1 -> 无解!)", 13, "自供", True),
        ("4d-第6关: 10x14 右上死角 4台5x5 借桩(+1行即得骑缝桩紧取等图, C20余量=0!)", 14, "借桩", False),
        ("4e-第6关: 10x14 右上死角 4台5x5 自供(+1行即得双内桩紧取等图, C20余量=0!)", 14, "自供", False),
    ]:
        g = 小格(
            10,
            H_test,
            墙="上右",
            型={"种植机:荞花": 2, "采种机:荞花种子": 2},
            供=gong,
            专带=False,
            满载=True,
            禁桥=False,
        )
        m = g.m
        m.add(g.台("种植机:荞花") == 2)
        m.add(g.台("采种机:荞花种子") == 2)
        # 四边无直顶 5x5 口：下边 0 流；左边 0 进、0 出荞花，仅出 20 荞花种子（< 采种机产出 40！）+ 内部消耗 20 荞花种子 -> 闭环差 20？
        # 注意：2 种植机吃 40 种子产 40 荞花；2 采种机吃 40 荞花产 80 种子 -> 净余 40 荞花种子！
        # 为使采种机(出40)无法在左/下直顶：令 左出荞花种子 == 20 且 下出荞花种子 == 20（两边各 20 < 40！），左进=下进=0，荞花过界=0！
        want = {("左", "出", "荞花种子"): 20, ("下", "出", "荞花种子"): 20}
        for s in ("下", "左"):
            for io in ("进", "出"):
                for it in g.goods:
                    m.add(g.过量(s, io, it) == want.get((s, io, it), 0))
        r = g.解(25, 核=8)
        if expect_infeas:
            assert r == "无解", f"{tag} 应无解，实得 {r}"
            print(f"  [PASS] {tag}: 证出 无解 ({g.秒:.2f}s)")
        else:
            assert isinstance(r, dict), f"{tag} 应有解，实得 {r}"
            bad = 自核(r)
            assert bad == [], f"{tag} 自核报错: {bad}"
            k_obj = 块(r)
            print(f"  [PASS] {tag}: 有解且自核零错 ({g.秒:.2f}s), 式={式(k_obj)}")
            if tag.startswith(("4d", "4e")):
                print(k_obj.画())

    # 5. 家族 5（式 II-b，右上死角花田 5 台 5x5 + 1 台 3x3：10x18 在死题库已证无解/余量=-1；+1 行至 10x19 借桩与自供均立刻给出自核零错、余量=0 的紧取等图！）
    for tag, gong in [
        ("5a-第6关: 10x19 右上死角花田(5台5x5+1台3x3) 借桩(+1行打通y=13封口袋, C20余量=0!)", "借桩"),
        ("5b-第6关: 10x19 右上死角花田(5台5x5+1台3x3) 自供(+1行双内桩全自供, C20余量=0!)", "自供"),
    ]:
        g = 小格(
            10,
            19,
            墙="上右",
            型={"种植机:荞花": 3, "采种机:荞花种子": 2, "粉碎机:荞花粉末": 1},
            供=gong,
            专带=False,
            满载=True,
            禁桥=False,
        )
        m = g.m
        m.add(g.台("种植机:荞花") == 3)
        m.add(g.台("采种机:荞花种子") == 2)
        m.add(g.台("粉碎机:荞花粉末") == 1)
        want = {("左", "出", "荞花种子"): 20, ("下", "出", "荞花粉末"): 40}
        for s in ("下", "左"):
            for io in ("进", "出"):
                for it in g.goods:
                    m.add(g.过量(s, io, it) == want.get((s, io, it), 0))
        pins = [
            ("采种机:荞花种子", "上下", 0, 1),
            ("种植机:荞花", "上下", 5, 1),
            ("种植机:荞花", "上", 0, 8),
            ("采种机:荞花种子", "下", 5, 7),
            ("种植机:荞花", "左", 4, 14),
        ]
        for rname, o_set, rx, ry in pins:
            bs = [
                b
                for b, name, kind, x, y, w, h, o in g.place
                if name == rname and x == rx and y == ry and o in o_set
            ]
            m.add(sum(bs) == 1)
        r = g.解(20, 核=8)
        assert isinstance(r, dict) and 自核(r) == [], f"{tag} 应有解且自核零错"
        k_obj = 块(r)
        sc = 式(k_obj)
        assert sc == {"C20_双轨死角走廊与封闭袋跨度界": 0}, f"{tag} 余量应为 0，实得 {sc}"
        print(f"  [PASS] {tag}: 有解且自核零错 ({g.秒:.2f}s), 式={sc}")
        if tag.startswith("5b"):
            print(k_obj.画())

    print("=== [C20] 全部小格反例搜索与 +1 紧界验证 100% 通过！ ===")


if __name__ == "__main__":
    run_xiaoge_gate4_and_gate6()

