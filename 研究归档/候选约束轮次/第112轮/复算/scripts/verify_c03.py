#!/usr/bin/env python3
"""C03 自测与边界紧性验证脚本（只读对标正式规则六阶段步进、蓝图先后与离线重建）。

验证两部分：
1. 正向双模拟测试（满足 C03 边界条件的 8 类典型冗余运输子结构/死支删除）：
   涵盖孤立运输环/格、保留分流器单活支死岔、保留分流器同终点死环、保留桥接器空置轴死支、
   保留汇流器接死分流器支、保留单入机器接误料死支（第1/3轮原型）、保留机器/储存箱接死汇流器出支、
   保留储存箱多出口接死带出支；在随机蓝图先后、随机中途离线全排列重建、仓库满仓停收与取货恢复下，
   验证删前 L 在 V' 上的状态投影与删后 L' 逐步（100% 步、含仓库交付数）完全一致。
2. 边界紧性反例验证（逐一违反 C03 的 6 项局部边界条件）：
   构造具体可执行极小布局，证实去掉任一边界例外均会导致蓝图拒放、违反走得通或改变实际货流/产率。
"""
from __future__ import annotations
import copy
import random
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

TICK = 8  # 1 tick = 8 步


@dataclass
class Unit:
    uid: str
    kind: str  # 'belt', 'gate', 'splitter', 'merger', 'bridge_slot', 'machine', 'box', 'core', 'outlet'
    is_belt_bp: bool = False  # 普通传送带在蓝图中后建
    # 机器单配方简化模拟：(in_needs: Dict[str,int], out_item: str, out_cnt: int, dur_steps: int)
    recipe: Optional[Tuple[Dict[str, int], str, int, int]] = None
    gate_allow: Optional[str] = None
    gate_cum_limit: Optional[int] = None
    gate_rate_limit: Optional[int] = None
    outlet_item: Optional[str] = None
    box_wireless: bool = False
    powered: bool = True
    switch_on: bool = True

    def is_transport(self) -> bool:
        return self.kind in ("belt", "gate", "splitter", "merger", "bridge_slot")


@dataclass
class Channel:
    cid: str
    src: str
    dst: str


