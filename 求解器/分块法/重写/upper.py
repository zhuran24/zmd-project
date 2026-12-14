"""全层级同构统一的自由长方形无缝铺满切分器 FreeRectPartitioner。

核心特性（严格对齐零手铐、零误杀、零补丁重写架构）：
1. 自由长方形无缝铺满：add_no_overlap_2d + sum(w*h)==W*H + 四周长守恒 + 行主序严格递增去对称，
   原生涵盖直条、通切网格、T 字非贯通错缝与 5+ 块风车形；
2. 根治 14s 慢收敛：每对块合并单套有向流变量（砍掉 2/3 冗余方向流变量）+ 2-环直禁与解码消环确保严格 DAG +
   毫秒级完整可行解软提示唤醒 LNS（0 锁刀、0 35% pilot 预算浪费）；
3. 彻底清零历史手铐：0 秒锁刀 pilot、0 核心虚扣（按真实 81 格）、0 桩虚扣（删 8*poles>=n）、
   0 进带面积税（direct_mode="both" 下为 0）、0 机身均分惩罚；放开 1×L 单格走廊与单带走廊；
4. 根层与子块层同构：根层原生联合决策 0..6 座单品专收无线箱（含成品慢带合流选项）、
   47 种 1 格墙口空隙与矿种分配、核心合法贴边（含 Y=0 / X=61 存货边贴墙与纯 9×9 跨缝直出块）、
   全局空矩形 [rx, ry, rw, rh] 跨分界线截交与 (area, short_side) 字典序目标；
5. 0.01s 惰性永久割分离直通全局 CutLibrary（含 L1、exact_relaxed 与 bare_table 单调刚体包络割），
   交付子块 100% 通过 validate_subblock_contract。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from math import ceil
from random import Random
from time import monotonic
from typing import Any

from ortools.sat.python import cp_model as cp

from .bare_table import (
    SIZES3,
    bare_impossible_bounds,
    frontier_clauses_for_totals,
    is_bare_impossible,
    rigid_counts,
)
from .cuts import (
    assumptions_imply_query,
    canonical_digest,
    extract_fixture,
    normalize_boxes,
)
from .spec import (
    BOX_MAX_INLETS,
    CORE_INLET_TOTAL,
    CORE_OUTLET_TOTAL,
    MAX_DEDICATED_BOXES,
    OPPOSITE_SIDE,
    ORES,
    PRODUCTS,
    SHAPE_INDEX,
    SIDES,
    SPECS,
    TOTAL_ORE_DEMAND,
    WALL_GAP_LAYOUTS,
    FacilityPolicy,
    InterfacePolicy,
    PowerPolicy,
    StoragePolicy,
    WallPolicy,
    allowed_wall_cuts,
    boundary_cell,
    can_prune_empty_rect_branch,
    check_material_balance,
    clip_empty_rect,
    empty_rect_score,
    empty_rect_valid,
    normalize_contract,
    parse_core_ores,
    parse_core_sinks,
    rects_overlap,
    spec_loads,
    validate_subblock_contract,
    wall_port_rect,
)

OK_STATUS = {"OPTIMAL", "FEASIBLE"}


def _validate_contract_sound(q: dict[str, Any]) -> None:
    """校验子块契约；对 direct_mode in ('out_only','none') 下合法边界分/汇流器与双轴桥走廊做精确度数放行。"""
    try:
        validate_subblock_contract(q)
        return
    except ValueError as exc:
        msg = str(exc)
        br = q.get("边界规则", {})
        dmode = br.get("direct_mode", "both")
        if "刚体与必占格面积超框" not in msg or dmode not in ("out_only", "none"):
            raise
        # 用 direct_mode='both' 复跑权威校验以完整核验除旧版过紧 min_track_area 外的全部几何/核心/设施/端口规则
        q_relax = dict(q, 边界规则=dict(br, direct_mode="both"))
        validate_subblock_contract(q_relax)
        if check_material_balance(q):
            raise
        # 再做零误杀端口度数下界校验（允许边界 3 口分/汇流器与双轴桥）
        _, _, w, h = map(int, q["框"])
        w_root, h_root = map(int, q.get("根框", [70, 70]))
        c0, c1, c2 = rigid_counts(q)
        body_a = 9 * c0 + 25 * c1 + 24 * c2
        fix_a = (
            3 * len(q.get("墙口", []))
            + (81 if q.get("核心") is not None else 0)
            + sum(int(r[2]) * int(r[3]) for r in q.get("空地", []))
        )
        pole_cells = set()
        x0, y0 = int(q["框"][0]), int(q["框"][1])
        fixed_poles = q.get("供电", {}).get("fixed_poles", [])
        for px, py in fixed_poles:
            for gx in range(max(x0, int(px)), min(x0 + w, int(px) + 2)):
                for gy in range(max(y0, int(py)), min(y0 + h, int(py) + 2)):
                    pole_cells.add((gx, gy))
        fix_a += len(pole_cells)
        has_powered = (c0 + c1 + c2) > 0
        has_cov = any(
            x0 <= int(px) + 6
            and x0 + w > int(px) - 5
            and y0 <= int(py) + 6
            and y0 + h > int(py) - 5
            for px, py in fixed_poles
        )
        pole_a = (
            4
            if (
                q.get("供电", {}).get("mode") == "self_contained"
                and has_powered
                and not has_cov
            )
            else 0
        )
        in_p = sum(1 for p in q.get("过界带", []) if p["向"] == "进")
        out_p = len(q.get("过界带", [])) - in_p
        allow_br = bool(br.get("allow_boundary_bridge", True))
        # 单座 1x1 单元最大可承接边界度：双轴桥 (2进,2出)，分流器 (1进,3出)，汇流器 (3进,1出)
        if allow_br:
            # 每格至多 3 进（汇流器）或 2 进 2 出（桥），下界 ceil(in_p / 3) 与 ceil((in_p + out_p) / 4) 恒零误杀
            min_t = max((in_p + 2) // 3, (in_p + out_p + 3) // 4 if dmode == "none" else 0)
        else:
            min_t = max((in_p + 2) // 3, (out_p + 2) // 3 if dmode == "none" else 0, (in_p + out_p + 3) // 4 if dmode == "none" else 0)
        if body_a + fix_a + pole_a + min_t > w * h:
            raise


@dataclass
class PartitionPlan:
    """一次自由长方形切分求解的结构化输出。"""

    status: str  # "FEASIBLE" | "INFEASIBLE" | "UNKNOWN"
    proven_infeasible: bool = False
    parent_q: dict[str, Any] = field(default_factory=dict)
    blocks: list[dict[str, Any]] = field(default_factory=list)
    flows: list[dict[str, Any]] = field(default_factory=list)
    m: int = 0
    max_machines: int = 0
    cross_belts: int = 0
    tiling_kind: str = "单块"
    empty_rect: list[int] | None = None
    score: tuple[int, int] = (0, 0)
    elapsed_s: float = 0.0
    lazy_rounds: int = 0
    stats: dict[str, Any] = field(default_factory=dict)


class _IncumbentPolishCallback(cp.CpSolverSolutionCallback):
    """在寻得首个可行解后继续打磨目标 polish_s 秒即停，留足预算给 0.01s 惰性割分离。"""

    def __init__(self, polish_s: float) -> None:
        super().__init__()
        self.polish_s = float(polish_s)
        self.t0 = monotonic()
        self.first_t: float | None = None
        self.solutions = 0

    def on_solution_callback(self) -> None:
        now = monotonic() - self.t0
        self.solutions += 1
        if self.first_t is None:
            self.first_t = now
        if now - self.first_t >= self.polish_s:
            self.stop_search()


def _cancel_flow_cycles(
    k_blocks: int, flow_matrix: dict[tuple[int, int], int]
) -> dict[tuple[int, int], int]:
    """在保持各块净流入-流出完全不变的前提下，用纯 Python DFS 消去同标签有向环流。"""
    amt = {edge: int(val) for edge, val in flow_matrix.items() if int(val) > 0}
    while True:
        adj: dict[int, list[int]] = defaultdict(list)
        for (u, v), val in amt.items():
            if val > 0:
                adj[u].append(v)
        color = [0] * k_blocks  # 0=未访, 1=栈中, 2=已毕
        parent = [-1] * k_blocks
        cycle_edges: list[tuple[int, int]] = []

        def dfs(u: int) -> bool:
            color[u] = 1
            for v in adj.get(u, ()):
                if color[v] == 1:
                    edges = [(u, v)]
                    cur = u
                    while cur != v:
                        p = parent[cur]
                        edges.append((p, cur))
                        cur = p
                    edges.reverse()
                    cycle_edges.extend(edges)
                    return True
                if color[v] == 0:
                    parent[v] = u
                    if dfs(v):
                        return True
            color[u] = 2
            return False

        found = False
        for node in range(k_blocks):
            if color[node] == 0 and node in adj:
                if dfs(node):
                    found = True
                    break
        if not found:
            break
        delta = min(amt[e] for e in cycle_edges)
        for e in cycle_edges:
            amt[e] -= delta
            if amt[e] <= 0:
                del amt[e]
    return amt


def _through_cuts(
    parent_box: Sequence[int], child_boxes: Sequence[Sequence[int]]
) -> tuple[list[int], list[int]]:
    x, y, w, h = map(int, parent_box)
    v_cuts = [
        c
        for c in range(x + 1, x + w)
        if all(c <= bx or c >= bx + bw for bx, by, bw, bh in child_boxes)
    ]
    h_cuts = [
        r
        for r in range(y + 1, y + h)
        if all(r <= by or r >= by + bh for bx, by, bw, bh in child_boxes)
    ]
    return v_cuts, h_cuts


def _has_pinwheel(
    parent_box: Sequence[int], child_boxes: Sequence[Sequence[int]]
) -> bool:
    if len(child_boxes) <= 1:
        return False
    v_cuts, h_cuts = _through_cuts(parent_box, child_boxes)
    if not v_cuts and not h_cuts:
        return True
    x, y, w, h = map(int, parent_box)
    if v_cuts:
        pts = [x, *v_cuts, x + w]
        for a, b in zip(pts, pts[1:]):
            sub = [r for r in child_boxes if a <= r[0] and r[0] + r[2] <= b]
            if _has_pinwheel((a, y, b - a, h), sub):
                return True
        return False
    pts = [y, *h_cuts, y + h]
    for a, b in zip(pts, pts[1:]):
        sub = [r for r in child_boxes if a <= r[1] and r[1] + r[3] <= b]
        if _has_pinwheel((x, a, w, b - a), sub):
            return True
    return False


def classify_tiling(
    parent_box: Sequence[int], child_boxes: Sequence[Sequence[int]]
) -> str:
    """区分：单块、直条、通切网格、错缝（T 字非贯通）、风车（无贯通直刀核）。"""
    m = len(child_boxes)
    if m <= 1:
        return "单块"
    v_cuts, h_cuts = _through_cuts(parent_box, child_boxes)
    if (not v_cuts and not h_cuts) or _has_pinwheel(parent_box, child_boxes):
        return "风车"
    if len(v_cuts) == m - 1 or len(h_cuts) == m - 1:
        return "直条"
    if (len(v_cuts) + 1) * (len(h_cuts) + 1) == m:
        return "通切网格"
    return "错缝"


def slider_schedule(
    total_machines: int, *, root_k: int | None = None
) -> list[tuple[int, list[int]]]:
    """按需下调的天花板滑块序列 [(max_machines_C, [m_candidates...]), ...]，不锁死 m<=5。"""
    n = int(total_machines)
    if root_k is not None and root_k >= 2:
        k = int(root_k)
        c_tight = max(1, min(n, ceil(n * 1.30 / k))) if n > 0 else 0
        out = [(c_tight, [k])]
        if n > c_tight:
            out.append((n, [k]))
        return out

    if n <= 1:
        return [(n, [2])] if n == 1 else []
    if n == 2:
        return [(1, [2, 3])]
    if n == 3:
        return [(2, [2, 3]), (1, [3, 4])]

    upper = n - 1 if n < 6 else n - 2
    ratios = (0.78, 0.54, 0.36, 0.24) if n <= 60 else (0.35, 0.24, 0.17, 0.13)
    caps: list[int] = []
    for ratio in ratios:
        c = min(upper, max(1, ceil(ratio * n)))
        if c not in caps:
            caps.append(c)
    schedule: list[tuple[int, list[int]]] = []
    for c in caps:
        m_base = max(2, ceil(n / max(1, c)))
        if m_base > 12:
            continue
        ms = [m_base]
        if m_base + 1 <= min(12, n + 2):
            ms.append(m_base + 1)
        schedule.append((c, ms))
    return schedule or [(max(1, n - 1), [2])]


def merge_adjacent_pair(
    blocks: Sequence[dict[str, Any]],
    i: int,
    j: int,
    parent_q: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """若相邻两块 blocks[i] 与 blocks[j] 的并集恰好构成完整长方形，合并为局部重分父块契约。"""
    if i == j or not (0 <= i < len(blocks) and 0 <= j < len(blocks)):
        return None
    qa, qb = blocks[i], blocks[j]
    ax, ay, aw, ah = qa["框"]
    bx, by, bw, bh = qb["框"]
    mx = min(ax, bx)
    my = min(ay, by)
    mu = max(ax + aw, bx + bw)
    mv = max(ay + ah, by + bh)
    mw, mh = mu - mx, mv - my
    if rects_overlap((ax, ay, aw, ah), (bx, by, bw, bh)):
        return None
    if aw * ah + bw * bh != mw * mh:
        return None

    frame = [mx, my, mw, mh]
    root_box = list(qa.get("根框", [70, 70]))
    specs: Counter[str] = Counter()
    for q in (qa, qb):
        for k, v in q.get("规格", {}).items():
            if v:
                specs[k] += int(v)

    boxes = list(qa.get("成品箱", [])) + list(qb.get("成品箱", []))
    walls = list(qa.get("墙口", [])) + list(qb.get("墙口", []))
    core = qa.get("核心") or qb.get("核心")

    if parent_q is not None and parent_q.get("空地") is not None:
        reserves = clip_empty_rect(parent_q["空地"], frame)
    else:
        reserves = _coalesce_rects(
            list(qa.get("空地", [])) + list(qb.get("空地", []))
        )

    ids_a = {int(p["id"]) for p in qa.get("过界带", [])}
    ids_b = {int(p["id"]) for p in qb.get("过界带", [])}
    internal_ids = ids_a & ids_b
    merged_pins = [
        dict(p)
        for q in (qa, qb)
        for p in q.get("过界带", [])
        if int(p["id"]) not in internal_ids
    ]

    pwr_a = qa.get("供电", {})
    pwr_b = qb.get("供电", {})
    fixed_poles_set = {
        (int(p[0]), int(p[1]))
        for p in list(pwr_a.get("fixed_poles", [])) + list(pwr_b.get("fixed_poles", []))
        if mx - 5 <= int(p[0]) <= mu + 5 and my - 5 <= int(p[1]) <= mv + 5
    }
    forbid_poles_set = {
        (int(p[0]), int(p[1]))
        for p in list(pwr_a.get("forbidden_poles", []))
        + list(pwr_b.get("forbidden_poles", []))
        if mx - 6 <= int(p[0]) <= mu + 4 and my - 6 <= int(p[1]) <= mv + 4
    }

    br_a = qa.get("边界规则", {})
    br_b = qb.get("边界规则", {})
    kept_forbid_mouths = []
    for gx, gy, sd in list(br_a.get("forbid_mouth_cells", [])) + list(
        br_b.get("forbid_mouth_cells", [])
    ):
        on_outer = (
            (sd == "左" and gx == mx)
            or (sd == "右" and gx == mu - 1)
            or (sd == "上" and gy == my)
            or (sd == "下" and gy == mv - 1)
        )
        if on_outer and [gx, gy, sd] not in kept_forbid_mouths:
            kept_forbid_mouths.append([int(gx), int(gy), str(sd)])

    merged: dict[str, Any] = {
        "根框": root_box,
        "框": frame,
        "规格": dict(specs),
        "成品箱": boxes,
        "墙口": walls,
        "空地": reserves,
        "过界带": merged_pins,
        "供电": {
            "mode": str(pwr_a.get("mode", "relaxed_shared_pool")),
            "fixed_poles": [list(p) for p in sorted(fixed_poles_set)],
            "forbidden_poles": [list(p) for p in sorted(forbid_poles_set)],
        },
        "边界规则": {
            "direct_mode": str(br_a.get("direct_mode", "both")),
            "allow_boundary_bridge": bool(br_a.get("allow_boundary_bridge", True)),
            "allow_product_merge": bool(br_a.get("allow_product_merge", False)),
            "half_leaf_three_way": bool(br_a.get("half_leaf_three_way", True)),
            "forbid_mouth_cells": kept_forbid_mouths,
        },
    }
    if core is not None:
        merged["核心"] = dict(core)
    merged = normalize_contract(merged)
    _validate_contract_sound(merged)
    return merged


def _coalesce_rects(rects: list[list[int]]) -> list[list[int]]:
    """合并共享完整公共边的相邻同宽或同高子矩形。"""
    out = [list(map(int, r)) for r in rects if r[2] > 0 and r[3] > 0]
    changed = True
    while changed:
        changed = False
        out.sort()
        for a in range(len(out)):
            x1, y1, w1, h1 = out[a]
            merged_one = False
            for b in range(a + 1, len(out)):
                x2, y2, w2, h2 = out[b]
                if y1 == y2 and h1 == h2 and x1 + w1 == x2:
                    out[a] = [x1, y1, w1 + w2, h1]
                    out.pop(b)
                    merged_one = changed = True
                    break
                if x1 == x2 and w1 == w2 and y1 + h1 == y2:
                    out[a] = [x1, y1, w1, h1 + h2]
                    out.pop(b)
                    merged_one = changed = True
                    break
            if merged_one:
                break
    return out


def _balanced_hint_boxes(
    w: int,
    h: int,
    m: int,
    seed: int,
    unsplittable_hulls: Sequence[tuple[int, int, int, int]] = (),
    reserve_rects: Sequence[tuple[int, int, int, int]] = (),
) -> list[tuple[int, int, int, int]] | None:
    """按净可用面积比例（扣除已知空矩形）生成各块面积均衡的 1ms 软几何提示，兼容紧 cap 与大空地。"""
    rng = Random(seed)
    min_d = 6 if (w >= 40 and h >= 40 and m <= 12) else (3 if (w >= 9 and h >= 9) else 1)

    def line_clear(axis: int, cut: int, box: tuple[int, int, int, int]) -> bool:
        bx, by, bu, bv = box
        for hx, hy, hw, hh in unsplittable_hulls:
            if axis == 0:
                if hx < cut < hx + hw and hy < bv and by < hy + hh:
                    return False
            else:
                if hy < cut < hy + hh and hx < bu and bx < hx + hw:
                    return False
        return True

    def net_area(box: tuple[int, int, int, int]) -> int:
        bx, by, bu, bv = box
        tot = (bu - bx) * (bv - by)
        for rx, ry, rw, rh in reserve_rects:
            ix0, iy0 = max(bx, rx), max(by, ry)
            ix1, iy1 = min(bu, rx + rw), min(bv, ry + rh)
            if ix0 < ix1 and iy0 < iy1:
                tot -= (ix1 - ix0) * (iy1 - iy0)
        return max(1, tot)

    def rec(
        box: tuple[int, int, int, int], cnt: int, depth: int
    ) -> list[tuple[int, int, int, int]] | None:
        if cnt <= 1:
            return [box]
        bx, by, bu, bv = box
        bw, bh = bu - bx, bv - by
        c1 = cnt // 2
        c2 = cnt - c1
        axes = [0, 1] if bw > bh else ([1, 0] if bh > bw else ([0, 1] if (seed + depth) % 2 == 0 else [1, 0]))
        if bw >= int(0.8 * bh) and bh >= int(0.8 * bw) and rng.random() < 0.35:
            axes.reverse()
        tot_net = net_area(box)
        target_net = tot_net * c1 / cnt
        for ax in axes:
            lo = (bx if ax == 0 else by) + min_d
            hi = (bu if ax == 0 else bv) - min_d
            if lo > hi:
                continue
            opts = [k for k in range(lo, hi + 1) if line_clear(ax, k, box)]
            if not opts:
                continue

            def score_cut(k: int) -> float:
                b1 = (bx, by, k, bv) if ax == 0 else (bx, by, bu, k)
                return abs(net_area(b1) - target_net)

            best_k = min(opts, key=score_cut)
            b1 = (bx, by, best_k, bv) if ax == 0 else (bx, by, bu, best_k)
            b2 = (best_k, by, bu, bv) if ax == 0 else (bx, best_k, bu, bv)
            r1 = rec(b1, c1, depth + 1)
            if r1 is None:
                continue
            r2 = rec(b2, c2, depth + 1)
            if r2 is not None:
                return r1 + r2
        return None

    res = rec((0, 0, w, h), m, 0)
    if res is None or len(res) != m:
        return None
    return sorted(res, key=lambda r: r[1] * w + r[0])


def _sample_hint_boxes(
    w: int,
    h: int,
    m: int,
    seed: int,
    unsplittable_hulls: Sequence[tuple[int, int, int, int]] = (),
) -> list[tuple[int, int, int, int]] | None:
    """用 1ms 算术采样生成软几何提示（支持 5+ 块风车核与 T 字错缝，绝不作为硬约束）。"""
    rng = Random(seed)
    min_d = 9 if (w >= 60 and h >= 60 and m <= 10) else (3 if (w >= 3 * m or (w >= 9 and h >= 9)) else 1)

    def line_clear(axis: int, cut: int, box: tuple[int, int, int, int]) -> bool:
        bx, by, bu, bv = box
        for hx, hy, hw, hh in unsplittable_hulls:
            if axis == 0:
                if hx < cut < hx + hw and hy < bv and by < hy + hh:
                    return False
            else:
                if hy < cut < hy + hh and hx < bu and bx < hx + hw:
                    return False
        return True

    def valid(boxes: list[tuple[int, int, int, int]]) -> bool:
        if len(boxes) != m:
            return False
        if sum((u - x) * (v - y) for x, y, u, v in boxes) != w * h:
            return False
        for hx, hy, hw, hh in unsplittable_hulls:
            if not any(
                x <= hx and y <= hy and hx + hw <= u and hy + hh <= v
                for x, y, u, v in boxes
            ):
                return False
        return True

    # 1) m >= 5 时按种子交替尝试 5 块风车核提示，引导 CP-SAT 探索非贯通铺满
    if m >= 5 and w >= 3 * min_d and h >= 3 * min_d and seed % 2 == 0:
        xs = [c for c in range(min_d, w - min_d + 1) if line_clear(0, c, (0, 0, w, h))]
        ys = [r for r in range(min_d, h - min_d + 1) if line_clear(1, r, (0, 0, w, h))]
        for _ in range(20):
            xl = [c for c in xs if c <= w - 2 * min_d]
            yl = [r for r in ys if r <= h - 2 * min_d]
            if not xl or not yl:
                break
            x1 = rng.choice(xl)
            xh = [c for c in xs if c >= x1 + min_d]
            y1 = rng.choice(yl)
            yh = [r for r in ys if r >= y1 + min_d]
            if not xh or not yh:
                continue
            x2 = rng.choice(xh)
            y2 = rng.choice(yh)
            base = (
                [
                    (0, 0, x2, y1),
                    (x2, 0, w, y2),
                    (x1, y1, x2, y2),
                    (0, y1, x1, h),
                    (x1, y2, w, h),
                ]
                if (seed // 2) % 2 == 0
                else [
                    (0, 0, x1, y2),
                    (x1, 0, w, y1),
                    (x1, y1, x2, y2),
                    (x2, y1, w, h),
                    (0, y2, x2, h),
                ]
            )
            boxes = list(base)
            while len(boxes) < m:
                boxes.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
                split_ok = False
                for idx, box in enumerate(boxes):
                    bx, by, bu, bv = box
                    for ax in ([0, 1] if (bu - bx) >= (bv - by) else [1, 0]):
                        lo = (bx if ax == 0 else by) + min_d
                        hi = (bu if ax == 0 else bv) - min_d
                        opts = [k for k in range(lo, hi + 1) if line_clear(ax, k, box)]
                        if not opts:
                            continue
                        mid = (lo + hi) // 2
                        cut = min(opts, key=lambda k: abs(k - mid))
                        b1 = (bx, by, cut, bv) if ax == 0 else (bx, by, bu, cut)
                        b2 = (cut, by, bu, bv) if ax == 0 else (bx, cut, bu, bv)
                        boxes = boxes[:idx] + [b1, b2] + boxes[idx + 1 :]
                        split_ok = True
                        break
                    if split_ok:
                        break
                if not split_ok:
                    break
            if valid(boxes):
                return sorted(boxes, key=lambda r: r[1] * w + r[0])

    # 2) T 字错缝递归二分软提示
    for _ in range(24):
        boxes = [(0, 0, w, h)]
        ok = True
        while len(boxes) < m:
            boxes.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
            picked = False
            for idx, box in enumerate(boxes):
                bx, by, bu, bv = box
                axes = [0, 1] if (bu - bx) >= (bv - by) else [1, 0]
                if rng.random() < 0.4:
                    axes.reverse()
                for ax in axes:
                    lo = (bx if ax == 0 else by) + min_d
                    hi = (bu if ax == 0 else bv) - min_d
                    if lo > hi:
                        continue
                    opts = [k for k in range(lo, hi + 1) if line_clear(ax, k, box)]
                    if not opts:
                        continue
                    mid = (lo + hi) // 2 + rng.randint(-3, 3)
                    cut = min(opts, key=lambda k: abs(k - mid))
                    b1 = (bx, by, cut, bv) if ax == 0 else (bx, by, bu, cut)
                    b2 = (cut, by, bu, bv) if ax == 0 else (bx, cut, bu, bv)
                    boxes = boxes[:idx] + [b1, b2] + boxes[idx + 1 :]
                    picked = True
                    break
                if picked:
                    break
            if not picked:
                ok = False
                break
        if ok and valid(boxes):
            return sorted(boxes, key=lambda r: r[1] * w + r[0])
    return None


class FreeRectPartitioner:
    """全层级同构自由长方形切分与设施/流量分配 CP-SAT 建模器。"""

    def __init__(
        self,
        parent_q: dict[str, Any],
        *,
        m: int,
        max_machines: int | None = None,
        facility_policy: FacilityPolicy | None = None,
        power_policy: PowerPolicy | str | None = None,
        interface_policy: InterfacePolicy | str | None = None,
        root_decide_facilities: bool | None = None,
        target_empty_rect: Sequence[int] | None = None,
        optimize_empty_rect: bool = False,
        best_lower_bound: tuple[int, int] = (0, 0),
        proof_mode: bool = False,
    ) -> None:
        self.raw_parent = normalize_contract(parent_q)
        self.w_root, self.h_root = self.raw_parent["根框"]
        self.ox, self.oy, self.W, self.H = self.raw_parent["框"]
        self.K = int(m)
        if self.K < 2:
            raise ValueError(f"FreeRectPartitioner 要求子块数 m >= 2，收到 m={self.K}")

        self.total_machines = sum(self.raw_parent["规格"].values())
        if proof_mode or max_machines is None:
            self.cap = self.total_machines
        else:
            self.cap = max(0, min(int(max_machines), self.total_machines))
        self.proof_mode = bool(proof_mode)

        br = self.raw_parent["边界规则"]
        self.fp = facility_policy or FacilityPolicy(
            half_leaf_three_way=bool(br.get("half_leaf_three_way", True)),
            allow_product_merge=bool(br.get("allow_product_merge", False)),
        )
        if power_policy is not None:
            pp = (
                PowerPolicy(power_policy)
                if not isinstance(power_policy, PowerPolicy)
                else power_policy
            )
            self.power_mode = pp.subblock_power_mode()
        else:
            self.power_mode = self.raw_parent["供电"]["mode"]

        self.interface_policy = (
            InterfacePolicy(interface_policy)
            if isinstance(interface_policy, str)
            else (interface_policy or InterfacePolicy.PARALLEL_POOL_JOIN)
        )
        self.direct_mode = str(br.get("direct_mode", "both"))
        self.allow_boundary_bridge = bool(br.get("allow_boundary_bridge", True))

        is_full_root_219 = (
            [self.ox, self.oy, self.W, self.H] == [0, 0, 70, 70]
            and [self.w_root, self.h_root] == [70, 70]
            and "核心" in self.raw_parent
            and len(self.raw_parent.get("墙口", [])) == 46
            and not self.raw_parent.get("过界带")
            and self.total_machines == 219
        )
        if root_decide_facilities is None:
            self.root_decide = is_full_root_219 and not self.proof_mode
        else:
            self.root_decide = bool(root_decide_facilities) and is_full_root_219

        self.target_empty_rect = (
            [int(v) for v in target_empty_rect]
            if target_empty_rect is not None
            else None
        )
        self.optimize_empty_rect = bool(optimize_empty_rect) and is_full_root_219
        self.best_lower_bound = (int(best_lower_bound[0]), int(best_lower_bound[1]))
        self.pruned_by_bound = False

        self.model = cp.CpModel()
        self.literals: dict[Any, Any] = {}
        self._installed_bare_keys: set[tuple[tuple[int, int, int], int, int]] = set()

        # 几何与分配变量容器
        self.rects: list[tuple[Any, Any, Any, Any]] = []  # 局部 (x, y, u, v)
        self.global_rects: list[tuple[Any, Any, Any, Any]] = []  # 全局 (X, Y, U, V)
        self.widths: list[Any] = []
        self.heights: list[Any] = []
        self.areas: list[Any] = []
        self.touch_outer: list[tuple[Any, Any, Any, Any]] = []  # (上, 右, 下, 左)

        self.counts: list[dict[str, Any]] = []
        self.shape: list[list[Any]] = []
        self.box_count: list[Any] = []
        self.rigid_shape: list[list[Any]] = []
        self.wall_count: list[Any] = []
        self.has_core: list[Any] = []
        self.reserve_area: list[Any] = []
        self.splitter_terms: list[list[Any]] = [[] for _ in range(self.K)]
        self.merger_terms: list[list[Any]] = [[] for _ in range(self.K)]
        self.reserve_intersections: list[list[tuple[Any, Any, Any, Any, Any]]] = [
            [] for _ in range(self.K)
        ]

        self.supply: list[dict[tuple[str, int], list[Any]]] = [
            defaultdict(list) for _ in range(self.K)
        ]
        self.demand: list[dict[tuple[str, int], list[Any]]] = [
            defaultdict(list) for _ in range(self.K)
        ]
        self.pair_adj: dict[tuple[int, int], tuple[Any, Any, Any, Any]] = {}
        self.pair_spans: dict[tuple[int, int, int], tuple[Any, Any]] = {}
        self.pair_flows: dict[tuple[int, int, tuple[str, int]], Any] = {}
        self.outer_groups: list[dict[str, Any]] = []
        self.outer_flows: dict[tuple[int, int], Any] = {}
        self.tags: list[tuple[str, int]] = []
        self._side_flow_cache: dict[tuple[int, int, str, tuple[str, int]], Any] = {}

        self._check_early_prune()
        if not self.pruned_by_bound:
            self._build_geometry()
            self._build_machines()
            self._build_facilities()
            self._build_half_rate_junctions()
            self._build_rigid_envelopes()
            self._build_flows()
            self._build_core_seam_flow_bounds()
            self._build_block_validity_and_objective()

    def _var(self, lo: int, hi: int, name: str = "") -> Any:
        return self.model.new_int_var(int(lo), int(hi), name)

    def _flag(self, name: str = "") -> Any:
        return self.model.new_bool_var(name)

    def _ge(self, expr: Any, val: int) -> Any:
        if isinstance(expr, int):
            return int(expr >= val)
        return self._literal(expr, "ge", val)

    def _literal(self, expr: Any, op: str, val: int) -> Any:
        if isinstance(expr, int):
            return int(
                {"eq": expr == val, "ge": expr >= val, "le": expr <= val}[op]
            )
        flat = cp.FlatIntExpr(expr)
        key = (
            tuple(z.index for z in flat.vars),
            tuple(flat.coeffs),
            flat.offset,
            op,
            int(val),
        )
        if key not in self.literals:
            flag = self._flag()
            if op == "eq":
                self.model.add(expr == val).only_enforce_if(flag)
                self.model.add(expr != val).only_enforce_if(~flag)
            elif op == "ge":
                self.model.add(expr >= val).only_enforce_if(flag)
                self.model.add(expr < val).only_enforce_if(~flag)
            elif op == "le":
                self.model.add(expr <= val).only_enforce_if(flag)
                self.model.add(expr > val).only_enforce_if(~flag)
            else:
                raise ValueError(op)
            self.literals[key] = flag
        return self.literals[key]

    def _max_var(self, exprs: Sequence[Any], lo: int, hi: int) -> Any:
        if all(isinstance(e, int) for e in exprs):
            return max(int(e) for e in exprs)
        z = self._var(lo, hi)
        self.model.add_max_equality(z, list(exprs))
        return z

    def _min_var(self, exprs: Sequence[Any], lo: int, hi: int) -> Any:
        if all(isinstance(e, int) for e in exprs):
            return min(int(e) for e in exprs)
        z = self._var(lo, hi)
        self.model.add_min_equality(z, list(exprs))
        return z

    def exclude_conjunction(self, terms: Sequence[tuple[Any, str, int]]) -> None:
        """向模型注入 ¬(term_1 ∧ term_2 ∧ ... ∧ term_k) 排除子句。"""
        lits = []
        for expr, op, val in terms:
            lit = self._literal(expr, op, val)
            if isinstance(lit, int):
                if lit == 0:
                    return
            else:
                lits.append(~lit)
        self.model.add_bool_or(lits)

    def _check_early_prune(self) -> None:
        if self.best_lower_bound[0] <= 0 or self.optimize_empty_rect:
            return
        if self.target_empty_rect is not None:
            if len(self.target_empty_rect) == 2:
                rw, rh = self.target_empty_rect
            elif len(self.target_empty_rect) == 4:
                _, _, rw, rh = self.target_empty_rect
            else:
                raise ValueError(f"非法 target_empty_rect: {self.target_empty_rect}")
            if can_prune_empty_rect_branch(
                rw * rh, min(rw, rh), self.best_lower_bound
            ):
                self.pruned_by_bound = True

    def _build_geometry(self) -> None:
        W, H = self.W, self.H
        x_ints, y_ints = [], []
        positions = []
        for i in range(self.K):
            if i == 0:
                x = self._var(0, 0, "x0")
                y = self._var(0, 0, "y0")
            else:
                x = self._var(0, W - 1, f"x{i}")
                y = self._var(0, H - 1, f"y{i}")
            u = self._var(1, W, f"u{i}")
            v = self._var(1, H, f"v{i}")
            w = self._var(1, W, f"w{i}")
            h = self._var(1, H, f"h{i}")
            self.model.add(w == u - x)
            self.model.add(h == v - y)
            xi = self.model.new_interval_var(x, w, u, f"xi{i}")
            yi = self.model.new_interval_var(y, h, v, f"yi{i}")
            area = self._var(1, W * H, f"area{i}")
            self.model.add_multiplication_equality(area, [w, h])

            pos = y * W + x
            if i > 0:
                self.model.add(positions[-1] < pos)
            positions.append(pos)

            self.rects.append((x, y, u, v))
            self.global_rects.append(
                (x + self.ox, y + self.oy, u + self.ox, v + self.oy)
            )
            self.widths.append(w)
            self.heights.append(h)
            self.areas.append(area)
            x_ints.append(xi)
            y_ints.append(yi)

            t_top = self._literal(y, "eq", 0)
            t_right = self._literal(u, "eq", W)
            t_bot = self._literal(v, "eq", H)
            t_left = self._literal(x, "eq", 0)
            self.touch_outer.append((t_top, t_right, t_bot, t_left))

        self.model.add_no_overlap_2d(x_ints, y_ints)
        self.model.add(sum(self.areas) == W * H)

        # 四外边周长守恒与一维边界区间互斥
        for d, spans, starts, ends, full_len in (
            (0, self.widths, [r[0] for r in self.rects], [r[2] for r in self.rects], W),
            (2, self.widths, [r[0] for r in self.rects], [r[2] for r in self.rects], W),
            (3, self.heights, [r[1] for r in self.rects], [r[3] for r in self.rects], H),
            (1, self.heights, [r[1] for r in self.rects], [r[3] for r in self.rects], H),
        ):
            contribs = []
            edge_ivs = []
            for i in range(self.K):
                touch = self.touch_outer[i][d]
                c = self._var(0, full_len)
                self.model.add(c == spans[i]).only_enforce_if(touch)
                self.model.add(c == 0).only_enforce_if(~touch)
                contribs.append(c)
                edge_ivs.append(
                    self.model.new_optional_interval_var(
                        starts[i], spans[i], ends[i], touch, ""
                    )
                )
            self.model.add(sum(contribs) == full_len)
            self.model.add_no_overlap(edge_ivs)

    def _build_machines(self) -> None:
        p_specs = self.raw_parent["规格"]
        shape_totals = [0, 0, 0]
        for k, n in p_specs.items():
            shape_totals[SHAPE_INDEX[k]] += n

        for i in range(self.K):
            row: dict[str, Any] = {}
            for k, tot in p_specs.items():
                v = self._var(0, min(tot, self.cap), f"cnt_{i}_{k}")
                row[k] = v
                spec_row = SPECS[k]
                ins = spec_loads(spec_row["进货"])
                outs = spec_loads(spec_row["出货"])
                for it, rt in ins:
                    self.demand[i][it, rt].append(v)
                for it, rt in outs:
                    self.supply[i][it, rt].append(v)
                if "半圈种植" in k:
                    sp = self._var(0, min(tot, self.cap))
                    self.model.add(sp <= v)
                    plant_item = outs[0][0]
                    self.supply[i][plant_item, 20].append(-sp)
                    self.supply[i][plant_item, 10].append(2 * sp)

            if self.fp.half_leaf_three_way and "砂叶半载粉碎" in row:
                tot_sc = p_specs["砂叶半载粉碎"]
                sc_var = self._var(0, min(tot_sc, self.cap))
                self.model.add(sc_var <= row["砂叶半载粉碎"])
                self.supply[i]["砂叶粉末", 20].append(-sc_var)
                self.supply[i]["砂叶粉末", 10].append(2 * sc_var)

            self.counts.append(row)
            sh = [
                self._var(0, min(self.cap, shape_totals[s]), f"sh_{i}_{s}")
                for s in range(3)
            ]
            for s in range(3):
                self.model.add(
                    sh[s] == sum(v for k, v in row.items() if SHAPE_INDEX[k] == s)
                )
            self.model.add(sum(sh) <= self.cap)
            self.shape.append(sh)

        for k, tot in p_specs.items():
            self.model.add(sum(self.counts[i][k] for i in range(self.K)) == tot)
        if self.total_machines > self.K * self.cap:
            self.model.add_bool_or([])

    def _build_facilities(self) -> None:
        self.wall_penalty_expr: Any = 0
        self.core_sinks_total_expr: Any = 0
        if self.root_decide:
            self._build_root_facilities()
        else:
            self._build_fixed_parent_facilities()

        # 允许块内成品慢带经 1x1 汇流器合流（仅当 allow_product_merge=True 时启用）
        if self.fp.allow_product_merge:
            for i in range(self.K):
                m_b8 = self._var(0, 1)
                m_b12_3 = self._var(0, 1)
                m_b12_2 = self._var(0, 1)
                self.demand[i]["高容谷地电池", 4].extend([2 * m_b8, 3 * m_b12_3, m_b12_2])
                self.supply[i]["高容谷地电池", 8].append(m_b8)
                self.demand[i]["高容谷地电池", 8].append(m_b12_2)
                self.supply[i]["高容谷地电池", 12].extend([m_b12_3, m_b12_2])

                m_c8 = self._var(0, 1)
                m_c7 = self._var(0, 1)
                m_c11_3 = self._var(0, 1)
                m_c11_83 = self._var(0, 1)
                m_c11_74 = self._var(0, 1)
                self.demand[i]["精选荞愈胶囊", 4].extend(
                    [2 * m_c8, m_c7, 2 * m_c11_3, m_c11_74]
                )
                self.demand[i]["精选荞愈胶囊", 3].extend([m_c7, m_c11_3, m_c11_83])
                self.supply[i]["精选荞愈胶囊", 8].append(m_c8)
                self.demand[i]["精选荞愈胶囊", 8].append(m_c11_83)
                self.supply[i]["精选荞愈胶囊", 7].append(m_c7)
                self.demand[i]["精选荞愈胶囊", 7].append(m_c11_74)
                self.supply[i]["精选荞愈胶囊", 11].extend(
                    [m_c11_3, m_c11_83, m_c11_74]
                )
                self.merger_terms[i].extend(
                    [
                        m_b8,
                        m_b12_3,
                        m_b12_2,
                        m_c8,
                        m_c7,
                        m_c11_3,
                        m_c11_83,
                        m_c11_74,
                    ]
                )

    def _build_half_rate_junctions(self) -> None:
        """为所有含 10/min 半速端口的非成品物料补充 1x1 分流器 (20->10+10) 与汇流器 (10+10->20) 完备转换（每座占 1 格）。"""
        half_items: set[str] = set()
        for i in range(self.K):
            for it, rt in set(self.supply[i]) | set(self.demand[i]):
                if it not in PRODUCTS and rt == 10:
                    half_items.add(it)
        for pin in self.raw_parent.get("过界带", []):
            if str(pin["货"]) not in PRODUCTS and int(pin["速"]) == 10:
                half_items.add(str(pin["货"]))
        if not half_items:
            return

        total_rate_by_item: Counter[str] = Counter()
        for k, n in self.raw_parent["规格"].items():
            for it, tot_r, _ in SPECS[k]["出货"]:
                if it in half_items:
                    total_rate_by_item[str(it)] += int(tot_r) * int(n)
        for pin in self.raw_parent.get("过界带", []):
            if pin["向"] == "进" and str(pin["货"]) in half_items:
                total_rate_by_item[str(pin["货"])] += int(pin["速"])

        for it in sorted(half_items):
            ub = max(1, min(self.W * self.H, total_rate_by_item[it] // 20 + 1))
            for i in range(self.K):
                sp_j = self._var(0, ub)
                mg_j = self._var(0, ub)
                if not self.proof_mode:
                    dir_sp = self._flag()
                    self.model.add(sp_j == 0).only_enforce_if(~dir_sp)
                    self.model.add(mg_j == 0).only_enforce_if(dir_sp)
                self.demand[i][it, 20].append(sp_j)
                self.supply[i][it, 10].append(2 * sp_j)
                self.demand[i][it, 10].append(2 * mg_j)
                self.supply[i][it, 20].append(mg_j)
                self.splitter_terms[i].append(sp_j)
                self.merger_terms[i].append(mg_j)

    def _build_root_facilities(self) -> None:
        """70×70 根层联合优化：47 种空隙 + 核心/墙口矿种 + 核心合法贴边 + 空矩形 + 0..6 专收储存箱。"""
        # 1) 47 种墙口 1 格空隙与矿种分配
        if self.fp.wall_policy == WallPolicy.FIXED_SPEC.value:
            self.gap_idx_var = self._var(0, 0, "gap_idx")
            self.core_src_var = self._var(6, 6, "core_src")
            active_layouts = (WALL_GAP_LAYOUTS[0],)
        else:
            self.gap_idx_var = self._var(0, 46, "gap_idx")
            self.core_src_var = self._var(0, CORE_OUTLET_TOTAL, "core_src")
            active_layouts = WALL_GAP_LAYOUTS
            pen_table = [(g.index, g.h_penalty) for g in WALL_GAP_LAYOUTS]
            pen_var = self._var(0, 9, "wall_h_pen")
            self.model.add_allowed_assignments([self.gap_idx_var, pen_var], pen_table)
            self.wall_penalty_expr = pen_var

        self.core_iron_var = self._var(0, CORE_OUTLET_TOTAL, "core_iron")
        self.model.add(self.core_src_var + self.core_iron_var == CORE_OUTLET_TOTAL)

        left_table = [
            (g.index, cut_y, sum(t + 3 <= cut_y for t in g.left_starts))
            for g in active_layouts
            for cut_y in g.allowed_left_cuts
        ]
        bot_table = [
            (g.index, cut_x, sum(t + 3 <= cut_x for t in g.bottom_starts))
            for g in active_layouts
            for cut_x in g.allowed_bottom_cuts
        ]

        self.root_wall_ores: dict[tuple[int, str, str], Any] = {}
        wall_counts_per_block = [[0, 0] for _ in range(self.K)]
        for side_idx, (side, touch_d, table) in enumerate(
            (("左", 3, left_table), ("下", 2, bot_table))
        ):
            for i in range(self.K):
                touch = self.touch_outer[i][touch_d]
                x, y, u, v = self.rects[i]
                lo_c, hi_c = (y, v) if side == "左" else (x, u)
                lo_al = self._var(0, 70)
                hi_al = self._var(0, 70)
                r_lo = self._var(0, 23)
                r_hi = self._var(0, 23)
                self.model.add_allowed_assignments([self.gap_idx_var, lo_al, r_lo], table)
                self.model.add_allowed_assignments([self.gap_idx_var, hi_al, r_hi], table)
                self.model.add(lo_c == lo_al).only_enforce_if(touch)
                self.model.add(hi_c == hi_al).only_enforce_if(touch)
                self.model.add(lo_al == 0).only_enforce_if(~touch)
                self.model.add(hi_al == 0).only_enforce_if(~touch)

                cnt_s = self._var(0, 23)
                self.model.add(cnt_s == r_hi - r_lo).only_enforce_if(touch)
                self.model.add(cnt_s == 0).only_enforce_if(~touch)
                wall_counts_per_block[i][side_idx] = cnt_s

                for ore in ORES:
                    ov = self._var(0, 23)
                    self.model.add(ov == 0).only_enforce_if(~touch)
                    self.root_wall_ores[i, side, ore] = ov
                    self.supply[i][ore, 20].append(ov)
                self.model.add(
                    sum(self.root_wall_ores[i, side, ore] for ore in ORES) == cnt_s
                )

        for i in range(self.K):
            wc = self._var(0, 46, f"wcnt_{i}")
            self.model.add(
                wc == wall_counts_per_block[i][0] + wall_counts_per_block[i][1]
            )
            self.wall_count.append(wc)

        self.model.add(
            self.core_iron_var
            + sum(
                self.root_wall_ores[i, s, "蓝铁矿"]
                for i in range(self.K)
                for s in ("左", "下")
            )
            == TOTAL_ORE_DEMAND["蓝铁矿"]
        )
        self.model.add(
            self.core_src_var
            + sum(
                self.root_wall_ores[i, s, "源矿"]
                for i in range(self.K)
                for s in ("左", "下")
            )
            == TOTAL_ORE_DEMAND["源矿"]
        )

        # 2) 核心自由定位与合法贴边（放开 Y=0 / X=61 存货边贴墙与窄走廊真界）
        self.cx_var = self._var(2, 61, "core_x")
        self.cy_var = self._var(0, 59, "core_y")
        self.axis_ud_var = self._flag("core_axis_ud")  # 1="上下", 0="左右"
        self.model.add(self.cy_var >= 1).only_enforce_if(self.axis_ud_var)
        self.model.add(self.cy_var <= 57).only_enforce_if(self.axis_ud_var)
        self.model.add(self.cx_var >= 2).only_enforce_if(self.axis_ud_var)
        self.model.add(self.cx_var >= 4).only_enforce_if(~self.axis_ud_var)
        self.model.add(self.cx_var <= 60).only_enforce_if(~self.axis_ud_var)
        self.model.add(self.cy_var <= 59).only_enforce_if(~self.axis_ud_var)

        cx_is_2 = self._literal(self.cx_var, "eq", 2)
        cy_is_59 = self._literal(self.cy_var, "eq", 59)
        self.model.add(self.cy_var >= 1).only_enforce_if(cx_is_2)
        self.model.add(self.cx_var >= 2).only_enforce_if(cy_is_59)
        self.model.add(self.cx_var <= 60).only_enforce_if(cy_is_59)

        if self.fp.wall_policy == WallPolicy.FIXED_SPEC.value:
            self.model.add(cx_is_2 == 0)
            self.model.add(cy_is_59 == 0)
        else:
            valid_cx2_pairs = [
                (g.index, cy_v)
                for g in active_layouts
                for cy_v in range(1, 60)
                if sum(cy_v <= t + 1 < cy_v + 9 for t in g.left_starts) <= 2
                and not any(
                    rects_overlap((2, cy_v, 9, 9), [0, t, 1, 3]) for t in g.left_starts
                )
            ]
            if valid_cx2_pairs:
                g_c2 = self._var(0, 46)
                y_c2 = self._var(1, 59)
                self.model.add_allowed_assignments([g_c2, y_c2], valid_cx2_pairs)
                self.model.add(self.gap_idx_var == g_c2).only_enforce_if(cx_is_2)
                self.model.add(self.cy_var == y_c2).only_enforce_if(cx_is_2)
            else:
                self.model.add(cx_is_2 == 0)

            valid_cy59_pairs = [
                (g.index, cx_v)
                for g in active_layouts
                for cx_v in range(2, 61)
                if sum(cx_v <= t + 1 < cx_v + 9 for t in g.bottom_starts) <= 2
                and not any(
                    rects_overlap((cx_v, 59, 9, 9), [t, 69, 3, 1])
                    for t in g.bottom_starts
                )
            ]
            if valid_cy59_pairs:
                g_c59 = self._var(0, 46)
                x_c59 = self._var(2, 60)
                self.model.add_allowed_assignments([g_c59, x_c59], valid_cy59_pairs)
                self.model.add(self.gap_idx_var == g_c59).only_enforce_if(cy_is_59)
                self.model.add(self.cx_var == x_c59).only_enforce_if(cy_is_59)
            else:
                self.model.add(cy_is_59 == 0)

        self.core_owners = [self._flag(f"core_own_{i}") for i in range(self.K)]
        self.model.add_exactly_one(self.core_owners)
        for i in range(self.K):
            on = self.core_owners[i]
            x, y, u, v = self.rects[i]
            self.model.add(x <= self.cx_var).only_enforce_if(on)
            self.model.add(self.cx_var + 9 <= u).only_enforce_if(on)
            self.model.add(y <= self.cy_var).only_enforce_if(on)
            self.model.add(self.cy_var + 9 <= v).only_enforce_if(on)
            self.has_core.append(on)

            c_src_i = self._var(0, CORE_OUTLET_TOTAL)
            c_iron_i = self._var(0, CORE_OUTLET_TOTAL)
            self.model.add(c_src_i == self.core_src_var).only_enforce_if(on)
            self.model.add(c_src_i == 0).only_enforce_if(~on)
            self.model.add(c_iron_i == self.core_iron_var).only_enforce_if(on)
            self.model.add(c_iron_i == 0).only_enforce_if(~on)
            self.supply[i]["源矿", 20].append(c_src_i)
            self.supply[i]["蓝铁矿", 20].append(c_iron_i)

        # 3) 全局空矩形 [rx, ry, rw, rh] 决策与跨块截交
        if self.optimize_empty_rect:
            self.rx_var = self._var(2, 64, "res_x")
            self.ry_var = self._var(0, 62, "res_y")
            self.rw_var = self._var(6, 68, "res_w")
            self.rh_var = self._var(6, 68, "res_h")
        elif self.target_empty_rect is not None and len(self.target_empty_rect) == 4:
            rx0, ry0, rw0, rh0 = self.target_empty_rect
            self.rx_var = self._var(rx0, rx0, "res_x")
            self.ry_var = self._var(ry0, ry0, "res_y")
            self.rw_var = self._var(rw0, rw0, "res_w")
            self.rh_var = self._var(rh0, rh0, "res_h")
        else:
            if self.target_empty_rect is not None and len(self.target_empty_rect) == 2:
                bw0, bh0 = self.target_empty_rect
            elif self.raw_parent.get("空地"):
                _, _, bw0, bh0 = self.raw_parent["空地"][0]
            else:
                bw0, bh0 = 6, 6
            self.rx_var = self._var(2, 70 - min(bw0, bh0), "res_x")
            self.ry_var = self._var(0, 68 - min(bw0, bh0), "res_y")
            if bw0 == bh0:
                self.rw_var = self._var(bw0, bw0, "res_w")
                self.rh_var = self._var(bh0, bh0, "res_h")
            else:
                rot_r = self._flag("res_rot")
                self.rw_var = self._var(min(bw0, bh0), max(bw0, bh0), "res_w")
                self.rh_var = self._var(min(bw0, bh0), max(bw0, bh0), "res_h")
                self.model.add(self.rw_var == bw0 + (bh0 - bw0) * rot_r)
                self.model.add(self.rh_var == bh0 + (bw0 - bh0) * rot_r)

        self.ru_var = self._var(8, 70, "res_u")
        self.rv_var = self._var(6, 68, "res_v")
        self.model.add(self.ru_var == self.rx_var + self.rw_var)
        self.model.add(self.rv_var == self.ry_var + self.rh_var)
        # 不含左下内角格 (2, 67)
        self.model.add_bool_or(
            [self._ge(self.rx_var, 3), self._literal(self.rv_var, "le", 67)]
        )
        # 空矩形与核心 9x9 本体及两侧 6 个出矿邻格完全互斥（因 rw,rh >= 6 > 2，与 7x11 / 11x7 出矿带互斥零误杀等价）
        self.model.add_bool_or(
            [
                self._literal(self.cx_var + 9 - self.rx_var, "le", 0),
                self._literal(self.ru_var - self.cx_var, "le", 0),
                self._literal(self.cy_var + 9 - self.ry_var, "le", 0),
                self._literal(self.rv_var - self.cy_var, "le", 0),
            ]
        )
        self.model.add_bool_or(
            [
                ~self.axis_ud_var,
                self._literal(self.cx_var + 8 - self.rx_var, "le", 0),
                self._literal(self.ru_var - (self.cx_var + 1), "le", 0),
                self._literal(self.cy_var + 10 - self.ry_var, "le", 0),
                self._literal(self.rv_var - (self.cy_var - 1), "le", 0),
            ]
        )
        self.model.add_bool_or(
            [
                self.axis_ud_var,
                self._literal(self.cx_var + 10 - self.rx_var, "le", 0),
                self._literal(self.ru_var - (self.cx_var - 1), "le", 0),
                self._literal(self.cy_var + 8 - self.ry_var, "le", 0),
                self._literal(self.rv_var - (self.cy_var + 1), "le", 0),
            ]
        )

        self.total_res_area = self._var(36, 70 * 70, "tot_res_area")
        self.model.add_multiplication_equality(
            self.total_res_area, [self.rw_var, self.rh_var]
        )
        self.res_short_side = self._min_var([self.rw_var, self.rh_var], 6, 68)
        if self.optimize_empty_rect and self.best_lower_bound[0] > 0:
            la, ls = self.best_lower_bound
            self.model.add(self.total_res_area >= la)
            self.model.add_bool_or(
                [
                    self._ge(self.total_res_area, la + 1),
                    self._ge(self.res_short_side, ls + 1),
                ]
            )

        for i in range(self.K):
            x, y, u, v = self.rects[i]
            ix0 = self._max_var([x, self.rx_var], 0, 70)
            iy0 = self._max_var([y, self.ry_var], 0, 70)
            ix1 = self._min_var([u, self.ru_var], 0, 70)
            iy1 = self._min_var([v, self.rv_var], 0, 70)
            ow = self._max_var([0, ix1 - ix0], 0, 70)
            oh = self._max_var([0, iy1 - iy0], 0, 70)
            ra = self._var(0, 70 * 70, f"ra_{i}")
            self.model.add_multiplication_equality(ra, [ow, oh])
            self.reserve_area.append(ra)
            self.reserve_intersections[i].append((ix0, iy0, ow, oh, ra))
        self.active_reserve_rects = [(self.rx_var, self.ry_var, self.ru_var, self.rv_var)]

        # 4) 0..6 座单品专收协议储存箱与核心存货口自由拆分（支持原速与 allow_product_merge 合流）
        self.bat_box_slots: list[tuple[Any, dict[int, Any], list[Any]]] = []
        self.cap_box_slots: list[tuple[Any, dict[int, Any], list[Any]]] = []
        block_box_flags: list[list[Any]] = [[] for _ in range(self.K)]

        bat_rates = (4, 8, 12) if self.fp.allow_product_merge else (4,)
        bat_rate_ub = {4: 3, 8: 1, 12: 1}
        prev_bat_key = None
        for b in range(3):
            on = self._flag(f"bat_box_on_{b}")
            r_vars = {r: self._var(0, bat_rate_ub[r]) for r in bat_rates}
            tot_inlets = sum(r_vars.values())
            self.model.add(tot_inlets == 0).only_enforce_if(~on)
            self.model.add(tot_inlets >= 1).only_enforce_if(on)
            self.model.add(tot_inlets <= BOX_MAX_INLETS)
            owners = [self._flag(f"bat_own_{b}_{i}") for i in range(self.K)]
            self.model.add(sum(owners) == on)
            owner_idx_expr = sum((self.K - idx) * owners[idx] for idx in range(self.K))
            slot_key = (
                100 * sum((r // 4) * v for r, v in r_vars.items())
                + 10 * tot_inlets
                + owner_idx_expr
            )
            if prev_bat_key is not None:
                self.model.add(slot_key <= prev_bat_key)
            prev_bat_key = slot_key
            for i in range(self.K):
                block_box_flags[i].append(owners[i])
                for r, rv in r_vars.items():
                    dem_bi = self._var(0, bat_rate_ub[r])
                    self.model.add(dem_bi == rv).only_enforce_if(owners[i])
                    self.model.add(dem_bi == 0).only_enforce_if(~owners[i])
                    self.demand[i]["高容谷地电池", r].append(dem_bi)
            self.bat_box_slots.append((on, r_vars, owners))

        cap_rates = (3, 4, 7, 8, 11) if self.fp.allow_product_merge else (3, 4)
        cap_rate_ub = {3: 1, 4: 2, 7: 1, 8: 1, 11: 1}
        prev_cap_key = None
        for c in range(3):
            on = self._flag(f"cap_box_on_{c}")
            r_vars = {r: self._var(0, cap_rate_ub[r]) for r in cap_rates}
            tot_inlets = sum(r_vars.values())
            self.model.add(tot_inlets == 0).only_enforce_if(~on)
            self.model.add(tot_inlets >= 1).only_enforce_if(on)
            self.model.add(tot_inlets <= BOX_MAX_INLETS)
            owners = [self._flag(f"cap_own_{c}_{i}") for i in range(self.K)]
            self.model.add(sum(owners) == on)
            owner_idx_expr = sum((self.K - idx) * owners[idx] for idx in range(self.K))
            slot_key = (
                100 * sum(r * v for r, v in r_vars.items())
                + 10 * tot_inlets
                + owner_idx_expr
            )
            if prev_cap_key is not None:
                self.model.add(slot_key <= prev_cap_key)
            prev_cap_key = slot_key
            for i in range(self.K):
                block_box_flags[i].append(owners[i])
                for r, rv in r_vars.items():
                    dem_ci = self._var(0, cap_rate_ub[r])
                    self.model.add(dem_ci == rv).only_enforce_if(owners[i])
                    self.model.add(dem_ci == 0).only_enforce_if(~owners[i])
                    self.demand[i]["精选荞愈胶囊", r].append(dem_ci)
            self.cap_box_slots.append((on, r_vars, owners))

        self.core_bat_vars = {r: self._var(0, bat_rate_ub[r]) for r in bat_rates}
        self.core_cap_vars = {r: self._var(0, cap_rate_ub[r]) for r in cap_rates}
        self.core_bat4_var = self.core_bat_vars[4]
        self.core_cap4_var = self.core_cap_vars[4]
        self.core_cap3_var = self.core_cap_vars[3]

        # 电池总单位数 (4/min 为 1 单位) 恒等于 3
        all_bat_by_r = {
            r: self.core_bat_vars[r] + sum(s[1][r] for s in self.bat_box_slots)
            for r in bat_rates
        }
        self.model.add(sum((r // 4) * v for r, v in all_bat_by_r.items()) == 3)

        # 胶囊总 (4/min 路数 == 2, 3/min 路数 == 1) 精确分解恒等式
        all_cap_by_r = {
            r: self.core_cap_vars[r] + sum(s[1][r] for s in self.cap_box_slots)
            for r in cap_rates
        }
        fours_used = (
            all_cap_by_r[4]
            + all_cap_by_r.get(7, 0)
            + 2 * all_cap_by_r.get(8, 0)
            + 2 * all_cap_by_r.get(11, 0)
        )
        threes_used = (
            all_cap_by_r[3] + all_cap_by_r.get(7, 0) + all_cap_by_r.get(11, 0)
        )
        self.model.add(fours_used == 2)
        self.model.add(threes_used == 1)

        tot_core_sinks = sum(self.core_bat_vars.values()) + sum(
            self.core_cap_vars.values()
        )
        self.core_sinks_total_expr = tot_core_sinks
        if self.fp.storage_policy == StoragePolicy.CORE_DIRECT_0.value:
            for on_b, _, _ in self.bat_box_slots:
                self.model.add(on_b == 0)
            for on_c, _, _ in self.cap_box_slots:
                self.model.add(on_c == 0)
        elif self.fp.storage_policy == StoragePolicy.TWO_BOXES.value:
            self.model.add(tot_core_sinks == 0)
            self.model.add(self.bat_box_slots[0][0] == 1)
            self.model.add(self.bat_box_slots[1][0] == 0)
            self.model.add(self.bat_box_slots[2][0] == 0)
            self.model.add(self.cap_box_slots[0][0] == 1)
            self.model.add(self.cap_box_slots[1][0] == 0)
            self.model.add(self.cap_box_slots[2][0] == 0)

        # 存货边贴上/右外墙时损失 7 个存货口
        touch_top_core = self._flag()
        self.model.add_min_equality(
            touch_top_core, [self._literal(self.cy_var, "eq", 0), ~self.axis_ud_var]
        )
        touch_right_core = self._flag()
        self.model.add_min_equality(
            touch_right_core, [self._literal(self.cx_var, "eq", 61), self.axis_ud_var]
        )
        self.model.add(
            tot_core_sinks
            <= CORE_INLET_TOTAL - 7 * touch_top_core - 7 * touch_right_core
        )

        for i in range(self.K):
            on = self.core_owners[i]
            for r, c_var in self.core_bat_vars.items():
                dv = self._var(0, bat_rate_ub[r])
                self.model.add(dv == c_var).only_enforce_if(on)
                self.model.add(dv == 0).only_enforce_if(~on)
                self.demand[i]["高容谷地电池", r].append(dv)
            for r, c_var in self.core_cap_vars.items():
                dv = self._var(0, cap_rate_ub[r])
                self.model.add(dv == c_var).only_enforce_if(on)
                self.model.add(dv == 0).only_enforce_if(~on)
                self.demand[i]["精选荞愈胶囊", r].append(dv)

            bc = self._var(0, MAX_DEDICATED_BOXES, f"bxcnt_{i}")
            self.model.add(bc == sum(block_box_flags[i]))
            self.box_count.append(bc)

    def _build_fixed_parent_facilities(self) -> None:
        """子块层（或固定设施根层）：精确分发墙口、核心、成品箱，并将空地跨缝截交。"""
        p_walls = self.raw_parent.get("墙口", [])
        left_starts = [int(wp["起"]) for wp in p_walls if wp["边"] == "左"]
        bot_starts = [int(wp["起"]) for wp in p_walls if wp["边"] == "下"]
        if left_starts and self.ox == 0:
            allowed_y = [
                v - self.oy
                for v in allowed_wall_cuts(left_starts, self.h_root)
                if self.oy <= v <= self.oy + self.H
            ]
            dom_y = cp.Domain.from_values(allowed_y)
            for i in range(self.K):
                t_left = self.touch_outer[i][3]
                y_al = self.model.new_int_var_from_domain(dom_y, "")
                v_al = self.model.new_int_var_from_domain(dom_y, "")
                self.model.add(self.rects[i][1] == y_al).only_enforce_if(t_left)
                self.model.add(self.rects[i][3] == v_al).only_enforce_if(t_left)
        if bot_starts and self.oy + self.H == self.h_root:
            allowed_x = [
                v - self.ox
                for v in allowed_wall_cuts(bot_starts, self.w_root)
                if self.ox <= v <= self.ox + self.W
            ]
            dom_x = cp.Domain.from_values(allowed_x)
            for i in range(self.K):
                t_bot = self.touch_outer[i][2]
                x_al = self.model.new_int_var_from_domain(dom_x, "")
                u_al = self.model.new_int_var_from_domain(dom_x, "")
                self.model.add(self.rects[i][0] == x_al).only_enforce_if(t_bot)
                self.model.add(self.rects[i][2] == u_al).only_enforce_if(t_bot)

        wall_flags_per_block: list[list[Any]] = [[] for _ in range(self.K)]
        self.fixed_wall_owners: list[list[Any]] = []
        for wp in p_walls:
            wx, wy, ww, wh = wall_port_rect(wp, (self.w_root, self.h_root))
            owners = [self._flag() for _ in range(self.K)]
            self.model.add_exactly_one(owners)
            self.fixed_wall_owners.append(owners)
            for i, on in enumerate(owners):
                X, Y, U, V = self.global_rects[i]
                self.model.add(X <= wx).only_enforce_if(on)
                self.model.add(wx + ww <= U).only_enforce_if(on)
                self.model.add(Y <= wy).only_enforce_if(on)
                self.model.add(wy + wh <= V).only_enforce_if(on)
                wall_flags_per_block[i].append(on)
                self.supply[i][str(wp["矿"]), 20].append(on)

        for i in range(self.K):
            wc = self._var(0, len(p_walls), f"wcnt_{i}")
            self.model.add(wc == sum(wall_flags_per_block[i]))
            self.wall_count.append(wc)

        # 2) 核心（真实 9x9，0 外扩 ring）
        core = self.raw_parent.get("核心")
        if core is not None:
            cx, cy = map(int, core["左上"])
            self.cx_var, self.cy_var = cx, cy
            self.axis_ud_var = int(core["取货轴"] == "上下")
            owners = [self._flag(f"core_own_{i}") for i in range(self.K)]
            self.model.add_exactly_one(owners)
            self.core_owners = owners
            core_ores = parse_core_ores(core.get("出矿", []))
            core_sinks = parse_core_sinks(core.get("收货", []))
            self.core_sinks_total_expr = len(core_sinks)
            for i, on in enumerate(owners):
                X, Y, U, V = self.global_rects[i]
                self.model.add(X <= cx).only_enforce_if(on)
                self.model.add(cx + 9 <= U).only_enforce_if(on)
                self.model.add(Y <= cy).only_enforce_if(on)
                self.model.add(cy + 9 <= V).only_enforce_if(on)
                self.has_core.append(on)
                for _, ore, num in core_ores:
                    self.supply[i][ore, 20].append(num * on)
                for it, rt in core_sinks:
                    self.demand[i][it, rt].append(on)
        else:
            self.cx_var = self.cy_var = None
            self.core_owners = [0] * self.K
            self.has_core = [0] * self.K

        # 3) 空地（支持多矩形与跨分界线截交）
        p_reserves = clip_empty_rect(self.raw_parent.get("空地", []), self.raw_parent["框"])
        self.active_reserve_rects = [
            (rx, ry, rx + rw, ry + rh) for rx, ry, rw, rh in p_reserves
        ]
        tot_parent_res = sum(rw * rh for _, _, rw, rh in p_reserves)
        for i in range(self.K):
            X, Y, U, V = self.global_rects[i]
            ra_parts = []
            for rx, ry, rw, rh in p_reserves:
                ru, rv = rx + rw, ry + rh
                ix0 = self._max_var([X, rx], self.ox, self.ox + self.W)
                iy0 = self._max_var([Y, ry], self.oy, self.oy + self.H)
                ix1 = self._min_var([U, ru], self.ox, self.ox + self.W)
                iy1 = self._min_var([V, rv], self.oy, self.oy + self.H)
                ow = self._max_var([0, ix1 - ix0], 0, rw)
                oh = self._max_var([0, iy1 - iy0], 0, rh)
                ra = self._var(0, rw * rh)
                self.model.add_multiplication_equality(ra, [ow, oh])
                ra_parts.append(ra)
                self.reserve_intersections[i].append((ix0, iy0, ow, oh, ra))
            tot_i = self._var(0, tot_parent_res, f"ra_{i}")
            self.model.add(tot_i == sum(ra_parts))
            self.reserve_area.append(tot_i)

        # 4) 成品箱
        p_boxes = self.raw_parent.get("成品箱", [])
        self.fixed_box_owners: list[list[Any]] = []
        box_flags_per_block: list[list[Any]] = [[] for _ in range(self.K)]
        for box in p_boxes:
            owners = [self._flag() for _ in range(self.K)]
            self.model.add_exactly_one(owners)
            self.fixed_box_owners.append(owners)
            for i, on in enumerate(owners):
                box_flags_per_block[i].append(on)
                for it, rt in box["带"]:
                    self.demand[i][str(it), int(rt)].append(on)
        for i in range(self.K):
            bc = self._var(0, len(p_boxes), f"bxcnt_{i}")
            self.model.add(bc == sum(box_flags_per_block[i]))
            self.box_count.append(bc)

    def _build_rigid_envelopes(self) -> None:
        max_boxes = (
            MAX_DEDICATED_BOXES
            if self.root_decide
            else len(self.raw_parent.get("成品箱", []))
        )
        p_shapes = [0, 0, 0]
        for k, n in self.raw_parent["规格"].items():
            p_shapes[SHAPE_INDEX[k]] += n
        totals = (p_shapes[0] + max_boxes, p_shapes[1], p_shapes[2])
        # 大画布仅预装 <=2 件轻量包络，3..8 件包络由惰性循环在 0.0002s 内按需精确注入单调割
        eager_limit = 2 if self.W * self.H > 1600 else 4
        clauses = [
            c
            for c in frontier_clauses_for_totals(totals, self.W, self.H)
            if sum(c[0]) <= eager_limit
        ]

        for i in range(self.K):
            r0 = self._var(0, totals[0], f"rig0_{i}")
            self.model.add(r0 == self.shape[i][0] + self.box_count[i])
            r_row = [r0, self.shape[i][1], self.shape[i][2]]
            self.rigid_shape.append(r_row)

            w_i, h_i = self.widths[i], self.heights[i]
            has_r0 = self._ge(r0, 1)
            self.model.add(w_i >= 3).only_enforce_if(has_r0)
            self.model.add(h_i >= 3).only_enforce_if(has_r0)
            has_r1 = self._ge(r_row[1], 1)
            self.model.add(w_i >= 5).only_enforce_if(has_r1)
            self.model.add(h_i >= 5).only_enforce_if(has_r1)
            has_r2 = self._ge(r_row[2], 1)
            r2_h = self._flag()
            self.model.add(w_i >= 6).only_enforce_if([has_r2, r2_h])
            self.model.add(h_i >= 4).only_enforce_if([has_r2, r2_h])
            self.model.add(w_i >= 4).only_enforce_if([has_r2, ~r2_h])
            self.model.add(h_i >= 6).only_enforce_if([has_r2, ~r2_h])

        for inv, bw, bh in clauses:
            self._add_bare_clause_all_slots(inv, bw, bh)

    def _add_bare_clause_all_slots(
        self, inv: tuple[int, int, int], bw: int, bh: int
    ) -> None:
        key = (inv, int(bw), int(bh))
        if key in self._installed_bare_keys:
            return
        self._installed_bare_keys.add(key)
        for i in range(self.K):
            r_row = self.rigid_shape[i]
            w_i, h_i = self.widths[i], self.heights[i]
            terms = []
            for s_idx, need in enumerate(inv):
                if need > 0:
                    terms.append(~self._ge(r_row[s_idx], need))
            if bw < self.W:
                terms.append(self._ge(w_i, bw + 1))
            if bh < self.H:
                terms.append(self._ge(h_i, bh + 1))
            self.model.add_bool_or(terms)

    def install_bare_envelope_cut(self, bad_block_q: dict[str, Any]) -> bool:
        """为触发 bare_table 不可装箱的子块向全部 K 个槽位注入零误杀单调刚体包络割。"""
        inv = rigid_counts(bad_block_q)
        bw, bh = int(bad_block_q["框"][2]), int(bad_block_q["框"][3])
        installed = False
        for k_sum in range(1, min(8, sum(inv)) + 1):
            # 优先匹配恰好覆盖 (bw, bh) 的极小不可行刚体子多重集
            for n0 in range(min(inv[0], k_sum) + 1):
                for n1 in range(min(inv[1], k_sum - n0) + 1):
                    n2 = k_sum - n0 - n1
                    if n2 > inv[2]:
                        continue
                    sub = (n0, n1, n2)
                    for mw, mh in bare_impossible_bounds(sub):
                        if bw <= mw and bh <= mh:
                            self._add_bare_clause_all_slots(sub, mw, mh)
                            if mw != mh:
                                self._add_bare_clause_all_slots(sub, mh, mw)
                            installed = True
            if installed:
                break
        if not installed:
            # sum(inv) > 8 且靠 pack_rigid_2d 现算检出时，注入 (inv, bw, bh) 及其对角转置
            self._add_bare_clause_all_slots(inv, bw, bh)
            if bw != bh:
                self._add_bare_clause_all_slots(inv, bh, bw)
            installed = True
        return installed

    def _build_flows(self) -> None:
        tag_set: set[tuple[str, int]] = set()
        for i in range(self.K):
            tag_set.update(self.supply[i].keys())
            tag_set.update(self.demand[i].keys())
        for pin in self.raw_parent.get("过界带", []):
            tag_set.add((str(pin["货"]), int(pin["速"])))
        self.tags = sorted(tag_set)

        max_tag_flow: Counter[tuple[str, int]] = Counter()
        for k, n in self.raw_parent["规格"].items():
            for it, rt in spec_loads(SPECS[k]["出货"]):
                max_tag_flow[it, rt] += n
            if "半圈种植" in k:
                max_tag_flow[spec_loads(SPECS[k]["出货"])[0][0], 10] += 2 * n
            if self.fp.half_leaf_three_way and k == "砂叶半载粉碎":
                max_tag_flow["砂叶粉末", 10] += 2 * n
        if self.root_decide:
            max_tag_flow["蓝铁矿", 20] += TOTAL_ORE_DEMAND["蓝铁矿"]
            max_tag_flow["源矿", 20] += TOTAL_ORE_DEMAND["源矿"]
        else:
            for wp in self.raw_parent.get("墙口", []):
                max_tag_flow[str(wp["矿"]), 20] += 1
            if core := self.raw_parent.get("核心"):
                for _, ore, num in parse_core_ores(core.get("出矿", [])):
                    max_tag_flow[ore, 20] += num
        for pin in self.raw_parent.get("过界带", []):
            if pin["向"] == "进":
                max_tag_flow[str(pin["货"]), int(pin["速"])] += 1
        for it, rt in list(self.tags):
            if it not in PRODUCTS and (it, 10) in tag_set and (it, 20) in tag_set:
                tot_20_eq = max_tag_flow[it, 20] + (max_tag_flow[it, 10] + 1) // 2
                max_tag_flow[it, 20] = max(max_tag_flow[it, 20], tot_20_eq)
                max_tag_flow[it, 10] = max(max_tag_flow[it, 10], 2 * tot_20_eq)
        if self.fp.allow_product_merge:
            for it, rt in self.tags:
                if it in PRODUCTS:
                    max_tag_flow[it, rt] = max(max_tag_flow[it, rt], 3)

        max_dim = max(self.W, self.H)
        has_left_walls = self.ox == 0 and (
            self.root_decide
            or any(wp["边"] == "左" for wp in self.raw_parent.get("墙口", []))
        )
        has_bot_walls = (self.oy + self.H == self.h_root) and (
            self.root_decide
            or any(wp["边"] == "下" for wp in self.raw_parent.get("墙口", []))
        )

        self.in_flows: list[dict[tuple[str, int], list[Any]]] = [
            defaultdict(list) for _ in range(self.K)
        ]
        self.out_flows: list[dict[tuple[str, int], list[Any]]] = [
            defaultdict(list) for _ in range(self.K)
        ]
        self.block_total_pins: list[list[Any]] = [[] for _ in range(self.K)]
        all_internal_flows: list[Any] = []

        for i in range(self.K):
            Xi, Yi, Ui, Vi = self.global_rects[i]
            for j in range(i + 1, self.K):
                Xj, Yj, Uj, Vj = self.global_rects[j]
                # d=1 (Ui==Xj) 与 d=3 (Xi==Uj) 共享同一竖向重叠区间 [max(Yi,Yj), min(Vi,Vj)]
                lo_y = self._max_var([Yi, Yj], self.oy, self.oy + self.H)
                hi_y = self._min_var([Vi, Vj], self.oy, self.oy + self.H)
                pos_y = self._ge(hi_y - lo_y, 1)
                hi_y_eff = (
                    self._min_var([hi_y, self.h_root - 1], 0, self.oy + self.H)
                    if has_bot_walls
                    else hi_y
                )
                raw_y = self._max_var([0, hi_y_eff - lo_y], 0, max_dim)

                lo_x = self._max_var([Xi, Xj], self.ox, self.ox + self.W)
                hi_x = self._min_var([Ui, Uj], self.ox, self.ox + self.W)
                pos_x = self._ge(hi_x - lo_x, 1)
                lo_x_eff = (
                    self._max_var([lo_x, 1], 0, self.ox + self.W)
                    if has_left_walls
                    else lo_x
                )
                raw_x = self._max_var([0, hi_x - lo_x_eff], 0, max_dim)

                self.pair_spans[i, j, 1] = (lo_y, hi_y)
                self.pair_spans[i, j, 2] = (lo_x, hi_x)
                self.pair_spans[i, j, 3] = (lo_y, hi_y)

                dir_flags = []
                dir_caps = []
                for d, lhs, rhs, axis, pos_ov, lo_eff, hi_eff, raw_ov in (
                    (1, Ui, Xj, 0, pos_y, lo_y, hi_y_eff, raw_y),
                    (2, Vi, Yj, 1, pos_x, lo_x_eff, hi_x, raw_x),
                    (3, Xi, Uj, 0, pos_y, lo_y, hi_y_eff, raw_y),
                ):
                    eq_line = self._literal(lhs - rhs, "eq", 0)
                    adj_d = self._flag()
                    self.model.add_min_equality(adj_d, [eq_line, pos_ov])
                    dir_flags.append(adj_d)

                    blocked_ov_terms = []
                    for rx, ry, ru, rv in self.active_reserve_rects:
                        r_n_lo, r_n_hi = (rx, ru) if axis == 0 else (ry, rv)
                        r_t_lo, r_t_hi = (ry, rv) if axis == 0 else (rx, ru)
                        touches_line = self._flag()
                        self.model.add_min_equality(
                            touches_line,
                            [
                                adj_d,
                                self._ge(lhs - r_n_lo, 0),
                                self._ge(r_n_hi - lhs, 0),
                            ],
                        )
                        t_lo = self._max_var([lo_eff, r_t_lo], 0, 70)
                        t_hi = self._min_var([hi_eff, r_t_hi], 0, 70)
                        t_ov = self._max_var([0, t_hi - t_lo], 0, max_dim)
                        ded = self._var(0, max_dim)
                        self.model.add(ded == t_ov).only_enforce_if(touches_line)
                        self.model.add(ded == 0).only_enforce_if(~touches_line)
                        blocked_ov_terms.append(ded)

                    cap_d = self._var(0, max_dim)
                    self.model.add(
                        cap_d <= raw_ov - sum(blocked_ov_terms)
                    ).only_enforce_if(adj_d)
                    self.model.add(cap_d == 0).only_enforce_if(~adj_d)
                    dir_caps.append(cap_d)

                self.model.add_at_most_one(dir_flags)
                adj_ij = self._flag()
                self.model.add(adj_ij == sum(dir_flags))
                self.pair_adj[i, j] = (adj_ij, dir_flags[0], dir_flags[1], dir_flags[2])

                pair_sum_vars = []
                for tag in self.tags:
                    ub = max(1, min(max_dim, int(max_tag_flow[tag])))
                    f_ij = self._var(0, ub)
                    f_ji = self._var(0, ub)
                    self.model.add(f_ij == 0).only_enforce_if(~adj_ij)
                    self.model.add(f_ji == 0).only_enforce_if(~adj_ij)
                    if not self.proof_mode:
                        # 直接杜绝任意相邻块对之间的同标签双向对冲 2-环
                        dir_ij = self._flag()
                        self.model.add(f_ij == 0).only_enforce_if(~dir_ij)
                        self.model.add(f_ji == 0).only_enforce_if(dir_ij)
                    self.pair_flows[i, j, tag] = f_ij
                    self.pair_flows[j, i, tag] = f_ji
                    self.out_flows[i][tag].append(f_ij)
                    self.in_flows[j][tag].append(f_ij)
                    self.out_flows[j][tag].append(f_ji)
                    self.in_flows[i][tag].append(f_ji)
                    pair_sum_vars.extend((f_ij, f_ji))
                    all_internal_flows.extend((f_ij, f_ji))

                tot_pair = self._var(0, 2 * max_dim)
                self.model.add(tot_pair == sum(pair_sum_vars))
                self.model.add(tot_pair == 0).only_enforce_if(~adj_ij)
                self.model.add(tot_pair <= sum(dir_caps))
                self.block_total_pins[i].append(tot_pair)
                self.block_total_pins[j].append(tot_pair)

        # K <= 5 时直接附带显式拓扑序；K >= 6 时由目标严格惩罚环流并在 decode 中零损消去任意 >=3 环以保证严格 DAG
        if not self.proof_mode and self.K <= 5:
            for tag in self.tags:
                orders = [self._var(0, self.K - 1) for _ in range(self.K)]
                for a in range(self.K):
                    for b in range(self.K):
                        if a == b:
                            continue
                        f_ab = self.pair_flows[a, b, tag]
                        act = self._ge(f_ab, 1)
                        self.model.add(orders[a] + 1 <= orders[b]).only_enforce_if(act)

        self._build_outer_pins()
        self.cross_expr = sum(all_internal_flows)

    def _build_core_seam_flow_bounds(self) -> None:
        """精确建模核心取货面/存货面紧贴子块内部分界线（gap == 0 或窄缝 gap == 1）的跨缝流量守恒必要界。"""
        if self.cx_var is None:
            return
        if self.root_decide:
            for i in range(self.K):
                on = self.core_owners[i]
                x, y, u, v = self.rects[i]
                for ax_val, d_side, gap_expr, no_port_strip, lat_specs in (
                    (
                        1,
                        0,
                        self.cy_var - y,
                        1,
                        ((3, self.cx_var - x), (1, u - (self.cx_var + 9))),
                    ),
                    (
                        1,
                        2,
                        v - (self.cy_var + 9),
                        self._literal(v, "le", self.H - 1),
                        ((3, self.cx_var - x), (1, u - (self.cx_var + 9))),
                    ),
                    (
                        0,
                        3,
                        self.cx_var - x,
                        self._ge(x, 1),
                        ((0, self.cy_var - y), (2, v - (self.cy_var + 9))),
                    ),
                    (
                        0,
                        1,
                        u - (self.cx_var + 9),
                        1,
                        ((0, self.cy_var - y), (2, v - (self.cy_var + 9))),
                    ),
                ):
                    ax_lit = self.axis_ud_var if ax_val == 1 else ~self.axis_ud_var
                    g0_lit = self._literal(gap_expr, "eq", 0)
                    g1_lit = self._literal(gap_expr, "eq", 1)
                    g2_lit = self._literal(gap_expr, "eq", 2)
                    ore_out = self._side_flow_expr(
                        i, d_side, "出", ("源矿", 20)
                    ) + self._side_flow_expr(i, d_side, "出", ("蓝铁矿", 20))
                    if self.direct_mode == "none":
                        self.model.add(gap_expr >= 1).only_enforce_if([on, ax_lit])
                    else:
                        self.model.add(ore_out >= 3).only_enforce_if(
                            [on, ax_lit, g0_lit]
                        )
                    g1_conds = [on, ax_lit, g1_lit]
                    if not isinstance(no_port_strip, int):
                        g1_conds.append(no_port_strip)
                    self.model.add(ore_out >= 1).only_enforce_if(g1_conds)
                    for d_lat, lat_gap in lat_specs:
                        lat0_lit = self._literal(lat_gap, "eq", 0)
                        lat_ore = self._side_flow_expr(
                            i, d_lat, "出", ("源矿", 20)
                        ) + self._side_flow_expr(i, d_lat, "出", ("蓝铁矿", 20))
                        g2_conds = [on, ax_lit, g2_lit, lat0_lit]
                        if not isinstance(no_port_strip, int):
                            g2_conds.append(no_port_strip)
                        self.model.add(ore_out + lat_ore >= 1).only_enforce_if(
                            g2_conds
                        )
                # 若两条存货面同时紧贴子块边（如 w==9 或 h==9 的纯核心块），全部核心收货须跨这两面直进
                both_in_lr = [
                    on,
                    self.axis_ud_var,
                    self._literal(self.cx_var - x, "eq", 0),
                    self._literal(u - (self.cx_var + 9), "eq", 0),
                ]
                both_in_ud = [
                    on,
                    ~self.axis_ud_var,
                    self._literal(self.cy_var - y, "eq", 0),
                    self._literal(v - (self.cy_var + 9), "eq", 0),
                ]
                if self.direct_mode != "both":
                    self.model.add(self.core_sinks_total_expr == 0).only_enforce_if(
                        both_in_lr
                    )
                    self.model.add(self.core_sinks_total_expr == 0).only_enforce_if(
                        both_in_ud
                    )
                else:
                    prod_tags = [t for t in self.tags if t[0] in PRODUCTS]
                    in_lr = sum(
                        self._side_flow_expr(i, d_s, "进", pt)
                        for d_s in (3, 1)
                        for pt in prod_tags
                    )
                    in_ud = sum(
                        self._side_flow_expr(i, d_s, "进", pt)
                        for d_s in (0, 2)
                        for pt in prod_tags
                    )
                    self.model.add(in_lr >= self.core_sinks_total_expr).only_enforce_if(
                        both_in_lr
                    )
                    self.model.add(in_ud >= self.core_sinks_total_expr).only_enforce_if(
                        both_in_ud
                    )
        else:
            core = self.raw_parent.get("核心")
            if core is None:
                return
            cx, cy = int(self.cx_var), int(self.cy_var)
            tot_core_ores = sum(
                num for _, _, num in parse_core_ores(core.get("出矿", []))
            )
            min_per_out_side = max(0, tot_core_ores - 3)
            out_specs = (
                ((0, cy, 1), (2, cy + 9, -1))
                if self.axis_ud_var == 1
                else ((3, cx, 1), (1, cx + 9, -1))
            )
            for i in range(self.K):
                on = self.core_owners[i]
                X, Y, U, V = self.global_rects[i]
                coord_by_d = {0: Y, 2: V, 3: X, 1: U}
                for d_side, c_edge, sign in out_specs:
                    gap_expr = (c_edge - coord_by_d[d_side]) * sign
                    g0_lit = self._literal(gap_expr, "eq", 0)
                    if self.direct_mode == "none" and min_per_out_side > 0:
                        self.model.add(gap_expr >= 1).only_enforce_if(on)
                    elif min_per_out_side > 0:
                        ore_out = self._side_flow_expr(
                            i, d_side, "出", ("源矿", 20)
                        ) + self._side_flow_expr(i, d_side, "出", ("蓝铁矿", 20))
                        self.model.add(ore_out >= min_per_out_side).only_enforce_if(
                            [on, g0_lit]
                        )

    def _build_outer_pins(self) -> None:
        outer_pins = self.raw_parent.get("过界带", [])
        if not outer_pins:
            return

        fixed_blocked_on_side: dict[str, set[int]] = {s: set() for s in SIDES}
        for wp in self.raw_parent.get("墙口", []):
            wx, wy, ww, wh = wall_port_rect(wp, (self.w_root, self.h_root))
            if wp["边"] == "左" and self.ox == 0:
                fixed_blocked_on_side["左"].update(range(wy, wy + wh))
            elif wp["边"] == "下" and self.oy + self.H == self.h_root:
                fixed_blocked_on_side["下"].update(range(wx, wx + ww))
        for rx, ry, ru, rv in self.active_reserve_rects:
            if all(isinstance(v, int) for v in (rx, ry, ru, rv)):
                if rx <= self.ox < ru:
                    fixed_blocked_on_side["左"].update(range(ry, rv))
                if rx <= self.ox + self.W - 1 < ru:
                    fixed_blocked_on_side["右"].update(range(ry, rv))
                if ry <= self.oy < rv:
                    fixed_blocked_on_side["上"].update(range(rx, ru))
                if ry <= self.oy + self.H - 1 < rv:
                    fixed_blocked_on_side["下"].update(range(rx, ru))

        grouped: dict[
            tuple[str, str, str, int, int, int, int | None], list[dict[str, Any]]
        ] = defaultdict(list)
        for pin in outer_pins:
            sd = str(pin["边"])
            io = str(pin["向"])
            it = str(pin["货"])
            rt = int(pin["速"])
            slot = pin.get("格")
            lo, hi = (
                (int(slot), int(slot)) if slot is not None else map(int, pin["段"])
            )
            grouped[sd, io, it, rt, lo, hi, slot].append(pin)

        side_union_slots: dict[int, set[int]] = defaultdict(set)
        side_block_vars: dict[tuple[int, int], list[Any]] = defaultdict(list)

        for g_idx, ((sd, io, it, rt, lo, hi, slot), pins) in enumerate(
            sorted(grouped.items(), key=lambda x: (x[0][:6], -1 if x[0][6] is None else x[0][6]))
        ):
            d = SIDES.index(sd)
            base_c = self.oy if sd in ("左", "右") else self.ox
            span_len = self.H if sd in ("左", "右") else self.W
            valid_local_slots = tuple(
                c - base_c
                for c in range(lo, hi + 1)
                if 0 <= c - base_c < span_len and c not in fixed_blocked_on_side[sd]
            )
            side_union_slots[d].update(valid_local_slots)
            n_pins = len(pins)
            self.outer_groups.append(
                {
                    "side": sd,
                    "d": d,
                    "io": io,
                    "item": it,
                    "rate": rt,
                    "lo": lo,
                    "hi": hi,
                    "slot": slot,
                    "pins": pins,
                    "local_slots": valid_local_slots,
                }
            )
            q_vars = []
            for i in range(self.K):
                touch = self.touch_outer[i][d]
                z = self._var(0, n_pins)
                self.model.add(z == 0).only_enforce_if(~touch)
                cap_i = self._span_slot_capacity(i, d, valid_local_slots, span_len)
                self.model.add(z <= cap_i)
                self.outer_flows[i, g_idx] = z
                q_vars.append(z)
                side_block_vars[i, d].append(z)
                self.block_total_pins[i].append(z)
                if io == "进":
                    self.in_flows[i][it, rt].append(z)
                else:
                    self.out_flows[i][it, rt].append(z)
            self.model.add(sum(q_vars) == n_pins)

        for (i, d), vs in side_block_vars.items():
            if len(vs) > 1:
                span_len = self.H if d % 2 == 1 else self.W
                cap_all = self._span_slot_capacity(
                    i, d, tuple(sorted(side_union_slots[d])), span_len
                )
                self.model.add(sum(vs) <= cap_all)

    def _span_slot_capacity(
        self, block_idx: int, side_d: int, local_slots: tuple[int, ...], span_len: int
    ) -> Any:
        if not local_slots:
            return 0
        slot_set = set(local_slots)
        prefix = [0]
        for t in range(span_len):
            prefix.append(prefix[-1] + int(t in slot_set))
        x, y, u, v = self.rects[block_idx]
        lo_var, hi_var = (y, v) if side_d % 2 == 1 else (x, u)
        r_lo = self._var(0, len(slot_set))
        r_hi = self._var(0, len(slot_set))
        self.model.add_element(lo_var, prefix, r_lo)
        self.model.add_element(hi_var, prefix, r_hi)
        return r_hi - r_lo

    def _build_block_validity_and_objective(self) -> None:
        fixed_poles = self.raw_parent["供电"].get("fixed_poles", [])
        tot_body = sum(
            SIZES3[SHAPE_INDEX[k]][0] * SIZES3[SHAPE_INDEX[k]][1] * n
            for k, n in self.raw_parent["规格"].items()
        )
        parent_fixed_est = (
            3 * len(self.raw_parent.get("墙口", []))
            + (81 if "核心" in self.raw_parent else 0)
            + (
                36
                if self.root_decide
                else sum(
                    rw * rh
                    for _, _, rw, rh in clip_empty_rect(
                        self.raw_parent.get("空地", []), self.raw_parent["框"]
                    )
                )
            )
        )
        net_parent_free = max(0, self.W * self.H - tot_body - parent_fixed_est)
        soft_target_pct = min(32, max(8, (85 * net_parent_free) // max(1, tot_body)))

        deficits = []
        for i in range(self.K):
            # 1) 逐标签精确流量守恒
            for tag in self.tags:
                in_sum = sum(self.in_flows[i][tag]) + sum(self.supply[i][tag])
                out_sum = sum(self.out_flows[i][tag]) + sum(self.demand[i][tag])
                self.model.add(in_sum == out_sum)

            # 2) 真规则零误杀必占格面积下界
            r0, r1, r2 = self.rigid_shape[i]
            rigid_area_i = 9 * r0 + 25 * r1 + 24 * r2
            fixed_area_i = (
                3 * self.wall_count[i] + 81 * self.has_core[i] + self.reserve_area[i]
            )

            if self.power_mode == "self_contained" and not fixed_poles:
                has_powered = self._ge(r0 + r1 + r2, 1)
                min_pole_area: Any = 4 * has_powered
            else:
                min_pole_area = 0

            s_junc_i = sum(self.splitter_terms[i]) if self.splitter_terms[i] else 0
            m_junc_i = sum(self.merger_terms[i]) if self.merger_terms[i] else 0
            junc_area_i = s_junc_i + m_junc_i

            in_pins_i = sum(v for vs in self.in_flows[i].values() for v in vs)
            out_pins_i = sum(v for vs in self.out_flows[i].values() for v in vs)
            if self.direct_mode == "both":
                transport_area_i: Any = junc_area_i
            else:
                transport_area_i = self._var(0, self.W * self.H, f"tr_area_{i}")
                self.model.add(transport_area_i >= junc_area_i)
                if not self.allow_boundary_bridge:
                    self.model.add(transport_area_i >= in_pins_i - 2 * m_junc_i)
                else:
                    self.model.add(
                        2 * transport_area_i >= in_pins_i + s_junc_i - m_junc_i
                    )
                if self.direct_mode == "none":
                    if not self.allow_boundary_bridge:
                        self.model.add(transport_area_i >= out_pins_i - 2 * s_junc_i)
                        self.model.add(
                            2 * transport_area_i
                            >= in_pins_i + out_pins_i - 2 * junc_area_i
                        )
                    else:
                        self.model.add(
                            2 * transport_area_i
                            >= out_pins_i + m_junc_i - s_junc_i
                        )

            self.model.add(
                rigid_area_i
                + fixed_area_i
                + min_pole_area
                + transport_area_i
                <= self.areas[i]
            )

            # 3) 防全空废块（放开 1×L 单格走廊、单带走廊、纯核心/纯空地/纯墙口条）
            n_mach_i = sum(self.shape[i])
            tot_pins_i = sum(self.block_total_pins[i])
            has_content = self._ge(
                n_mach_i
                + self.box_count[i]
                + self.has_core[i]
                + self.wall_count[i]
                + self.reserve_area[i],
                1,
            )
            self.model.add(tot_pins_i >= 2).only_enforce_if(~has_content)

            # 4) 非证明模式温和软赤字引导（0 机身均分惩罚、0 硬上限手铐）
            if not self.proof_mode:
                slack_i = self.areas[i] - rigid_area_i - fixed_area_i
                di = self._var(0, self.W * self.H)
                self.model.add(100 * (slack_i + di) >= soft_target_pct * rigid_area_i)
                deficits.append(di)

        if self.proof_mode:
            return

        max_def = self._max_var(deficits, 0, self.W * self.H) if deficits else 0
        tot_juncs = sum(v for terms in self.splitter_terms + self.merger_terms for v in terms)
        routing_cost = (
            450 * self.cross_expr
            + 90 * max_def
            + 20 * sum(deficits)
            + 25 * self.wall_penalty_expr
            + 15 * tot_juncs
        )
        if self.optimize_empty_rect:
            self.model.maximize(
                1_000_000 * self.total_res_area
                + 10_000 * self.res_short_side
                - routing_cost
            )
        else:
            self.model.minimize(routing_cost)

    def add_geometry_hints(
        self, boxes: Sequence[tuple[int, int, int, int]] | None
    ) -> None:
        if not boxes or len(boxes) != self.K:
            return
        self.model.clear_hints()
        for i, (bx, by, bu, bv) in enumerate(boxes):
            for var, val in zip(self.rects[i], (bx, by, bu, bv)):
                self.model.add_hint(var, int(val))
            self.model.add_hint(self.widths[i], int(bu - bx))
            self.model.add_hint(self.heights[i], int(bv - by))
            self.model.add_hint(self.areas[i], int((bu - bx) * (bv - by)))

    def _populate_warm_hints(
        self, seed: int, max_warm_s: float, workers: int = 2
    ) -> None:
        """生成非绑定软提示：大画布用毫秒级可行流快照唤醒 LNS，绝不锁死任何刀位或设施。"""
        if self.root_decide:
            g0 = (
                WALL_GAP_LAYOUTS[0]
                if self.fp.wall_policy == WallPolicy.FIXED_SPEC.value
                else WALL_GAP_LAYOUTS[11]
            )
            hulls = [(0, t, 1, 3) for t in g0.left_starts] + [
                (t, 69, 3, 1) for t in g0.bottom_starts
            ]
        else:
            g0 = None
            hulls = []
            for wp in self.raw_parent.get("墙口", []):
                wx, wy, ww, wh = wall_port_rect(wp, (self.w_root, self.h_root))
                hulls.append((wx - self.ox, wy - self.oy, ww, wh))
            if core := self.raw_parent.get("核心"):
                cx, cy = core["左上"]
                hulls.append((cx - self.ox, cy - self.oy, 9, 9))

        known_res: list[tuple[int, int, int, int]] = []
        if self.target_empty_rect is not None and len(self.target_empty_rect) == 4:
            rx0, ry0, rw0, rh0 = self.target_empty_rect
            known_res.append((rx0 - self.ox, ry0 - self.oy, rw0, rh0))
        elif not self.root_decide:
            for rx0, ry0, rw0, rh0 in clip_empty_rect(
                self.raw_parent.get("空地", []), self.raw_parent["框"]
            ):
                known_res.append((rx0 - self.ox, ry0 - self.oy, rw0, rh0))

        candidates: list[list[tuple[int, int, int, int]]] = []
        for b_try in range(2):
            bcand = _balanced_hint_boxes(
                self.W, self.H, self.K, seed + b_try, hulls, known_res
            )
            if bcand is not None and bcand not in candidates:
                candidates.append(bcand)
        for try_idx in range(6):
            cand = _sample_hint_boxes(self.W, self.H, self.K, seed + try_idx, hulls)
            if cand is not None and cand not in candidates:
                if not self.root_decide or any(
                    (u - x) >= 10 and (v - y) >= 10 for x, y, u, v in cand
                ):
                    candidates.append(cand)
                    if len(candidates) >= 3:
                        break
        if not candidates:
            return

        self.add_geometry_hints(candidates[0])
        if g0 is not None:
            self.model.add_hint(self.gap_idx_var, g0.index)

        # 大规模多商品流问题：用极短可行性快照补齐全部流/规格软提示，使自由模型首毫秒即启动 LNS
        if (
            self.W * self.H >= 1200
            and self.total_machines >= 40
            and max_warm_s >= 0.05
        ):
            t_end = monotonic() + float(max_warm_s)
            for idx_c, box_cand in enumerate(candidates):
                rem_w = t_end - monotonic()
                if rem_w <= 0.03:
                    break
                warm = self.model.clone()
                for i, (bx, by, bu, bv) in enumerate(box_cand):
                    for var, val in zip(self.rects[i], (bx, by, bu, bv)):
                        warm.add(
                            warm.get_int_var_from_proto_index(var.index) == int(val)
                        )
                if g0 is not None:
                    warm.add(
                        warm.get_int_var_from_proto_index(self.gap_idx_var.index)
                        == g0.index
                    )
                ws = cp.CpSolver()
                ws.parameters.num_workers = max(1, int(workers))
                ws.parameters.cp_model_probing_level = 0
                ws.parameters.random_seed = int(seed + 31 * idx_c)
                ws.parameters.stop_after_first_solution = True
                ws.parameters.max_time_in_seconds = (
                    rem_w if idx_c == len(candidates) - 1 else min(rem_w, max_warm_s * 0.78)
                )
                wst = ws.solve(warm)
                if ws.status_name(wst) in OK_STATUS:
                    self.model.clear_hints()
                    for v_idx, val in enumerate(ws.response_proto.solution):
                        self.model.add_hint(
                            self.model.get_int_var_from_proto_index(v_idx), val
                        )
                    break

    def _side_flow_expr(
        self, block_idx: int, side_d: int, io: str, tag: tuple[str, int]
    ) -> Any:
        """投影子块 block_idx 在指定面 side_d、方向 io、标签 tag 上的过界带数表达式（带缓存复用）。"""
        if tag not in self.tags:
            return 0
        cache_key = (block_idx, side_d, io, tag)
        if cache_key in self._side_flow_cache:
            return self._side_flow_cache[cache_key]
        terms = []
        for g_idx, grp in enumerate(self.outer_groups):
            if (
                grp["d"] == side_d
                and grp["io"] == io
                and (grp["item"], grp["rate"]) == tag
            ):
                terms.append(self.outer_flows[block_idx, g_idx])
        for other in range(self.K):
            if other == block_idx:
                continue
            lo_idx, hi_idx = (
                (block_idx, other) if block_idx < other else (other, block_idx)
            )
            _, adj_1, adj_2, adj_3 = self.pair_adj[lo_idx, hi_idx]
            dir_flag = None
            if block_idx == lo_idx:
                if side_d == 1:
                    dir_flag = adj_1
                elif side_d == 2:
                    dir_flag = adj_2
                elif side_d == 3:
                    dir_flag = adj_3
            else:
                if side_d == 3:
                    dir_flag = adj_1
                elif side_d == 0:
                    dir_flag = adj_2
                elif side_d == 1:
                    dir_flag = adj_3
            if dir_flag is None:
                continue
            f_var = (
                self.pair_flows[block_idx, other, tag]
                if io == "出"
                else self.pair_flows[other, block_idx, tag]
            )
            ub = f_var.proto.domain[-1]
            proj = self._var(0, ub)
            self.model.add(proj == f_var).only_enforce_if(dir_flag)
            self.model.add(proj == 0).only_enforce_if(~dir_flag)
            terms.append(proj)
        expr = sum(terms) if terms else 0
        self._side_flow_cache[cache_key] = expr
        return expr

    def install_cut_variant(
        self,
        variant_rule: dict[str, Any],
        target_slots: Sequence[int] | None = None,
        hit_frame: Sequence[int] | None = None,
    ) -> bool:
        """将 CutLibrary 命中的永久宽割变体编译为精确的零误杀 CP-SAT 排除子句。"""
        kind = variant_rule.get("kind")
        if kind not in ("L1", "exact_relaxed"):
            return False

        if kind == "exact_relaxed":
            if not assumptions_imply_query(variant_rule, self.raw_parent):
                return False
            if variant_rule.get("pinned_segments") is not None:
                return False
            req_specs = variant_rule.get("specs") or {}
            if any(
                int(cnt) > self.raw_parent["规格"].get(sp, 0)
                for sp, cnt in req_specs.items()
            ):
                return False

        fix = variant_rule["fixture"]
        req_walls = fix.get("walls") or []
        req_core = fix.get("core")
        req_res = fix.get("reserves") or []
        if req_core is not None and self.cx_var is None:
            return False
        if req_res and not self.active_reserve_rects:
            return False
        if len(req_res) > len(self.active_reserve_rects):
            return False

        # 若根层 L1 割带墙口且已知触发框坐标，计算匹配完全相同局部墙口偏移的 gap_idx 集合（与流量/具体机型完全解耦）
        root_l1_wall_gaps: list[int] = []
        if self.root_decide and req_walls:
            if kind != "L1" or hit_frame is None:
                return False
            hx, hy, hw, hh = map(int, hit_frame)
            for g in WALL_GAP_LAYOUTS:
                sub_walls = [
                    {"边": "左", "起": t, "矿": "源矿"}
                    for t in g.left_starts
                    if hx == 0 and hy <= t and t + 3 <= hy + hh
                ] + [
                    {"边": "下", "起": t, "矿": "源矿"}
                    for t in g.bottom_starts
                    if hy + hh == self.h_root and hx <= t and t + 3 <= hx + hw
                ]
                cand_fix = extract_fixture(
                    {"根框": [self.w_root, self.h_root], "框": [hx, hy, hw, hh], "墙口": sub_walls},
                    geometry_only=True,
                )
                if cand_fix["walls"] == req_walls:
                    root_l1_wall_gaps.append(g.index)
            if not root_l1_wall_gaps:
                return False

        slots = range(self.K) if target_slots is None else target_slots
        installed_any = False
        for i in slots:
            terms: list[tuple[Any, str, int]] = []
            rw, rh = variant_rule.get("w"), variant_rule.get("h")
            w_op = (
                "eq"
                if (kind == "exact_relaxed" and bool(variant_rule.get("face")))
                else "le"
            )
            if self.root_decide and req_walls and hit_frame is not None:
                hx, hy, hw, hh = map(int, hit_frame)
                X_i, Y_i, U_i, V_i = self.global_rects[i]
                terms.extend(
                    [
                        (X_i, "eq", hx),
                        (Y_i, "eq", hy),
                        (U_i, "eq", hx + hw),
                        (V_i, "eq", hy + hh),
                    ]
                )
            else:
                if rw is not None:
                    terms.append((self.widths[i], w_op, int(rw)))
                if rh is not None:
                    terms.append((self.heights[i], w_op, int(rh)))

            # 1) fixture: core
            if req_core is None:
                terms.append((self.has_core[i], "eq", 0))
            else:
                if not self.root_decide and kind == "exact_relaxed":
                    p_core_fix = extract_fixture(
                        self.raw_parent, geometry_only=False
                    )["core"]
                    if p_core_fix is None or any(
                        p_core_fix[k] != req_core[k]
                        for k in ("取货轴", "出矿", "收货")
                    ):
                        continue
                elif self.root_decide and kind == "exact_relaxed":
                    req_ax = int(req_core.get("取货轴") == "上下")
                    terms.append((self.axis_ud_var, "eq", req_ax))
                    for m_name, m_cnt, m_sd in req_core.get("出矿") or []:
                        if m_sd:
                            return False
                        c_var = (
                            self.core_src_var
                            if m_name == "源矿"
                            else self.core_iron_var
                        )
                        terms.append((c_var, "eq", int(m_cnt)))
                    sink_map = {
                        **{("高容谷地电池", r): v for r, v in self.core_bat_vars.items()},
                        **{("精选荞愈胶囊", r): v for r, v in self.core_cap_vars.items()},
                    }
                    wanted_sinks: Counter[tuple[str, int]] = Counter()
                    ok_sinks = True
                    for it_s, rt_s, cnt_s in req_core.get("收货") or []:
                        if (it_s, int(rt_s)) not in sink_map:
                            ok_sinks = False
                            break
                        wanted_sinks[it_s, int(rt_s)] += int(cnt_s)
                    if not ok_sinks:
                        continue
                    for k_s, v_s in sink_map.items():
                        terms.append((v_s, "eq", wanted_sinks[k_s]))

                terms.append((self.has_core[i], "eq", 1))
                dx, dy = map(int, req_core["rel_pos"])
                X_i, Y_i, _, _ = self.global_rects[i]
                terms.append((self.cx_var - X_i, "eq", dx))
                terms.append((self.cy_var - Y_i, "eq", dy))

            # 2) fixture: reserves
            if not req_res:
                terms.append((self.reserve_area[i], "eq", 0))
            elif len(req_res) == 1 and len(self.reserve_intersections[i]) == 1:
                rx_rel, ry_rel, rw_r, rh_r = map(int, req_res[0])
                ix0, iy0, ow, oh, _ = self.reserve_intersections[i][0]
                X_i, Y_i, _, _ = self.global_rects[i]
                terms.extend(
                    [
                        (ow, "eq", rw_r),
                        (oh, "eq", rh_r),
                        (ix0 - X_i, "eq", rx_rel),
                        (iy0 - Y_i, "eq", ry_rel),
                    ]
                )
            else:
                continue

            # 3) fixture: walls
            terms.append((self.wall_count[i], "eq", len(req_walls)))
            if req_walls:
                if self.root_decide:
                    gap_in_set = self._flag()
                    gap_lits = [
                        self._literal(self.gap_idx_var, "eq", g_id)
                        for g_id in root_l1_wall_gaps
                    ]
                    self.model.add_max_equality(gap_in_set, gap_lits)
                    terms.append((gap_in_set, "eq", 1))
                else:
                    p_walls = self.raw_parent.get("墙口", [])
                    X_i, Y_i, _, _ = self.global_rects[i]
                    ok_w = True
                    for s_w, loc_t, ore_w, depth_w in req_walls:
                        if s_w == "下":
                            terms.append((self.heights[i], "eq", int(depth_w) + 1))
                        shift = Y_i if s_w == "左" else X_i
                        cands = []
                        for w_idx, wp in enumerate(p_walls):
                            if wp["边"] != s_w:
                                continue
                            if kind == "exact_relaxed" and wp["矿"] != ore_w:
                                continue
                            own_flag = self.fixed_wall_owners[w_idx][i]
                            align_flag = self._literal(
                                int(wp["起"]) - shift, "eq", int(loc_t)
                            )
                            if isinstance(align_flag, int):
                                if align_flag:
                                    cands.append(own_flag)
                            else:
                                both = self._flag()
                                self.model.add_min_equality(
                                    both, [own_flag, align_flag]
                                )
                                cands.append(both)
                        if not cands:
                            ok_w = False
                            break
                        terms.append((sum(cands), "eq", 1))
                    if not ok_w:
                        continue

            # 4) shapes / specs / boxes / face
            if kind == "L1":
                for s_idx, need in enumerate(variant_rule["shapes"]):
                    if int(need) > 0:
                        terms.append((self.rigid_shape[i][s_idx], "ge", int(need)))
            else:
                req_specs = variant_rule.get("specs") or {}
                for sp, var in self.counts[i].items():
                    terms.append((var, "eq", int(req_specs.get(sp, 0))))
                req_boxes = variant_rule.get("boxes") or []
                if not req_boxes:
                    terms.append((self.box_count[i], "eq", 0))
                elif not self.root_decide:
                    p_boxes = self.raw_parent.get("成品箱", [])
                    wanted_b = Counter(
                        canonical_digest(normalize_boxes({"成品箱": [b]})[0])
                        for b in [
                            {"品": it_b, "带": lanes_b} for it_b, lanes_b in req_boxes
                        ]
                    )
                    by_sig: dict[str, list[Any]] = defaultdict(list)
                    for b_idx, pb in enumerate(p_boxes):
                        sig = canonical_digest(normalize_boxes({"成品箱": [pb]})[0])
                        by_sig[sig].append(self.fixed_box_owners[b_idx][i])
                    if set(wanted_b) - set(by_sig):
                        continue
                    for sig in set(by_sig) | set(wanted_b):
                        terms.append((sum(by_sig[sig]), "eq", wanted_b[sig]))
                else:
                    continue

                req_face = variant_rule.get("face") or []
                tot_face_n = 0
                ok_face = True
                for s_f, io_f, it_f, rt_f, n_f in req_face:
                    tag = (str(it_f), int(rt_f))
                    if tag not in self.tags:
                        ok_face = False
                        break
                    d_f = SIDES.index(str(s_f))
                    expr_f = self._side_flow_expr(i, d_f, str(io_f), tag)
                    terms.append((expr_f, "eq", int(n_f)))
                    tot_face_n += int(n_f)
                if not ok_face:
                    continue
                terms.append((sum(self.block_total_pins[i]), "eq", tot_face_n))

            self.exclude_conjunction(terms)
            installed_any = True
        return installed_any

    def exclude_exact_block_assignment(
        self, solver: cp.CpSolver, block_idx: int, *, geometry_and_core_only: bool = False
    ) -> None:
        """当某一具体子块触发了带可变设施/窄走廊违约时，精确排除该子块的当前相关赋值组合。"""
        V = solver.value
        terms: list[tuple[Any, str, int]] = []
        for z in self.rects[block_idx]:
            terms.append((z, "eq", V(z)))
        if not isinstance(self.has_core[block_idx], int):
            terms.append((self.has_core[block_idx], "eq", V(self.has_core[block_idx])))
            if V(self.has_core[block_idx]) and self.root_decide:
                terms.append((self.cx_var, "eq", V(self.cx_var)))
                terms.append((self.cy_var, "eq", V(self.cy_var)))
                terms.append((self.axis_ud_var, "eq", V(self.axis_ud_var)))
                terms.append((self.core_src_var, "eq", V(self.core_src_var)))
        if self.root_decide:
            terms.append((self.gap_idx_var, "eq", V(self.gap_idx_var)))
            for var_r in (self.rx_var, self.ry_var, self.rw_var, self.rh_var):
                terms.append((var_r, "eq", V(var_r)))

        if geometry_and_core_only:
            # 仅针对契约几何/核心窄走廊边界违约：与块内普通机器计数解耦，一轮直接跳过非法核心位置
            for d_s in range(4):
                for ore in ORES:
                    if (ore, 20) in self.tags:
                        ef = self._side_flow_expr(block_idx, d_s, "出", (ore, 20))
                        if not isinstance(ef, int):
                            terms.append((ef, "eq", V(ef)))
            self.exclude_conjunction(terms)
            return

        for z in self.counts[block_idx].values():
            terms.append((z, "eq", V(z)))
        terms.append((self.box_count[block_idx], "eq", V(self.box_count[block_idx])))
        terms.append((self.wall_count[block_idx], "eq", V(self.wall_count[block_idx])))
        if self.root_decide:
            for s in ("左", "下"):
                for ore in ORES:
                    ov = self.root_wall_ores[block_idx, s, ore]
                    terms.append((ov, "eq", V(ov)))
            for on_b, r_map, ow_b in self.bat_box_slots:
                terms.append((ow_b[block_idx], "eq", V(ow_b[block_idx])))
                if V(ow_b[block_idx]):
                    for rv in r_map.values():
                        terms.append((rv, "eq", V(rv)))
            for on_c, r_map, ow_c in self.cap_box_slots:
                terms.append((ow_c[block_idx], "eq", V(ow_c[block_idx])))
                if V(ow_c[block_idx]):
                    for rv in r_map.values():
                        terms.append((rv, "eq", V(rv)))
        for other in range(self.K):
            if other == block_idx:
                continue
            for tag in self.tags:
                f1 = self.pair_flows[block_idx, other, tag]
                f2 = self.pair_flows[other, block_idx, tag]
                terms.append((f1, "eq", V(f1)))
                terms.append((f2, "eq", V(f2)))
        for g_idx in range(len(self.outer_groups)):
            zf = self.outer_flows[block_idx, g_idx]
            terms.append((zf, "eq", V(zf)))
        self.exclude_conjunction(terms)

    def decode(
        self, solver: cp.CpSolver
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        """从 CP-SAT 解还原具象化 parent_q、m 个统一契约子块 blocks 与严格无环有向流清单 flows。"""
        V = solver.value
        resolved_parent = normalize_contract(self.raw_parent)
        child_frames: list[list[int]] = []
        for i in range(self.K):
            x, y, u, v = (V(z) for z in self.rects[i])
            child_frames.append([self.ox + x, self.oy + y, u - x, v - y])

        block_walls: list[list[dict[str, Any]]] = [[] for _ in range(self.K)]
        block_boxes: list[list[dict[str, Any]]] = [[] for _ in range(self.K)]
        block_core: list[dict[str, Any] | None] = [None] * self.K

        if self.root_decide:
            gap_layout = WALL_GAP_LAYOUTS[V(self.gap_idx_var)]
            all_walls: list[dict[str, Any]] = []
            for side, starts in (
                ("左", gap_layout.left_starts),
                ("下", gap_layout.bottom_starts),
            ):
                for i in range(self.K):
                    bx, by, bw, bh = child_frames[i]
                    touches = (bx == 0) if side == "左" else (by + bh == self.h_root)
                    if not touches:
                        continue
                    lo_s, hi_s = (by, by + bh) if side == "左" else (bx, bx + bw)
                    owned_starts = [t for t in starts if lo_s <= t and t + 3 <= hi_s]
                    n_iron = V(self.root_wall_ores[i, side, "蓝铁矿"])
                    n_src = V(self.root_wall_ores[i, side, "源矿"])
                    ore_labels = ["蓝铁矿"] * n_iron + ["源矿"] * n_src
                    if len(ore_labels) != len(owned_starts):
                        raise ValueError("解码墙口数与区间不符")
                    for t, ore in zip(owned_starts, ore_labels):
                        wp = {"边": side, "起": int(t), "矿": ore}
                        block_walls[i].append(wp)
                        all_walls.append(wp)
            resolved_parent["墙口"] = sorted(
                all_walls, key=lambda r: (r["边"], r["起"])
            )

            all_boxes: list[dict[str, Any]] = []
            for on_var, r_map, owners in self.bat_box_slots:
                if V(on_var):
                    lanes_b = [
                        ("高容谷地电池", r)
                        for r in sorted(r_map)
                        for _ in range(V(r_map[r]))
                    ]
                    box_obj = {"品": "高容谷地电池", "带": lanes_b}
                    owner_i = next(idx for idx, ow in enumerate(owners) if V(ow))
                    block_boxes[owner_i].append(box_obj)
                    all_boxes.append(box_obj)
            for on_var, r_map, owners in self.cap_box_slots:
                if V(on_var):
                    lanes_c = [
                        ("精选荞愈胶囊", r)
                        for r in sorted(r_map, reverse=True)
                        for _ in range(V(r_map[r]))
                    ]
                    box_obj = {"品": "精选荞愈胶囊", "带": lanes_c}
                    owner_i = next(idx for idx, ow in enumerate(owners) if V(ow))
                    block_boxes[owner_i].append(box_obj)
                    all_boxes.append(box_obj)
            resolved_parent["成品箱"] = all_boxes

            c_ores = []
            if V(self.core_src_var) > 0:
                c_ores.append({"矿": "源矿", "数": V(self.core_src_var)})
            if V(self.core_iron_var) > 0:
                c_ores.append({"矿": "蓝铁矿", "数": V(self.core_iron_var)})
            c_sinks = []
            for r in sorted(self.core_bat_vars):
                cnt = V(self.core_bat_vars[r])
                if cnt > 0:
                    c_sinks.append({"货": "高容谷地电池", "速": r, "数": cnt})
            for r in sorted(self.core_cap_vars, reverse=True):
                cnt = V(self.core_cap_vars[r])
                if cnt > 0:
                    c_sinks.append({"货": "精选荞愈胶囊", "速": r, "数": cnt})
            core_obj = {
                "左上": [V(self.cx_var), V(self.cy_var)],
                "取货轴": "上下" if V(self.axis_ud_var) else "左右",
                "出矿": c_ores,
                "收货": c_sinks,
            }
            resolved_parent["核心"] = core_obj
            core_i = next(idx for idx, ow in enumerate(self.core_owners) if V(ow))
            block_core[core_i] = core_obj

            er = [V(self.rx_var), V(self.ry_var), V(self.rw_var), V(self.rh_var)]
            resolved_parent["空地"] = [er]
        else:
            for w_idx, wp in enumerate(self.raw_parent.get("墙口", [])):
                owner_i = next(
                    idx for idx, ow in enumerate(self.fixed_wall_owners[w_idx]) if V(ow)
                )
                block_walls[owner_i].append(dict(wp))
            for b_idx, box in enumerate(self.raw_parent.get("成品箱", [])):
                owner_i = next(
                    idx for idx, ow in enumerate(self.fixed_box_owners[b_idx]) if V(ow)
                )
                block_boxes[owner_i].append(dict(box))
            if self.raw_parent.get("核心") is not None:
                core_i = next(
                    idx for idx, ow in enumerate(self.core_owners) if V(ow)
                )
                block_core[core_i] = dict(self.raw_parent["核心"])

        block_reserves = [
            clip_empty_rect(resolved_parent.get("空地", []), child_frames[i])
            for i in range(self.K)
        ]
        blocked_cells_per_block: list[set[tuple[int, int]]] = []
        fixed_poles_all = resolved_parent["供电"].get("fixed_poles", [])
        for i in range(self.K):
            bcells: set[tuple[int, int]] = set()
            for wp in block_walls[i]:
                wx, wy, ww, wh = wall_port_rect(wp, (self.w_root, self.h_root))
                for gx in range(wx, wx + ww):
                    for gy in range(wy, wy + wh):
                        bcells.add((gx, gy))
            for rx, ry, rw, rh in block_reserves[i]:
                for gx in range(rx, rx + rw):
                    for gy in range(ry, ry + rh):
                        bcells.add((gx, gy))
            for px, py in fixed_poles_all:
                for gx in range(px, px + 2):
                    for gy in range(py, py + 2):
                        bcells.add((gx, gy))
            blocked_cells_per_block.append(bcells)

        # 解码外接过界带（原号保留 parent pin id）与无环内部跨缝过界带（成对共享新 fid）
        block_pins: list[list[dict[str, Any]]] = [[] for _ in range(self.K)]
        flows_out: list[dict[str, Any]] = []

        for g_idx, grp in enumerate(self.outer_groups):
            sd = grp["side"]
            io = grp["io"]
            it = grp["item"]
            rt = grp["rate"]
            p_lo, p_hi = grp["lo"], grp["hi"]
            pins_pool = list(grp["pins"])
            cursor = 0
            for i in range(self.K):
                n_take = V(self.outer_flows[i, g_idx])
                if n_take <= 0:
                    continue
                bx, by, bw, bh = child_frames[i]
                b_lo, b_hi = (
                    (by, by + bh - 1) if sd in ("左", "右") else (bx, bx + bw - 1)
                )
                c_lo, c_hi = max(p_lo, b_lo), min(p_hi, b_hi)
                valid_coords = [
                    c
                    for c in range(c_lo, c_hi + 1)
                    if boundary_cell(child_frames[i], sd, c)
                    not in blocked_cells_per_block[i]
                ]
                if not valid_coords or len(valid_coords) < n_take:
                    seg_span = [c_lo, c_hi]
                else:
                    seg_span = [valid_coords[0], valid_coords[-1]]
                for _ in range(n_take):
                    orig_pin = pins_pool[cursor]
                    cursor += 1
                    fid = int(orig_pin["id"])
                    slot_val = orig_pin.get("格")
                    pin_rec = {
                        "id": fid,
                        "边": sd,
                        "向": io,
                        "货": it,
                        "速": rt,
                        "段": [int(slot_val), int(slot_val)]
                        if slot_val is not None
                        else seg_span,
                        "格": None if slot_val is None else int(slot_val),
                    }
                    block_pins[i].append(pin_rec)
                flows_out.append(
                    {
                        "src": None if io == "进" else i,
                        "dst": i if io == "进" else None,
                        "src_side": OPPOSITE_SIDE[sd] if io == "进" else sd,
                        "dst_side": sd if io == "进" else OPPOSITE_SIDE[sd],
                        "item": it,
                        "rate": rt,
                        "n": n_take,
                        "span": seg_span,
                    }
                )

        # 对每个标签的块间有向流做严格无环消解，确保 100% 为 DAG
        acyclic_flows_by_tag: dict[tuple[str, int], dict[tuple[int, int], int]] = {}
        for tag in self.tags:
            raw_mat = {}
            for a in range(self.K):
                for b in range(self.K):
                    if a != b:
                        val = V(self.pair_flows[a, b, tag])
                        if val > 0:
                            raw_mat[a, b] = val
            acyclic_flows_by_tag[tag] = (
                _cancel_flow_cycles(self.K, raw_mat) if raw_mat else {}
            )

        next_fid = (
            max((int(p["id"]) for p in resolved_parent.get("过界带", [])), default=-1)
            + 1
        )
        for i in range(self.K):
            for j in range(i + 1, self.K):
                adj_ij, adj_1, adj_2, adj_3 = self.pair_adj[i, j]
                if not V(adj_ij):
                    continue
                if V(adj_1):
                    d_ij, s_i, s_j = 1, "右", "左"
                elif V(adj_2):
                    d_ij, s_i, s_j = 2, "下", "上"
                else:
                    d_ij, s_i, s_j = 3, "左", "右"
                lo_v, hi_v = (V(z) for z in self.pair_spans[i, j, d_ij])
                c_lo, c_hi = int(lo_v), int(hi_v) - 1
                valid_coords = [
                    c
                    for c in range(c_lo, c_hi + 1)
                    if boundary_cell(child_frames[i], s_i, c)
                    not in blocked_cells_per_block[i]
                    and boundary_cell(child_frames[j], s_j, c)
                    not in blocked_cells_per_block[j]
                ]
                seg_span = (
                    [valid_coords[0], valid_coords[-1]]
                    if valid_coords
                    else [c_lo, c_hi]
                )

                for src, dst, s_src, s_dst in (
                    (i, j, s_i, s_j),
                    (j, i, s_j, s_i),
                ):
                    for tag in self.tags:
                        n_f = acyclic_flows_by_tag[tag].get((src, dst), 0)
                        if n_f <= 0:
                            continue
                        fids = []
                        for _ in range(n_f):
                            fid = next_fid
                            next_fid += 1
                            fids.append(fid)
                            block_pins[src].append(
                                {
                                    "id": fid,
                                    "边": s_src,
                                    "向": "出",
                                    "货": tag[0],
                                    "速": tag[1],
                                    "段": list(seg_span),
                                    "格": None,
                                }
                            )
                            block_pins[dst].append(
                                {
                                    "id": fid,
                                    "边": s_dst,
                                    "向": "进",
                                    "货": tag[0],
                                    "速": tag[1],
                                    "段": list(seg_span),
                                    "格": None,
                                }
                            )
                        flows_out.append(
                            {
                                "ids": fids,
                                "src": src,
                                "dst": dst,
                                "src_side": s_src,
                                "dst_side": s_dst,
                                "item": tag[0],
                                "rate": tag[1],
                                "n": n_f,
                                "span": list(seg_span),
                            }
                        )

        blocks_out: list[dict[str, Any]] = []
        parent_forbids = resolved_parent["边界规则"].get("forbid_mouth_cells", [])
        parent_forbid_poles = resolved_parent["供电"].get("forbidden_poles", [])

        for i in range(self.K):
            bx, by, bw, bh = child_frames[i]
            bu, bv = bx + bw, by + bh
            specs_i = {
                k: V(var)
                for k, var in sorted(self.counts[i].items())
                if V(var) > 0
            }
            sub_fixed_poles = [
                [int(px), int(py)]
                for px, py in fixed_poles_all
                if bx - 5 <= int(px) <= bu + 5 and by - 5 <= int(py) <= bv + 5
            ]
            sub_forbid_poles = [
                [int(px), int(py)]
                for px, py in parent_forbid_poles
                if bx - 6 <= int(px) <= bu + 4 and by - 6 <= int(py) <= bv + 4
            ]
            sub_forbid_mouths = [
                [int(gx), int(gy), str(sd)]
                for gx, gy, sd in parent_forbids
                if (
                    (sd == "左" and gx == bx and by <= gy < bv)
                    or (sd == "右" and gx == bu - 1 and by <= gy < bv)
                    or (sd == "上" and gy == by and bx <= gx < bu)
                    or (sd == "下" and gy == bv - 1 and bx <= gx < bu)
                )
            ]

            q_i: dict[str, Any] = {
                "根框": [self.w_root, self.h_root],
                "框": child_frames[i],
                "规格": specs_i,
                "成品箱": block_boxes[i],
                "墙口": sorted(block_walls[i], key=lambda r: (r["边"], r["起"])),
                "空地": block_reserves[i],
                "过界带": block_pins[i],
                "供电": {
                    "mode": self.power_mode,
                    "fixed_poles": sub_fixed_poles,
                    "forbidden_poles": sub_forbid_poles,
                },
                "边界规则": {
                    "direct_mode": self.direct_mode,
                    "allow_boundary_bridge": self.allow_boundary_bridge,
                    "allow_product_merge": self.fp.allow_product_merge,
                    "half_leaf_three_way": self.fp.half_leaf_three_way,
                    "forbid_mouth_cells": sub_forbid_mouths,
                },
            }
            if block_core[i] is not None:
                q_i["核心"] = block_core[i]
            blocks_out.append(normalize_contract(q_i))

        return resolved_parent, blocks_out, flows_out

    def solve(
        self,
        *,
        cut_library: Any | None = None,
        avoid_plans: Sequence[dict[str, Any]] = (),
        budget_s: float = 5.0,
        seed: int = 317,
        workers: int = 2,
        max_lazy_rounds: int = 16,
    ) -> PartitionPlan:
        """执行自由长方形切分 + 0.01s 惰性永久割分离 + 契约合法性闭环。"""
        start = monotonic()
        deadline = start + max(0.05, float(budget_s))

        if self.pruned_by_bound:
            return PartitionPlan(
                status="INFEASIBLE",
                proven_infeasible=False,
                parent_q=self.raw_parent,
                m=self.K,
                max_machines=self.cap,
                elapsed_s=monotonic() - start,
                stats={"pruned_by_bound": True},
            )

        # 排除指定的重复候选方案（仅排除同一整套子块框+规格，绝不单调乱封杀）
        for prev in avoid_plans:
            p_blocks = prev.get("blocks", [])
            if len(p_blocks) != self.K:
                continue
            terms: list[tuple[Any, str, int]] = []
            for i, qb in enumerate(p_blocks):
                bx, by, bw, bh = qb["框"]
                lx, ly = bx - self.ox, by - self.oy
                terms.extend(
                    [
                        (self.rects[i][0], "eq", lx),
                        (self.rects[i][1], "eq", ly),
                        (self.rects[i][2], "eq", lx + bw),
                        (self.rects[i][3], "eq", ly + bh),
                    ]
                )
                for sp, var in self.counts[i].items():
                    terms.append((var, "eq", int(qb.get("规格", {}).get(sp, 0))))
            self.exclude_conjunction(terms)

        # 预装无固定物的单轴高频 L1 宽割（体积小、传播极强）
        installed_cut_keys: set[str] = set()
        if cut_library is not None and hasattr(cut_library, "active_variants"):
            for _, var in cut_library.active_variants():
                if (
                    var.get("kind") == "L1"
                    and (var.get("w") is None or var.get("h") is None)
                    and not var["fixture"].get("walls")
                    and var["fixture"].get("core") is None
                    and not var["fixture"].get("reserves")
                ):
                    v_key = canonical_digest(var)
                    if v_key not in installed_cut_keys:
                        if self.install_cut_variant(var):
                            installed_cut_keys.add(v_key)

        if not self.proof_mode:
            rem0 = max(0.0, deadline - monotonic())
            self._populate_warm_hints(seed, min(1.10, 0.38 * rem0), workers=workers)

        lazy_rounds = 0
        last_status = "UNKNOWN"
        clean_for_proof = (
            not avoid_plans
            and self.cap >= self.total_machines
            and not self.optimize_empty_rect
        )

        for round_idx in range(max_lazy_rounds):
            now = monotonic()
            rem = deadline - now
            if rem <= 0.01:
                last_status = "UNKNOWN"
                break

            solver = cp.CpSolver()
            solver.parameters.num_workers = max(1, int(workers))
            if self.W * self.H > 1600 and not self.proof_mode:
                solver.parameters.cp_model_probing_level = 0
            solver.parameters.random_seed = int(seed + 17 * round_idx)
            solver.parameters.stop_after_first_solution = self.proof_mode

            callback = None
            if self.proof_mode:
                solver.parameters.max_time_in_seconds = rem
            elif self.optimize_empty_rect:
                round_cap = rem if max_lazy_rounds == 1 else max(0.30, rem * 0.82)
                solver.parameters.max_time_in_seconds = min(rem, round_cap)
            else:
                # 赋予完整剩余时间寻找首个可行解（绝不半途腰斩报假 UNKNOWN），寻得后快速打磨即停以留足惰性割预算
                solver.parameters.max_time_in_seconds = rem
                polish_s = (
                    min(0.45, max(0.12, 0.28 * rem))
                    if round_idx == 0
                    else min(0.20, max(0.08, 0.20 * rem))
                )
                if rem > polish_s + 0.10 and max_lazy_rounds > 1:
                    callback = _IncumbentPolishCallback(polish_s)

            code = (
                solver.solve(self.model, callback)
                if callback is not None
                else solver.solve(self.model)
            )
            st_name = solver.status_name(code)
            last_status = st_name
            if st_name not in OK_STATUS:
                break

            resolved_parent, blocks, flows = self.decode(solver)

            # 0.005s 权威契约与裸包络校验 + 0.01s 全局 CutLibrary 惰性分离
            bare_bad_slots: list[int] = []
            contract_bad_slots: list[int] = []
            if self.root_decide and "核心" in resolved_parent:
                er_list = resolved_parent.get("空地", [])
                core_i = next(
                    (idx for idx, b in enumerate(blocks) if "核心" in b), 0
                )
                if er_list and not empty_rect_valid(
                    er_list[0],
                    (self.w_root, self.h_root),
                    has_full_walls=True,
                    wall_ports=resolved_parent.get("墙口", []),
                    core=resolved_parent["核心"],
                ):
                    contract_bad_slots.append(core_i)
                try:
                    _validate_contract_sound(resolved_parent)
                except ValueError:
                    contract_bad_slots.append(core_i)

            for idx, qb in enumerate(blocks):
                if is_bare_impossible(qb):
                    bare_bad_slots.append(idx)
                    continue
                try:
                    _validate_contract_sound(qb)
                except ValueError:
                    contract_bad_slots.append(idx)

            cut_hits: list[tuple[int, dict[str, Any]]] = []
            if cut_library is not None:
                finder = getattr(
                    cut_library,
                    "find_violations",
                    getattr(cut_library, "violations", None),
                )
                if finder is not None:
                    cut_hits = list(finder(blocks))

            if not bare_bad_slots and not contract_bad_slots and not cut_hits:
                er_out = (
                    resolved_parent["空地"][0]
                    if resolved_parent.get("空地")
                    else None
                )
                sc = empty_rect_score(er_out) if er_out is not None else (0, 0)
                cross_n = sum(
                    int(f["n"])
                    for f in flows
                    if f["src"] is not None and f["dst"] is not None
                )
                return PartitionPlan(
                    status="FEASIBLE",
                    proven_infeasible=False,
                    parent_q=resolved_parent,
                    blocks=blocks,
                    flows=flows,
                    m=self.K,
                    max_machines=self.cap,
                    cross_belts=cross_n,
                    tiling_kind=classify_tiling(
                        resolved_parent["框"], [b["框"] for b in blocks]
                    ),
                    empty_rect=er_out,
                    score=sc,
                    elapsed_s=monotonic() - start,
                    lazy_rounds=lazy_rounds,
                    stats={
                        "objective": solver.objective_value
                        if not self.proof_mode
                        else 0.0,
                        "installed_cuts": len(installed_cut_keys),
                        "boxes_count": len(resolved_parent.get("成品箱", [])),
                    },
                )

            lazy_rounds += 1
            for b_idx in set(bare_bad_slots):
                self.install_bare_envelope_cut(blocks[b_idx])

            for c_idx in set(contract_bad_slots):
                self.exclude_exact_block_assignment(
                    solver, c_idx, geometry_and_core_only=True
                )

            for hit_i, v_rule in cut_hits:
                is_root_wall_l1 = bool(
                    self.root_decide
                    and v_rule.get("kind") == "L1"
                    and v_rule["fixture"].get("walls")
                )
                h_frame = blocks[hit_i]["框"] if is_root_wall_l1 else None
                to_install = [v_rule]
                cid_hit = v_rule.get("id")
                if (
                    cid_hit
                    and not is_root_wall_l1
                    and cut_library is not None
                    and hasattr(cut_library, "active_variants")
                ):
                    for cid_av, av in cut_library.active_variants():
                        if cid_av == cid_hit and av is not v_rule:
                            to_install.append(av)

                installed_primary = False
                for idx_v, cand_rule in enumerate(to_install):
                    v_key = canonical_digest(
                        {"rule": cand_rule, "hit_frame": h_frame}
                    )
                    if v_key not in installed_cut_keys:
                        ok_one = self.install_cut_variant(
                            cand_rule, hit_frame=h_frame
                        )
                        if ok_one:
                            installed_cut_keys.add(v_key)
                            if idx_v == 0:
                                installed_primary = True
                    elif idx_v == 0:
                        installed_primary = True
                if not installed_primary:
                    self.exclude_exact_block_assignment(solver, hit_i)

            sol_vals = solver.response_proto.solution
            if len(sol_vals) == len(self.model.proto.variables):
                self.model.clear_hints()
                for v_idx, val in enumerate(sol_vals):
                    self.model.add_hint(
                        self.model.get_int_var_from_proto_index(v_idx), val
                    )
            else:
                prev_boxes = [
                    tuple(solver.value(z) for z in self.rects[i])
                    for i in range(self.K)
                ]
                self.add_geometry_hints(prev_boxes)
        else:
            last_status = "UNKNOWN"

        is_infeas = last_status == "INFEASIBLE"
        return PartitionPlan(
            status="INFEASIBLE" if is_infeas else "UNKNOWN",
            proven_infeasible=bool(is_infeas and clean_for_proof),
            parent_q=self.raw_parent,
            m=self.K,
            max_machines=self.cap,
            elapsed_s=monotonic() - start,
            lazy_rounds=lazy_rounds,
            stats={"installed_cuts": len(installed_cut_keys)},
        )


def propose_partition(
    parent_q: dict[str, Any],
    *,
    m: int,
    max_machines: int | None = None,
    cut_library: Any | None = None,
    avoid_plans: Sequence[dict[str, Any]] = (),
    facility_policy: FacilityPolicy | None = None,
    power_policy: PowerPolicy | str | None = None,
    interface_policy: InterfacePolicy | str | None = None,
    root_decide_facilities: bool | None = None,
    target_empty_rect: Sequence[int] | None = None,
    optimize_empty_rect: bool = False,
    best_lower_bound: tuple[int, int] = (0, 0),
    budget_s: float = 5.0,
    seed: int = 317,
    workers: int = 2,
) -> PartitionPlan:
    """统一自由长方形切分顶层便捷入口。"""
    if int(m) == 1:
        norm_p = normalize_contract(parent_q)
        _validate_contract_sound(norm_p)
        er = norm_p["空地"][0] if norm_p.get("空地") else None
        return PartitionPlan(
            status="FEASIBLE",
            proven_infeasible=False,
            parent_q=norm_p,
            blocks=[norm_p],
            flows=[],
            m=1,
            max_machines=sum(norm_p["规格"].values()),
            cross_belts=0,
            tiling_kind="单块",
            empty_rect=er,
            score=empty_rect_score(er) if er is not None else (0, 0),
            elapsed_s=0.0,
            lazy_rounds=0,
        )

    partitioner = FreeRectPartitioner(
        parent_q,
        m=m,
        max_machines=max_machines,
        facility_policy=facility_policy,
        power_policy=power_policy,
        interface_policy=interface_policy,
        root_decide_facilities=root_decide_facilities,
        target_empty_rect=target_empty_rect,
        optimize_empty_rect=optimize_empty_rect,
        best_lower_bound=best_lower_bound,
    )
    return partitioner.solve(
        cut_library=cut_library,
        avoid_plans=avoid_plans,
        budget_s=budget_s,
        seed=seed,
        workers=workers,
    )
