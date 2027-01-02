#!/usr/bin/env python3
"""
C10（跨机身残余颈双向切线容量界）独立门禁复算脚本。
同时提供：
  - `式(k)`：供 `00-Claude-检查方案与门禁/扫.py` 在全部 11,937 张真图、303,885 个窗上核验（返回通道条数余量 >= 0）；
  - `合同式(c)`：供 `00-Claude-检查方案与门禁/咬合.py` 在 4,169 个旧分块与已知死题库上核验；
  - 直接执行 `python3 -B c10_check.py`：运行 `小格.py` 第 4 关（`专带=False, 供="不管"/"自供", 满载=False, 禁桥=False` 主动穷尽搜反例 -> 全部证明 INFEASIBLE `无解`）
    与第 6 关（将候选式右端容量收紧 1 条 -> `小格.py` 立刻给出 `自核(r) == []` 的紧取等图）。
"""
from __future__ import annotations

from collections import Counter, defaultdict
import sys
from pathlib import Path

GATE_DIR = Path("~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/00-Claude-检查方案与门禁")
sys.path.insert(0, str(GATE_DIR))
sys.path.insert(0, "~/zmd-work/约束与任务制-20261230/求解器/分块法")

from blocks.catalog import BOX_SIDE, CORE_SIDE, POLE_SIDE, PRODUCTS, SPECS, size  # noqa: E402

STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}
OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}


def ceil20(v: int) -> int:
    """将 1/20 件/tick 为单位的非负整数流量换算为最少同向活跃格边条数 ceil(v / 20)。"""
    return 0 if v <= 0 else (v + 19) // 20


def compute_L_bi(
    p_bnd: dict[tuple[str, str], int],
    phi_bnd: dict[tuple[str, str, str], int],
    s1: str,
    s2: str,
    span_len: int,
    all_items: list[str],
    walled: bool,
) -> int:
    """
    跨窗直穿双向桥列（或行）数上界 L_hat：
    只有当 s1, s2 均非基地厂墙，且同时存在 s1进->s2出 的共同正流货种与 s2进->s1出 的共同正流货种时，
    才可能存在贯通全窗的双向正流桥列（行）；此时不超过四向边界活跃通道条数与跨度 span_len 的最小值。
    """
    if walled:
        return 0
    has_12 = any(phi_bnd[(s1, "进", g)] > 0 and phi_bnd[(s2, "出", g)] > 0 for g in all_items)
    has_21 = any(phi_bnd[(s2, "进", g)] > 0 and phi_bnd[(s1, "出", g)] > 0 for g in all_items)
    if not (has_12 and has_21):
        return 0
    return min(
        p_bnd[(s1, "进")],
        p_bnd[(s1, "出")],
        p_bnd[(s2, "进")],
        p_bnd[(s2, "出")],
        span_len,
    )


def _item_pareto_options(base: int, uncertain: list[int], lo_b: int, hi_b: int) -> list[tuple[int, int]] | None:
    """
    对单个货种 g，在切线 c 处对位置横跨 c 的离散侧边口列表 uncertain 求子集和包络：
    s = base + sum_{p in S} val_p，净跨切线有向流量区间为 [s + lo_b, s + hi_b]（其中 lo_b = -D_all(g) <= 0 <= S_all(g) = hi_b）。
    若存在子集使 0 落在 [s + lo_b, s + hi_b] 内，则该货种跨切线流量可为 0，返回 None；
    否则返回最小可能正向流量 (d_min, 0) 与/或最小可能反向流量 (0, u_min)。
    采用 Python 大整数位集移位精确求解一切离散子集和。
    """
    pos_sum = sum(v for v in uncertain if v > 0)
    neg_sum = sum(v for v in uncertain if v < 0)
    s_min = base + neg_sum
    s_max = base + pos_sum

    if s_min + lo_b > 0:
        return [(s_min + lo_b, 0)]
    if s_max + hi_b < 0:
        return [(0, -(s_max + hi_b))]

    target_lo = -hi_b
    target_hi = -lo_b
    if not uncertain:
        if target_lo <= base <= target_hi:
            return None
        return [(base + lo_b, 0)] if base + lo_b > 0 else [(0, -(base + hi_b))]

    bits = 1 << (base - s_min)
    for v in uncertain:
        if v > 0:
            bits |= bits << v
        elif v < 0:
            bits |= bits >> (-v)

    b_lo = max(0, target_lo - s_min)
    b_hi = min(s_max - s_min, target_hi - s_min)
    if b_lo <= b_hi:
        mask = ((1 << (b_hi - b_lo + 1)) - 1) << b_lo
        if bits & mask:
            return None

    opts: list[tuple[int, int]] = []
    above_idx = max(0, target_hi - s_min + 1)
    if above_idx <= s_max - s_min:
        rem = bits >> above_idx
        if rem:
            lsb = (rem & -rem).bit_length() - 1
            opts.append((s_min + above_idx + lsb + lo_b, 0))

    below_cnt = min(s_max - s_min + 1, target_lo - s_min)
    if below_cnt > 0:
        rem_low = bits & ((1 << below_cnt) - 1)
        if rem_low:
            msb = rem_low.bit_length() - 1
            opts.append((0, -(s_min + msb + hi_b)))

    return opts or None


