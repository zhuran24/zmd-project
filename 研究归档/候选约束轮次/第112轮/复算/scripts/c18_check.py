"""C18 门禁与复算脚本：二维格边流势与非负格租联立容量界及稀货单格封顶。

全程纯整数核算（int64 / Python int，不依赖任何浮点最优化目标值），且**无需“一带只走一种货”或“四边封死”前提**：
- 单格容量采用混带安全、稀货消环封顶的精确分数背包整值界 Knap_20({(M_g, δ_g)})；
- 多原料机面与核心存货面采用混带安全的端口容量 20 整数运输最小费用 Φ_face^mix（二分森林全极点枚举 + Bellman-Ford 双实现 2,000 例对拍零误差）；
- 开放窗双向贯通桥由无静态障碍行/列守卫与跨界活跃通道上界 L_X, L_Y 给出精确补偿 E_bi(L_X, L_Y)（闭厂或贴墙轴自动归零）。

提供：
1. 式(k)：供 00-Claude-检查方案与门禁/扫.py 调用（全库 11,937 张真图、30.3 万窗逐窗核验 4 组二维势场与 B0 消元线性割）。
2. 合同式(c)：供 00-Claude-检查方案与门禁/咬合.py 调用（4,169 旧分块与 18 死题快筛核验；深度对偶证书另见 c18_benchmarks.py）。
3. 直接运行本脚本：执行 小格.py 第 4 关（主动找反例）与第 6 关（收紧 1 格立刻出紧图 + 自核）极端边界压测与运输核自检。
"""
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import permutations
from pathlib import Path
import random
import sys
import numpy as np

GATE_DIR = Path("~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/00-Claude-检查方案与门禁")
if str(GATE_DIR) not in sys.path:
    sys.path.insert(0, str(GATE_DIR))

SIDES = ("上", "右", "下", "左")
STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}
OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}
SIDE_IDX = {s: i for i, s in enumerate(SIDES)}
RATE = 20
INF = 10**14


def knap20(cap_deltas):
    """计算 max { Σ_g F_g * δ_g : 0 <= F_g <= M_g, Σ_g F_g <= 20 }，纯整数精确返回。"""
    pos = [(int(d), int(m)) for m, d in cap_deltas if d > 0 and m > 0]
    if not pos:
        return 0
    pos.sort(reverse=True)
    rem = RATE
    total = 0
    for d, m in pos:
        take = m if m < rem else rem
        total += take * d
        rem -= take
        if rem == 0:
            break
    return total