class MiniSim:
    """严格按《游戏规则.txt》与 Endfield/判定.lean 六阶段顺序实现的局部验证模拟器。"""

    def __init__(self, units: Dict[str, Unit], channels_by_pair: List[Channel]):
        self.units = units
        self.all_channels = list(channels_by_pair)
        # 历史与当前接通表：(Channel, connect_time)
        self.built_order: List[str] = []
        self.active_channels: List[Tuple[Channel, int]] = []
        self.clock = 0

        # 运行态字段
        self.trans_item: Dict[str, Optional[str]] = {u: None for u, obj in units.items() if obj.is_transport()}
        self.trans_wait: Dict[str, int] = {u: 0 for u, obj in units.items() if obj.is_transport()}
        self.trans_from: Dict[str, Optional[str]] = {u: None for u, obj in units.items() if obj.is_transport()}

        # 机器: inv (最多2格), out_slot (item, cnt), cache (dict), making (rem_steps)
        self.mach_inv: Dict[str, Dict[str, int]] = {u: {} for u, obj in units.items() if obj.kind == "machine"}
        self.mach_out: Dict[str, Tuple[Optional[str], int]] = {
            u: (None, 0) for u, obj in units.items() if obj.kind == "machine"
        }
        self.mach_cache_ready: Dict[str, Optional[Tuple[str, int]]] = {
            u: None for u, obj in units.items() if obj.kind == "machine"
        }
        self.mach_making: Dict[str, Optional[int]] = {u: None for u, obj in units.items() if obj.kind == "machine"}

        # 箱子: 6 格 [(item, cnt) or None], cooldown
        self.box_slots: Dict[str, List[Optional[Tuple[str, int]]]] = {
            u: [None] * 6 for u, obj in units.items() if obj.kind == "box"
        }
        self.box_cd: Dict[str, int] = {u: 5 * TICK - 2 for u, obj in units.items() if obj.kind == "box"}

        # 准入口计数与名额
        self.gate_cum: Dict[str, int] = {u: 0 for u, obj in units.items() if obj.kind == "gate"}
        self.gate_quotas: Dict[str, List[int]] = {u: [] for u, obj in units.items() if obj.kind == "gate"}
        self.gate_beat: Dict[str, int] = {u: 0 for u, obj in units.items() if obj.kind == "gate"}

        # 轮询记忆
        self.splitter_last: Dict[str, Optional[str]] = {u: None for u, obj in units.items() if obj.kind == "splitter"}
        self.in_last_idx: Dict[str, int] = {u: 0 for u in units}
        self.out_moved: Dict[str, List[str]] = {u: [] for u, obj in units.items() if not obj.is_transport()}

        # 仓库
        self.warehouse: Dict[str, int] = {}
        self.tx_rank_param: Dict[str, int] = {u: 99 for u, obj in units.items() if obj.kind == "box"}

    def build_in_order(self, order: List[str], reset_state: bool = False):
        """按给定单位建成序列生成建成先后与通道接通时刻（模拟初建或离线重建）。
        同一单位同时接通多条通道时：先存货端口后取货端口，按 all_channels 预设端口序排；
        连续普通传送带新接一格时重接该连续带两端已有外部通道（对标场地与建造.lean 重接通道）。
        """
        assert set(order) == set(self.units.keys())
        self.built_order = []
        self.active_channels = []
        self.clock = 0
        built_set = set()

        for uid in order:
            self.clock += 1
            self.built_order.append(uid)
            built_set.add(uid)
            # 先存货端口 (dst == uid)，后取货端口 (src == uid)
            in_chs = [c for c in self.all_channels if c.dst == uid and c.src in built_set]
            out_chs = [c for c in self.all_channels if c.src == uid and c.dst in built_set]
            for c in in_chs + out_chs:
                self.clock += 1
                self.active_channels.append((c, self.clock))
                if reset_state and self.units[c.src].kind == "splitter":
                    self.splitter_last[c.src] = None

            # 若 uid 是普通传送带，沿已建相邻普通传送带找上下游带端外部通道重接
            if self.units[uid].kind == "belt":
                for downstream in (False, True):
                    cur = uid
                    moved_belt = False
                    seen = {uid}
                    while True:
                        nxt_c = [
                            c
                            for c, _ in self.active_channels
                            if (c.src == cur if downstream else c.dst == cur)
                            and self.units[c.dst if downstream else c.src].kind == "belt"
                        ]
                        if not nxt_c:
                            break
                        nxt = nxt_c[0].dst if downstream else nxt_c[0].src
                        if nxt in seen:
                            moved_belt = False
                            break
                        seen.add(nxt)
                        cur = nxt
                        moved_belt = True
                    if moved_belt:
                        ext = [
                            (i, c, t)
                            for i, (c, t) in enumerate(self.active_channels)
                            if (c.src == cur if downstream else c.dst == cur)
                            and (c.dst if downstream else c.src) != uid
                            and self.units[c.dst if downstream else c.src].kind != "belt"
                        ]
                        if ext:
                            idx, c_ext, _ = ext[0]
                            self.clock += 1
                            self.active_channels.pop(idx)
                            self.active_channels.append((c_ext, self.clock))
                            if reset_state:
                                if self.units[c_ext.src].kind == "splitter":
                                    self.splitter_last[c_ext.src] = None
                                if not self.units[c_ext.src].is_transport() and self.units[c_ext.dst].kind != "merger":
                                    self.out_moved[c_ext.src] = []

    # ---- 拓扑派生计算（元件、运输带、终点、终点的时刻、次序、组、组的时刻、级别） ----
    def compute_elements(self) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
        """返回 unit_to_elem, elem_chain (连续传送带按首->尾排列；纯带环不构成元件)。"""
        u2e: Dict[str, str] = {}
        e_units: Dict[str, List[str]] = {}
        belts = [u for u, obj in self.units.items() if obj.kind == "belt"]
        belt_in: Dict[str, Optional[str]] = {b: None for b in belts}
        belt_out: Dict[str, Optional[str]] = {b: None for b in belts}
        for c, _ in self.active_channels:
            if self.units[c.src].kind == "belt" and self.units[c.dst].kind == "belt":
                belt_out[c.src] = c.dst
                belt_in[c.dst] = c.src
        for b in belts:
            if belt_in[b] is None:
                chain = [b]
                cur = b
                while belt_out[cur] is not None:
                    cur = belt_out[cur]
                    chain.append(cur)
                eid = "E_belt_" + chain[-1]  # 用尾格标识该连续传送带元件
                e_units[eid] = chain
                for x in chain:
                    u2e[x] = eid
        for u, obj in self.units.items():
            if obj.is_transport() and obj.kind != "belt":
                eid = "E_" + u
                u2e[u] = eid
                e_units[eid] = [u]
        return u2e, e_units

    def is_walkable(self) -> bool:
        """核验 布局.走得通：每个连着通道的运输单位都在某元件内且顺取货通道可达末端元件。"""
        u2e, e_units = self.compute_elements()
        elem_out: Dict[str, List[str]] = {e: [] for e in e_units}
        terminal_elems = set()
        for c, _ in self.active_channels:
            if self.units[c.src].is_transport() and c.src in u2e:
                es = u2e[c.src]
                if not self.units[c.dst].is_transport():
                    terminal_elems.add(es)
                elif c.dst in u2e and u2e[c.dst] != es:
                    elem_out[es].append(u2e[c.dst])

        for u, obj in self.units.items():
            if not obj.is_transport():
                continue
            has_ch = any(c.src == u or c.dst == u for c, _ in self.active_channels)
            if not has_ch:
                continue
            if u not in u2e:
                return False  # 纯传送带环
            # BFS 找末端元件
            start = u2e[u]
            q = [start]
            vis = {start}
            ok = False
            while q:
                cur = q.pop()
                if cur in terminal_elems:
                    ok = True
                    break
                for nxt in elem_out[cur]:
                    if nxt not in vis:
                        vis.add(nxt)
                        q.append(nxt)
            if not ok:
                return False
        return True

    def compute_orders_and_groups(self):
        u2e, e_units = self.compute_elements()
        # 末端元件：有通往非运输单位的取货通道的元件
        elem_to_nt: Dict[str, List[Tuple[Channel, int]]] = {e: [] for e in e_units}
        elem_to_elem: Dict[str, List[Tuple[Channel, int, str]]] = {e: [] for e in e_units}
        for c, t in self.active_channels:
            if c.src in u2e:
                es = u2e[c.src]
                if not self.units[c.dst].is_transport():
                    elem_to_nt[es].append((c, t))
                elif c.dst in u2e and u2e[c.dst] != es:
                    elem_to_elem[es].append((c, t, u2e[c.dst]))

        terminal_elems = {e for e, lst in elem_to_nt.items() if lst}

        # 终点的时刻：本模拟无中途拆除，故首次成为终点的时刻即对应最早接通时刻
        endpoint_time: Dict[str, int] = {}
        # 非运输单位终点：某个末端元件（且非分流器？注意规则：末端元件是分流器的运输带以该分流器为终点；
        # 非分流器末端元件以末尾连接的非运输单位为终点。非运输单位从“不是终点”变成“是终点”、末端元件与它接通的那一刻！）
        # 注意核对规则第36-39行：分流器末端元件本身是终点；非分流器末端元件连接的非运输单位才是终点！
        for e in terminal_elems:
            u_tail = e_units[e][-1]
            if self.units[u_tail].kind == "splitter":
                endpoint_time["EP_sp_" + e] = min(t for _, t in elem_to_nt[e])
            else:
                # 非分流器末端元件只有唯一取货通道
                c0, t0 = elem_to_nt[e][0]
                ep = "EP_nt_" + c0.dst
                if ep not in endpoint_time or t0 < endpoint_time[ep]:
                    endpoint_time[ep] = t0

        # 求每个元件可达的所有简单运输带 (endpoint_id, order_len)
        # 运输带：前面各元件均无通往非运输单位的通道（即均不在 terminal_elems 中！），末端元件在 terminal_elems 中
        elem_order: Dict[str, int] = {}
        for e in e_units:
            if e in terminal_elems:
                u_tail = e_units[e][-1]
                elem_order[e] = 1
            else:
                # BFS/DFS 沿非末端元件找所有简单路径到 terminal_elems
                best: Optional[Tuple[int, int]] = None  # (ep_time, dist)
                stack: List[Tuple[str, int, set]] = [(e, 1, {e})]
                while stack:
                    cur, d, vis = stack.pop()
                    for _, _, nxt in elem_to_elem[cur]:
                        if nxt in vis:
                            continue
                        if nxt in terminal_elems:
                            u_tail = e_units[nxt][-1]
                            if self.units[u_tail].kind == "splitter":
                                ep = "EP_sp_" + nxt
                            else:
                                ep = "EP_nt_" + elem_to_nt[nxt][0][0].dst
                            cand = (endpoint_time[ep], d + 1)
                            if best is None or cand < best:
                                best = cand
                        else:
                            stack.append((nxt, d + 1, vis | {nxt}))
                if best is not None:
                    elem_order[e] = best[1]

        # 元件的组（按接通先后保存通道）：
        # - 分流器 u: ('sp', u)
        # - 其余元件外部取货通道通往同一元件或同一非运输单位 dst_key: ('into', dst_unit_head)
        # 注意：通往某个连续传送带元件首格 b_head 的通道，目标元件是 u2e[b_head]，用目标单位 c.dst 区分（连续带只有唯一首格存货口；汇流器/非运输单位即 c.dst）
        elem_groups: Dict[Tuple[str, str], List[Tuple[Channel, int]]] = {}
        for c, t in self.active_channels:
            if c.src in u2e:
                es = u2e[c.src]
                if c.dst in u2e and u2e[c.dst] == es:
                    continue  # 连续带内部通道
                if self.units[c.src].kind == "splitter":
                    key = ("sp", c.src)
                else:
                    key = ("into", c.dst if not self.units[c.dst].is_transport() else u2e[c.dst])
                elem_groups.setdefault(key, []).append((c, t))

        ranked_elem_groups = []
        for key, lst in elem_groups.items():
            lst_sorted = sorted(lst, key=lambda x: x[1])
            es0 = u2e[lst_sorted[0][0].src]
            if es0 not in elem_order:
                continue
            ord_val = elem_order[es0]
            grp_time = lst_sorted[0][1]  # 无拆除时最早接通时刻即最近一次从无到有的时刻
            ranked_elem_groups.append(((ord_val, grp_time), key, [c for c, _ in lst_sorted]))
        ranked_elem_groups.sort(key=lambda x: x[0])

        # 非运输单位的组：按非运输单位建成先后；每个单位内部：通往非汇流器为一组 ('nt_out', u)，通往汇流器每条各一组 ('nt_m', cid)
        nt_schedule = []
        for u in self.built_order:
            if self.units[u].is_transport():
                continue
            out_non_m: List[Tuple[Channel, int]] = []
            out_m: List[Tuple[Channel, int]] = []
            for c, t in self.active_channels:
                if c.src == u:
                    if self.units[c.dst].kind == "merger":
                        out_m.append((c, t))
                    else:
                        out_non_m.append((c, t))
            groups_u = []
            if out_non_m:
                lst_s = sorted(out_non_m, key=lambda x: x[1])
                if all(u2e.get(c.dst) in elem_order for c, _ in lst_s):
                    max_ord = max(elem_order[u2e[c.dst]] for c, _ in lst_s)
                    g_time = lst_s[0][1]
                    groups_u.append(((max_ord, g_time), ("nt_out", u), [c for c, _ in lst_s]))
            for c, t in out_m:
                if u2e.get(c.dst) in elem_order:
                    groups_u.append(((elem_order[u2e[c.dst]], t), ("nt_m", c.cid), [c]))
            groups_u.sort(key=lambda x: x[0])
            nt_schedule.append((u, groups_u))

        # 汇流器输入表（非分流器来源，按接通先后）
        merger_inputs: Dict[str, List[Channel]] = {}
        for u, obj in self.units.items():
            if obj.kind == "merger":
                ins = [
                    (c, t)
                    for c, t in self.active_channels
                    if c.dst == u and self.units[c.src].kind != "splitter"
                ]
                ins.sort(key=lambda x: x[1])
                merger_inputs[u] = [c for c, _ in ins]

        # 带内通道
        belt_internal = [
            c
            for c, _ in sorted(self.active_channels, key=lambda x: x[1])
            if self.units[c.src].kind == "belt" and self.units[c.dst].kind == "belt"
        ]
        return u2e, belt_internal, ranked_elem_groups, merger_inputs, nt_schedule, elem_order

    # ---- 货位与移动辅助 ----
    def movable_item(self, c: Channel) -> Optional[Tuple[str, str]]:
        u = c.src
        obj = self.units[u]
        if obj.is_transport():
            itm = self.trans_item[u]
            if itm is not None and self.trans_wait[u] >= TICK:
                return (itm, u)
            return None
        if obj.kind == "box":
            for i, sl in enumerate(self.box_slots[u]):
                if sl is not None and sl[1] > 0:
                    return (sl[0], f"box:{u}:{i}")
            return None
        if obj.kind == "machine":
            itm, cnt = self.mach_out[u]
            if itm is not None and cnt > 0:
                return (itm, f"mach_out:{u}")
            return None
        if obj.kind in ("core", "outlet"):
            itm = obj.outlet_item
            if itm is not None and self.warehouse.get(itm, 0) > 0:
                return (itm, "warehouse")
            return None
        return None

    def can_accept(self, c: Channel, item: str) -> Optional[str]:
        v = c.dst
        obj = self.units[v]
        if obj.kind in ("belt", "splitter", "merger", "bridge_slot"):
            return v if self.trans_item[v] is None else None
        if obj.kind == "gate":
            if self.trans_item[v] is not None:
                return None
            if obj.gate_allow is not None and obj.gate_allow != item:
                return None
            if obj.gate_cum_limit is not None and self.gate_cum[v] >= obj.gate_cum_limit:
                return None
            if obj.gate_rate_limit is not None and len(self.gate_quotas[v]) >= obj.gate_rate_limit:
                return None
            return v
        if obj.kind == "box":
            for i, sl in enumerate(self.box_slots[v]):
                if sl is None or (sl[0] == item and sl[1] < 50):
                    return f"box:{v}:{i}"
            return None
        if obj.kind == "machine":
            inv = self.mach_inv[v]
            if item in inv:
                return f"mach_in:{v}" if inv[item] < 50 else None
            max_slots = 2 if (obj.recipe and len(obj.recipe[0]) == 2) else 1
            return f"mach_in:{v}" if len(inv) < max_slots else None
        if obj.kind == "core":
            return "warehouse" if self.warehouse.get(item, 0) < 80000 else None
        return None

    def do_move(self, c: Channel, item: str, src_loc: str, dst_loc: str, merger_inputs: Dict[str, List[Channel]], into_map: Dict[str, List[Channel]]):
        u, v = c.src, c.dst
        # 扣起点
        if self.units[u].is_transport():
            self.trans_item[u] = None
            self.trans_wait[u] = 0
            self.trans_from[u] = None
        elif src_loc.startswith("box:"):
            _, bu, idx_s = src_loc.split(":")
            idx = int(idx_s)
            it, cnt = self.box_slots[bu][idx]
            self.box_slots[bu][idx] = (it, cnt - 1) if cnt > 1 else None
        elif src_loc.startswith("mach_out:"):
            it, cnt = self.mach_out[u]
            self.mach_out[u] = (it, cnt - 1) if cnt > 1 else (None, 0)
        elif src_loc == "warehouse":
            self.warehouse[item] -= 1

        # 入终点
        if self.units[v].is_transport():
            self.trans_item[v] = item
            self.trans_wait[v] = 0
            self.trans_from[v] = src_loc if src_loc != "warehouse" else None
            if self.units[v].kind == "gate":
                if self.units[v].gate_cum_limit is not None:
                    self.gate_cum[v] += 1
                if self.units[v].gate_rate_limit is not None:
                    beat = self.gate_beat[v]
                    self.gate_quotas[v].append(37 + (6 - beat % 4) % 4)
        elif dst_loc.startswith("box:"):
            _, bv, idx_s = dst_loc.split(":")
            idx = int(idx_s)
            sl = self.box_slots[bv][idx]
            self.box_slots[bv][idx] = (item, 1) if sl is None else (item, sl[1] + 1)
        elif dst_loc.startswith("mach_in:"):
            inv = self.mach_inv[v]
            inv[item] = inv.get(item, 0) + 1
            if inv[item] == 0:
                del inv[item]
        elif dst_loc == "warehouse":
            self.warehouse[item] = self.warehouse.get(item, 0) + 1

        # 更新轮询记忆
        if self.units[u].kind == "splitter":
            self.splitter_last[u] = c.cid
        if v in merger_inputs and self.units[u].kind != "splitter":
            self.in_last_idx[v] = merger_inputs[v].index(c)
        elif v in into_map and self.units[u].is_transport() and self.units[u].kind != "splitter":
            self.in_last_idx[v] = into_map[v].index(c)
        if not self.units[u].is_transport() and self.units[v].kind != "merger":
            mv = [cid for cid in self.out_moved[u] if cid != c.cid] + [c.cid]
            self.out_moved[u] = mv

    def tidy_belts(self, belt_internal: List[Channel], merger_inputs, into_map):
        while True:
            moved = False
            for c in belt_internal:
                m = self.movable_item(c)
                if m is not None:
                    itm, src_loc = m
                    dst_loc = self.can_accept(c, itm)
                    if dst_loc is not None and self.trans_from.get(c.src) != dst_loc:
                        self.do_move(c, itm, src_loc, dst_loc, merger_inputs, into_map)
                        moved = True
            if not moved:
                break

    @staticmethod
    def elem_poll_order(chs: List[Channel], last_cid: Optional[str]) -> List[Channel]:
        n = len(chs)
        if n == 0:
            return []
        idx = next((i for i, c in enumerate(chs) if c.cid == last_cid), None)
        rot = ((idx + 1) if idx is not None else 1) % n
        return chs[rot:] + chs[:rot]

    @staticmethod
    def nt_poll_order(is_mach: bool, chs: List[Channel], moved_cids: List[str]) -> List[Channel]:
        present_moved = [next(c for c in chs if c.cid == cid) for cid in moved_cids if any(c.cid == cid for c in chs)]
        moved_set = {c.cid for c in present_moved}
        unmoved = [c for c in chs if c.cid not in moved_set]
        if is_mach and unmoved and unmoved[0].cid == chs[0].cid:
            unmoved = unmoved[1:] + [unmoved[0]]
        return unmoved + present_moved

    def merger_select(self, m_uid: str, m_chs: List[Channel]) -> Optional[str]:
        if not m_chs:
            return None
        last_c = m_chs[self.in_last_idx[m_uid] % len(m_chs)]
        for c in self.elem_poll_order(m_chs, last_c.cid):
            if self.movable_item(c) is not None:
                return c.cid
        return None

    def step(self):
        u2e, belt_internal, ranked_elem_groups, merger_inputs, nt_schedule, _ = self.compute_orders_and_groups()
        into_map: Dict[str, List[Channel]] = {}
        for _, key, chs in ranked_elem_groups:
            if key[0] == "into":
                # 用每个通道实际 dst 单位记录（若进同一连续带首格则 dst 相同）
                into_map[chs[0].dst] = chs

        # 0. 步初整理
        self.tidy_belts(belt_internal, merger_inputs, into_map)

        # 1. 第一次汇流器输入判定
        sel1 = {m: self.merger_select(m, chs) for m, chs in merger_inputs.items()}

        # 2. 元件各组按级别移动判定
        for _, key, chs in ranked_elem_groups:
            if key[0] == "sp":
                last_cid = self.splitter_last[key[1]]
            else:
                dst_u = chs[0].dst
                tbl = merger_inputs[dst_u] if dst_u in merger_inputs else chs
                last_cid = tbl[self.in_last_idx[dst_u] % len(tbl)].cid if tbl else None
            order = self.elem_poll_order(chs, last_cid)
            for c in order:
                if self.units[c.dst].kind == "merger" and self.units[c.src].kind != "splitter":
                    if sel1.get(c.dst) != c.cid:
                        continue
                m = self.movable_item(c)
                if m is not None:
                    itm, src_loc = m
                    dst_loc = self.can_accept(c, itm)
                    if dst_loc is not None and (not self.units[c.src].is_transport() or self.trans_from[c.src] != dst_loc):
                        self.do_move(c, itm, src_loc, dst_loc, merger_inputs, into_map)
                        self.tidy_belts(belt_internal, merger_inputs, into_map)

        # 3. 第二次汇流器输入判定
        sel2 = {m: self.merger_select(m, chs) for m, chs in merger_inputs.items()}

        # 4. 非运输单位按建成先后移动判定（含协议储存箱传输）
        for u, groups_u in nt_schedule:
            obj = self.units[u]
            is_mach = obj.kind == "machine"
            k_tx = self.tx_rank_param.get(u, 99) if obj.kind == "box" else -1

            def run_tx():
                if obj.kind == "box" and obj.box_wireless and obj.powered and obj.switch_on and self.box_cd[u] == 0:
                    for i in range(6):
                        sl = self.box_slots[u][i]
                        if sl is not None:
                            it, cnt = sl
                            can_send = min(cnt, 80000 - self.warehouse.get(it, 0))
                            self.warehouse[it] = self.warehouse.get(it, 0) + can_send
                            rem = cnt - can_send
                            self.box_slots[u][i] = (it, rem) if rem > 0 else None
                    self.box_cd[u] = 5 * TICK

            for idx_g, (_, gkey, chs) in enumerate(groups_u):
                if idx_g == k_tx:
                    run_tx()
                order = self.nt_poll_order(is_mach, chs, self.out_moved[u]) if gkey[0] == "nt_out" else chs
                for c in order:
                    if self.units[c.dst].kind == "merger" and sel2.get(c.dst) != c.cid:
                        continue
                    m = self.movable_item(c)
                    if m is not None:
                        itm, src_loc = m
                        dst_loc = self.can_accept(c, itm)
                        if dst_loc is not None:
                            self.do_move(c, itm, src_loc, dst_loc, merger_inputs, into_map)
                            self.tidy_belts(belt_internal, merger_inputs, into_map)
            if obj.kind == "box" and k_tx >= len(groups_u):
                run_tx()

        # 5. 结束制造判定
        for u, obj in self.units.items():
            if obj.kind != "machine":
                continue
            if self.mach_making[u] == 0 and obj.powered and obj.switch_on:
                _, out_it, out_cnt, _ = obj.recipe
                self.mach_cache_ready[u] = (out_it, out_cnt)
                self.mach_making[u] = None
            if self.mach_making[u] is None and self.mach_cache_ready[u] is not None:
                p_it, p_cnt = self.mach_cache_ready[u]
                cur_it, cur_cnt = self.mach_out[u]
                if (cur_cnt == 0 and p_cnt <= 50) or (cur_it == p_it and cur_cnt + p_cnt <= 50):
                    self.mach_out[u] = (p_it, cur_cnt + p_cnt)
                    self.mach_cache_ready[u] = None

        # 6. 开始制造判定
        for u, obj in self.units.items():
            if obj.kind != "machine" or obj.recipe is None:
                continue
            if obj.powered and obj.switch_on and self.mach_making[u] is None and self.mach_cache_ready[u] is None:
                needs, _, _, dur = obj.recipe
                inv = self.mach_inv[u]
                if all(inv.get(k, 0) >= n for k, n in needs.items()):
                    for k, n in needs.items():
                        inv[k] -= n
                        if inv[k] == 0:
                            del inv[k]
                    self.mach_making[u] = dur

        # 7. 步末计时
        for u, obj in self.units.items():
            if obj.is_transport():
                if self.trans_item[u] is not None:
                    self.trans_wait[u] += 1
                else:
                    self.trans_wait[u] = 0
                if obj.kind == "gate":
                    self.gate_quotas[u] = [q - 1 for q in self.gate_quotas[u] if q - 1 != 0]
                    self.gate_beat[u] += 1
            elif obj.kind == "machine":
                if self.mach_making[u] is not None and obj.powered and obj.switch_on:
                    self.mach_making[u] -= 1
            elif obj.kind == "box":
                if obj.powered and obj.switch_on and obj.box_wireless and self.box_cd[u] > 0:
                    self.box_cd[u] -= 1

    def snapshot(self, keep_uids: set) -> dict:
        return {
            "trans_item": {u: self.trans_item[u] for u in sorted(keep_uids) if u in self.trans_item},
            "trans_wait": {u: self.trans_wait[u] for u in sorted(keep_uids) if u in self.trans_wait},
            "mach_inv": {u: dict(self.mach_inv[u]) for u in sorted(keep_uids) if u in self.mach_inv},
            "mach_out": {u: self.mach_out[u] for u in sorted(keep_uids) if u in self.mach_out},
            "mach_making": {u: self.mach_making[u] for u in sorted(keep_uids) if u in self.mach_making},
            "box_slots": {u: list(self.box_slots[u]) for u in sorted(keep_uids) if u in self.box_slots},
            "warehouse": dict(self.warehouse),
        }