def min_need_at_cut(
    c_idx: int,
    L_bi: int,
    near_net: dict[str, int],
    lat_pins_win: list[tuple[str, int, int, int]],
    item_body_interval: dict[str, tuple[int, int]],
    all_items: list[str],
) -> int:
    """
    计算内部切线 c_idx 处跨切线必过活跃格边条数下界 need(c_idx)：
    先对各货种必过同向流量求和、再取 ceil(· / 20)（100% 兼容混料带），最后扣除双向直穿桥列（行）上限 L_bi。
    当所有侧边口坐标已知（lo == hi，如 `扫.py` 和 `小格.py`）时，uncertain 恒为空，无任何子集分支。
    """
    d_det = 0
    u_det = 0
    ambig_items: list[list[tuple[int, int]]] = []

    for g in all_items:
        lo_b, hi_b = item_body_interval.get(g, (0, 0))
        base = near_net.get(g, 0)
        uncertain = []
        for pg, val, plo, phi in lat_pins_win:
            if pg != g or val == 0:
                continue
            if phi <= c_idx - 1:
                base += val
            elif plo <= c_idx - 1 and phi >= c_idx:
                uncertain.append(val)
        opts = _item_pareto_options(base, uncertain, lo_b, hi_b)
        if not opts:
            continue
        if len(opts) == 1:
            d_det += opts[0][0]
            u_det += opts[0][1]
        else:
            ambig_items.append(opts)

    if not ambig_items:
        nd, nu = ceil20(d_det), ceil20(u_det)
        return max(nd, nu, nd + nu - L_bi)

    states = {(d_det, u_det)}
    for opts in ambig_items:
        nxt = {(d0 + dg, u0 + ug) for d0, u0 in states for dg, ug in opts}
        kept = []
        min_u = 10**12
        for dv, uv in sorted(nxt):
            if uv < min_u:
                kept.append((dv, uv))
                min_u = uv
        states = set(kept)

    return min(
        max(ceil20(dt), ceil20(ut), ceil20(dt) + ceil20(ut) - L_bi)
        for dt, ut in states
    )


def precompute_axis_cuts(
    span_len: int,
    other_len: int,
    fixed_rects: list[tuple[int, int, int, int]],
    L_bi: int,
    near_net: dict[str, int],
    lat_pins_win: list[tuple[str, int, int, int]],
    item_body_interval: dict[str, tuple[int, int]],
    all_items: list[str],
) -> tuple[list[int], list[int]]:
    """预计算单轴每条切线 c in 1..other_len-1 的固定阻断列数 fix(c) 与最少活跃通道需求 need(c)。"""
    fixed_blk = [0] * other_len
    need = [0] * other_len
    for c_idx in range(1, other_len):
        cols = set()
        for fx, fy, fw, fh in fixed_rects:
            if fy <= c_idx - 1 and c_idx <= fy + fh - 1:
                for x in range(max(0, fx), min(span_len, fx + fw)):
                    cols.add(x)
        fixed_blk[c_idx] = len(cols)
        need[c_idx] = min_need_at_cut(
            c_idx, L_bi, near_net, lat_pins_win, item_body_interval, all_items
        )
    return fixed_blk, need


def eval_waist_slack_from_precomp(
    span_len: int,
    other_len: int,
    shapes: set[tuple[int, int]],
    fixed_blk: list[int],
    need: list[int],
) -> int:
    """
    给定预计算的 fix(c) 与 need(c)，按 C10 单刚体跨腰残余颈不等式返回余量（单位：通道条数）：
      对每个 (w_m, h_m) in shapes U {(0, 2)}（其中 h_m >= 2）：
        min_{y0 in 0..other_len-h_m} max_{c in y0+1..y0+h_m-1} (need(c) + w_m + fix(c)) <= span_len
    """
    if any(w > span_len or h > other_len for w, h in shapes):
        return -1
    if other_len < 2:
        return span_len

    slack = min(span_len - fixed_blk[c] - need[c] for c in range(1, other_len))
    for wm, hm in shapes:
        if hm < 2:
            continue
        best_y0 = max(
            min(span_len - wm - fixed_blk[c] - need[c] for c in range(y0 + 1, y0 + hm))
            for y0 in range(0, other_len - hm + 1)
        )
        if best_y0 < slack:
            slack = best_y0
    return slack