def one_good_cost(costs, amount):
    if amount <= 0:
        return 0
    valid = sorted(int(c) for c in costs if c < INF // 2)
    if len(valid) * RATE < amount:
        return INF
    q, r = divmod(amount, RATE)
    res = RATE * sum(valid[:q])
    if r:
        res += r * valid[q]
    return res


def face_min_cost_mix(port_costs_by_good, demands):
    """混带安全的端口运输最小费用 Φ_face^mix（纯整数 Bellman-Ford 逐次最短增广路，支持任意货种数与端口数）。"""
    active = [(idx, int(r)) for idx, (_g, r) in enumerate(demands) if r > 0]
    if not active:
        return 0
    if len(active) == 1:
        idx, r = active[0]
        return one_good_cost(port_costs_by_good[idx], r)

    k_goods = len(active)
    m_ports = len(port_costs_by_good[0])
    total_req = sum(r for _, r in active)
    if total_req > RATE * m_ports:
        return INF

    S = 0
    T = k_goods + m_ports + 1
    N = T + 1
    adj = [[] for _ in range(N)]

    def add_edge(u, v, cap, cost):
        adj[u].append([v, cap, cost, len(adj[v])])
        adj[v].append([u, 0, -cost, len(adj[u]) - 1])

    for i, (orig_idx, r) in enumerate(active):
        u = 1 + i
        add_edge(S, u, r, 0)
        row_c = port_costs_by_good[orig_idx]
        for p in range(m_ports):
            if row_c[p] < INF // 2:
                add_edge(u, 1 + k_goods + p, min(r, RATE), int(row_c[p]))
    for p in range(m_ports):
        add_edge(1 + k_goods + p, T, RATE, 0)

    flow = 0
    cost = 0
    while flow < total_req:
        dist = [INF] * N
        parent_v = [-1] * N
        parent_e = [-1] * N
        in_q = [False] * N
        dist[S] = 0
        queue = [S]
        in_q[S] = True
        head = 0
        while head < len(queue):
            u = queue[head]
            head += 1
            in_q[u] = False
            du = dist[u]
            for ei, (v, cap, w, _rev) in enumerate(adj[u]):
                if cap > 0 and du + w < dist[v]:
                    dist[v] = du + w
                    parent_v[v] = u
                    parent_e[v] = ei
                    if not in_q[v]:
                        in_q[v] = True
                        queue.append(v)
        if dist[T] >= INF // 2:
            return INF
        push = total_req - flow
        curr = T
        while curr != S:
            pv, pe = parent_v[curr], parent_e[curr]
            if adj[pv][pe][1] < push:
                push = adj[pv][pe][1]
            curr = pv
        curr = T
        while curr != S:
            pv, pe = parent_v[curr], parent_e[curr]
            rev = adj[pv][pe][3]
            adj[pv][pe][1] -= push
            adj[curr][rev][1] += push
            curr = pv
        flow += push
        cost += push * dist[T]
    return cost


@lru_cache(None)
def options_mixed_2goods(rA, rB, m):
    """2 货种 × m 端口（每口总容量 20，允许混带！）二分森林全部基本极点精确模式表。
    返回 tuple of rules，每个 rule 为 ((port_k, a_load, b_load), ...)。
    """
    if rA + rB > RATE * m:
        return ()
    qA, remA = divmod(rA, RATE)
    qB, remB = divmod(rB, RATE)
    base_patterns = []

    # 分支 1：无共口 ({A, Idle} + {B, Idle})
    p1 = [(RATE, 0)] * qA + ([(remA, 0)] if remA else []) + [(0, RATE)] * qB + ([(0, remB)] if remB else [])
    if len(p1) <= m:
        base_patterns.append(p1 + [(0, 0)] * (m - len(p1)))

    # 分支 2：1 个三向星口 (remA, remB)，当 remA>0, remB>0, remA+remB <= 20
    if remA > 0 and remB > 0 and remA + remB <= RATE:
        p2 = [(RATE, 0)] * qA + [(0, RATE)] * qB + [(remA, remB)]
        if len(p2) <= m:
            base_patterns.append(p2 + [(0, 0)] * (m - len(p2)))

    # 分支 3：满共口 (remA, 20 - remA) + B 余口 ({A,B} + {B,Idle})，需 remA > 0 且 rB >= 20 - remA
    if remA > 0 and rB >= RATE - remA:
        rB_left = rB - (RATE - remA)
        qb2, rb2 = divmod(rB_left, RATE)
        p3 = [(RATE, 0)] * qA + [(remA, RATE - remA)] + [(0, RATE)] * qb2 + ([(0, rb2)] if rb2 else [])
        if len(p3) <= m:
            base_patterns.append(p3 + [(0, 0)] * (m - len(p3)))

    # 分支 4：满共口 (20 - remB, remB) + A 余口 ({A,B} + {A,Idle})，需 remB > 0 且 rA >= 20 - remB
    if remB > 0 and rA >= RATE - remB:
        rA_left = rA - (RATE - remB)
        qa2, ra2 = divmod(rA_left, RATE)
        p4 = [(0, RATE)] * qB + [(RATE - remB, remB)] + [(RATE, 0)] * qa2 + ([(ra2, 0)] if ra2 else [])
        if len(p4) <= m:
            base_patterns.append(p4 + [(0, 0)] * (m - len(p4)))

    perm_set = set()
    for pat in base_patterns:
        for row in set(permutations(pat)):
            rule = tuple((k, a, b) for k, (a, b) in enumerate(row) if a or b)
            perm_set.add(rule)
    return tuple(sorted(perm_set))


def rect_sums_2d(arr, uw, uh):
    """二维精确 int64 前缀和求所有 (W-uw+1, H-uh+1) 矩形和。arr 形状 (W, H)。"""
    pref = np.pad(arr, ((1, 0), (1, 0))).cumsum(0, dtype=np.int64).cumsum(1, dtype=np.int64)
    return pref[uw:, uh:] - pref[:-uw, uh:] - pref[uw:, :-uh] + pref[:-uw, :-uh]


def panel_cost_vec(arrays, counts):
    """向量化混带安全端口最小费用（arrays: list of (nx, ny, m) int64 数组，counts: tuple of int）。"""
    k = len(counts)
    m = arrays[0].shape[-1]
    if k == 1:
        amt = counts[0]
        if amt <= 0:
            return np.zeros(arrays[0].shape[:-1], dtype=np.int64)
        q, r = divmod(amt, RATE)
        if q + (1 if r else 0) > m:
            return np.full(arrays[0].shape[:-1], INF, dtype=np.int64)
        a = np.sort(arrays[0], axis=-1)
        # 注意不可达端口值为 INF，若被选中则和 >= INF
        cost = RATE * a[..., :q].sum(axis=-1)
        if r:
            cost = cost + r * a[..., q]
        return np.minimum(cost, INF)
    if k == 2:
        rules = options_mixed_2goods(counts[0], counts[1], m)
        if not rules:
            return np.full(arrays[0].shape[:-1], INF, dtype=np.int64)
        best = np.full(arrays[0].shape[:-1], INF, dtype=np.int64)
        a0, a1 = arrays[0], arrays[1]
        for rule in rules:
            invalid = np.zeros(best.shape, dtype=bool)
            v = np.zeros(best.shape, dtype=np.int64)
            for pk, la, lb in rule:
                if la:
                    invalid |= a0[..., pk] >= (INF // 2)
                    v = v + la * a0[..., pk]
                if lb:
                    invalid |= a1[..., pk] >= (INF // 2)
                    v = v + lb * a1[..., pk]
            v = np.where(invalid, INF, v)
            np.minimum(best, v, out=best)
        return best
    # >= 3 种货（仅罕见混装储存箱可能遇到）：逐位置回退纯整数 Bellman-Ford
    nx, ny = arrays[0].shape[:2]
    out = np.full((nx, ny), INF, dtype=np.int64)
    dem = [(i, c) for i, c in enumerate(counts)]
    for ix in range(nx):
        for iy in range(ny):
            p_costs = [[int(arrays[gi][ix, iy, pk]) for pk in range(m)] for gi in range(k)]
            out[ix, iy] = min(INF, face_min_cost_mix(p_costs, dem))
    return out


def assign_distinct(cost_matrix):
    """匈牙利算法求不同物理口最小权指派，并严格断言原始值 == 对偶值。"""
    if not cost_matrix:
        return 0
    n, m = len(cost_matrix), len(cost_matrix[0])
    if n > m:
        return INF
    left = [0] * (n + 1)
    right = [0] * (m + 1)
    match = [0] * (m + 1)
    prev = [0] * (m + 1)
    for i in range(1, n + 1):
        match[0] = i
        j = 0
        marked = [False] * (m + 1)
        slack = [INF * 10] * (m + 1)
        while True:
            marked[j] = True
            a = match[j]
            delta = INF * 10
            jump = 0
            for k in range(1, m + 1):
                if marked[k]:
                    continue
                z = cost_matrix[a - 1][k - 1] - left[a] - right[k]
                if z < slack[k]:
                    slack[k] = z
                    prev[k] = j
                if slack[k] < delta:
                    delta = slack[k]
                    jump = k
            for k in range(m + 1):
                if marked[k]:
                    left[match[k]] += delta
                    right[k] -= delta
                else:
                    slack[k] -= delta
            j = jump
            if not match[j]:
                break
        while j:
            last = prev[j]
            match[j] = match[last]
            j = last
    assert max(right[1:]) <= 0
    for i, row in enumerate(cost_matrix):
        for j, z in enumerate(row):
            assert left[i + 1] + right[j + 1] <= z
    chosen = [cost_matrix[a - 1][j - 1] for j, a in enumerate(match) if j and a]
    assert len(chosen) == n and sum(chosen) == sum(left[1:]) + sum(right[1:])
    if max(chosen, default=0) >= INF // 2:
        return INF
    return sum(chosen)


@lru_cache(None)
def _unit_geometry(kind, out_side):
    if kind in ("粉碎机", "精炼炉", "配件机", "塑形机", "协议储存箱"):
        w, h = 3, 3
    elif kind in ("采种机", "种植机"):
        w, h = 5, 5
    elif kind in ("研磨机", "封装机", "灌装机"):
        w, h = (6, 4) if out_side in ("上", "下") else (4, 6)
    else:
        raise ValueError(f"未知机型 {kind}")
    in_side = OPP[out_side]

    def face_ports(s):
        if s == "上":
            return tuple(((x, 0), "上") for x in range(w))
        if s == "下":
            return tuple(((x, h - 1), "下") for x in range(w))
        if s == "左":
            return tuple(((0, y), "左") for y in range(h))
        return tuple(((w - 1, y), "右") for y in range(h))

    return w, h, face_ports(in_side), face_ports(out_side)


def _core_ports(cx, cy, axis):
    out_sides = ("左", "右") if axis == "左右" else ("上", "下")
    out_ports, in_ports = [], []
    for s in SIDES:
        if s == "上":
            line = [(cx + i, cy) for i in range(9)]
        elif s == "下":
            line = [(cx + i, cy + 8) for i in range(9)]
        elif s == "左":
            line = [(cx, cy + i) for i in range(9)]
        else:
            line = [(cx + 8, cy + i) for i in range(9)]
        if s in out_sides:
            for idx in (1, 4, 7):
                out_ports.append((line[idx], s))
        else:
            for idx in range(1, 8):
                in_ports.append((line[idx], s))
    return in_ports, out_ports


def _prepare_window_data(k):
    """一次解析 扫.py 的窗 k，供 4 组二维势场共享复用！"""
    W, H_win = k.W, k.H
    if W <= 0 or H_win <= 0:
        return None

    in_cell_good = defaultdict(Counter)
    out_cell_good = defaultdict(Counter)
    for x, y, s, it, v, *_ in k.r["流"]:
        if v <= 0:
            continue
        dx, dy = STEP[s]
        p = (x - k.x0, y - k.y0)
        q = (x + dx - k.x0, y + dy - k.y0)
        if 0 <= p[0] < W and 0 <= p[1] < H_win:
            out_cell_good[p[0], p[1], s][it] += v
        if 0 <= q[0] < W and 0 <= q[1] < H_win:
            in_cell_good[q[0], q[1], OPP[s]][it] += v

    O_fix = set(k.空地格)
    fixed_port_demands = []
    forced_fronts = set()
    movable_counts = Counter()  # (kind, area, tuple(in_sorted), tuple(out_sorted)) -> count
    sup_rig = Counter()
    goods_set = set()

    for f in k.定:
        rect_cells = {(f.x + a, f.y + b) for a in range(f.w) for b in range(f.h) if 0 <= f.x + a < W and 0 <= f.y + b < H_win}
        if f.类 == "仓库取货口":
            O_fix |= rect_cells
            port_found = []
            out_g = Counter()
            for (cx, cy) in rect_cells:
                for s in SIDES:
                    for it, val in out_cell_good.get((cx, cy, s), {}).items():
                        out_g[it] += val
                        port_found.append(((cx, cy), s))
            if sum(out_g.values()) > 0:
                if len(out_g) != 1:
                    return None
                it, val = next(iter(out_g.items()))
                pts = sorted(set(port_found))
                if len(pts) != 1:
                    return None
                fixed_port_demands.append(("出", [(it, val)], pts))
                sup_rig[it] += val
                goods_set.add(it)
                (px, py), ps = pts[0]
                fx, fy = px + STEP[ps][0], py + STEP[ps][1]
                if 0 <= fx < W and 0 <= fy < H_win:
                    forced_fronts.add((fx, fy))
        elif f.类 == "协议核心":
            O_fix |= rect_cells
            axis = None
            for cand_ax in ("左右", "上下"):
                in_p, out_p = _core_ports(f.x, f.y, cand_ax)
                out_set, in_set = set(out_p), set(in_p)
                bad = False
                for (cx, cy) in rect_cells:
                    for s in SIDES:
                        if sum(out_cell_good.get((cx, cy, s), {}).values()) > 0 and ((cx, cy), s) not in out_set:
                            bad = True
                        if sum(in_cell_good.get((cx, cy, s), {}).values()) > 0 and ((cx, cy), s) not in in_set:
                            bad = True
                if not bad:
                    axis = cand_ax
                    break
            if axis is None:
                return None
            in_p, out_p = _core_ports(f.x, f.y, axis)
            active_out_ports = 0
            out_tasks = []
            for (px, py), ps in out_p:
                cg = out_cell_good.get((px, py, ps), {})
                if sum(cg.values()) > 0:
                    active_out_ports += 1
                    for it, val in cg.items():
                        out_tasks.append((it, val))
                        sup_rig[it] += val
                        goods_set.add(it)
            if active_out_ports == 6:
                for (px, py), ps in out_p:
                    fx, fy = px + STEP[ps][0], py + STEP[ps][1]
                    if 0 <= fx < W and 0 <= fy < H_win:
                        forced_fronts.add((fx, fy))
            if out_tasks:
                fixed_port_demands.append(("出_逐口", out_tasks, out_p))
            in_tot = Counter()
            for (px, py), ps in in_p:
                for it, val in in_cell_good.get((px, py, ps), {}).items():
                    in_tot[it] += val
                    goods_set.add(it)
            if in_tot:
                fixed_port_demands.append(("进_混收", sorted(in_tot.items()), in_p))
        elif f.类 == "协议储存箱":
            in_d, out_d = Counter(), Counter()
            for (cx, cy) in rect_cells:
                for s in SIDES:
                    for it, val in in_cell_good.get((cx, cy, s), {}).items():
                        in_d[it] += val
                        goods_set.add(it)
                    for it, val in out_cell_good.get((cx, cy, s), {}).items():
                        out_d[it] += val
                        sup_rig[it] += val
                        goods_set.add(it)
            movable_counts["协议储存箱", 9, tuple(sorted(in_d.items())), tuple(sorted(out_d.items()))] += 1

    for m in k.机:
        in_d, out_d = Counter(), Counter()
        if m.进边 in ("上", "下"):
            iy = m.y if m.进边 == "上" else m.y + m.h - 1
            for a in range(m.w):
                for it, val in in_cell_good.get((m.x + a, iy, m.进边), {}).items():
                    in_d[it] += val
                    goods_set.add(it)
        else:
            ix = m.x if m.进边 == "左" else m.x + m.w - 1
            for b in range(m.h):
                for it, val in in_cell_good.get((ix, m.y + b, m.进边), {}).items():
                    in_d[it] += val
                    goods_set.add(it)
        if m.出边 in ("上", "下"):
            oy = m.y if m.出边 == "上" else m.y + m.h - 1
            for a in range(m.w):
                for it, val in out_cell_good.get((m.x + a, oy, m.出边), {}).items():
                    out_d[it] += val
                    sup_rig[it] += val
                    goods_set.add(it)
        else:
            ox = m.x if m.出边 == "左" else m.x + m.w - 1
            for b in range(m.h):
                for it, val in out_cell_good.get((ox, m.y + b, m.出边), {}).items():
                    out_d[it] += val
                    sup_rig[it] += val
                    goods_set.add(it)
        movable_counts[m.型, m.w * m.h, tuple(sorted(in_d.items())), tuple(sorted(out_d.items()))] += 1

    ext_pins = []
    sup_ext = Counter()
    active_bnd_edges = defaultdict(set)
    ext_by_cell = defaultdict(int)
    side_flows = Counter()
    for t in k.过:
        if t.速 <= 0:
            continue
        goods_set.add(t.货)
        active_bnd_edges[t.边, t.向].add(t.格)
        c_xy = (t.格, 0) if t.边 == "上" else (t.格, H_win - 1) if t.边 == "下" else (0, t.格) if t.边 == "左" else (W - 1, t.格)
        ext_pins.append((t.边, t.向, t.货, t.速, c_xy))
        ext_by_cell[c_xy[0], c_xy[1], t.边, t.向, t.货] += t.速
        side_flows[t.边, t.向, t.货] += t.速
        if t.向 == "进":
            sup_ext[t.货] += t.速

    goods = sorted(goods_set) if goods_set else ["蓝铁块"]
    g_map = {g: i for i, g in enumerate(goods)}
    G = len(goods)
    M_cap = np.array([min(RATE, sup_rig[g] + sup_ext[g]) if (sup_rig[g] + sup_ext[g]) > 0 else RATE for g in goods], dtype=np.int64)

    live = np.ones((W, H_win), dtype=bool)
    for (ox, oy) in O_fix:
        if 0 <= ox < W and 0 <= oy < H_win:
            live[ox, oy] = False
    allow = live.astype(np.int64)
    for (fx, fy) in forced_fronts:
        if 0 <= fx < W and 0 <= fy < H_win:
            allow[fx, fy] = 0

    free_rows = [y for y in range(H_win) if bool(live[:, y].all())]
    free_cols = [x for x in range(W) if bool(live[x, :].all())]
    L_X = 0 if (k.墙["左"] or k.墙["右"]) else min(len(active_bnd_edges["左", "进"]), len(active_bnd_edges["左", "出"]), len(active_bnd_edges["右", "进"]), len(active_bnd_edges["右", "出"]), len(free_rows))
    L_Y = 0 if (k.墙["上"] or k.墙["下"]) else min(len(active_bnd_edges["上", "进"]), len(active_bnd_edges["上", "出"]), len(active_bnd_edges["下", "进"]), len(active_bnd_edges["下", "出"]), len(free_cols))

    return dict(
        W=W, H=H_win, live=live, allow=allow, n_free=int(live.sum()),
        goods=goods, g_map=g_map, G=G, M_cap=M_cap,
        fixed_port_demands=fixed_port_demands, movable_counts=movable_counts,
        ext_pins=ext_pins, ext_by_cell=ext_by_cell, side_flows=side_flows,
        free_rows=free_rows, free_cols=free_cols, L_X=L_X, L_Y=L_Y,
        open_sides={s for s in SIDES if not k.墙[s]},
    )


def _eval_prepared_field(prep, H_arr, U_arr, V_arr, use_side_beta=False):
    """用向量化精确 int64 核评估单组 (H_arr, U_arr, V_arr)。
    H_arr: (W, H) int64; U_arr, V_arr: (W, H, 4, G) int64。
    """
    W, H_win = prep["W"], prep["H"]
    live, allow = prep["live"], prep["allow"]
    G, M_cap = prep["G"], prep["M_cap"]
    goods, g_map = prep["goods"], prep["g_map"]
    open_sides = prep["open_sides"]
    ext_by_cell = prep["ext_by_cell"]

    H_eff = np.where(live, H_arr, 0)

    # 1. 向量化计算每格 Π_flat(c) 与桥四槽 Π_lr, Π_rl, Π_tb, Π_bt（含多稀货分数背包 Knap_20）
    # flat_best[x, y, g] = max(0, max_{i != j} (U[x,y,i,g] - V[x,y,j,g]))
    flat_best = np.zeros((W, H_win, G), dtype=np.int64)
    for i in range(4):
        for j in range(4):
            if i != j:
                np.maximum(flat_best, U_arr[:, :, i, :] - V_arr[:, :, j, :], out=flat_best)

    def vec_knap20(deltas_3d):
        """对形状 (W, H, G) 的非负落差数组与 M_cap (G,) 精确向量化计算 Knap_20！"""
        if G == 1:
            return deltas_3d[:, :, 0] * int(M_cap[0])
        if bool((M_cap == RATE).all()):
            return np.max(deltas_3d, axis=2) * RATE
        # 按落差从大到小排序后对对应 M_cap 做前缀截断 min(20, cumsum)
        order = np.argsort(-deltas_3d, axis=2)
        sorted_d = np.take_along_axis(deltas_3d, order, axis=2)
        sorted_m = M_cap[order]
        cum_m = np.cumsum(sorted_m, axis=2)
        prev_m = cum_m - sorted_m
        take = np.clip(RATE - prev_m, 0, sorted_m)
        return (sorted_d * take).sum(axis=2, dtype=np.int64)

    pi_flat = vec_knap20(flat_best)
    pi_tb = vec_knap20(np.maximum(0, U_arr[:, :, 0, :] - V_arr[:, :, 2, :]))
    pi_bt = vec_knap20(np.maximum(0, U_arr[:, :, 2, :] - V_arr[:, :, 0, :]))
    pi_rl = vec_knap20(np.maximum(0, U_arr[:, :, 1, :] - V_arr[:, :, 3, :]))
    pi_lr = vec_knap20(np.maximum(0, U_arr[:, :, 3, :] - V_arr[:, :, 1, :]))

    pi_1 = np.where(live, np.maximum(pi_flat, np.maximum(pi_lr, pi_rl) + np.maximum(pi_tb, pi_bt)), 0)
    w_arr = np.where(live, np.maximum(0, pi_1 - H_eff), 0)

    L_X, L_Y = prep["L_X"], prep["L_Y"]
    E_bi = 0
    if L_X > 0:
        min_x = np.minimum(pi_lr, pi_rl)
        r_ex = sorted((int(min_x[:, y].sum()) for y in prep["free_rows"]), reverse=True)
        E_bi += sum(r_ex[:L_X])
    if L_Y > 0:
        min_y = np.minimum(pi_tb, pi_bt)
        c_ex = sorted((int(min_y[x, :].sum()) for x in prep["free_cols"]), reverse=True)
        E_bi += sum(c_ex[:L_Y])

    # 2. 边界参考势与每个 (io, side, gi) 的端口代价场 front_field[x, y]
    beta_side = {}
    if use_side_beta:
        for s in open_sides:
            di = SIDE_IDX[s]
            if s == "上":
                mask = live[:, 0]
                u_s, v_s = U_arr[mask, 0, di, :], V_arr[mask, 0, di, :]
            elif s == "下":
                mask = live[:, H_win - 1]
                u_s, v_s = U_arr[mask, H_win - 1, di, :], V_arr[mask, H_win - 1, di, :]
            elif s == "左":
                mask = live[0, :]
                u_s, v_s = U_arr[0, mask, di, :], V_arr[0, mask, di, :]
            else:
                mask = live[W - 1, :]
                u_s, v_s = U_arr[W - 1, mask, di, :], V_arr[W - 1, mask, di, :]
            for gi, g in enumerate(goods):
                beta_side[s, "进", g] = int(u_s[:, gi].min()) if u_s.shape[0] else 0
                beta_side[s, "出", g] = int((-v_s[:, gi]).min()) if v_s.shape[0] else 0

    front_cache = {}

    def get_front(io, side, g):
        key = (io, side, g)
        if key in front_cache:
            return front_cache[key]
        gi = g_map[g]
        di = SIDE_IDX[side]
        opp_i = (di + 2) % 4
        dx, dy = STEP[side]
        field = np.full((W, H_win), INF, dtype=np.int64)
        # 内部邻格在 F 中
        src_x0, src_x1 = max(0, -dx), min(W, W - dx)
        src_y0, src_y1 = max(0, -dy), min(H_win, H_win - dy)
        dst_x0, dst_x1 = src_x0 + dx, src_x1 + dx
        dst_y0, dst_y1 = src_y0 + dy, src_y1 + dy
        if src_x0 < src_x1 and src_y0 < src_y1:
            nb_live = live[dst_x0:dst_x1, dst_y0:dst_y1]
            vals = U_arr[dst_x0:dst_x1, dst_y0:dst_y1, opp_i, gi] if io == "出" else -V_arr[dst_x0:dst_x1, dst_y0:dst_y1, opp_i, gi]
            sub = field[src_x0:src_x1, src_y0:src_y1]
            sub[nb_live] = vals[nb_live]
        # 贴开放窗边直顶
        if side in open_sides:
            if use_side_beta:
                bval = -beta_side[side, io, g]
                if side == "上":
                    field[:, 0] = bval
                elif side == "下":
                    field[:, H_win - 1] = bval
                elif side == "左":
                    field[0, :] = bval
                else:
                    field[W - 1, :] = bval
            else:
                if side == "上":
                    coords = [(x, 0) for x in range(W)]
                elif side == "下":
                    coords = [(x, H_win - 1) for x in range(W)]
                elif side == "左":
                    coords = [(0, y) for y in range(H_win)]
                else:
                    coords = [(W - 1, y) for y in range(H_win)]
                for cx, cy in coords:
                    if ext_by_cell.get((cx, cy, side, io, g), 0) > 0:
                        if live[cx, cy]:
                            field[cx, cy] = int(V_arr[cx, cy, di, gi]) if io == "出" else int(-U_arr[cx, cy, di, gi])
                        else:
                            field[cx, cy] = 0
        front_cache[key] = field
        return field

    # 3. 外口项 P_ext 与固定设施项 P_fix
    if use_side_beta:
        P_ext = sum(rate * beta_side[s, io, g] for (s, io, g), rate in prep["side_flows"].items() if s in open_sides)
    else:
        P_ext = 0
        for s, io, g, rate, (cx, cy) in prep["ext_pins"]:
            if live[cx, cy]:
                gi = g_map[g]
                di = SIDE_IDX[s]
                P_ext += rate * (int(U_arr[cx, cy, di, gi]) if io == "进" else int(-V_arr[cx, cy, di, gi]))

    P_fix = 0
    for kind_tag, tasks, ports in prep["fixed_port_demands"]:
        if kind_tag == "出":
            (it, val) = tasks[0]
            ((cx, cy), ps) = ports[0]
            up = int(get_front("出", ps, it)[cx, cy])
            if up >= INF // 2:
                return -1e9
            P_fix += val * up
        elif kind_tag == "出_逐口":
            mat = []
            for it, val in tasks:
                row = []
                for (cx, cy), ps in ports:
                    up = int(get_front("出", ps, it)[cx, cy])
                    row.append(INF if up >= INF // 2 else val * up)
                mat.append(row)
            ans = assign_distinct(mat)
            if ans >= INF // 2:
                return -1e9
            P_fix += ans
        elif kind_tag == "进_混收":
            p_costs = [[int(get_front("进", ps, it)[cx, cy]) for (cx, cy), ps in ports] for it, _val in tasks]
            ans = face_min_cost_mix(p_costs, tasks)
            if ans >= INF // 2:
                return -1e9
            P_fix += ans

    # 4. 向量化扫描每种可移动刚体的全局最低姿态价
    sum_pi = 0
    total_movable_area = 0
    for (u_kind, u_area, in_tup, out_tup), cnt in prep["movable_counts"].items():
        total_movable_area += u_area * cnt
        best_pose = INF
        for out_s in SIDES:
            uw, uh, in_pts, out_pts = _unit_geometry(u_kind, out_s)
            if uw > W or uh > H_win:
                continue
            nx, ny = W - uw + 1, H_win - uh + 1
            valid_mask = rect_sums_2d(allow, uw, uh) == (uw * uh)
            if not bool(valid_mask.any()):
                continue
            tax = rect_sums_2d(H_eff, uw, uh)

            for io_tag, dem_tup, pts in (("进", in_tup, in_pts), ("出", out_tup, out_pts)):
                if not dem_tup:
                    continue
                f_side = pts[0][1]
                arrs = []
                counts = []
                for it, rg in dem_tup:
                    ff = get_front(io_tag, f_side, it)
                    slots = [ff[px : px + nx, py : py + ny] for (px, py), _ in pts]
                    arrs.append(np.stack(slots, axis=2))
                    counts.append(rg)
                z = panel_cost_vec(arrs, tuple(counts))
                # 贴边直顶总额度校验（非 use_side_beta 时）
                if not use_side_beta and f_side in open_sides:
                    if f_side in ("左", "右"):
                        bx = 0 if f_side == "左" else nx - 1
                        for by in range(ny):
                            if not valid_mask[bx, by] or z[bx, by] >= INF // 2:
                                continue
                            for it, rg in dem_tup:
                                cred = sum(ext_by_cell.get((px + bx, py + by, f_side, io_tag, it), 0) for (px, py), _ in pts)
                                if cred < rg:
                                    z[bx, by] = INF
                                    break
                    else:
                        by = 0 if f_side == "上" else ny - 1
                        for bx in range(nx):
                            if not valid_mask[bx, by] or z[bx, by] >= INF // 2:
                                continue
                            for it, rg in dem_tup:
                                cred = sum(ext_by_cell.get((px + bx, py + by, f_side, io_tag, it), 0) for (px, py), _ in pts)
                                if cred < rg:
                                    z[bx, by] = INF
                                    break
                valid_mask &= z < (INF // 2)
                tax = tax + z

            if bool(valid_mask.any()):
                cand_min = int(tax[valid_mask].min())
                if cand_min < best_pose:
                    best_pose = cand_min
        if best_pose >= INF // 2:
            return -1e9
        sum_pi += best_pose * cnt

    # 5. B0 截值恒等与总余量核算
    K_room = max(0, prep["n_free"] - total_movable_area)
    w_vals = np.sort(w_arr[live])[::-1]
    top_K_sum = int(w_vals[:K_room].sum()) if K_room > 0 else 0
    B0 = int(w_vals[0]) if (K_room == 0 and len(w_vals) > 0) else (int(w_vals[min(K_room, len(w_vals)) - 1]) if len(w_vals) > 0 else 0)
    linear_cap = B0 * K_room + int(np.maximum(0, w_vals - B0).sum())
    assert linear_cap == top_K_sum

    total_rent = int(H_eff.sum())
    lhs_due = P_fix + P_ext + sum_pi - total_rent
    rhs_cap = linear_cap + E_bi
    return (rhs_cap - lhs_due) / 20.0


def 式(k):
    prep = _prepare_window_data(k)
    if prep is None:
        return None
    W, H_win, G = prep["W"], prep["H"], prep["G"]

    # 1. 均一地租与必运前格 (H=20, U=V=0)
    H0 = np.full((W, H_win), 20, dtype=np.int64)
    Z = np.zeros((W, H_win, 4, G), dtype=np.int64)
    m_rent = _eval_prepared_field(prep, H0, Z, Z, use_side_beta=False)

    # 2. 单跳握手非对称势 (H=20, U=1, V=0)
    U_hop = np.ones((W, H_win, 4, G), dtype=np.int64)
    m_hop = _eval_prepared_field(prep, H0, U_hop, Z, use_side_beta=False)

    # 3. 二维对角梯度流势 + 稀货背包封顶 (H=40, U=V=格边中点势)
    sf = prep["side_flows"]
    H_diag = np.full((W, H_win), 40, dtype=np.int64)
    U_diag = np.zeros((W, H_win, 4, G), dtype=np.int64)
    xs = np.arange(W, dtype=np.int64)[:, None]
    ys = np.arange(H_win, dtype=np.int64)[None, :]
    for gi, g in enumerate(prep["goods"]):
        fx = (sf["左", "进", g] + sf["右", "出", g]) - (sf["右", "进", g] + sf["左", "出", g])
        fy = (sf["上", "进", g] + sf["下", "出", g]) - (sf["下", "进", g] + sf["上", "出", g])
        sx = -1 if fx > 0 else (1 if fx < 0 else -1)
        sy = -1 if fy > 0 else (1 if fy < 0 else 0)
        base_pot = 2 * sx * xs + 2 * sy * ys
        for di, s in enumerate(SIDES):
            dx, dy = STEP[s]
            U_diag[:, :, di, gi] = base_pot + (sx * dx + sy * dy)
    m_diag = _eval_prepared_field(prep, H_diag, U_diag, U_diag, use_side_beta=False)

    # 4. 无窗边通用 B0 线性消元割
    m_plane = _eval_prepared_field(prep, H_diag, U_diag, U_diag, use_side_beta=True)

    return {
        "C18_均一地租与必运前格": m_rent,
        "C18_单跳握手非对称势": m_hop,
        "C18_二维对角流势_稀货混带": m_diag,
        "C18_无窗边B0消元线性割": m_plane,
    }


def _eval_contract_fast(c):
    """供 咬合.py 在 4,169 旧分块与 18 死题上运行确定性二维势差场快筛（向量化极速版）。"""
    from blocks.catalog import SPECS, size

    d = c.d
    W, H_win = c.W, c.H
    (fx, fy), (rW, rH) = d["xy"], d["root"]
    core = d.get("核")
    if core is not None and core[0] is None:
        return None

    live = np.ones((W, H_win), dtype=bool)
    for rx, ry, rw, rh in d.get("空地", ()):
        x0, x1 = max(0, rx), min(W, rx + rw)
        y0, y1 = max(0, ry), min(H_win, ry + rh)
        if x0 < x1 and y0 < y1:
            live[x0:x1, y0:y1] = False

    forced_fronts = set()
    walls = d.get("墙口", ())
    quotas = d.get("配额", {})
    all_walls_active = (sum(quotas.values()) == len(walls)) if quotas else all(bool(ore) for _, _, ore in walls)
    wall_ports = []
    for side, st, ore in walls:
        if side == "左":
            strip = [(0 - fx, st + j - fy) for j in range(3)]
            p_cell, p_side = (0 - fx, st + 1 - fy), "右"
        elif side == "下":
            strip = [(st + j - fx, rH - 1 - fy) for j in range(3)]
            p_cell, p_side = (st + 1 - fx, rH - 1 - fy), "上"
        elif side == "右":
            strip = [(rW - 1 - fx, st + j - fy) for j in range(3)]
            p_cell, p_side = (rW - 1 - fx, st + 1 - fy), "左"
        else:
            strip = [(st + j - fx, 0 - fy) for j in range(3)]
            p_cell, p_side = (st + 1 - fx, 0 - fy), "下"
        for sx_, sy_ in strip:
            if 0 <= sx_ < W and 0 <= sy_ < H_win:
                live[sx_, sy_] = False
        wall_ports.append((p_cell, p_side, ore))
        if all_walls_active or ore:
            nx, ny = p_cell[0] + STEP[p_side][0], p_cell[1] + STEP[p_side][1]
            if 0 <= nx < W and 0 <= ny < H_win:
                forced_fronts.add((nx, ny))

    core_in_ports, core_out_ports = [], []
    core_outs, core_ins = [], []
    if core is not None:
        (cx_abs, cy_abs), axis, outs, ins = core
        cx, cy = cx_abs - fx, cy_abs - fy
        x0, x1 = max(0, cx), min(W, cx + 9)
        y0, y1 = max(0, cy), min(H_win, cy + 9)
        if x0 < x1 and y0 < y1:
            live[x0:x1, y0:y1] = False
        core_in_ports, core_out_ports = _core_ports(cx, cy, axis)
        core_outs, core_ins = outs, ins
        if sum(cnt for _, _, cnt in outs) == 6:
            for (px, py), ps in core_out_ports:
                nx, ny = px + STEP[ps][0], py + STEP[ps][1]
                if 0 <= nx < W and 0 <= ny < H_win:
                    forced_fronts.add((nx, ny))

    allow = live.astype(np.int64)
    for px, py in forced_fronts:
        allow[px, py] = 0

    units = []
    goods_set = set()
    sup_total = Counter()
    for spec, cnt in c.规格.items():
        if cnt <= 0:
            continue
        info = SPECS[spec]
        kind = info["机型"]
        w0, h0 = size(spec)
        in_d = tuple(sorted((it, r) for it, r, _ in info["进货"]))
        out_d = tuple(sorted((it, r) for it, r, _ in info["出货"]))
        for it, r in out_d:
            sup_total[it] += r * cnt
            goods_set.add(it)
        for it, _ in in_d:
            goods_set.add(it)
        units.append((kind, w0 * h0, cnt, in_d, out_d))

    n_box = d.get("箱", 0)
    for ore, cnt in quotas.items():
        if cnt > 0:
            sup_total[ore] += RATE * cnt
            goods_set.add(ore)
    if not quotas:
        for _, _, ore in walls:
            if ore:
                sup_total[ore] += RATE
                goods_set.add(ore)
    for _s, ore, cnt in core_outs:
        if cnt > 0:
            sup_total[ore] += RATE * cnt
            goods_set.add(ore)
    for it, _r in core_ins:
        goods_set.add(it)

    pins = d.get("过", ())
    ext_by_cell = defaultdict(int)
    active_bnd = Counter()
    for s, io, g, v, lo, hi in pins:
        if v <= 0:
            continue
        goods_set.add(g)
        active_bnd[s, io] += 1
        if io == "进":
            sup_total[g] += v
        for z in range(lo, hi + 1):
            c_xy = (z, 0) if s == "上" else (z, H_win - 1) if s == "下" else (0, z) if s == "左" else (W - 1, z)
            if 0 <= c_xy[0] < W and 0 <= c_xy[1] < H_win:
                ext_by_cell[c_xy[0], c_xy[1], s, io, g] += v

    goods = sorted(goods_set) if goods_set else ["源矿"]
    g_map = {g: i for i, g in enumerate(goods)}
    G = len(goods)
    M_cap = np.array([RATE if n_box > 0 else (min(RATE, sup_total[g]) if sup_total[g] > 0 else RATE) for g in goods], dtype=np.int64)
    closed_root = (rW == 70 and rH == 70 and len(walls) >= 46)
    open_sides = {s for s in SIDES if not c.墙[s]}
    free_rows = [y for y in range(H_win) if bool(live[:, y].all())]
    free_cols = [x for x in range(W) if bool(live[x, :].all())]
    L_X = 0 if (closed_root or c.墙["左"] or c.墙["右"]) else min(active_bnd["左", "进"], active_bnd["左", "出"], active_bnd["右", "进"], active_bnd["右", "出"], len(free_rows))
    L_Y = 0 if (closed_root or c.墙["上"] or c.墙["下"]) else min(active_bnd["上", "进"], active_bnd["上", "出"], active_bnd["下", "进"], active_bnd["下", "出"], len(free_cols))

    def eval_arr(H_arr, U_arr, V_arr):
        H_eff = np.where(live, H_arr, 0)
        flat_best = np.zeros((W, H_win, G), dtype=np.int64)
        for i in range(4):
            for j in range(4):
                if i != j:
                    np.maximum(flat_best, U_arr[:, :, i, :] - V_arr[:, :, j, :], out=flat_best)

        def vknap(d3):
            if bool((M_cap == RATE).all()):
                return np.max(d3, axis=2) * RATE
            order = np.argsort(-d3, axis=2)
            sd = np.take_along_axis(d3, order, axis=2)
            sm = M_cap[order]
            cm = np.cumsum(sm, axis=2)
            return (sd * np.clip(RATE - (cm - sm), 0, sm)).sum(axis=2, dtype=np.int64)

        p_flat = vknap(flat_best)
        ptb = vknap(np.maximum(0, U_arr[:, :, 0, :] - V_arr[:, :, 2, :]))
        pbt = vknap(np.maximum(0, U_arr[:, :, 2, :] - V_arr[:, :, 0, :]))
        prl = vknap(np.maximum(0, U_arr[:, :, 1, :] - V_arr[:, :, 3, :]))
        plr = vknap(np.maximum(0, U_arr[:, :, 3, :] - V_arr[:, :, 1, :]))
        pi_1 = np.where(live, np.maximum(p_flat, np.maximum(plr, prl) + np.maximum(ptb, pbt)), 0)
        w_arr = np.where(live, np.maximum(0, pi_1 - H_eff), 0)
        E_bi = 0
        if L_X > 0:
            mx = np.minimum(plr, prl)
            E_bi += sum(sorted((int(mx[:, y].sum()) for y in free_rows), reverse=True)[:L_X])
        if L_Y > 0:
            my = np.minimum(ptb, pbt)
            E_bi += sum(sorted((int(my[x, :].sum()) for x in free_cols), reverse=True)[:L_Y])

        fcache = {}

        def gfront(io, side, g):
            key = (io, side, g)
            if key in fcache:
                return fcache[key]
            gi = g_map[g]
            di = SIDE_IDX[side]
            opp_i = (di + 2) % 4
            dx, dy = STEP[side]
            fld = np.full((W, H_win), INF, dtype=np.int64)
            sx0, sx1 = max(0, -dx), min(W, W - dx)
            sy0, sy1 = max(0, -dy), min(H_win, H_win - dy)
            dx0, dx1, dy0, dy1 = sx0 + dx, sx1 + dx, sy0 + dy, sy1 + dy
            if sx0 < sx1 and sy0 < sy1:
                nl = live[dx0:dx1, dy0:dy1]
                vals = U_arr[dx0:dx1, dy0:dy1, opp_i, gi] if io == "出" else -V_arr[dx0:dx1, dy0:dy1, opp_i, gi]
                sub = fld[sx0:sx1, sy0:sy1]
                sub[nl] = vals[nl]
            if side in open_sides:
                coords = [(x, 0) for x in range(W)] if side == "上" else [(x, H_win - 1) for x in range(W)] if side == "下" else [(0, y) for y in range(H_win)] if side == "左" else [(W - 1, y) for y in range(H_win)]
                for cx_, cy_ in coords:
                    if ext_by_cell.get((cx_, cy_, side, io, g), 0) > 0:
                        fld[cx_, cy_] = (int(V_arr[cx_, cy_, di, gi]) if io == "出" else int(-U_arr[cx_, cy_, di, gi])) if live[cx_, cy_] else 0
            fcache[key] = fld
            return fld

        fixed_bnd_ports = set()
        for (wx, wy), ws, _wore in wall_ports:
            if 0 <= wx < W and 0 <= wy < H_win:
                fixed_bnd_ports.add((wx, wy, ws, "出"))
        for (px, py), ps in core_out_ports:
            if 0 <= px < W and 0 <= py < H_win:
                fixed_bnd_ports.add((px, py, ps, "出"))
        for (px, py), ps in core_in_ports:
            if 0 <= px < W and 0 <= py < H_win:
                fixed_bnd_ports.add((px, py, ps, "进"))

        P_ext = 0
        for s, io, g, v, lo, hi in pins:
            if v <= 0:
                continue
            gi = g_map[g]
            di = SIDE_IDX[s]
            ch = []
            for z in range(lo, hi + 1):
                cx_, cy_ = (z, 0) if s == "上" else (z, H_win - 1) if s == "下" else (0, z) if s == "左" else (W - 1, z)
                if 0 <= cx_ < W and 0 <= cy_ < H_win and (live[cx_, cy_] or (cx_, cy_, s, io) in fixed_bnd_ports):
                    ch.append(int(U_arr[cx_, cy_, di, gi]) if io == "进" else int(-V_arr[cx_, cy_, di, gi]))
            if not ch:
                return -1.0
            P_ext += v * min(ch)

        P_fix = 0
        if walls:
            def w_up(pc, ps, ore):
                nx_, ny_ = pc[0] + STEP[ps][0], pc[1] + STEP[ps][1]
                if 0 <= nx_ < W and 0 <= ny_ < H_win and live[nx_, ny_]:
                    return int(U_arr[nx_, ny_, SIDE_IDX[OPP[ps]], g_map[ore]])
                if not (0 <= nx_ < W and 0 <= ny_ < H_win) and ps in open_sides and ext_by_cell.get((pc[0], pc[1], ps, "出", ore), 0) > 0:
                    return int(V_arr[pc[0], pc[1], SIDE_IDX[ps], g_map[ore]])
                return INF

            if quotas:
                tasks = [ore for ore, cnt in sorted(quotas.items()) for _ in range(cnt)]
                mat = [[(INF if w_up(pc, ps, ore) >= INF // 2 else RATE * w_up(pc, ps, ore)) for pc, ps, _ in wall_ports] for ore in tasks]
                ans = assign_distinct(mat)
                if ans >= INF // 2:
                    return -1.0
                P_fix += ans
            else:
                for pc, ps, ore in wall_ports:
                    if ore:
                        up = w_up(pc, ps, ore)
                        if up >= INF // 2:
                            return -1.0
                        P_fix += RATE * up

        if core is not None:
            def c_up(pc, ps, io, it):
                nx_, ny_ = pc[0] + STEP[ps][0], pc[1] + STEP[ps][1]
                gi = g_map[it]
                if 0 <= nx_ < W and 0 <= ny_ < H_win and live[nx_, ny_]:
                    opp_i = SIDE_IDX[OPP[ps]]
                    return int(U_arr[nx_, ny_, opp_i, gi]) if io == "出" else int(-V_arr[nx_, ny_, opp_i, gi])
                if not (0 <= nx_ < W and 0 <= ny_ < H_win) and ps in open_sides and ext_by_cell.get((pc[0], pc[1], ps, io, it), 0) > 0:
                    di = SIDE_IDX[ps]
                    return int(V_arr[pc[0], pc[1], di, gi]) if io == "出" else int(-U_arr[pc[0], pc[1], di, gi])
                return INF

            if core_outs:
                tasks = [(ore, s_req) for s_req, ore, cnt in core_outs for _ in range(cnt)]
                mat = [[(INF if (s_req not in (None, ps) or c_up(pc, ps, "出", ore) >= INF // 2) else RATE * c_up(pc, ps, "出", ore)) for pc, ps in core_out_ports] for ore, s_req in tasks]
                ans = assign_distinct(mat)
                if ans >= INF // 2:
                    return -1.0
                P_fix += ans
            if core_ins:
                in_tot = Counter()
                for it, r in core_ins:
                    in_tot[it] += r
                in_tasks = sorted(in_tot.items())
                p_costs = [[c_up(pc, ps, "进", it) for pc, ps in core_in_ports] for it, _ in in_tasks]
                ans = face_min_cost_mix(p_costs, in_tasks)
                if ans >= INF // 2:
                    return -1.0
                P_fix += ans

        sum_pi = 0
        tot_area = 0
        for kind, area, cnt, in_tup, out_tup in units:
            tot_area += area * cnt
            best = INF
            for out_s in SIDES:
                uw, uh, in_pts, out_pts = _unit_geometry(kind, out_s)
                if uw > W or uh > H_win:
                    continue
                nx_, ny_ = W - uw + 1, H_win - uh + 1
                vm = rect_sums_2d(allow, uw, uh) == (uw * uh)
                if not bool(vm.any()):
                    continue
                tax = rect_sums_2d(H_eff, uw, uh)
                for io_tag, dtup, pts in (("进", in_tup, in_pts), ("出", out_tup, out_pts)):
                    fs = pts[0][1]
                    arrs = [np.stack([gfront(io_tag, fs, it)[px : px + nx_, py : py + ny_] for (px, py), _ in pts], axis=2) for it, _ in dtup]
                    z = panel_cost_vec(arrs, tuple(rg for _, rg in dtup))
                    if fs in open_sides:
                        if fs in ("左", "右"):
                            bx = 0 if fs == "左" else nx_ - 1
                            for by in range(ny_):
                                if vm[bx, by] and z[bx, by] < INF // 2:
                                    if any(sum(ext_by_cell.get((px + bx, py + by, fs, io_tag, it), 0) for (px, py), _ in pts) < rg for it, rg in dtup):
                                        z[bx, by] = INF
                        else:
                            by = 0 if fs == "上" else ny_ - 1
                            for bx in range(nx_):
                                if vm[bx, by] and z[bx, by] < INF // 2:
                                    if any(sum(ext_by_cell.get((px + bx, py + by, fs, io_tag, it), 0) for (px, py), _ in pts) < rg for it, rg in dtup):
                                        z[bx, by] = INF
                    vm &= z < (INF // 2)
                    tax = tax + z
                if bool(vm.any()):
                    best = min(best, int(tax[vm].min()))
            if best >= INF // 2:
                return -1.0
            sum_pi += best * cnt

        if n_box > 0:
            tot_area += 9 * n_box
            if W < 3 or H_win < 3:
                return -1.0
            vm_b = rect_sums_2d(allow, 3, 3) == 9
            if not bool(vm_b.any()):
                return -1.0
            sum_pi += int(rect_sums_2d(H_eff, 3, 3)[vm_b].min()) * n_box

        n_free = int(live.sum())
        if tot_area > n_free:
            return float(n_free - tot_area)
        K_room = n_free - tot_area
        w_vals = np.sort(w_arr[live])[::-1]
        rhs_cap = (int(w_vals[:K_room].sum()) if K_room > 0 else 0) + E_bi
        lhs_due = P_fix + P_ext + sum_pi - int(H_eff.sum())
        return (rhs_cap - lhs_due) / 20.0

    H1 = np.full((W, H_win), 20, dtype=np.int64)
    U1 = np.ones((W, H_win, 4, G), dtype=np.int64)
    V1 = np.zeros((W, H_win, 4, G), dtype=np.int64)
    best_m = eval_arr(H1, U1, V1)

    if core is not None and best_m >= 0:
        (cx_abs, cy_abs), _ax, _outs, _ins = core
        cx, cy = cx_abs - fx, cy_abs - fy
        pockets = []
        if 0 < cy <= H_win:
            pockets.append((max(0, cx), min(W, cx + 9), 0, min(H_win, cy)))
        if 0 <= cy + 9 < H_win:
            pockets.append((max(0, cx), min(W, cx + 9), max(0, cy + 9), H_win))
        if 0 < cx <= W:
            pockets.append((0, min(W, cx), max(0, cy), min(H_win, cy + 9)))
        if 0 <= cx + 9 < W:
            pockets.append((max(0, cx + 9), W, max(0, cy), min(H_win, cy + 9)))
        for x0, x1, y0, y1 in pockets:
            if x0 >= x1 or y0 >= y1 or (x1 - x0) * (y1 - y0) > 45:
                continue
            pmask = np.zeros((W, H_win), dtype=bool)
            pmask[x0:x1, y0:y1] = live[x0:x1, y0:y1]
            if not bool(pmask.any()):
                continue
            H2 = np.zeros((W, H_win), dtype=np.int64)
            U2 = np.zeros((W, H_win, 4, G), dtype=np.int64)
            V2 = np.zeros((W, H_win, 4, G), dtype=np.int64)
            for px, py in zip(*np.where(pmask)):
                for di, s in enumerate(SIDES):
                    nx_, ny_ = px + STEP[s][0], py + STEP[s][1]
                    in_p_nb = 0 <= nx_ < W and 0 <= ny_ < H_win and pmask[nx_, ny_]
                    out_or_obs = not (0 <= nx_ < W and 0 <= ny_ < H_win and live[nx_, ny_])
                    U2[px, py, di, :] = 1 if (in_p_nb or out_or_obs) else 0
                    V2[px, py, di, :] = 1 if in_p_nb else 0
            best_m = min(best_m, eval_arr(H2, U2, V2))

    return {"C18_确定性快筛包络": best_m}


def 合同式(c):
    return _eval_contract_fast(c)


def _self_test_transportation_kernel():
    """用 2,000 组随机 2 货种 × 6 端口算例同时核对 options_mixed_2goods、face_min_cost_mix 与 scipy.linprog 全幺模最优值！"""
    from scipy.optimize import linprog

    rng = random.Random(20270102)
    for idx in range(2000):
        m = rng.choice([3, 4, 5, 6])
        rA = rng.randint(1, 20 * (m - 1))
        rB = rng.randint(1, max(1, 20 * m - rA + 5))
        cA = [rng.choice([rng.randint(-25, 25), INF]) for _ in range(m)]
        cB = [rng.choice([rng.randint(-25, 25), INF]) for _ in range(m)]
        got_bf = face_min_cost_mix([cA, cB], [("A", rA), ("B", rB)])
        arrs = [np.array(cA, dtype=np.int64).reshape(1, 1, m), np.array(cB, dtype=np.int64).reshape(1, 1, m)]
        got_vec = int(panel_cost_vec(arrs, (rA, rB))[0, 0])
        assert got_bf == got_vec, (idx, got_bf, got_vec, rA, rB, cA, cB)
        if idx < 200:
            c_vec, bounds = [], []
            for row in (cA, cB):
                for v in row:
                    c_vec.append(0.0 if v >= INF // 2 else float(v))
                    bounds.append((0, 0) if v >= INF // 2 else (0, float(RATE)))
            A_eq = np.zeros((2, 2 * m))
            A_eq[0, :m] = 1.0
            A_eq[1, m:] = 1.0
            A_ub = np.zeros((m, 2 * m))
            for p in range(m):
                A_ub[p, p] = 1.0
                A_ub[p, m + p] = 1.0
            sol = linprog(c_vec, A_ub=A_ub, b_ub=np.full(m, float(RATE)), A_eq=A_eq, b_eq=np.array([float(rA), float(rB)]), bounds=bounds, method="highs")
            if not sol.success:
                assert got_bf >= INF // 2
            else:
                assert got_bf == round(sol.fun), (got_bf, sol.fun)
    print("  [PASS] options_mixed_2goods vs face_min_cost_mix 2,000 组随机混带端口算例 (含 200 组 linprog) 100% 精确同值！")


def run_xiaoge_checks():
    from 小格 import 小格, 自核
    from 扫 import 块

    print("=== [C18 预检] 混带端口运输核与二分森林全极点表自检 ===")
    _self_test_transportation_kernel()

    print("=== [C18 第 4 关 & 第 6 关] 小格.py 六大极端边界主动造反例与收紧一格核验 ===")

    # 边界 1a：单向双轴十字桥（3x3，左->右 20 份蓝铁矿，上->下 20 份蓝铁块，右进=0，下进=0 => 单向十字交叉！）
    # C18 给出最少运输格 T >= 5（中心 1 座十字桥 + 四臂 4 格带 = 5 格）：T <= 4 严格无解，T = 5 取等且过自核！
    g_br1 = 小格(3, 3, 墙="", 型={"精炼炉:蓝铁块": 1}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    g_br1.m.add(g_br1.台() == 0)
    g_br1.m.add(g_br1.过量("左", "进", "蓝铁矿") == 20)
    g_br1.m.add(g_br1.过量("右", "出", "蓝铁矿") == 20)
    g_br1.m.add(g_br1.过量("上", "进", "蓝铁块") == 20)
    g_br1.m.add(g_br1.过量("下", "出", "蓝铁块") == 20)
    g_br1.m.add(g_br1.过量("右", "进") == 0)
    g_br1.m.add(g_br1.过量("下", "进") == 0)
    g_br1.m.add(g_br1.运格 <= 4)
    assert g_br1.解(秒=15, 核=4) == "无解"

    g_br1_ok = 小格(3, 3, 墙="", 型={"精炼炉:蓝铁块": 1}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    g_br1_ok.m.add(g_br1_ok.台() == 0)
    g_br1_ok.m.add(g_br1_ok.过量("左", "进", "蓝铁矿") == 20)
    g_br1_ok.m.add(g_br1_ok.过量("右", "出", "蓝铁矿") == 20)
    g_br1_ok.m.add(g_br1_ok.过量("上", "进", "蓝铁块") == 20)
    g_br1_ok.m.add(g_br1_ok.过量("下", "出", "蓝铁块") == 20)
    g_br1_ok.m.add(g_br1_ok.过量("右", "进") == 0)
    g_br1_ok.m.add(g_br1_ok.过量("下", "进") == 0)
    g_br1_ok.m.add(g_br1_ok.运格 == 5)
    r_br1 = g_br1_ok.解(秒=15, 核=4)
    assert isinstance(r_br1, dict) and not 自核(r_br1)
    m_br1 = 式(块(r_br1))
    assert min(m_br1.values()) >= -1e-9
    print(f"  [PASS] 极端边界 1a (单向双轴十字桥 3x3 蓝铁矿横穿+蓝铁块竖穿): T<=4 违反C18 -> 无解; T=5 取等 -> 自核0错, 余量={m_br1['C18_二维对角流势_稀货混带']:g}")

    # 边界 1b：四面开放双向贯通双轴十字桥（3x3，左<->右 双向各 20 份蓝铁矿/源矿 + 上<->下 双向各 20 份蓝铁块/源石粉末 = 中心桥 80 份满载！）
    specs_4g = {"精炼炉:蓝铁块": 1, "粉碎机:源石粉末": 1}
    g_br2 = 小格(3, 3, 墙="", 型=specs_4g, 供="不管", 专带=False, 满载=False, 禁桥=False)
    g_br2.m.add(g_br2.台() == 0)
    g_br2.m.add(g_br2.过量("左", "进", "蓝铁矿") == 20)
    g_br2.m.add(g_br2.过量("右", "出", "蓝铁矿") == 20)
    g_br2.m.add(g_br2.过量("右", "进", "源矿") == 20)
    g_br2.m.add(g_br2.过量("左", "出", "源矿") == 20)
    g_br2.m.add(g_br2.过量("上", "进", "蓝铁块") == 20)
    g_br2.m.add(g_br2.过量("下", "出", "蓝铁块") == 20)
    g_br2.m.add(g_br2.过量("下", "进", "源石粉末") == 20)
    g_br2.m.add(g_br2.过量("上", "出", "源石粉末") == 20)
    g_br2.m.add(g_br2.运格 <= 4)
    assert g_br2.解(秒=15, 核=4) == "无解"

    g_br2_ok = 小格(3, 3, 墙="", 型=specs_4g, 供="不管", 专带=False, 满载=False, 禁桥=False)
    g_br2_ok.m.add(g_br2_ok.台() == 0)
    g_br2_ok.m.add(g_br2_ok.过量("左", "进", "蓝铁矿") == 20)
    g_br2_ok.m.add(g_br2_ok.过量("右", "出", "蓝铁矿") == 20)
    g_br2_ok.m.add(g_br2_ok.过量("右", "进", "源矿") == 20)
    g_br2_ok.m.add(g_br2_ok.过量("左", "出", "源矿") == 20)
    g_br2_ok.m.add(g_br2_ok.过量("上", "进", "蓝铁块") == 20)
    g_br2_ok.m.add(g_br2_ok.过量("下", "出", "蓝铁块") == 20)
    g_br2_ok.m.add(g_br2_ok.过量("下", "进", "源石粉末") == 20)
    g_br2_ok.m.add(g_br2_ok.过量("上", "出", "源石粉末") == 20)
    g_br2_ok.m.add(g_br2_ok.运格 == 5)
    r_br2 = g_br2_ok.解(秒=15, 核=4)
    assert isinstance(r_br2, dict) and not 自核(r_br2)
    m_br2 = 式(块(r_br2))
    assert min(m_br2.values()) >= -1e-9
    print(f"  [PASS] 极端边界 1b (四面开放双向贯通十字桥 3x3 四向四货80份满载, L_X=L_Y=1): T<=4 -> 无解; T=5 取等 -> 自核0错, 余量={m_br2['C18_二维对角流势_稀货混带']:g}")

    # 边界 2a：三面封墙二维口袋与错位拐角异面绕回（6x4 墙="上下右" 面积剩 6 格但二维流势无解；7x4 错行绕回精确有解！）
    g_c2_dead = 小格(6, 4, 墙="上下右", 型={"精炼炉:蓝铁块": 1, "粉碎机:蓝铁粉末": 1}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    g_c2_dead.m.add(g_c2_dead.台() == 2)
    assert g_c2_dead.解(秒=20, 核=4) == "无解"

    g_c2_min = 小格(7, 4, 墙="上下右", 型={"精炼炉:蓝铁块": 1, "粉碎机:蓝铁粉末": 1}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    g_c2_min.m.add(g_c2_min.台() == 2)
    g_c2_min.m.minimize(g_c2_min.运格)
    r_c2 = g_c2_min.解(秒=25, 核=4, 省=False)
    assert isinstance(r_c2, dict) and not 自核(r_c2)
    m_c2 = 式(块(r_c2))
    assert min(m_c2.values()) >= -1e-9
    print(f"  [PASS] 极端边界 2a (6x4 三面封墙剩6格仍二维无解 -> 无解; 7x4 错行拐角绕回最小运格 T={len(r_c2['运'])} -> 自核0错, C18最小余量={min(m_c2.values()):g})")

    # 边界 2b：双稀货混带背包封顶精确压测（封装机电池 4 份 + 灌装机胶囊 4 份在 5x13 强制经唯一 1 条混带汇流出左界 + 双料 4x6 混带直顶进料）
    g_mix = 小格(
        5, 13, 墙="上下右",
        型={"封装机:高容谷地电池": 1, "灌装机:精选荞愈胶囊": 1},
        供="不管", 专带=False, 满载=False, 禁桥=False,
    )
    g_mix.m.add(g_mix.台(型="封装机") == 1)
    g_mix.m.add(g_mix.台(型="灌装机") == 1)
    out_left_cells = []
    for y_row in range(13):
        b_use = g_mix.m.new_bool_var("")
        f_list = [g_mix.f[(0, y_row), "左", it] for it in g_mix.goods]
        g_mix.m.add(sum(f_list) <= 20 * len(f_list) * b_use)
        g_mix.m.add(sum(f_list) >= b_use)
        out_left_cells.append(b_use)
    g_mix.m.add(sum(out_left_cells) == 1)
    r_mix = g_mix.解(秒=25, 核=4)
    assert isinstance(r_mix, dict) and not 自核(r_mix)
    m_mix = 式(块(r_mix))
    assert min(m_mix.values()) >= -1e-9
    print(f"  [PASS] 极端边界 2b (5x13 双稀货电池4+胶囊4强制汇流唯一混带 & 双料4x6混带进料): 自核0错, C18背包封顶最小余量={min(m_mix.values()):g} >= 0")

    # 边界 3：直顶开放窗边零运格抵消（3x3 全满机身 T=0）
    g_dir = 小格(3, 3, 墙="上下", 型={"精炼炉:蓝铁块": 1}, 供="不管", 专带=False, 满载=True, 禁桥=False)
    g_dir.m.add(g_dir.台() == 1)
    r_dir = g_dir.解(秒=10, 核=4)
    assert isinstance(r_dir, dict) and not 自核(r_dir) and len(r_dir["运"]) == 0
    m_dir = 式(块(r_dir))
    assert all(abs(v) < 1e-9 for v in m_dir.values()), m_dir
    print(f"  [PASS] 极端边界 3 (3x3 机器双面直顶开放窗边 T=0 零运输格): 四组 C18 势场余量全精确为 0")

    # 边界 4：物品准入口 + 静态障碍/窄口必经前格（4x3 上下封墙，(0,0)与(0,2)为静态空地障碍，仅留 (0,1) 放 1 格物品准入口！）
    fix_gate = [(0, 0, 1, 1), (0, 2, 1, 1)]
    g_gate_base = 小格(4, 3, 墙="上下", 型={"精炼炉:蓝铁块": 1}, 供="不管", 专带=True, 满载=True, 固定=fix_gate, 禁桥=True)
    g_gate_base.m.add(g_gate_base.台() == 1)
    g_gate_base.m.add(g_gate_base.运格 == 1)
    r_gate = g_gate_base.解(秒=10, 核=4)
    assert isinstance(r_gate, dict) and not 自核(r_gate) and len(r_gate["运"]) == 1
    only_c = next(iter(r_gate["运"]))
    tid, _tkind, tports = r_gate["运"][only_c]
    r_gate_mod = dict(r_gate, 空地=fix_gate, 运={only_c: (tid, "物品准入口", tports)})
    m_gate = 式(块(r_gate_mod))
    assert min(m_gate.values()) >= -1e-9 and abs(m_gate["C18_二维对角流势_稀货混带"]) < 1e-9
    print(f"  [PASS] 极端边界 4 (物品准入口穿过静态障碍单格走廊 + 另一端直顶窗边 T=1): 二维流势精确取等余量={m_gate['C18_二维对角流势_稀货混带']:g}")

    # 边界 5：稀货消环单格净供给封顶抗内部纯带死圈压测（M_电池=4，诱导满速 20 内部环流仍 0 违反！）
    g_loop = 小格(6, 5, 墙="左右", 型={"封装机:高容谷地电池": 1}, 供="不管", 专带=False, 满载=False, 禁桥=False)
    g_loop.m.add(g_loop.台() == 1)
    for b, _n, _k, x, y, w, h, _o in g_loop.place:
        if y + h == 5:
            g_loop.m.add(b == 0)
    g_loop.m.maximize(sum(g_loop.f.values()))
    r_loop = g_loop.解(秒=15, 核=4, 省=False)
    assert isinstance(r_loop, dict) and not 自核(r_loop)
    m_loop = 式(块(r_loop))
    assert min(m_loop.values()) >= -1e-9, f"稀货消环封顶被内部环流击穿: {m_loop}"
    max_edge_bat = max((v for (_x, _y, _s, it, v, *_) in r_loop["流"] if it == "高容谷地电池"), default=0)
    print(
        f"  [PASS] 极端边界 5 (稀货 M_电池=4 抗内部满速环流压测, 实图单边电池流达 {max_edge_bat}/20): "
        f"自核0错, C18 四组余量全部 >= 0 ({ {k_: round(v_, 4) for k_, v_ in m_loop.items()} })"
    )


if __name__ == "__main__":
    run_xiaoge_checks()