def build_positive_network():
    """构造同时包含 C03 全部 7 类允许边界的综合测试布局 L 与删去 U_del 后的 L'：
    1. 孤立冗余运输格 iso_belt
    2. 保留分流器 sp1（直贴机器 m1，次序1）带死支 -> dead_g1(0/5tick) -> dead_b1 -> m2（第1/3轮误料死支原型；m2 唯一活输入来自无分流器矿带）
    3. 保留分流器 sp2（保留支经 b_sp2 进 mg3 -> m3）带同终点较长死支 -> dead_g2(0/5tick) -> dead_b2a -> dead_sp_end(分流器并入 mg3)
    4. 保留桥接器活跃轴 br_act，空置轴 br_dead 前后死支 dead_g3(0/5tick) -> br_dead -> dead_b3 -> m2
    5. 保留汇流器 mg1（唯一活输入来自无分流器带 b_m2_out）接死分流器支 dead_sp_m -> mg1 及无源死带 dead_src_b -> mg1
    6. 保留制造单位 m1、m2（各仅 1 条非汇流器活出口、0 条汇流器出口）另接首跳为恒拒准入口的死支 -> dead_g_mg / dead_g_m2 -> ... -> dead_sp_c1/c2 -> core
    7. 保留协议储存箱 box1（含无线传输/仓储模式及任意 tx_rank_param，2 条非汇流器活出口、0 条汇流器出口）另接首跳为恒拒准入口的第 3 条死支 box1 -> dead_g_box(0/5tick) -> dead_sp_c3 -> core
    """
    units = {
        "out1": Unit("out1", "outlet", outlet_item="ore_A"),
        "out2": Unit("out2", "outlet", outlet_item="ore_B"),
        "out3": Unit("out3", "outlet", outlet_item="ore_A"),
        "core": Unit("core", "core"),
        # 活跃路径 1: out1 -> b0 -> sp1 -> m1 -> b_m1 -> box1 -> (b_x1, b_x2) -> core
        "b0": Unit("b0", "belt", is_belt_bp=True),
        "sp1": Unit("sp1", "splitter"),
        "m1": Unit("m1", "machine", recipe=({"ore_A": 1}, "prod_A", 1, TICK)),
        "b_m1": Unit("b_m1", "belt", is_belt_bp=True),
        "box1": Unit("box1", "box", box_wireless=False),
        "b_x1": Unit("b_x1", "belt", is_belt_bp=True),
        "b_x2": Unit("b_x2", "belt", is_belt_bp=True),
        # 活跃路径 2: out2 -> br_act -> b_m2_in -> m2 -> b_m2_out -> mg1 -> b_mg_out -> core
        "br_act": Unit("br_act", "bridge_slot"),
        "br_dead": Unit("br_dead", "bridge_slot"),  # 同一座桥的垂直空置物品格（保留单位的空置格）
        "b_m2_in": Unit("b_m2_in", "belt", is_belt_bp=True),
        "m2": Unit("m2", "machine", recipe=({"ore_B": 1}, "prod_B", 1, TICK)),
        "b_m2_out": Unit("b_m2_out", "belt", is_belt_bp=True),
        "mg1": Unit("mg1", "merger"),
        "b_mg_out": Unit("b_mg_out", "belt", is_belt_bp=True),
        # 活跃路径 3: out3 -> sp2 -> b_sp2 -> mg3 -> m3 -> b_m3_out -> core
        # 死旁路（同终点且元件数 >= 保留支）: sp2 -> dead_g2(0/5tick) -> dead_sp_end(分流器并入 mg3) -> mg3 -> m3
        "sp2": Unit("sp2", "splitter"),
        "b_sp2": Unit("b_sp2", "belt", is_belt_bp=True),
        "mg3": Unit("mg3", "merger"),
        "m3": Unit("m3", "machine", recipe=({"ore_A": 1}, "prod_A", 1, TICK)),
        "b_m3_out": Unit("b_m3_out", "belt", is_belt_bp=True),
        # ---- 待删冗余集合 U_del ----
        "iso_belt": Unit("iso_belt", "belt", is_belt_bp=True),
        "dead_g1": Unit("dead_g1", "gate", gate_allow="ore_A", gate_rate_limit=0),
        "dead_b1": Unit("dead_b1", "belt", is_belt_bp=True),
        "dead_g2": Unit("dead_g2", "gate", gate_allow="ore_A", gate_rate_limit=0),
        "dead_b2a": Unit("dead_b2a", "belt", is_belt_bp=True),
        "dead_sp_end": Unit("dead_sp_end", "splitter"),
        "dead_g3": Unit("dead_g3", "gate", gate_allow="ore_A", gate_rate_limit=0),
        "dead_b3": Unit("dead_b3", "belt", is_belt_bp=True),
        "dead_sp_m": Unit("dead_sp_m", "splitter"),
        "dead_src_b": Unit("dead_src_b", "belt", is_belt_bp=True),
        "dead_mg_out": Unit("dead_mg_out", "merger"),
        "dead_g_mg": Unit("dead_g_mg", "gate", gate_allow="prod_A", gate_rate_limit=0),
        "dead_g_m2": Unit("dead_g_m2", "gate", gate_allow="ore_A", gate_rate_limit=0),  # m2 只产 prod_B，不匹配且 0 限速
        "dead_g_box": Unit("dead_g_box", "gate", gate_allow="ore_B", gate_rate_limit=0),
        "dead_sp_c1": Unit("dead_sp_c1", "splitter"),  # 以分流器接入多入通道 core，严格满足条件 (3c)
        "dead_sp_c2": Unit("dead_sp_c2", "splitter"),
        "dead_sp_c3": Unit("dead_sp_c3", "splitter"),
    }

    u_del = {
        "iso_belt",
        "dead_g1",
        "dead_b1",
        "dead_g2",
        "dead_b2a",
        "dead_sp_end",
        "dead_g3",
        "dead_b3",
        "dead_sp_m",
        "dead_src_b",
        "dead_mg_out",
        "dead_g_mg",
        "dead_g_m2",
        "dead_g_box",
        "dead_sp_c1",
        "dead_sp_c2",
        "dead_sp_c3",
    }

    channels = [
        # 活路 1
        Channel("c_o1_b0", "out1", "b0"),
        Channel("c_b0_sp1", "b0", "sp1"),
        Channel("c_sp1_m1", "sp1", "m1"),
        Channel("c_m1_bm1", "m1", "b_m1"),
        Channel("c_bm1_box1", "b_m1", "box1"),
        Channel("c_box1_bx1", "box1", "b_x1"),
        Channel("c_box1_bx2", "box1", "b_x2"),
        Channel("c_bx1_core", "b_x1", "core"),
        Channel("c_bx2_core", "b_x2", "core"),
        # 活路 2
        Channel("c_o2_br", "out2", "br_act"),
        Channel("c_br_bm2", "br_act", "b_m2_in"),
        Channel("c_bm2_m2", "b_m2_in", "m2"),
        Channel("c_m2_bm2o", "m2", "b_m2_out"),
        Channel("c_bm2o_mg1", "b_m2_out", "mg1"),
        Channel("c_mg1_bmgo", "mg1", "b_mg_out"),
        Channel("c_bmgo_core", "b_mg_out", "core"),
        # 活路 3
        Channel("c_o3_sp2", "out3", "sp2"),
        Channel("c_sp2_bsp2", "sp2", "b_sp2"),
        Channel("c_bsp2_mg3", "b_sp2", "mg3"),
        Channel("c_mg3_m3", "mg3", "m3"),
        Channel("c_m3_bm3o", "m3", "b_m3_out"),
        Channel("c_bm3o_core", "b_m3_out", "core"),
        # 死路连接
        Channel("d_sp1_g1", "sp1", "dead_g1"),
        Channel("d_g1_b1", "dead_g1", "dead_b1"),
        Channel("d_b1_m2", "dead_b1", "m2"),
        Channel("d_sp2_g2", "sp2", "dead_g2"),
        Channel("d_g2_b2a", "dead_g2", "dead_b2a"),
        Channel("d_b2a_spend", "dead_b2a", "dead_sp_end"),
        Channel("d_spend_mg3", "dead_sp_end", "mg3"),
        Channel("d_sp1_g3", "sp1", "dead_g3"),
        Channel("d_g3_brd", "dead_g3", "br_dead"),
        Channel("d_brd_b3", "br_dead", "dead_b3"),
        Channel("d_b3_m2", "dead_b3", "m2"),
        Channel("d_spm_mg1", "dead_sp_m", "mg1"),
        Channel("d_srcb_mg1", "dead_src_b", "mg1"),
        Channel("d_m1_gmg", "m1", "dead_g_mg"),
        Channel("d_gmg_mgout", "dead_g_mg", "dead_mg_out"),
        Channel("d_mgout_spc1", "dead_mg_out", "dead_sp_c1"),
        Channel("d_spc1_core", "dead_sp_c1", "core"),
        Channel("d_m2_gm2", "m2", "dead_g_m2"),
        Channel("d_gm2_spc2", "dead_g_m2", "dead_sp_c2"),
        Channel("d_spc2_core", "dead_sp_c2", "core"),
        Channel("d_box_gbox", "box1", "dead_g_box"),
        Channel("d_gbox_spc3", "dead_g_box", "dead_sp_c3"),
        Channel("d_spc3_core", "dead_sp_c3", "core"),
    ]
    return units, channels, u_del