def 式(k) -> float:
    """`扫.py` 入口：在真图任意不切断刚体的窗 k 上评估 C10 跨机身残余颈双向切线容量界余量（>= 0 为满足）。"""
    W, H = k.W, k.H
    shapes_Y: set[tuple[int, int]] = set()
    fixed_Y: list[tuple[int, int, int, int]] = []
    fixed_X: list[tuple[int, int, int, int]] = []
    rig_map: dict[tuple[int, int], int] = {}
    bodies_info: list[dict[str, list[int]]] = []

    # 已知坐标空地预留区（不含任何单位）
    x0_win, y0_win = k.x0, k.y0
    for ax, ay, aw, ah in k.r.get("空地", ()):
        rx, ry = ax - x0_win, ay - y0_win
        cx0, cx1 = max(0, rx), min(W, rx + aw)
        cy0, cy1 = max(0, ry), min(H, ry + ah)
        if cx1 > cx0 and cy1 > cy0:
            fixed_Y.append((cx0, cy0, cx1 - cx0, cy1 - cy0))
            fixed_X.append((cy0, cx0, cy1 - cy0, cx1 - cx0))

    for b in [*k.机, *k.定]:
        idx = len(bodies_info)
        bodies_info.append(defaultdict(lambda: [0, 0]))
        if 0 <= b.x and b.x + b.w <= W and 0 <= b.y and b.y + b.h <= H:
            shapes_Y.add((b.w, b.h))
            for x in range(b.x, b.x + b.w):
                for y in range(b.y, b.y + b.h):
                    rig_map[(x, y)] = idx
        else:
            cx0, cx1 = max(0, b.x), min(W, b.x + b.w)
            cy0, cy1 = max(0, b.y), min(H, b.y + b.h)
            if cx1 > cx0 and cy1 > cy0:
                fixed_Y.append((cx0, cy0, cx1 - cx0, cy1 - cy0))
                fixed_X.append((cy0, cx0, cy1 - cy0, cx1 - cx0))
                for x in range(cx0, cx1):
                    for y in range(cy0, cy1):
                        rig_map[(x, y)] = idx

    if k.内桩:
        shapes_Y.add((2, 2))

    for fl in k.流:
        if fl.速 <= 0:
            continue
        p = (fl.x, fl.y)
        dx, dy = STEP[fl.向]
        q = (fl.x + dx, fl.y + dy)
        if p in rig_map:
            bodies_info[rig_map[p]][fl.货][1] += fl.速
        if q in rig_map:
            bodies_info[rig_map[q]][fl.货][0] -= fl.速

    phi_bnd: dict[tuple[str, str, str], int] = Counter()
    p_bnd: dict[tuple[str, str], int] = Counter()
    bnd_edges: set[tuple[str, str, int]] = set()
    items: set[str] = set()
    pins_exact: list[tuple[str, str, str, int, int, int]] = []

    for ov in k.过:
        if ov.速 <= 0:
            continue
        items.add(ov.货)
        phi_bnd[(ov.边, ov.向, ov.货)] += ov.速
        bnd_edges.add((ov.边, ov.向, ov.格))
        pins_exact.append((ov.边, ov.向, ov.货, ov.速, ov.格, ov.格))
        if ov.里 in ("机", "定"):
            cell = (
                (0, ov.格) if ov.边 == "左"
                else (W - 1, ov.格) if ov.边 == "右"
                else (ov.格, 0) if ov.边 == "上"
                else (ov.格, H - 1)
            )
            if cell in rig_map:
                if ov.向 == "出":
                    bodies_info[rig_map[cell]][ov.货][1] += ov.速
                else:
                    bodies_info[rig_map[cell]][ov.货][0] -= ov.速

    body_ivs: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for d_iv in bodies_info:
        for g, (lo_v, hi_v) in d_iv.items():
            items.add(g)
            body_ivs[g][0] += lo_v
            body_ivs[g][1] += hi_v

    all_items = sorted(items)
    iv_dict = {g: (v[0], v[1]) for g, v in body_ivs.items()}
    for s, io, _ in bnd_edges:
        p_bnd[(s, io)] += 1

    L_Y = compute_L_bi(p_bnd, phi_bnd, "上", "下", W, all_items, k.墙["上"] or k.墙["下"])
    L_X = compute_L_bi(p_bnd, phi_bnd, "左", "右", H, all_items, k.墙["左"] or k.墙["右"])

    top_net = {g: phi_bnd[("上", "进", g)] - phi_bnd[("上", "出", g)] for g in all_items}
    left_net = {g: phi_bnd[("左", "进", g)] - phi_bnd[("左", "出", g)] for g in all_items}
    lat_Y = [(g, v if io == "进" else -v, lo, hi) for s, io, g, v, lo, hi in pins_exact if s in ("左", "右")]
    lat_X = [(g, v if io == "进" else -v, lo, hi) for s, io, g, v, lo, hi in pins_exact if s in ("上", "下")]

    fix_blk_Y, need_Y = precompute_axis_cuts(W, H, fixed_Y, L_Y, top_net, lat_Y, iv_dict, all_items)
    fix_blk_X, need_X = precompute_axis_cuts(H, W, fixed_X, L_X, left_net, lat_X, iv_dict, all_items)

    shapes_X = {(h, w) for w, h in shapes_Y}
    sl_Y = eval_waist_slack_from_precomp(W, H, shapes_Y, fix_blk_Y, need_Y)
    sl_X = eval_waist_slack_from_precomp(H, W, shapes_X, fix_blk_X, need_X)
    return float(min(sl_Y, sl_X))


