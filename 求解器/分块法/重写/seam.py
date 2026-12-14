"""并行多见证对口、跨缝物理/供电桩冲突割消解与 endfield-sim 无试箱组装器。

彻底废除第 14 代的两大死结：
1. 废除 `pinned_outer` 贪心单向钉死与 `avoid_child` 假宽割：
   - 默认 `PARALLEL_POOL_JOIN` 并行独立采集各子块多样化见证池，
     通过双侧实物投票 + 精确最小费用二分匹配选公共边格位；
   - 第 5 级格位或跨缝冲突失败**只返回针对该边界契约组合的接口割 `interface_cut`**，
     绝不抹掉格位前提去封杀子块的第 1~4 级形状/规格！
2. 废除框外 `3x3` 临时试箱封口链与信号超时补丁：
   - 根治近基地外墙 1~2 格切缝摆不下 3x3 试箱抛 `FixtureFailure` 的误杀；
   - 闭合整厂直接调 `endfield-sim --走 0`（完整 LegalBase 零步核验），
     带外口的中间子树调 `endfield-sim` 静态图面核验 + 逐跨缝端口接通核对 + 纯运输死圈图检测。
3. 落实原则 B（放心放开，撞车靠冲突割迭代消解）：
   - 双侧非运输口同格顶脸 -> 注入最小 `forbid_mouth_cells` 冲突割局部重解；
   - 公共边意外串线（如边界双轴桥悬空侧口正对邻块闲置机器口）-> 注入 `forbid_mouth_cells` 消解；
   - 跨块纯运输死圈 -> 见证池换接法或更换环上过界格重解破环；
   - `SHARED_RELAXED_CUT` 跨界/骑线供电桩冲突 -> 同坐标桩共享去重；重叠冲突先试零重解冗余剔除，
     确实缺电则注入最小 `forbidden_poles` 冲突割（支持双向礼让重解，绝不死锁先解块）。
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
import copy
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Callable

from .accept import AcceptanceReport, run_simulator_check
from .cuts import CutLibrary
from .spec import (
    InterfacePolicy,
    OPPOSITE_SIDE,
    PowerPolicy,
    SIDES,
    STEP_DELTA,
    UNIT_SIZES,
    SPECS,
    machine_body_area,
    rects_overlap,
    step_cell,
)

TRANSPORT_KINDS: frozenset[str] = frozenset(
    {"传送带", "桥接器", "分流器", "汇流器", "物品准入口"}
)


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


def min_cost_bipartite_assign(cost_matrix: list[list[float]]) -> list[int] | None:
    """精确求解 K 条跨缝带到 N 个候选格位 (K <= N <= 70) 的最小总代价单射指派。

    纯 Python 势函数最短增广路（Hungarian / Dijkstra augmenting path），0 scipy 依赖。
    返回长度 K 的列表 assignment[row] = col；若 K > N 返回 None。
    """
    n_rows = len(cost_matrix)
    if n_rows == 0:
        return []
    n_cols = len(cost_matrix[0])
    if n_rows > n_cols:
        return None

    inf = 1e18
    u = [0.0] * (n_rows + 1)
    v = [0.0] * (n_cols + 1)
    p = [0] * (n_cols + 1)
    way = [0] * (n_cols + 1)

    for i in range(1, n_rows + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (n_cols + 1)
        used = [False] * (n_cols + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            row_costs = cost_matrix[i0 - 1]
            for j in range(1, n_cols + 1):
                if not used[j]:
                    cur = row_costs[j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            if delta >= 1e15:
                return None
            for j in range(n_cols + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    ans = [-1] * n_rows
    for j in range(1, n_cols + 1):
        if p[j] > 0:
            ans[p[j] - 1] = j - 1
    if any(c < 0 for c in ans):
        return None
    return ans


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
    status: str  # "FEASIBLE" | "CHILD_INFEASIBLE" | "CHILD_UNKNOWN" | "SEAM_CONFLICT"
    witness: Any | None = None
    child_witnesses: list[Any] = field(default_factory=list)
    pools: dict[int, list[Any]] = field(default_factory=dict)
    failed_indices: list[int] = field(default_factory=list)
    unknown_indices: list[int] = field(default_factory=list)
    conflict_pairs: list[tuple[int, int]] = field(default_factory=list)
    interface_cut: dict | None = None
    report: AcceptanceReport | None = None
    notes: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)


def _blocks_touch_segment(
    box_a: list[int], box_b: list[int]
) -> tuple[str, int, int] | None:
    """若两子块共边相邻，返回 (a 朝 b 的边方向, 重叠全局闭区间 lo, hi)。"""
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
    blocks: list[dict],
) -> tuple[list[SeamLink], list[tuple[int, int, dict]]]:
    """解析子块间配对的内部跨缝连接 SeamLink，以及通向父块外边界的外口列表 (block_idx, pin_idx, pin)。

    优先按共享 `id: fid` 精确配对（#11 / #13 标准约定）；
    若外部手写测试中两侧使用了不同 id，则自动回退到共边重叠段 + 同货同速反向配对。
    """
    by_fid: dict[int, list[tuple[int, int, dict]]] = defaultdict(list)
    for b_idx, q in enumerate(blocks):
        for p_idx, pin in enumerate(q.get("过界带") or []):
            by_fid[int(pin["id"])].append((b_idx, p_idx, pin))

    links: list[SeamLink] = []
    unpaired: list[tuple[int, int, dict]] = []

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

    # 回退几何共边配对（仅对未按共享 fid 配上且确实指向另一内部子块的口）
    still_outer: list[tuple[int, int, dict]] = []
    used_unpaired = [False] * len(unpaired)
    for idx_a, (ba, pa, ra) in enumerate(unpaired):
        if used_unpaired[idx_a] or ra["向"] != "出":
            continue
        matched = False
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
                matched = True
                break
        if not matched:
            pass

    for idx_u, entry in enumerate(unpaired):
        if not used_unpaired[idx_u]:
            still_outer.append(entry)

    return links, still_outer


def _pin_coord_of(witness: Any, pin_idx: int, q: dict) -> int:
    """读取 witness 中第 pin_idx 条过界带的沿边全局口坐标。"""
    p = witness.pins[pin_idx]
    if "口坐标" in p and p["口坐标"] is not None:
        return int(p["口坐标"])
    pos = p["位置"]
    side = str(p["边"])
    return int(pos[1] if side in ("左", "右") else pos[0])


def _is_corridor_block(q: dict) -> bool:
    return (
        not q.get("规格")
        and not q.get("成品箱")
        and q.get("核心") is None
        and not q.get("墙口")
    )


def _block_slack_weight(q: dict) -> float:
    """紧块优先权重：块内刚体密度越高，投票权重越大，优先保护紧块的口位。"""
    _, _, w, h = (int(v) for v in q["框"])
    area = max(1, w * h)
    rigid = machine_body_area(q, include_boxes=True)
    if q.get("核心"):
        rigid += 81
    rigid += 3 * len(q.get("墙口") or [])
    for _, _, rw, rh in q.get("空地") or []:
        rigid += int(rw) * int(rh)
    spare = max(1, area - rigid)
    return 1.0 + (area / spare)


def _eligible_seam_coords(
    q_a: dict, side_a: str, q_b: dict, side_b: str, lo: int, hi: int
) -> list[int]:
    """计算公共边闭区间 [lo, hi] 内两侧均不被空地或固定桩占用的合法全局切向坐标。"""
    blocked_a: set[tuple[int, int]] = set()
    blocked_b: set[tuple[int, int]] = set()
    for q, target_set in ((q_a, blocked_a), (q_b, blocked_b)):
        for rx, ry, rw, rh in q.get("空地") or []:
            for gx in range(int(rx), int(rx) + int(rw)):
                for gy in range(int(ry), int(ry) + int(rh)):
                    target_set.add((gx, gy))
        for px, py in (q.get("供电") or {}).get("fixed_poles") or []:
            for gx in range(int(px), int(px) + 2):
                for gy in range(int(py), int(py) + 2):
                    target_set.add((gx, gy))
        for wp in q.get("墙口") or []:
            ws = str(wp["边"])
            wt = int(wp["起"])
            w_root, h_root = (int(v) for v in q.get("根框", [70, 70]))
            if ws == "左":
                for dy in range(3):
                    target_set.add((0, wt + dy))
            else:
                for dx in range(3):
                    target_set.add((wt + dx, h_root - 1))

    coords: list[int] = []
    for c in range(int(lo), int(hi) + 1):
        ca = boundary_global_cell(q_a["框"], side_a, c)
        cb = boundary_global_cell(q_b["框"], side_b, c)
        if ca not in blocked_a and cb not in blocked_b:
            coords.append(c)
    return coords


def propose_seam_slot_assignment(
    blocks: list[dict],
    links: list[SeamLink],
    pools: dict[int, list[Any]],
    forbidden_assignments: set[tuple[tuple[int, int], ...]] = frozenset(),
    bias_leader: int | None = None,
) -> dict[int, int] | None:
    """对每对相邻子块公共边，利用双侧见证池投票 + 最小费用二分匹配生成全局口坐标字典 {fid: coord}。"""
    by_pair: dict[tuple[int, int, str], list[SeamLink]] = defaultdict(list)
    for lk in links:
        a, b = lk.src_block, lk.dst_block
        if a < b:
            key = (a, b, lk.src_side)
        else:
            key = (b, a, lk.dst_side)
        by_pair[key].append(lk)

    weights = [_block_slack_weight(q) for q in blocks]
    for b_i in range(len(weights)):
        if any(getattr(w, "engine", "") == "seam_join" for w in pools.get(b_i, ())):
            weights[b_i] *= 4.0
    if bias_leader is not None and 0 <= bias_leader < len(weights):
        weights[bias_leader] *= 8.0

    result: dict[int, int] = {}
    for (a, b, side_a), pair_links in sorted(by_pair.items()):
        side_b = OPPOSITE_SIDE[side_a]
        min_lo = min(lk.seg_lo for lk in pair_links)
        max_hi = max(lk.seg_hi for lk in pair_links)
        union_coords = _eligible_seam_coords(
            blocks[a], side_a, blocks[b], side_b, min_lo, max_hi
        )
        if len(union_coords) < len(pair_links):
            return None

        # 统计池内各见证对每条 link 的偏好坐标投票
        votes_src: list[Counter[int]] = [Counter() for _ in pair_links]
        votes_dst: list[Counter[int]] = [Counter() for _ in pair_links]
        for r_idx, lk in enumerate(pair_links):
            for wit in pools.get(lk.src_block, ()):
                votes_src[r_idx][_pin_coord_of(wit, lk.src_pin_idx, blocks[lk.src_block])] += 1
            for wit in pools.get(lk.dst_block, ()):
                votes_dst[r_idx][_pin_coord_of(wit, lk.dst_pin_idx, blocks[lk.dst_block])] += 1

        cost_matrix: list[list[float]] = []
        k_count = len(pair_links)
        for r_idx, lk in enumerate(pair_links):
            ws = weights[lk.src_block]
            wd = weights[lk.dst_block]
            vs = votes_src[r_idx]
            vd = votes_dst[r_idx]
            legal_r = set(
                _eligible_seam_coords(
                    blocks[lk.src_block],
                    lk.src_side,
                    blocks[lk.dst_block],
                    lk.dst_side,
                    lk.seg_lo,
                    lk.seg_hi,
                )
            )
            if not legal_r:
                return None
            ordered_legal = sorted(legal_r)
            mid_target = ordered_legal[((2 * r_idx + 1) * len(ordered_legal)) // (2 * k_count)]
            row_costs: list[float] = []
            for coord in union_coords:
                if coord not in legal_r:
                    row_costs.append(1e12)
                    continue
                dist_s = min((abs(coord - p) for p in vs), default=0)
                dist_d = min((abs(coord - p) for p in vd), default=0)
                hit_bonus = ws * (10.0 if coord in vs else 0.0) + wd * (
                    10.0 if coord in vd else 0.0
                )
                c_val = (
                    ws * dist_s
                    + wd * dist_d
                    + 0.05 * abs(coord - mid_target)
                    - hit_bonus
                )
                row_costs.append(float(c_val))
            cost_matrix.append(row_costs)

        cols = min_cost_bipartite_assign(cost_matrix)
        if cols is None:
            return None
        for r_idx, col_idx in enumerate(cols):
            if cost_matrix[r_idx][col_idx] >= 1e11:
                return None
            result[pair_links[r_idx].fid] = union_coords[col_idx]

    sig = tuple(sorted(result.items()))
    if sig in forbidden_assignments:
        # 扰动避开已失败过的完全相同格位元组
        for lk in links:
            legal_r = _eligible_seam_coords(
                blocks[lk.src_block],
                lk.src_side,
                blocks[lk.dst_block],
                lk.dst_side,
                lk.seg_lo,
                lk.seg_hi,
            )
            used_on_same_edge = {
                result[other.fid]
                for other in links
                if other.fid != lk.fid
                and {other.src_block, other.dst_block} == {lk.src_block, lk.dst_block}
            }
            for alt in legal_r:
                if alt != result[lk.fid] and alt not in used_on_same_edge:
                    cand = dict(result)
                    cand[lk.fid] = alt
                    if tuple(sorted(cand.items())) not in forbidden_assignments:
                        return cand
        return None
    return result


def find_direct_pool_match(
    blocks: list[dict],
    links: list[SeamLink],
    pools: dict[int, list[Any]],
) -> list[Any] | None:
    """在现有见证池中用约束回溯搜索一组无需重解即可直接对齐所有公共边口坐标的见证组合。"""
    m = len(blocks)
    if any(not pools.get(i) for i in range(m)):
        return None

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


def apply_pinned_slots(q: dict, link_map: dict[int, int]) -> dict:
    """将指派的全局口坐标写入子块契约拷贝（仅收窄第 5 级 `格`，不改第 1~4 级规格）。"""
    out = copy.deepcopy(q)
    for idx, pin in enumerate(out.get("过界带") or []):
        fid = int(pin["id"])
        if fid in link_map:
            pin["格"] = int(link_map[fid])
    return out


def detect_dual_nontransport_mouth_conflicts(
    blocks: list[dict],
    chosen: list[Any],
    links: list[SeamLink],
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
    blocks: list[dict],
    chosen: list[Any],
    links: list[SeamLink],
) -> list[dict[str, Any]]:
    """检测公共边上合同未申报却因正对（且至少一方为运输件，如边界桥对邻块闲置机器口）自动接通的意外通道。"""
    expected_directed: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    for lk in links:
        ps = chosen[lk.src_block].pins[lk.src_pin_idx]
        pd = chosen[lk.dst_block].pins[lk.dst_pin_idx]
        cs = (int(ps["位置"][0]), int(ps["位置"][1]))
        cd = (int(pd["位置"][0]), int(pd["位置"][1]))
        expected_directed.add((cs, cd))

    # 收集每个块暴露在分界线上的全部物理端口
    out_ports: dict[tuple[tuple[int, int], str], tuple[int, dict]] = {}
    in_ports: dict[tuple[tuple[int, int], str], tuple[int, dict]] = {}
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
    blocks: list[dict],
    chosen: list[Any],
    links: list[SeamLink],
) -> list[list[dict[str, Any]]]:
    """检测不经过任何非运输设施、仅由各块纯借道过路带首尾拼成的跨块纯运输死圈。"""
    internal_seam_pairs: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    for lk in links:
        ps = chosen[lk.src_block].pins[lk.src_pin_idx]
        pd = chosen[lk.dst_block].pins[lk.dst_pin_idx]
        internal_seam_pairs.add(
            ((int(ps["位置"][0]), int(ps["位置"][1])), (int(pd["位置"][0]), int(pd["位置"][1])))
        )

    # 有向图：跨缝边 (src_cell, dst_cell) -> [(next_src_cell, next_dst_cell, block_idx), ...]
    next_edges: dict[
        tuple[tuple[int, int], tuple[int, int]],
        list[tuple[tuple[tuple[int, int], tuple[int, int]], int]],
    ] = defaultdict(list)

    for b_idx, (q, wit) in enumerate(zip(blocks, chosen)):
        x0, y0, w, h = (int(v) for v in q["框"])
        in_frame = lambda pt: x0 <= pt[0] < x0 + w and y0 <= pt[1] < y0 + h
        # 收集本块所有非运输实体占格（制造机、核心、墙口、成品箱）
        facility_cells: set[tuple[int, int]] = set()
        for row in (wit.manifest.get("施工") or []):
            k0 = row["种类"][0] if isinstance(row["种类"], list) else str(row["种类"])
            if k0 in ("制造", "协议核心", "仓库取货口", "协议储存箱"):
                px, py = int(row["位置"][0]), int(row["位置"][1])
                if k0 == "制造":
                    aw, ah = UNIT_SIZES[row["种类"][1]]
                    if SIDES.index(row["种类"][2]) % 2 == 1:
                        aw, ah = ah, aw
                elif k0 == "仓库取货口":
                    aw, ah = (1, 3) if row["种类"][1] in ("右", "左") else (3, 1)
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
            # 若起点与终点都在本框外（即边到边过路带）且首尾均非本块内设施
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
    return {(px, py), (px + 1, py), (px, py + 1), (px + 1, py + 1)}


def _pole_covers_unit_rect(
    pole: tuple[int, int], rect: tuple[int, int, int, int]
) -> bool:
    px, py = int(pole[0]), int(pole[1])
    rx, ry, rw, rh = rect
    return rx <= px + 6 and rx + rw > px - 5 and ry <= py + 6 and ry + rh > py - 5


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
            rects.append((int(row["位置"][0]), int(row["位置"][1]), 3, 3))
    return rects


def resolve_shared_poles_or_conflicts(
    parent_q: dict,
    blocks: list[dict],
    chosen: list[Any],
) -> tuple[list[tuple[int, int]] | None, list[dict[str, Any]]]:
    """检查并尝试零重解合并/精简跨界共享桩。

    返回:
    - `(selected_unique_poles, [])`：若去重及剔除冗余冲突桩后全部需电设备 100% 有电且 0 重叠！
    - `(None, conflict_records)`：若存在不可省去的冲突桩，返回精确冲突记录 `(owner_block, pole, collided_block)`
      供注入 `forbidden_poles` 最小冲突割重解！
    """
    w_root, h_root = (int(v) for v in parent_q.get("根框", [70, 70]))
    px0, py0, pw, ph = (int(v) for v in parent_q["框"])
    enforce_parent_frame = ([px0, py0, pw, ph] == [0, 0, w_root, h_root]) or (
        str((parent_q.get("供电") or {}).get("mode", "")) == "self_contained"
    )

    global_reserves: set[tuple[int, int]] = set()
    for q in [parent_q, *blocks]:
        for rx, ry, rw, rh in q.get("空地") or []:
            for gx in range(int(rx), int(rx) + int(rw)):
                for gy in range(int(ry), int(ry) + int(rh)):
                    global_reserves.add((gx, gy))

    # 每个块除供电桩以外的实体+走带真实占格
    non_pole_occupied: list[set[tuple[int, int]]] = []
    pole_owners: dict[tuple[int, int], list[int]] = defaultdict(list)
    for b_idx, wit in enumerate(chosen):
        b_poles = {(int(p[0]), int(p[1])) for p in (getattr(wit, "poles", None) or [])}
        for row in wit.manifest.get("施工") or []:
            k0 = row["种类"][0] if isinstance(row["种类"], list) else str(row["种类"])
            if k0 == "供电桩":
                b_poles.add((int(row["位置"][0]), int(row["位置"][1])))
        own_pole_cells = set().union(*(_pole_cells(p) for p in b_poles)) if b_poles else set()
        occ = {(int(c[0]), int(c[1])) for c in (getattr(wit, "occupied_cells", None) or set())}
        non_pole_occupied.append(occ - own_pole_cells)
        for p in b_poles:
            pole_owners[p].append(b_idx)

    # 检查每根候选桩是否撞非桩实体或越界/占空地
    hard_conflicts: list[dict[str, Any]] = []
    surviving_poles: list[tuple[int, int]] = []
    for pole, owners in sorted(pole_owners.items()):
        px, py = pole
        p_cells = _pole_cells(pole)
        if px < 0 or py < 0 or px + 2 > w_root or py + 2 > h_root:
            for ob in owners:
                hard_conflicts.append({"owner": ob, "pole": [px, py], "reason": "out_of_root", "peer": None})
            continue
        if enforce_parent_frame and (px < px0 or py < py0 or px + 2 > px0 + pw or py + 2 > py0 + ph):
            for ob in owners:
                hard_conflicts.append({"owner": ob, "pole": [px, py], "reason": "out_of_frame", "peer": None})
            continue
        if p_cells & global_reserves:
            for ob in owners:
                hard_conflicts.append({"owner": ob, "pole": [px, py], "reason": "hit_reserve", "peer": None})
            continue
        hit_blocks = [
            j for j in range(len(blocks)) if p_cells & non_pole_occupied[j]
        ]
        if hit_blocks:
            for ob in owners:
                hard_conflicts.append(
                    {
                        "owner": ob,
                        "pole": [px, py],
                        "reason": "hit_body_or_track",
                        "peer": hit_blocks[0],
                    }
                )
            continue
        surviving_poles.append(pole)

    # 处理 surviving_poles 内部两根不同坐标 2x2 桩互相重叠的情况（贪心按覆盖需电设备数择优保留不重叠极大独立集）
    all_units = [
        (b_idx, u_rect)
        for b_idx, wit in enumerate(chosen)
        for u_rect in _extract_powered_unit_rects(wit)
    ]

    selected_poles: list[tuple[int, int]] = []
    pole_overlap_conflicts: list[dict[str, Any]] = []
    ranked_poles = sorted(
        surviving_poles,
        key=lambda p: (
            -len(pole_owners[p]),
            -sum(1 for _, ur in all_units if _pole_covers_unit_rect(p, ur)),
            p,
        ),
    )
    selected_cells: set[tuple[int, int]] = set()
    for p in ranked_poles:
        pc = _pole_cells(p)
        if pc & selected_cells:
            for ob in pole_owners[p]:
                pole_overlap_conflicts.append(
                    {"owner": ob, "pole": [p[0], p[1]], "reason": "pole_pole_overlap", "peer": None}
                )
            continue
        selected_poles.append(p)
        selected_cells |= pc

    # Step P1：核验仅靠零冲突 selected_poles 是否已覆盖全部子块的全部需电设备！
    uncovered_by_block: set[int] = set()
    for b_idx, u_rect in all_units:
        if not any(_pole_covers_unit_rect(p, u_rect) for p in selected_poles):
            uncovered_by_block.add(b_idx)

    if not uncovered_by_block:
        return sorted(selected_poles), []

    # 只返回确实导致缺电的冲突桩记录，精准驱动最小 forbidden_poles 冲突割
    relevant = [
        c
        for c in (hard_conflicts + pole_overlap_conflicts)
        if c["owner"] in uncovered_by_block
    ]
    if not relevant:
        relevant = hard_conflicts + pole_overlap_conflicts
    return None, relevant


def merge_witnesses_to_parent(
    parent_q: dict,
    blocks: list[dict],
    chosen: list[Any],
    links: list[SeamLink],
    outer_entries: list[tuple[int, int, dict]],
    unique_poles: list[tuple[int, int]],
) -> Any:
    """将已消解所有冲突的子块见证列表合成为父块的单个复合 LeafWitness（无任何框外试箱）。"""
    merged_construction: list[dict] = []
    merged_opening: list[list] = []
    occupied_cells: set[tuple[int, int]] = set()
    merged_bodies: list[dict] = []

    # 1. 先统一放入去重后的全部物理供电桩（每根共享/骑线桩只建一次）
    seen_poles: set[tuple[int, int]] = set()
    for px, py in sorted(set(unique_poles)):
        seen_poles.add((px, py))
        pole_name = f"桩@{px},{py}"
        merged_construction.append(
            {"种类": ["供电桩"], "名": pole_name, "位置": [int(px), int(py)]}
        )
        occupied_cells |= _pole_cells((px, py))
        merged_bodies.append({"kind": "供电桩", "name": pole_name, "x": int(px), "y": int(py), "d": 0, "active": True})

    # 2. 合并各子块非供电桩摆件并加子块前缀防重名，同步映射开局指令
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

    # 3. 按 parent_q["过界带"] 顺序对齐提取父块外边界实际 pins
    px0, py0, pw, ph = (int(v) for v in parent_q["框"])
    in_parent = lambda pt: px0 <= pt[0] < px0 + pw and py0 <= pt[1] < py0 + ph

    outer_pool_by_fid: dict[int, tuple[int, int, dict]] = {}
    outer_pool_by_tag: dict[tuple[str, str, str, int], deque[tuple[int, int, dict]]] = defaultdict(deque)
    for b_idx, p_idx, pin_spec in outer_entries:
        w_pin = chosen[b_idx].pins[p_idx]
        fid = int(pin_spec["id"])
        outer_pool_by_fid[fid] = (b_idx, p_idx, w_pin)
        tag = (str(pin_spec["边"]), str(pin_spec["向"]), str(pin_spec["货"]), int(pin_spec["速"]))
        outer_pool_by_tag[tag].append((b_idx, p_idx, w_pin))

    parent_pins: list[dict] = []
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

    # 4. 仅保留朝向父块外部的 exposed_ports
    parent_exposed: list[dict] = []
    for wit in chosen:
        for ep in getattr(wit, "exposed_ports", None) or []:
            out_nb = (int(ep["外邻格"][0]), int(ep["外邻格"][1]))
            if not in_parent(out_nb):
                parent_exposed.append(dict(ep))

    # 5. 缝合跨子块线路，使复合见证向上层暴露端到端路径（供上层继续查跨大区纯运输死圈）
    seam_out_nets: dict[tuple[tuple[int, int], tuple[int, int]], dict] = {}
    seam_in_nets: dict[tuple[tuple[int, int], tuple[int, int]], dict] = {}
    stitched_nets: list[dict] = []
    internal_directed: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    for lk in links:
        ps = chosen[lk.src_block].pins[lk.src_pin_idx]
        pd = chosen[lk.dst_block].pins[lk.dst_pin_idx]
        internal_directed.add(
            ((int(ps["位置"][0]), int(ps["位置"][1])), (int(pd["位置"][0]), int(pd["位置"][1])))
        )

    all_sub_nets: list[dict] = []
    for wit in chosen:
        for net in getattr(wit, "nets", None) or []:
            pts = [[int(c[0]), int(c[1])] for c in (net.get("路径") or [])]
            entry = dict(net, 路径=pts)
            all_sub_nets.append(entry)
            if len(pts) >= 2:
                head_pair = ((pts[0][0], pts[0][1]), (pts[1][0], pts[1][1]))
                tail_pair = ((pts[-2][0], pts[-2][1]), (pts[-1][0], pts[-1][1]))
                if head_pair in internal_directed:
                    seam_in_nets[head_pair] = entry
                if tail_pair in internal_directed:
                    seam_out_nets[tail_pair] = entry

    consumed_in: set[int] = set()
    for net in all_sub_nets:
        if id(net) in consumed_in:
            continue
        pts = net["路径"]
        if len(pts) >= 2 and ((pts[0][0], pts[0][1]), (pts[1][0], pts[1][1])) in internal_directed:
            continue
        cur_pts = list(pts)
        cur_to = net.get("到", "")
        guard = 0
        while len(cur_pts) >= 2 and guard <= len(all_sub_nets) + 2:
            guard += 1
            tail_pair = ((cur_pts[-2][0], cur_pts[-2][1]), (cur_pts[-1][0], cur_pts[-1][1]))
            nxt = seam_in_nets.get(tail_pair)
            if nxt is None:
                break
            consumed_in.add(id(nxt))
            # nxt["路径"] 前两点即 tail_pair，直接拼接后续点
            cur_pts = cur_pts + nxt["路径"][2:]
            cur_to = nxt.get("到", cur_to)
        stitched_nets.append(
            {
                "从": net.get("从", ""),
                "到": cur_to,
                "货": net.get("货", ""),
                "速": net.get("速", 20),
                "路径": cur_pts,
            }
        )

    manifest = {"版本": 1, "施工": merged_construction, "开局": merged_opening}
    # 尝试使用 leaf.LeafWitness 构造标准实例，若 leaf.py 尚未加载则用轻量同构数据类
    try:
        from .leaf import LeafWitness  # type: ignore

        return LeafWitness(
            manifest=manifest,
            pins=parent_pins,
            poles=sorted(seen_poles),
            new_poles=sorted(seen_poles),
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
            new_poles=sorted(seen_poles),
            occupied_cells=occupied_cells,
            exposed_ports=parent_exposed,
            nets=stitched_nets,
            bodies=merged_bodies,
            engine="seam_join",
        )


@dataclass
class _FallbackWitness:
    manifest: dict
    pins: list[dict]
    poles: list[tuple[int, int]]
    new_poles: list[tuple[int, int]]
    occupied_cells: set[tuple[int, int]]
    exposed_ports: list[dict]
    nets: list[dict]
    bodies: list[dict]
    engine: str = "seam_join"


def verify_assembled_seam_drawing(
    parent_q: dict,
    blocks: list[dict],
    chosen: list[Any],
    links: list[SeamLink],
    composite_witness: Any,
    timeout_s: float = 15.0,
) -> tuple[bool, AcceptanceReport, list[str]]:
    """调用 endfield-sim 对合拢后的复合清单做零试箱权威核验，并逐条核查内部跨缝连通与零额外串线。"""
    is_closed = len(parent_q.get("过界带") or []) == 0
    allow_outer = str((parent_q.get("供电") or {}).get("mode", "")) != "self_contained"
    rep = run_simulator_check(
        composite_witness.manifest,
        zero_step=is_closed,
        frame=parent_q["框"],
        extra_reserves=parent_q.get("空地") or [],
        allow_outer_poles=allow_outer,
        timeout_s=timeout_s,
    )
    if not rep.passed or rep.drawing is None:
        return False, rep, list(rep.reasons)

    # 基于模拟器实际返回的端口接通表核验：
    # 1) 所有申报的内部跨缝 link 必须双向接通；
    # 2) 相邻子块交界处不得出现任何未申报的活跃跨缝出货通道！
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


def _build_interface_cut(blocks: list[dict], links: list[SeamLink], reason: str) -> dict:
    """生成仅针对本次分块框集合与边界配流拓扑的精确接口退刀记录（绝不伪造单块 avoid_child 假割）。"""
    return {
        "kind": "interface_cut",
        "reason": reason,
        "frames": [list(q["框"]) for q in blocks],
        "specs": [dict(q.get("规格") or {}) for q in blocks],
        "links": [
            {
                "src": lk.src_block,
                "dst": lk.dst_block,
                "side": lk.src_side,
                "item": lk.item,
                "rate": lk.rate,
                "seg": [lk.seg_lo, lk.seg_hi],
            }
            for lk in links
        ],
    }


def _inject_static_illegal_poles(parent_q: dict, working_qs: list[dict]) -> None:
    """对 relaxed_shared_pool 子块预先排除静态必违法的越父框桩与撞全局固定设施（空地/核心/墙口）的候选桩。"""
    w_root, h_root = (int(v) for v in parent_q.get("根框", [70, 70]))
    px0, py0, pw, ph = (int(v) for v in parent_q["框"])
    enforce_parent_frame = ([px0, py0, pw, ph] == [0, 0, w_root, h_root]) or (
        str((parent_q.get("供电") or {}).get("mode", "")) == "self_contained"
    )

    static_obs: list[tuple[int, int, int, int]] = []
    for q in [parent_q, *working_qs]:
        for rx, ry, rw, rh in q.get("空地") or []:
            static_obs.append((int(rx), int(ry), int(rw), int(rh)))
        if q.get("核心"):
            cx, cy = q["核心"]["左上"]
            static_obs.append((int(cx), int(cy), 9, 9))
        for wp in q.get("墙口") or []:
            if wp["边"] == "左":
                static_obs.append((0, int(wp["起"]), 1, 3))
            else:
                static_obs.append((int(wp["起"]), h_root - 1, 3, 1))

    for qb in working_qs:
        pwr = qb.get("供电") or {}
        if pwr.get("mode") != "relaxed_shared_pool":
            continue
        bx, by, bw, bh = (int(v) for v in qb["框"])
        lo_x = max(0, bx - 6)
        hi_x = min(w_root - 2, bx + bw + 5)
        lo_y = max(0, by - 6)
        hi_y = min(h_root - 2, by + bh + 5)
        fp_list = pwr.setdefault("forbidden_poles", [])
        fp_set = {(int(p[0]), int(p[1])) for p in fp_list}
        for gx in range(lo_x, hi_x + 1):
            for gy in range(lo_y, hi_y + 1):
                if (gx, gy) in fp_set:
                    continue
                illegal = False
                if enforce_parent_frame and (
                    gx < px0 or gy < py0 or gx + 2 > px0 + pw or gy + 2 > py0 + ph
                ):
                    illegal = True
                elif any(rects_overlap((gx, gy, 2, 2), obs) for obs in static_obs):
                    illegal = True
                if illegal:
                    fp_set.add((gx, gy))
                    fp_list.append([gx, gy])


def solve_and_join_children(
    parent_q: dict,
    blocks: list[dict],
    *,
    cut_library: CutLibrary,
    solve_leaf_fn: Callable[..., Any] | None = None,
    prove_relaxed_fn: Callable[..., bool] | None = None,
    initial_pools: dict[int, list[Any]] | None = None,
    interface_policy: InterfacePolicy | str = InterfacePolicy.PARALLEL_POOL_JOIN,
    power_policy: PowerPolicy | str = PowerPolicy.SHARED_RELAXED_CUT,
    budget_s: float = 20.0,
    max_witnesses: int = 3,
    max_conflict_rounds: int = 8,
    workers: int = 2,
) -> SeamJoinResult:
    """并行采集子块多见证池，协调公共边格位并迭代消解跨缝顶脸/串线/死圈/共享桩冲突。"""
    if solve_leaf_fn is None:
        from .leaf import solve_leaf as solve_leaf_fn  # type: ignore
    if prove_relaxed_fn is None:
        try:
            from .leaf import prove_relaxation_infeasible as prove_relaxed_fn  # type: ignore
        except Exception:
            prove_relaxed_fn = None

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

    deadline = monotonic() + max(0.2, float(budget_s))
    m = len(blocks)
    links, outer_entries = extract_internal_links(blocks)
    working_qs = [copy.deepcopy(q) for q in blocks]
    _inject_static_illegal_poles(parent_q, working_qs)
    pools: dict[int, list[Any]] = {
        i: list((initial_pools or {}).get(i, ())) for i in range(m)
    }
    notes: list[str] = []
    forbidden_slot_sets: set[tuple[tuple[int, int], ...]] = set()

    # 若策略为 UPPER_PINNED：预先指派公共边格位再并行独立求解
    if ipol == InterfacePolicy.UPPER_PINNED and links:
        pre_slots = propose_seam_slot_assignment(working_qs, links, pools)
        if pre_slots is None:
            return SeamJoinResult(
                status="SEAM_CONFLICT",
                interface_cut=_build_interface_cut(blocks, links, "upper_pinned_no_capacity"),
                notes=["UPPER_PINNED 公共边可用格不足"],
            )
        working_qs = [apply_pinned_slots(q, pre_slots) for q in working_qs]

    def _solve_batch_parallel(indices: list[int], q_list: list[dict], stage_budget: float) -> dict[int, Any]:
        if not indices:
            return {}
        par = max(1, min(int(workers), len(indices)))
        per_worker = max(1, int(workers) // par)
        # 并行批次数决定每块实际可用墙钟
        waves = (len(indices) + par - 1) // par
        per_block_s = max(0.25, stage_budget / max(1, waves))

        def _task(idx: int) -> tuple[int, Any]:
            rem = max(0.05, min(per_block_s, deadline - monotonic()))
            return idx, solve_leaf_fn(
                q_list[idx], rem, max_witnesses=max_witnesses, workers=per_worker
            )

        if par == 1:
            return dict(_task(i) for i in indices)
        with ThreadPoolExecutor(max_workers=par) as ex:
            return dict(ex.map(_task, indices))

    # 阶段 A：并行采池（CORRIDOR_BUFFER 模式下先解非走廊功能块，再用真实口位钉走廊块）
    if ipol == InterfacePolicy.CORRIDOR_BUFFER:
        func_indices = [i for i in range(m) if not pools[i] and not _is_corridor_block(working_qs[i])]
        corr_indices = [i for i in range(m) if not pools[i] and _is_corridor_block(working_qs[i])]
    else:
        func_indices = [i for i in range(m) if not pools[i]]
        corr_indices = []

    if func_indices:
        # 先用约 55% 预算并行采池，预留 45% 预算给对口与冲突割消解
        pool_budget = max(0.4, (deadline - monotonic()) * 0.55)
        batch_res = _solve_batch_parallel(func_indices, working_qs, pool_budget)
        failed_infeas: list[int] = []
        unknown_list: list[int] = []
        for idx, res in sorted(batch_res.items()):
            if res.status == "FEASIBLE" and res.witnesses:
                pools[idx].extend(res.witnesses)
            elif res.proven_infeasible and ipol != InterfacePolicy.UPPER_PINNED:
                cut_library.record_infeasible(
                    blocks[idx],
                    already_proven_relaxed=(res.power_mode in ("relaxed_ignore", "self_contained") and res.power_mode == power_scope_for_cuts),
                    prove_fn=prove_relaxed_fn,
                    power_scope=power_scope_for_cuts,
                    budget_s=min(1.5, max(0.2, deadline - monotonic())),
                )
                failed_infeas.append(idx)
            elif res.proven_infeasible and ipol == InterfacePolicy.UPPER_PINNED:
                # UPPER_PINNED 下可能是预钉格导致无解，先检查无钉格放宽是否真的无解
                recorded = cut_library.record_infeasible(
                    blocks[idx],
                    already_proven_relaxed=False,
                    prove_fn=prove_relaxed_fn,
                    power_scope=power_scope_for_cuts,
                    budget_s=min(1.0, max(0.15, deadline - monotonic())),
                )
                if recorded is not None:
                    failed_infeas.append(idx)
                else:
                    return SeamJoinResult(
                        status="SEAM_CONFLICT",
                        pools=pools,
                        interface_cut=_build_interface_cut(blocks, links, "upper_pinned_slot_infeasible"),
                        notes=[f"子块 {idx} 在 UPPER_PINNED 指定格下无解（整边放宽未证死，仅退接口割）"],
                    )
            else:
                unknown_list.append(idx)

        if failed_infeas:
            return SeamJoinResult(
                status="CHILD_INFEASIBLE",
                pools=pools,
                failed_indices=failed_infeas,
                notes=[f"子块 {failed_infeas} 严格证无解，已写入永久宽割库"],
            )
        if unknown_list:
            return SeamJoinResult(
                status="CHILD_UNKNOWN",
                pools=pools,
                unknown_indices=unknown_list,
                notes=[f"子块 {unknown_list} 直解超时 UNKNOWN（0 假割，交滑块细分）"],
            )

    if corr_indices:
        # 将功能块首份见证的口位钉给 0 机走廊块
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
        corr_res = _solve_batch_parallel(corr_indices, corr_qs, max(0.3, (deadline - monotonic()) * 0.4))
        for idx, res in sorted(corr_res.items()):
            if res.status == "FEASIBLE" and res.witnesses:
                pools[idx].extend(res.witnesses)
            else:
                return SeamJoinResult(
                    status="SEAM_CONFLICT",
                    pools=pools,
                    conflict_pairs=[(lk.src_block, lk.dst_block) for lk in links if idx in (lk.src_block, lk.dst_block)],
                    interface_cut=_build_interface_cut(blocks, links, f"corridor_{idx}_unroutable"),
                    notes=[f"走廊块 {idx} 未能接通功能块口位"],
                )

    # 阶段 B + C：对口与跨缝冲突割迭代消解主循环
    conflict_pairs_seen: set[tuple[int, int]] = set()
    failed_pole_forbids: set[tuple[int, tuple[int, int]]] = set()
    for round_idx in range(max_conflict_rounds):
        if monotonic() >= deadline and round_idx > 0:
            break

        # 1) 先尝试在现有池中直接匹配公共边口坐标
        chosen = find_direct_pool_match(working_qs, links, pools)
        current_slots: dict[int, int] | None = None

        if chosen is None:
            if monotonic() >= deadline:
                break
            bias = (round_idx - 1) % m if round_idx > 0 else None
            current_slots = propose_seam_slot_assignment(
                working_qs, links, pools, forbidden_slot_sets, bias_leader=bias
            )
            if current_slots is None:
                notes.append(f"轮{round_idx}: 无剩余未试公共边格位指派")
                break

            chosen_temp: list[Any | None] = [None] * m
            need_resolve: list[int] = []
            pinned_qs: list[dict] = list(working_qs)

            for i in range(m):
                # 检查池中是否已有满足 current_slots 的见证
                my_links = [
                    (lk.src_pin_idx, current_slots[lk.fid])
                    for lk in links
                    if lk.src_block == i
                ] + [
                    (lk.dst_pin_idx, current_slots[lk.fid])
                    for lk in links
                    if lk.dst_block == i
                ]
                hit_wit = next(
                    (
                        w
                        for w in pools[i]
                        if all(_pin_coord_of(w, p_i, working_qs[i]) == target_c for p_i, target_c in my_links)
                    ),
                    None,
                )
                if hit_wit is not None:
                    chosen_temp[i] = hit_wit
                else:
                    pinned_qs[i] = apply_pinned_slots(working_qs[i], current_slots)
                    need_resolve.append(i)

            if need_resolve:
                rem_rounds = max(1, max_conflict_rounds - round_idx)
                step_budget = max(0.3, (deadline - monotonic()) / rem_rounds)
                sub_res = _solve_batch_parallel(need_resolve, pinned_qs, step_budget)
                slot_failed = False
                for idx, res in sorted(sub_res.items()):
                    if res.status == "FEASIBLE" and res.witnesses:
                        pools[idx].extend(res.witnesses)
                        chosen_temp[idx] = res.witnesses[0]
                    else:
                        slot_failed = True
                        for lk in links:
                            if idx in (lk.src_block, lk.dst_block):
                                conflict_pairs_seen.add(tuple(sorted((lk.src_block, lk.dst_block))))
                        notes.append(f"轮{round_idx}: 子块 {idx} 在候选对口格下 {res.status}，换格组")
                if slot_failed:
                    forbidden_slot_sets.add(tuple(sorted(current_slots.items())))
                    continue
            chosen = [w for w in chosen_temp if w is not None]
            if len(chosen) != m:
                continue
        else:
            current_slots = {
                lk.fid: _pin_coord_of(chosen[lk.src_block], lk.src_pin_idx, working_qs[lk.src_block])
                for lk in links
            }

        # 2) 检查双侧非运输口同格顶脸冲突 -> 生成 forbid_mouth_cells 冲突割重解
        mouth_conflicts = detect_dual_nontransport_mouth_conflicts(working_qs, chosen, links)
        if mouth_conflicts:
            mc = mouth_conflicts[0]
            sb, db = mc["src_block"], mc["dst_block"]
            conflict_pairs_seen.add(tuple(sorted((sb, db))))
            # 优先让余量更松（权重更小）的一侧退一格放带
            if _block_slack_weight(working_qs[sb]) <= _block_slack_weight(working_qs[db]):
                order_try = [(sb, mc["src_cell"], mc["src_side"]), (db, mc["dst_cell"], mc["dst_side"])]
            else:
                order_try = [(db, mc["dst_cell"], mc["dst_side"]), (sb, mc["src_cell"], mc["src_side"])]

            resolved_mouth = False
            for target_b, cell_xy, side_str in order_try:
                if monotonic() >= deadline:
                    break
                forbid_item = [int(cell_xy[0]), int(cell_xy[1]), str(side_str)]
                q_mod = apply_pinned_slots(working_qs[target_b], current_slots)
                existing_forbids = q_mod["边界规则"].setdefault("forbid_mouth_cells", [])
                if forbid_item not in existing_forbids:
                    existing_forbids.append(forbid_item)
                res_m = solve_leaf_fn(
                    q_mod,
                    max(0.25, min(2.5, deadline - monotonic())),
                    max_witnesses=1,
                    workers=min(2, int(workers)),
                )
                if res_m.status == "FEASIBLE" and res_m.witnesses:
                    working_qs[target_b]["边界规则"].setdefault("forbid_mouth_cells", []).append(forbid_item)
                    # 将旧池中违反该 forbid_mouth 的见证移到末尾或替换，插入新消解见证到池首
                    pools[target_b] = list(res_m.witnesses) + [
                        w
                        for w in pools[target_b]
                        if not any(
                            [int(p["位置"][0]), int(p["位置"][1]), str(p["边"])] == forbid_item
                            and (bool(p.get("非运输顶线")) or str(p.get("本侧件", "传送带")) not in TRANSPORT_KINDS)
                            for p in w.pins
                        )
                    ]
                    notes.append(f"轮{round_idx}: 消解双侧非运输口顶脸 fid={mc['fid']} (块{target_b} 禁顶 {forbid_item})")
                    resolved_mouth = True
                    break
            if resolved_mouth:
                continue
            forbidden_slot_sets.add(tuple(sorted(current_slots.items())))
            pools_filtered_b = order_try[0][0]
            if len(pools[pools_filtered_b]) > 1:
                pools[pools_filtered_b] = pools[pools_filtered_b][1:]
            notes.append(f"轮{round_idx}: 双侧顶脸定格重解未果，排除该格位组合")
            continue

        # 3) 检查公共边意外串线（如边界双轴桥悬空侧口对邻块闲置机器口）
        unexpected = detect_unexpected_seam_contacts(working_qs, chosen, links)
        if unexpected:
            uc = unexpected[0]
            ob, ib = uc["out_block"], uc["in_block"]
            conflict_pairs_seen.add(tuple(sorted((ob, ib))))
            # 优先限制暴露非运输闲置口或边界桥的一侧
            candidates_u = [
                (ob, uc["out_cell"], uc["out_side"]),
                (ib, uc["in_cell"], uc["in_side"]),
            ]
            resolved_unexp = False
            for target_b, cell_xy, side_str in candidates_u:
                if monotonic() >= deadline:
                    break
                forbid_item = [int(cell_xy[0]), int(cell_xy[1]), str(side_str)]
                q_mod = apply_pinned_slots(working_qs[target_b], current_slots)
                if uc["out_unit_kind"] == "桥接器" or uc["in_unit_kind"] == "桥接器":
                    q_mod["边界规则"]["allow_boundary_bridge"] = False
                existing_forbids = q_mod["边界规则"].setdefault("forbid_mouth_cells", [])
                if forbid_item not in existing_forbids:
                    existing_forbids.append(forbid_item)
                res_u = solve_leaf_fn(
                    q_mod,
                    max(0.25, min(2.5, deadline - monotonic())),
                    max_witnesses=1,
                    workers=min(2, int(workers)),
                )
                if res_u.status == "FEASIBLE" and res_u.witnesses:
                    working_qs[target_b]["边界规则"] = copy.deepcopy(q_mod["边界规则"])
                    pools[target_b] = list(res_u.witnesses)
                    notes.append(f"轮{round_idx}: 消解公共边意外串线 块{ob}->{ib} 于 {cell_xy}")
                    resolved_unexp = True
                    break
            if resolved_unexp:
                continue
            forbidden_slot_sets.add(tuple(sorted(current_slots.items())))
            if len(pools[ob]) > 1:
                pools[ob] = pools[ob][1:]
            continue

        # 4) 检查跨块纯运输死圈
        cycles = detect_cross_block_transport_cycles(working_qs, chosen, links)
        if cycles:
            ring = min(cycles, key=len)
            ring_blocks = sorted({int(r["block"]) for r in ring})
            if len(ring_blocks) >= 2:
                conflict_pairs_seen.add((ring_blocks[0], ring_blocks[1]))
            swapped = False
            for rb in ring_blocks:
                if len(pools[rb]) > 1:
                    pools[rb] = pools[rb][1:]
                    swapped = True
                    break
            if not swapped:
                forbidden_slot_sets.add(tuple(sorted(current_slots.items())))
                # 从池中移除导致当前死圈的首个见证以强制下一轮换口重解
                rb0 = ring_blocks[0]
                pools[rb0] = []
                if monotonic() < deadline:
                    q_re = copy.deepcopy(working_qs[rb0])
                    res_c = solve_leaf_fn(
                        q_re,
                        max(0.25, min(2.0, deadline - monotonic())),
                        max_witnesses=max_witnesses,
                        workers=min(2, int(workers)),
                    )
                    if res_c.status == "FEASIBLE" and res_c.witnesses:
                        pools[rb0] = list(res_c.witnesses)
            notes.append(f"轮{round_idx}: 检出跨块纯运输死圈 {ring_blocks}，破环重配")
            continue

        # 5) 检查并消解跨界/骑线供电桩冲突（同坐标共享去重 + 冗余桩零重解剔除 + forbidden_poles 冲突割）
        unique_poles, pole_conflicts = resolve_shared_poles_or_conflicts(
            parent_q, working_qs, chosen
        )
        if unique_poles is None:
            pc = pole_conflicts[0]
            ob = int(pc["owner"])
            bad_pole = [int(pc["pole"][0]), int(pc["pole"][1])]
            peer_b = pc.get("peer")
            if peer_b is not None:
                conflict_pairs_seen.add(tuple(sorted((ob, int(peer_b)))))

            # Step P2：向选桩方 ob 注入最小 forbidden_poles 冲突割重解
            resolved_pole = False
            pole_key = (ob, (bad_pole[0], bad_pole[1]))
            if monotonic() < deadline and pole_key not in failed_pole_forbids:
                q_p = apply_pinned_slots(working_qs[ob], current_slots)
                fp_list = q_p["供电"].setdefault("forbidden_poles", [])
                if bad_pole not in fp_list:
                    fp_list.append(bad_pole)
                res_p = solve_leaf_fn(
                    q_p,
                    max(0.25, min(2.5, deadline - monotonic())),
                    max_witnesses=1,
                    workers=min(2, int(workers)),
                )
                if res_p.status == "FEASIBLE" and res_p.witnesses:
                    working_qs[ob]["供电"].setdefault("forbidden_poles", []).append(bad_pole)
                    pools[ob] = list(res_p.witnesses) + [
                        w
                        for w in pools[ob]
                        if (bad_pole[0], bad_pole[1]) not in {(int(x), int(y)) for x, y in w.poles}
                    ]
                    notes.append(f"轮{round_idx}: 桩位冲突割 forbidden_poles={bad_pole} 重解块{ob} 成功")
                    resolved_pole = True
                else:
                    failed_pole_forbids.add(pole_key)

            # Step P3：反向礼让 —— 若 ob 非用该跨界/骑线桩不可，让挡路的邻块 peer_b 作为 fixed_poles 腾格重解！
            if not resolved_pole and peer_b is not None and monotonic() < deadline:
                pb = int(peer_b)
                px, py = bad_pole
                bx, by, bw, bh = (int(v) for v in working_qs[pb]["框"])
                # 确认该桩不撞 pb 的固定刚体设施（核心/墙口/空地）
                can_host = True
                for rx, ry, rw, rh in working_qs[pb].get("空地") or []:
                    if rects_overlap((px, py, 2, 2), (rx, ry, rw, rh)):
                        can_host = False
                if working_qs[pb].get("核心"):
                    cx, cy = working_qs[pb]["核心"]["左上"]
                    if rects_overlap((px, py, 2, 2), (cx, cy, 9, 9)):
                        can_host = False
                for wp in working_qs[pb].get("墙口") or []:
                    w_root, h_root = (int(v) for v in working_qs[pb].get("根框", [70, 70]))
                    wrect = [0, int(wp["起"]), 1, 3] if wp["边"] == "左" else [int(wp["起"]), h_root - 1, 3, 1]
                    if rects_overlap((px, py, 2, 2), wrect):
                        can_host = False
                for existing_fp in working_qs[pb]["供电"].get("fixed_poles") or []:
                    if existing_fp != bad_pole and rects_overlap((px, py, 2, 2), (existing_fp[0], existing_fp[1], 2, 2)):
                        can_host = False

                if can_host and rects_overlap((px, py, 2, 2), (bx, by, bw, bh)):
                    q_peer = apply_pinned_slots(working_qs[pb], current_slots)
                    q_peer["供电"] = copy.deepcopy(working_qs[pb]["供电"])
                    if bad_pole not in q_peer["供电"]["fixed_poles"]:
                        q_peer["供电"]["fixed_poles"].append(bad_pole)
                    if q_peer["供电"]["mode"] == "self_contained":
                        q_peer["供电"]["mode"] = "fixed_shared"
                    res_peer = solve_leaf_fn(
                        q_peer,
                        max(0.25, min(2.5, deadline - monotonic())),
                        max_witnesses=1,
                        workers=min(2, int(workers)),
                    )
                    if res_peer.status == "FEASIBLE" and res_peer.witnesses:
                        working_qs[pb]["供电"] = copy.deepcopy(q_peer["供电"])
                        pools[pb] = list(res_peer.witnesses)
                        notes.append(f"轮{round_idx}: 邻块{pb} 双向礼让腾出共享桩 {bad_pole} 成功")
                        resolved_pole = True

            if resolved_pole:
                continue
            forbidden_slot_sets.add(tuple(sorted(current_slots.items())))
            if len(pools[ob]) > 1:
                pools[ob] = pools[ob][1:]
            notes.append(f"轮{round_idx}: 跨界桩 {bad_pole} 消解未过，切换格位")
            continue

        # 6) 全部内存冲突归零 -> 合成父块复合见证并调 endfield-sim 做零试箱权威静态/零步核验！
        composite = merge_witnesses_to_parent(
            parent_q, working_qs, chosen, links, outer_entries, unique_poles
        )
        ok_sim, sim_rep, sim_errs = verify_assembled_seam_drawing(
            parent_q, working_qs, chosen, links, composite
        )
        if ok_sim:
            return SeamJoinResult(
                status="FEASIBLE",
                witness=composite,
                child_witnesses=list(chosen),
                pools=pools,
                report=sim_rep,
                notes=notes + [f"轮{round_idx}: 合拢并通过 endfield-sim 权威核验"],
                stats={"rounds": round_idx + 1, "shared_poles": len(unique_poles)},
            )

        notes.append(f"轮{round_idx}: endfield-sim 组装反馈 {sim_errs[:2]}")
        forbidden_slot_sets.add(tuple(sorted(current_slots.items())))

    return SeamJoinResult(
        status="SEAM_CONFLICT",
        pools=pools,
        conflict_pairs=sorted(conflict_pairs_seen),
        interface_cut=_build_interface_cut(blocks, links, "seam_join_exhausted"),
        notes=notes,
    )
