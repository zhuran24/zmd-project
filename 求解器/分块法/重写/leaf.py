"""零比例魔数单块并发竞速求解器（E3_HybridRace）与无试箱纯内存契约检验器。

设计要点：
1. 0ms 入口算术 / L1+ / 四边区间 Hall 容量快筛（`check_arith_l1_plus_infeasible`），无解直接返回 `proven_infeasible=True, power_mode="relaxed_ignore"`；
2. `E3_HybridRace` 零比例魔数并发竞速：
   - 核槽 >= 3 核时：`1E 核 C++ router.cpp`（支持 `forbidden_poles / forbid_mouth_cells / forbid_bridge_cells` 净化过滤）
     || `1E 核 L1+ + 逐格 relaxed_ignore 严密证死`
     || `其余核带桩精确 CP-SAT（支持局部 forbid_bridge_cells）`，任一路先出确定结论毫秒级整组回收其余进程；
   - 核槽 == 2 核（或核槽 == 1 核且块内刚体数 >= 3）时：`C++ router.cpp` || `带桩精确 CP-SAT` 双路零预扣并发竞速（严格绑在当前分配核集内分时/双核调度，0 越界偷核）；
   - 核槽 == 1 核且刚体数 <= 2 的极小块：进程内干净精确 CP-SAT；
3. 解码期两项 <2ms 保真几何净化（均过 `verify_leaf_contract_in_memory` 兜底）：
   - `_clean_raw_nets_bfs`：内陆优先 BFS 最短路拉直蛇形绕圈走带；
   - `_relocate_exterior_poles_to_free_interior`：按精确上界词典序权 `1 / (P_ub+1) / (P_ub+1)^2` 将框外或禁位桩零重解迁回框内空闲 `2x2` 格；
4. 严守完备性红线：唯有零多样化排除约束的完备模型严格证无解时 `proven_infeasible=True`；超时或启发式未搜出一律 `UNKNOWN`。
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Sequence
import copy
import ctypes
from dataclasses import dataclass, field
import multiprocessing
from multiprocessing.connection import Connection, wait as wait_connections
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
from time import monotonic, sleep
from typing import Any

from ortools.sat.python import cp_model as cp

from .accept import safe_tmpdir
from .spec import (
    BOX_MAX_INLETS,
    CORE_INLET_TOTAL,
    CORE_OUTLET_OFFSETS,
    CORE_OUTLET_TOTAL,
    ITEMS,
    MAX_DEDICATED_BOXES,
    OPPOSITE_SIDE,
    ORES,
    PRODUCTS,
    RATE_UNIT,
    SIDES,
    SPECS,
    STEP_DELTA,
    UNIT_SIZES,
    boundary_cell,
    check_material_balance,
    core_port_cells,
    machine_body_area,
    normalize_contract,
    parse_core_ores,
    parse_core_sinks,
    rect_inside,
    rects_overlap,
    step_cell,
    validate_subblock_contract,
    wall_port_rect,
)

TRANSPORT_KINDS: frozenset[str] = frozenset(
    {"传送带", "桥接器", "分流器", "汇流器", "物品准入口"}
)

_SOLVER_ROOT = Path(__file__).resolve().parents[1]
_EXACT_DIR = _SOLVER_ROOT / "精确块"
_LOWER_DIR = _SOLVER_ROOT / "下层"
_LOWER_SRC = _LOWER_DIR / "src"

# 下层启发式两阶段流水线计数（初始摆位 positions + 走线修复 router）与单次 router 内置重启轮数（与 CLI 参数同源）
_HEUR_PIPELINE_STAGES: int = 2
_ROUTER_RESTARTS_PER_TRIAL: int = 3
# 单核分摊下启用 C++ router || 精确 CP-SAT 分时双路竞速的最小刚体数（<=2 刚体极小块直走进程内 CP-SAT）
_MIN_RIGIDS_SINGLE_CORE_RACE: int = 3

_EXACT_MODULES: tuple[Any, Any] | None = None


def _load_exact_engine() -> tuple[Any, Any]:
    """按需加载干净底层 `精确块/{model.py, exact.py}`。"""
    global _EXACT_MODULES
    if _EXACT_MODULES is not None:
        return _EXACT_MODULES
    for p in (str(_LOWER_SRC), str(_EXACT_DIR)):
        if p not in sys.path:
            sys.path.insert(0, p)
    import model as exact_model  # type: ignore
    import exact as exact_driver  # type: ignore

    _EXACT_MODULES = (exact_model, exact_driver)
    return _EXACT_MODULES


@dataclass
class LeafWitness:
    manifest: dict[str, Any]
    pins: list[dict[str, Any]]
    poles: list[tuple[int, int]]
    new_poles: list[tuple[int, int]]
    occupied_cells: set[tuple[int, int]]
    exposed_ports: list[dict[str, Any]]
    nets: list[dict[str, Any]]
    bodies: list[dict[str, Any]] = field(default_factory=list)
    engine: str = "exact"
    witness_id: str | None = None


@dataclass
class LeafResult:
    status: str  # "FEASIBLE" | "INFEASIBLE" | "UNKNOWN"
    witnesses: list[LeafWitness] = field(default_factory=list)
    proven_infeasible: bool = False
    power_mode: str = "relaxed_shared_pool"
    direct_mode: str = "both"
    allow_boundary_bridge: bool = True
    elapsed_s: float = 0.0
    engine: str = "exact"
    stats: dict[str, Any] = field(default_factory=dict)


def _rect_cells_set(rect: list[int] | tuple[int, int, int, int]) -> set[tuple[int, int]]:
    rx, ry, rw, rh = (int(v) for v in rect)
    return {(rx + dx, ry + dy) for dx in range(rw) for dy in range(rh)}


def _pole_cells(pt: tuple[int, int]) -> set[tuple[int, int]]:
    px, py = int(pt[0]), int(pt[1])
    pw, ph = UNIT_SIZES["供电桩"]
    return {(px + dx, py + dy) for dx in range(pw) for dy in range(ph)}


def _pole_covers_unit_rect(
    pole: tuple[int, int], rect: tuple[int, int, int, int]
) -> bool:
    px, py = int(pole[0]), int(pole[1])
    rx, ry, rw, rh = rect
    # 2x2 供电桩以自身为中心向四周外扩 5 格构成 12x12 供电场：[px-5 .. px+6] x [py-5 .. py+6]
    return rx - 6 <= px <= rx + rw + 4 and ry - 6 <= py <= ry + rh + 4


def _extract_powered_unit_rects(witness: LeafWitness) -> list[tuple[int, int, int, int]]:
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


def _direction_name(a: tuple[int, int], b: tuple[int, int]) -> str:
    dx, dy = b[0] - a[0], b[1] - a[1]
    for sd, delta in STEP_DELTA.items():
        if delta == (dx, dy):
            return sd
    raise ValueError(f"非四邻接步进: {a} -> {b}")


_GEOM_TIGHT_MARKERS: tuple[str, ...] = (
    "刚体与必占格面积超框",
    "两种朝向均放不进框",
    "3x3 协议储存箱放不进框",
    "固定供电桩",
    "core_bound_valid",
    "落在空地或固定桩上",
    "同边同一格重复绑定多条过界带",
)


def _check_material_balance_compat(qn: dict[str, Any]) -> Counter[str]:
    """校验子块物料收支守恒（直接委托 `spec.check_material_balance` 统一处理 `墙口配额` 与单口固定 `矿`）。"""
    return check_material_balance(qn)


def _validate_contract_allow_tight_geom(qn: dict[str, Any]) -> None:
    """校验子块契约模式合法性与物料守恒，放行仅几何紧度超框的合法契约交由完备引擎严格证死。"""
    has_quota = isinstance(qn.get("墙口配额"), dict)
    if not has_quota:
        try:
            validate_subblock_contract(qn)
            return
        except ValueError as exc:
            msg = str(exc)
            if not any(m in msg for m in _GEOM_TIGHT_MARKERS):
                raise

    w_root, h_root = qn["根框"]
    x0, y0, w, h = qn["框"]
    frame = [x0, y0, w, h]
    for spec_name, count in qn["规格"].items():
        if spec_name not in SPECS or not isinstance(count, int) or count <= 0:
            raise ValueError(f"非法制造规格: {spec_name}={count}")

    boxes = qn["成品箱"]
    if len(boxes) > MAX_DEDICATED_BOXES:
        raise ValueError(f"成品箱座数超上限 {MAX_DEDICATED_BOXES}: {len(boxes)}")
    for box in boxes:
        prod = box.get("品")
        lanes = box.get("带", [])
        if prod not in PRODUCTS or not (1 <= len(lanes) <= BOX_MAX_INLETS):
            raise ValueError(f"非法协议储存箱契约: {box}")
        for it, rate in lanes:
            if it != prod or not isinstance(rate, int) or not (1 <= rate <= RATE_UNIT):
                raise ValueError(f"非法协议储存箱收货带: {box}")

    fixed_rects: list[tuple[str, list[int]]] = []
    for wp in qn["墙口"]:
        side, ore, pos = wp.get("边"), wp.get("矿"), wp.get("起")
        ore_ok = (ore in ORES) or (has_quota and ore in (None, ""))
        if side not in ("左", "下") or not ore_ok or not isinstance(pos, int):
            raise ValueError(f"非法墙口项: {wp}")
        if (side == "左" and x0 != 0) or (side == "下" and y0 + h != h_root):
            raise ValueError(f"墙口未贴基地外墙: {wp}")
        wrect = wall_port_rect(wp, (w_root, h_root))
        if not rect_inside(wrect, frame):
            raise ValueError(f"墙口占格超出子块框: {wrect}")
        fixed_rects.append(("墙口", wrect))

    if has_quota:
        q_dict = qn["墙口配额"]
        tot_q = 0
        for ore_k, cnt_v in q_dict.items():
            if ore_k not in ORES or not isinstance(cnt_v, int) or cnt_v < 0:
                raise ValueError(f"非法墙口配额项: {q_dict}")
            tot_q += cnt_v
        if tot_q > len(qn["墙口"]):
            raise ValueError(f"墙口配额总数 {tot_q} 超过块内墙口槽位数 {len(qn['墙口'])}")

    for er in qn["空地"]:
        if len(er) != 4 or not all(isinstance(v, int) for v in er):
            raise ValueError(f"非法空地子矩形: {er}")
        if er[2] < 1 or er[3] < 1 or not rect_inside(er, frame):
            raise ValueError(f"空地子矩形超出子块框: {er}")
        fixed_rects.append(("空地", list(er)))

    if (core := qn.get("核心")) is not None:
        cpos = core.get("左上")
        if (
            not isinstance(cpos, (list, tuple))
            or len(cpos) != 2
            or not all(isinstance(v, int) for v in cpos)
        ):
            raise ValueError(f"非法核心左上坐标: {cpos}")
        cw, ch = UNIT_SIZES["协议核心"]
        crect = [cpos[0], cpos[1], cw, ch]
        if not rect_inside(crect, frame):
            raise ValueError(f"核心 9x9 超出子块框: {crect}")
        axis = core.get("取货轴")
        if axis not in ("上下", "左右"):
            raise ValueError(f"非法核心取货轴: {axis}")
        out_sides = ("上", "下") if axis == "上下" else ("左", "右")
        ore_reqs = parse_core_ores(core.get("出矿", []))
        if (
            sum(n for _, _, n in ore_reqs) > CORE_OUTLET_TOTAL
            or any(n < 1 or ore not in ORES for _, ore, n in ore_reqs)
            or any(sd is not None and sd not in out_sides for sd, _, _ in ore_reqs)
        ):
            raise ValueError(f"非法核心出矿契约: {core}")
        sinks = parse_core_sinks(core.get("收货", []))
        if len(sinks) > CORE_INLET_TOTAL or any(it not in ITEMS or not (1 <= rt <= RATE_UNIT) for it, rt in sinks):
            raise ValueError(f"非法核心收货契约: {core}")
        fixed_rects.append(("核心", crect))

    for i in range(len(fixed_rects)):
        for j in range(i + 1, len(fixed_rects)):
            if rects_overlap(fixed_rects[i][1], fixed_rects[j][1]):
                raise ValueError(f"固定设施重叠: {fixed_rects[i]} vs {fixed_rects[j]}")

    seen_ids: set[int] = set()
    half_rate = RATE_UNIT // 2
    for pin in qn["过界带"]:
        fid, side, io, item, rate, seg, slot = (
            pin.get("id"),
            pin.get("边"),
            pin.get("向"),
            pin.get("货"),
            pin.get("速"),
            pin.get("段"),
            pin.get("格"),
        )
        if not isinstance(fid, int) or fid in seen_ids:
            raise ValueError(f"过界带 id 缺失或重复: {pin}")
        seen_ids.add(fid)
        if side not in SIDES or io not in ("进", "出") or item not in ITEMS:
            raise ValueError(f"过界带边/向/货非法: {pin}")
        if not isinstance(rate, int) or not (1 <= rate <= RATE_UNIT):
            raise ValueError(f"过界带速率越界: {pin}")
        if item not in PRODUCTS and rate not in (half_rate, RATE_UNIT):
            raise ValueError(f"非成品过界带速率须为 {half_rate} 或 {RATE_UNIT}: {pin}")
        if (
            (side == "左" and x0 == 0)
            or (side == "右" and x0 + w == w_root)
            or (side == "上" and y0 == 0)
            or (side == "下" and y0 + h == h_root)
        ):
            raise ValueError(f"过界带朝向根框外边界: {pin}")
        if (
            not isinstance(seg, (list, tuple))
            or len(seg) != 2
            or not all(isinstance(v, int) for v in seg)
        ):
            raise ValueError(f"过界带段须为闭区间 [lo, hi]: {pin}")
        lo, hi = seg
        ax_lo, ax_hi = (y0, y0 + h - 1) if side in ("左", "右") else (x0, x0 + w - 1)
        if not (ax_lo <= lo <= hi <= ax_hi):
            raise ValueError(f"过界带段 [{lo}, {hi}] 超出本块边范围 [{ax_lo}, {ax_hi}]: {pin}")
        if slot is not None and (not isinstance(slot, int) or not (lo <= slot <= hi)):
            raise ValueError(f"过界带指定格 {slot} 不在段 [{lo}, {hi}] 内: {pin}")

    residual = _check_material_balance_compat(qn)
    if residual:
        raise ValueError(f"子块物料收支不守恒，余量: {dict(residual)}")


def _hall_boundary_intervals_infeasible(qn: dict[str, Any]) -> bool:
    """精确 1D 区间 Hall 匹配检验（EDF 充要算法）：检查任一侧过界带是否超出扣除空地后的边界格容量。"""
    w_root, h_root = (int(v) for v in qn["根框"])
    x0, y0, w, h = (int(v) for v in qn["框"])
    frame = (x0, y0, w, h)
    reserved = {pt for r in (qn.get("空地") or []) for pt in _rect_cells_set(r)}

    by_side: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for pin in qn.get("过界带") or []:
        sd = str(pin["边"])
        if pin.get("格") is not None:
            lo = hi = int(pin["格"])
        else:
            lo, hi = int(pin["段"][0]), int(pin["段"][1])
        by_side[sd].append((lo, hi))

    for sd, intervals in by_side.items():
        ax_lo, ax_hi = (y0, y0 + h - 1) if sd in ("左", "右") else (x0, x0 + w - 1)
        avail: list[int] = []
        for coord in range(ax_lo, ax_hi + 1):
            c_in = boundary_cell(frame, sd, coord)
            if c_in in reserved:
                continue
            c_out = step_cell(c_in, sd)
            if not (0 <= c_out[0] < w_root and 0 <= c_out[1] < h_root):
                continue
            avail.append(coord)
        used_coords: set[int] = set()
        for lo, hi in sorted(intervals, key=lambda itv: (itv[1], itv[0])):
            picked = next((c for c in avail if lo <= c <= hi and c not in used_coords), None)
            if picked is None:
                return True
            used_coords.add(picked)
    return False


def _arith_net_free_lt_zero(qn: dict[str, Any]) -> bool:
    """零误杀算术净余量下界快筛（完全在无桩 `relaxed_ignore` 松弛流形上成立）。"""
    _, _, w, h = (int(v) for v in qn["框"])
    area = w * h
    a_mach_box = machine_body_area(qn, include_boxes=True)
    a_fixed = 0
    if qn.get("核心") is not None:
        cw, ch = UNIT_SIZES["协议核心"]
        a_fixed += cw * ch
    ww, wh = UNIT_SIZES["仓库取货口"]
    a_fixed += (ww * wh) * len(qn.get("墙口") or [])
    for _, _, rw, rh in qn.get("空地") or []:
        a_fixed += int(rw) * int(rh)

    # 检查单件刚体最小包围盒是否超出 (w, h)
    for sname, cnt in qn["规格"].items():
        if int(cnt) <= 0:
            continue
        bw, bh = UNIT_SIZES[SPECS[sname]["机型"]]
        if not ((bw <= w and bh <= h) or (bh <= w and bw <= h)):
            return True
    if qn.get("成品箱"):
        bw, bh = UNIT_SIZES["协议储存箱"]
        if bw > w or bh > h:
            return True

    br = qn["边界规则"]
    direct_mode = str(br["direct_mode"])
    direct_out = direct_mode in ("out_only", "both")
    direct_in = direct_mode == "both"

    s_need = 0
    r_need = 0
    for sname, cnt in qn["规格"].items():
        if int(cnt) <= 0:
            continue
        srow = SPECS[sname]
        in_ports = sum(len(qs_r) for _, _, qs_r in srow["进货"])
        out_ports = sum(len(qs_r) for _, _, qs_r in srow["出货"])
        r_need += int(cnt) * in_ports
        s_need += int(cnt) * out_ports
    for box in qn["成品箱"]:
        r_need += min(BOX_MAX_INLETS, max(1, len(box.get("带") or [])))
    if qn.get("核心") is not None:
        c = qn["核心"]
        s_need += min(CORE_OUTLET_TOTAL, sum(n for _, _, n in parse_core_ores(c.get("出矿") or [])))
        r_need += min(CORE_INLET_TOTAL, len(parse_core_sinks(c.get("收货") or [])))

    quota = qn.get("墙口配额")
    if isinstance(quota, dict):
        active_walls = sum(int(v) for v in quota.values() if int(v) > 0)
    else:
        active_walls = sum(1 for wp in (qn.get("墙口") or []) if wp.get("矿") in ORES)
    if active_walls > 0 and not (direct_out and (w == 1 or h == 1)):
        s_need += active_walls

    pins = qn.get("过界带") or []
    in_pins = sum(1 for p in pins if p["向"] == "进")
    out_pins = len(pins) - in_pins
    if direct_in:
        r_need = max(0, r_need - in_pins)
    else:
        s_need += in_pins
    if direct_out:
        s_need = max(0, s_need - out_pins)
    else:
        r_need += out_pins

    t_min = max((s_need + r_need + 3) // 4, (s_need + 2) // 3, (r_need + 2) // 3)
    return (a_mach_box + a_fixed + t_min) > area


def _check_entry_arith_l1_plus_infeasible(qn: dict[str, Any]) -> bool:
    """0ms 算术 + Hall 区间 + `bare_table.check_arith_l1_plus_infeasible` 联合无桩快筛。"""
    _, _, w, h = (int(v) for v in qn["框"])
    direct_out = str(qn["边界规则"]["direct_mode"]) in ("out_only", "both")
    is_direct_wall_strip = bool(
        direct_out
        and (
            (w == 1 and any(wp.get("边") == "左" for wp in (qn.get("墙口") or [])))
            or (h == 1 and any(wp.get("边") == "下" for wp in (qn.get("墙口") or [])))
        )
    )
    if not is_direct_wall_strip:
        from .bare_table import check_arith_l1_plus_infeasible

        res_bt = check_arith_l1_plus_infeasible(qn)
        is_inf = bool(res_bt[0]) if isinstance(res_bt, tuple) else bool(res_bt)
        if is_inf:
            return True
    if _arith_net_free_lt_zero(qn) or _hall_boundary_intervals_infeasible(qn):
        return True
    return False


def q_to_block_problem(q: dict[str, Any]) -> dict[str, Any]:
    """将统一全局坐标契约 `q` 转为 `精确块` / `下层` 兼容题目字典 `p`（支持块级 `墙口配额` 与 `forbid_bridge_cells`）。"""
    qn = normalize_contract(q)
    w_root, h_root = qn["根框"]
    x0, y0, w, h = qn["框"]

    boxes_p = []
    for b in qn["成品箱"]:
        cnt = Counter((str(it), int(rt)) for it, rt in b["带"])
        boxes_p.append(
            {
                "收货": [
                    {"货": it, "速": rt, "数": n}
                    for (it, rt), n in sorted(cnt.items())
                ]
            }
        )

    from .spec import extract_wall_ore_quota

    quota_norm = extract_wall_ore_quota(qn)
    legacy_q = "版本" in q
    walls_p = []
    extra_idle_wall_reserves: list[list[int]] = []
    for wp in q.get("墙口") or []:
        side = str(wp["边"])
        raw_start = int(wp["起"])
        is_legacy = legacy_q or ("数" in wp)
        if is_legacy:
            local_start = raw_start
            num = int(wp.get("数", 1))
        else:
            local_start = (raw_start - y0) if side == "左" else (raw_start - x0)
            num = 1
        raw_ore = wp.get("矿")
        if quota_norm is not None:
            # 块级墙口配额模式：保留全部候选几何槽位交由 model.py / network.py 自由择优赋矿，名义矿种保 schema 兼容
            nom_ore = str(raw_ore) if raw_ore in ORES else ORES[0]
            walls_p.append({"边": side, "起": local_start, "数": num, "矿": nom_ore})
        elif raw_ore in ORES:
            walls_p.append({"边": side, "起": local_start, "数": num, "矿": str(raw_ore)})
        else:
            # 非配额模式下的空墙口槽直接转为框内禁放区
            g_start = (y0 + local_start) if is_legacy and side == "左" else ((x0 + local_start) if is_legacy else raw_start)
            extra_idle_wall_reserves.append(
                list(wall_port_rect({"边": side, "起": g_start}, (w_root, h_root)))
            )

    core_p = None
    if qn.get("核心") is not None:
        c = qn["核心"]
        ores_p = []
        for sd, ore, num in parse_core_ores(c.get("出矿", [])):
            row: dict[str, Any] = {"矿": ore, "数": num}
            if sd:
                row["边"] = sd
            ores_p.append(row)
        sink_cnt = Counter(parse_core_sinks(c.get("收货", [])))
        sinks_p = [
            {"货": it, "速": rt, "数": cnt}
            for (it, rt), cnt in sorted(sink_cnt.items())
        ]
        core_p = {
            "位置": list(c["左上"]),
            "出矿轴": c["取货轴"],
            "出矿": ores_p,
            "收货": sinks_p,
        }

    pins_p = []
    for pin in qn["过界带"]:
        side = pin["边"]
        axis0 = y0 if side in ("左", "右") else x0
        glo, ghi = pin["段"]
        lseg = [glo - axis0, ghi - axis0]
        row_p: dict[str, Any] = {
            "id": int(pin["id"]),
            "边": side,
            "向": pin["向"],
            "货": pin["货"],
            "速": int(pin["速"]),
            "段": [glo, ghi],
            "局段": lseg,
        }
        if pin.get("格") is not None:
            row_p["格"] = int(pin["格"]) - axis0
        pins_p.append(row_p)

    br_copy = copy.deepcopy(qn["边界规则"])
    if "forbid_bridge_cells" in (q.get("边界规则") or {}):
        br_copy["forbid_bridge_cells"] = [
            [int(c[0]), int(c[1])]
            for c in (q["边界规则"].get("forbid_bridge_cells") or [])
        ]

    p: dict[str, Any] = {
        "版本": 1,
        "根框": [w_root, h_root],
        "框": [x0, y0, w, h],
        "规格": dict(qn["规格"]),
        "过界带": pins_p,
        "供电": copy.deepcopy(qn["供电"]),
        "边界规则": br_copy,
    }
    if quota_norm is not None:
        p["边界规则"]["墙口配额"] = dict(quota_norm)
    if walls_p:
        p["墙口"] = walls_p
    if core_p is not None:
        p["核心"] = core_p
    all_reserves = list(copy.deepcopy(qn["空地"])) + extra_idle_wall_reserves
    if all_reserves:
        p["空地"] = all_reserves
    if boxes_p:
        p["成品箱"] = boxes_p
    return p


def _unit_footprint_and_ports(
    piece: dict[str, Any], unit_idx: int
) -> tuple[str, tuple[int, int, int, int], list[tuple[tuple[int, int], str, bool, int]]]:
    """按 `规则模拟器/src/site/geometry.rs` 真几何计算单个施工摆件的占格矩形与全部物理端口。"""
    kind = piece["种类"]
    k0 = kind[0] if isinstance(kind, list) else str(kind)
    px, py = int(piece["位置"][0]), int(piece["位置"][1])
    base_gid = unit_idx * 8
    ports: list[tuple[tuple[int, int], str, bool, int]] = []

    if k0 == "供电桩":
        pw, ph = UNIT_SIZES["供电桩"]
        return "供电桩", (px, py, pw, ph), ports
    if k0 == "传送带":
        in_sd, out_sd = str(kind[1]), str(kind[2])
        ports.append(((px, py), in_sd, False, base_gid))
        ports.append(((px, py), out_sd, True, base_gid))
        return "传送带", (px, py, 1, 1), ports
    if k0 == "桥接器":
        for d_idx, sd in enumerate(SIDES):
            opp = OPPOSITE_SIDE[sd]
            ports.append(((px, py), sd, False, base_gid + d_idx))
            ports.append(((px, py), opp, True, base_gid + d_idx))
        return "桥接器", (px, py, 1, 1), ports
    if k0 == "分流器":
        in_sd = str(kind[1])
        ports.append(((px, py), in_sd, False, base_gid))
        for sd in SIDES:
            if sd != in_sd:
                ports.append(((px, py), sd, True, base_gid))
        return "分流器", (px, py, 1, 1), ports
    if k0 == "汇流器":
        out_sd = str(kind[1])
        ports.append(((px, py), out_sd, True, base_gid))
        for sd in SIDES:
            if sd != out_sd:
                ports.append(((px, py), sd, False, base_gid))
        return "汇流器", (px, py, 1, 1), ports
    if k0 == "物品准入口":
        out_sd = str(kind[1])
        ports.append(((px, py), OPPOSITE_SIDE[out_sd], False, base_gid))
        ports.append(((px, py), out_sd, True, base_gid))
        return "物品准入口", (px, py, 1, 1), ports
    if k0 == "仓库取货口":
        out_sd = str(kind[1])
        if out_sd in ("左", "右"):
            rect = (px, py, 1, 3)
            c_mouth = (px, py + 1)
        else:
            rect = (px, py, 3, 1)
            c_mouth = (px + 1, py)
        ports.append((c_mouth, out_sd, True, base_gid))
        return "仓库取货口", rect, ports
    if k0 == "协议核心":
        axis = str(kind[1])
        cw, ch = UNIT_SIZES["协议核心"]
        cports = core_port_cells((px, py), axis)
        for sd, _, c_cell, _ in cports["出矿"]:
            ports.append((c_cell, sd, True, base_gid))
        for sd, _, c_cell, _ in cports["收货"]:
            ports.append((c_cell, sd, False, base_gid))
        return "协议核心", (px, py, cw, ch), ports
    if k0 in ("制造", "协议储存箱"):
        if k0 == "制造":
            mk = str(kind[1])
            out_sd = str(kind[2])
        else:
            mk = "协议储存箱"
            out_sd = str(kind[1])
        bw, bh = UNIT_SIZES[mk]
        d_idx = SIDES.index(out_sd)
        w, h = (bh, bw) if d_idx % 2 == 1 else (bw, bh)
        rect = (px, py, w, h)
        in_sd = OPPOSITE_SIDE[out_sd]
        for sd, is_out in ((out_sd, True), (in_sd, False)):
            span = h if sd in ("左", "右") else w
            base_coord = py if sd in ("左", "右") else px
            for off in range(span):
                c_pt = boundary_cell(rect, sd, base_coord + off)
                ports.append((c_pt, sd, is_out, base_gid))
        return mk, rect, ports
    raise ValueError(f"未知施工摆件种类: {piece}")


def _build_leaf_witness(
    q_norm: dict[str, Any],
    p_block: dict[str, Any],
    bodies: list[dict[str, Any]],
    raw_nets: list[tuple[int, int, str, int, list[tuple[int, int]]]],
    engine: str,
) -> LeafWitness:
    """将底层 `bodies` 与 `raw_nets` 组装为统一 `LeafWitness`（无任何框外试箱）。"""
    w_root, h_root = q_norm["根框"]
    x0, y0, _, _ = q_norm["框"]
    frame_cells = _rect_cells_set(q_norm["框"])
    prefix = f"块{x0},{y0}/"
    core_name = prefix + "核心"
    power_mode = q_norm["供电"]["mode"]
    fixed_poles = (
        []
        if power_mode == "relaxed_ignore"
        else [(int(a), int(b)) for a, b in q_norm["供电"].get("fixed_poles", [])]
    )
    fixed_set = set(fixed_poles)

    construction: list[dict[str, Any]] = []
    opening: list[list[Any]] = []
    tracks: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)

    new_poles: list[tuple[int, int]] = []
    seen_poles: set[tuple[int, int]] = set()
    for px, py in fixed_poles:
        if (px, py) not in seen_poles:
            seen_poles.add((px, py))
            construction.append(
                {"种类": ["供电桩"], "名": f"定桩{px},{py}", "位置": [px, py]}
            )

    named_bodies: list[dict[str, Any]] = []
    for u in bodies:
        u_copy = dict(u)
        if not u_copy.get("active", True):
            named_bodies.append(u_copy)
            continue
        k = u_copy["kind"]
        raw_name = str(u_copy.get("name", k))
        full_name = raw_name if raw_name.startswith(prefix) else (prefix + raw_name)
        u_copy["full_name"] = core_name if k in ("协议核心", "核口") else full_name
        named_bodies.append(u_copy)

        if k in ("边口", "禁放区"):
            continue
        if k == "核口":
            if u_copy.get("output"):
                opening.append(
                    [
                        "指向",
                        core_name,
                        f"{u_copy['side']} {list(CORE_OUTLET_OFFSETS).index(int(u_copy['offset'])) + 1}",
                        u_copy["item"],
                    ]
                )
            continue
        if k == "供电桩":
            pt = (int(u_copy["x"]), int(u_copy["y"]))
            if pt not in fixed_set and pt not in seen_poles:
                new_poles.append(pt)
                seen_poles.add(pt)
                construction.append(
                    {"种类": ["供电桩"], "名": f"桩{pt[0]},{pt[1]}", "位置": [pt[0], pt[1]]}
                )
            continue

        side = SIDES[int(u_copy["d"])]
        pos = [int(u_copy["x"]), int(u_copy["y"])]
        if k == "协议核心":
            kind = ["协议核心", u_copy["axis"]]
            full_name = core_name
        elif k == "仓库取货口":
            ore_item = u_copy.get("item")
            if ore_item in (None, ""):
                # 墙口配额模式下未启用的闲置墙口槽位不落施工件
                continue
            kind = ["仓库取货口", side]
            opening.append(["指向", full_name, 1, str(ore_item)])
        elif k == "分流器":
            kind = ["分流器", SIDES[(int(u_copy["d"]) + 2) % 4]]
        elif "spec" in u_copy:
            spec = SPECS[u_copy["spec"]]
            kind = ["制造", k, side]
            if "投种" in spec:
                opening.append(["放货", full_name, *spec["投种"]])
        else:
            kind = [k, side]
        construction.append({"种类": kind, "名": full_name, "位置": pos})

    for a, b, item, rate, path in raw_nets:
        pts = [(int(c[0]), int(c[1])) for c in path]
        for prior, pos, nxt in zip(pts, pts[1:], pts[2:]):
            in_d = SIDES.index(_direction_name(pos, prior))
            out_d = SIDES.index(_direction_name(pos, nxt))
            tracks[pos].append((in_d, out_d))

    track_kind_at: dict[tuple[int, int], str] = {}
    for pos, arcs in sorted(tracks.items()):
        if len(arcs) == 1:
            a_d, b_d = arcs[0]
            kind = ["传送带", SIDES[a_d], SIDES[b_d]]
            track_kind_at[pos] = "传送带"
        else:
            kind = ["桥接器", "上"]
            track_kind_at[pos] = "桥接器"
        construction.append({"种类": kind, "位置": [pos[0], pos[1]]})

    occupied_in_frame: set[tuple[int, int]] = set()
    unit_kind_at_cell: dict[tuple[int, int], str] = {}
    all_ports_in_frame: list[tuple[tuple[int, int], str, bool, str]] = []
    for idx_p, piece in enumerate(construction):
        ukind, urect, uports = _unit_footprint_and_ports(piece, idx_p)
        ucells = _rect_cells_set(urect)
        in_box = ucells & frame_cells
        occupied_in_frame |= in_box
        for c_pt in in_box:
            unit_kind_at_cell[c_pt] = ukind
        for c_pt, sd, is_out, _ in uports:
            if c_pt in frame_cells:
                all_ports_in_frame.append((c_pt, sd, is_out, ukind))

    pins_by_idx: dict[int, dict[str, Any]] = {}
    nets_out: list[dict[str, Any]] = []
    declared_faces: set[tuple[tuple[int, int], str, bool]] = set()

    for a, b, item, rate, path in raw_nets:
        pts = [(int(c[0]), int(c[1])) for c in path]
        ua, ub = named_bodies[a], named_bodies[b]
        nets_out.append(
            {
                "从": ua.get("full_name", ua.get("name", "")),
                "到": ub.get("full_name", ub.get("name", "")),
                "货": str(item),
                "速": int(rate),
                "路径": [[c[0], c[1]] for c in pts],
            }
        )
        for u_end, inner, outer, io in (
            (ua, pts[1], pts[0], "进"),
            (ub, pts[-2], pts[-1], "出"),
        ):
            if not u_end.get("virtual"):
                continue
            p_idx = int(u_end["pin"])
            req = q_norm["过界带"][p_idx]
            side = str(req["边"])
            coord = inner[1] if side in ("左", "右") else inner[0]
            cell_kind = unit_kind_at_cell.get(inner, track_kind_at.get(inner, "传送带"))
            is_nontrans = cell_kind not in TRANSPORT_KINDS
            is_bridge = cell_kind == "桥接器"
            declared_faces.add((inner, side, io == "出"))
            pins_by_idx[p_idx] = {
                "id": int(req["id"]),
                "index": p_idx,
                "边": side,
                "向": io,
                "货": str(item),
                "速": int(rate),
                "口坐标": int(coord),
                "位置": [inner[0], inner[1]],
                "外邻格": [outer[0], outer[1]],
                "本侧件": cell_kind,
                "非运输顶线": is_nontrans,
                "桥顶线": is_bridge,
            }

    ordered_pins = [pins_by_idx[i] for i in range(len(q_norm["过界带"]))]

    exposed_ports: list[dict[str, Any]] = []
    for c_pt, sd, is_out, ukind in all_ports_in_frame:
        nb = step_cell(c_pt, sd)
        if nb not in frame_cells and 0 <= nb[0] < w_root and 0 <= nb[1] < h_root:
            exposed_ports.append(
                {
                    "格": [c_pt[0], c_pt[1]],
                    "外邻格": [nb[0], nb[1]],
                    "边": sd,
                    "出": bool(is_out),
                    "种类": ukind,
                    "已申报": (c_pt, sd, bool(is_out)) in declared_faces,
                }
            )

    all_poles = sorted(seen_poles)
    return LeafWitness(
        manifest={"版本": 1, "施工": construction, "开局": opening},
        pins=ordered_pins,
        poles=all_poles,
        new_poles=sorted(new_poles),
        occupied_cells=occupied_in_frame,
        exposed_ports=exposed_ports,
        nets=nets_out,
        bodies=bodies,
        engine=engine,
    )


def verify_leaf_contract_in_memory(
    q: dict[str, Any], witness: LeafWitness | dict[str, Any]
) -> dict[str, Any]:
    """纯内存单块契约核验器（0 框外 3x3 试箱，支持块级 `墙口配额` 与局部 `forbid_bridge_cells`）。"""
    qn = normalize_contract(q)
    if "墙口配额" in q and "墙口配额" not in qn:
        qn["墙口配额"] = copy.deepcopy(q["墙口配额"])
    if "forbid_bridge_cells" in (q.get("边界规则") or {}):
        qn["边界规则"]["forbid_bridge_cells"] = [
            [int(c[0]), int(c[1])]
            for c in (q["边界规则"].get("forbid_bridge_cells") or [])
        ]
    _validate_contract_allow_tight_geom(qn)

    if isinstance(witness, dict):
        manifest = witness["manifest"]
        pins = witness["pins"]
        nets = witness["nets"]
    else:
        manifest = witness.manifest
        pins = witness.pins
        nets = witness.nets

    w_root, h_root = qn["根框"]
    x0, y0, w, h = qn["框"]
    frame = (x0, y0, w, h)
    frame_cells = _rect_cells_set(frame)
    reserved_cells = {
        pt for r in qn["空地"] for pt in _rect_cells_set(r)
    }

    pwr = qn["供电"]
    pmode = pwr["mode"]
    fixed_poles = {(int(a), int(b)) for a, b in pwr["fixed_poles"]}
    forbidden_poles = {(int(a), int(b)) for a, b in pwr["forbidden_poles"]}

    br = qn["边界规则"]
    direct_mode = br["direct_mode"]
    allow_bridge = br["allow_boundary_bridge"]
    half_three = br["half_leaf_three_way"]
    forbid_mouths = {
        ((int(gx), int(gy)), str(sd)) for gx, gy, sd in br["forbid_mouth_cells"]
    }
    forbid_bridges = {
        (int(c[0]), int(c[1])) for c in (br.get("forbid_bridge_cells") or [])
    }

    global_occupied: dict[tuple[int, int], int] = {}
    unit_meta: list[dict[str, Any]] = []
    name_to_idx: dict[str, int] = {}
    poles_placed: list[tuple[int, int]] = []
    ports_map: dict[tuple[tuple[int, int], str, bool], tuple[int, int, str]] = {}

    for u_idx, piece in enumerate(manifest.get("施工") or []):
        ukind, urect, uports = _unit_footprint_and_ports(piece, u_idx)
        ux, uy, uw, uh = urect
        if ux < 0 or uy < 0 or ux + uw > w_root or uy + uh > h_root:
            raise ValueError(f"摆件越出根框: {piece}")
        if ukind == "桥接器" and (ux, uy) in forbid_bridges:
            raise ValueError(f"桥接器违反 forbid_bridge_cells: {(ux, uy)}")
        ucells = _rect_cells_set(urect)
        if ucells & reserved_cells:
            raise ValueError(f"摆件侵入保留空地: {piece}")
        for c_pt in ucells:
            if c_pt in global_occupied:
                raise ValueError(f"摆件占格重叠于 {c_pt}: {piece}")
            global_occupied[c_pt] = u_idx

        if ukind == "供电桩":
            pt = (ux, uy)
            if pmode == "self_contained" and not (ucells <= frame_cells):
                raise ValueError(f"self_contained 模式下供电桩越出子块框: {pt}")
            if pt not in fixed_poles and pt in forbidden_poles:
                raise ValueError(f"选用了 forbidden_poles 禁选桩位: {pt}")
            poles_placed.append(pt)
        else:
            if not (ucells <= frame_cells):
                raise ValueError(f"非供电桩摆件越出子块框 {frame}: {piece}")

        uname = piece.get("名")
        if uname is not None:
            if uname in name_to_idx:
                raise ValueError(f"施工清单存在重名摆件: {uname}")
            name_to_idx[str(uname)] = u_idx

        unit_meta.append(
            {
                "idx": u_idx,
                "kind": ukind,
                "raw_kind": piece["种类"],
                "name": uname,
                "rect": urect,
                "cells": ucells,
            }
        )
        for c_pt, sd, is_out, gid in uports:
            ports_map[c_pt, sd, is_out] = (u_idx, gid, ukind)

    if pmode != "relaxed_ignore":
        for fp in fixed_poles:
            if fp not in poles_placed:
                raise ValueError(f"fixed_poles {fp} 未出现在施工清单中")

    if pmode != "relaxed_ignore":
        for um in unit_meta:
            rk = um["raw_kind"]
            k0 = rk[0] if isinstance(rk, list) else str(rk)
            if k0 in ("制造", "协议储存箱"):
                ux, uy, uw, uh = um["rect"]
                if not any(
                    _pole_covers_unit_rect(p_xy, (ux, uy, uw, uh))
                    for p_xy in poles_placed
                ):
                    raise ValueError(f"需电设备缺电: {um['name']} @ {um['rect']}")

    point_cfg: dict[tuple[str, Any], str] = {}
    seed_cfg: dict[str, tuple[str, int]] = {}
    for act in manifest.get("开局") or []:
        if act[0] == "指向":
            point_cfg[str(act[1]), act[2]] = str(act[3])
        elif act[0] == "放货":
            seed_cfg[str(act[1])] = (str(act[2]), int(act[3]))

    from .spec import extract_wall_ore_quota

    placed_walls = [um for um in unit_meta if um["kind"] == "仓库取货口"]
    wall_quota = extract_wall_ore_quota(qn)
    if isinstance(wall_quota, dict):
        slot_cap: Counter[tuple[tuple[int, int], str]] = Counter()
        for wp in qn["墙口"]:
            s_key = (
                tuple(wall_port_rect(wp, (w_root, h_root))[:2]),
                OPPOSITE_SIDE[wp["边"]],
            )
            slot_cap[s_key] += 1
        used_slots: Counter[tuple[tuple[int, int], str]] = Counter()
        actual_ore_counts: Counter[str] = Counter()
        for um in placed_walls:
            s_key = ((um["rect"][0], um["rect"][1]), str(um["raw_kind"][1]))
            used_slots[s_key] += 1
            if used_slots[s_key] > slot_cap[s_key]:
                raise ValueError(f"墙口位置不在契约槽位中或重复占用: {s_key}")
            ore_val = point_cfg.get((str(um["name"]), 1), "")
            if ore_val not in ORES:
                raise ValueError(f"墙口指向矿种非法: {um['name']} -> {ore_val}")
            actual_ore_counts[ore_val] += 1
        want_ore_counts = Counter(
            {str(k): int(v) for k, v in wall_quota.items() if int(v) > 0}
        )
        if actual_ore_counts != want_ore_counts:
            raise ValueError(f"墙口配额不符: 实际={actual_ore_counts}, 期望={want_ore_counts}")
    else:
        expected_walls = Counter(
            (
                tuple(wall_port_rect(wp, (w_root, h_root))[:2]),
                OPPOSITE_SIDE[wp["边"]],
                wp["矿"],
            )
            for wp in qn["墙口"]
        )
        actual_walls = Counter(
            (
                (um["rect"][0], um["rect"][1]),
                str(um["raw_kind"][1]),
                point_cfg.get((str(um["name"]), 1), ""),
            )
            for um in placed_walls
        )
        if actual_walls != expected_walls:
            raise ValueError(f"墙口不符: 实际={actual_walls}, 期望={expected_walls}")

    placed_cores = [um for um in unit_meta if um["kind"] == "协议核心"]
    if len(placed_cores) != int("核心" in qn):
        raise ValueError("协议核心数量与契约不符")
    if placed_cores:
        c_exp = qn["核心"]
        c_um = placed_cores[0]
        if list(c_um["rect"][:2]) != c_exp["左上"] or str(c_um["raw_kind"][1]) != c_exp["取货轴"]:
            raise ValueError("协议核心位置或取货轴不符")

    placed_boxes = [um for um in unit_meta if um["kind"] == "协议储存箱"]
    if len(placed_boxes) != len(qn["成品箱"]):
        raise ValueError("协议储存箱数量与契约不符")

    internal_contacts: dict[tuple[tuple[int, int], tuple[int, int]], tuple[int, int]] = {}
    for (c_pt, sd, is_out), (u_idx, gid_out, ukind) in ports_map.items():
        if not is_out:
            continue
        nb = step_cell(c_pt, sd)
        opp = OPPOSITE_SIDE[sd]
        peer = ports_map.get((nb, opp, False))
        if peer is None:
            continue
        v_idx, gid_in, vkind = peer
        if u_idx == v_idx:
            continue
        if ukind in TRANSPORT_KINDS or vkind in TRANSPORT_KINDS:
            internal_contacts[c_pt, nb] = (gid_out, gid_in)

    if len(pins) != len(qn["过界带"]):
        raise ValueError(f"过界带 pins 数量不符: {len(pins)} != {len(qn['过界带'])}")

    declared_seam_ports: set[tuple[tuple[int, int], str, bool]] = set()
    pin_by_directed_edge: dict[tuple[tuple[int, int], tuple[int, int]], int] = {}
    seen_same_face: set[tuple[tuple[int, int], str]] = set()
    pole_cells_all = {
        pt for p_xy in poles_placed for pt in _pole_cells(p_xy)
    }

    for idx_pin, (req, pin) in enumerate(zip(qn["过界带"], pins)):
        side = req["边"]
        io = req["向"]
        coord = int(pin["口坐标"])
        lo, hi = req["段"]
        if not (lo <= coord <= hi):
            raise ValueError(f"过界带 {idx_pin} 口坐标 {coord} 超出段 [{lo}, {hi}]")
        if req["格"] is not None and coord != req["格"]:
            raise ValueError(f"过界带 {idx_pin} 口坐标 {coord} 未命中定格 {req['格']}")
        inner = boundary_cell(frame, side, coord)
        outer = step_cell(inner, side)
        if [inner[0], inner[1]] != list(pin["位置"]) or [outer[0], outer[1]] != list(pin["外邻格"]):
            raise ValueError(f"过界带 {idx_pin} 位置或外邻格坐标不一致: {pin}")
        if (inner, side) in seen_same_face:
            raise ValueError(f"同一边界格面重复绑定过界带: {(inner, side)}")
        seen_same_face.add((inner, side))
        if outer in pole_cells_all:
            raise ValueError(f"过界带 {idx_pin} 外邻格 {outer} 被供电桩堵死")
        is_out = io == "出"
        port_info = ports_map.get((inner, side, is_out))
        if port_info is None:
            raise ValueError(f"过界带 {idx_pin} 在边界格 {inner} 朝 {side} 无物理端口")
        _, _, ukind = port_info
        if ukind not in TRANSPORT_KINDS:
            if (is_out and direct_mode == "none") or ((not is_out) and direct_mode != "both"):
                raise ValueError(f"过界带 {idx_pin} 违反 direct_mode={direct_mode} 非运输顶线: {ukind}")
            if (inner, side) in forbid_mouths:
                raise ValueError(f"过界带 {idx_pin} 违反 forbid_mouth_cells 禁顶格: {(inner, side)}")
        declared_seam_ports.add((inner, side, is_out))
        directed = (inner, outer) if is_out else (outer, inner)
        pin_by_directed_edge[directed] = idx_pin

    for (c_pt, sd, is_out), (_, _, ukind) in ports_map.items():
        if ukind not in TRANSPORT_KINDS and (c_pt, sd) in forbid_mouths:
            raise ValueError(f"非运输设备端口违反 forbid_mouth_cells: {(c_pt, sd, ukind)}")
        if (
            ukind in ("分流器", "汇流器")
            and (c_pt, sd) in forbid_mouths
            and (c_pt, sd, is_out) not in declared_seam_ports
        ):
            raise ValueError(f"{ukind} 未申报悬空口违反 forbid_mouth_cells: {(c_pt, sd)}")
        nb = step_cell(c_pt, sd)
        if nb not in frame_cells and 0 <= nb[0] < w_root and 0 <= nb[1] < h_root:
            if ukind in TRANSPORT_KINDS and (c_pt, sd, is_out) not in declared_seam_ports:
                if (
                    ukind == "桥接器"
                    and allow_bridge
                    and (c_pt, sd, not is_out) in declared_seam_ports
                ):
                    continue
                if ukind in ("分流器", "汇流器"):
                    continue
                raise ValueError(
                    f"运输件 {ukind} 在公共边 {(c_pt, sd, is_out)} 暴露了未申报端口"
                )

    used_edges: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    active_gids: set[int] = set()
    touched_tracks: set[tuple[int, int]] = set()
    crossed_pins: Counter[int] = Counter()
    unit_flows: dict[tuple[int, str], Counter[tuple[str, int]]] = defaultdict(Counter)
    core_exports: Counter[tuple[str, str]] = Counter()

    for net in nets:
        item = str(net["货"])
        rate = int(net["速"])
        pts = [(int(c[0]), int(c[1])) for c in net["路径"]]
        if len(pts) < 2 or not (1 <= rate <= RATE_UNIT):
            raise ValueError(f"非法线路长度或速率: {net}")
        for u_pt, v_pt in zip(pts, pts[1:]):
            if (u_pt, v_pt) in used_edges:
                raise ValueError(f"有向路段被多条线重复使用: {u_pt} -> {v_pt}")
            used_edges.add((u_pt, v_pt))
            u_in = u_pt in frame_cells
            v_in = v_pt in frame_cells
            if u_in and v_in:
                if (u_pt, v_pt) not in internal_contacts:
                    raise ValueError(f"内部路段物理端口未接通: {u_pt} -> {v_pt}")
                gid_a, gid_b = internal_contacts[u_pt, v_pt]
                active_gids.add(gid_a)
                active_gids.add(gid_b)
            elif u_in != v_in:
                if (u_pt, v_pt) not in pin_by_directed_edge:
                    raise ValueError(f"跨界路段未对应已申报过界带: {u_pt} -> {v_pt}")
                p_idx = pin_by_directed_edge[u_pt, v_pt]
                req = qn["过界带"][p_idx]
                if (req["货"], req["速"]) != (item, rate):
                    raise ValueError(f"跨界路段货速与过界带 {p_idx} 不符")
                crossed_pins[p_idx] += 1
                inner = u_pt if u_in else v_pt
                sd = _direction_name(u_pt, v_pt) if u_in else _direction_name(inner, u_pt)
                _, gid_end, _ = ports_map[inner, sd, u_in]
                active_gids.add(gid_end)
            else:
                raise ValueError(f"线路包含完全在框外的路段: {u_pt} -> {v_pt}")

        for prev_pt, mid_pt, nxt_pt in zip(pts, pts[1:], pts[2:]):
            if mid_pt not in frame_cells:
                raise ValueError(f"线路中间格越出框外: {mid_pt}")
            u_idx = global_occupied.get(mid_pt)
            if u_idx is None or unit_meta[u_idx]["kind"] not in ("传送带", "桥接器", "物品准入口"):
                raise ValueError(f"线路中间格非直通运输件: {mid_pt}")
            in_sd = _direction_name(mid_pt, prev_pt)
            out_sd = _direction_name(mid_pt, nxt_pt)
            _, gid_in, _ = ports_map[mid_pt, in_sd, False]
            _, gid_out, _ = ports_map[mid_pt, out_sd, True]
            if gid_in != gid_out:
                raise ValueError(f"线路在桥接器 {mid_pt} 处发生非法窜轴转弯")
            touched_tracks.add(mid_pt)

        if pts[0] in frame_cells:
            u_idx = global_occupied[pts[0]]
            unit_flows[u_idx, "出货"][item, rate] += 1
            if unit_meta[u_idx]["kind"] == "协议核心":
                sd = _direction_name(pts[0], pts[1])
                cx, cy = qn["核心"]["左上"]
                off = (pts[0][1] - cy) if sd in ("左", "右") else (pts[0][0] - cx)
                slot_no = CORE_OUTLET_OFFSETS.index(off) + 1
                if point_cfg.get((str(unit_meta[u_idx]["name"]), f"{sd} {slot_no}")) != item or rate != RATE_UNIT:
                    raise ValueError(f"协议核心出矿口设定与线路不符: {pts[0]} {item}")
                core_exports[sd, item] += 1
        if pts[-1] in frame_cells:
            u_idx = global_occupied[pts[-1]]
            unit_flows[u_idx, "进货"][item, rate] += 1

    if crossed_pins != Counter(range(len(qn["过界带"]))):
        raise ValueError("存在未接通或重复接通的过界带")

    for (u_pt, v_pt), (gid_out, _) in internal_contacts.items():
        if (u_pt, v_pt) not in used_edges:
            u_idx = global_occupied[u_pt]
            if unit_meta[u_idx]["kind"] != "桥接器" or gid_out in active_gids:
                raise ValueError(f"存在计划外的额外活跃出货通道: {u_pt} -> {v_pt}")

    half_rate = RATE_UNIT // 2
    matched_specs: Counter[str] = Counter()
    for um in unit_meta:
        u_idx = um["idx"]
        uk = um["kind"]
        rk = um["raw_kind"]
        k0 = rk[0] if isinstance(rk, list) else str(rk)
        if k0 == "制造":
            in_flow = unit_flows[u_idx, "进货"]
            out_flow = unit_flows[u_idx, "出货"]
            seed_pair = seed_cfg.get(str(um["name"]))
            candidates = []
            for sname, srow in SPECS.items():
                if srow["机型"] != uk:
                    continue
                if ("投种" in srow) != (seed_pair is not None):
                    continue
                if "投种" in srow and tuple(srow["投种"]) != (seed_pair[0], seed_pair[1]):
                    continue
                want_in = Counter(
                    (str(it), int(q_r)) for it, _, qs in srow["进货"] for q_r in qs
                )
                if in_flow != want_in:
                    continue
                want_out = Counter(
                    (str(it), int(q_r)) for it, _, qs in srow["出货"] for q_r in qs
                )
                valid_outs = [want_out]
                if "半圈种植" in sname:
                    valid_outs.append(Counter({(str(srow["配方"]), half_rate): 2}))
                if half_three and sname == "砂叶半载粉碎":
                    valid_outs.append(Counter({("砂叶粉末", half_rate): 3}))
                if out_flow in valid_outs:
                    candidates.append(sname)
            if len(candidates) != 1:
                raise ValueError(
                    f"制造设备 {um['name']} 端口流量无法唯一匹配规格: in={in_flow}, out={out_flow}"
                )
            matched_specs[candidates[0]] += 1
        elif uk == "仓库取货口":
            ore = point_cfg.get((str(um["name"]), 1), "")
            if unit_flows[u_idx, "出货"] != Counter({(ore, RATE_UNIT): 1}):
                raise ValueError(f"墙口出矿线路不符: {um['name']}")
        elif uk in ("分流器", "汇流器"):
            in_f = unit_flows[u_idx, "进货"]
            out_f = unit_flows[u_idx, "出货"]
            items_in = {it for it, _ in in_f}
            items_out = {it for it, _ in out_f}
            if len(items_in) != 1 or items_in != items_out:
                raise ValueError(f"{uk} 货种不单一或不守恒: {um['name']}")
            tot_in = sum(rt * n for (_, rt), n in in_f.items())
            tot_out = sum(rt * n for (_, rt), n in out_f.items())
            if tot_in <= 0 or tot_in != tot_out:
                raise ValueError(f"{uk} 速率不守恒: {tot_in} != {tot_out}")
        elif uk in ("传送带", "桥接器", "物品准入口"):
            if (um["rect"][0], um["rect"][1]) not in touched_tracks:
                raise ValueError(f"存在未承载声明路线的孤立运输件: {um['rect'][:2]}")

    if matched_specs != Counter(qn["规格"]):
        raise ValueError(f"制造规格台数不匹配: 实际={dict(matched_specs)}, 期望={qn['规格']}")

    expected_boxes = sorted(
        sorted(Counter((str(it), int(rt)) for it, rt in b["带"]).items())
        for b in qn["成品箱"]
    )
    actual_boxes = sorted(
        sorted(unit_flows[um["idx"], "进货"].items()) for um in placed_boxes
    )
    if actual_boxes != expected_boxes:
        raise ValueError(f"成品箱收货不符: 实际={actual_boxes}, 期望={expected_boxes}")

    if placed_cores:
        c_um = placed_cores[0]
        c_exp = qn["核心"]
        want_sinks = Counter(parse_core_sinks(c_exp.get("收货", [])))
        if unit_flows[c_um["idx"], "进货"] != want_sinks:
            raise ValueError("协议核心收货流量不符")
        ore_reqs = parse_core_ores(c_exp.get("出矿", []))
        want_ore_totals = Counter()
        for _, ore, num in ore_reqs:
            want_ore_totals[ore] += num
        actual_ore_totals = Counter()
        for (_, ore), cnt in core_exports.items():
            actual_ore_totals[ore] += cnt
        if actual_ore_totals != want_ore_totals:
            raise ValueError("协议核心出矿总量不符")
        for sd, ore, num in ore_reqs:
            if sd is not None and core_exports[sd, ore] < num:
                raise ValueError(f"协议核心 {sd} 侧 {ore} 出矿数不足")

    occupied_in_box = {pt for pt in global_occupied if pt in frame_cells}
    return {
        "通过": True,
        "占用格": len(occupied_in_box),
        "运输格": len(touched_tracks),
        "供电桩数": len(poles_placed),
        "线路数": len(nets),
        "接口数": len(pins),
    }


def _clean_raw_nets_bfs(
    q_norm: dict[str, Any],
    p_block: dict[str, Any],
    bodies: list[dict[str, Any]],
    raw_nets: list[tuple[Any, ...]],
) -> list[tuple[Any, ...]]:
    """解码期 <1ms 保真几何净化：固定刚体/分汇流/桩与其他走带，内陆优先 BFS 最短路拉直蛇形绕圈走带。"""
    x0, y0, w, h = (int(v) for v in q_norm["框"])
    frame_cells = _rect_cells_set((x0, y0, w, h))
    reserved_cells = {pt for r in (q_norm.get("空地") or []) for pt in _rect_cells_set(r)}

    try:
        orig_wit = _build_leaf_witness(q_norm, p_block, bodies, raw_nets, engine="exact")
    except Exception:
        return raw_nets

    rigid_blocked: set[tuple[int, int]] = set(reserved_cells)
    for idx_u, piece in enumerate(orig_wit.manifest.get("施工") or []):
        k0 = piece["种类"][0] if isinstance(piece["种类"], list) else str(piece["种类"])
        if k0 in ("传送带", "桥接器"):
            continue
        _, urect, _ = _unit_footprint_and_ports(piece, idx_u)
        rigid_blocked |= _rect_cells_set(urect)

    cleaned = [list(rn) for rn in raw_nets]
    order = sorted(range(len(cleaned)), key=lambda idx: len(cleaned[idx][4]), reverse=True)
    for idx in order:
        _, _, _, _, path = cleaned[idx]
        pts = [(int(c[0]), int(c[1])) for c in path]
        if len(pts) <= 3:
            continue
        other_tracks: set[tuple[int, int]] = set()
        for j, rn_other in enumerate(cleaned):
            if j == idx:
                continue
            other_pts = [(int(c[0]), int(c[1])) for c in rn_other[4]]
            for mid in other_pts[1:-1]:
                other_tracks.add(mid)

        blocked = rigid_blocked | other_tracks
        start_pt = pts[0]
        end_pt = pts[-1]
        first_mid = pts[1]
        last_mid = pts[-2]
        if first_mid not in frame_cells or last_mid not in frame_cells:
            continue
        if first_mid in blocked or last_mid in blocked:
            continue
        if first_mid == last_mid:
            if start_pt != end_pt:
                cand_pts = [start_pt, first_mid, end_pt]
                if len(cand_pts) < len(pts):
                    cleaned[idx][4] = cand_pts
            continue

        q_bfs: deque[tuple[int, int]] = deque([first_mid])
        parent: dict[tuple[int, int], tuple[int, int] | None] = {first_mid: None}
        while q_bfs:
            u = q_bfs.popleft()
            if u == last_mid:
                break
            ux, uy = u
            nbs = [(ux + 1, uy), (ux - 1, uy), (ux, uy + 1), (ux, uy - 1)]
            nbs.sort(
                key=lambda pt: int(
                    pt[0] in (x0, x0 + w - 1) or pt[1] in (y0, y0 + h - 1)
                )
            )
            for v in nbs:
                if v not in frame_cells or v in blocked or v in parent:
                    continue
                parent[v] = u
                q_bfs.append(v)

        if last_mid in parent:
            rev_mid: list[tuple[int, int]] = []
            cur: tuple[int, int] | None = last_mid
            while cur is not None:
                rev_mid.append(cur)
                cur = parent[cur]
            new_pts = [start_pt, *reversed(rev_mid), end_pt]
            if len(new_pts) < len(pts):
                cleaned[idx][4] = new_pts

    out_tuples = [tuple(rn) for rn in cleaned]
    try:
        cand_wit = _build_leaf_witness(q_norm, p_block, bodies, out_tuples, engine="exact")
        verify_leaf_contract_in_memory(q_norm, cand_wit)
        return out_tuples
    except Exception:
        return raw_nets


def _relocate_exterior_poles_to_free_interior(
    q_norm: dict[str, Any],
    wit: LeafWitness,
    *,
    budget_s: float | None = None,
) -> LeafWitness:
    """解码期 <1ms 保真几何净化：按精确上界词典序权 `1 / (P_ub+1) / (P_ub+1)^2` 将框外或禁位桩迁回框内空闲 `2x2` 格。"""
    pmode = q_norm["供电"]["mode"]
    if pmode == "relaxed_ignore":
        return wit
    x0, y0, w, h = (int(v) for v in q_norm["框"])
    pw, ph = UNIT_SIZES["供电桩"]
    frame_cells = _rect_cells_set((x0, y0, w, h))
    forbid_poles = {(int(a), int(b)) for a, b in (q_norm["供电"].get("forbidden_poles") or [])}
    fixed_poles = {(int(a), int(b)) for a, b in (q_norm["供电"].get("fixed_poles") or [])}

    bad_or_ext = [
        (px, py)
        for px, py in wit.poles
        if (
            not (x0 <= px and px + pw <= x0 + w and y0 <= py and py + ph <= y0 + h)
            or ((px, py) in forbid_poles and (px, py) not in fixed_poles)
        )
    ]
    if not bad_or_ext:
        return wit

    unit_rects = _extract_powered_unit_rects(wit)
    if not unit_rects:
        return wit

    reserved_cells = {pt for r in (q_norm.get("空地") or []) for pt in _rect_cells_set(r)}
    own_pole_cells = set().union(*(_pole_cells(p) for p in wit.poles)) if wit.poles else set()
    non_pole_occ = set(wit.occupied_cells) - own_pole_cells
    pin_outer_cells = {
        (int(p["外邻格"][0]), int(p["外邻格"][1])) for p in (wit.pins or [])
    }

    # P_ub = len(unit_rects) 为非冗余选桩数的精确数学上界：
    # w_in = 1, w_straddle = P_ub + 1, w_out = (P_ub + 1)^2 保证严格词典序 dominance（0 拍脑袋常数）
    p_ub = len(unit_rects)
    w_in = 1
    w_straddle = p_ub + 1
    w_out = (p_ub + 1) * (p_ub + 1)

    cand_poles: dict[tuple[int, int], int] = {}
    for px in range(x0, x0 + w - pw + 1):
        for py in range(y0, y0 + h - ph + 1):
            if (px, py) in forbid_poles and (px, py) not in fixed_poles:
                continue
            pc = _pole_cells((px, py))
            if pc & (non_pole_occ | reserved_cells | pin_outer_cells):
                continue
            if (px, py) in fixed_poles or any(_pole_covers_unit_rect((px, py), ur) for ur in unit_rects):
                cand_poles[(px, py)] = 0 if (px, py) in fixed_poles else w_in

    if pmode in ("relaxed_shared_pool", "outside_strip", "fixed_shared"):
        for px, py in wit.poles:
            if (px, py) not in cand_poles and ((px, py) in fixed_poles or (px, py) not in forbid_poles):
                pc = _pole_cells((px, py))
                if pc & (non_pole_occ | reserved_cells | pin_outer_cells):
                    continue
                in_cnt = len(pc & frame_cells)
                cand_poles[(px, py)] = (
                    0 if (px, py) in fixed_poles else (w_straddle if in_cnt > 0 else w_out)
                )

    for fp in fixed_poles:
        if fp not in cand_poles:
            cand_poles[fp] = 0

    cands = sorted(cand_poles.keys())
    model = cp.CpModel()
    pv = {p: model.new_bool_var(f"ip_{p[0]}_{p[1]}") for p in cands}
    for fp in fixed_poles:
        if fp in pv:
            model.add(pv[fp] == 1)
    for i in range(len(cands)):
        c1 = _pole_cells(cands[i])
        for j in range(i + 1, len(cands)):
            if c1 & _pole_cells(cands[j]):
                model.add(pv[cands[i]] + pv[cands[j]] <= 1)
    for ur in unit_rects:
        cov = [pv[p] for p in cands if _pole_covers_unit_rect(p, ur)]
        if not cov:
            return wit
        model.add(sum(cov) >= 1)
    model.minimize(sum(cand_poles[p] * pv[p] for p in cands))
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    if budget_s is not None:
        s.parameters.max_time_in_seconds = max(0.01, float(budget_s))
    if s.solve(model) not in (cp.OPTIMAL, cp.FEASIBLE):
        return wit
    new_poles_all = sorted(p for p in cands if s.value(pv[p]))
    if set(new_poles_all) == set(wit.poles):
        return wit

    new_cons = [
        copy.deepcopy(r)
        for r in (wit.manifest.get("施工") or [])
        if (r["种类"][0] if isinstance(r["种类"], list) else str(r["种类"])) != "供电桩"
    ]
    new_occ = set(non_pole_occ)
    for px, py in new_poles_all:
        pname = f"定桩{px},{py}" if (px, py) in fixed_poles else f"桩{px},{py}"
        new_cons.append({"种类": ["供电桩"], "名": pname, "位置": [px, py]})
        new_occ |= (_pole_cells((px, py)) & frame_cells)
    new_wit = LeafWitness(
        manifest={"版本": 1, "施工": new_cons, "开局": copy.deepcopy(wit.manifest.get("开局") or [])},
        pins=copy.deepcopy(wit.pins),
        poles=new_poles_all,
        new_poles=[p for p in new_poles_all if p not in fixed_poles],
        occupied_cells=new_occ,
        exposed_ports=copy.deepcopy(wit.exposed_ports),
        nets=copy.deepcopy(wit.nets),
        bodies=copy.deepcopy(wit.bodies),
        engine=wit.engine,
        witness_id=wit.witness_id,
    )
    try:
        verify_leaf_contract_in_memory(q_norm, new_wit)
        return new_wit
    except Exception:
        return wit


def _terminate_popen_safely(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=0.1)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=0.1)
        except Exception:
            pass


def _prepare_lower_problem_for_trial(p_block: dict[str, Any], seed: int) -> dict[str, Any]:
    """为 C++ `下层` 预处理固定跨缝桩占格与块级墙口配额回退映射。"""
    p_use = copy.deepcopy(p_block)
    x0, y0, w, h = (int(v) for v in p_use["框"])
    frame_cells = _rect_cells_set((x0, y0, w, h))

    # 若含 fixed_poles，将其落入框内的占格转入 `空地` 禁放区，防止 C++ router 机器/走带撞固定桩
    fixed_poles = (p_use.get("供电") or {}).get("fixed_poles") or []
    if fixed_poles and (p_use.get("供电") or {}).get("mode") != "relaxed_ignore":
        reserves = list(p_use.get("空地") or [])
        for px, py in fixed_poles:
            for gx, gy in sorted(_pole_cells((int(px), int(py))) & frame_cells):
                reserves.append([gx, gy, 1, 1])
        p_use["空地"] = reserves

    # 若墙口项未绑定具体矿种且 `network.py` 尚未原生处理 `墙口配额`，按配额确定性轮转绑定激活槽位
    walls = p_use.get("墙口") or []
    quota = p_use.get("墙口配额")
    if isinstance(quota, dict) and any(w_row.get("矿") not in ORES for w_row in walls):
        net_src = (_LOWER_SRC / "network.py")
        net_supports_quota = net_src.is_file() and ("墙口配额" in net_src.read_text(encoding="utf-8", errors="ignore"))
        if not net_supports_quota:
            ore_tokens: list[str] = []
            for ore_name in ORES:
                ore_tokens.extend([ore_name] * max(0, int(quota.get(ore_name, 0))))
            n_w = len(walls)
            shift = seed % max(1, n_w)
            active_walls = []
            reserves = list(p_use.get("空地") or [])
            for idx_w in range(n_w):
                w_item = dict(walls[(idx_w + shift) % n_w])
                if len(active_walls) < len(ore_tokens):
                    w_item["矿"] = ore_tokens[len(active_walls)]
                    active_walls.append(w_item)
                else:
                    # 闲置墙口槽位不发射矿流
                    pass
            p_use["墙口"] = active_walls
    return p_use


def _try_heuristic_lower(
    q_norm: dict[str, Any],
    p_block: dict[str, Any],
    budget_s: float,
    max_witnesses: int,
    *,
    workers: int = 1,
    base_seed: int = 17,
    per_seed_cap_s: float | None = None,
) -> list[LeafWitness]:
    """调用原生 C++ `router.cpp` 抢正例见证（支持 `forbidden_poles / forbid_mouth_cells / forbid_bridge_cells` 净化过滤，超时/失败 0 假割）。"""
    pmode = q_norm["供电"]["mode"]

    if str(_LOWER_SRC) not in sys.path:
        sys.path.insert(0, str(_LOWER_SRC))
    from placement import positions  # type: ignore
    from network import network, save_state, solution  # type: ignore

    build_dir = Path(
        os.environ.get("LOWER_BUILD_DIR", Path.home() / "zmd-work/build/下层")
    )
    router_bin = build_dir / "bin/router"
    if not router_bin.is_file():
        subprocess.run([str(_LOWER_DIR / "编译")], check=True, capture_output=True)
    if not router_bin.is_file():
        return []

    tmp_base = safe_tmpdir()
    eff_budget = float(budget_s)
    if eff_budget <= 0.0:
        return []
    deadline = monotonic() + eff_budget
    par_lanes = max(1, int(workers))
    want_w = max(1, int(max_witnesses))

    witnesses: list[LeafWitness] = []
    seen_pin_sigs: set[tuple[int, ...]] = set()
    x0, y0, w, h = p_block["框"]
    has_mouth_forbids = bool(q_norm["边界规则"].get("forbid_mouth_cells"))

    base_env = dict(
        os.environ,
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        NUMEXPR_NUM_THREADS="1",
        REAL_REPAIR="1",
        REAL_DIRECT_MODE=q_norm["边界规则"]["direct_mode"],
        REAL_BOUNDARY_BRIDGE=(
            "1" if q_norm["边界规则"]["allow_boundary_bridge"] else "0"
        ),
    )
    if pmode in ("relaxed_ignore", "fixed_shared"):
        base_env["REAL_IGNORE_POWER"] = "1"

    with tempfile.TemporaryDirectory(prefix="leaf-heur-", dir=str(tmp_base)) as td:
        tdir = Path(td)
        active: list[dict[str, Any]] = []
        trial_idx = 0

        def _launch_one() -> bool:
            nonlocal trial_idx
            while monotonic() < deadline:
                cur_trial = trial_idx
                trial_idx += 1
                seed = int(base_seed + 101 * cur_trial)
                rem_now = deadline - monotonic()
                if rem_now <= 0.0:
                    return False
                p_trial = _prepare_lower_problem_for_trial(p_block, seed)
                try:
                    units, nets, fixed = network(p_trial, False, seed, (seed + cur_trial) % 2)
                    positions(
                        {"plot": [x0, y0, x0 + w - 1, y0 + h - 1]},
                        units,
                        nets,
                        fixed,
                        seed,
                        rem_now / _HEUR_PIPELINE_STAGES,
                    )
                except Exception:
                    continue
                rem_after = deadline - monotonic()
                if rem_after <= 0.0:
                    return False
                start_file = tdir / f"start_{cur_trial}_{seed}"
                prefix_file = tdir / f"fit_{cur_trial}_{seed}"
                best_file = tdir / f"fit_{cur_trial}_{seed}.best.state"
                err_file = tdir / f"fit_{cur_trial}_{seed}.stderr"
                best_file.unlink(missing_ok=True)
                mats = save_state(start_file, p_trial, units, nets)

                left_w = max(1, want_w - len(witnesses))
                default_cap = rem_after / float(left_w)
                run_s = (
                    min(float(per_seed_cap_s), rem_after)
                    if (per_seed_cap_s is not None and per_seed_cap_s > 0.0)
                    else default_cap
                )
                if run_s <= 0.0:
                    return False
                router_restarts = _ROUTER_RESTARTS_PER_TRIAL
                restart_s = run_s / router_restarts
                soft_flag = "1" if (cur_trial % router_restarts == 1) else "0"
                trial_env = dict(base_env)
                # 若存在局部 forbid_mouth_cells，交替尝试全退带 direct_mode="none" 以保证 0 禁顶口冲突
                if has_mouth_forbids and (cur_trial % _HEUR_PIPELINE_STAGES == 1):
                    trial_env["REAL_DIRECT_MODE"] = "none"
                try:
                    with open(err_file, "wb") as err_fh:
                        proc = subprocess.Popen(
                            [
                                str(router_bin),
                                str(start_file),
                                str(prefix_file),
                                str(seed),
                                str(round(max(0.01, run_s), 3)),
                                str(router_restarts),
                                str(round(max(0.01, restart_s), 3)),
                                "0",
                                soft_flag,
                                "fit",
                            ],
                            stdout=subprocess.DEVNULL,
                            stderr=err_fh,
                            env=trial_env,
                        )
                except Exception:
                    continue
                active.append(
                    {
                        "proc": proc,
                        "err_file": err_file,
                        "best_file": best_file,
                        "units": units,
                        "mats": mats,
                        "p_trial": p_trial,
                    }
                )
                return True
            return False

        try:
            for _ in range(par_lanes):
                if not _launch_one():
                    break

            while active and len(witnesses) < want_w:
                made_progress = False
                still_running: list[dict[str, Any]] = []
                for slot in active:
                    proc = slot["proc"]
                    rc = proc.poll()
                    if rc is None:
                        if monotonic() >= deadline:
                            _terminate_popen_safely(proc)
                            made_progress = True
                        else:
                            still_running.append(slot)
                        continue

                    made_progress = True
                    best_file: Path = slot["best_file"]
                    err_bytes = (
                        slot["err_file"].read_bytes()
                        if slot["err_file"].is_file()
                        else b""
                    )
                    if (
                        rc == 0
                        and best_file.is_file()
                        and re.search(rb"FEASIBLE [1-9]", err_bytes) is not None
                    ):
                        try:
                            bodies, paths = solution(
                                best_file, slot["p_trial"], slot["units"], slot["mats"]
                            )
                            if pmode in ("relaxed_ignore", "fixed_shared"):
                                bodies = [
                                    {**b, "active": False}
                                    if b.get("kind") == "供电桩"
                                    else b
                                    for b in bodies
                                ]
                            paths_clean = _clean_raw_nets_bfs(
                                q_norm, slot["p_trial"], bodies, paths
                            )
                            wit = _build_leaf_witness(
                                q_norm, slot["p_trial"], bodies, paths_clean, engine="heuristic"
                            )
                            wit = _relocate_exterior_poles_to_free_interior(
                                q_norm, wit, budget_s=max(0.01, deadline - monotonic())
                            )
                            verify_leaf_contract_in_memory(q_norm, wit)
                            sig = tuple(p["口坐标"] for p in wit.pins)
                            if sig not in seen_pin_sigs:
                                seen_pin_sigs.add(sig)
                                witnesses.append(wit)
                        except Exception:
                            pass

                active = still_running
                if len(witnesses) >= want_w or monotonic() >= deadline:
                    break
                while len(active) < par_lanes and monotonic() < deadline:
                    if not _launch_one():
                        break
                if active and not made_progress:
                    sleep(0.01)
        finally:
            for slot in active:
                _terminate_popen_safely(slot["proc"])

    return witnesses[:want_w]


def _solve_leaf_exact_inproc(
    qn: dict[str, Any],
    p_block: dict[str, Any],
    deadline: float,
    t0: float,
    *,
    max_witnesses: int,
    workers: int,
) -> LeafResult:
    """进程内零预扣精确 CP-SAT 求解（内置 `forbid_bridge_cells`、BFS 最短路拉直与框外桩词典序内迁）。"""
    pmode = qn["供电"]["mode"]
    dmode = qn["边界规则"]["direct_mode"]
    allow_bridge = qn["边界规则"]["allow_boundary_bridge"]
    forbid_bridge_cells = {
        (int(c[0]), int(c[1])) for c in (qn["边界规则"].get("forbid_bridge_cells") or [])
    }

    exact_model, exact_driver = _load_exact_engine()
    b = exact_model.Block(
        p_block,
        order=False,
        direct_mode=dmode,
        allow_boundary_bridge=allow_bridge,
        power_mode=pmode,
    )
    for bc in forbid_bridge_cells:
        if bc in b.bridge:
            b.m.add(b.bridge[bc] == 0)

    rem = deadline - monotonic()
    if rem <= 0.0:
        return LeafResult(
            status="UNKNOWN",
            witnesses=[],
            proven_infeasible=False,
            power_mode=pmode,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=round(monotonic() - t0, 4),
            engine="exact",
            stats={"cp_status": "UNKNOWN", "reason": "budget_exhausted_before_cp"},
        )

    n_workers = max(1, int(workers))
    max_w = max(1, int(max_witnesses))
    solver = cp.CpSolver()
    solver.parameters.num_workers = n_workers
    solver.parameters.max_time_in_seconds = rem
    st = solver.solve(b.m)

    if st == cp.INFEASIBLE:
        return LeafResult(
            status="INFEASIBLE",
            witnesses=[],
            proven_infeasible=True,
            power_mode=pmode,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=round(monotonic() - t0, 4),
            engine="exact",
            stats={
                "cp_status": "INFEASIBLE",
                "variables": len(b.m.proto.variables),
                "constraints": len(b.m.proto.constraints),
            },
        )

    if st not in (cp.OPTIMAL, cp.FEASIBLE):
        return LeafResult(
            status="UNKNOWN",
            witnesses=[],
            proven_infeasible=False,
            power_mode=pmode,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=round(monotonic() - t0, 4),
            engine="exact",
            stats={"cp_status": "UNKNOWN"},
        )

    bodies, raw_nets, _ = exact_driver.decode(b, solver, prune_poles=True)
    clean_nets = _clean_raw_nets_bfs(qn, p_block, bodies, raw_nets)
    wit0 = _build_leaf_witness(qn, p_block, bodies, clean_nets, engine="exact")
    wit0 = _relocate_exterior_poles_to_free_interior(
        qn, wit0, budget_s=max(0.01, deadline - monotonic())
    )
    verify_leaf_contract_in_memory(qn, wit0)

    witnesses: list[LeafWitness] = [wit0]
    seen_pin_sigs: set[tuple[int, ...]] = {tuple(int(p["口坐标"]) for p in wit0.pins)}
    has_flex_seams = any(
        int(r["段"][0]) < int(r["段"][1]) and r.get("格") is None for r in qn["过界带"]
    )

    while len(witnesses) < max_w and has_flex_seams and monotonic() < deadline:
        active_pin_vars = [v for _, _, _, _, _, v in b.pins if solver.value(v)]
        if not active_pin_vars:
            break
        b.m.add(sum(active_pin_vars) <= len(active_pin_vars) - 1)
        rem_loop = deadline - monotonic()
        if rem_loop <= 0.0:
            break
        left_slots = max(1, max_w - len(witnesses))
        s_next = cp.CpSolver()
        s_next.parameters.num_workers = n_workers
        s_next.parameters.max_time_in_seconds = rem_loop / float(left_slots)
        st_next = s_next.solve(b.m)
        if st_next not in (cp.OPTIMAL, cp.FEASIBLE):
            break
        solver = s_next
        bodies_n, raw_nets_n, _ = exact_driver.decode(b, solver, prune_poles=True)
        clean_nets_n = _clean_raw_nets_bfs(qn, p_block, bodies_n, raw_nets_n)
        wit_n = _build_leaf_witness(qn, p_block, bodies_n, clean_nets_n, engine="exact")
        wit_n = _relocate_exterior_poles_to_free_interior(
            qn, wit_n, budget_s=max(0.01, deadline - monotonic())
        )
        verify_leaf_contract_in_memory(qn, wit_n)
        sig_n = tuple(int(p["口坐标"]) for p in wit_n.pins)
        if sig_n not in seen_pin_sigs:
            seen_pin_sigs.add(sig_n)
            witnesses.append(wit_n)

    return LeafResult(
        status="FEASIBLE",
        witnesses=witnesses[:max_w],
        proven_infeasible=False,
        power_mode=pmode,
        direct_mode=dmode,
        allow_boundary_bridge=allow_bridge,
        elapsed_s=round(monotonic() - t0, 4),
        engine="exact",
        stats={"witness_count": len(witnesses), "winner": "exact_cp"},
    )


def _install_racer_pgrp_guard(expected_ppid: int, cores: list[int]) -> None:
    try:
        os.setpgrp()
    except OSError:
        pass
    os.environ["OMP_NUM_THREADS"] = "1"
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["MKL_NUM_THREADS"] = "1"
    os.environ["NUMEXPR_NUM_THREADS"] = "1"
    if cores and hasattr(os, "sched_setaffinity"):
        try:
            cur_aff = os.sched_getaffinity(0)
            valid = {int(c) for c in cores if int(c) in cur_aff}
            if valid:
                os.sched_setaffinity(0, valid)
        except OSError:
            pass
    if sys.platform.startswith("linux") and threading.current_thread() is threading.main_thread():
        try:
            libc = ctypes.CDLL("libc.so.6")
            libc.prctl(1, int(signal.SIGTERM), 0, 0, 0)
            if os.getppid() != int(expected_ppid):
                os._exit(143)
        except Exception:
            pass


def _kill_racer_pgrp(proc: multiprocessing.Process) -> None:
    pid = proc.pid
    if pid is None or not proc.is_alive():
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            pass
    proc.join(timeout=0.08)
    if proc.is_alive():
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        proc.join(timeout=0.08)


def _racer_cpp_heur_entry(
    conn: Connection,
    ppid: int,
    cores: list[int],
    n_threads: int,
    qn: dict[str, Any],
    p_block: dict[str, Any],
    budget_s: float,
    max_w: int,
    seed: int,
) -> None:
    _install_racer_pgrp_guard(ppid, cores)
    try:
        wits = _try_heuristic_lower(
            qn, p_block, budget_s, max_w, workers=n_threads, base_seed=seed
        )
        conn.send(("OK", wits))
    except BaseException as exc:
        try:
            conn.send(("ERR", f"{type(exc).__name__}: {exc}"))
        except BaseException:
            pass
    finally:
        try:
            conn.close()
        except BaseException:
            pass


def _racer_relax_prover_entry(
    conn: Connection,
    ppid: int,
    cores: list[int],
    n_threads: int,
    qn: dict[str, Any],
    budget_s: float,
) -> None:
    _install_racer_pgrp_guard(ppid, cores)
    try:
        t0 = monotonic()
        # 1) 先跑 L1+ 刚体二维不重叠（`bare_table.solve_l1_plus_cpsat`）
        try:
            from .bare_table import solve_l1_plus_cpsat

            out_l1p = solve_l1_plus_cpsat(qn, budget_s=budget_s, workers=n_threads)
            st_l1p = out_l1p[0] if isinstance(out_l1p, tuple) else out_l1p
            if st_l1p == "INFEASIBLE":
                conn.send(("INFEASIBLE", "L1_plus"))
                return
        except Exception:
            pass

        rem = budget_s - (monotonic() - t0)
        if rem <= 0.0:
            conn.send(("UNDETERMINED", "timeout"))
            return

        # 2) 再跑完整逐格纯无桩 `relaxed_ignore`（显式将副本供电设为 relaxed_ignore，且 _skip_l1_plus=True 免重复跑 L1+）
        q_pure_rel = copy.deepcopy(qn)
        q_pure_rel["供电"] = {
            "mode": "relaxed_ignore",
            "fixed_poles": [],
            "forbidden_poles": [],
        }
        is_inf = prove_relaxation_infeasible(
            q_pure_rel,
            rem,
            workers=n_threads,
            drop_pin_slots=False,
            drop_seam_forbids=False,
            _skip_l1_plus=True,
        )
        if is_inf:
            conn.send(("INFEASIBLE", "relaxed_ignore"))
        else:
            conn.send(("UNDETERMINED", "feasible_or_unknown"))
    except BaseException as exc:
        try:
            conn.send(("ERR", f"{type(exc).__name__}: {exc}"))
        except BaseException:
            pass
    finally:
        try:
            conn.close()
        except BaseException:
            pass


def _racer_exact_entry(
    conn: Connection,
    ppid: int,
    cores: list[int],
    n_threads: int,
    qn: dict[str, Any],
    p_block: dict[str, Any],
    budget_s: float,
    max_w: int,
) -> None:
    _install_racer_pgrp_guard(ppid, cores)
    try:
        t0 = monotonic()
        res = _solve_leaf_exact_inproc(
            qn,
            p_block,
            t0 + budget_s,
            t0,
            max_witnesses=max_w,
            workers=n_threads,
        )
        conn.send(("RES", res))
    except BaseException as exc:
        try:
            conn.send(("ERR", f"{type(exc).__name__}: {exc}"))
        except BaseException:
            pass
    finally:
        try:
            conn.close()
        except BaseException:
            pass


def _order_cores_p_then_e(core_ids: Sequence[int]) -> list[int]:
    try:
        from .parallel import detect_physical_p_e_cores
        ordered, _, _ = detect_physical_p_e_cores(core_ids)
        return [int(c) for c in ordered]
    except Exception:
        return sorted({int(c) for c in core_ids})


def solve_leaf(
    q: dict[str, Any],
    budget_s: float,
    max_witnesses: int = 1,
    workers: int = 2,
    *,
    seed: int = 17,
    core_ids: Sequence[int] | None = None,
) -> LeafResult:
    """`E3_HybridRace` 零比例魔数单块并发竞速求解器（支持 `墙口配额` 与 `forbid_bridge_cells`）。

    - 入口 0ms 跑 `check_arith_l1_plus_infeasible`（无解即 `status="INFEASIBLE", proven_infeasible=True, power_mode="relaxed_ignore"`）；
    - `pmode != "relaxed_ignore"` 且启用并发竞速（核槽 >= 2 核，或核槽 == 1 核且刚体总数 >= 3）时：`C++ router.cpp` || `L1+ + 逐格 relaxed_ignore 无桩快速证死器` || `带桩精确 CP-SAT` 三路零预扣并发竞速（>=3 核独占分核；2 核槽 [c0, c1] 下 exact 独占首核 P 核 [c0]、cpp_heur 与 relax 共享次核 [c1] 分时竞速；1 核槽 [c0] 下三路同绑 [c0]，绝不越界偷核，确保无桩证死器 100% 在场）；
    - `pmode == "relaxed_ignore"` 且启用并发竞速时：`C++ router.cpp` || `无桩精确 CP-SAT` 双路零预扣并发竞速；
    - 核槽 == 1 核且刚体总数 <= 2 时：进程内干净精确 CP-SAT；
    - 完备性铁律：唯有零多样化排除约束的完备模型严格证死时 `proven_infeasible=True`；超时/启发式未搜出一律 `UNKNOWN`。
    """
    t0 = monotonic()
    qn = normalize_contract(q)
    if "墙口配额" in q and "墙口配额" not in qn:
        qn["墙口配额"] = copy.deepcopy(q["墙口配额"])
    if "forbid_bridge_cells" in (q.get("边界规则") or {}):
        qn["边界规则"]["forbid_bridge_cells"] = [
            [int(c[0]), int(c[1])]
            for c in (q["边界规则"].get("forbid_bridge_cells") or [])
        ]
    _validate_contract_allow_tight_geom(qn)

    pmode = qn["供电"]["mode"]
    dmode = qn["边界规则"]["direct_mode"]
    allow_bridge = qn["边界规则"]["allow_boundary_bridge"]

    # 0ms 算术 / Hall 区间 / L1+ 快筛（在无桩松弛流形上完备证死）
    if _check_entry_arith_l1_plus_infeasible(qn):
        return LeafResult(
            status="INFEASIBLE",
            witnesses=[],
            proven_infeasible=True,
            power_mode="relaxed_ignore",
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=round(monotonic() - t0, 4),
            engine="exact",
            stats={"cp_status": "INFEASIBLE", "winner": "arith_l1_plus"},
        )

    total_budget = float(budget_s)
    if total_budget <= 0.0:
        return LeafResult(
            status="UNKNOWN",
            witnesses=[],
            proven_infeasible=False,
            power_mode=pmode,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=round(monotonic() - t0, 4),
            engine="exact",
            stats={"reason": "non_positive_budget"},
        )

    deadline = t0 + total_budget
    max_w = max(1, int(max_witnesses))
    ordered_c = _order_cores_p_then_e(core_ids) if core_ids else []
    n_workers = len(ordered_c) if ordered_c else max(1, int(workers))
    p_block = q_to_block_problem(qn)

    rigid_total = sum(int(v) for v in qn["规格"].values()) + len(qn["成品箱"])
    can_fork = "fork" in multiprocessing.get_all_start_methods()
    if not can_fork or (n_workers == 1 and rigid_total < _MIN_RIGIDS_SINGLE_CORE_RACE):
        return _solve_leaf_exact_inproc(
            qn,
            p_block,
            deadline,
            t0,
            max_witnesses=max_w,
            workers=n_workers,
        )

    # E3_HybridRace: 只要 pmode != "relaxed_ignore"，任何并发核槽（含 2 核与 1 核槽）均 100% 保持三路竞速
    rem_race = deadline - monotonic()
    if rem_race <= 0.0:
        return LeafResult(
            status="UNKNOWN",
            witnesses=[],
            proven_infeasible=False,
            power_mode=pmode,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=round(monotonic() - t0, 4),
            engine="exact",
        )

    ctx = multiprocessing.get_context("fork")
    ppid = os.getpid()
    racers: list[tuple[str, Connection, multiprocessing.Process]] = []

    if pmode != "relaxed_ignore":
        if len(ordered_c) >= 3:
            c_heur = [ordered_c[-1]]
            c_rel = [ordered_c[-2]]
            c_ex = ordered_c[:-2]
        elif len(ordered_c) == 2:
            # 2 核槽 [c0, c1]：exact 独占首核 P 核 [c0]，cpp_heur 与 relax 共享尾核 [c1] 分时竞速（严格绑在 ordered_c 内零越界）
            c_ex = [ordered_c[0]]
            c_heur = [ordered_c[1]]
            c_rel = [ordered_c[1]]
        elif len(ordered_c) == 1:
            # 1 核槽 [c0]：三路同绑 [c0] 由 OS 分时竞速，严禁空亲和集越界偷核
            c_ex = [ordered_c[0]]
            c_heur = [ordered_c[0]]
            c_rel = [ordered_c[0]]
        else:
            c_heur = []
            c_rel = []
            c_ex = []
        ex_threads = max(1, n_workers - 2)

        r_h, w_h = ctx.Pipe(duplex=False)
        p_h = ctx.Process(
            target=_racer_cpp_heur_entry,
            args=(w_h, ppid, c_heur, 1, qn, p_block, rem_race, max_w, int(seed)),
            daemon=False,
        )
        r_r, w_r = ctx.Pipe(duplex=False)
        p_r = ctx.Process(
            target=_racer_relax_prover_entry,
            args=(w_r, ppid, c_rel, 1, qn, rem_race),
            daemon=False,
        )
        r_e, w_e = ctx.Pipe(duplex=False)
        p_e = ctx.Process(
            target=_racer_exact_entry,
            args=(w_e, ppid, c_ex, ex_threads, qn, p_block, rem_race, max_w),
            daemon=False,
        )
        p_h.start()
        w_h.close()
        p_r.start()
        w_r.close()
        p_e.start()
        w_e.close()
        racers = [("cpp_heur", r_h, p_h), ("relax", r_r, p_r), ("exact", r_e, p_e)]
    else:
        c_heur = [ordered_c[-1]] if ordered_c else []
        # 当 n_workers == 1 且传入单核亲和集 ordered_c=[c0] 时，双路同绑 [c0] 由 OS 分时调度，严禁空亲和集越界偷核
        c_ex = ordered_c[:-1] if len(ordered_c) >= 2 else (list(ordered_c) if ordered_c else [])
        ex_threads = max(1, n_workers - 1)

        r_h, w_h = ctx.Pipe(duplex=False)
        p_h = ctx.Process(
            target=_racer_cpp_heur_entry,
            args=(w_h, ppid, c_heur, 1, qn, p_block, rem_race, max_w, int(seed)),
            daemon=False,
        )
        r_e, w_e = ctx.Pipe(duplex=False)
        p_e = ctx.Process(
            target=_racer_exact_entry,
            args=(w_e, ppid, c_ex, ex_threads, qn, p_block, rem_race, max_w),
            daemon=False,
        )
        p_h.start()
        w_h.close()
        p_e.start()
        w_e.close()
        racers = [("cpp_heur", r_h, p_h), ("exact", r_e, p_e)]

    alive_map: dict[str, tuple[Connection, multiprocessing.Process]] = {
        tag: (rc, pr) for tag, rc, pr in racers
    }
    partial_heur_wits: list[LeafWitness] = []
    chosen_result: LeafResult | None = None

    try:
        while alive_map:
            conns = [rc for rc, _ in alive_map.values()]
            ready = wait_connections(conns, timeout=0.03)
            for rc in ready:
                hit_tag = next(
                    (tg for tg, (c_obj, _) in alive_map.items() if c_obj is rc),
                    None,
                )
                if hit_tag is None:
                    continue
                _, pr = alive_map.pop(hit_tag)
                try:
                    msg = rc.recv()
                except EOFError:
                    msg = ("EOF", None)
                rc.close()
                pr.join(timeout=0.05)

                if hit_tag == "cpp_heur" and msg[0] == "OK":
                    w_list: list[LeafWitness] = msg[1] or []
                    if w_list:
                        partial_heur_wits = w_list
                        if len(w_list) >= max_w:
                            chosen_result = LeafResult(
                                status="FEASIBLE",
                                witnesses=w_list[:max_w],
                                proven_infeasible=False,
                                power_mode=pmode,
                                direct_mode=dmode,
                                allow_boundary_bridge=allow_bridge,
                                elapsed_s=round(monotonic() - t0, 4),
                                engine="heuristic",
                                stats={"witness_count": len(w_list[:max_w]), "winner": "cpp_heur"},
                            )
                            break
                elif hit_tag == "relax" and msg[0] == "INFEASIBLE":
                    chosen_result = LeafResult(
                        status="INFEASIBLE",
                        witnesses=[],
                        proven_infeasible=True,
                        power_mode="relaxed_ignore",
                        direct_mode=dmode,
                        allow_boundary_bridge=allow_bridge,
                        elapsed_s=round(monotonic() - t0, 4),
                        engine="exact",
                        stats={"cp_status": "INFEASIBLE", "winner": f"relax_{msg[1]}"},
                    )
                    break
                elif hit_tag == "exact" and msg[0] == "RES":
                    lr: LeafResult = msg[1]
                    if lr.status in ("FEASIBLE", "INFEASIBLE"):
                        lr.elapsed_s = round(monotonic() - t0, 4)
                        chosen_result = lr
                        break

            if chosen_result is not None:
                break

            for tg in list(alive_map.keys()):
                rc_chk, pr_chk = alive_map[tg]
                if not pr_chk.is_alive() and not rc_chk.poll():
                    alive_map.pop(tg, None)
                    try:
                        rc_chk.close()
                    except OSError:
                        pass
    finally:
        for _, rc_all, pr_all in racers:
            _kill_racer_pgrp(pr_all)
            try:
                rc_all.close()
            except OSError:
                pass

    if chosen_result is not None:
        return chosen_result

    if partial_heur_wits:
        return LeafResult(
            status="FEASIBLE",
            witnesses=partial_heur_wits[:max_w],
            proven_infeasible=False,
            power_mode=pmode,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=round(monotonic() - t0, 4),
            engine="heuristic",
            stats={"witness_count": len(partial_heur_wits[:max_w]), "winner": "cpp_heur_partial"},
        )

    return LeafResult(
        status="UNKNOWN",
        witnesses=[],
        proven_infeasible=False,
        power_mode=pmode,
        direct_mode=dmode,
        allow_boundary_bridge=allow_bridge,
        elapsed_s=round(monotonic() - t0, 4),
        engine="exact",
        stats={"cp_status": "UNKNOWN", "winner": "timeout"},
    )


def prove_relaxation_infeasible(
    q: dict[str, Any],
    budget_s: float,
    workers: int = 1,
    *,
    drop_pin_slots: bool = False,
    drop_seam_forbids: bool = True,
    _skip_l1_plus: bool = False,
) -> bool:
    """单核/多核严密无桩放宽证死器（专供 `CutLibrary` 提炼零误杀永久宽割、冷重解复核与 `E3_HybridRace` 无桩证死）。"""
    q_rel = copy.deepcopy(q)
    orig_pmode = (q_rel.get("供电") or {}).get("mode", "relaxed_ignore")
    eff_pmode = "self_contained" if orig_pmode == "self_contained" else "relaxed_ignore"
    q_rel["供电"] = {
        "mode": eff_pmode,
        "fixed_poles": [],
        "forbidden_poles": [],
    }
    br = q_rel.setdefault("边界规则", {})
    if drop_seam_forbids:
        br["forbid_mouth_cells"] = []
        br.pop("forbid_bridge_cells", None)
    x0, y0, w, h = (int(v) for v in q_rel["框"])
    if drop_pin_slots:
        for pin in q_rel.get("过界带") or []:
            pin["格"] = None
            side = str(pin["边"])
            pin["段"] = (
                [y0, y0 + h - 1] if side in ("左", "右") else [x0, x0 + w - 1]
            )

    qn = normalize_contract(q_rel)
    if "墙口配额" in q_rel and "墙口配额" not in qn:
        qn["墙口配额"] = copy.deepcopy(q_rel["墙口配额"])
    if "forbid_bridge_cells" in (q_rel.get("边界规则") or {}):
        qn["边界规则"]["forbid_bridge_cells"] = [
            [int(c[0]), int(c[1])]
            for c in (q_rel["边界规则"].get("forbid_bridge_cells") or [])
        ]
    try:
        _validate_contract_allow_tight_geom(qn)
    except ValueError:
        return False

    deadline_rel = monotonic() + max(0.0, float(budget_s))
    if not _skip_l1_plus:
        if _check_entry_arith_l1_plus_infeasible(qn):
            return True

        from .bare_table import solve_l1_plus_cpsat

        rem_l1p = max(0.0, deadline_rel - monotonic())
        if rem_l1p <= 0.0:
            return False
        out_l1p = solve_l1_plus_cpsat(
            qn,
            budget_s=rem_l1p,
            workers=max(1, int(workers)),
        )
        st_l1p = out_l1p[0] if isinstance(out_l1p, tuple) else out_l1p
        if st_l1p == "INFEASIBLE":
            return True

    rem_blk = deadline_rel - monotonic()
    if rem_blk <= 0.0:
        return False

    exact_model, _ = _load_exact_engine()
    p_rel = q_to_block_problem(qn)
    b = exact_model.Block(
        p_rel,
        order=False,
        direct_mode=qn["边界规则"]["direct_mode"],
        allow_boundary_bridge=qn["边界规则"]["allow_boundary_bridge"],
        power_mode=eff_pmode,
    )
    for bc_raw in qn["边界规则"].get("forbid_bridge_cells") or []:
        bc = (int(bc_raw[0]), int(bc_raw[1]))
        if bc in b.bridge:
            b.m.add(b.bridge[bc] == 0)

    solver = cp.CpSolver()
    solver.parameters.num_workers = max(1, int(workers))
    solver.parameters.max_time_in_seconds = max(0.01, rem_blk)
    st = solver.solve(b.m)
    return st == cp.INFEASIBLE