def 合同式(c) -> float:
    """`咬合.py` 入口：仅凭分块题面（框、机型规格、四边带区间口、设施）判定 C10 余量（< 0 为判死）。"""
    d = c.d
    W, H = c.W, c.H
    fx, fy = d["xy"]
    rw, rh = d["root"]

    phi_bnd: dict[tuple[str, str, str], int] = Counter()
    p_bnd: dict[tuple[str, str], int] = Counter()
    items: set[str] = set()
    pins_win: list[tuple[str, str, str, int, int, int]] = []
    for s, io, g, v, lo, hi in c.过:
        if v > 0:
            items.add(g)
            phi_bnd[(s, io, g)] += v
            p_bnd[(s, io)] += 1
            pins_win.append((s, io, g, v, lo, hi))

    shapes_base_Y: set[tuple[int, int]] = set()
    has_free_6x4 = False
    body_ivs: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    for sp, cnt in c.规格.items():
        if cnt <= 0:
            continue
        row = SPECS[sp]
        w0, h0 = size(sp)
        for g, tot, _ in row["进货"]:
            items.add(g)
            body_ivs[g][0] -= tot * cnt
        for g, tot, _ in row["出货"]:
            items.add(g)
            body_ivs[g][1] += tot * cnt
        if w0 == h0:
            if w0 > W or h0 > H:
                return -1.0
            shapes_base_Y.add((w0, h0))
        else:
            ch = (w0 <= W and h0 <= H)
            cv = (h0 <= W and w0 <= H)
            if not ch and not cv:
                return -1.0
            elif ch and not cv:
                shapes_base_Y.add((6, 4))
            elif cv and not ch:
                shapes_base_Y.add((4, 6))
            else:
                has_free_6x4 = True

    n_box = d.get("箱", 0)
    if n_box > 0:
        if W < BOX_SIDE or H < BOX_SIDE:
            return -1.0
        shapes_base_Y.add((BOX_SIDE, BOX_SIDE))

    fixed_Y: list[tuple[int, int, int, int]] = []
    fixed_X: list[tuple[int, int, int, int]] = []
    for rx, ry, rw_, rh_ in d.get("空地", ()):
        cx0, cx1 = max(0, rx), min(W, rx + rw_)
        cy0, cy1 = max(0, ry), min(H, ry + rh_)
        if cx1 > cx0 and cy1 > cy0:
            fixed_Y.append((cx0, cy0, cx1 - cx0, cy1 - cy0))
            fixed_X.append((cy0, cx0, cy1 - cy0, cx1 - cx0))

    core_in_by_item: dict[str, int] = Counter()
    core = d.get("核")
    if core is not None:
        for _, ore, cnt in core[2]:
            items.add(ore)
            body_ivs[ore][1] += 20 * cnt
        for g, rate in core[3]:
            items.add(g)
            body_ivs[g][0] -= rate
            core_in_by_item[g] += rate
        if core[0] is not None and all(isinstance(v, int) for v in core[0]):
            cx, cy = core[0][0] - fx, core[0][1] - fy
            cx0, cx1 = max(0, cx), min(W, cx + CORE_SIDE)
            cy0, cy1 = max(0, cy), min(H, cy + CORE_SIDE)
            if cx1 > cx0 and cy1 > cy0:
                fixed_Y.append((cx0, cy0, cx1 - cx0, cy1 - cy0))
                fixed_X.append((cy0, cx0, cy1 - cy0, cx1 - cx0))
        else:
            if W < CORE_SIDE or H < CORE_SIDE:
                return -1.0
            shapes_base_Y.add((CORE_SIDE, CORE_SIDE))

    if n_box > 0:
        for prod in PRODUCTS:
            made_p = sum(tot * cnt for sp, cnt in c.规格.items() for it, tot, _ in SPECS[sp]["出货"] if it == prod)
            bnd_in_p = sum(phi_bnd[(s, "进", prod)] for s in ("左", "右", "上", "下"))
            bnd_out_p = sum(phi_bnd[(s, "出", prod)] for s in ("左", "右", "上", "下"))
            box_sink_p = min(60 * n_box, max(0, made_p + bnd_in_p - bnd_out_p - core_in_by_item[prod]))
            if box_sink_p > 0:
                items.add(prod)
                body_ivs[prod][0] -= box_sink_p

    if c.供电 == "self_contained" and c.台 > 0:
        if W < POLE_SIDE or H < POLE_SIDE:
            return -1.0
        shapes_base_Y.add((POLE_SIDE, POLE_SIDE))

    quotas = d.get("配额") or {}
    if sum(quotas.values()) > 0:
        for ore, qcnt in quotas.items():
            if qcnt > 0:
                items.add(ore)
                body_ivs[ore][1] += 20 * qcnt
    else:
        for side, start, ore in d.get("墙口", ()):
            if ore is not None:
                items.add(ore)
                body_ivs[ore][1] += 20
                if side == "左" and fx == 0:
                    cy0, cy1 = max(0, start - fy), min(H, start + 3 - fy)
                    if cy1 > cy0 and W >= 1:
                        fixed_Y.append((0, cy0, 1, cy1 - cy0))
                        fixed_X.append((cy0, 0, cy1 - cy0, 1))
                elif side == "下" and fy + H == rh:
                    cx0, cx1 = max(0, start - fx), min(W, start + 3 - fx)
                    if cx1 > cx0 and H >= 1:
                        fixed_Y.append((cx0, H - 1, cx1 - cx0, 1))
                        fixed_X.append((H - 1, cx0, 1, cx1 - cx0))

    all_items = sorted(items)
    iv_dict = {g: (v[0], v[1]) for g, v in body_ivs.items()}
    L_Y = compute_L_bi(p_bnd, phi_bnd, "上", "下", W, all_items, c.墙["上"] or c.墙["下"])
    L_X = compute_L_bi(p_bnd, phi_bnd, "左", "右", H, all_items, c.墙["左"] or c.墙["右"])

    top_net = {g: phi_bnd[("上", "进", g)] - phi_bnd[("上", "出", g)] for g in all_items}
    left_net = {g: phi_bnd[("左", "进", g)] - phi_bnd[("左", "出", g)] for g in all_items}
    lat_Y = [(g, v if io == "进" else -v, lo, hi) for s, io, g, v, lo, hi in pins_win if s in ("左", "右")]
    lat_X = [(g, v if io == "进" else -v, lo, hi) for s, io, g, v, lo, hi in pins_win if s in ("上", "下")]

    fix_blk_Y, need_Y = precompute_axis_cuts(W, H, fixed_Y, L_Y, top_net, lat_Y, iv_dict, all_items)
    fix_blk_X, need_X = precompute_axis_cuts(H, W, fixed_X, L_X, left_net, lat_X, iv_dict, all_items)

    # 若存在可自由横/竖放的 6×4 大制造单位，全部同选 (6,4) 或全部同选 (4,6) 的形状集恒为混合选法的子集，故只需测这两支
    candidate_shape_sets = (
        [shapes_base_Y | {(6, 4)}, shapes_base_Y | {(4, 6)}]
        if has_free_6x4
        else [shapes_base_Y]
    )

    best_overall = -10**9
    for sh_Y in candidate_shape_sets:
        sh_X = {(h, w) for w, h in sh_Y}
        sl_Y = eval_waist_slack_from_precomp(W, H, sh_Y, fix_blk_Y, need_Y)
        sl_X = eval_waist_slack_from_precomp(H, W, sh_X, fix_blk_X, need_X)
        cur = min(sl_Y, sl_X)
        if cur > best_overall:
            best_overall = cur
    return float(best_overall)


