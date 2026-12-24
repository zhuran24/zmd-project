"""零魔数单整洁见证跨缝合拢器（A_SingleClean_K1）、精确微型 CP-SAT 选口/选桩与 endfield-sim 组装器。

核心机制（对齐 Stage A 分岔点 4 实测胜出方案 `A_SingleClean_K1`）：
1. Stage A：整车道核池运行 `S4_ElasticAllSiblings_TightestFirst`，零预扣共享截止时间，每块仅采 1 份经
   BFS 最短路拉直与框内空闲 `2x2` 桩内迁净化的整洁见证，并记录各块实测耗时 `block_obs_s`（任一证死立即止损回割）；
2. Stage B：`propose_slots_micro_cpsat` 使用精确偏移总和上界 `big_M = 1 + sum(seg_hi - seg_lo)` 的微型 CP-SAT，
   严格保证同见证多口联合兼容与 `forbidden_slot_sets` 排除，第一优先按实测毫秒数最大化保留慢块现成见证、
   第二优先最小化口位偏移；需钉口重解的快块按无参数 `Luby(round) * base_tau` 在整车道并行重解；
3. Stage C：`resolve_poles_min_cover_cpsat` 微型最小集合覆盖精确选桩；同轮检出的全部顶脸（更松 `rho` 侧退格，失败自动翻转对侧）、
   意外串线（桥接器仅记局部 `forbid_bridge_cells`，绝不关整块桥开关）、纯运输死圈（显式排除口位组合）、
   跨界桩冲突（一次性屏蔽与邻块当前非桩占格相交的全部框外桩位）按受影响子块批量合入整车道并行重解；
   仅当本口位组合的新增禁集严格单调扩大且修改块全可行时继续同口位收敛，否则封禁该口位组切换，穷尽自然终止。
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Callable, Collection, Sequence
import copy
from dataclasses import dataclass, field
import statistics
from time import monotonic
from typing import Any

from ortools.sat.python import cp_model as cp

from . import observation as obs
from .accept import AcceptanceReport, run_simulator_check
from .bare_table import prove_l1_plus_infeasible
from .cuts import CutLibrary, record_l1_plus_failure
from .facilities import FIXED, Mobility, resolved_contracts
from .work import Work
from 下层.src.min_assignment import min_cost_bipartite_assign
from .spec import (
    pole_covers_rect as _pole_covers_unit_rect,
    C_LEAF_MAX,
    InterfacePolicy,
    OPPOSITE_SIDE,
    PowerPolicy,
    SIDES,
    UNIT_SIZES,
    rects_overlap,
    step_cell,
)

TRANSPORT_KINDS: frozenset[str] = frozenset(
    {"传送带", "桥接器", "分流器", "汇流器", "物品准入口"}
)


def luby_multiplier(k: int) -> int:
    """无参数通用最优重启序列 Luby(k), k >= 1: 1, 1, 2, 1, 1, 2, 4, ..."""
    n = max(1, int(k))
    p = 1
    while (1 << p) - 1 < n:
        p += 1
    while (1 << p) - 1 != n:
        n = n - (1 << (p - 1)) + 1
        p = 1
        while (1 << p) - 1 < n:
            p += 1
    return 1 << (p - 1)


def boundary_global_cell(
    frame: list[int] | tuple[int, int, int, int], side: str, coord: int
) -> tuple[int, int]:
    """由块框 [x0, y0, w, h]、边方向与沿边全局坐标 coord 计算块内边界格 (gx, gy)。"""
    x0, y0, w, h = (int(v) for v in frame)
    c = int(coord)
    if side == "上":
        return (c, y0)
    if side == "下":
        return (c, y0 + h - 1)
    if side == "左":
        return (x0, c)
    if side == "右":
        return (x0 + w - 1, c)
    raise ValueError(f"非法边方向: {side}")


@dataclass(frozen=True)
class SeamLink:
    """相邻两子块之间的一条配对过界带契约。"""

    fid: int
    src_block: int
    src_pin_idx: int
    src_side: str
    dst_block: int
    dst_pin_idx: int
    dst_side: str
    item: str
    rate: int
    seg_lo: int
    seg_hi: int


@dataclass
class SeamJoinResult:
    status: str  # 任务制还可返回 NEED_REPAIR，表示本轮有明确的重解请求。
    witness: Any | None = None
    child_witnesses: list[Any] = field(default_factory=list)
    pools: dict[int, list[Any]] = field(default_factory=dict)
    failed_indices: list[int] = field(default_factory=list)
    unknown_indices: list[int] = field(default_factory=list)
    conflict_pairs: list[tuple[int, int]] = field(default_factory=list)
    interface_cut: dict[str, Any] | None = None
    report: AcceptanceReport | None = None
    notes: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    block_obs_s: dict[int, float] = field(default_factory=dict)
    verified_time_s: float = 0.0
    cuts_added: int = 0
    conflict_rounds: int = 0
    elapsed_s: float = 0.0
    terminal: str | None = None
    resolved_q: dict[str, Any] | None = None
    resolved_blocks: list[dict[str, Any]] = field(default_factory=list)

    @property
    def failed_block_indices(self) -> list[int]:
        return self.failed_indices

    @property
    def child_results(self) -> dict[int, list[Any]]:
        return self.pools


def _blocks_touch_segment(
    box_a: Sequence[int], box_b: Sequence[int]
) -> tuple[str, int, int] | None:
    """若两子块共边相邻，返回 `(a 朝 b 的边方向, 重叠全局闭区间 lo, hi)`。"""
    ax, ay, aw, ah = (int(v) for v in box_a)
    bx, by, bw, bh = (int(v) for v in box_b)
    if ax + aw == bx:
        lo, hi = max(ay, by), min(ay + ah, by + bh) - 1
        if lo <= hi:
            return ("右", lo, hi)
    if bx + bw == ax:
        lo, hi = max(ay, by), min(ay + ah, by + bh) - 1
        if lo <= hi:
            return ("左", lo, hi)
    if ay + ah == by:
        lo, hi = max(ax, bx), min(ax + aw, bx + bw) - 1
        if lo <= hi:
            return ("下", lo, hi)
    if by + bh == ay:
        lo, hi = max(ax, bx), min(ax + aw, bx + bw) - 1
        if lo <= hi:
            return ("上", lo, hi)
    return None


def extract_internal_links(
    blocks: Sequence[dict[str, Any]],
) -> tuple[list[SeamLink], list[tuple[int, int, dict[str, Any]]]]:
    """解析子块间配对的内部跨缝连接 `SeamLink`，以及通向父块外边界的外口列表 `(block_idx, pin_idx, pin)`。"""
    by_fid: dict[int, list[tuple[int, int, dict[str, Any]]]] = defaultdict(list)
    for b_idx, q in enumerate(blocks):
        for p_idx, pin in enumerate(q.get("过界带") or []):
            by_fid[int(pin["id"])].append((b_idx, p_idx, pin))

    links: list[SeamLink] = []
    unpaired: list[tuple[int, int, dict[str, Any]]] = []

    for fid, entries in sorted(by_fid.items()):
        if len(entries) == 2:
            (b1, p1, r1), (b2, p2, r2) = entries
            if b1 != b2 and r1["向"] != r2["向"] and r1["边"] == OPPOSITE_SIDE[r2["边"]]:
                if r1["向"] == "出":
                    sb, sp, sr, db, dp, dr = b1, p1, r1, b2, p2, r2
                else:
                    sb, sp, sr, db, dp, dr = b2, p2, r2, b1, p1, r1
                lo = max(int(sr["段"][0]), int(dr["段"][0]))
                hi = min(int(sr["段"][1]), int(dr["段"][1]))
                links.append(
                    SeamLink(
                        fid=fid,
                        src_block=sb,
                        src_pin_idx=sp,
                        src_side=str(sr["边"]),
                        dst_block=db,
                        dst_pin_idx=dp,
                        dst_side=str(dr["边"]),
                        item=str(sr["货"]),
                        rate=int(sr["速"]),
                        seg_lo=lo,
                        seg_hi=hi,
                    )
                )
                continue
        unpaired.extend(entries)

    still_outer: list[tuple[int, int, dict[str, Any]]] = []
    used_unpaired = [False] * len(unpaired)
    for idx_a, (ba, pa, ra) in enumerate(unpaired):
        if used_unpaired[idx_a] or ra["向"] != "出":
            continue
        for idx_b, (bb, pb, rb) in enumerate(unpaired):
            if used_unpaired[idx_b] or ba == bb or rb["向"] != "进":
                continue
            if (ra["货"], int(ra["速"])) != (rb["货"], int(rb["速"])):
                continue
            touch = _blocks_touch_segment(blocks[ba]["框"], blocks[bb]["框"])
            if not touch or touch[0] != ra["边"] or rb["边"] != OPPOSITE_SIDE[ra["边"]]:
                continue
            lo = max(touch[1], int(ra["段"][0]), int(rb["段"][0]))
            hi = min(touch[2], int(ra["段"][1]), int(rb["段"][1]))
            if lo <= hi:
                used_unpaired[idx_a] = True
                used_unpaired[idx_b] = True
                links.append(
                    SeamLink(
                        fid=int(ra["id"]),
                        src_block=ba,
                        src_pin_idx=pa,
                        src_side=str(ra["边"]),
                        dst_block=bb,
                        dst_pin_idx=pb,
                        dst_side=str(rb["边"]),
                        item=str(ra["货"]),
                        rate=int(ra["速"]),
                        seg_lo=lo,
                        seg_hi=hi,
                    )
                )
                break

    for idx_u, entry in enumerate(unpaired):
        if not used_unpaired[idx_u]:
            still_outer.append(entry)

    return links, still_outer


def _pin_coord_of(witness: Any, pin_idx: int, q: dict[str, Any]) -> int:
    """读取 witness 中第 `pin_idx` 条过界带的沿边全局口坐标。"""
    p = witness.pins[pin_idx]
    if "口坐标" in p and p["口坐标"] is not None:
        return int(p["口坐标"])
    pos = p["位置"]
    side = str(p["边"])
    return int(pos[1] if side in ("左", "右") else pos[0])


def _is_corridor_block(q: dict[str, Any]) -> bool:
    return (
        not q.get("规格")
        and not q.get("成品箱")
        and q.get("核心") is None
        and not q.get("墙口")
    )


def _eligible_seam_coords(
    q_a: dict[str, Any],
    side_a: str,
    q_b: dict[str, Any],
    side_b: str,
    lo: int,
    hi: int,
) -> list[int]:
    """计算公共边闭区间 `[lo, hi]` 内两侧均不被空地、固定桩或墙口占用的合法全局切向坐标。"""
    pw, ph = UNIT_SIZES["供电桩"]
    wlen = UNIT_SIZES["仓库取货口"][0]
    blocked_a: set[tuple[int, int]] = set()
    blocked_b: set[tuple[int, int]] = set()
    for q, target_set in ((q_a, blocked_a), (q_b, blocked_b)):
        for rx, ry, rw, rh in q.get("空地") or []:
            for gx in range(int(rx), int(rx) + int(rw)):
                for gy in range(int(ry), int(ry) + int(rh)):
                    target_set.add((gx, gy))
        for px, py in (q.get("供电") or {}).get("fixed_poles") or []:
            for gx in range(int(px), int(px) + pw):
                for gy in range(int(py), int(py) + ph):
                    target_set.add((gx, gy))
        for wp in q.get("墙口") or []:
            ws = str(wp["边"])
            wt = int(wp["起"])
            _, h_root = (int(v) for v in q.get("根框", [70, 70]))
            if ws == "左":
                for dy in range(wlen):
                    target_set.add((0, wt + dy))
            else:
                for dx in range(wlen):
                    target_set.add((wt + dx, h_root - 1))

    coords: list[int] = []
    for c in range(int(lo), int(hi) + 1):
        ca = boundary_global_cell(q_a["框"], side_a, c)
        cb = boundary_global_cell(q_b["框"], side_b, c)
        if ca not in blocked_a and cb not in blocked_b:
            coords.append(c)
    return coords


@dataclass
class JoinSession:
    """保存同一张分法的口位尝试和临时禁集。换分法、换口位都不继承对方的限制。"""

    forbidden: set = field(default_factory=set)
    contracts: dict = field(default_factory=dict)
    pending: dict[int, dict] = field(default_factory=dict)
    slots: tuple = ()
    requests: int = 0

    def defer(self, slots, indices, pools):
        self.slots = slots
        self.pending = {i: self.contracts[slots][i] for i in indices}
        self.requests += 1
        return SeamJoinResult(status="NEED_REPAIR", pools=pools, conflict_rounds=self.requests)

    def reject(self):
        self.forbidden.add(self.slots)
        self.pending.clear()


def propose_slots_micro_cpsat(
    working_qs: Sequence[dict[str, Any]],
    links: Sequence[SeamLink],
    pools: dict[int, list[Any]],
    forbidden_slot_sets: set[tuple[tuple[int, int], ...]],
    *,
    block_obs_ms: dict[int, int] | None = None,
    budget_s: float | None = None,
    work: Work | None = None,
) -> dict[int, int] | None:
    """零拍脑袋权重微型 CP-SAT 选口器：

    1. 精确偏移总和上界 `big_M = 1 + sum(seg_hi - seg_lo)` 构造单模型严格词典序；
    2. 第一优先按各子块实测求解毫秒数最大化命中完整现成见证的子块权重（严格约束同见证多口联合一致）；
    3. 第二优先最小化与偏好口位中位数的曼哈顿总偏移。
    """
    if not links:
        return None if () in forbidden_slot_sets else {}
    model = cp.CpModel()
    slot_vars: dict[int, Any] = {}
    by_seam_edge: dict[tuple[Any, ...], list[Any]] = defaultdict(list)
    link_by_fid: dict[int, SeamLink] = {}

    for lk in links:
        if lk.seg_lo > lk.seg_hi:
            return None
        legal_coords = _eligible_seam_coords(
            working_qs[lk.src_block],
            lk.src_side,
            working_qs[lk.dst_block],
            lk.dst_side,
            lk.seg_lo,
            lk.seg_hi,
        )
        if not legal_coords:
            return None
        v = model.new_int_var_from_domain(
            cp.Domain.from_values(legal_coords), f"s_{lk.fid}"
        )
        slot_vars[lk.fid] = v
        link_by_fid[lk.fid] = lk
        edge_key = tuple(
            sorted(((lk.src_block, lk.src_side), (lk.dst_block, lk.dst_side)))
        )
        by_seam_edge[edge_key].append(v)

    for vs in by_seam_edge.values():
        if len(vs) > 1:
            model.add_all_different(vs)

    for f_idx, fset in enumerate(forbidden_slot_sets):
        eq_lits = []
        valid = True
        for fid, val in fset:
            if fid not in slot_vars:
                valid = False
                break
            b_eq = model.new_bool_var(f"feq_{f_idx}_{fid}")
            model.add(slot_vars[fid] == int(val)).only_enforce_if(b_eq)
            model.add(slot_vars[fid] != int(val)).only_enforce_if(b_eq.negated())
            eq_lits.append(b_eq)
        if valid and eq_lits:
            model.add(sum(eq_lits) <= len(eq_lits) - 1)

    m_blocks = len(working_qs)
    links_of_block: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for lk in links:
        links_of_block[lk.src_block].append((lk.fid, lk.src_pin_idx))
        links_of_block[lk.dst_block].append((lk.fid, lk.dst_pin_idx))

    matched_block_terms: list[Any] = []
    pref_coord_by_fid: dict[int, list[int]] = defaultdict(list)
    med_ms = (
        max(1, int(round(statistics.median(block_obs_ms.values()))))
        if block_obs_ms
        else 1
    )

    for i in range(m_blocks):
        b_links = links_of_block.get(i, [])
        wits = pools.get(i, [])
        if not b_links or not wits:
            continue
        use_w_vars = []
        for k_w, wit in enumerate(wits):
            coords_ok = True
            reqs: list[tuple[int, int]] = []
            for fid, p_idx in b_links:
                c_val = _pin_coord_of(wit, p_idx, working_qs[i])
                lk_obj = link_by_fid[fid]
                if not (lk_obj.seg_lo <= c_val <= lk_obj.seg_hi):
                    coords_ok = False
                    break
                reqs.append((fid, c_val))
                pref_coord_by_fid[fid].append(c_val)
            if not coords_ok:
                continue
            uw = model.new_bool_var(f"uw_{i}_{k_w}")
            for fid, c_val in reqs:
                model.add(slot_vars[fid] == c_val).only_enforce_if(uw)
            use_w_vars.append(uw)
        if use_w_vars:
            mb = model.new_bool_var(f"mb_{i}")
            model.add(sum(use_w_vars) == mb)
            w_cost = max(1, int((block_obs_ms or {}).get(i, med_ms)))
            matched_block_terms.append(w_cost * mb)

    dist_vars = []
    for lk in links:
        prefs = pref_coord_by_fid.get(lk.fid)
        target = (
            int(round(statistics.median(prefs)))
            if prefs
            else ((lk.seg_lo + lk.seg_hi) // 2)
        )
        target = max(lk.seg_lo, min(lk.seg_hi, target))
        dv = model.new_int_var(0, max(0, lk.seg_hi - lk.seg_lo), f"d_{lk.fid}")
        model.add_abs_equality(dv, slot_vars[lk.fid] - target)
        dist_vars.append(dv)

    big_m = 1 + sum(max(0, lk.seg_hi - lk.seg_lo) for lk in links)
    model.maximize(big_m * sum(matched_block_terms) - sum(dist_vars))

    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    if budget_s is not None:
        solver.parameters.max_time_in_seconds = max(0.01, float(budget_s))
    st = work.solve("slots", solver, model) if work else solver.solve(model)
    if st not in (cp.OPTIMAL, cp.FEASIBLE):
        return None
    return {lk.fid: int(solver.value(slot_vars[lk.fid])) for lk in links}


def _witness_satisfies_slot_forbids(w: Any, q_slot: dict[str, Any]) -> bool:
    """核验池中见证 `w` 是否同时满足当前子块累积的禁顶口（含 `exposed_ports` 未申报暴露口）、局部禁桥格与禁供电桩集。"""
    br = q_slot.get("边界规则") or {}
    pwr = q_slot.get("供电") or {}
    forbid_m_set = {
        (int(x[0]), int(x[1]), str(x[2]))
        for x in (br.get("forbid_mouth_cells") or [])
    }
    forbid_b_set = {
        (int(x[0]), int(x[1]))
        for x in (br.get("forbid_bridge_cells") or [])
    }
    fixed_p_set = {
        (int(x[0]), int(x[1]))
        for x in (pwr.get("fixed_poles") or [])
    }
    forbid_p_set = {
        (int(x[0]), int(x[1]))
        for x in (pwr.get("forbidden_poles") or [])
    } - fixed_p_set

    if forbid_m_set:
        for p in getattr(w, "pins", None) or []:
            if (int(p["位置"][0]), int(p["位置"][1]), str(p["边"])) in forbid_m_set and (
                bool(p.get("非运输顶线"))
                or str(p.get("本侧件", "传送带")) not in TRANSPORT_KINDS
            ):
                return False
        for ep in getattr(w, "exposed_ports", None) or []:
            if (
                int(ep["格"][0]),
                int(ep["格"][1]),
                str(ep["边"]),
            ) in forbid_m_set and str(ep.get("种类", "")) not in TRANSPORT_KINDS:
                return False

    if forbid_b_set:
        for row in (getattr(w, "manifest", None) or {}).get("施工") or []:
            k0 = row["种类"][0] if isinstance(row["种类"], list) else str(row["种类"])
            if k0 == "桥接器" and (int(row["位置"][0]), int(row["位置"][1])) in forbid_b_set:
                return False
        for ep in getattr(w, "exposed_ports", None) or []:
            if (
                str(ep.get("种类", "")) == "桥接器"
                and (int(ep["格"][0]), int(ep["格"][1])) in forbid_b_set
            ):
                return False
        for p in getattr(w, "pins", None) or []:
            if (
                bool(p.get("桥顶线")) or str(p.get("本侧件", "")) == "桥接器"
            ) and (int(p["位置"][0]), int(p["位置"][1])) in forbid_b_set:
                return False

    if forbid_p_set:
        w_poles = {(int(px), int(py)) for px, py in (getattr(w, "poles", None) or [])}
        for row in (getattr(w, "manifest", None) or {}).get("施工") or []:
            k0 = row["种类"][0] if isinstance(row["种类"], list) else str(row["种类"])
            if k0 == "供电桩":
                w_poles.add((int(row["位置"][0]), int(row["位置"][1])))
        if w_poles & forbid_p_set:
            return False

    return True


def find_direct_pool_match(
    blocks: Sequence[dict[str, Any]],
    links: Sequence[SeamLink],
    pools: dict[int, list[Any]],
    forbidden_slot_sets: Collection[tuple[tuple[int, int], ...]] | None = None,
    slot_working_qs: dict[tuple[tuple[int, int], ...], list[dict[str, Any]]] | None = None,
) -> list[Any] | None:
    """在现有见证池中用约束回溯搜索一组无需重解、未命中 `forbidden_slot_sets` 且符合口位禁集的对齐见证组合。"""
    m = len(blocks)
    if any(not pools.get(i) for i in range(m)):
        return None

    forbid_lookup = set(forbidden_slot_sets) if forbidden_slot_sets else set()
    links_by_pair: dict[tuple[int, int], list[SeamLink]] = defaultdict(list)
    adj_count: Counter[int] = Counter()
    for lk in links:
        a, b = sorted((lk.src_block, lk.dst_block))
        links_by_pair[a, b].append(lk)
        adj_count[a] += 1
        adj_count[b] += 1

    order = sorted(range(m), key=lambda i: (len(pools[i]), -adj_count[i], i))
    chosen: dict[int, Any] = {}

    def compatible_with_chosen(b_idx: int, wit: Any) -> bool:
        for other_idx, other_wit in chosen.items():
            a, b = sorted((b_idx, other_idx))
            for lk in links_by_pair.get((a, b), ()):
                w_src = wit if lk.src_block == b_idx else other_wit
                w_dst = wit if lk.dst_block == b_idx else other_wit
                cs = _pin_coord_of(w_src, lk.src_pin_idx, blocks[lk.src_block])
                cd = _pin_coord_of(w_dst, lk.dst_pin_idx, blocks[lk.dst_block])
                if cs != cd:
                    return False
        return True

    def backtrack(pos: int) -> bool:
        if pos == m:
            cand_sig = tuple(
                sorted(
                    (
                        lk.fid,
                        _pin_coord_of(
                            chosen[lk.src_block],
                            lk.src_pin_idx,
                            blocks[lk.src_block],
                        ),
                    )
                    for lk in links
                )
            )
            if cand_sig in forbid_lookup:
                return False
            if slot_working_qs and cand_sig in slot_working_qs:
                qs_for_sig = slot_working_qs[cand_sig]
                if any(
                    not _witness_satisfies_slot_forbids(chosen[i], qs_for_sig[i])
                    for i in range(m)
                ):
                    return False
            return True
        b_idx = order[pos]
        for wit in pools[b_idx]:
            if compatible_with_chosen(b_idx, wit):
                chosen[b_idx] = wit
                if backtrack(pos + 1):
                    return True
                del chosen[b_idx]
        return False

    if backtrack(0):
        return [chosen[i] for i in range(m)]
    return None


def apply_pinned_slots(q: dict[str, Any], link_map: dict[int, int]) -> dict[str, Any]:
    """将指派的全局口坐标写入子块契约拷贝（仅收窄第 5 级 `格`，不改第 1~4 级规格）。"""
    out = copy.deepcopy(q)
    for pin in out.get("过界带") or []:
        fid = int(pin["id"])
        if fid in link_map:
            pin["格"] = int(link_map[fid])
    return out


def detect_dual_nontransport_mouth_conflicts(
    blocks: Sequence[dict[str, Any]],
    chosen: Sequence[Any],
    links: Sequence[SeamLink],
) -> list[dict[str, Any]]:
    """检测跨缝同一格对两侧同时使用非运输设备端口顶脸（真规则要求至少一侧是运输件）。"""
    conflicts: list[dict[str, Any]] = []
    for lk in links:
        ws = chosen[lk.src_block]
        wd = chosen[lk.dst_block]
        ps = ws.pins[lk.src_pin_idx]
        pd = wd.pins[lk.dst_pin_idx]
        s_nontrans = bool(ps.get("非运输顶线")) or (
            str(ps.get("本侧件", "传送带")) not in TRANSPORT_KINDS
        )
        d_nontrans = bool(pd.get("非运输顶线")) or (
            str(pd.get("本侧件", "传送带")) not in TRANSPORT_KINDS
        )
        if s_nontrans and d_nontrans:
            conflicts.append(
                {
                    "kind": "dual_nontransport_mouth",
                    "fid": lk.fid,
                    "src_block": lk.src_block,
                    "src_cell": [int(ps["位置"][0]), int(ps["位置"][1])],
                    "src_side": lk.src_side,
                    "dst_block": lk.dst_block,
                    "dst_cell": [int(pd["位置"][0]), int(pd["位置"][1])],
                    "dst_side": lk.dst_side,
                }
            )
    return conflicts


def detect_unexpected_seam_contacts(
    blocks: Sequence[dict[str, Any]],
    chosen: Sequence[Any],
    links: Sequence[SeamLink],
) -> list[dict[str, Any]]:
    """检测公共边上契约未申报却因正对（且至少一方为运输件，如边界桥对邻块闲置机器口）自动接通的意外通道。"""
    expected_directed: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    for lk in links:
        ps = chosen[lk.src_block].pins[lk.src_pin_idx]
        pd = chosen[lk.dst_block].pins[lk.dst_pin_idx]
        cs = (int(ps["位置"][0]), int(ps["位置"][1]))
        cd = (int(pd["位置"][0]), int(pd["位置"][1]))
        expected_directed.add((cs, cd))

    out_ports: dict[tuple[tuple[int, int], str], tuple[int, dict[str, Any]]] = {}
    in_ports: dict[tuple[tuple[int, int], str], tuple[int, dict[str, Any]]] = {}
    for b_idx, wit in enumerate(chosen):
        for ep in getattr(wit, "exposed_ports", None) or []:
            cell = (int(ep["格"][0]), int(ep["格"][1]))
            side = str(ep["边"])
            if bool(ep["出"]):
                out_ports[cell, side] = (b_idx, ep)
            else:
                in_ports[cell, side] = (b_idx, ep)

    conflicts: list[dict[str, Any]] = []
    for (c_out, side_out), (b_out, ep_out) in out_ports.items():
        c_in = step_cell(c_out, side_out)
        side_in = OPPOSITE_SIDE[side_out]
        peer = in_ports.get((c_in, side_in))
        if peer is None:
            continue
        b_in, ep_in = peer
        if b_in == b_out:
            continue
        if (c_out, c_in) in expected_directed:
            continue
        k_out = str(ep_out.get("种类", ""))
        k_in = str(ep_in.get("种类", ""))
        if k_out in TRANSPORT_KINDS or k_in in TRANSPORT_KINDS:
            conflicts.append(
                {
                    "kind": "unexpected_seam_contact",
                    "out_block": b_out,
                    "out_cell": [c_out[0], c_out[1]],
                    "out_side": side_out,
                    "out_unit_kind": k_out,
                    "in_block": b_in,
                    "in_cell": [c_in[0], c_in[1]],
                    "in_side": side_in,
                    "in_unit_kind": k_in,
                }
            )
    return conflicts


def detect_cross_block_transport_cycles(
    blocks: Sequence[dict[str, Any]],
    chosen: Sequence[Any],
    links: Sequence[SeamLink],
) -> list[list[dict[str, Any]]]:
    """检测不经过任何非运输设施、仅由各块纯借道过路带首尾拼成的跨块纯运输死圈。"""
    internal_seam_pairs: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    for lk in links:
        ps = chosen[lk.src_block].pins[lk.src_pin_idx]
        pd = chosen[lk.dst_block].pins[lk.dst_pin_idx]
        internal_seam_pairs.add(
            ((int(ps["位置"][0]), int(ps["位置"][1])), (int(pd["位置"][0]), int(pd["位置"][1])))
        )

    next_edges: dict[
        tuple[tuple[int, int], tuple[int, int]],
        list[tuple[tuple[tuple[int, int], tuple[int, int]], int]],
    ] = defaultdict(list)

    for b_idx, (q, wit) in enumerate(zip(blocks, chosen)):
        x0, y0, w, h = (int(v) for v in q["框"])
        in_frame = lambda pt: x0 <= pt[0] < x0 + w and y0 <= pt[1] < y0 + h
        facility_cells: set[tuple[int, int]] = set()
        for row in wit.manifest.get("施工") or []:
            k0 = row["种类"][0] if isinstance(row["种类"], list) else str(row["种类"])
            if k0 in ("制造", "协议核心", "仓库取货口", "协议储存箱"):
                px, py = int(row["位置"][0]), int(row["位置"][1])
                if k0 == "制造":
                    aw, ah = UNIT_SIZES[row["种类"][1]]
                    if SIDES.index(row["种类"][2]) % 2 == 1:
                        aw, ah = ah, aw
                elif k0 == "仓库取货口":
                    wlen = UNIT_SIZES["仓库取货口"][0]
                    aw, ah = (1, wlen) if row["种类"][1] in ("右", "左") else (wlen, 1)
                else:
                    aw, ah = UNIT_SIZES[k0]
                for gx in range(px, px + aw):
                    for gy in range(py, py + ah):
                        facility_cells.add((gx, gy))

        for net in getattr(wit, "nets", None) or []:
            raw_path = net.get("路径") or []
            if len(raw_path) < 3:
                continue
            pts = [(int(c[0]), int(c[1])) for c in raw_path]
            if not in_frame(pts[0]) and not in_frame(pts[-1]):
                in_edge = (pts[0], pts[1])
                out_edge = (pts[-2], pts[-1])
                if (
                    in_edge in internal_seam_pairs
                    and out_edge in internal_seam_pairs
                    and pts[1] not in facility_cells
                    and pts[-2] not in facility_cells
                ):
                    next_edges[in_edge].append((out_edge, b_idx))

    visited: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    on_stack: dict[tuple[tuple[int, int], tuple[int, int]], int] = {}
    stack_nodes: list[tuple[tuple[tuple[int, int], tuple[int, int]], int]] = []
    cycles: list[list[dict[str, Any]]] = []

    def dfs(u: tuple[tuple[int, int], tuple[int, int]]) -> None:
        visited.add(u)
        on_stack[u] = len(stack_nodes)
        for v, via_block in next_edges.get(u, ()):
            if v in on_stack:
                idx = on_stack[v]
                ring = stack_nodes[idx:] + [(u, via_block)]
                cycles.append(
                    [
                        {"block": b, "seam_edge": [list(e[0]), list(e[1])]}
                        for e, b in ring
                    ]
                )
            elif v not in visited:
                stack_nodes.append((u, via_block))
                dfs(v)
                stack_nodes.pop()
        on_stack.pop(u, None)

    for node in list(next_edges.keys()):
        if node not in visited:
            dfs(node)
    return cycles


def _pole_cells(p: tuple[int, int]) -> set[tuple[int, int]]:
    px, py = int(p[0]), int(p[1])
    pw, ph = UNIT_SIZES["供电桩"]
    return {(px + dx, py + dy) for dx in range(pw) for dy in range(ph)}


def _extract_powered_unit_rects(witness: Any) -> list[tuple[int, int, int, int]]:
    """提取见证内所有需电设备（制造机、协议储存箱）的全局占格矩形。"""
    rects: list[tuple[int, int, int, int]] = []
    for row in witness.manifest.get("施工") or []:
        kind = row["种类"]
        k0 = kind[0] if isinstance(kind, list) else str(kind)
        if k0 == "制造":
            mk, facing = str(kind[1]), str(kind[2])
            aw, ah = UNIT_SIZES[mk]
            if SIDES.index(facing) % 2 == 1:
                aw, ah = ah, aw
            rects.append((int(row["位置"][0]), int(row["位置"][1]), aw, ah))
        elif k0 == "协议储存箱":
            bw, bh = UNIT_SIZES["协议储存箱"]
            rects.append((int(row["位置"][0]), int(row["位置"][1]), bw, bh))
    return rects


def resolve_poles_min_cover_cpsat(
    parent_q: dict[str, Any],
    blocks: Sequence[dict[str, Any]],
    chosen: Sequence[Any],
    *,
    budget_s: float | None = None,
    work: Work | None = None,
) -> tuple[list[tuple[int, int]] | None, list[dict[str, Any]]]:
    """用微型 CP-SAT 精确求解最小集合覆盖不重叠共享桩（替代贪心极大独立集）。"""
    pw_pole, ph_pole = UNIT_SIZES["供电桩"]
    w_root, h_root = (int(v) for v in parent_q.get("根框", [70, 70]))
    px0, py0, pw, ph = (int(v) for v in parent_q["框"])
    enforce_parent_frame = ([px0, py0, pw, ph] == [0, 0, w_root, h_root]) or (
        str((parent_q.get("供电") or {}).get("mode", "")) == "self_contained"
    )

    global_reserves = {
        (gx, gy)
        for q in [parent_q, *blocks]
        for rx, ry, rw, rh in (q.get("空地") or [])
        for gx in range(int(rx), int(rx) + int(rw))
        for gy in range(int(ry), int(ry) + int(rh))
    }

    non_pole_occupied: list[set[tuple[int, int]]] = []
    pole_owners: dict[tuple[int, int], list[int]] = defaultdict(list)
    pwr = parent_q.get("供电") or {}
    fixed = {tuple(p) for p in pwr.get("fixed_poles", ())} if pwr.get("mode") != "relaxed_ignore" else set()
    for pole in fixed:
        pole_owners[pole] = []
    for b_idx, wit in enumerate(chosen):
        b_poles = {(int(p[0]), int(p[1])) for p in (getattr(wit, "poles", None) or [])}
        for row in wit.manifest.get("施工") or []:
            k0 = row["种类"][0] if isinstance(row["种类"], list) else str(row["种类"])
            if k0 == "供电桩":
                b_poles.add((int(row["位置"][0]), int(row["位置"][1])))
        own_pcells = set().union(*(_pole_cells(p) for p in b_poles)) if b_poles else set()
        occ = {(int(c[0]), int(c[1])) for c in (getattr(wit, "occupied_cells", None) or set())}
        non_pole_occupied.append(occ - own_pcells)
        for p in b_poles:
            pole_owners[p].append(b_idx)

    hard_conflicts: list[dict[str, Any]] = []
    surviving_poles: list[tuple[int, int]] = []
    for pole, owners in sorted(pole_owners.items()):
        if not owners:
            owners = [0]
        px, py = pole
        p_cells = _pole_cells(pole)
        if px < 0 or py < 0 or px + pw_pole > w_root or py + ph_pole > h_root:
            for ob in owners:
                hard_conflicts.append({"owner": ob, "pole": [px, py], "reason": "out_of_root", "peer": None})
            continue
        if enforce_parent_frame and (
            px < px0 or py < py0 or px + pw_pole > px0 + pw or py + ph_pole > py0 + ph
        ):
            for ob in owners:
                hard_conflicts.append({"owner": ob, "pole": [px, py], "reason": "out_of_frame", "peer": None})
            continue
        if p_cells & global_reserves:
            for ob in owners:
                hard_conflicts.append({"owner": ob, "pole": [px, py], "reason": "hit_reserve", "peer": None})
            continue
        hit_blocks = [j for j in range(len(blocks)) if p_cells & non_pole_occupied[j]]
        if hit_blocks:
            for ob in owners:
                hard_conflicts.append(
                    {"owner": ob, "pole": [px, py], "reason": "hit_body_or_track", "peer": hit_blocks[0]}
                )
            continue
        surviving_poles.append(pole)

    all_units = [
        (b_idx, u_rect)
        for b_idx, wit in enumerate(chosen)
        for u_rect in _extract_powered_unit_rects(wit)
    ]
    if fixed.difference(surviving_poles):
        return None, [c for c in hard_conflicts if tuple(c["pole"]) in fixed]
    if not all_units:
        return sorted(fixed), []

    has_pole_overlap = False
    model = cp.CpModel()
    p_vars = {p: model.new_bool_var(f"p_{p[0]}_{p[1]}") for p in surviving_poles}
    for p in fixed:
        model.add(p_vars[p] == 1)
    for i_p in range(len(surviving_poles)):
        p1 = surviving_poles[i_p]
        c1 = _pole_cells(p1)
        for j_p in range(i_p + 1, len(surviving_poles)):
            p2 = surviving_poles[j_p]
            if c1 & _pole_cells(p2):
                has_pole_overlap = True
                model.add(p_vars[p1] + p_vars[p2] <= 1)

    uncovered_blocks: set[int] = set()
    for b_idx, u_rect in all_units:
        cov = [p_vars[p] for p in surviving_poles if _pole_covers_unit_rect(p, u_rect)]
        if not cov:
            uncovered_blocks.add(b_idx)
        else:
            model.add(sum(cov) >= 1)

    if not uncovered_blocks:
        if not has_pole_overlap:
            return sorted(surviving_poles), []
        model.minimize(sum(p_vars.values()))
        solver = cp.CpSolver()
        solver.parameters.num_workers = 1
        if budget_s is not None:
            solver.parameters.max_time_in_seconds = max(0.01, float(budget_s))
        st = work.solve("poles", solver, model) if work else solver.solve(model)
        if st in (cp.OPTIMAL, cp.FEASIBLE):
            chosen_poles = sorted(p for p, v in p_vars.items() if solver.value(v))
            return chosen_poles, []

    overlap_conflicts: list[dict[str, Any]] = []
    for i_p, p1 in enumerate(surviving_poles):
        c1 = _pole_cells(p1)
        if any(
            c1 & _pole_cells(surviving_poles[j_p])
            for j_p in range(len(surviving_poles))
            if j_p != i_p
        ):
            for ob in pole_owners[p1]:
                overlap_conflicts.append(
                    {"owner": ob, "pole": [p1[0], p1[1]], "reason": "pole_overlap", "peer": None}
                )

    rel = [
        c
        for c in (hard_conflicts + overlap_conflicts)
        if (not uncovered_blocks or c["owner"] in uncovered_blocks)
    ]
    return None, (rel if rel else (hard_conflicts + overlap_conflicts))


def resolve_shared_poles_or_conflicts(
    parent_q: dict[str, Any],
    blocks: Sequence[dict[str, Any]],
    chosen: Sequence[Any],
) -> tuple[list[tuple[int, int]] | None, list[dict[str, Any]]]:
    """共享桩精确最小集合覆盖消解兼容入口（直接委托 `resolve_poles_min_cover_cpsat`）。"""
    return resolve_poles_min_cover_cpsat(parent_q, blocks, chosen)


def merge_witnesses_to_parent(
    parent_q: dict[str, Any],
    blocks: Sequence[dict[str, Any]],
    chosen: Sequence[Any],
    links: Sequence[SeamLink],
    outer_entries: Sequence[tuple[int, int, dict[str, Any]]],
    unique_poles: Sequence[tuple[int, int]],
) -> Any:
    """将已消解所有冲突的子块见证列表合成为父块的单个复合 `LeafWitness`（无任何框外试箱）。"""
    merged_construction: list[dict[str, Any]] = []
    merged_opening: list[list[Any]] = []
    occupied_cells: set[tuple[int, int]] = set()
    merged_bodies: list[dict[str, Any]] = []

    seen_poles: set[tuple[int, int]] = set()
    fixed_poles = {tuple(p) for p in parent_q.get("供电", {}).get("fixed_poles", ())}
    for px, py in sorted(set(unique_poles)):
        seen_poles.add((px, py))
        pole_name = f"桩@{px},{py}"
        merged_construction.append(
            {"种类": ["供电桩"], "名": pole_name, "位置": [int(px), int(py)]}
        )
        occupied_cells |= _pole_cells((px, py))
        merged_bodies.append(
            {"kind": "供电桩", "name": pole_name, "x": int(px), "y": int(py), "d": 0, "active": True}
        )

    names_by_block: list[dict[str, str]] = []
    used_names: set[str] = {f"桩@{px},{py}" for px, py in seen_poles}
    for b_idx, (q, wit) in enumerate(zip(blocks, chosen)):
        bx, by, _, _ = (int(v) for v in q["框"])
        prefix = f"区{b_idx}_{bx}_{by}/"
        name_map: dict[str, str] = {}

        own_poles = {(int(p[0]), int(p[1])) for p in (getattr(wit, "poles", None) or [])}
        for row in wit.manifest.get("施工") or []:
            kind = row["种类"]
            k0 = kind[0] if isinstance(kind, list) else str(kind)
            if k0 == "供电桩":
                own_poles.add((int(row["位置"][0]), int(row["位置"][1])))
                continue
            new_row = copy.deepcopy(row)
            if "名" in new_row and new_row["名"] is not None:
                old_name = str(new_row["名"])
                cand_name = old_name if old_name not in used_names else (prefix + old_name)
                while cand_name in used_names:
                    cand_name = prefix + cand_name
                used_names.add(cand_name)
                name_map[old_name] = cand_name
                new_row["名"] = cand_name
            merged_construction.append(new_row)

        names_by_block.append(name_map)
        for act in wit.manifest.get("开局") or []:
            new_act = list(act)
            if len(new_act) >= 2 and isinstance(new_act[1], str) and new_act[1] in name_map:
                new_act[1] = name_map[new_act[1]]
            merged_opening.append(new_act)

        own_pole_cells = set().union(*(_pole_cells(p) for p in own_poles)) if own_poles else set()
        for c in getattr(wit, "occupied_cells", None) or set():
            pt = (int(c[0]), int(c[1]))
            if pt not in own_pole_cells:
                occupied_cells.add(pt)
        for b in getattr(wit, "bodies", None) or []:
            if b.get("kind") != "供电桩":
                merged_bodies.append(dict(b))

    px0, py0, pw, ph = (int(v) for v in parent_q["框"])
    in_parent = lambda pt: px0 <= pt[0] < px0 + pw and py0 <= pt[1] < py0 + ph

    outer_pool_by_fid: dict[int, tuple[int, int, dict[str, Any]]] = {}
    outer_pool_by_tag: dict[tuple[str, str, str, int], deque[tuple[int, int, dict[str, Any]]]] = defaultdict(deque)
    for b_idx, p_idx, pin_spec in outer_entries:
        w_pin = chosen[b_idx].pins[p_idx]
        fid = int(pin_spec["id"])
        outer_pool_by_fid[fid] = (b_idx, p_idx, w_pin)
        tag = (str(pin_spec["边"]), str(pin_spec["向"]), str(pin_spec["货"]), int(pin_spec["速"]))
        outer_pool_by_tag[tag].append((b_idx, p_idx, w_pin))

    parent_pins: list[dict[str, Any]] = []
    for idx, p_req in enumerate(parent_q.get("过界带") or []):
        req_fid = int(p_req["id"])
        if req_fid in outer_pool_by_fid:
            _, _, w_pin = outer_pool_by_fid.pop(req_fid)
        else:
            tag = (str(p_req["边"]), str(p_req["向"]), str(p_req["货"]), int(p_req["速"]))
            _, _, w_pin = outer_pool_by_tag[tag].popleft()
        new_pin = dict(w_pin)
        new_pin["id"] = req_fid
        new_pin["index"] = idx
        parent_pins.append(new_pin)

    parent_exposed: list[dict[str, Any]] = []
    for wit in chosen:
        for ep in getattr(wit, "exposed_ports", None) or []:
            out_nb = (int(ep["外邻格"][0]), int(ep["外邻格"][1]))
            if not in_parent(out_nb):
                parent_exposed.append(dict(ep))

    # 两点直连时，送货网和接货网都以同一条边起头。用目标块身份
    # 区分入缝与出缝，沿实体通道逐段拼接，保留首尾真实设备名。
    incoming = {}
    for lk in links:
        ps = chosen[lk.src_block].pins[lk.src_pin_idx]
        pd = chosen[lk.dst_block].pins[lk.dst_pin_idx]
        incoming[tuple(ps["位置"]), tuple(pd["位置"])] = lk.dst_block

    starts = []
    continuations = {}
    for idx, wit in enumerate(chosen):
        names = names_by_block[idx]
        for net in getattr(wit, "nets", None) or []:
            path = [list(pt) for pt in net["路径"]]
            entry = dict(net, 路径=path)
            for key in ("从", "到"):
                label = net.get(key, "")
                entry[key] = names.get(label, label)
            edge = (tuple(path[0]), tuple(path[1]))
            if incoming.get(edge) == idx:
                continuations[edge] = entry
            else:
                starts.append(entry)

    stitched_nets = []
    for net in starts:
        path = net["路径"]
        while (nxt := continuations.pop((tuple(path[-2]), tuple(path[-1])), None)) is not None:
            path.extend(nxt["路径"][2:])
            net["到"] = nxt["到"]
        stitched_nets.append(net)

    manifest = {"版本": 1, "施工": merged_construction, "开局": merged_opening}
    try:
        from .leaf import LeafWitness

        return LeafWitness(
            manifest=manifest,
            pins=parent_pins,
            poles=sorted(seen_poles),
            new_poles=sorted(seen_poles - fixed_poles),
            occupied_cells=occupied_cells,
            exposed_ports=parent_exposed,
            nets=stitched_nets,
            bodies=merged_bodies,
            engine="seam_join",
        )
    except Exception:
        return _FallbackWitness(
            manifest=manifest,
            pins=parent_pins,
            poles=sorted(seen_poles),
            new_poles=sorted(seen_poles - fixed_poles),
            occupied_cells=occupied_cells,
            exposed_ports=parent_exposed,
            nets=stitched_nets,
            bodies=merged_bodies,
            engine="seam_join",
        )


@dataclass
class _FallbackWitness:
    manifest: dict[str, Any]
    pins: list[dict[str, Any]]
    poles: list[tuple[int, int]]
    new_poles: list[tuple[int, int]]
    occupied_cells: set[tuple[int, int]]
    exposed_ports: list[dict[str, Any]]
    nets: list[dict[str, Any]]
    bodies: list[dict[str, Any]]
    engine: str = "seam_join"
    witness_id: str | None = None


def verify_assembled_seam_drawing(
    parent_q: dict[str, Any],
    blocks: Sequence[dict[str, Any]],
    chosen: Sequence[Any],
    links: Sequence[SeamLink],
    composite_witness: Any,
    timeout_s: float | None = None,
) -> tuple[bool, AcceptanceReport, list[str]]:
    """调用 `endfield-sim` 对合拢后的复合清单做零试箱权威核验，并逐条核查内部跨缝连通与零额外串线。"""
    is_closed = len(parent_q.get("过界带") or []) == 0
    allow_outer = str((parent_q.get("供电") or {}).get("mode", "")) != "self_contained"
    sim_kw: dict[str, Any] = {
        "zero_step": is_closed,
        "frame": parent_q["框"],
        "extra_reserves": parent_q.get("空地") or [],
        "allow_outer_poles": allow_outer,
    }
    if timeout_s is not None:
        sim_kw["timeout_s"] = max(1.0, float(timeout_s))
    rep = run_simulator_check(composite_witness.manifest, **sim_kw)
    if not rep.passed or rep.drawing is None:
        return False, rep, list(rep.reasons)

    cell_owner: dict[tuple[int, int], int] = {}
    for b_idx, q in enumerate(blocks):
        bx, by, bw, bh = (int(v) for v in q["框"])
        for gx in range(bx, bx + bw):
            for gy in range(by, by + bh):
                cell_owner[gx, gy] = b_idx

    connected_ports: set[tuple[tuple[int, int], str, bool]] = set()
    for unit in rep.drawing.get("摆件") or []:
        for port in unit.get("端口") or []:
            if port.get("接通"):
                g_pt = (int(port["格"][0]), int(port["格"][1]))
                connected_ports.add((g_pt, str(port["边"]), bool(port["出"])))

    expected_directed: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    seam_errors: list[str] = []
    for lk in links:
        ps = chosen[lk.src_block].pins[lk.src_pin_idx]
        pd = chosen[lk.dst_block].pins[lk.dst_pin_idx]
        cs = (int(ps["位置"][0]), int(ps["位置"][1]))
        cd = (int(pd["位置"][0]), int(pd["位置"][1]))
        expected_directed.add((cs, cd))
        if (cs, lk.src_side, True) not in connected_ports or (
            cd,
            lk.dst_side,
            False,
        ) not in connected_ports:
            seam_errors.append(
                f"跨缝连接 fid={lk.fid} (块{lk.src_block} {cs}->{lk.dst_block} {cd}) 在模拟器中未接通"
            )

    for c_pt, side, is_out in connected_ports:
        if not is_out:
            continue
        nb_pt = step_cell(c_pt, side)
        ob1 = cell_owner.get(c_pt)
        ob2 = cell_owner.get(nb_pt)
        if ob1 is not None and ob2 is not None and ob1 != ob2:
            if (c_pt, nb_pt) not in expected_directed:
                seam_errors.append(
                    f"块{ob1}与块{ob2}交界处出现未申报的额外跨缝通道: {c_pt} -> {nb_pt}"
                )

    if seam_errors:
        rep.passed = False
        rep.static_zero_ok = False
        rep.score = (0, 0)
        rep.reasons.extend(seam_errors)
        return False, rep, seam_errors
    return True, rep, []


def _inject_static_illegal_poles(
    parent_q: dict[str, Any], working_qs: list[dict[str, Any]], mobility: Mobility = FIXED
) -> None:
    """对 `relaxed_shared_pool` 子块预先排除静态必违法的越父框桩与撞全局固定设施（空地/核心/墙口）的候选桩。"""
    pw_pole, ph_pole = UNIT_SIZES["供电桩"]
    cw_core, ch_core = UNIT_SIZES["协议核心"]
    wlen_wall = UNIT_SIZES["仓库取货口"][0]
    w_root, h_root = (int(v) for v in parent_q.get("根框", [70, 70]))
    px0, py0, pw, ph = (int(v) for v in parent_q["框"])
    enforce_parent_frame = ([px0, py0, pw, ph] == [0, 0, w_root, h_root]) or (
        str((parent_q.get("供电") or {}).get("mode", "")) == "self_contained"
    )

    static_obs: list[tuple[int, int, int, int]] = []
    # 未选定位置的设施由各次具体求解和最终选桩检查。跨区空地没有单独的移动权。
    movable = [mobility.for_block(b) for b in working_qs]
    moving_core = any(s.core for s in movable)
    moving_empty = any(s.reserve_size for s in movable)
    for q in [parent_q, *working_qs]:
        if not moving_empty:
            static_obs.extend(tuple(r) for r in q.get("空地") or [])
        if q.get("核心") and not moving_core:
            cx, cy = q["核心"]["左上"]
            static_obs.append((int(cx), int(cy), cw_core, ch_core))
        for wp in q.get("墙口") or []:
            if wp["边"] == "左":
                static_obs.append((0, int(wp["起"]), 1, wlen_wall))
            else:
                static_obs.append((int(wp["起"]), h_root - 1, wlen_wall, 1))

    for qb in working_qs:
        pwr = qb.get("供电") or {}
        if pwr.get("mode") != "relaxed_shared_pool":
            continue
        bx, by, bw, bh = (int(v) for v in qb["框"])
        lo_x = max(0, bx - 6)
        hi_x = min(w_root - pw_pole, bx + bw + 4)
        lo_y = max(0, by - 6)
        hi_y = min(h_root - ph_pole, by + bh + 4)
        fp_list = pwr.setdefault("forbidden_poles", [])
        fp_set = {(int(p[0]), int(p[1])) for p in fp_list}
        for gx in range(lo_x, hi_x + 1):
            for gy in range(lo_y, hi_y + 1):
                if (gx, gy) in fp_set:
                    continue
                illegal = False
                if enforce_parent_frame and (
                    gx < px0 or gy < py0 or gx + pw_pole > px0 + pw or gy + ph_pole > py0 + ph
                ):
                    illegal = True
                elif any(rects_overlap((gx, gy, pw_pole, ph_pole), obs) for obs in static_obs):
                    illegal = True
                if illegal:
                    fp_set.add((gx, gy))
                    fp_list.append([gx, gy])


@obs.observe_join
def solve_and_join_children(
    parent_q: dict[str, Any],
    blocks: Sequence[dict[str, Any]],
    *,
    cut_library: CutLibrary | None = None,
    witness_hub: Any | None = None,
    solve_leaf_fn: Callable[..., Any] | None = None,
    prove_relaxed_fn: Callable[..., bool] | None = None,
    initial_pools: dict[int, list[Any]] | None = None,
    initial_obs_s: dict[int, float] | None = None,
    interface_policy: InterfacePolicy | str = InterfacePolicy.PARALLEL_POOL_JOIN,
    power_policy: PowerPolicy | str = PowerPolicy.SHARED_RELAXED_CUT,
    budget_s: float,
    per_child_budget_s: float | None = None,
    cancel_on_unknown: bool | None = None,
    allow_composite_concentration: bool = True,
    max_witnesses: int = 1,
    workers: int = 1,
    threads_per_leaf: int = 1,
    hw: Any | None = None,
    core_ids: Sequence[int] | None = None,
    max_conflict_rounds: int | None = None,
    mobility: Mobility = FIXED,
    session: JoinSession | None = None,
    work: Work | None = None,
) -> SeamJoinResult:
    """`A_SingleClean_K1` 零魔数跨缝合拢流水线（含复合 AND 兄弟前置全员 Exact L1+ 快筛、集中配核与 UNKNOWN 立即止损）。"""
    t0 = monotonic()
    if solve_leaf_fn is None:
        from .leaf import solve_leaf as solve_leaf_fn  # type: ignore
    if prove_relaxed_fn is None:
        try:
            from .leaf import prove_relaxation_infeasible as prove_relaxed_fn  # type: ignore
        except Exception:
            prove_relaxed_fn = None

    from .bare_table import check_arith_l1_plus_infeasible, solve_l1_plus_cpsat
    from .leaf import prove_relaxation_infeasible as _default_prove_relaxation
    from .parallel import (
        HardwareProfile,
        _compute_block_rho,
        execute_subblock_batch,
        is_atomic_leaf,
    )

    ipol = (
        InterfacePolicy(interface_policy)
        if not isinstance(interface_policy, InterfacePolicy)
        else interface_policy
    )
    ppol = (
        PowerPolicy(power_policy)
        if not isinstance(power_policy, PowerPolicy)
        else power_policy
    )
    power_scope_for_cuts = (
        "self_contained"
        if ppol == PowerPolicy.SELF_CONTAINED
        else "relaxed_ignore"
    )

    eff_budget = max(0.0, float(budget_s))
    deadline = t0 + eff_budget
    blocks_list = [copy.deepcopy(q) for q in blocks]
    m = len(blocks_list)

    if hw is not None and isinstance(hw, HardwareProfile):
        lane_hw = hw.for_single_lane()
    else:
        n_cores = len(core_ids) if core_ids else max(1, int(workers) * max(1, int(threads_per_leaf)))
        lane_hw = HardwareProfile.detect(
            total_workers=n_cores,
            enable_portfolio=False,
            affinity_cores=core_ids,
        )
    eff_lane_cores: list[int] | None = (
        [int(c) for c in core_ids]
        if core_ids
        else (list(lane_hw.allowed_cores) if lane_hw.allowed_cores else None)
    )

    links, outer_entries = extract_internal_links(blocks_list)
    working_qs = [copy.deepcopy(q) for q in blocks_list]
    _inject_static_illegal_poles(parent_q, working_qs, mobility)
    variable = {i for i, b in enumerate(working_qs) if mobility.for_block(b).active}

    pools: dict[int, list[Any]] = {
        i: list((initial_pools or {}).get(i, ())) for i in range(m)
    }
    block_obs_s: dict[int, float] = {
        int(k): float(v) for k, v in (initial_obs_s or {}).items()
    }
    notes: list[str] = []
    cuts_added = 0
    forbidden_slot_sets = session.forbidden if session else set()

    if ipol == InterfacePolicy.UPPER_PINNED and links:
        pre_slots = propose_slots_micro_cpsat(
            working_qs,
            links,
            pools,
            forbidden_slot_sets,
            budget_s=max(0.01, deadline - monotonic()),
            work=work,
        )
        if pre_slots is None:
            dt_now = round(monotonic() - t0, 4)
            return SeamJoinResult(
                status="SEAM_CONFLICT",
                notes=["UPPER_PINNED 公共边可用格不足"],
                elapsed_s=dt_now,
                verified_time_s=dt_now,
            )
        working_qs = [apply_pinned_slots(q, pre_slots) for q in working_qs]

    # Stage A: 先查永久割库与 WitnessHub，再对缺失见证子块在整车道跑 S4 零饥饿单整洁见证（K=1）
    if ipol == InterfacePolicy.CORRIDOR_BUFFER:
        func_indices = [i for i in range(m) if not pools[i] and not _is_corridor_block(working_qs[i])]
        corr_indices = [i for i in range(m) if not pools[i] and _is_corridor_block(working_qs[i])]
    else:
        func_indices = [i for i in range(m) if not pools[i]]
        corr_indices = []

    has_composite = bool(allow_composite_concentration) and any(
        not is_atomic_leaf(q) for q in blocks_list
    )
    eff_cancel_on_unknown = (
        has_composite if cancel_on_unknown is None else bool(cancel_on_unknown)
    )

    def reuse_layout(idx: int, *, sync: bool = False) -> bool:
        if witness_hub is None:
            return False
        hits = witness_hub.lookup_witnesses(working_qs[idx], max_witnesses=1, force_sync=sync)
        if not hits:
            return False
        pools[idx].extend(hits)
        block_obs_s.setdefault(idx, 0.0)
        return True

    # 前置全员快筛门禁 Pass 1：永久宽割库 -> WitnessHub 0ms 复用 -> 0ms 算术/Hall Exact L1+
    unhit_func: list[int] = []
    for idx_pos, b_i in enumerate(func_indices):
        # 有效摆法可直接复用。设施可动时只能用不依赖坐标的证明做否决。
        if b_i not in variable and cut_library is not None and ipol != InterfacePolicy.UPPER_PINNED:
            if hits := cut_library.violated_by(blocks_list[b_i]):
                obs.emit("cut_hit", index=b_i, ids=[r["id"] for r in hits])
                dt_now = round(monotonic() - t0, 4)
                return SeamJoinResult(
                    status="CHILD_INFEASIBLE",
                    pools=pools,
                    failed_indices=[b_i],
                    notes=[f"子块 {b_i} 命中永久宽割库"],
                    stats={"first_proof_s": dt_now, "precheck": "library", "attributed": True},
                    elapsed_s=dt_now,
                    verified_time_s=dt_now,
                )
        if reuse_layout(b_i, sync=idx_pos == 0):
            continue
        if ipol != InterfacePolicy.UPPER_PINNED:
            t_ar0 = monotonic()
            arith_bad, arith_rsn = check_arith_l1_plus_infeasible(
                blocks_list[b_i], free_facilities=b_i in variable
            )
            dt_ar = monotonic() - t_ar0
            if arith_bad:
                cut_cap_ar = (
                    min(deadline, monotonic() + float(per_child_budget_s))
                    if (per_child_budget_s is not None and float(per_child_budget_s) > 0.0)
                    else deadline
                )
                first_proof = monotonic() - t0
                cuts_added += record_l1_plus_failure(
                    cut_library,
                    blocks_list[b_i],
                    cut_cap_ar,
                    dt_ar,
                    "seam_pre_arith_l1_plus",
                    arith_rsn,
                )
                dt_now = round(monotonic() - t0, 4)
                return SeamJoinResult(
                    status="CHILD_INFEASIBLE",
                    pools=pools,
                    failed_indices=[b_i],
                    notes=[f"子块 {b_i} 前置 0ms 算术/Hall L1+ 证死 ({arith_rsn})"],
                    cuts_added=cuts_added,
                    stats={
                        "first_proof_s": first_proof,
                        "precheck": "arithmetic",
                        "attributed": True,
                    },
                    elapsed_s=dt_now,
                    verified_time_s=dt_now,
                )
        unhit_func.append(b_i)

    # 前置全员快筛门禁 Pass 2：复合大区按波次重装上阵前，统一按 rho 最紧优先跑毫秒级 solve_l1_plus_cpsat
    if has_composite and unhit_func and ipol != InterfacePolicy.UPPER_PINNED:
        ordered_pre = sorted(
            (i for i in unhit_func if i not in variable),
            key=lambda idx: (_compute_block_rho(working_qs[idx]), idx),
        )
        # 一份前置筛选窗口供整批共享。每解完一题只分配尚未花掉的部分。
        pre_deadline = deadline
        if per_child_budget_s is not None and per_child_budget_s > 0:
            pre_deadline = min(deadline, t0 + per_child_budget_s)
        for pos_pre, b_i in enumerate(ordered_pre):
            rem_pre = pre_deadline - monotonic()
            if rem_pre <= 0.0:
                break
            rem_cnt = max(1, len(ordered_pre) - pos_pre)
            bud_l1p = rem_pre / float(rem_cnt)
            t_lp0 = monotonic()
            st_lp, rsn_lp = solve_l1_plus_cpsat(
                blocks_list[b_i], budget_s=bud_l1p, workers=1
            )
            dt_lp = monotonic() - t_lp0
            if st_lp == "INFEASIBLE":
                cut_cap_lp = (
                    min(deadline, monotonic() + float(per_child_budget_s))
                    if (per_child_budget_s is not None and float(per_child_budget_s) > 0.0)
                    else deadline
                )
                first_proof = monotonic() - t0
                cuts_added += record_l1_plus_failure(
                    cut_library,
                    blocks_list[b_i],
                    cut_cap_lp,
                    dt_lp,
                    "seam_pre_l1_plus_cpsat",
                    rsn_lp,
                )
                dt_now = round(monotonic() - t0, 4)
                return SeamJoinResult(
                    status="CHILD_INFEASIBLE",
                    pools=pools,
                    failed_indices=[b_i],
                    notes=[f"子块 {b_i} 前置全员 Exact L1+ 二维刚体/矿格快筛证死 ({rsn_lp})"],
                    cuts_added=cuts_added,
                    stats={
                        "first_proof_s": first_proof,
                        "precheck": "packing",
                        "attributed": True,
                    },
                    elapsed_s=dt_now,
                    verified_time_s=dt_now,
                )

    todo_func = list(unhit_func)

    if todo_func:
        rem_stage_a = max(0.0, deadline - monotonic())
        before_batch = monotonic() - t0
        batch_a = execute_subblock_batch(
            todo_func,
            working_qs,
            stage_budget_s=rem_stage_a,
            per_block_budget_s=per_child_budget_s,
            deadline=deadline,
            hw=lane_hw,
            solve_leaf_fn=solve_leaf_fn,
            max_witnesses=1,
            cancel_on_infeasible=True,
            cancel_on_unknown=eff_cancel_on_unknown,
            lane_cores=eff_lane_cores,
            enable_boosters=True,
            allow_composite_concentration=allow_composite_concentration,
        )
        for k_idx, obs_v in batch_a.block_obs_s.items():
            block_obs_s[int(k_idx)] = float(obs_v)

        failed_infeas: list[int] = []
        unknown_list: list[int] = []
        for idx in todo_func:
            res = batch_a.results.get(idx)
            if res is None:
                unknown_list.append(idx)
                continue
            if idx not in block_obs_s:
                block_obs_s[idx] = float(getattr(res, "elapsed_s", 0.0))
            if getattr(res, "status", "") == "FEASIBLE" and getattr(res, "witnesses", None):
                pools[idx].extend(res.witnesses)
                if witness_hub is not None:
                    for wit in res.witnesses:
                        pose = getattr(wit, "placement", None)
                        actual = pose.apply(working_qs[idx]) if pose else working_qs[idx]
                        witness_hub.publish_witness(actual, wit)
            elif getattr(res, "proven_infeasible", False) and ipol != InterfacePolicy.UPPER_PINNED:
                if (
                    cut_library is not None
                    and not getattr(res, "attribution_attempted", False)
                    and not cut_library.violated_by(blocks_list[idx])
                ):
                    res_pmode = str(getattr(res, "power_mode", ""))
                    res_winner = str((getattr(res, "stats", None) or {}).get("winner", ""))
                    b_units = sum(
                        int(v) for v in (blocks_list[idx].get("规格") or {}).values()
                    ) + len(blocks_list[idx].get("成品箱") or [])
                    obs_i = block_obs_s.get(idx, 0.0)
                    use_pure_l1p = res_winner in ("arith_l1_plus", "relax_L1_plus") or (
                        b_units > C_LEAF_MAX and prove_relaxed_fn is _default_prove_relaxation
                    )
                    if use_pure_l1p:
                        eff_seam_prover: Any = prove_l1_plus_infeasible
                        eff_seam_dt: float | None = max(float(obs_i), 0.001)
                    else:
                        eff_seam_prover = prove_relaxed_fn
                        eff_seam_dt = float(obs_i) if obs_i > 0.0 else None
                    cut_bud_post = max(0.0, deadline - monotonic())
                    if per_child_budget_s is not None and float(per_child_budget_s) > 0.0:
                        cut_bud_post = min(cut_bud_post, float(per_child_budget_s))
                    rec = cut_library.record_infeasible(
                        blocks_list[idx],
                        already_proven_relaxed=(
                            res_pmode in ("relaxed_ignore", "self_contained")
                            and res_pmode == power_scope_for_cuts
                        ),
                        prove_fn=eff_seam_prover,
                        power_scope=power_scope_for_cuts,
                        budget_s=cut_bud_post,
                        prove_elapsed_s=eff_seam_dt,
                    )
                    if rec is not None:
                        cuts_added += 1
                failed_infeas.append(idx)
            elif getattr(res, "proven_infeasible", False) and ipol == InterfacePolicy.UPPER_PINNED:
                rec_up = None
                if cut_library is not None:
                    obs_u = block_obs_s.get(idx, 0.0)
                    rec_up = cut_library.record_infeasible(
                        blocks_list[idx],
                        already_proven_relaxed=False,
                        prove_fn=prove_relaxed_fn,
                        power_scope=power_scope_for_cuts,
                        budget_s=max(0.0, deadline - monotonic()),
                        prove_elapsed_s=(float(obs_u) if obs_u > 0.0 else None),
                    )
                if rec_up is not None:
                    cuts_added += 1
                    failed_infeas.append(idx)
                else:
                    dt_now = round(monotonic() - t0, 4)
                    return SeamJoinResult(
                        status="SEAM_CONFLICT",
                        pools=pools,
                        notes=[f"子块 {idx} 在 UPPER_PINNED 指定格下无解（整边放宽未证死）"],
                        block_obs_s=block_obs_s,
                        verified_time_s=dt_now,
                        elapsed_s=dt_now,
                    )
            else:
                unknown_list.append(idx)

        if failed_infeas:
            dt_now = round(monotonic() - t0, 4)
            return SeamJoinResult(
                status="CHILD_INFEASIBLE",
                pools=pools,
                failed_indices=failed_infeas,
                notes=[f"子块 {failed_infeas} 严格证无解"],
                stats={
                    "first_proof_s": (
                        before_batch + batch_a.first_proof_s
                        if batch_a.first_proof_s is not None
                        else None
                    ),
                    "attributed": all(
                        getattr(batch_a.results.get(i), "attribution_attempted", False)
                        for i in failed_infeas
                    ),
                    "terminals": batch_a.terminals,
                    "cancelled_early": batch_a.cancelled_early,
                    "boosters_launched": batch_a.boosters_launched,
                },
                block_obs_s=block_obs_s,
                verified_time_s=dt_now,
                cuts_added=cuts_added,
                elapsed_s=dt_now,
            )
        # 同一批刚交回的摆法可能也适用于超时块。按目标块的当前约束重新匹配，
        # 保留已经花掉的求解时间；无匹配时照常返回未定。
        if witness_hub is not None and unknown_list:
            unknown_list = [
                idx for idx in unknown_list if monotonic() >= deadline or not reuse_layout(idx)
            ]
        if unknown_list:
            dt_now = round(monotonic() - t0, 4)
            return SeamJoinResult(
                status="CHILD_UNKNOWN",
                pools=pools,
                terminal=batch_a.terminal if batch_a.terminal != obs.PROVEN else obs.UNDECIDED,
                unknown_indices=[
                    i
                    for i in unknown_list
                    if batch_a.terminals.get(i) not in (obs.NOT_STARTED, obs.CANCELLED)
                ],
                notes=[
                    f"子块未完成 {dict(Counter(batch_a.terminals.get(i,obs.UNDECIDED)for i in unknown_list))}"
                ],
                stats={
                    "cancelled_early": batch_a.cancelled_early,
                    "terminals": batch_a.terminals,
                    "trigger_unknown_idx": batch_a.trigger_unknown_idx,
                    "boosters_launched": batch_a.boosters_launched,
                },
                block_obs_s=block_obs_s,
                verified_time_s=dt_now,
                elapsed_s=dt_now,
            )

    if corr_indices:
        corr_slots: dict[int, int] = {}
        for lk in links:
            if lk.src_block in pools and pools[lk.src_block] and lk.dst_block in corr_indices:
                corr_slots[lk.fid] = _pin_coord_of(pools[lk.src_block][0], lk.src_pin_idx, working_qs[lk.src_block])
            elif lk.dst_block in pools and pools[lk.dst_block] and lk.src_block in corr_indices:
                corr_slots[lk.fid] = _pin_coord_of(pools[lk.dst_block][0], lk.dst_pin_idx, working_qs[lk.dst_block])
        corr_qs = [
            apply_pinned_slots(working_qs[i], corr_slots) if i in corr_indices else working_qs[i]
            for i in range(m)
        ]
        rem_corr = max(0.0, deadline - monotonic())
        batch_corr = execute_subblock_batch(
            corr_indices,
            corr_qs,
            stage_budget_s=rem_corr,
            deadline=deadline,
            hw=lane_hw,
            solve_leaf_fn=solve_leaf_fn,
            max_witnesses=1,
            cancel_on_infeasible=False,
            lane_cores=eff_lane_cores,
            enable_boosters=True,
        )
        for idx in corr_indices:
            res = batch_corr.results.get(idx)
            if res is not None and getattr(res, "status", "") == "FEASIBLE" and getattr(res, "witnesses", None):
                pools[idx].extend(res.witnesses)
                block_obs_s[idx] = float(batch_corr.block_obs_s.get(idx, getattr(res, "elapsed_s", 0.0)))
            else:
                dt_now = round(monotonic() - t0, 4)
                return SeamJoinResult(
                    status="SEAM_CONFLICT",
                    pools=pools,
                    conflict_pairs=[(lk.src_block, lk.dst_block) for lk in links if idx in (lk.src_block, lk.dst_block)],
                    notes=[f"走廊块 {idx} 未能接通功能块口位"],
                    block_obs_s=block_obs_s,
                    verified_time_s=dt_now,
                    elapsed_s=dt_now,
                )

    # 缓存命中没有提供重新布线所需的计时。全是命中时，在未用
    # 预算内按块均分首次尝试，不以查表的微秒数为求解预算。
    positive_obs = [v for v in block_obs_s.values() if v > 0.0]
    fallback_tau = (
        statistics.median(positive_obs)
        if positive_obs
        else max(0.0, deadline - monotonic()) / max(1, m)
    )

    def observed_or_default(bi: int) -> float:
        return block_obs_s.get(bi) or fallback_tau

    block_obs_ms = {i: max(1, round(observed_or_default(i) * 1000)) for i in range(m)}

    # Stage B + C: 微型精确选口 + 最小覆盖选桩 + 整车道批量消解（严格单调禁集收敛，0 硬编码轮数锁）
    if per_child_budget_s is not None and float(per_child_budget_s) > 0.0:
        bc_window = max(float(per_child_budget_s), float(fallback_tau))
        bc_deadline = min(deadline, monotonic() + bc_window)
    else:
        bc_deadline = deadline
    bc_timed_out = False
    unresolved: set[int] = set()

    conflict_pairs_seen: set[tuple[int, int]] = set()
    slot_working_qs = session.contracts if session else {}
    slot_prev_facts: dict[tuple[tuple[int, int], ...], set[tuple[Any, ...]]] = defaultdict(set)
    slot_failed_choices: dict[tuple[tuple[int, int], ...], set[tuple[Any, ...]]] = defaultdict(set)
    rounds = 0

    while True:
        if max_conflict_rounds is not None and rounds >= int(max_conflict_rounds):
            break
        if rounds > 0 and monotonic() >= bc_deadline:
            bc_timed_out = True
            break
        rounds += 1

        chosen = find_direct_pool_match(
            working_qs, links, pools, forbidden_slot_sets, slot_working_qs
        )
        current_slots: dict[int, int] | None = None

        if chosen is None:
            if monotonic() >= bc_deadline:
                bc_timed_out = True
                break
            current_slots = propose_slots_micro_cpsat(
                working_qs,
                links,
                pools,
                forbidden_slot_sets,
                block_obs_ms=block_obs_ms,
                budget_s=max(0.01, bc_deadline - monotonic()),
                work=work,
            )
            if current_slots is None:
                notes.append(f"轮{rounds}: 本次未找到更多候选口位")
                break

            slot_sig = tuple(sorted(current_slots.items()))
            cur_slot_qs = slot_working_qs.setdefault(
                slot_sig,
                [apply_pinned_slots(working_qs[i], current_slots) for i in range(m)],
            )

            chosen_temp: list[Any | None] = [None] * m
            need_resolve: list[int] = []
            for i in range(m):
                my_reqs = [
                    (lk.src_pin_idx, current_slots[lk.fid]) for lk in links if lk.src_block == i
                ] + [
                    (lk.dst_pin_idx, current_slots[lk.fid]) for lk in links if lk.dst_block == i
                ]
                hit_w = next(
                    (
                        w
                        for w in pools[i]
                        if all(_pin_coord_of(w, p_i, cur_slot_qs[i]) == tc for p_i, tc in my_reqs)
                        and _witness_satisfies_slot_forbids(w, cur_slot_qs[i])
                    ),
                    None,
                )
                if hit_w is not None:
                    chosen_temp[i] = hit_w
                else:
                    need_resolve.append(i)

            if need_resolve:
                if session:
                    return session.defer(slot_sig, need_resolve, pools)
                base_tau = max(observed_or_default(bi) for bi in need_resolve)
                step_cap = luby_multiplier(rounds) * base_tau
                rem_b = max(0.0, bc_deadline - monotonic())
                step_budget = min(rem_b, step_cap) if rem_b > 0.0 else 0.0
                if step_budget <= 0.0:
                    bc_timed_out = True
                    break
                sub_batch = execute_subblock_batch(
                    need_resolve,
                    cur_slot_qs,
                    stage_budget_s=step_budget,
                    per_block_budget_s=(step_budget if has_composite else None),
                    deadline=(bc_deadline if has_composite else (monotonic() + step_budget)),
                    hw=lane_hw,
                    solve_leaf_fn=solve_leaf_fn,
                    max_witnesses=1,
                    cancel_on_infeasible=True,
                    cancel_on_unknown=eff_cancel_on_unknown,
                    lane_cores=eff_lane_cores,
                    enable_boosters=True,
                    allow_composite_concentration=allow_composite_concentration,
                )
                slot_failed = False
                for idx_r in need_resolve:
                    lr_r = sub_batch.results.get(idx_r)
                    if (
                        lr_r is not None
                        and getattr(lr_r, "status", "") == "FEASIBLE"
                        and getattr(lr_r, "witnesses", None)
                    ):
                        obs_r = float(sub_batch.block_obs_s.get(idx_r, getattr(lr_r, "elapsed_s", fallback_tau)))
                        if obs_r > 0.0:
                            block_obs_s[idx_r] = obs_r
                            block_obs_ms[idx_r] = max(1, int(round(obs_r * 1000.0)))
                        pools[idx_r].insert(0, lr_r.witnesses[0])
                        chosen_temp[idx_r] = lr_r.witnesses[0]
                    else:
                        slot_failed = True
                        if not getattr(lr_r, "proven_infeasible", False):
                            unresolved.add(idx_r)
                        for lk in links:
                            if idx_r in (lk.src_block, lk.dst_block):
                                conflict_pairs_seen.add(
                                    tuple(sorted((lk.src_block, lk.dst_block)))
                                )
                        notes.append(f"轮{rounds}: 子块 {idx_r} 在候选对口格下未解通，切换口位组")
                if slot_failed:
                    forbidden_slot_sets.add(slot_sig)
                    continue
            chosen = [w for w in chosen_temp if w is not None]
            if len(chosen) != m:
                forbidden_slot_sets.add(slot_sig)
                continue
        else:
            current_slots = {
                lk.fid: _pin_coord_of(
                    chosen[lk.src_block], lk.src_pin_idx, working_qs[lk.src_block]
                )
                for lk in links
            }
            slot_sig = tuple(sorted(current_slots.items()))
            cur_slot_qs = slot_working_qs.setdefault(
                slot_sig,
                [apply_pinned_slots(working_qs[i], current_slots) for i in range(m)],
            )

        # Stage C: 同轮一次性检测全部顶脸、意外串线、死圈、共享桩冲突并批量并行重解
        pre_round_qs = [copy.deepcopy(q) for q in cur_slot_qs]
        touched_blocks: set[int] = set()
        flip_candidates_by_block: dict[int, tuple[tuple[Any, ...], bool]] = {}
        pole_conflict_records: list[dict[str, Any]] = []
        mouth_resolved_tags: list[str] = []

        mouth_cs = detect_dual_nontransport_mouth_conflicts(cur_slot_qs, chosen, links)
        for mc in mouth_cs:
            sb, db = int(mc["src_block"]), int(mc["dst_block"])
            conflict_pairs_seen.add(tuple(sorted((sb, db))))
            if _compute_block_rho(cur_slot_qs[sb]) >= _compute_block_rho(cur_slot_qs[db]):
                opts_m = [
                    (sb, mc["src_cell"], mc["src_side"]),
                    (db, mc["dst_cell"], mc["dst_side"]),
                ]
            else:
                opts_m = [
                    (db, mc["dst_cell"], mc["dst_side"]),
                    (sb, mc["src_cell"], mc["src_side"]),
                ]
            picked_m = None
            has_alt = False
            for idx_opt, (tb, cxy, s_str) in enumerate(opts_m):
                choice_key = ("m", tb, int(cxy[0]), int(cxy[1]), str(s_str))
                if choice_key not in slot_failed_choices[slot_sig]:
                    picked_m = (tb, [int(cxy[0]), int(cxy[1]), str(s_str)], choice_key)
                    if idx_opt == 0:
                        alt_tb, alt_cxy, alt_s = opts_m[1]
                        alt_key = ("m", alt_tb, int(alt_cxy[0]), int(alt_cxy[1]), str(alt_s))
                        has_alt = alt_key not in slot_failed_choices[slot_sig]
                    break
            if picked_m is not None:
                tb_use, f_item, c_key = picked_m
                flist = cur_slot_qs[tb_use]["边界规则"].setdefault("forbid_mouth_cells", [])
                if f_item not in flist:
                    flist.append(f_item)
                touched_blocks.add(tb_use)
                flip_candidates_by_block[tb_use] = (c_key, has_alt)
                mouth_resolved_tags.append(
                    f"轮{rounds}: 消解双侧非运输口顶脸 fid={mc['fid']} (块{tb_use} 禁顶 {f_item})"
                )

        unexp_cs = detect_unexpected_seam_contacts(cur_slot_qs, chosen, links)
        for uc in unexp_cs:
            ob, ib = int(uc["out_block"]), int(uc["in_block"])
            conflict_pairs_seen.add(tuple(sorted((ob, ib))))
            if uc["out_unit_kind"] == "桥接器":
                bc_list = cur_slot_qs[ob]["边界规则"].setdefault("forbid_bridge_cells", [])
                pt_item = [int(uc["out_cell"][0]), int(uc["out_cell"][1])]
                if pt_item not in bc_list:
                    bc_list.append(pt_item)
                touched_blocks.add(ob)
            elif uc["in_unit_kind"] == "桥接器":
                bc_list = cur_slot_qs[ib]["边界规则"].setdefault("forbid_bridge_cells", [])
                pt_item = [int(uc["in_cell"][0]), int(uc["in_cell"][1])]
                if pt_item not in bc_list:
                    bc_list.append(pt_item)
                touched_blocks.add(ib)
            else:
                if uc["out_unit_kind"] not in TRANSPORT_KINDS:
                    tb_u, cxy_u, s_u = ob, uc["out_cell"], uc["out_side"]
                else:
                    tb_u, cxy_u, s_u = ib, uc["in_cell"], uc["in_side"]
                f_item_u = [int(cxy_u[0]), int(cxy_u[1]), str(s_u)]
                flist_u = cur_slot_qs[tb_u]["边界规则"].setdefault("forbid_mouth_cells", [])
                if f_item_u not in flist_u:
                    flist_u.append(f_item_u)
                touched_blocks.add(tb_u)

        cycles = detect_cross_block_transport_cycles(cur_slot_qs, chosen, links)
        if cycles and not touched_blocks:
            for ring in cycles:
                r_blks = sorted({int(r["block"]) for r in ring})
                if len(r_blks) >= 2:
                    conflict_pairs_seen.add((r_blks[0], r_blks[1]))
            swapped_pool = False
            for rb in sorted({int(r["block"]) for ring in cycles for r in ring}):
                if len(pools[rb]) > 1:
                    pools[rb] = pools[rb][1:]
                    swapped_pool = True
                    break
            if not swapped_pool:
                forbidden_slot_sets.add(slot_sig)
                rb0 = int(cycles[0][0]["block"])
                pools[rb0] = [
                    w
                    for w in pools[rb0]
                    if any(
                        _pin_coord_of(w, p_i, cur_slot_qs[rb0]) != current_slots[fid]
                        for fid, p_i in (
                            [(lk.fid, lk.src_pin_idx) for lk in links if lk.src_block == rb0]
                            + [(lk.fid, lk.dst_pin_idx) for lk in links if lk.dst_block == rb0]
                        )
                    )
                ]
            notes.append(f"轮{rounds}: 检出跨块纯运输死圈，排除当前口位组合破环")
            continue

        try:
            actual_parent, actual_blocks = resolved_contracts(parent_q, cur_slot_qs, chosen)
        except ValueError as exc:
            notes.append(f"重选设施后父题冲突: {exc}")
            forbidden_slot_sets.add(slot_sig)
            continue
        unique_poles, pole_cs = resolve_poles_min_cover_cpsat(
            actual_parent,
            actual_blocks,
            chosen,
            budget_s=max(0.01, bc_deadline - monotonic()),
            work=work,
        )
        if unique_poles is None:
            # 忽略供电得到的摆法可能没有任何候选桩，无从用禁桩推动重解。
            if not pole_cs:
                notes.append(f"轮{rounds}: 现有候选桩无法覆盖机身")
                forbidden_slot_sets.add(slot_sig)
                continue
            pole_conflict_records = list(pole_cs)
            pw_p, ph_p = UNIT_SIZES["供电桩"]
            w_root_p, h_root_p = (int(v) for v in parent_q.get("根框", [70, 70]))
            peer_non_pole: list[set[tuple[int, int]]] = []
            for w_cur in chosen:
                bp = {(int(p[0]), int(p[1])) for p in (getattr(w_cur, "poles", None) or [])}
                p_occ = set().union(*(_pole_cells(p) for p in bp)) if bp else set()
                occ_c = {(int(c[0]), int(c[1])) for c in (getattr(w_cur, "occupied_cells", None) or set())}
                peer_non_pole.append(occ_c - p_occ)

            owners_to_fix = sorted({int(pc["owner"]) for pc in pole_cs})
            for pc in pole_cs:
                ob = int(pc["owner"])
                if pc.get("peer") is not None:
                    conflict_pairs_seen.add(tuple(sorted((ob, int(pc["peer"])))))
                bad_p = [int(pc["pole"][0]), int(pc["pole"][1])]
                fp_l = cur_slot_qs[ob]["供电"].setdefault("forbidden_poles", [])
                if bad_p not in fp_l:
                    fp_l.append(bad_p)
                touched_blocks.add(ob)

            # 一次性将与邻块当前非桩实体/走带相交的全部框外桩位记入 forbidden_poles（杜绝挪 1 格继续撞同一邻块机器）
            for ob in owners_to_fix:
                fp_l = cur_slot_qs[ob]["供电"].setdefault("forbidden_poles", [])
                fp_set = {(int(p[0]), int(p[1])) for p in fp_l}
                bx, by, bw, bh = (int(v) for v in cur_slot_qs[ob]["框"])
                other_occ = (
                    set().union(*(peer_non_pole[j] for j in range(m) if j != ob))
                    if m > 1
                    else set()
                )
                lo_x = max(0, bx - 6)
                hi_x = min(w_root_p - pw_p, bx + bw + 4)
                lo_y = max(0, by - 6)
                hi_y = min(h_root_p - ph_p, by + bh + 4)
                for gx in range(lo_x, hi_x + 1):
                    for gy in range(lo_y, hi_y + 1):
                        if (gx, gy) not in fp_set and (_pole_cells((gx, gy)) & other_occ):
                            fp_set.add((gx, gy))
                            fp_l.append([gx, gy])

        if touched_blocks:
            todo_b = sorted(touched_blocks)
            if session:
                return session.defer(slot_sig, todo_b, pools)
            base_tau_c = max(observed_or_default(bi) for bi in todo_b)
            step_cap_c = luby_multiplier(rounds) * base_tau_c
            rem_c = max(0.0, bc_deadline - monotonic())
            bud_c = min(rem_c, step_cap_c) if rem_c > 0.0 else 0.0
            if bud_c <= 0.0:
                bc_timed_out = True
                break

            cre_batch = execute_subblock_batch(
                todo_b,
                cur_slot_qs,
                stage_budget_s=bud_c,
                per_block_budget_s=(bud_c if has_composite else None),
                deadline=(bc_deadline if has_composite else (monotonic() + bud_c)),
                hw=lane_hw,
                solve_leaf_fn=solve_leaf_fn,
                max_witnesses=1,
                cancel_on_infeasible=False,
                lane_cores=eff_lane_cores,
                enable_boosters=True,
                allow_composite_concentration=allow_composite_concentration,
            )

            all_mod_ok = True
            failed_mod_blocks: list[int] = []
            for bi in todo_b:
                lr_c = cre_batch.results.get(bi)
                if (
                    lr_c is not None
                    and getattr(lr_c, "status", "") == "FEASIBLE"
                    and getattr(lr_c, "witnesses", None)
                ):
                    obs_c = float(cre_batch.block_obs_s.get(bi, getattr(lr_c, "elapsed_s", fallback_tau)))
                    if obs_c > 0.0:
                        block_obs_s[bi] = obs_c
                        block_obs_ms[bi] = max(1, int(round(obs_c * 1000.0)))
                    w_new = lr_c.witnesses[0]
                    # 置顶最新满足全部禁集的见证，并过滤掉违背禁顶口（含 exposed_ports）、禁桥格或禁供电桩集的旧池见证
                    kept_old = [
                        w
                        for w in pools[bi]
                        if _witness_satisfies_slot_forbids(w, cur_slot_qs[bi])
                    ]
                    pools[bi] = [w_new] + kept_old
                else:
                    all_mod_ok = False
                    if not getattr(lr_c, "proven_infeasible", False):
                        unresolved.add(bi)
                    failed_mod_blocks.append(bi)

            if all_mod_ok and mouth_resolved_tags:
                notes.extend(mouth_resolved_tags)

            # 若某个失败块是对称双侧顶脸的初选侧且对侧尚未尝试，翻转到对侧重试，不提前判死当前口位组
            can_flip_side = False
            if not all_mod_ok:
                for f_bi in failed_mod_blocks:
                    if f_bi in flip_candidates_by_block:
                        c_key, has_alt = flip_candidates_by_block[f_bi]
                        slot_failed_choices[slot_sig].add(c_key)
                        cur_slot_qs[f_bi] = copy.deepcopy(pre_round_qs[f_bi])
                        if has_alt:
                            can_flip_side = True
                if can_flip_side:
                    continue

            # 若某个紧块（如 3x3 满载块）必须借用骑线桩而无法自行避让，尝试一次让挡路邻块固定该骑线桩腾格
            if not all_mod_ok and pole_conflict_records and monotonic() < bc_deadline:
                courtesy_ok = False
                for pc in pole_conflict_records:
                    if int(pc["owner"]) in failed_mod_blocks and pc.get("peer") is not None:
                        pb = int(pc["peer"])
                        bad_pole = [int(pc["pole"][0]), int(pc["pole"][1])]
                        px_c, py_c = bad_pole
                        pw_c, ph_c = UNIT_SIZES["供电桩"]
                        cw_c, ch_c = UNIT_SIZES["协议核心"]
                        wlen_c = UNIT_SIZES["仓库取货口"][0]
                        bx_p, by_p, bw_p, bh_p = (int(v) for v in pre_round_qs[pb]["框"])
                        can_host = rects_overlap((px_c, py_c, pw_c, ph_c), (bx_p, by_p, bw_p, bh_p))
                        for rx, ry, rw, rh in pre_round_qs[pb].get("空地") or []:
                            if rects_overlap((px_c, py_c, pw_c, ph_c), (rx, ry, rw, rh)):
                                can_host = False
                        if pre_round_qs[pb].get("核心"):
                            cx, cy = pre_round_qs[pb]["核心"]["左上"]
                            if rects_overlap((px_c, py_c, pw_c, ph_c), (cx, cy, cw_c, ch_c)):
                                can_host = False
                        for wp in pre_round_qs[pb].get("墙口") or []:
                            _, hr_p = (int(v) for v in pre_round_qs[pb].get("根框", [70, 70]))
                            wrect = (
                                [0, int(wp["起"]), 1, wlen_c]
                                if wp["边"] == "左"
                                else [int(wp["起"]), hr_p - 1, wlen_c, 1]
                            )
                            if rects_overlap((px_c, py_c, pw_c, ph_c), wrect):
                                can_host = False
                        if can_host:
                            q_peer = copy.deepcopy(pre_round_qs[pb])
                            if bad_pole not in q_peer["供电"]["fixed_poles"]:
                                q_peer["供电"]["fixed_poles"].append(bad_pole)
                            if q_peer["供电"]["mode"] == "self_contained":
                                q_peer["供电"]["mode"] = "fixed_shared"
                            rem_p = max(0.0, min(luby_multiplier(rounds) * fallback_tau, bc_deadline - monotonic()))
                            if rem_p > 0.0:
                                peer_batch = execute_subblock_batch(
                                    [0],
                                    [q_peer],
                                    stage_budget_s=rem_p,
                                    per_block_budget_s=(rem_p if has_composite else None),
                                    deadline=(bc_deadline if has_composite else (monotonic() + rem_p)),
                                    hw=lane_hw,
                                    solve_leaf_fn=solve_leaf_fn,
                                    max_witnesses=1,
                                    cancel_on_infeasible=False,
                                    lane_cores=eff_lane_cores,
                                    enable_boosters=False,
                                    allow_composite_concentration=allow_composite_concentration,
                                )
                                lr_p = peer_batch.results.get(0)
                                if (
                                    lr_p is not None
                                    and getattr(lr_p, "status", "") == "FEASIBLE"
                                    and getattr(lr_p, "witnesses", None)
                                ):
                                    cur_slot_qs[int(pc["owner"])] = copy.deepcopy(pre_round_qs[int(pc["owner"])])
                                    cur_slot_qs[pb] = q_peer
                                    pools[pb] = [lr_p.witnesses[0]]
                                    notes.append(f"轮{rounds}: 邻块{pb} 双向礼让腾出共享桩 {bad_pole} 成功")
                                    courtesy_ok = True
                                    break
                if courtesy_ok:
                    continue

            cur_forbid_facts: set[tuple[Any, ...]] = set()
            for bi_f, qm_f in enumerate(cur_slot_qs):
                for fm in qm_f["边界规则"].get("forbid_mouth_cells") or []:
                    cur_forbid_facts.add(("m", bi_f, int(fm[0]), int(fm[1]), str(fm[2])))
                for fb in qm_f["边界规则"].get("forbid_bridge_cells") or []:
                    cur_forbid_facts.add(("b", bi_f, int(fb[0]), int(fb[1])))
                for fp in qm_f["供电"].get("forbidden_poles") or []:
                    cur_forbid_facts.add(("p", bi_f, int(fp[0]), int(fp[1])))

            prev_facts = slot_prev_facts[slot_sig]
            strictly_grew = bool(cur_forbid_facts - prev_facts)
            prev_facts |= cur_forbid_facts

            if not (all_mod_ok and strictly_grew):
                forbidden_slot_sets.add(slot_sig)
                # 驱逐当前池首与该失败口位绑定的见证以驱动下一轮换口
                for f_bi in failed_mod_blocks or todo_b:
                    if len(pools[f_bi]) > 1:
                        pools[f_bi] = pools[f_bi][1:]
                continue

            # 修改块全部解通且禁集严格单调增长：立即检查是否已零冲突合拢，免多跑一轮空循环
            chosen_after = [
                pools[i][0] if i in touched_blocks else chosen[i]
                for i in range(m)
            ]
            if (
                not detect_dual_nontransport_mouth_conflicts(cur_slot_qs, chosen_after, links)
                and not detect_unexpected_seam_contacts(cur_slot_qs, chosen_after, links)
                and not detect_cross_block_transport_cycles(cur_slot_qs, chosen_after, links)
            ):
                try:
                    actual_parent, actual_blocks = resolved_contracts(parent_q, cur_slot_qs, chosen_after)
                except ValueError:
                    forbidden_slot_sets.add(slot_sig)
                    continue
                up_after, _ = resolve_poles_min_cover_cpsat(
                    actual_parent,
                    actual_blocks,
                    chosen_after,
                    budget_s=max(0.01, bc_deadline - monotonic()),
                )
                if up_after is not None:
                    chosen = chosen_after
                    unique_poles = up_after
                else:
                    continue
            else:
                continue

        assert unique_poles is not None
        composite = merge_witnesses_to_parent(
            actual_parent, actual_blocks, chosen, links, outer_entries, unique_poles
        )
        ok_sim, sim_rep, sim_errs = verify_assembled_seam_drawing(
            actual_parent, actual_blocks, chosen, links, composite
        )
        if ok_sim and actual_parent is not parent_q:
            from .leaf import verify_leaf_contract_in_memory

            try:
                verify_leaf_contract_in_memory(actual_parent, composite)
            except ValueError as exc:
                ok_sim, sim_errs = False, [str(exc)]
        if ok_sim:
            if witness_hub is not None and len(parent_q.get("过界带") or []) > 0:
                witness_hub.publish_witness(actual_parent, composite)
            dt_done = round(monotonic() - t0, 4)
            return SeamJoinResult(
                status="FEASIBLE",
                witness=composite,
                resolved_q=actual_parent,
                resolved_blocks=actual_blocks,
                child_witnesses=list(chosen),
                pools=pools,
                report=sim_rep,
                notes=notes + [f"轮{rounds}: 合拢并通过 endfield-sim 权威核验"],
                stats={"rounds": rounds, "shared_poles": len(unique_poles)},
                block_obs_s=block_obs_s,
                verified_time_s=dt_done,
                cuts_added=cuts_added,
                conflict_rounds=rounds,
                elapsed_s=dt_done,
            )

        notes.append(f"轮{rounds}: endfield-sim 组装反馈 {sim_errs[:2]}")
        forbidden_slot_sets.add(slot_sig)

    dt_end = round(monotonic() - t0, 4)
    return SeamJoinResult(
        # 已发现的接缝冲突仍可交给父层尝试局部合并，不能因后续重解超时丢掉冲突对。
        status=(
            "SEAM_CONFLICT"
            if conflict_pairs_seen or not (unresolved or bc_timed_out)
            else "CHILD_UNKNOWN"
        ),
        pools=pools,
        unknown_indices=sorted(unresolved),
        conflict_pairs=sorted(conflict_pairs_seen),
        notes=notes,
        stats={"timed_out": bc_timed_out or bool(unresolved)},
        block_obs_s=block_obs_s,
        verified_time_s=dt_end,
        cuts_added=cuts_added,
        conflict_rounds=rounds,
        elapsed_s=dt_end,
    )