def test_positive_bisimulation():
    units, channels, u_del = build_positive_network()
    v_keep = set(units.keys()) - u_del
    units_p = {u: copy.deepcopy(obj) for u, obj in units.items() if u in v_keep}
    channels_p = [copy.deepcopy(c) for c in channels if c.src in v_keep and c.dst in v_keep]

    rng = random.Random(20270102)
    for trial in range(16):
        # 随机生成分张（1～2 张）蓝图先后：每张内先非带、后普通带；L 的先后限制在 V' 上恰为 L' 的先后
        u_cur = copy.deepcopy(units)
        u_cur["box1"].box_wireless = (trial % 2 == 1)
        up_cur = {u: copy.deepcopy(obj) for u, obj in u_cur.items() if u in v_keep}

        all_uids = list(u_cur.keys())
        rng.shuffle(all_uids)
        cut = len(all_uids) if trial % 3 == 0 else rng.randint(1, len(all_uids) - 1)
        bp_order_L = []
        for sh in (all_uids[:cut], all_uids[cut:]):
            if not sh:
                continue
            nb = [u for u in sh if not u_cur[u].is_belt_bp]
            bl = [u for u in sh if u_cur[u].is_belt_bp]
            rng.shuffle(nb)
            rng.shuffle(bl)
            bp_order_L.extend(nb + bl)
        bp_order_Lp = [u for u in bp_order_L if u in v_keep]

        sim_L = MiniSim(u_cur, copy.deepcopy(channels))
        sim_Lp = MiniSim(up_cur, copy.deepcopy(channels_p))
        tx_k = rng.choice([0, 1, 2, 99])
        sim_L.tx_rank_param["box1"] = tx_k
        sim_Lp.tx_rank_param["box1"] = tx_k
        sim_L.build_in_order(bp_order_L, reset_state=True)
        sim_Lp.build_in_order(bp_order_Lp, reset_state=True)

        assert sim_L.is_walkable(), "原布局 L 应满足走得通"
        assert sim_Lp.is_walkable(), "删后布局 L' 应保持走得通"

        init_wh = {"ore_A": 80000, "ore_B": 80000, "prod_A": 0, "prod_B": 0}
        sim_L.warehouse = dict(init_wh)
        sim_Lp.warehouse = dict(init_wh)

        # 对前 4 组覆盖 3000 步长时满仓彻底堵死（压满 300 件储存箱及出货带）+ 堵死态离线换序 + 恢复
        total_steps = 3100 if trial < 4 else 360
        for step_no in range(1, total_steps + 1):
            if step_no == 100:
                sim_L.warehouse["prod_A"] = 80000
                sim_L.warehouse["prod_B"] = 80000
                sim_Lp.warehouse["prod_A"] = 80000
                sim_Lp.warehouse["prod_B"] = 80000
            if (trial < 4 and step_no == 2800) or (trial >= 4 and step_no == 200):
                sim_L.warehouse["prod_A"] = 100
                sim_L.warehouse["prod_B"] = 100
                sim_Lp.warehouse["prod_A"] = 100
                sim_Lp.warehouse["prod_B"] = 100
            # 模拟随机中途离线重建（任意全排列，无非带先于带的限制）
            if step_no in (55, 135, 245, 2799):
                perm_L = list(u_cur.keys())
                rng.shuffle(perm_L)
                perm_Lp = [u for u in perm_L if u in v_keep]
                sim_L.build_in_order(perm_L, reset_state=False)
                sim_Lp.build_in_order(perm_Lp, reset_state=False)
                u2e_L, _, _, _, _, ord_L = sim_L.compute_orders_and_groups()
                u2e_Lp, _, _, _, _, ord_Lp = sim_Lp.compute_orders_and_groups()
                for ku in v_keep:
                    if ku in u2e_Lp and u2e_Lp[ku] in ord_Lp:
                        assert ord_L[u2e_L[ku]] == ord_Lp[u2e_Lp[ku]], (
                            f"保留元件次序改变: {ku} L={ord_L[u2e_L[ku]]} vs L'={ord_Lp[u2e_Lp[ku]]}"
                        )

            sim_L.step()
            sim_Lp.step()

            # 核对 U_del 恒空且 V' 上所有状态与仓库库存逐步 100% 一致
            for du in u_del:
                assert sim_L.trans_item[du] is None, f"trial={trial} step={step_no}: {du} 不为空"
            assert sim_L.snapshot(v_keep) == sim_Lp.snapshot(v_keep), (
                f"双模拟不一致 trial={trial} step={step_no}"
            )