def _exact_min_lp(m, exprs: list, ub: int):
    v = m.new_int_var(0, ub, "")
    sels = []
    for e in exprs:
        m.add(v <= e)
        s = m.new_bool_var("")
        m.add(v >= e - ub * (1 - s))
        sels.append(s)
    m.add(sum(sels) == 1)
    return v


def _max0_ub_lp(m, diff_expr, max_pos: int, max_neg: int):
    """纯线性编码 0 <= v <= max(0, diff_expr)（无 only_enforce_if，直接进入根结点 LP 松弛）。"""
    v = m.new_int_var(0, max_pos, "")
    s = m.new_bool_var("")
    m.add(v <= max_pos * s)
    m.add(v <= diff_expr + max_neg * (1 - s))
    return v


def _witness_max3_ub_lp(m, e1, e2, e3, ub: int, big_m: int):
    """纯线性编码 0 <= v <= max(e1, e2, e3)（直通根结点 LP）。"""
    v = m.new_int_var(0, ub, "")
    s1, s2, s3 = m.new_bool_var(""), m.new_bool_var(""), m.new_bool_var("")
    m.add(s1 + s2 + s3 == 1)
    m.add(v <= e1 + big_m * (1 - s1))
    m.add(v <= e2 + big_m * (1 - s2))
    m.add(v <= e3 + big_m * (1 - s3))
    return v


def _ceil20_ub_lp(m, expr, ub_int: int):
    """纯线性编码 0 <= v <= ceil(expr / 20)（对非负整数 expr 完全精确，直通根结点 LP）。"""
    v = m.new_int_var(0, ub_int, "")
    pos = m.new_bool_var("")
    m.add(v <= ub_int * pos)
    m.add(expr >= 20 * v - 19 * pos)
    return v


def _bool_or_lp(m, bools: list):
    if not bools:
        z0 = m.new_int_var(0, 0, "")
        return z0
    if len(bools) == 1:
        return bools[0]
    r = m.new_bool_var("")
    for b in bools:
        m.add(r >= b)
    m.add(r <= sum(bools))
    return r


def _bool_and_lp(m, b1, b2):
    r = m.new_bool_var("")
    m.add(r <= b1)
    m.add(r <= b2)
    m.add(r >= b1 + b2 - 1)
    return r


