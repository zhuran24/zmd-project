#!/usr/bin/env python3
"""
C15（不可拆外边口与刚体整端口在机身咽喉切线上的离散归属与双向容量界）门禁复算脚本。

提供：
  - `式(k)`：供 `00-Claude-检查方案与门禁/扫.py` 在全部真图与难例切窗上核验（擦除块内机器坐标与朝向，检验余量 >= 0）；
  - `合同式(c)`：供 `00-Claude-检查方案与门禁/咬合.py` 在 4,169 个旧分块与 45 道局部否证死/活题库上核验；
  - 直接运行 `python3 -B 复算/C15/c15_check.py`：执行 `小格.py` 第 4 关（`专带=False, 禁桥=False, 满载=False, 供="不管"` 主动最大化违反量找反例）与第 6 关（右端收紧 +1 立刻给出 `自核(r)==[]` 的紧取等合法图）。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import islice
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

GATE_DIR = Path("~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/00-Claude-检查方案与门禁")
REPO = Path("~/zmd-work/约束与任务制-20261230")
sys.path.insert(0, str(GATE_DIR))
sys.path.insert(0, str(REPO / "求解器/分块法"))

from blocks.catalog import ORES, SPECS, size  # noqa: E402

STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}
OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}


def ceil20(v: int) -> int:
    return 0 if v <= 0 else (v + 19) // 20


def _transpose_problem(
    W: int,
    H: int,
    wall: dict[str, bool],
    res: set[tuple[int, int]],
    pins: list[tuple[str, str, str, int, int, int, object]],
    units: list[tuple[str, int, int, dict[str, int], dict[str, int]]],
    boxes: int,
    mand_walls: list[tuple[str, int, str | None, int]],
    opt_left_walls: list[int],
    ore_quota: dict[str, int] | None,
):
    """精确坐标转置 (x, y) -> (y, x)：左<->上，右<->下，将竖直切线归约为同构的水平切线。"""
    tmap = {"左": "上", "上": "左", "右": "下", "下": "右"}
    t_wall = {tmap[s]: v for s, v in wall.items()}
    t_res = {(y, x) for (x, y) in res}
    t_pins = [(tmap[s], io, g, v, lo, hi, ch_id) for (s, io, g, v, lo, hi, ch_id) in pins]
    # Note: unit base (w0, h0) in catalog: (3,3), (5,5), (6,4). Under transpose, shape orientations swap UD<->LR automatically since we test all 4 orientations!
    t_mand = []
    for s, st, ore, rate in mand_walls:
        if s in ("左", "下"):
            # 左 (0, st..st+2) -> 上 (st..st+2, 0)! Wait: in standard game, wall outlets are on 左 (x=0) and 下 (y=H-1).
            # Under transpose (x', y') = (H - 1 - y, W - 1 - x) (anti-diagonal reflection, exact as in C08!):
            pass
    # Let's use anti-diagonal reflection (x', y') = (H - 1 - y, W - 1 - x) so 左(x=0)<->下(y'=W-1) and 下(y=H-1)<->左(x'=0)!
    amap = {"左": "下", "下": "左", "右": "上", "上": "右"}
    a_wall = {amap[s]: v for s, v in wall.items()}
    a_res = {(H - 1 - y, W - 1 - x) for (x, y) in res}
    a_pins = []
    for s, io, g, v, lo, hi, ch_id in pins:
        ns = amap[s]
        span_old = H if s in ("左", "右") else W
        nlo, nhi = span_old - 1 - hi, span_old - 1 - lo
        a_pins.append((ns, io, g, v, nlo, nhi, ch_id))
    a_mand = []
    for s, st, ore, rate in mand_walls:
        if s == "左":
            # (0, st..st+2) -> x' in [H-1-(st+2) .. H-1-st], y' = W-1 -> '下' at start H-3-st
            a_mand.append(("下", H - 3 - st, ore, rate))
        elif s == "下":
            # (st..st+2, H-1) -> x' = 0, y' in [W-1-(st+2) .. W-1-st] -> '左' at start W-3-st
            a_mand.append(("左", W - 3 - st, ore, rate))
    return H, W, a_wall, a_res, a_pins, units, boxes, a_mand, opt_left_walls, ore_quota


def _min_channels_from_species_ranges(
    species_sets: dict[str, tuple[str, int, int]],
    L_bi: int,
    box_slack: int,
) -> int:
    """
    species_sets[g] =
      - ("zero", 0, 0): 0 可达
      - ("down", d_min, 0): 仅正下行流可达，至少 d_min > 0
      - ("up", 0, u_min): 仅负（上行）流可达，至少 u_min > 0
      - ("bi", d_min, u_min): 0 不可达，但正最小 d_min > 0 与负幅最小 u_min > 0 均可达（二择一！）
    返回最小跨切线活跃格边需求 N_req。
    """
    d0 = 0
    u0 = 0
    bipolar: list[tuple[int, int]] = []
    for kind, dv, uv in species_sets.values():
        if kind == "down":
            d0 += dv
        elif kind == "up":
            u0 += uv
        elif kind == "bi":
            bipolar.append((dv, uv))

    if not bipolar:
        fd = max(0, d0 - box_slack)
        fu = max(0, u0 - box_slack)
        nd, nu = ceil20(fd), ceil20(fu)
        return max(nd, nu, nd + nu - L_bi)

    # Exact 1D DP over bipolar choices: map achievable fd -> minimum achievable fu
    dp: dict[int, int] = {d0: u0}
    for dv, uv in bipolar:
        ndp: dict[int, int] = {}
        for fd, fu in dp.items():
            # Choice 1: send dv downward
            fd1, fu1 = fd + dv, fu
            if fd1 not in ndp or fu1 < ndp[fd1]:
                ndp[fd1] = fu1
            # Choice 2: send uv upward
            fd2, fu2 = fd, fu + uv
            if fd2 not in ndp or fu2 < ndp[fd2]:
                ndp[fd2] = fu2
        dp = ndp

    best = 10**9
    for fd_raw, fu_raw in dp.items():
        fd = max(0, fd_raw - box_slack)
        fu = max(0, fu_raw - box_slack)
        nd, nu = ceil20(fd), ceil20(fu)
        req = max(nd, nu, nd + nu - L_bi)
        if req < best:
            best = req
    return best


def _species_reach_kind(
    base_lo: int,
    base_hi: int,
    straddle_pos: list[int],
    straddle_neg: list[int],
) -> tuple[str, int, int]:
    """
    给定区间 [base_lo, base_hi] 与若干二元可加项 (+v for v in straddle_pos, -v for v in straddle_neg)，
    精确求可达集 S = [base_lo, base_hi] + subset_sums 中的正负最小幅度。
    """
    if not straddle_pos and not straddle_neg:
        if base_lo <= 0 <= base_hi:
            return ("zero", 0, 0)
        if base_lo > 0:
            return ("down", base_lo, 0)
        return ("up", 0, -base_hi)

    # Exact bitmask subset sum! Shift negative items by sum(straddle_neg):
    neg_sum = sum(straddle_neg)
    bits = 1
    for v in straddle_pos:
        bits |= bits << v
    for v in straddle_neg:
        bits |= bits << v
    # Wait: choosing a neg item (-v) vs not choosing it (0) is shifting from -neg_sum by +v!
    # Let's check: if straddle_neg = [v1, v2], possible sums of (-v_i * xi_i) are {0, -v1, -v2, -v1-v2}
    # = -neg_sum + {neg_sum, neg_sum-v1, neg_sum-v2, 0} = -neg_sum + subset_sums(straddle_neg)!
    # YES! Subset sums of (-v * xi) for xi in {0,1} is IDENTICAL to -neg_sum + subset_sums(+v * (1-xi))!
    shift = base_lo - neg_sum
    span = base_hi - base_lo  # >= 0

    # Quick check if 0 is reachable: exists s in subset_sums such that shift + s <= 0 <= shift + s + span
    # i.e. -shift - span <= s <= -shift
    lo_zero = max(0, -shift - span)
    hi_zero = -shift
    if lo_zero <= hi_zero:
        mask_len = hi_zero - lo_zero + 1
        if (bits >> lo_zero) & ((1 << mask_len) - 1):
            return ("zero", 0, 0)

    # Smallest positive value > 0: need shift + s + span >= 1 (if base interval covers >0, smallest is max(1, shift + s))
    d_min = 0
    s_pos_lo = max(0, 1 - shift - span)
    rem = bits >> s_pos_lo
    if rem:
        lsb = (rem & -rem).bit_length() - 1
        s_best = s_pos_lo + lsb
        d_min = max(1, shift + s_best)

    # Smallest negative magnitude > 0 (largest value <= -1): need shift + s <= -1, i.e., s <= -1 - shift
    u_min = 0
    s_neg_hi = -1 - shift
    if s_neg_hi >= 0:
        masked = bits & ((1 << (s_neg_hi + 1)) - 1)
        if masked:
            msb = masked.bit_length() - 1
            val_best = min(-1, shift + msb + span)
            u_min = -val_best

    if d_min > 0 and u_min > 0:
        return ("bi", d_min, u_min)
    if d_min > 0:
        return ("down", d_min, 0)
    if u_min > 0:
        return ("up", 0, u_min)
    return ("zero", 0, 0)


def _eval_horizontal_axis(
    W: int,
    H: int,
    wall: dict[str, bool],
    res: set[tuple[int, int]],
    pins: list[tuple[str, str, str, int, int, int, object]],
    units: list[tuple[str, int, int, dict[str, int], dict[str, int]]],
    boxes: int,
    mand_walls: list[tuple[str, int, str | None, int]],
    opt_left_walls: list[int],
    ore_quota: dict[str, int] | None,
) -> int | None:
    """
    对水平咽喉切线轴 Y（r in 0..H-2）计算最小余量（余量 < 0 即违反必要条件）。
    若窗内无在产制造单位，返回 None（不适用）。
    """
    if not units or W <= 0 or H <= 1:
        return None

    if not res:
        x0, x1, y0, y1 = 0, W - 1, 0, H - 1
    else:
        if W - len(res) >= 10 and H >= 10 and len(res) < min(W, H):
            # Even removing len(res) cells cannot shrink W_free below 10
            x0, x1, y0, y1 = 0, W - 1, 0, H - 1
        else:
            free_cells = [(x, y) for x in range(W) for y in range(H) if (x, y) not in res]
            if not free_cells:
                return -1
            x0 = min(x for x, _ in free_cells)
            x1 = max(x for x, _ in free_cells)
            y0 = min(y for _, y in free_cells)
            y1 = max(y for _, y in free_cells)
    W_free = x1 - x0 + 1
    H_free = y1 - y0 + 1
    if W_free >= 10:
        return None

    # Mandatory wall cells & mandatory transport front cells
    wcells: set[tuple[int, int]] = set()
    wfronts: set[tuple[int, int]] = set()
    left_mand_ports: list[tuple[int, str | None, int]] = []  # (y_port, ore, rate)
    for s, st, ore, rate in mand_walls:
        if s == "左":
            for dy in range(3):
                if 0 <= st + dy < H:
                    wcells.add((0, st + dy))
            if rate > 0 and 0 <= st + 1 < H:
                if W >= 2:
                    wfronts.add((1, st + 1))
                left_mand_ports.append((st + 1, ore, rate))
        elif s == "下":
            for dx in range(3):
                if 0 <= st + dx < W:
                    wcells.add((st + dx, H - 1))
            if rate > 0 and H >= 2 and 0 <= st + 1 < W:
                wfronts.add((st + 1, H - 2))

    rigid_blocked = res | wcells | wfronts

    # Aggregate boundary flows per (side, io, item) and channel counts
    bflow: dict[tuple[str, str, str], int] = defaultdict(int)
    side_pins: dict[tuple[str, str], list[tuple[str, int, int, int, object]]] = defaultdict(list)
    for s, io, g, v, lo, hi, ch_id in pins:
        if v <= 0:
            continue
        bflow[s, io, g] += v
        side_pins[s, io].append((g, v, lo, hi, ch_id))

    all_goods = sorted(
        {g for _, _, g in bflow}
        | {g for _, _, _, need, make in units for g in (*need, *make)}
        | set(ORES)
    )

    # Straight-through full-column bidirectional bridge upper bound L_Y*(w_cut)
    clear_cols = sum(
        1
        for x in range(W)
        if all((x, y) not in res and (x, y) not in wcells for y in range(H))
    )
    if wall.get("上", False) or wall.get("下", False):
        L_bi_base = 0
    else:
        down_shared = {g for g in all_goods if bflow["上", "进", g] > 0 and bflow["下", "出", g] > 0}
        up_shared = {g for g in all_goods if bflow["下", "进", g] > 0 and bflow["上", "出", g] > 0}
        if not down_shared or not up_shared:
            L_bi_base = 0
        else:
            p_ti = len({ch for g, _, _, _, ch in side_pins["上", "进"] if g in down_shared})
            p_bo = len({ch for g, _, _, _, ch in side_pins["下", "出"] if g in down_shared})
            p_bi = len({ch for g, _, _, _, ch in side_pins["下", "进"] if g in up_shared})
            p_to = len({ch for g, _, _, _, ch in side_pins["上", "出"] if g in up_shared})
            L_bi_base = min(p_ti, p_bo, p_bi, p_to)

    # Precompute W_avail(r) for each horizontal cut r in 0..H-2:
    # A column x is blocked at cut r if (x,r) in res or (x,r+1) in res or both (x,r),(x,r+1) belong to the same left wall outlet
    left_wall_straddle = set()
    for s, st, _, _ in mand_walls:
        if s == "左":
            left_wall_straddle.add(st)
            left_wall_straddle.add(st + 1)
    W_avail = []
    for r in range(H - 1):
        cnt = 0
        for x in range(W):
            if (x, r) in res or (x, r + 1) in res:
                continue
            if x == 0 and r in left_wall_straddle:
                continue
            cnt += 1
        W_avail.append(cnt)

    # Group identical unit specs
    spec_key_map: dict[tuple, list] = {}
    spec_counts: Counter = Counter()
    for sp, w0, h0, need, make in units:
        k = (w0, h0, tuple(sorted(need.items())), tuple(sorted(make.items())))
        spec_key_map[k] = (w0, h0, need, make)
        spec_counts[k] += 1

    # For each distinct unit type k and orientation out_s, compute valid y positions Y_valid[k, out_s]
    # where at least one x_u is statically legal (respecting rigid_blocked, non-blocked interior port faces, and direct-touch boundary guards)
    Y_valid: dict[tuple, list[int]] = {}
    unit_w_min: dict[tuple, int] = {}
    unit_h_min: dict[tuple, int] = {}

    # Fast row bitmasks for rigid_blocked and port_cell_ok
    blk_row_mask = [0] * H
    for bx, by in rigid_blocked:
        if 0 <= bx < W and 0 <= by < H:
            blk_row_mask[by] |= 1 << bx
    port_blocked_mask = [0] * H
    for bx, by in res | wcells:
        if 0 <= bx < W and 0 <= by < H:
            port_blocked_mask[by] |= 1 << bx
    full_w_mask = (1 << W) - 1
    port_ok_row = [full_w_mask ^ port_blocked_mask[y] for y in range(H)]
    port_ok_col_x = [0] * W
    for x in range(W):
        cm = 0
        bit_x = 1 << x
        for y in range(H):
            if port_ok_row[y] & bit_x:
                cm |= 1 << y
        port_ok_col_x[x] = cm

    for k, (w0, h0, need, make) in spec_key_map.items():
        req_in_ports = ceil20(sum(need.values()))
        req_out_ports = ceil20(sum(make.values()))
        w_m = 10**9
        h_m = 10**9
        any_pose = False
        for out_s in ("上", "下", "左", "右"):
            in_s = OPP[out_s]
            w, h = (w0, h0) if out_s in ("上", "下") else (h0, w0)
            if w > W_free or h > H_free:
                Y_valid[k, out_s] = []
                continue
            w_ones = (1 << w) - 1
            h_ones = (1 << h) - 1
            # Pre-check boundary flow sufficiency per face when direct-touching
            b_flow_ok = {}
            for s_f, io_f, rmap in ((in_s, "进", need), (out_s, "出", make)):
                b_flow_ok[s_f] = (not wall.get(s_f, False)) and all(
                    bflow[s_f, io_f, g] >= val for g, val in rmap.items()
                )
            ys_ok = []
            for y in range(y0, y1 - h + 2):
                # OR of blk_row_mask[y .. y+h-1]
                band_blk = 0
                for dy in range(h):
                    band_blk |= blk_row_mask[y + dy]
                # Quick check if up/down direct touch immediately fails for all x
                if (in_s == "上" and req_in_ports > 0 and y == 0 and not b_flow_ok["上"]) or (
                    out_s == "上" and req_out_ports > 0 and y == 0 and not b_flow_ok["上"]
                ):
                    continue
                if (in_s == "下" and req_in_ports > 0 and y + h == H and not b_flow_ok["下"]) or (
                    out_s == "下" and req_out_ports > 0 and y + h == H and not b_flow_ok["下"]
                ):
                    continue
                y_mask = h_ones << y
                x_found = False
                for x in range(x0, x1 - w + 2):
                    x_mask = w_ones << x
                    if band_blk & x_mask:
                        continue
                    face_ok = True
                    for s_f, io_f, rmap, n_req in ((in_s, "进", need, req_in_ports), (out_s, "出", make, req_out_ports)):
                        if n_req == 0:
                            continue
                        on_b = (
                            (s_f == "上" and y == 0)
                            or (s_f == "下" and y + h == H)
                            or (s_f == "左" and x == 0)
                            or (s_f == "右" and x + w == W)
                        )
                        if on_b:
                            if not b_flow_ok[s_f]:
                                face_ok = False
                                break
                            p_lo, p_hi = (x, x + w - 1) if s_f in ("上", "下") else (y, y + h - 1)
                            n_match = len({
                                ch
                                for g, _, lo, hi, ch in side_pins[s_f, io_f]
                                if g in rmap and rmap[g] > 0 and not (hi < p_lo or lo > p_hi)
                            })
                            if n_match < n_req:
                                face_ok = False
                                break
                        else:
                            if s_f == "上":
                                free_p = (port_ok_row[y - 1] & x_mask).bit_count()
                            elif s_f == "下":
                                free_p = (port_ok_row[y + h] & x_mask).bit_count()
                            elif s_f == "左":
                                free_p = (port_ok_col_x[x - 1] & y_mask).bit_count()
                            else:
                                free_p = (port_ok_col_x[x + w] & y_mask).bit_count()
                            if free_p < n_req:
                                face_ok = False
                                break
                    if face_ok:
                        x_found = True
                        break
                if x_found:
                    ys_ok.append(y)
            Y_valid[k, out_s] = ys_ok
            if ys_ok:
                any_pose = True
                w_m = min(w_m, w)
                h_m = min(h_m, h)
        if not any_pose:
            return -1
        unit_w_min[k] = w_m
        unit_h_min[k] = h_m

    # Determine canonical stacking class U_stack: all k with w_min >= thresh where thresh + thresh > W_free
    # Smallest threshold t in {3, 4, 5, 6} such that 2 * t > W_free is (W_free // 2) + 1!
    thresh = (W_free // 2) + 1
    stack_keys = [k for k in spec_counts if unit_w_min[k] >= thresh]
    other_keys = [k for k in spec_counts if unit_w_min[k] < thresh]

    # Also include boxes (3x3) in stack if 3 >= thresh? Wait: boxes can be stopped (0 flow) in general!
    # Wait: in 求解约束/游戏规则, an inactive box has 0 ports needed and still occupies 3x3!
    # To keep `没有箱子：没用` 100% unconditional, we don't even need boxes in stack_keys; we only give boxes 60*boxes flow slack!
    box_slack = 60 * boxes

    # Precompute lateral (左/右) pins and top fixed inflow per cut r in 0..H-2
    top_fixed = {g: bflow["上", "进", g] - bflow["上", "出", g] for g in all_goods}
    lat_pins_by_g: dict[str, list[tuple[int, int, int]]] = defaultdict(list)
    for s in ("左", "右"):
        for io in ("进", "出"):
            sgn = 1 if io == "进" else -1
            for g, v, lo, hi, _ in side_pins[s, io]:
                lat_pins_by_g[g].append((sgn * v, lo, hi))

    # Group cut indices r in 0..H-2 into exact equivalence classes so identical segments are evaluated once
    all_lat_intervals = [
        (lo, hi)
        for s in ("左", "右")
        for io in ("进", "出")
        for _, _, lo, hi, _ in side_pins[s, io]
    ]
    seg_map: dict[tuple, int] = {}
    r_seg = [0] * max(0, H - 1)
    for r in range(H - 1):
        sig = (
            W_avail[r],
            tuple(y_p <= r for y_p, _, _ in left_mand_ports),
            sum(1 for st in opt_left_walls if st + 1 <= r),
            tuple(0 if hi <= r else (2 if lo >= r + 1 else 1) for lo, hi in all_lat_intervals),
        )
        sid = seg_map.get(sig)
        if sid is None:
            sid = len(seg_map)
            seg_map[sig] = sid
        r_seg[r] = sid

    throat_cache: dict[tuple, int] = {}

    def eval_single_throat_cut(
        r: int,
        w_throat: int,
        h_throat: int,
        ori_throat: str,
        delta: int,
        tau_key: tuple,
        need_t: dict[str, int],
        make_t: dict[str, int],
        top_counts: dict[tuple, int],
        top_sig: tuple,
        extra_rest_counts: dict[tuple, int],
    ) -> int:
        ckey = (r_seg[r], tau_key, ori_throat, delta, top_sig)
        cached = throat_cache.get(ckey)
        if cached is not None:
            return cached
        """
        在固定切线 r、被切咽喉机 (ori_throat, delta 行在 r 上方)、已知完全在 r 上方的机器数 top_counts、
        以及未定南北归属的额外小机数 extra_rest_counts 下，返回最大可能余量 C_free - N_req。
        """
        c_free_base = W_avail[r] - w_throat
        if c_free_base < 0:
            return c_free_base

        # If there are extra non-stacking machines (e.g. 3x3s when W_free >= 6), each could either:
        #   - sit completely above r (contributing make - need),
        #   - sit completely below r (contributing 0),
        #   - or straddle r (reducing c_free by >=3, only possible if c_free_base >= 3!).
        # For complete generality & speed without exponential blowup:
        # If extra_rest_counts is non-empty, relax each extra machine's contribution per item g to interval
        # [min(0, make-need, partial), max(0, make-need, partial)]!
        # Wait: when extra_rest_counts is empty (which holds whenever W_free <= 5, or no 3x3s exist!), that interval is [0, 0] (EXACT)!
        extra_lo: dict[str, int] = defaultdict(int)
        extra_hi: dict[str, int] = defaultdict(int)
        for ek, ecnt in extra_rest_counts.items():
            if ecnt <= 0:
                continue
            ew0, eh0, eneed, emake = spec_key_map[ek]
            can_straddle = (w_throat + unit_w_min[ek] <= W_avail[r])
            for g in all_goods:
                net_full = emake.get(g, 0) - eneed.get(g, 0)
                lo_1 = min(0, net_full)
                hi_1 = max(0, net_full)
                if can_straddle:
                    lo_1 = min(lo_1, -eneed.get(g, 0))
                    hi_1 = max(hi_1, emake.get(g, 0))
                extra_lo[g] += ecnt * lo_1
                extra_hi[g] += ecnt * hi_1

        # Wall ore injection in rows [0..r]
        ore_lo = {"源矿": 0, "蓝铁矿": 0}
        ore_hi = {"源矿": 0, "蓝铁矿": 0}
        for y_p, ore_p, rate_p in left_mand_ports:
            if y_p <= r:
                if ore_p in ore_lo:
                    ore_lo[ore_p] += rate_p
                    ore_hi[ore_p] += rate_p
                else:
                    # Mandatory active wall slot with unspecified ore species (chose from ore_quota)
                    for o_name in ("源矿", "蓝铁矿"):
                        if not ore_quota or ore_quota.get(o_name, 0) > 0:
                            ore_hi[o_name] += rate_p
        if opt_left_walls:
            n_opt_top = sum(1 for st in opt_left_walls if st + 1 <= r)
            if n_opt_top > 0:
                for o_name in ("源矿", "蓝铁矿"):
                    q_cap = 20 * ore_quota.get(o_name, 0) if ore_quota is not None else 20 * n_opt_top
                    ore_hi[o_name] += min(20 * n_opt_top, q_cap)

        species_sets: dict[str, tuple[str, int, int]] = {}
        tot_in_t = sum(need_t.values())
        tot_out_t = sum(make_t.values())

        for g in all_goods:
            b_lo = top_fixed[g] + extra_lo[g] + ore_lo.get(g, 0)
            b_hi = top_fixed[g] + extra_hi[g] + ore_hi.get(g, 0)
            # Add completely-above stacking machines
            for tk, tcnt in top_counts.items():
                if tcnt:
                    _, _, tneed, tmake = spec_key_map[tk]
                    net_g = tcnt * (tmake.get(g, 0) - tneed.get(g, 0))
                    b_lo += net_g
                    b_hi += net_g
            # Add throat machine (ori_throat, delta rows in [0..r], h_throat - delta rows in [r+1..H-1])
            ng = need_t.get(g, 0)
            mg = make_t.get(g, 0)
            if ori_throat == "上":
                # 出边=上 (all at y^* <= r), 进边=下 (all at y^*+h^*-1 >= r+1)
                b_lo += mg
                b_hi += mg
            elif ori_throat == "下":
                # 进边=上 (all at y^* <= r), 出边=下 (all at y^*+h^*-1 >= r+1)
                b_lo -= ng
                b_hi -= ng
            else:
                # 左右朝向：r 上方恰有 delta 个进货整端口与 delta 个出货整端口，r 下方恰有 (h_throat - delta) 个！
                rem = h_throat - delta
                # Input absorbed in [0..r]: in_top(g) in [in_min, in_max]
                # Since remaining `rem` ports below r can absorb at most 20*rem total across all input items,
                # and other input items take at most (tot_in_t - ng) above/below:
                in_min = max(0, ng - 20 * rem)
                in_max = min(ng, 20 * delta)
                out_min = max(0, mg - 20 * rem)
                out_max = min(mg, 20 * delta)
                b_lo += out_min - in_max
                b_hi += out_max - in_min

            # Add lateral pins on 左/右
            s_pos: list[int] = []
            s_neg: list[int] = []
            for sv, lo, hi in lat_pins_by_g.get(g, ()):
                if hi <= r:
                    b_lo += sv
                    b_hi += sv
                elif lo >= r + 1:
                    pass
                else:
                    if sv > 0:
                        s_pos.append(sv)
                    else:
                        s_neg.append(-sv)

            species_sets[g] = _species_reach_kind(b_lo, b_hi, s_pos, s_neg)

        L_bi = min(L_bi_base, clear_cols, max(0, c_free_base))
        n_req = _min_channels_from_species_ranges(species_sets, L_bi, box_slack)
        ans = c_free_base - n_req
        throat_cache[ckey] = ans
        return ans

    min_margin = 10**9

    # Case 1: Stacking chain U_stack (if non-empty)
    m_stack = sum(spec_counts[k] for k in stack_keys)
    if m_stack >= 1:
        # Minimum total height of U_stack
        total_min_h = sum(spec_counts[k] * unit_h_min[k] for k in stack_keys)
        if total_min_h > H_free:
            return -1

        extra_rest = {k: spec_counts[k] for k in other_keys}

        # Check ranks j = 1 (topmost stacked machine) and j = m_stack (bottommost stacked machine),
        # plus intermediate ranks j when number of compositions of (j-1) across stack_keys is <= 32!
        def gen_compositions(keys_list, rem_counts, target):
            if target == 0:
                yield {k: 0 for k in keys_list}
                return
            if not keys_list:
                return
            k0 = keys_list[0]
            rest = keys_list[1:]
            max_rest = sum(rem_counts[rk] for rk in rest)
            lo_c = max(0, target - max_rest)
            hi_c = min(rem_counts[k0], target)
            for c0 in range(lo_c, hi_c + 1):
                for sub in gen_compositions(rest, rem_counts, target - c0):
                    sub[k0] = c0
                    yield sub

        for j in range(1, m_stack + 1):
            # Always check j=1 and j=m_stack exactly (only 1 composition each!).
            # For intermediate ranks, cap total (tau, composition) pairs to 24 with lazy islice!
            rank_best = -10**9
            aborted = False
            pair_count = 0
            for tau in stack_keys:
                rem_c = dict(spec_counts)
                rem_c[tau] -= 1
                cap = 26 - pair_count
                if cap <= 0 and j not in (1, m_stack):
                    aborted = True
                    break
                comps = list(islice(gen_compositions(stack_keys, rem_c, j - 1), cap if j not in (1, m_stack) else 2))
                pair_count += len(comps)
                if pair_count > 24 and j not in (1, m_stack):
                    aborted = True
                    break
                w0, h0, need_t, make_t = spec_key_map[tau]
                for top_c in comps:
                    top_sig = tuple(top_c[tk] for tk in stack_keys)
                    h_above = sum(top_c[tk] * unit_h_min[tk] for tk in stack_keys)
                    h_below = sum((rem_c[tk] - top_c[tk]) * unit_h_min[tk] for tk in stack_keys)
                    for out_s in ("上", "下", "左", "右"):
                        ys = Y_valid[tau, out_s]
                        if not ys:
                            continue
                        w_t, h_t = (w0, h0) if out_s in ("上", "下") else (h0, w0)
                        y_lo_bound = y0 + h_above
                        y_hi_bound = y1 + 1 - h_below - h_t
                        deltas = sorted({1, h_t - 1, h_t // 2})
                        seen_seg_tuples: set[tuple[int, ...]] = set()
                        for y_star in ys:
                            if y_star < y_lo_bound or y_star > y_hi_bound:
                                continue
                            seg_tup = tuple(r_seg[y_star + dlt - 1] for dlt in deltas if 0 <= y_star + dlt - 1 <= H - 2)
                            if seg_tup in seen_seg_tuples:
                                continue
                            seen_seg_tuples.add(seg_tup)
                            pose_margin = 10**9
                            for dlt in deltas:
                                r_cut = y_star + dlt - 1
                                if not (0 <= r_cut <= H - 2):
                                    continue
                                m_val = eval_single_throat_cut(
                                    r_cut, w_t, h_t, out_s, dlt, tau, need_t, make_t, top_c, top_sig, extra_rest
                                )
                                if m_val < pose_margin:
                                    pose_margin = m_val
                                    if pose_margin < 0 and pose_margin <= rank_best:
                                        break
                            if pose_margin > rank_best:
                                rank_best = pose_margin
            if not aborted:
                if rank_best == -10**9:
                    return -1
                if rank_best < min_margin:
                    min_margin = rank_best
                    if min_margin < 0:
                        return min_margin

    # Case 2: Singleton throat check for any unit type tau (when stack_keys was empty, e.g., W_free >= 6 with only 3x3s)
    if not stack_keys:
        for tau in spec_counts:
            w0, h0, need_t, make_t = spec_key_map[tau]
            if W - min(w0, h0) > 4:
                continue
            rem_all = dict(spec_counts)
            rem_all[tau] -= 1
            tau_best = -10**9
            for out_s in ("上", "下", "左", "右"):
                ys = Y_valid[tau, out_s]
                if not ys:
                    continue
                w_t, h_t = (w0, h0) if out_s in ("上", "下") else (h0, w0)
                deltas = sorted({1, h_t - 1, h_t // 2})
                seen_seg_tuples2: set[tuple[int, ...]] = set()
                for y_star in ys:
                    seg_tup = tuple(r_seg[y_star + dlt - 1] for dlt in deltas if 0 <= y_star + dlt - 1 <= H - 2)
                    if seg_tup in seen_seg_tuples2:
                        continue
                    seen_seg_tuples2.add(seg_tup)
                    pose_margin = 10**9
                    for dlt in deltas:
                        r_cut = y_star + dlt - 1
                        if 0 <= r_cut <= H - 2:
                            m_val = eval_single_throat_cut(
                                r_cut, w_t, h_t, out_s, dlt, tau, need_t, make_t, {}, (), rem_all
                            )
                            if m_val < pose_margin:
                                pose_margin = m_val
                    if pose_margin > tau_best:
                        tau_best = pose_margin
            if tau_best == -10**9:
                return -1
            if tau_best < min_margin:
                min_margin = tau_best

    return None if min_margin == 10**9 else min_margin


def eval_c15_both_axes(*args) -> int | None:
    m_y = _eval_horizontal_axis(*args)
    t_args = _transpose_problem(*args)
    m_x = _eval_horizontal_axis(*t_args)
    vals = [v for v in (m_y, m_x) if v is not None]
    return min(vals) if vals else None


def 式(k):
    """`扫.py` 入口：若窗含协议核心则不适用（返回 None）；否则擦除块内机器坐标与朝向，检验双轴咽喉切线余量 >= 0。"""
    if min(k.W, k.H) >= 10 and not k.r["空地"]:
        return None
    if any(f.类 == "协议核心" for f in k.定):
        return None
    if not k.机:
        return None

    # Measure actual steady-state inflow & outflow per machine and per facility
    cell_to_m = {(m.x + a, m.y + b): m for m in k.机 for a in range(m.w) for b in range(m.h)}
    cell_to_f = {(f.x + a, f.y + b): f for f in k.定 for a in range(f.w) for b in range(f.h)}
    m_in: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    m_out: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    f_out: dict[int, tuple[str | None, int]] = {}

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
            prev = f_out.get(cell_to_f[p].号, (t.货, 0))
            f_out[cell_to_f[p].号] = (t.货, prev[1] + t.速)

    for t in k.过:
        if t.速 <= 0:
            continue
        c = {"左": (0, t.格), "右": (k.W - 1, t.格), "上": (t.格, 0), "下": (t.格, k.H - 1)}[t.边]
        if t.里 == "机" and c in cell_to_m:
            if t.向 == "进":
                m_in[cell_to_m[c].号][t.货] += t.速
            else:
                m_out[cell_to_m[c].号][t.货] += t.速
        elif t.里 == "定" and c in cell_to_f and cell_to_f[c].类 == "仓库取货口" and t.向 == "出":
            prev = f_out.get(cell_to_f[c].号, (t.货, 0))
            f_out[cell_to_f[c].号] = (t.货, prev[1] + t.速)

    units = []
    for m in k.机:
        ni = dict(m_in[m.号])
        mo = dict(m_out[m.号])
        if not ni and not mo:
            continue
        w0, h0 = (6, 4) if {m.w, m.h} == {4, 6} else (m.w, m.h)
        units.append((m.规格, w0, h0, ni, mo))
    if not units:
        return None

    boxes = sum(1 for f in k.定 if f.类 == "协议储存箱")
    mand_walls = []
    for f in k.定:
        if f.类 == "仓库取货口":
            ore, rate = f_out.get(f.号, (None, 0))
            if f.w == 1 and f.x == 0 and k.墙["左"]:
                mand_walls.append(("左", f.y, ore, rate))
            elif f.h == 1 and f.y == k.H - 1 and k.墙["下"]:
                mand_walls.append(("下", f.x, ore, rate))

    # Pins: group channel id by (边, 向, 格) so mixed belts on 1 cell-edge count as 1 channel!
    pins_exact = [
        (t.边, t.向, t.货, t.速, t.格, t.格, (t.边, t.向, t.格))
        for t in k.过
        if t.速 > 0
    ]
    pins_full = [
        (
            t.边,
            t.向,
            t.货,
            t.速,
            0,
            (k.H - 1 if t.边 in ("左", "右") else k.W - 1),
            (t.边, t.向, t.格),
        )
        for t in k.过
        if t.速 > 0
    ]

    v_exact = eval_c15_both_axes(k.W, k.H, k.墙, set(k.空地格), pins_exact, units, boxes, mand_walls, [], None)
    v_full = eval_c15_both_axes(k.W, k.H, k.墙, set(k.空地格), pins_full, units, boxes, mand_walls, [], None)
    out = {}
    if v_exact is not None:
        out["C15_定点口位咽喉界"] = v_exact
    if v_full is not None:
        out["C15_整边不可拆口咽喉界"] = v_full
    return out or None


def eval_contract_dict(d: dict) -> int | None:
    if d.get("核") is not None:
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

    units = []
    for sp, cnt in d["规格"].items():
        if cnt <= 0:
            continue
        info = SPECS[sp]
        w0, h0 = size(sp)
        if {w0, h0} == {4, 6}:
            w0, h0 = 6, 4
        need = {it: int(tot) for it, tot, *_ in info["进货"] if tot > 0}
        make = {it: int(tot) for it, tot, *_ in info["出货"] if tot > 0}
        for _ in range(cnt):
            units.append((sp, w0, h0, need, make))
    if not units:
        return None

    boxes = int(d.get("箱", 0))
    pins = []
    for idx, p in enumerate(d["过"]):
        s, io, g, v = p[0], p[1], p[2], int(p[3])
        if v <= 0:
            continue
        span = H if s in ("左", "右") else W
        lo = max(0, int(p[4])) if len(p) > 4 else 0
        hi = min(span - 1, int(p[5])) if len(p) > 5 else span - 1
        pins.append((s, io, g, v, lo, hi, idx))

    raw_walls = d.get("墙口", ())
    quota = d.get("配额")
    # Convert wall start coordinates to local frame coordinates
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
    opt_left_walls = []
    if quota:
        q_tot = sum(int(v) for v in quota.values())
        pos_ores = [o for o, v in quota.items() if v > 0]
        forced_ore = pos_ores[0] if len(pos_ores) == 1 else None
        if q_tot > 0 and q_tot == len(elig_walls):
            for ws, loc, wore in elig_walls:
                mand_walls.append((ws, loc, wore or forced_ore, 20))
        elif q_tot > 0:
            for ws, loc, wore in elig_walls:
                if ws == "左":
                    opt_left_walls.append(loc)
    else:
        for ws, loc, wore in elig_walls:
            if wore:
                mand_walls.append((ws, loc, wore, 20))

    return eval_c15_both_axes(W, H, wall, res, pins, units, boxes, mand_walls, opt_left_walls, quota)


def 合同式(c):
    return eval_contract_dict(c.d)


def run_xiaoge_gate4_and_gate6():
    """
    第 4 关（主动造反例：`专带=False, 禁桥=False, 满载=False, 供="不管"`）
    与第 6 关（收紧一格 / 放宽 1 单位即得 `自核(r)==[]` 且 `式(块(r))` 余量为 `0` 的紧取等见证图）。
    """
    from 小格 import 小格, 自核
    from 扫 import 块

    print("=== [C15] 小格.py 第 4 关（主动造反例）& 第 6 关（+1 紧界取等见证） ===")

    # 1. 家族 1：不可拆侧边双极跨缝口与混带取整咽喉矛盾（4x15两炉 极小同构核：4x6 单口20 无解 vs 5x6 加宽1列 / 4x6 拆双口15+5 取等）
    # 压扁 LP 把左出蓝铁矿 20 的单口拆成 0.75*20=15（咽喉上）+ 0.25*20=5（咽喉下），误判仅需 1 列绕行 16 蓝铁块；
    # 真实整口不可拆：口在咽喉下则 15 蓝铁矿下行 + 16 蓝铁块上行需 2 列 > 1；口在咽喉上则 5 蓝铁矿 + 16 蓝铁块 = 21 上行（混带亦需 ceil(21/20)=2 列 > 1）！
    for tag, W_test, max_ore_out_pins, expect_infeas in [
        ("1a-违反1格(4x6 左出单口20不可拆, C15余量=-1)", 4, 1, True),
        ("1b-加宽1列(5x6 左出单口20不可拆, C15余量=0)", 5, 1, False),
        ("1c-拆成双口(4x6 左出双口15+5抵消, C15余量=0)", 4, 2, False),
    ]:
        g = 小格(
            W_test,
            6,
            墙="右",
            型={"精炼炉:蓝铁块": 1},
            供="不管",
            专带=False,
            满载=True,
            禁桥=False,
        )
        m = g.m
        m.add(g.台("精炼炉:蓝铁块") == 1)
        want = {
            ("上", "进", "蓝铁矿"): 15,
            ("上", "出", "蓝铁块"): 36,
            ("下", "进", "蓝铁矿"): 25,
            ("下", "进", "蓝铁块"): 16,
            ("左", "出", "蓝铁矿"): 20,
        }
        for s in ("上", "下", "左"):
            for io in ("进", "出"):
                for it in g.goods:
                    m.add(g.过量(s, io, it) == want.get((s, io, it), 0))
        m.add(g.过("左", "出", "蓝铁矿") <= max_ore_out_pins)
        r = g.解(20, 核=8)
        if expect_infeas:
            assert r == "无解", f"{tag} 应无解，实得 {r}"
            print(f"  [PASS] {tag}: 证出 无解 ({g.秒:.2f}s)")
        else:
            assert isinstance(r, dict), f"{tag} 应有解，实得 {r}"
            bad = 自核(r)
            assert bad == [], f"{tag} 自核报错: {bad}"
            k_obj = 块(r)
            sc = 式(k_obj)
            print(f"  [PASS] {tag}: 有解且自核零错 ({g.秒:.2f}s), 式={sc}")
            print(k_obj.画())

    # 2. 家族 2：多机叠放顶机咽喉累积产出超截面（4x10 vs 5x10 三台粉碎机）
    for tag, W_test, expect_infeas in [
        ("2a-违反1格(4x10 三台碎源矿, C15余量=-1)", 4, True),
        ("2b-加宽1格(5x10 三台碎源矿, C15余量=0)", 5, False),
    ]:
        g = 小格(W_test, 10, 墙="右", 型={"粉碎机:源石粉末": 3}, 供="不管", 专带=False, 满载=True, 禁桥=False)
        m = g.m
        m.add(g.台("粉碎机:源石粉末") == 3)
        want = {("上", "出", "源石粉末"): 60, ("左", "进", "源矿"): 60}
        for s in ("上", "下", "左"):
            for io in ("进", "出"):
                for it in g.goods:
                    m.add(g.过量(s, io, it) == want.get((s, io, it), 0))
        r = g.解(20, 核=8)
        if expect_infeas:
            assert r == "无解", f"{tag} 应无解，实得 {r}"
            print(f"  [PASS] {tag}: 证出 无解 ({g.秒:.2f}s)")
        else:
            assert isinstance(r, dict) and 自核(r) == []
            print(f"  [PASS] {tag}: 有解且自核零错 ({g.秒:.2f}s), 式={式(块(r))}")

    # 3. 家族 3：开放双向贯通桥同货匹配守卫 L_Y*(w_cut) 紧性测试（4x5 四面全开放）
    for tag, down_out_side, expect_infeas in [
        ("3a-开放整列双向贯通桥(L_Y*=1, C15余量=0)", "下", False),
        ("3b-破坏直穿同货匹配(L_Y*=0, C15余量=-1)", "左", True),
    ]:
        g = 小格(
            4,
            5,
            墙="",
            型={"精炼炉:钢块": 1, "研磨机:致密蓝铁粉末": 0},
            供="不管",
            专带=False,
            满载=True,
            禁桥=False,
        )
        m = g.m
        m.add(g.台("精炼炉:钢块") == 1)
        want = {
            ("左", "进", "致密蓝铁粉末"): 20,
            ("左", "出", "钢块"): 20,
            ("上", "进", "蓝铁粉末"): 20,
            (down_out_side, "出", "蓝铁粉末"): 20,
            ("下", "进", "砂叶粉末"): 20,
            ("上", "出", "砂叶粉末"): 20,
        }
        for s in ("上", "右", "下", "左"):
            for io in ("进", "出"):
                for it in g.goods:
                    m.add(g.过量(s, io, it) == want.get((s, io, it), 0))
        r = g.解(20, 核=8)
        if expect_infeas:
            assert r == "无解", f"{tag} 应无解，实得 {r}"
            print(f"  [PASS] {tag}: 证出 无解 ({g.秒:.2f}s)")
        else:
            assert isinstance(r, dict) and 自核(r) == []
            k_obj = 块(r)
            print(f"  [PASS] {tag}: 有解且自核零错 ({g.秒:.2f}s), 式={式(k_obj)}")
            print(k_obj.画())

    # 4. 家族 4：拐角异面共带 + 三向全满桥接列 + 直顶端口取等与 +1 无解（4x4 四面开放）
    for tag, up_bridge_flow, expect_infeas in [
        ("4a-角格异面共带+三向桥列+直顶取等(4x4, L_Y*=1, C15余量=0)", 20, False),
        ("4b-收紧多1份反向穿行流(4x4, nu=2, L_Y*=1, C15余量=-1)", 21, True),
    ]:
        g = 小格(
            4,
            4,
            墙="",
            型={"精炼炉:钢块": 1, "研磨机:致密蓝铁粉末": 0},
            供="不管",
            专带=False,
            满载=True,
            禁桥=False,
        )
        m = g.m
        m.add(g.台("精炼炉:钢块") == 1)
        # (0,0) 异面共格转角带：左0进蓝铁粉末20 -> 上0出蓝铁粉末20；
        # x=3 整列双向+横向三向桥：上3进砂叶粉末20 -> 下3出20、下3进蓝铁粉末20 -> 上3出20、(2,3)->(3,3)->右3出钢块20；
        # (0,3) 精炼炉直顶左界进致密蓝铁粉末20！
        want = {
            ("左", "进", "蓝铁粉末"): 20,
            ("上", "出", "蓝铁粉末"): 20 + up_bridge_flow,
            ("下", "进", "蓝铁粉末"): up_bridge_flow,
            ("上", "进", "砂叶粉末"): 20,
            ("下", "出", "砂叶粉末"): 20,
            ("左", "进", "致密蓝铁粉末"): 20,
            ("右", "出", "钢块"): 20,
        }
        for s in ("上", "右", "下", "左"):
            for io in ("进", "出"):
                for it in g.goods:
                    m.add(g.过量(s, io, it) == want.get((s, io, it), 0))
        if up_bridge_flow == 20:
            m.add(g.f[(-1, 0), "右", "蓝铁粉末"] == 20)
            m.add(g.f[(0, 0), "上", "蓝铁粉末"] == 20)
        r = g.解(20, 核=8)
        if expect_infeas:
            assert r == "无解", f"{tag} 应无解，实得 {r}"
            print(f"  [PASS] {tag}: 证出 无解 ({g.秒:.2f}s)")
        else:
            assert isinstance(r, dict) and 自核(r) == []
            k_obj = 块(r)
            print(f"  [PASS] {tag}: 有解且自核零错 ({g.秒:.2f}s), 式={式(k_obj)}")
            print(k_obj.画())

    # 5. 家族 5：4x6 大机（竖放封装机）整端口 20*delta 分割界（5x7 含顶排空地 (1..4,0)，[0..1] 进致密源石粉末 41 vs 40，紧到 1 份/tick！）
    for tag, top2_left_in, expect_infeas in [
        ("5a-顶2行进致密源石粉末20+21=41(首口吃20后剩21>20, C15余量=-1)", 21, True),
        ("5b-顶2行进致密源石粉末20+20=40(首口吃20+单列桥穿20, C15余量=0)", 20, False),
    ]:
        g = 小格(
            5,
            7,
            墙="下",
            型={"封装机:高容谷地电池": 1},
            供="不管",
            专带=False,
            满载=True,
            固定=[(1, 0, 4, 1)],
            禁桥=False,
        )
        m = g.m
        m.add(g.台("封装机:高容谷地电池") == 1)
        want = {
            ("上", "进", "致密源石粉末"): 20,
            ("左", "进", "致密源石粉末"): 40,
            ("左", "进", "钢制零件"): 40,
            ("右", "出", "高容谷地电池"): 4,
        }
        for s in ("上", "右", "左"):
            for io in ("进", "出"):
                for it in g.goods:
                    m.add(g.过量(s, io, it) == want.get((s, io, it), 0))
        m.add(g.f[(-1, 0), "右", "致密源石粉末"] + g.f[(-1, 1), "右", "致密源石粉末"] == top2_left_in)
        m.add(g.f[(-1, 2), "右", "致密源石粉末"] == 0)
        for y in range(3):
            m.add(g.f[(-1, y), "右", "钢制零件"] == 0)
        r = g.解(20, 核=8)
        if expect_infeas:
            assert r == "无解", f"{tag} 应无解，实得 {r}"
            print(f"  [PASS] {tag}: 证出 无解 ({g.秒:.2f}s)")
        else:
            assert isinstance(r, dict) and 自核(r) == []
            k_obj = 块(r)
            print(f"  [PASS] {tag}: 有解且自核零错 ({g.秒:.2f}s), 式={式(k_obj)}")
            print(k_obj.画())

    # 6. 家族 6：全自由变负荷（满载=False, 专带=False, 禁桥=False, 供="不管"）主动最大化左减右搜反例
    # 在 4x7 四面开放无双向桥（墙="右"）且上边无进货、左右无蓝铁块进货时，任意 2 台半载~满载精炼炉の上出蓝铁块量 <= 20 + 20*(4-3) = 40！
    # 要求 上出蓝铁块 >= 41（即左减右违反 1 份/tick，对应 C15 顶机咽喉余量 = -1）必须无解；40 有解！
    for tag, lb_out, expect_infeas in [
        ("6a-全自由变负荷混带含桥搜反例(4x7 两台变负荷炉 上出>=41, C15余量=-1)", 41, True),
        ("6b-紧界取等(4x7 两台变负荷炉 上出==40, C15余量=0)", 40, False),
    ]:
        g = 小格(4, 7, 墙="右", 型={"精炼炉:蓝铁块": 2}, 供="不管", 专带=False, 满载=False, 禁桥=False)
        m = g.m
        m.add(g.台("精炼炉:蓝铁块") == 2)
        m.add(g.过量("上", "进", "蓝铁块") == 0)
        m.add(g.过量("左", "进", "蓝铁块") == 0)
        m.add(g.过量("下", "出") == 0)
        m.add(g.过量("上", "出", "蓝铁块") >= lb_out)
        r = g.解(20, 核=8)
        if expect_infeas:
            assert r == "无解", f"{tag} 应无解，实得 {r}"
            print(f"  [PASS] {tag}: 证出 无解 ({g.秒:.2f}s)")
        else:
            assert isinstance(r, dict) and 自核(r) == []
            print(f"  [PASS] {tag}: 有解且自核零错 ({g.秒:.2f}s), 式={式(块(r))}")

    print("=== [C15] 全部小格反例搜索与 +1 紧界验证 100% 通过！ ===")


if __name__ == "__main__":
    run_xiaoge_gate4_and_gate6()

