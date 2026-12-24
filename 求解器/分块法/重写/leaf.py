"""单块求解与内存核验。

小块可以在当前进程直接求解。并发时用原生搜索找摆法，精确模型检查给定契约，
必要时另跑忽略供电的放宽模型。搜索超时不写无解证明。所有解码结果都要按原题复核。
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Sequence
import copy
from dataclasses import dataclass, field
import multiprocessing
from multiprocessing.connection import Connection, wait as wait_connections
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic, sleep
from typing import Any

from ortools.sat.python import cp_model as cp

from . import observation as obs
from .work import Work
from .workers import enter_worker, stop_worker, worker_directory, writer_fds
from .spec import (
    pole_covers_rect as _pole_covers_unit_rect,
    BOX_MAX_INLETS,
    CORE_INLET_TOTAL,
    CORE_OUTLET_OFFSETS,
    CORE_OUTLET_TOTAL,
    OPPOSITE_SIDE,
    ORES,
    PRODUCTS,
    RATE_UNIT,
    SIDES,
    SPECS,
    STEP_DELTA,
    UNIT_SIZES,
    boundary_cell,
    core_port_cells,
    machine_body_area,
    normalize_contract,
    relaxed_contract,
    parse_core_ores,
    parse_core_sinks,
    step_cell,
    validate_subblock_contract,
    wall_port_rect,
)
from .facilities import FIXED, Mobility, Placement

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
# 本机的初始降温标尺，只影响温度变化。任务结束仍由精确求解或已有答案决定。
_NATIVE_SECONDS_PER_WORK = 1.0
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
    placement: Placement | None = None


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

    p: dict[str, Any] = {
        "版本": 1,
        "根框": [w_root, h_root],
        "框": [x0, y0, w, h],
        "规格": dict(qn["规格"]),
        "过界带": pins_p,
        "供电": copy.deepcopy(qn["供电"]),
        "边界规则": qn["边界规则"],
    }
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
    validate_subblock_contract(qn, check_fit=False)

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
            if (
                uk == "汇流器"
                and items_in.intersection(PRODUCTS)
                and not qn["边界规则"]["allow_product_merge"]
            ):
                raise ValueError("此合同禁用成品合流")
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


def _prepare_lower_problem(p_block: dict[str, Any]) -> dict[str, Any]:
    """将固定跨缝桩占格转成下层布局使用的禁放区。"""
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

    return p_use


def native_router_binary() -> Path:
    """优先复用已编译的程序，源码更新后调用下层带互斥锁的编译入口。"""
    build_dir = Path(os.environ.get("LOWER_BUILD_DIR", Path.home() / "zmd-work/build/下层"))
    binary = build_dir / "bin/router"
    source = _LOWER_SRC / "router.cpp"
    if not binary.is_file() or binary.stat().st_mtime_ns < source.stat().st_mtime_ns:
        subprocess.run([str(_LOWER_DIR / "编译")], check=True, capture_output=True)
    return binary


def _try_heuristic_lower(
    q_norm: dict[str, Any],
    p_block: dict[str, Any],
    budget_s: float,
    max_witnesses: int,
    *,
    workers: int = 1,
    base_seed: int = 17,
    per_seed_cap_s: float | None = None,
    mobility: Mobility = FIXED,
    cooling_window_s: float | None = None,
) -> list[LeafWitness]:
    """调用原生 C++ `router.cpp` 抢正例见证（支持 `forbidden_poles / forbid_mouth_cells / forbid_bridge_cells` 净化过滤，超时/失败 0 假割）。"""
    deadline = monotonic() + max(0.0, budget_s)
    if budget_s <= 0:
        return []
    pmode = q_norm["供电"]["mode"]

    if str(_LOWER_SRC) not in sys.path:
        sys.path.insert(0, str(_LOWER_SRC))
    from placement import positions  # type: ignore
    from network import network, save_state, solution, SearchMiss, InvalidCandidate  # type: ignore

    router_bin = native_router_binary()
    if deadline <= monotonic():
        return []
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
        ZMD_ROUTER_PARENT_PID=str(os.getpid()),
        REAL_DIRECT_MODE=q_norm["边界规则"]["direct_mode"],
        REAL_BOUNDARY_BRIDGE=("1" if q_norm["边界规则"]["allow_boundary_bridge"] else "0"),
    )
    if pmode in ("relaxed_ignore", "fixed_shared"):
        base_env["REAL_IGNORE_POWER"] = "1"

    p_initial = _prepare_lower_problem(p_block)
    starts = []
    with worker_directory("leaf-heur-") as tdir:
        active: list[dict[str, Any]] = []
        trial_idx = 0
        launches = 0
        setup_s = 0.0
        first_phase_s = None

        def _launch_one() -> bool:
            nonlocal trial_idx, launches, setup_s, first_phase_s
            while monotonic() < deadline:
                cur_trial = trial_idx
                trial_idx += 1
                seed = int(base_seed + 101 * cur_trial)
                rem_now = deadline - monotonic()
                if rem_now <= 0.0:
                    return False
                setup_start = monotonic()
                try:
                    p_trial = p_initial
                    if mobility.active:
                        pose = Placement.read(q_norm, mobility)
                        if cur_trial:
                            pose = Placement.sample(q_norm, mobility, seed)
                            try:
                                start_q = pose.checked(q_norm, mobility)
                            except ValueError as exc:
                                raise SearchMiss(str(exc)) from exc
                            p_trial = _prepare_lower_problem(q_to_block_problem(start_q))
                        p_trial = dict(p_trial, _mobility=mobility)
                    units, nets, fixed = network(p_trial, False, seed)
                    positions(
                        {"plot": [x0, y0, x0 + w - 1, y0 + h - 1]},
                        units,
                        nets,
                        fixed,
                        seed,
                        (deadline - monotonic()) / _HEUR_PIPELINE_STAGES,
                    )
                except SearchMiss:
                    if any(slot["proc"].poll() is not None for slot in active):
                        return False
                    continue
                finally:
                    setup_s += monotonic() - setup_start
                rem_after = deadline - monotonic()
                if rem_after <= 0.0:
                    return False
                start_file = tdir / f"start_{cur_trial}_{seed}"
                prefix_file = tdir / f"fit_{cur_trial}_{seed}"
                best_file = tdir / f"fit_{cur_trial}_{seed}.best.state"
                err_file = tdir / f"fit_{cur_trial}_{seed}.stderr"
                best_file.unlink(missing_ok=True)
                mats = save_state(start_file, p_trial, units, nets)

                rem_after = deadline - monotonic()
                left_w = max(1, want_w - len(witnesses))
                default_cap = rem_after / float(left_w)
                run_s = (
                    min(float(per_seed_cap_s), rem_after)
                    if (per_seed_cap_s is not None and per_seed_cap_s > 0.0)
                    else default_cap
                )
                if run_s < 0.001:
                    return False
                router_restarts = _ROUTER_RESTARTS_PER_TRIAL
                window = run_s if cooling_window_s is None else min(run_s, cooling_window_s)
                restart_s = window / router_restarts
                if first_phase_s is None:
                    first_phase_s = restart_s
                soft_flag = "1" if (cur_trial % router_restarts == 1) else "0"
                trial_env = dict(base_env)
                # 若存在局部 forbid_mouth_cells，交替尝试全退带 direct_mode="none" 以保证 0 禁顶口冲突
                if has_mouth_forbids and (cur_trial % _HEUR_PIPELINE_STAGES == 1):
                    trial_env["REAL_DIRECT_MODE"] = "none"
                with open(err_file, "wb") as err_fh:
                    proc = subprocess.Popen(
                        [
                            str(router_bin),
                            str(start_file),
                            str(prefix_file),
                            str(seed),
                            str(run_s),
                            str(router_restarts),
                            str(restart_s),
                            "0",
                            soft_flag,
                            "fit",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=err_fh,
                        env=trial_env,
                        pass_fds=writer_fds(),
                    )
                launches += 1
                if mobility.active:
                    starts.append((pose.core, pose.reserve))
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

            def fill_lanes():
                while len(active) < par_lanes and monotonic() < deadline:
                    # 起点准备也耗时。已有进程返回就先收结果，避免让真解等到剩余起点全部建好。
                    if any(slot["proc"].poll() is not None for slot in active):
                        break
                    if not _launch_one():
                        break

            fill_lanes()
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
                    if rc != 0:
                        raise RuntimeError(
                            f"router 退出码 {rc}\n{err_bytes.decode(errors='replace')}"
                        )
                    if (
                        best_file.is_file()
                        and re.search(rb"FEASIBLE [1-9]", err_bytes) is not None
                    ):
                        try:
                            bodies, paths = solution(
                                best_file, slot["p_trial"], slot["units"], slot["mats"]
                            )
                            actual = q_norm
                            final_pose = None
                            if mobility.active:
                                final_pose = Placement.from_native(bodies, mobility)
                                actual = final_pose.checked(q_norm, mobility)
                            if pmode in ("relaxed_ignore", "fixed_shared"):
                                bodies = [
                                    {**b, "active": False}
                                    if b.get("kind") == "供电桩"
                                    else b
                                    for b in bodies
                                ]
                            resolved = q_to_block_problem(actual) if mobility.active else slot["p_trial"]
                            paths_clean = _clean_raw_nets_bfs(actual, resolved, bodies, paths)
                            wit = _build_leaf_witness(
                                actual, resolved, bodies, paths_clean, engine="heuristic"
                            )
                            wit = _relocate_exterior_poles_to_free_interior(
                                actual, wit, budget_s=max(0.01, deadline - monotonic())
                            )
                            verify_leaf_contract_in_memory(actual, wit)
                            wit.placement = final_pose
                            sig = tuple(p["口坐标"] for p in wit.pins)
                            if sig not in seen_pin_sigs:
                                seen_pin_sigs.add(sig)
                                witnesses.append(wit)
                        except (InvalidCandidate, ValueError) as exc:
                            obs.emit("rejected_witness", reason=str(exc))
                active = still_running
                if len(witnesses) >= want_w or monotonic() >= deadline:
                    break
                fill_lanes()
                if active and not made_progress:
                    sleep(min(0.01, max(0.0, deadline - monotonic())))
        finally:
            for slot in active:
                _terminate_popen_safely(slot["proc"])
            if obs.enabled():
                progress = []
                moved = 0
                for f in sorted(tdir.glob("*.stderr")):
                    moves = 0
                    for line in f.read_text(errors="replace").splitlines():
                        if line.startswith("facility_moves "):
                            moves = int(line.split()[-1])
                            continue
                        match = re.fullmatch(
                            r"partial (\d+) missing (\d+) unpowered (\d+) conflicts (\d+)", line
                        )
                        if match:
                            total, missing, unpowered, conflicts = map(int, match.groups())
                            progress.append((total, missing, unpowered, conflicts))
                    moved += moves
                if witnesses:
                    progress.append((0, 0, 0, 0))
                best = min(progress) if progress else None
                obs.emit(
                    "native",
                    frame=q_norm["框"],
                    seed=base_seed,
                    trials=launches,
                    phase_s=first_phase_s,
                    seeds_attempted=trial_idx,
                    facility_starts=starts,
                    facility_moves=moved,
                    setup_s=setup_s,
                    best=(
                        dict(zip(("total", "missing", "unpowered", "conflicts"), best))
                        if best
                        else None
                    ),
                    accepted=bool(witnesses),
                    improvements=progress,
                )

    return witnesses[:want_w]


def _exact_search(qn, p_block, deadline, workers, *, proof_only=False, search_limit=None, work=None):
    """找图优先用紧凑接法。只有否决才需验证未枚举的分汇选择。"""
    from .spec import junction_review

    model, _ = _load_exact_engine()
    br = qn["边界规则"]
    work = work or Work()
    solver = cp.CpSolver()
    solver.parameters.num_workers = max(1, int(workers))
    if work.limit is not None:
        # 短任务的目标是进入搜索。预处理只做一轮，免得全额花在探测上。
        solver.parameters.cp_model_probing_level = 0
        solver.parameters.max_presolve_iterations = 1
    # 独立复证没有找首图的需求，直接选择所需范围，避免重复解紧凑模型。
    items = junction_review(qn) if proof_only else {}
    while True:
        # 成品补搜枚举的是来源和去处的子集和。任意中间速率没有
        # 穷尽时，即使补搜没有找到图也不能发出跨接法的否决。
        complete = not br["allow_product_merge"] or not any(it in PRODUCTS for it in items)
        if not work.remaining or monotonic() >= deadline or (proof_only and not complete):
            return None, solver, cp.UNKNOWN
        problem = dict(p_block, _free_junction_items=items) if items else p_block
        b = model.Block(
            problem, order=False, direct_mode=br["direct_mode"],
            allow_boundary_bridge=br["allow_boundary_bridge"],
            power_mode=qn["供电"]["mode"],
        )
        remaining = deadline - monotonic()
        if search_limit is not None:
            # 外部消融器用小题耗时标定的是 CP 搜索时间。建模仍从节点总时限扣除。
            remaining = min(remaining, search_limit)
        if remaining <= 0:
            return b, solver, cp.UNKNOWN
        solver.parameters.max_time_in_seconds = remaining
        status = work.solve("junctions" if items else "exact", solver, b.m)
        if status == cp.MODEL_INVALID:
            raise ValueError(solver.response_stats())
        if status != cp.INFEASIBLE:
            return b, solver, status
        if items:
            return b, solver, cp.INFEASIBLE if complete else cp.UNKNOWN
        if proof_only:
            return b, solver, status
        items = junction_review(qn)
        if not items:
            return b, solver, status


def _solve_leaf_exact_inproc(
    qn: dict[str, Any],
    p_block: dict[str, Any],
    deadline: float,
    t0: float,
    *,
    max_witnesses: int,
    workers: int,
    work_limit: float | None = None,
) -> LeafResult:
    """进程内零预扣精确 CP-SAT 求解（内置 `forbid_bridge_cells`、BFS 最短路拉直与框外桩词典序内迁）。"""
    pmode = qn["供电"]["mode"]
    dmode = qn["边界规则"]["direct_mode"]
    allow_bridge = qn["边界规则"]["allow_boundary_bridge"]
    _, exact_driver = _load_exact_engine()
    # 逐格模型的预处理是串行的。工作量制让一个精确线程用完配额，
    # 其余车道可以同时推进别的分法。原生找图和放宽证否仍独立竞速。
    n_workers = 1 if work_limit is not None else max(1, int(workers))
    max_w = max(1, int(max_witnesses))
    work = Work(work_limit)
    b, solver, st = _exact_search(qn, p_block, deadline, n_workers, work=work)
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
                **work.summary(),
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
            stats={"cp_status": "UNKNOWN", "branches": solver.num_branches if work.calls else 0,
                   "variables": len(b.m.proto.variables) if b is not None else 0,
                   **work.summary()},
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

    while len(witnesses) < max_w and has_flex_seams and monotonic() < deadline and work.remaining:
        active_pin_vars = [v for _, _, _, _, _, v in b.pins if solver.value(v)]
        if not active_pin_vars:
            break
        b.m.add(sum(active_pin_vars) <= len(active_pin_vars) - 1)
        rem_loop = deadline - monotonic()
        if rem_loop <= 0.0 or not work.remaining:
            break
        left_slots = max(1, max_w - len(witnesses))
        s_next = cp.CpSolver()
        s_next.parameters.num_workers = n_workers
        s_next.parameters.max_time_in_seconds = rem_loop / float(left_slots)
        st_next = work.solve("alternate", s_next, b.m)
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
        stats={"witness_count": len(witnesses), "winner": "exact_cp", **work.summary()},
    )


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
    mobility: Mobility = FIXED,
    work_limit: float | None = None,
) -> None:
    enter_worker(ppid, cores, graceful=True)
    try:
        wits = _try_heuristic_lower(
            qn, p_block, budget_s, max_w, workers=n_threads, base_seed=seed, mobility=mobility,
            cooling_window_s=work_limit * _NATIVE_SECONDS_PER_WORK if work_limit else None,
        )
        conn.send(("OK", wits))
    except BaseException as exc:
        try:
            conn.send(("ERR", obs.exception_text()))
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
    enter_worker(ppid, cores)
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
            obs.emit(
                "error",
                terminal=obs.ERROR,
                origin="relax_l1_plus",
                traceback=obs.exception_text(),
            )
            raise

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
            conn.send(("ERR", obs.exception_text()))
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
    work_limit: float | None = None,
) -> None:
    enter_worker(ppid, cores)
    try:
        t0 = monotonic()
        res = _solve_leaf_exact_inproc(
            qn,
            p_block,
            t0 + budget_s,
            t0,
            max_witnesses=max_w,
            workers=n_threads,
            work_limit=work_limit,
        )
        conn.send(("RES", res))
    except BaseException as exc:
        try:
            conn.send(("ERR", obs.exception_text()))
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


def _race_cores(ordered, compete_relaxed, *, by_work):
    """亲和集已按性能排序。只有精确搜索使用多线程时才给它保留多个核心。"""
    if not ordered:
        return [], [], []
    if by_work:
        exact = ordered[:1]
        native = ordered[1:2] or exact
        relaxed = (ordered[2:3] or native) if compete_relaxed else []
    else:
        exact = ordered[:max(1, len(ordered) - 1 - int(compete_relaxed))]
        native = ordered[-1:]
        relaxed = ordered[-2:-1] if len(ordered) > 2 else native
        if not compete_relaxed:
            relaxed = []
    return exact, native, relaxed


def solve_leaf(
    q: dict[str, Any],
    budget_s: float,
    max_witnesses: int = 1,
    workers: int = 2,
    *,
    seed: int = 17,
    core_ids: Sequence[int] | None = None,
    constructive_only: bool = False,
    mobility: Mobility = FIXED,
    work_limit: float | None = None,
) -> LeafResult:
    """先做算术筛，再在给定 CPU 集合内并发搜索。核数不足时几个求解进程分时运行。"""
    t0 = monotonic()
    qn = normalize_contract(q)
    validate_subblock_contract(qn, check_fit=False)

    pmode = qn["供电"]["mode"]
    dmode = qn["边界规则"]["direct_mode"]
    allow_bridge = qn["边界规则"]["allow_boundary_bridge"]

    # 0ms 算术 / Hall 区间 / L1+ 快筛（在无桩松弛流形上完备证死）
    mobility = mobility.for_block(qn)
    if not mobility.active and _check_entry_arith_l1_plus_infeasible(qn):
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
    if total_budget <= 0.0 or work_limit == 0:
        return LeafResult(
            status="UNKNOWN",
            witnesses=[],
            proven_infeasible=False,
            power_mode=pmode,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=round(monotonic() - t0, 4),
            engine="exact",
            stats={"reason": "non_positive_budget", **Work(work_limit).summary()},
        )

    deadline = t0 + total_budget
    max_w = max(1, int(max_witnesses))
    ordered_c = _order_cores_p_then_e(core_ids) if core_ids else []
    n_workers = len(ordered_c) if ordered_c else max(1, int(workers))
    p_block = q_to_block_problem(qn)

    if constructive_only:
        # 只用于独立核对原生引擎。递归求解不走此入口。
        wits = _try_heuristic_lower(
            qn,
            p_block,
            max(0.0, deadline - monotonic()),
            max_w,
            workers=n_workers,
            base_seed=seed,
            mobility=mobility,
        )
        return LeafResult(
            status="FEASIBLE" if wits else "UNKNOWN",
            witnesses=wits,
            power_mode=pmode,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=monotonic() - t0,
            engine="heuristic",
            stats={
                "winner": "cpp_heur" if wits else None,
                "constructive_only": True,
                "witness_count": len(wits),
            },
        )

    rigid_total = sum(int(v) for v in qn["规格"].values()) + len(qn["成品箱"])
    can_fork = "fork" in multiprocessing.get_all_start_methods()
    if not can_fork or (not mobility.active and n_workers == 1 and rigid_total < _MIN_RIGIDS_SINGLE_CORE_RACE):
        result = _solve_leaf_exact_inproc(
            qn,
            p_block,
            deadline,
            t0,
            max_witnesses=max_w,
            workers=n_workers,
            work_limit=work_limit,
        )
        if mobility.active and result.proven_infeasible:
            return LeafResult(status="UNKNOWN", elapsed_s=monotonic()-t0,
                              stats={"reason": "fixed_pose_only"})
        return result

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

    compete_relaxed = pmode != "relaxed_ignore" and not mobility.active
    c_ex, c_heur, c_rel = _race_cores(ordered_c, compete_relaxed, by_work=work_limit is not None)
    ex_threads = 1 if work_limit is not None else max(1, n_workers - 1 - int(compete_relaxed))
    if work_limit is not None:
        obs.emit("race_allocation", exact=c_ex, native=c_heur, relaxed=c_rel)

    if compete_relaxed:

        r_h, w_h = ctx.Pipe(duplex=False)
        p_h = ctx.Process(
            target=_racer_cpp_heur_entry,
            args=(w_h, ppid, c_heur, 1, qn, p_block, rem_race, max_w, int(seed), mobility, work_limit),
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
            args=(w_e, ppid, c_ex, ex_threads, qn, p_block, rem_race, max_w, work_limit),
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
        r_h, w_h = ctx.Pipe(duplex=False)
        p_h = ctx.Process(
            target=_racer_cpp_heur_entry,
            args=(w_h, ppid, c_heur, 1, qn, p_block, rem_race, max_w, int(seed), mobility, work_limit),
            daemon=False,
        )
        r_e, w_e = ctx.Pipe(duplex=False)
        p_e = ctx.Process(
            target=_racer_exact_entry,
            args=(w_e, ppid, c_ex, ex_threads, qn, p_block, rem_race, max_w, work_limit),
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
            remaining = deadline - monotonic()
            ready = wait_connections(conns, timeout=max(0.0, min(remaining, 0.03)))
            if not ready and monotonic() >= deadline:
                break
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

                if msg[0] in ("ERR", "EOF") or pr.exitcode not in (0, None):
                    details = (
                        msg[1] if msg[0] == "ERR" else f"未收到正常结果，退出码 {pr.exitcode}"
                    )
                    raise obs.failure(hit_tag, details, worker_pid=pr.pid, exitcode=pr.exitcode)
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
                    if mobility.active and lr.status == "INFEASIBLE":
                        # 精确模型只查入口位姿。它的否决不能排除原生搜索中的其他位姿。
                        if work_limit is not None:
                            lr.status = "UNKNOWN"
                            lr.proven_infeasible = False
                            lr.stats["reason"] = "fixed_pose_only"
                            chosen_result = lr
                            break
                        continue
                    if lr.status in ("FEASIBLE", "INFEASIBLE") or work_limit is not None:
                        lr.elapsed_s = round(monotonic() - t0, 4)
                        chosen_result = lr
                        break

            if chosen_result is not None:
                break

            for tg in list(alive_map.keys()):
                rc_chk, pr_chk = alive_map[tg]
                if not pr_chk.is_alive() and not rc_chk.poll():
                    raise obs.failure(
                        tg, f"无结果，退出码 {pr_chk.exitcode}", exitcode=pr_chk.exitcode
                    )
    finally:
        for _, rc_all, pr_all in racers:
            stop_worker(pr_all)
            try:
                rc_all.close()
            except OSError:
                pass

    if chosen_result is not None and (chosen_result.status != "UNKNOWN" or not partial_heur_wits):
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
        stats={
            "cp_status": "UNKNOWN",
            "winner": "timeout" if monotonic() >= deadline else "undetermined",
        },
    )


def prove_relaxation_infeasible(
    q: dict[str, Any],
    budget_s: float,
    workers: int = 1,
    *,
    drop_pin_slots: bool = False,
    drop_seam_forbids: bool = True,
    _skip_l1_plus: bool = False,
    outer_deadline: float | None = None,
) -> bool:
    """单核/多核严密无桩放宽证死器（专供 `CutLibrary` 提炼零误杀永久宽割、冷重解复核与 `E3_HybridRace` 无桩证死）。"""
    # 独立验证的时限覆盖整个调用。回割时，大框建模代价不能从小框
    # 的搜索耗时推出。按实测预算限制搜索，同时遵守整个节点的截止时间。
    budget = max(0.0, float(budget_s))
    deadline = monotonic() + budget if outer_deadline is None else outer_deadline
    if budget <= 0.0 or deadline <= monotonic():
        return False
    scope = (q.get("供电") or {}).get("mode")
    eff_pmode = "self_contained" if scope == "self_contained" else "relaxed_ignore"
    qn = normalize_contract(
        relaxed_contract(
            q,
            power_scope=eff_pmode,
            drop_pin_slots=drop_pin_slots,
            drop_seam_forbids=drop_seam_forbids,
        )
    )
    try:
        validate_subblock_contract(qn, check_fit=False, virtual_edges=True)
    except ValueError:
        return False

    if not _skip_l1_plus:
        if _check_entry_arith_l1_plus_infeasible(qn):
            return True

        from .bare_table import solve_l1_plus_cpsat

        start_l1 = monotonic()
        rem_l1p = min(budget, deadline - start_l1)
        if rem_l1p <= 0.0:
            return False
        st_l1p, _ = solve_l1_plus_cpsat(qn, budget_s=rem_l1p, workers=max(1, int(workers)))
        if st_l1p == "INFEASIBLE":
            return True
        budget -= monotonic() - start_l1
    if budget <= 0.0 or deadline <= monotonic():
        return False

    _, _, st = _exact_search(
        qn, q_to_block_problem(qn), deadline, workers, proof_only=True, search_limit=budget
    )
    return st == cp.INFEASIBLE