def _add_c10_violation_to_xiaoge(z, fixed_rects=(), delta: int = 1) -> None:
    """
    在 `小格` 的 CP-SAT 模型 z.m 中用纯 LP 直通线性见证精确编码“违反 C10 至少 delta 条通道”（式(块(r)) <= -delta）：
      - delta = 1：第 4 关主动求违反 C10 的反例图（若 C10 恒成立则必须证明 INFEASIBLE）；
      - delta = 0：第 6 关将右端容量收紧 1 条（W -> W - 1 或 H -> H - 1），求紧取等合法图（式(块(r)) == 0）。
    """
    from 小格 import RECIPE

    m = z.m
    W, H = z.W, z.H
    goods = z.goods
    max_mach = sum(z.型.values()) if z.型 else 0
    MAXF = 20 * (2 * W + 2 * H + 4 * max_mach + 4)

    # 1. 统计窗内机器总消耗 D_all[g] 与总产出 S_all[g]（单位 1/20 件/tick）
    D_all = {g: 0 for g in goods}
    S_all = {g: 0 for g in goods}
    shape_vars_Y: dict[tuple[int, int], list] = defaultdict(list)

    for idx, (b, name, kind, x, y, w, h, o) in enumerate(z.place):
        t = z.load[idx]
        need, make = RECIPE[name]
        five = 0.2 in make.values()
        k_var = None
        if five:
            k_var = m.new_int_var(0, 4, "")
            m.add(t == 5 * k_var)
        for g, mult in need.items():
            if g in goods:
                D_all[g] = D_all[g] + int(round(mult)) * t
        for g, mult in make.items():
            if g in goods:
                S_all[g] = S_all[g] + (k_var if five else int(round(mult)) * t)
        shape_vars_Y[(w, h)].append(b)

    for (px, py), pb in z.pole.items():
        if 0 <= px <= W - 2 and 0 <= py <= H - 2:
            shape_vars_Y[(2, 2)].append(pb)

    # 2. 直接复用 z.on 的有向格边布尔指示变量（纯线性直入 LP）
    edge_active_us: dict[tuple[tuple[int, int], str], list] = {}
    for (c, s, g), u in z.on.items():
        edge_active_us.setdefault((c, s), []).append(u)
    act_var = {key: _bool_or_lp(m, us) for key, us in edge_active_us.items()}

    def edge_flow(cell, s, io, g):
        if io == "出":
            return z.f.get((cell, s, g), 0)
        dx, dy = STEP[s]
        return z.f.get(((cell[0] + dx, cell[1] + dy), OPP[s], g), 0)

    def edge_on(cell, s, io, g):
        if io == "出":
            return z.on.get((cell, s, g))
        dx, dy = STEP[s]
        return z.on.get(((cell[0] + dx, cell[1] + dy), OPP[s], g))

    P_bnd = {}
    Phi_bnd = {}
    Has_bnd_item = {}
    for s in ("上", "下", "左", "右"):
        bcells = (
            [(x, 0) for x in range(W)] if s == "上"
            else [(x, H - 1) for x in range(W)] if s == "下"
            else [(0, y) for y in range(H)] if s == "左"
            else [(W - 1, y) for y in range(H)]
        )
        for io in ("进", "出"):
            acts = []
            for bc in bcells:
                key = (bc, s) if io == "出" else ((bc[0] + STEP[s][0], bc[1] + STEP[s][1]), OPP[s])
                if key in act_var:
                    acts.append(act_var[key])
            P_bnd[(s, io)] = sum(acts) if acts else 0
            for g in goods:
                Phi_bnd[(s, io, g)] = z.过量(s, io, g)
                ons = [u for bc in bcells if (u := edge_on(bc, s, io, g)) is not None]
                Has_bnd_item[(s, io, g)] = _bool_or_lp(m, ons)

    def build_L_bi_lp(s1: str, s2: str, span_len: int):
        if s1 in z.墙 or s2 in z.墙:
            return 0
        has_12 = _bool_or_lp(m, [_bool_and_lp(m, Has_bnd_item[(s1, "进", g)], Has_bnd_item[(s2, "出", g)]) for g in goods])
        has_21 = _bool_or_lp(m, [_bool_and_lp(m, Has_bnd_item[(s2, "进", g)], Has_bnd_item[(s1, "出", g)]) for g in goods])
        twoway = _bool_and_lp(m, has_12, has_21)
        pmin = _exact_min_lp(m, [P_bnd[(s1, "进")], P_bnd[(s1, "出")], P_bnd[(s2, "进")], P_bnd[(s2, "出")]], span_len)
        lv = m.new_int_var(0, span_len, "")
        m.add(lv <= pmin)
        m.add(lv <= span_len * twoway)
        m.add(lv >= pmin - span_len * (1 - twoway))
        return lv

    L_Y = build_L_bi_lp("上", "下", W)
    L_X = build_L_bi_lp("左", "右", H)

    viol_clauses = []

    def encode_axis_violations(
        span_len: int,
        other_len: int,
        s_near: str,
        s_lat1: str,
        s_lat2: str,
        L_var,
        axis_is_Y: bool,
    ):
        if other_len < 2:
            return
        fixed_blk = [0] * other_len
        for c_idx in range(1, other_len):
            cols = set()
            for fx, fy, fw, fh in fixed_rects:
                rx, ry, rw_, rh_ = (fx, fy, fw, fh) if axis_is_Y else (fy, fx, fh, fw)
                if ry <= c_idx - 1 and c_idx <= ry + rh_ - 1:
                    for x in range(max(0, rx), min(span_len, rx + rw_)):
                        cols.add(x)
            fixed_blk[c_idx] = len(cols)

        need_vars = {}
        for c_idx in range(1, other_len):
            d_list = []
            u_list = []
            max_bnd_c = 20 * (span_len + 2 * c_idx)
            for g in goods:
                lat_expr = 0
                for idx_l in range(c_idx):
                    c1 = (0, idx_l) if axis_is_Y else (idx_l, 0)
                    c2 = (W - 1, idx_l) if axis_is_Y else (idx_l, H - 1)
                    lat_expr = lat_expr + (
                        edge_flow(c1, s_lat1, "进", g)
                        - edge_flow(c1, s_lat1, "出", g)
                        + edge_flow(c2, s_lat2, "进", g)
                        - edge_flow(c2, s_lat2, "出", g)
                    )
                net_expr = Phi_bnd[(s_near, "进", g)] - Phi_bnd[(s_near, "出", g)] + lat_expr
                d_list.append(_max0_ub_lp(m, net_expr - D_all[g], max_bnd_c, max_bnd_c + 60 * max(1, max_mach)))
                u_list.append(_max0_ub_lp(m, -net_expr - S_all[g], max_bnd_c, max_bnd_c + 60 * max(1, max_mach)))

            max_n_c = span_len + 2 * c_idx
            nd = _ceil20_ub_lp(m, sum(d_list), max_n_c)
            nu = _ceil20_ub_lp(m, sum(u_list), max_n_c)
            need_vars[c_idx] = _witness_max3_ub_lp(m, nd, nu, nd + nu - L_var, 2 * max_n_c, 2 * max_n_c + span_len)

        shape_has_bool: list[tuple[int, int, object]] = [(0, 2, None)]
        for (w0, h0), b_list in shape_vars_Y.items():
            wm, hm = (w0, h0) if axis_is_Y else (h0, w0)
            if hm < 2 or wm > span_len or hm > other_len:
                continue
            hb = _bool_or_lp(m, b_list)
            shape_has_bool.append((wm, hm, hb))

        for wm, hm, hb in shape_has_bool:
            v_sh = m.new_bool_var("")
            if hb is not None:
                m.add(v_sh <= hb)
            bad_c = {}
            req_rhs = max(0, span_len + delta - wm)
            for c_idx in range(1, other_len):
                req_c = max(0, req_rhs - fixed_blk[c_idx])
                bc = m.new_bool_var("")
                m.add(need_vars[c_idx] >= req_c * bc)
                bad_c[c_idx] = bc
            for y0 in range(0, other_len - hm + 1):
                m.add(sum(bad_c[c_idx] for c_idx in range(y0 + 1, y0 + hm)) >= v_sh)
            viol_clauses.append(v_sh)

    encode_axis_violations(W, H, "上", "左", "右", L_Y, True)
    encode_axis_violations(H, W, "左", "上", "下", L_X, False)

    if viol_clauses:
        m.add(sum(viol_clauses) >= 1)
    else:
        imp = m.new_bool_var("")
        m.add(imp == 1)
        m.add(imp == 0)