def test_boundary_counterexamples():
    """验证去掉 C03 各项局部边界例外后确会破坏动态行为（证明边界条件紧性）。"""
    # 反例 1：分流器有 2 条保留活支 c1, c2 + 1 条死支 c_dead（都未移动过物品时从第 2 条接通开始）
    # 接通序 (c_dead, c1, c2) 下 L 首件走 c1；删去 c_dead 后接通序 (c1, c2) 下 L' 首件走 c2！
    u1 = {
        "out": Unit("out", "outlet", outlet_item="X"),
        "sp": Unit("sp", "splitter"),
        "g_dead": Unit("g_dead", "gate", gate_allow="X", gate_rate_limit=0),
        "b1": Unit("b1", "belt", is_belt_bp=True),
        "b2": Unit("b2", "belt", is_belt_bp=True),
        "box1": Unit("box1", "box"),
        "box2": Unit("box2", "box"),
    }
    ch1 = [
        Channel("c0", "out", "sp"),
        Channel("cd", "sp", "g_dead"),
        Channel("cd_b", "g_dead", "box1"),
        Channel("c1", "sp", "b1"),
        Channel("c1_b", "b1", "box1"),
        Channel("c2", "sp", "b2"),
        Channel("c2_b", "b2", "box2"),
    ]
    # 蓝图先建非带 (out, sp, g_dead, box1, box2) 再建带 (b1, b2) -> sp 接通先后必为 (cd, c1, c2)！
    bp1 = ["out", "sp", "g_dead", "box1", "box2", "b1", "b2"]
    sL = MiniSim(copy.deepcopy(u1), copy.deepcopy(ch1))
    sL.build_in_order(bp1, reset_state=True)
    sL.warehouse = {"X": 1}  # 只放 1 件看去哪个箱子
    u1p = {k: copy.deepcopy(v) for k, v in u1.items() if k != "g_dead"}
    ch1p = [copy.deepcopy(c) for c in ch1 if c.src != "g_dead" and c.dst != "g_dead"]
    sLp = MiniSim(u1p, ch1p)
    sLp.build_in_order([x for x in bp1 if x != "g_dead"], reset_state=True)
    sLp.warehouse = {"X": 1}
    for _ in range(30):
        sL.step()
        sLp.step()
    assert sL.box_slots["box1"][0] == ("X", 1) and sLp.box_slots["box2"][0] == ("X", 1), (
        "反例1应复现：双活支分流器删去先建死准入口翻转首件去向"
    )

    # 反例 2：次序 1 分流器 S（直贴 boxA）另有一支喂次序 1 传送带 B -> boxC；boxC 另贴死准入口 g_dead -> boxC。
    # 蓝图中非带先于带：L 中 g_dead -> boxC 先于 S -> boxA 接通，使 G_in(boxC) 组时刻早于 G(S)，B 满速 1 件/tick；
    # 删去 g_dead 后，B（带）后于 S（非带）建成，G'_in(boxC) 组时刻晚于 G(S)，B 掉速为 0.5 件/tick！
    u2 = {
        "out": Unit("out", "outlet", outlet_item="X"),
        "S": Unit("S", "splitter"),
        "boxA": Unit("boxA", "box"),
        "B": Unit("B", "belt", is_belt_bp=True),
        "boxC": Unit("boxC", "box"),
        "g_dead": Unit("g_dead", "gate", gate_allow="X", gate_rate_limit=0),
    }
    ch2 = [
        Channel("c_os", "out", "S"),
        Channel("c_sa", "S", "boxA"),
        Channel("c_sb", "S", "B"),
        Channel("c_bc", "B", "boxC"),
        Channel("c_gc", "g_dead", "boxC"),
    ]
    # 非带顺序：out, boxC, g_dead (此时 G_in(boxC) 组时刻形成!), S, boxA (此时 G(S) 组时刻形成!)，最后建带 B
    bp2 = ["out", "boxC", "g_dead", "S", "boxA", "B"]
    s2L = MiniSim(copy.deepcopy(u2), copy.deepcopy(ch2))
    s2L.build_in_order(bp2, reset_state=True)
    s2L.warehouse = {"X": 100}
    u2p = {k: copy.deepcopy(v) for k, v in u2.items() if k != "g_dead"}
    ch2p = [copy.deepcopy(c) for c in ch2 if c.src != "g_dead" and c.dst != "g_dead"]
    s2Lp = MiniSim(u2p, ch2p)
    s2Lp.build_in_order([x for x in bp2 if x != "g_dead"], reset_state=True)
    s2Lp.warehouse = {"X": 100}
    # 预填 S 和 B 已停满 8 步以直接观察紧贴竞争（例如满仓恢复或连续供货竞争）
    s2L.trans_item["S"] = "X"
    s2L.trans_wait["S"] = TICK
    s2L.trans_item["B"] = "X"
    s2L.trans_wait["B"] = TICK
    s2L.splitter_last["S"] = "c_sa"  # 下一次优先试 c_sb (即往 B 送)
    s2Lp.trans_item["S"] = "X"
    s2Lp.trans_wait["S"] = TICK
    s2Lp.trans_item["B"] = "X"
    s2Lp.trans_wait["B"] = TICK
    s2Lp.splitter_last["S"] = "c_sa"
    s2L.step()
    s2Lp.step()
    # L 中 G_in(boxC) 先清空 B，随后 G(S) 同一步把 S 的货补进 B（boxA 收 0 件，B 内有新货）；
    # L' 中 G(S) 先判时 B 尚未清空，S 被迫改走 boxA（boxA 收 1 件，B 变空）！
    assert s2L.trans_item["B"] == "X" and s2Lp.trans_item["B"] is None, (
        "反例2应复现：删去 boxC 旁死准入口翻转同次序组的时刻，导致同一步补位失败改走另一支"
    )

    # 反例 3：制造单位 M 有 2 条非汇流器活出口 c1, c2 + 1 条非汇流器死出口 cd（最先接通的未移动通道排末尾）
    u3 = {
        "M": Unit("M", "machine"),
        "g_dead": Unit("g_dead", "gate", gate_allow="X", gate_rate_limit=0),
        "b1": Unit("b1", "belt", is_belt_bp=True),
        "b2": Unit("b2", "belt", is_belt_bp=True),
        "box1": Unit("box1", "box"),
        "box2": Unit("box2", "box"),
    }
    ch3 = [
        Channel("cd", "M", "g_dead"),
        Channel("cd_x", "g_dead", "box1"),
        Channel("c1", "M", "b1"),
        Channel("c1_x", "b1", "box1"),
        Channel("c2", "M", "b2"),
        Channel("c2_x", "b2", "box2"),
    ]
    bp3 = ["M", "g_dead", "box1", "box2", "b1", "b2"]
    s3L = MiniSim(copy.deepcopy(u3), copy.deepcopy(ch3))
    s3L.build_in_order(bp3, reset_state=True)
    s3L.mach_out["M"] = ("X", 1)
    u3p = {k: copy.deepcopy(v) for k, v in u3.items() if k != "g_dead"}
    ch3p = [copy.deepcopy(c) for c in ch3 if c.src != "g_dead" and c.dst != "g_dead"]
    s3Lp = MiniSim(u3p, ch3p)
    s3Lp.build_in_order([x for x in bp3 if x != "g_dead"], reset_state=True)
    s3Lp.mach_out["M"] = ("X", 1)
    for _ in range(20):
        s3L.step()
        s3Lp.step()
    assert s3L.box_slots["box1"][0] == ("X", 1) and s3Lp.box_slots["box2"][0] == ("X", 1), (
        "反例3应复现：制造单位多活出口删去最先接通死准入口翻转首件出口"
    )

    # 反例 4：汇流器（或双存货通道单格制造单位）有 2 条保留非分流器存货通道 bA(送A), bB(送B) + 1 条死准入口 g_dead
    # 均未收过货时元件轮询从第 2 条接通开始：蓝图先后 (g_dead, bA, bB) 下 L 首件收 bA(A)，删 g_dead 后 (bA, bB) 首件收 bB(B)！
    u4 = {
        "mg": Unit("mg", "merger"),
        "g_dead": Unit("g_dead", "gate", gate_allow="A", gate_rate_limit=0),
        "bA": Unit("bA", "belt", is_belt_bp=True),
        "bB": Unit("bB", "belt", is_belt_bp=True),
        "box": Unit("box", "box"),
    }
    ch4 = [
        Channel("cd", "g_dead", "mg"),
        Channel("cA", "bA", "mg"),
        Channel("cB", "bB", "mg"),
        Channel("c_out", "mg", "box"),
    ]
    bp4 = ["mg", "g_dead", "box", "bA", "bB"]
    s4L = MiniSim(copy.deepcopy(u4), copy.deepcopy(ch4))
    s4L.build_in_order(bp4, reset_state=True)
    s4L.trans_item["bA"] = "A"
    s4L.trans_wait["bA"] = TICK
    s4L.trans_item["bB"] = "B"
    s4L.trans_wait["bB"] = TICK
    u4p = {k: copy.deepcopy(v) for k, v in u4.items() if k != "g_dead"}
    ch4p = [copy.deepcopy(c) for c in ch4 if c.src != "g_dead" and c.dst != "g_dead"]
    s4Lp = MiniSim(u4p, ch4p)
    s4Lp.build_in_order([x for x in bp4 if x != "g_dead"], reset_state=True)
    s4Lp.trans_item["bA"] = "A"
    s4Lp.trans_wait["bA"] = TICK
    s4Lp.trans_item["bB"] = "B"
    s4Lp.trans_wait["bB"] = TICK
    s4L.step()
    s4Lp.step()
    assert s4L.trans_item["mg"] == "A" and s4Lp.trans_item["mg"] == "B", (
        "反例4应复现：双活入汇流器删去先接通死准入口翻转首次输入判定货种"
    )

    # 反例 5：上游分流器 S 分两路：长支经 b1->b2->b3 进 box1（次序 4），短支经 b_short 进 box2（次序 2）；
    # box2 另贴先建死准入口 g_dead -> box2。另有一条次序 3 的旁路 e3 -> mg（与 S -> mg 争抢同一汇流器 mg？
    # 更直接：S 上游元件 b_up -> mg，而另一路次序 4 的元件 e_comp -> mg 与 b_up 同进分流/汇流竞争，或直接核验 S 的次序从 2 翻转为 4！）
    u5 = {
        "S": Unit("S", "splitter"),
        "g_f1": Unit("g_f1", "gate"),  # 非带，使 box1 在蓝图非带阶段先成为终点
        "b1": Unit("b1", "belt", is_belt_bp=True),
        "b2": Unit("b2", "belt", is_belt_bp=True),
        "box1": Unit("box1", "box"),
        "b_short": Unit("b_short", "belt", is_belt_bp=True),
        "box2": Unit("box2", "box"),
        "g_dead": Unit("g_dead", "gate", gate_allow="X", gate_rate_limit=0),
    }
    ch5 = [
        Channel("c_s_b1", "S", "b1"),
        Channel("c_b1_b2", "b1", "b2"),
        Channel("c_b2_gf1", "b2", "g_f1"),
        Channel("c_gf1_box1", "g_f1", "box1"),
        Channel("c_s_bs", "S", "b_short"),
        Channel("c_bs_box2", "b_short", "box2"),
        Channel("c_gd_box2", "g_dead", "box2"),
    ]
    # 非带阶段：box2, g_dead 先接通（box2 终点时刻=3），随后 box1, g_f1 接通（box1 终点时刻=6），最后建带 b1,b2,b_short！
    # L 中 box2 终点时刻(3) < box1 终点时刻(6)，故 S 取通往 box2 的次序 2；
    # 删去 g_dead 后，box1 在非带阶段即成为终点，而 box2 等到建带 b_short 才成为终点，box1 终点时刻更早，故 S 次序变为 3！
    bp5 = ["S", "box2", "g_dead", "box1", "g_f1", "b1", "b2", "b_short"]
    s5L = MiniSim(copy.deepcopy(u5), copy.deepcopy(ch5))
    s5L.build_in_order(bp5, reset_state=True)
    u5p = {k: copy.deepcopy(v) for k, v in u5.items() if k != "g_dead"}
    ch5p = [copy.deepcopy(c) for c in ch5 if c.src != "g_dead" and c.dst != "g_dead"]
    s5Lp = MiniSim(u5p, ch5p)
    s5Lp.build_in_order([x for x in bp5 if x != "g_dead"], reset_state=True)
    _, _, grpL, _, _, _ = s5L.compute_orders_and_groups()
    _, _, grpLp, _, _, _ = s5Lp.compute_orders_and_groups()
    ord_S_L = next(lv[0] for lv, key, _ in grpL if key == ("sp", "S"))
    ord_S_Lp = next(lv[0] for lv, key, _ in grpLp if key == ("sp", "S"))
    assert ord_S_L == 2 and ord_S_Lp == 3, (
        f"反例5应复现：删去终点旁先建死准入口推迟终点的时刻，使上游分流器次序由 {ord_S_L} 变为 {ord_S_Lp}"
    )

    # 反例 6：跨界出通道首跳为非准入口空汇流器 dead_mg -> dead_g(0/5tick)（而非首跳即恒拒准入口）
    # 正常流通时活支优先拿走产物，dead_mg 看似恒空；一旦仓库满仓停收使活支下游堵满，机器立即向 dead_mg 溢入 1 件滞留货！
    u6 = {
        "out": Unit("out", "outlet", outlet_item="A"),
        "b_in": Unit("b_in", "belt", is_belt_bp=True),
        "M": Unit("M", "machine", recipe=({"A": 1}, "P", 1, TICK)),
        "b_act": Unit("b_act", "belt", is_belt_bp=True),
        "core": Unit("core", "core"),
        "dead_mg": Unit("dead_mg", "merger"),
        "dead_g": Unit("dead_g", "gate", gate_allow="P", gate_rate_limit=0),
        "dead_sp": Unit("dead_sp", "splitter"),
    }
    ch6 = [
        Channel("c_o_b", "out", "b_in"),
        Channel("c_b_m", "b_in", "M"),
        Channel("c_m_ba", "M", "b_act"),
        Channel("c_ba_c", "b_act", "core"),
        Channel("d_m_mg", "M", "dead_mg"),
        Channel("d_mg_g", "dead_mg", "dead_g"),
        Channel("d_g_sp", "dead_g", "dead_sp"),
        Channel("d_sp_c", "dead_sp", "core"),
    ]
    s6L = MiniSim(copy.deepcopy(u6), copy.deepcopy(ch6))
    s6L.build_in_order(["out", "M", "core", "dead_mg", "dead_g", "dead_sp", "b_in", "b_act"], reset_state=True)
    s6L.warehouse = {"A": 100, "P": 80000}  # 成品 P 满仓停收
    for _ in range(40):
        s6L.step()
    assert s6L.trans_item["dead_mg"] == "P", "反例6应复现：首跳为空汇流器时在满仓停收反压下被溢入 1 件滞留货"

    # 反例 7：无线传输协议储存箱保留 1 条进汇流器活出口（组 .进汇流器的）且删去唯一非汇流器死准入口出口（组 .出货的 消失）
    # 当未定参数 tx_rank_param = 1（做完第 1 组后无线传输）且死组级别高于活组时，L 在活组出货前先无线传输，L' 在活组出货后才传输！
    u7 = {
        "box": Unit("box", "box", box_wireless=True),
        "dead_g": Unit("dead_g", "gate", gate_allow="P", gate_rate_limit=0),
        "mg_act": Unit("mg_act", "merger"),
        "b_mg": Unit("b_mg", "belt", is_belt_bp=True),
        "dst_box": Unit("dst_box", "box", box_wireless=False),
        "core": Unit("core", "core"),
    }
    ch7 = [
        Channel("d_b_g", "box", "dead_g"),
        Channel("d_g_c", "dead_g", "core"),  # 次序 1 死组
        Channel("c_b_mg", "box", "mg_act"),
        Channel("c_mg_b", "mg_act", "b_mg"),
        Channel("c_b_dst", "b_mg", "dst_box"),  # mg_act 次序 2 活组
    ]
    bp7 = ["box", "dead_g", "mg_act", "dst_box", "core", "b_mg"]
    s7L = MiniSim(copy.deepcopy(u7), copy.deepcopy(ch7))
    s7L.build_in_order(bp7, reset_state=True)
    s7L.tx_rank_param["box"] = 1
    s7L.box_cd["box"] = 0
    s7L.box_slots["box"][0] = ("P", 1)
    s7L.warehouse = {"P": 0}

    u7p = {k: copy.deepcopy(v) for k, v in u7.items() if k != "dead_g"}
    ch7p = [copy.deepcopy(c) for c in ch7 if c.src != "dead_g" and c.dst != "dead_g"]
    s7Lp = MiniSim(u7p, ch7p)
    s7Lp.build_in_order([x for x in bp7 if x != "dead_g"], reset_state=True)
    s7Lp.tx_rank_param["box"] = 1
    s7Lp.box_cd["box"] = 0
    s7Lp.box_slots["box"][0] = ("P", 1)
    s7Lp.warehouse = {"P": 0}

    s7L.step()
    s7Lp.step()
    assert s7L.warehouse["P"] == 1 and s7Lp.warehouse["P"] == 0 and s7Lp.trans_item["mg_act"] == "P", (
        "反例7应复现：无线箱同时含汇流器活出口时删去唯一非汇流器死组，在 tx_rank_param=1 下翻转无线传输与活组出货先后"
    )


if __name__ == "__main__":
    test_positive_bisimulation()
    test_boundary_counterexamples()
    print("[OK] C03 正向分张蓝图+长时满仓堵死+离线重建+无线箱参数全覆盖双模拟 & 7 组边界紧性反例全部验证通过！")
