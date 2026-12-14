"""干净参数化底层单块求解封装与无试箱纯内存契约检验器。

彻底切断历史目录补丁耦合、废除 `n > 10` 禁调精确解手铐、
废除框外 `3x3` 临时试箱封口链（`FixtureFailure`），并严守完备性铁律：
唯有 CP-SAT 精确模型（零额外多样化排除约束）严格返回 `INFEASIBLE` 时，
`LeafResult.proven_infeasible` 方为 `True`；超时或启发式未搜出一律返回 `UNKNOWN`。
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
import copy
from dataclasses import dataclass, field
import importlib.util
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic
from typing import Any

from ortools.sat.python import cp_model as cp

from .spec import (
    BOX_MAX_INLETS,
    CORE_INLET_OFFSETS,
    CORE_OUTLET_OFFSETS,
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

_EXACT_MODULES: tuple[Any, Any] | None = None


def _load_exact_engine() -> tuple[Any, Any]:
    """按需加载干净底层 `精确块/{model.py, exact.py}`（不污染其他历史目录）。"""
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


def _validate_contract_allow_tight_geom(qn: dict[str, Any]) -> None:
    """校验子块契约模式合法性与物料守恒，放行仅几何紧度超框的合法契约交由 CP-SAT 严格证死。"""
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
        if side not in ("左", "下") or ore not in ORES or not isinstance(pos, int):
            raise ValueError(f"非法墙口项: {wp}")
        if (side == "左" and x0 != 0) or (side == "下" and y0 + h != h_root):
            raise ValueError(f"墙口未贴基地外墙: {wp}")
        wrect = wall_port_rect(wp, (w_root, h_root))
        if not rect_inside(wrect, frame):
            raise ValueError(f"墙口占格超出子块框: {wrect}")
        fixed_rects.append(("墙口", wrect))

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
        crect = [cpos[0], cpos[1], 9, 9]
        if not rect_inside(crect, frame):
            raise ValueError(f"核心 9x9 超出子块框: {crect}")
        axis = core.get("取货轴")
        if axis not in ("上下", "左右"):
            raise ValueError(f"非法核心取货轴: {axis}")
        out_sides = ("上", "下") if axis == "上下" else ("左", "右")
        ore_reqs = parse_core_ores(core.get("出矿", []))
        if (
            sum(n for _, _, n in ore_reqs) > 6
            or any(n < 1 or ore not in ORES for _, ore, n in ore_reqs)
            or any(sd is not None and sd not in out_sides for sd, _, _ in ore_reqs)
        ):
            raise ValueError(f"非法核心出矿契约: {core}")
        sinks = parse_core_sinks(core.get("收货", []))
        if len(sinks) > 14 or any(it not in ITEMS or not (1 <= rt <= RATE_UNIT) for it, rt in sinks):
            raise ValueError(f"非法核心收货契约: {core}")
        fixed_rects.append(("核心", crect))

    for i in range(len(fixed_rects)):
        for j in range(i + 1, len(fixed_rects)):
            if rects_overlap(fixed_rects[i][1], fixed_rects[j][1]):
                raise ValueError(f"固定设施重叠: {fixed_rects[i]} vs {fixed_rects[j]}")

    seen_ids: set[int] = set()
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
        if item not in PRODUCTS and rate not in (10, 20):
            raise ValueError(f"非成品过界带速率须为 10 或 20: {pin}")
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

    residual = check_material_balance(qn)
    if residual:
        raise ValueError(f"子块物料收支不守恒，余量: {dict(residual)}")


def q_to_block_problem(q: dict[str, Any]) -> dict[str, Any]:
    """将统一全局坐标契约 `q` 转为 `精确块` / `下层` 兼容题目字典 `p`。"""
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

    legacy_q = "版本" in q
    walls_p = []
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
        walls_p.append({"边": side, "起": local_start, "数": num, "矿": str(wp["矿"])})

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
    for idx, pin in enumerate(qn["过界带"]):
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
        "边界规则": copy.deepcopy(qn["边界规则"]),
    }
    if walls_p:
        p["墙口"] = walls_p
    if core_p is not None:
        p["核心"] = core_p
    if qn["空地"]:
        p["空地"] = copy.deepcopy(qn["空地"])
    if boxes_p:
        p["成品箱"] = boxes_p
    return p


def _unit_footprint_and_ports(
    piece: dict[str, Any], unit_idx: int
) -> tuple[str, tuple[int, int, int, int], list[tuple[tuple[int, int], str, bool, int]]]:
    """按 `规则模拟器/src/site/geometry.rs` 真几何计算单个施工摆件的占格矩形与全部物理端口。

    每个端口返回 `(cell, side, is_output, channel_group_id)`；桥接器四向独立通道各有不同 group_id。
    """
    kind = piece["种类"]
    k0 = kind[0] if isinstance(kind, list) else str(kind)
    px, py = int(piece["位置"][0]), int(piece["位置"][1])
    base_gid = unit_idx * 8
    ports: list[tuple[tuple[int, int], str, bool, int]] = []

    if k0 == "供电桩":
        return "供电桩", (px, py, 2, 2), ports
    if k0 == "传送带":
        in_sd, out_sd = str(kind[1]), str(kind[2])
        ports.append(((px, py), in_sd, False, base_gid))
        ports.append(((px, py), out_sd, True, base_gid))
        return "传送带", (px, py, 1, 1), ports
    if k0 == "桥接器":
        for d_idx, sd in enumerate(SIDES):
            opp = OPPOSITE_SIDE[sd]
            # 从 sd 进入并从 opp 离开属于同一独立桥通道 d_idx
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
            c_mouth = (px if out_sd == "左" else px, py + 1)
        else:
            rect = (px, py, 3, 1)
            c_mouth = (px + 1, py)
        ports.append((c_mouth, out_sd, True, base_gid))
        return "仓库取货口", rect, ports
    if k0 == "协议核心":
        axis = str(kind[1])
        cports = core_port_cells((px, py), axis)
        for sd, _, c_cell, _ in cports["出矿"]:
            ports.append((c_cell, sd, True, base_gid))
        for sd, _, c_cell, _ in cports["收货"]:
            ports.append((c_cell, sd, False, base_gid))
        return "协议核心", (px, py, 9, 9), ports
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
    x0, y0, w, h = q_norm["框"]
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
                        f"{u_copy['side']} {[1, 4, 7].index(int(u_copy['offset'])) + 1}",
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
            kind = ["仓库取货口", side]
            opening.append(["指向", full_name, 1, u_copy["item"]])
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

    # 构建框内占用格与物理端口暴露表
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

    # 解析每条过界带 pin 与线路记录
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
    """纯内存单块契约核验器（0 框外 3x3 试箱，根治近墙 1~2 格切缝 FixtureFailure 误杀）。

    逐项核查：子块契约合法性、占格不越界不重叠、空地零侵入、12x12 供电覆盖、
    台数/成品箱/核心/墙口与开局设置一致、物理端口接通真规则、无额外活跃串线、
    过界带段区间/定格/顶线模式/禁顶格/跨界桥暴露端口合法性及逐设备流量守恒。
    """
    qn = normalize_contract(q)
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

    # 1. 解析施工清单摆件几何、占地与物理端口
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

    # 2. 校验 12x12 供电覆盖
    if pmode != "relaxed_ignore":
        for um in unit_meta:
            rk = um["raw_kind"]
            k0 = rk[0] if isinstance(rk, list) else str(rk)
            if k0 in ("制造", "协议储存箱"):
                ux, uy, uw, uh = um["rect"]
                if not any(
                    ux - 6 <= px <= ux + uw + 4 and uy - 6 <= py <= uy + uh + 4
                    for px, py in poles_placed
                ):
                    raise ValueError(f"需电设备缺电: {um['name']} @ {um['rect']}")

    # 3. 校验开局指令及核心、墙口、成品箱数目
    point_cfg: dict[tuple[str, Any], str] = {}
    seed_cfg: dict[str, tuple[str, int]] = {}
    for act in manifest.get("开局") or []:
        if act[0] == "指向":
            point_cfg[str(act[1]), act[2]] = str(act[3])
        elif act[0] == "放货":
            seed_cfg[str(act[1])] = (str(act[2]), int(act[3]))

    placed_walls = [um for um in unit_meta if um["kind"] == "仓库取货口"]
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

    # 4. 校验内部真规则自动接通端口对、路径连通性及过界带契约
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
        pt for px, py in poles_placed for pt in _rect_cells_set((px, py, 2, 2))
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

    # 检查 forbid_mouth_cells（含闲置非运输端口及被禁格上的未申报分汇悬空口）与公共边运输件端口暴露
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

    # 5. 逐条线路追踪物理通道、防止窜桥道与重复边，统计设备端口流量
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
        if len(pts) < 2 or not (1 <= rate <= 20):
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

        # 记录首尾实体的进出流量
        if pts[0] in frame_cells:
            u_idx = global_occupied[pts[0]]
            unit_flows[u_idx, "出货"][item, rate] += 1
            if unit_meta[u_idx]["kind"] == "协议核心":
                sd = _direction_name(pts[0], pts[1])
                cx, cy = qn["核心"]["左上"]
                off = (pts[0][1] - cy) if sd in ("左", "右") else (pts[0][0] - cx)
                slot_no = CORE_OUTLET_OFFSETS.index(off) + 1
                if point_cfg.get((str(unit_meta[u_idx]["name"]), f"{sd} {slot_no}")) != item or rate != 20:
                    raise ValueError(f"协议核心出矿口设定与线路不符: {pts[0]} {item}")
                core_exports[sd, item] += 1
        if pts[-1] in frame_cells:
            u_idx = global_occupied[pts[-1]]
            unit_flows[u_idx, "进货"][item, rate] += 1

    if crossed_pins != Counter(range(len(qn["过界带"]))):
        raise ValueError("存在未接通或重复接通的过界带")

    # 检查无任何额外活跃内部通道（仅允许无源的闲置桥接器轴）
    for (u_pt, v_pt), (gid_out, _) in internal_contacts.items():
        if (u_pt, v_pt) not in used_edges:
            u_idx = global_occupied[u_pt]
            if unit_meta[u_idx]["kind"] != "桥接器" or gid_out in active_gids:
                raise ValueError(f"存在计划外的额外活跃出货通道: {u_pt} -> {v_pt}")

    # 6. 核对每台制造机、储存箱、核心、墙口、分流汇流器的逐口载荷与规格总数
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
                    valid_outs.append(Counter({(str(srow["配方"]), 10): 2}))
                if half_three and sname == "砂叶半载粉碎":
                    valid_outs.append(Counter({("砂叶粉末", 10): 3}))
                if out_flow in valid_outs:
                    candidates.append(sname)
            if len(candidates) != 1:
                raise ValueError(
                    f"制造设备 {um['name']} 端口流量无法唯一匹配规格: in={in_flow}, out={out_flow}"
                )
            matched_specs[candidates[0]] += 1
        elif uk == "仓库取货口":
            ore = point_cfg.get((str(um["name"]), 1), "")
            if unit_flows[u_idx, "出货"] != Counter({(ore, 20): 1}):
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


def compute_leaf_heuristic_budget(
    n_units: int,
    total_budget: float,
    area: int,
    body_area: int,
) -> tuple[float, float]:
    """按子块台数规模与总预算动态分配 C++ 摆块正例搜索预算与单种子上限（彻底废除 12~40 台 2.5s 硬截断）。

    返回 `(heur_budget_s, per_seed_cap_s)`：
    - `n_units < 10` 或极短预算：`(0.0, 0.0)`，直接走精确 CP-SAT；
    - `10..11` 台松框（`area >= 1.35 * body_area`）：分拨 `40%`（上限 `4.0s`）；
    - `12..40` 台中型块（`area >= 1.15 * body_area`）：彻底解除 `2.5s` 死上限，按台数动态分拨
      `50% ~ 64%` 预算给多核并发多随机种子 `摆块` 抢正例见证，同时保底预留 `36% ~ 50%` 预算给
      CP-SAT `精确块` 暖启动求解与 `relaxed_ignore` 严密证死；
    - `> 40` 台大块（`area >= 1.15 * body_area`）：分拨 `68%` 预算。
    """
    tb = float(total_budget)
    nu = int(n_units)
    if nu < 10 or tb < 0.75 or body_area <= 0:
        return (0.0, 0.0)
    if nu <= 11:
        if area < 1.35 * body_area:
            return (0.0, 0.0)
        hb = min(4.0, tb * 0.40)
        return (hb, hb)
    if area < 1.15 * body_area:
        return (0.0, 0.0)
    if nu <= 15 and tb < 6.0:
        ratio = 0.36
        seed_scale = 0.45
    elif nu <= 20:
        ratio = 0.50
        seed_scale = 0.52
    elif nu <= 32:
        ratio = 0.58
        seed_scale = 0.60
    elif nu <= 40:
        ratio = 0.64
        seed_scale = 0.65
    else:
        ratio = 0.68
        seed_scale = 0.70
    hb = tb * ratio
    per_seed = max(2.5, min(hb, seed_scale * nu))
    return (hb, per_seed)


def _terminate_popen_safely(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=0.15)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=0.15)
        except Exception:
            pass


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
    """在中大型块上调用原生 `下层` (`router.cpp`) 多核并发多随机种子抢正例见证（搜满即停，超时/失败严格 0 假割）。"""
    from time import sleep

    pmode = q_norm["供电"]["mode"]
    if pmode == "fixed_shared" and q_norm["供电"]["fixed_poles"]:
        return []
    if q_norm["供电"]["forbidden_poles"] or q_norm["边界规则"]["forbid_mouth_cells"]:
        return []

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

    tmp_base = Path(
        os.environ.get(
            "TMPDIR", Path.home() / "zmd-work" / "runs" / "分块重写" / "tmp"
        )
    )
    tmp_base.mkdir(parents=True, exist_ok=True)

    eff_budget = max(0.05, float(budget_s))
    deadline = monotonic() + eff_budget
    par_lanes = max(1, int(workers))
    n_units = sum(int(v) for v in q_norm["规格"].values()) + len(q_norm["成品箱"])
    seed_cap = (
        float(per_seed_cap_s)
        if per_seed_cap_s is not None and per_seed_cap_s > 0
        else max(2.5, min(eff_budget, max(3.0, 0.55 * max(10, n_units))))
    )

    witnesses: list[LeafWitness] = []
    seen_pin_sigs: set[tuple[int, ...]] = set()
    x0, y0, w, h = p_block["框"]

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
    if pmode == "relaxed_ignore":
        base_env["REAL_IGNORE_POWER"] = "1"

    with tempfile.TemporaryDirectory(prefix="leaf-heur-", dir=tmp_base) as td:
        tdir = Path(td)
        active: list[dict[str, Any]] = []
        trial_idx = 0

        def _launch_one() -> bool:
            nonlocal trial_idx
            while monotonic() < deadline - 0.08:
                cur_trial = trial_idx
                trial_idx += 1
                seed = int(base_seed + 101 * cur_trial)
                rem_now = deadline - monotonic()
                if rem_now < 0.08:
                    return False
                try:
                    units, nets, fixed = network(p_block, False, seed, (seed + cur_trial) % 2)
                    positions(
                        {"plot": [x0, y0, x0 + w - 1, y0 + h - 1]},
                        units,
                        nets,
                        fixed,
                        seed,
                        min(0.45, rem_now * 0.25),
                    )
                except Exception:
                    continue
                rem_after = deadline - monotonic()
                if rem_after < 0.06:
                    return False
                start_file = tdir / f"start_{cur_trial}_{seed}"
                prefix_file = tdir / f"fit_{cur_trial}_{seed}"
                best_file = tdir / f"fit_{cur_trial}_{seed}.best.state"
                err_file = tdir / f"fit_{cur_trial}_{seed}.stderr"
                best_file.unlink(missing_ok=True)
                mats = save_state(start_file, p_block, units, nets)
                run_s = max(0.06, min(seed_cap, rem_after - 0.01))
                restart_s = max(0.5, min(4.5, run_s * 0.35))
                soft_flag = "1" if (cur_trial % 3 == 1) else "0"
                try:
                    with open(err_file, "wb") as err_fh:
                        proc = subprocess.Popen(
                            [
                                str(router_bin),
                                str(start_file),
                                str(prefix_file),
                                str(seed),
                                str(round(run_s, 3)),
                                "8",
                                str(round(restart_s, 3)),
                                "0",
                                soft_flag,
                                "fit",
                            ],
                            stdout=subprocess.DEVNULL,
                            stderr=err_fh,
                            env=base_env,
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
                        "seed": seed,
                    }
                )
                return True
            return False

        try:
            for _ in range(par_lanes):
                if not _launch_one():
                    break

            while active and len(witnesses) < max_witnesses:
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
                                best_file, p_block, slot["units"], slot["mats"]
                            )
                            if pmode == "relaxed_ignore":
                                bodies = [
                                    {**b, "active": False}
                                    if b.get("kind") == "供电桩"
                                    else b
                                    for b in bodies
                                ]
                            wit = _build_leaf_witness(
                                q_norm, p_block, bodies, paths, engine="heuristic"
                            )
                            verify_leaf_contract_in_memory(q_norm, wit)
                            sig = tuple(p["口坐标"] for p in wit.pins)
                            if sig not in seen_pin_sigs:
                                seen_pin_sigs.add(sig)
                                witnesses.append(wit)
                        except Exception:
                            pass

                active = still_running
                if len(witnesses) >= max_witnesses or monotonic() >= deadline:
                    break
                while len(active) < par_lanes and monotonic() < deadline - 0.08:
                    if not _launch_one():
                        break
                if active and not made_progress:
                    sleep(0.015)
        finally:
            for slot in active:
                _terminate_popen_safely(slot["proc"])

    return witnesses[:max_witnesses]


def _apply_relaxed_warm_hints(b_src: Any, solver_src: cp.CpSolver, b_dst: Any) -> int:
    """将无桩松弛模型 `b_src` 搜出的可行机器摆位与走带软提示注入带供电模型 `b_dst`（0 硬约束篡改，100% 保持完备性）。"""
    hinted = 0
    active_place_keys: set[tuple[Any, ...]] = set()
    for v_s, body_s, _, _ in getattr(b_src, "places", ()):
        try:
            if solver_src.value(v_s) == 1:
                active_place_keys.add(
                    (
                        body_s.get("name"),
                        body_s.get("kind"),
                        body_s.get("x"),
                        body_s.get("y"),
                        body_s.get("d"),
                        body_s.get("axis"),
                        body_s.get("item"),
                    )
                )
        except Exception:
            continue

    for v_d, body_d, _, _ in getattr(b_dst, "places", ()):
        key = (
            body_d.get("name"),
            body_d.get("kind"),
            body_d.get("x"),
            body_d.get("y"),
            body_d.get("d"),
            body_d.get("axis"),
            body_d.get("item"),
        )
        val = 1 if key in active_place_keys else 0
        try:
            b_dst.m.add_hint(v_d, val)
            hinted += 1
        except Exception:
            pass

    for c_pt, v_belt_d in getattr(b_dst, "belt", {}).items():
        v_belt_s = b_src.belt.get(c_pt)
        if v_belt_s is not None:
            try:
                b_dst.m.add_hint(v_belt_d, int(solver_src.value(v_belt_s)))
            except Exception:
                pass

    for c_pt, v_br_d in getattr(b_dst, "bridge", {}).items():
        v_br_s = b_src.bridge.get(c_pt)
        if v_br_s is not None:
            try:
                b_dst.m.add_hint(v_br_d, int(solver_src.value(v_br_s)))
            except Exception:
                pass
    return hinted


def solve_leaf(
    q: dict[str, Any],
    budget_s: float,
    max_witnesses: int = 3,
    workers: int = 2,
    *,
    seed: int = 17,
) -> LeafResult:
    """无 `n > 10` 死禁令、无 `2.5s` 中型块启发式硬截断的多核自适应单块求解器。

    - 中小块及紧框直接走参数化 CP-SAT `Block`，并在可行时通过多样化边口割采集至多 `max_witnesses` 份见证；
    - 12~40 台中大松框按台数与 `budget_s` 动态分配多核多随机种子 C++ `摆块` 正例搜索时长（搜满即停）；
    - `摆块` 未搜出时，对 12+ 台带供电块先跑快速 `relaxed_ignore` 严密证死/暖启动探针，再跑完整 CP-SAT `精确块`；
    - 唯有零多样化排除约束的 CP-SAT 模型（原模型或严密松弛 `relaxed_ignore`）严格返回 `INFEASIBLE` 时，
      `proven_infeasible=True`；`摆块` 与 `UNKNOWN` 超时在任何并行模式下严格 0 永久割、0 单调封杀。
    """
    t0 = monotonic()
    qn = normalize_contract(q)
    _validate_contract_allow_tight_geom(qn)

    pmode = qn["供电"]["mode"]
    dmode = qn["边界规则"]["direct_mode"]
    allow_bridge = qn["边界规则"]["allow_boundary_bridge"]
    p_block = q_to_block_problem(qn)

    total_budget = max(0.05, float(budget_s))
    deadline = t0 + total_budget
    max_w = max(1, int(max_witnesses))
    n_workers = max(1, int(workers))

    n_units = sum(qn["规格"].values()) + len(qn["成品箱"])
    _, _, w, h = qn["框"]
    body_area = machine_body_area(qn, include_boxes=True)
    witnesses: list[LeafWitness] = []
    seen_pin_sigs: set[tuple[int, ...]] = set()

    heur_budget, per_seed_cap = compute_leaf_heuristic_budget(
        n_units, total_budget, w * h, body_area
    )
    if heur_budget > 0.0:
        heur_wits = _try_heuristic_lower(
            qn,
            p_block,
            heur_budget,
            max_w,
            workers=n_workers,
            base_seed=int(seed),
            per_seed_cap_s=per_seed_cap,
        )
        for hw in heur_wits:
            sig = tuple(p["口坐标"] for p in hw.pins)
            if sig not in seen_pin_sigs:
                seen_pin_sigs.add(sig)
                witnesses.append(hw)
        if (
            len(witnesses) >= max_w
            or (witnesses and n_units >= 18)
            or monotonic() >= deadline - 0.05
        ):
            if witnesses:
                return LeafResult(
                    status="FEASIBLE",
                    witnesses=witnesses[:max_w],
                    proven_infeasible=False,
                    power_mode=pmode,
                    direct_mode=dmode,
                    allow_boundary_bridge=allow_bridge,
                    elapsed_s=round(monotonic() - t0, 4),
                    engine="heuristic",
                    stats={
                        "heuristic_witnesses": len(witnesses),
                        "heur_budget_s": round(heur_budget, 3),
                        "workers": n_workers,
                    },
                )

    exact_model, exact_driver = _load_exact_engine()
    rem = deadline - monotonic()
    if rem <= 0.02 and not witnesses:
        return LeafResult(
            status="UNKNOWN",
            witnesses=[],
            proven_infeasible=False,
            power_mode=pmode,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=round(monotonic() - t0, 4),
            engine="exact",
            stats={"reason": "budget_exhausted_before_cp"},
        )

    # 12+ 台带供电中型块若摆块未搜出正例：先分出约 32% 剩余预算跑无桩 relaxed_ignore 严密证死 / 暖启动探针
    warm_rel_pair: tuple[Any, cp.CpSolver] | None = None
    if not witnesses and n_units >= 12 and pmode != "relaxed_ignore" and rem >= 5.0:
        probe_s = min(4.5, rem * 0.32)
        b_rel = exact_model.Block(
            p_block,
            order=False,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            power_mode="relaxed_ignore",
        )
        s_rel = cp.CpSolver()
        s_rel.parameters.num_workers = n_workers
        s_rel.parameters.max_time_in_seconds = probe_s
        st_rel = s_rel.solve(b_rel.m)
        if st_rel == cp.INFEASIBLE:
            return LeafResult(
                status="INFEASIBLE",
                witnesses=[],
                proven_infeasible=True,
                power_mode="relaxed_ignore",
                direct_mode=dmode,
                allow_boundary_bridge=allow_bridge,
                elapsed_s=round(monotonic() - t0, 4),
                engine="exact",
                stats={
                    "cp_status": "INFEASIBLE",
                    "proof_stage": "relaxed_ignore_fast_probe",
                    "variables": len(b_rel.m.proto.variables),
                    "constraints": len(b_rel.m.proto.constraints),
                },
            )
        if st_rel in (cp.OPTIMAL, cp.FEASIBLE):
            warm_rel_pair = (b_rel, s_rel)

    rem = deadline - monotonic()
    if rem <= 0.02 and not witnesses:
        return LeafResult(
            status="UNKNOWN",
            witnesses=[],
            proven_infeasible=False,
            power_mode=pmode,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=round(monotonic() - t0, 4),
            engine="exact",
            stats={"reason": "budget_exhausted_after_relax_probe"},
        )

    b = exact_model.Block(
        p_block,
        order=False,
        direct_mode=dmode,
        allow_boundary_bridge=allow_bridge,
        power_mode=pmode,
    )
    warm_hint_count = 0
    if warm_rel_pair is not None:
        warm_hint_count = _apply_relaxed_warm_hints(
            warm_rel_pair[0], warm_rel_pair[1], b
        )

    has_flex_seams = any(
        r["段"][0] < r["段"][1] and r.get("格") is None for r in qn["过界带"]
    )
    # 若已有启发式见证且继续用 CP-SAT 补采不同口位见证，先排除已采口位签名（并标记 model_has_diversity_cuts=True 严禁判原题无解）
    model_has_diversity_cuts = False
    if witnesses and has_flex_seams:
        for hw in witnesses:
            hw_coords = {
                (idx_p, int(pin_row["口坐标"]))
                for idx_p, pin_row in enumerate(hw.pins)
            }
            match_vars = []
            for ids, c_pt, d_idx, _, _, v_pin in b.pins:
                g_coord = c_pt[1] if d_idx % 2 else c_pt[0]
                if any((pid, g_coord) in hw_coords for pid in ids):
                    match_vars.append(v_pin)
            if match_vars:
                b.m.add(sum(match_vars) <= len(match_vars) - 1)
                model_has_diversity_cuts = True

    want_more = max_w - len(witnesses)

    if want_more > 0 and rem > 0.02:
        first_share = rem if (want_more == 1 or not has_flex_seams) else max(0.15, rem * 0.68)
        solver = cp.CpSolver()
        solver.parameters.num_workers = n_workers
        solver.parameters.max_time_in_seconds = min(rem, first_share)
        st = solver.solve(b.m)

        if st == cp.INFEASIBLE and not witnesses and not model_has_diversity_cuts:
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
                    "warm_hints": warm_hint_count,
                    "variables": len(b.m.proto.variables),
                    "constraints": len(b.m.proto.constraints),
                },
            )

        if st in (cp.OPTIMAL, cp.FEASIBLE):
            bodies, raw_nets, _ = exact_driver.decode(b, solver, prune_poles=True)
            wit = _build_leaf_witness(qn, p_block, bodies, raw_nets, engine="exact")
            verify_leaf_contract_in_memory(qn, wit)
            sig = tuple(p["口坐标"] for p in wit.pins)
            if sig not in seen_pin_sigs:
                seen_pin_sigs.add(sig)
                witnesses.append(wit)

            # 继续采集不同边口格位的多样化见证（此时模型已注入排除子句，后续无解绝不算原题无解）
            while (
                len(witnesses) < max_w
                and has_flex_seams
                and (deadline - monotonic()) > 0.06
            ):
                active_pin_vars = [
                    v for _, _, _, _, _, v in b.pins if solver.value(v)
                ]
                if not active_pin_vars:
                    break
                b.m.add(sum(active_pin_vars) <= len(active_pin_vars) - 1)
                rem_loop = deadline - monotonic()
                left_slots = max(1, max_w - len(witnesses))
                s_next = cp.CpSolver()
                s_next.parameters.num_workers = n_workers
                s_next.parameters.max_time_in_seconds = max(0.05, rem_loop / left_slots)
                st_next = s_next.solve(b.m)
                if st_next not in (cp.OPTIMAL, cp.FEASIBLE):
                    break
                solver = s_next
                bodies_n, raw_nets_n, _ = exact_driver.decode(
                    b, solver, prune_poles=True
                )
                wit_n = _build_leaf_witness(
                    qn, p_block, bodies_n, raw_nets_n, engine="exact"
                )
                verify_leaf_contract_in_memory(qn, wit_n)
                sig_n = tuple(p["口坐标"] for p in wit_n.pins)
                if sig_n not in seen_pin_sigs:
                    seen_pin_sigs.add(sig_n)
                    witnesses.append(wit_n)

    if witnesses:
        return LeafResult(
            status="FEASIBLE",
            witnesses=witnesses[:max_w],
            proven_infeasible=False,
            power_mode=pmode,
            direct_mode=dmode,
            allow_boundary_bridge=allow_bridge,
            elapsed_s=round(monotonic() - t0, 4),
            engine=witnesses[0].engine,
            stats={"witness_count": len(witnesses), "warm_hints": warm_hint_count},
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
        stats={"cp_status": "UNKNOWN", "warm_hints": warm_hint_count},
    )


def prove_relaxation_infeasible(
    q: dict[str, Any],
    budget_s: float,
    workers: int = 1,
    *,
    drop_pin_slots: bool = False,
    drop_seam_forbids: bool = True,
) -> bool:
    """单核/多核严密无桩放宽证死器（专供 `CutLibrary` 提炼零误杀永久宽割与冷重解复核）。

    - 强制忽略供电（`relaxed_ignore`）并清空 `fixed_poles` / `forbidden_poles`
      （若调用方显式传入 `供电.mode == "self_contained"` 且无外部桩限制，仅在 `self_contained` 作用域冷重解时保留）；
    - `drop_seam_forbids=True` 时清空跨缝临时 `forbid_mouth_cells`；
    - `drop_pin_slots=True` 时清空所有 `过界带.格` 并将 `段` 放宽为整条块边；
    - 唯有 CP-SAT 严格返回 `INFEASIBLE` 时返回 `True`，其余一律返回 `False`。
    """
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
    x0, y0, w, h = (int(v) for v in q_rel["框"])
    if drop_pin_slots:
        for pin in q_rel.get("过界带") or []:
            pin["格"] = None
            side = str(pin["边"])
            pin["段"] = (
                [y0, y0 + h - 1] if side in ("左", "右") else [x0, x0 + w - 1]
            )

    qn = normalize_contract(q_rel)
    try:
        _validate_contract_allow_tight_geom(qn)
    except ValueError:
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
    solver = cp.CpSolver()
    solver.parameters.num_workers = max(1, int(workers))
    solver.parameters.max_time_in_seconds = max(0.01, float(budget_s))
    st = solver.solve(b.m)
    return st == cp.INFEASIBLE