def _run_xiaoge_gate4_and_gate6() -> None:
    from 扫 import 块
    from 小格 import 小格, 自核

    print("=== C10 第 4A 关：小格.py 全自由边界穷尽搜反例（专带=False, 满载=False, 禁桥=False） ===")
    configs_4a = [
        (2, 2, "", {}, "不管", ()),
        (3, 2, "", {}, "不管", ()),
        (2, 2, "", {"精炼炉:蓝铁块": 0}, "不管", ()),
        (3, 3, "左", {"精炼炉:蓝铁块": 0}, "不管", ((1, 0, 1, 2),)),
        (3, 3, "", {"精炼炉:蓝铁块": 1}, "不管", ()),
        (4, 3, "右", {"精炼炉:钢块": 1}, "不管", ()),
        (4, 3, "左", {"粉碎机:砂叶粉末": 1}, "不管", ()),
        (5, 3, "", {"精炼炉:蓝铁块": 1}, "自供", ()),
        (5, 5, "上", {"种植机:砂叶": 1}, "不管", ()),
        (6, 4, "", {"研磨机:致密蓝铁粉末": 1}, "不管", ()),
        (7, 4, "右", {"封装机:高容谷地电池": 1}, "不管", ()),
    ]
    for W, H, wall, specs, sup, fix in configs_4a:
        z = 小格(W, H, 墙=wall, 型=specs, 供=sup, 专带=False, 满载=False, 固定=fix, 禁桥=False)
        for sp, cnt in specs.items():
            if cnt > 0:
                z.m.add(z.台(sp) >= cnt)
        _add_c10_violation_to_xiaoge(z, fixed_rects=fix, delta=1)
        r = z.解(秒=25, 核=4, 省=False)
        assert r == "无解", f"C10 第 4A 关发现反例或超时: {(W, H, wall, specs, sup, fix)} -> {z.态}"
        print(f"  [PASS] {W}x{H} 墙={wall!r} 型={specs} 供={sup!r} 固定={fix} 混带+桥+自由流量 -> INFEASIBLE ({z.秒:.2f}s)")

    print("\n=== C10 第 4B 关：4×15两炉缩小版 (4×8 两炉) 在小格.py 专带=False 混带+桥全放开下直接验证无解 ===")
    z_dead = 小格(
        4, 8, 墙="右",
        型={"精炼炉:钢块": 2, "粉碎机:源石粉末": 0, "种植机:砂叶": 0},
        供="不管", 专带=False, 满载=True, 禁桥=False,
    )
    z_dead.m.add(z_dead.台("精炼炉:钢块") == 2)
    z_dead.m.add(z_dead.过量("上", "出", "源矿") == 28)
    z_dead.m.add(z_dead.过量("下", "进", "源矿") == 20)
    z_dead.m.add(z_dead.过量("左", "进", "源矿") == 8)
    z_dead.m.add(z_dead.过量("上", "进", "砂叶种子") == 15)
    z_dead.m.add(z_dead.过量("下", "进", "砂叶种子") == 5)
    z_dead.m.add(z_dead.过量("左", "出", "砂叶种子") == 20)
    # 砂叶种子左出口限定在单条左出格边上（与 4×15两炉 题面单条 20 口一致）
    z_dead.m.add(z_dead.过("左", "出", "砂叶种子") == 1)
    z_dead.m.add(z_dead.过量("左", "进", "致密蓝铁粉末") == 40)
    z_dead.m.add(z_dead.过量("左", "出", "钢块") == 40)
    r_dead = z_dead.解(秒=20, 核=4, 省=False)
    assert r_dead == "无解", f"4x8 两炉混带应当无解，实际: {z_dead.态}"
    print(f"  [PASS] 4x8 两炉（专带=False 混带+桥全放开，种子单条左出口 20）-> 小格穷尽证明 INFEASIBLE ({z_dead.秒:.2f}s)")

    print("\n=== C10 第 6 关：收紧一格（右端容量 W 或 H 减 1），小格.py 立刻给出自核合法紧取等图 ===")
    tight_cases = [
        ("4x4 精炼炉+混带残余颈 W-w=1 紧取等", 4, 4, "右", {"精炼炉:钢块": 1, "粉碎机:源石粉末": 0}, True),
        ("7x4 横放 6x4 封装机残余颈 W-w=1 紧取等", 7, 4, "右", {"封装机:高容谷地电池": 1, "粉碎机:源石粉末": 0}, True),
        ("4x3 跨窗直穿双向桥 L_Y=1 紧取等", 4, 3, "", {"精炼炉:蓝铁块": 1, "粉碎机:源石粉末": 0}, False),
    ]
    for label, W, H, wall, specs, must_pass in tight_cases:
        z = 小格(W, H, 墙=wall, 型=specs, 供="不管", 专带=False, 满载=True, 禁桥=False)
        for sp, cnt in specs.items():
            if cnt > 0:
                z.m.add(z.台(sp) == cnt)
        if must_pass:
            z.m.add(z.过量("下", "进", "源矿") == 20)
            z.m.add(z.过量("上", "出", "源矿") == 20)
        else:
            # 强制出现上<->下双向直穿桥（L_Y == 1）：源矿上->下，源石粉末下->上，同时 3x3 精炼炉经桥横槽右出蓝铁块
            z.m.add(z.过量("上", "进", "源矿") == 20)
            z.m.add(z.过量("下", "出", "源矿") == 20)
            z.m.add(z.过量("下", "进", "源石粉末") == 20)
            z.m.add(z.过量("上", "出", "源石粉末") == 20)
            z.m.add(z.过量("左", "进", "蓝铁矿") == 20)
            z.m.add(z.过量("右", "出", "蓝铁块") == 20)
        _add_c10_violation_to_xiaoge(z, fixed_rects=(), delta=0)
        r = z.解(秒=20, 核=4, 省=True)
        assert isinstance(r, dict) and 自核(r) == [], f"{label} 第 6 关失败: {z.态}"
        sl = 式(块(r))
        assert abs(sl) < 1e-9, f"{label} 期望原式余量 0，实际 {sl}"
        print(f"  [PASS] {label}: {z.秒:.2f}s 给出紧取等图（原式余量={sl:g}，收紧 1 格余量=-1，自核零错）：")
        print("\n".join("    " + ln for ln in 块(r).画().splitlines()))


if __name__ == "__main__":
    _run_xiaoge_gate4_and_gate6()
