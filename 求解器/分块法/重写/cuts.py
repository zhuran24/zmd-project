"""完备永久宽割库 CutLibrary（零误杀、保底先入库、单轴/整面消融、纯静态对角转置）。

严守《分层求解思考.txt》第一节第 2 条完备性铁律：
1. 唯有严密放宽模型经 CP-SAT 严格返回 INFEASIBLE 方可入库；
   UNKNOWN 超时与启发式搜索（摆块）严格 0 永久割、0 多轮单调封杀。
2. L1 无桩刚体装箱割彻底移除 wall_landings（放行 w=1 贴墙直出条与任意 47 种空隙），
   空地签名升级为局部截交子矩形列表 [[rx_rel, ry_rel, rw, rh], ...]，3x3 成品箱计入 3x3 刚体下界。
3. exact_relaxed 宽割显式绑定 (boxes, direct_mode, allow_boundary_bridge,
   allow_product_merge, half_leaf_three_way, power_scope) 全部前提签名；
   带跨缝临时冲突禁格（forbid_mouth_cells / 非忽略供电下的 forbidden_poles）的局部死因绝不入全局库。
4. 保底先入库，再做单轴 w/h -> 根框尺寸及窄段 -> 整面消融，绝不因提宽超时丢弃已证无解。
5. 主对角线转置对称仅对无固定边物（无墙口/核心/空地）的纯静态割启用，严禁用于任何动态判据。
"""

from __future__ import annotations

from collections import Counter
import copy
from hashlib import sha256
import itertools
import json
import os
from pathlib import Path
import sqlite3
from time import monotonic
from typing import Callable

from ortools.sat.python import cp_model as cp

SIZES3: tuple[tuple[int, int], ...] = ((3, 3), (5, 5), (6, 4))
SIDES: tuple[str, ...] = ("上", "右", "下", "左")
DIAG_SIDE: dict[str, str] = {"上": "左", "左": "上", "右": "下", "下": "右"}
DIRECT_RANK: dict[str, int] = {"none": 0, "out_only": 1, "both": 2}

MACHINE_SHAPE_INDEX: dict[str, int] = {
    "精炼炉": 0,
    "粉碎机": 0,
    "塑形机": 0,
    "配件机": 0,
    "协议储存箱": 0,
    "种植机": 1,
    "采种机": 1,
    "研磨机": 2,
    "封装机": 2,
    "灌装机": 2,
}

_SPEC_SHAPE_CACHE: dict[str, int] | None = None


def _spec_shape_map() -> dict[str, int]:
    global _SPEC_SHAPE_CACHE
    if _SPEC_SHAPE_CACHE is not None:
        return _SPEC_SHAPE_CACHE
    catalog_path = Path(__file__).resolve().parents[1] / "规格清单" / "规格表.json"
    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    mapping: dict[str, int] = {}
    for row in data["制造规格"]:
        mapping[row["编号"]] = MACHINE_SHAPE_INDEX[row["机型"]]
    _SPEC_SHAPE_CACHE = mapping
    return mapping


_ATOMIC_COUNTER = itertools.count(1)


def canonical_digest(obj: object) -> str:
    payload = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def atomic_write_bytes(target: Path, payload: bytes) -> None:
    """写同目录隐藏临时文件 + fsync + os.replace 原子落盘，任意时刻强杀绝不产生半截损坏文件。"""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    seq = next(_ATOMIC_COUNTER)
    tmp_path = target.parent / f".{target.name}.{os.getpid()}.{seq}.part"
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        view = memoryview(payload)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    else:
        os.close(fd)
    os.replace(tmp_path, target)


def atomic_write_json(target: Path, obj: object) -> None:
    """以格式化 JSON 原子覆盖写入目标路径（先写临时文件 fsync 再 os.replace）。"""
    txt = json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write_bytes(Path(target), txt.encode("utf-8"))


def append_jsonl_durable(target: Path, record: dict) -> None:
    """单行 JSONL 追加写入并立即 fsync，适配云端抢占式实例增量持久化。"""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = (
        json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        view = memoryview(line)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
    finally:
        os.close(fd)


def load_jsonl_resilient(
    target: Path, *, repair_torn_tail: bool = True
) -> list[dict]:
    """容错加载 JSONL：若上次进程在写最后一行途中被 SIGKILL 强杀留下半截残行，自动剥离残行并原子修复文件尾。"""
    target = Path(target)
    if not target.is_file():
        return []
    raw = target.read_bytes()
    if not raw:
        return []

    records: list[dict] = []
    clean_lines: list[bytes] = []
    needs_repair = not raw.endswith(b"\n")
    raw_lines = raw.splitlines()
    for idx, b_line in enumerate(raw_lines):
        stripped = b_line.strip()
        if not stripped:
            continue
        is_unterminated_last = (idx == len(raw_lines) - 1) and (not raw.endswith(b"\n"))
        if is_unterminated_last:
            # 未以换行符收尾的尾部字节视为未提交残行，严格丢弃防半截 JSON 凑巧合法或污染下一行追加
            needs_repair = True
            continue
        try:
            obj = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            needs_repair = True
            continue
        if isinstance(obj, dict):
            records.append(obj)
            clean_lines.append(stripped + b"\n")
        else:
            needs_repair = True

    if needs_repair and repair_torn_tail:
        atomic_write_bytes(target, b"".join(clean_lines))
    return records


def root_dims(q: dict) -> tuple[int, int]:
    rk = q.get("根框")
    if isinstance(rk, (list, tuple)) and len(rk) == 2:
        return int(rk[0]), int(rk[1])
    return 70, 70


def normalize_boxes(q: dict) -> list[list]:
    """统一新旧契约的协议储存箱签名：[[品, [[货, 速], ...]], ...]。"""
    raw = q.get("成品箱") or []
    normalized: list[list] = []
    for box in raw:
        if "带" in box:
            lanes = sorted([str(it), int(rt)] for it, rt in box["带"])
            item = str(box.get("品") or (lanes[0][0] if lanes else ""))
        elif "收货" in box:
            lanes = sorted(
                [str(r["货"]), int(r["速"])]
                for r in box["收货"]
                for _ in range(int(r.get("数", 1)))
            )
            item = str(box.get("品") or (lanes[0][0] if lanes else ""))
        else:
            lanes = []
            item = str(box.get("品", ""))
        normalized.append([item, lanes])
    normalized.sort()
    return normalized


def rigid_shape_counts(q: dict) -> list[int]:
    """返回 [n_3x3_含成品箱, n_5x5, n_6x4]。"""
    try:
        from .bare_table import rigid_counts  # type: ignore

        c0, c1, c2 = rigid_counts(q)
        return [int(c0), int(c1), int(c2)]
    except Exception:
        pass
    smap = _spec_shape_map()
    counts = [0, 0, 0]
    for spec_name, n in (q.get("规格") or {}).items():
        if n:
            counts[smap[spec_name]] += int(n)
    counts[0] += len(q.get("成品箱") or [])
    return counts


def _wall_local_offset(q: dict, side: str, raw_pos: int, legacy_row: bool) -> int:
    x0, y0, _, _ = (int(v) for v in q["框"])
    base = y0 if side == "左" else x0
    if legacy_row:
        return int(raw_pos)
    # 统一契约 #11 中 墙口["起"] 恒为全局屏幕坐标
    return int(raw_pos - base)


def extract_local_walls(q: dict) -> list[list]:
    """提取块内墙口为排序后的局部签名：[[side, local_t, ore, depth_tag], ...]。

    左墙口占局部 [0, local_t, 1, 3]（depth_tag = 0）；
    底墙口占局部 [local_t, h - 1, 3, 1]（depth_tag = h - 1）。
    """
    _, _, w, h = (int(v) for v in q["框"])
    legacy_q = "版本" in q
    out: list[list] = []
    for row in q.get("墙口") or []:
        side = str(row["边"])
        ore = str(row["矿"])
        count = int(row.get("数", 1))
        is_legacy = legacy_q or ("数" in row)
        base_t = _wall_local_offset(q, side, int(row["起"]), is_legacy)
        for j in range(count):
            t = base_t + 3 * j
            depth = (h - 1) if side == "下" else 0
            out.append([side, int(t), ore, int(depth)])
    out.sort()
    return out


def extract_local_core(q: dict) -> dict | None:
    core = q.get("核心")
    if not core:
        return None
    x0, y0, _, _ = (int(v) for v in q["框"])
    pos = core.get("左上") if "左上" in core else core.get("位置")
    if pos is None:
        raise ValueError("核心缺少 左上/位置 坐标")
    axis = str(core.get("取货轴") or core.get("出矿轴") or "")
    ores = sorted(
        [str(r["矿"]), int(r["数"]), str(r.get("边", ""))]
        for r in (core.get("出矿") or [])
        if int(r.get("数", 0)) > 0
    )
    sinks = sorted(
        [str(r["货"]), int(r["速"]), int(r.get("数", 1))]
        for r in (core.get("收货") or [])
        if int(r.get("数", 1)) > 0
    )
    return {
        "rel_pos": [int(pos[0]) - x0, int(pos[1]) - y0],
        "取货轴": axis,
        "出矿": ores,
        "收货": sinks,
    }


def extract_local_reserves(q: dict) -> list[list[int]]:
    """提取与本块截交后的全部空地子矩形局部坐标 [[rx_rel, ry_rel, rw, rh], ...]。"""
    raw = q.get("空地")
    if not raw:
        return []
    x0, y0, w, h = (int(v) for v in q["框"])
    rects_global: list[tuple[int, int, int, int]] = []
    if (
        isinstance(raw, (list, tuple))
        and len(raw) == 2
        and all(isinstance(v, int) for v in raw)
    ):
        rects_global.append((int(raw[0]), int(raw[1]), 6, 6))
    elif (
        isinstance(raw, (list, tuple))
        and len(raw) == 4
        and all(isinstance(v, int) for v in raw)
    ):
        rects_global.append((int(raw[0]), int(raw[1]), int(raw[2]), int(raw[3])))
    else:
        for item in raw:
            if len(item) == 2:
                rects_global.append((int(item[0]), int(item[1]), 6, 6))
            else:
                rects_global.append((int(item[0]), int(item[1]), int(item[2]), int(item[3])))

    local_rects: list[list[int]] = []
    for rx, ry, rw, rh in rects_global:
        ix0 = max(x0, rx)
        iy0 = max(y0, ry)
        ix1 = min(x0 + w, rx + rw)
        iy1 = min(y0 + h, ry + rh)
        if ix0 < ix1 and iy0 < iy1:
            local_rects.append([ix0 - x0, iy0 - y0, ix1 - ix0, iy1 - iy0])
    local_rects.sort()
    return local_rects


def extract_fixture(q: dict, *, geometry_only: bool = False) -> dict:
    """提取局部固定物签名。

    geometry_only=True（用于 L1 刚体装箱割）时，不绑矿种、不绑核心轴向与配方，
    使 L1 割在 100% 严密前提下覆盖任意矿种置换与核心转向！
    """
    walls = extract_local_walls(q)
    core = extract_local_core(q)
    reserves = extract_local_reserves(q)
    if geometry_only:
        geom_walls = sorted([s, t, "", d] for s, t, _, d in walls)
        geom_core = {"rel_pos": core["rel_pos"]} if core is not None else None
        return {"walls": geom_walls, "core": geom_core, "reserves": reserves}
    return {"walls": walls, "core": core, "reserves": reserves}


def fixture_is_empty(fixture: dict) -> bool:
    return (
        not fixture.get("walls")
        and fixture.get("core") is None
        and not fixture.get("reserves")
    )


def fixed_obstacle_rects(fixture: dict) -> list[tuple[int, int, int, int]]:
    """将局部 fixture 转为块内 2D 刚体障碍矩形列表 (rx, ry, rw, rh)。0 wall_landings！"""
    rects: list[tuple[int, int, int, int]] = []
    for side, t, _, depth in fixture.get("walls") or []:
        if side == "左":
            rects.append((0, int(t), 1, 3))
        else:
            rects.append((int(t), int(depth), 3, 1))
    core = fixture.get("core")
    if core is not None:
        cx, cy = core["rel_pos"]
        rects.append((int(cx), int(cy), 9, 9))
    for rx, ry, rw, rh in fixture.get("reserves") or []:
        rects.append((int(rx), int(ry), int(rw), int(rh)))
    return rects


def extract_face(q: dict) -> list[list]:
    counts = Counter(
        (str(r["边"]), str(r["向"]), str(r["货"]), int(r["速"]))
        for r in (q.get("过界带") or [])
    )
    return [[s, io, it, rt, int(n)] for (s, io, it, rt), n in sorted(counts.items())]


def extract_local_pin_Windows(q: dict) -> list[list] | None:
    """检查过界带是否有窄于整边的段或钉死格。若全部整边自由则返回 None。"""
    x0, y0, w, h = (int(v) for v in q["框"])
    restricted = False
    windows: list[list] = []
    for r in q.get("过界带") or []:
        side = str(r["边"])
        base = y0 if side in ("左", "右") else x0
        span = h if side in ("左", "右") else w
        slot = r.get("格")
        seg = r.get("段")
        if slot is not None:
            s_val = int(slot)
            # 旧合同("版本" in q)中 "格" 为局部偏移，新契约 #11 中恒为全局坐标
            if "版本" in q and "段" not in r:
                lo_rel = hi_rel = s_val
            else:
                lo_rel = hi_rel = s_val - base
            restricted = True
        elif seg is not None:
            lo_rel = max(0, int(seg[0]) - base)
            hi_rel = min(span - 1, int(seg[1]) - base)
            if lo_rel > 0 or hi_rel < span - 1:
                restricted = True
        else:
            lo_rel, hi_rel = 0, span - 1
        windows.append(
            [side, str(r["向"]), str(r["货"]), int(r["速"]), int(lo_rel), int(hi_rel)]
        )
    if not restricted:
        return None
    windows.sort()
    return windows


def extract_boundary_assumptions(q: dict) -> dict:
    power = q.get("供电") or {}
    boundary = q.get("边界规则") or {}
    # 历史契约默认 direct_mode="out_only", allow_boundary_bridge=False
    default_direct = "both" if "边界规则" in q else "out_only"
    return {
        "power_mode": str(power.get("mode", "self_contained")),
        "has_fixed_poles": bool(power.get("fixed_poles") or q.get("现有桩")),
        "has_forbidden_poles": bool(power.get("forbidden_poles")),
        "direct_mode": str(boundary.get("direct_mode", default_direct)),
        "allow_boundary_bridge": bool(boundary.get("allow_boundary_bridge", False)),
        "allow_product_merge": bool(boundary.get("allow_product_merge", False)),
        "half_leaf_three_way": bool(boundary.get("half_leaf_three_way", False)),
        "has_forbid_mouths": bool(boundary.get("forbid_mouth_cells") or q.get("禁用格")),
    }


def solve_l1_rigid_pack(
    w: int,
    h: int,
    shapes: list[int] | tuple[int, int, int],
    fixed_rects: list[tuple[int, int, int, int]] | tuple[tuple[int, int, int, int], ...] = (),
    timeout_s: float = 0.10,
) -> str:
    """无桩、无 wall_landings 的纯 2D 刚体不重叠 CP-SAT 判定器。"""
    if w <= 0 or h <= 0:
        return "INFEASIBLE"
    # 固定障碍越界或两两重叠直接无解
    for i, (rx, ry, rw, rh) in enumerate(fixed_rects):
        if rx < 0 or ry < 0 or rx + rw > w or ry + rh > h:
            return "INFEASIBLE"
        for ox, oy, ow, oh in fixed_rects[:i]:
            if not (rx + rw <= ox or ox + ow <= rx or ry + rh <= oy or oy + oh <= ry):
                return "INFEASIBLE"
    fixed_area = sum(rw * rh for _, _, rw, rh in fixed_rects)
    body_area = sum(a * b * int(n) for (a, b), n in zip(SIZES3, shapes))
    if fixed_area + body_area > w * h:
        return "INFEASIBLE"
    if body_area == 0:
        return "FEASIBLE"

    try:
        from .bare_table import pack_rigid_2d  # type: ignore

        return str(pack_rigid_2d(w, h, (int(shapes[0]), int(shapes[1]), int(shapes[2])), fixed_rects, timeout_s))
    except Exception:
        pass

    if timeout_s <= 0:
        return "UNKNOWN"
    m = cp.CpModel()
    xs = [m.new_fixed_size_interval_var(rx, rw, "") for rx, _, rw, _ in fixed_rects]
    ys = [m.new_fixed_size_interval_var(ry, rh, "") for _, ry, _, rh in fixed_rects]
    for (a, b), count in zip(SIZES3, shapes):
        prev_key = None
        for _ in range(int(count)):
            if a == b:
                if a > w or b > h:
                    return "INFEASIBLE"
                x = m.new_int_var(0, w - a, "")
                y = m.new_int_var(0, h - b, "")
                xs.append(m.new_fixed_size_interval_var(x, a, ""))
                ys.append(m.new_fixed_size_interval_var(y, b, ""))
            else:
                can0 = a <= w and b <= h
                can1 = b <= w and a <= h
                if not can0 and not can1:
                    return "INFEASIBLE"
                rot = m.new_bool_var("")
                if not can0:
                    m.add(rot == 1)
                elif not can1:
                    m.add(rot == 0)
                x = m.new_int_var(0, w - min(a, b), "")
                y = m.new_int_var(0, h - min(a, b), "")
                u = m.new_int_var(min(a, b), w, "")
                v = m.new_int_var(min(a, b), h, "")
                dx = a + (b - a) * rot
                dy = b + (a - b) * rot
                xs.append(m.new_interval_var(x, dx, u, ""))
                ys.append(m.new_interval_var(y, dy, v, ""))
            key = x * (h + 1) + y
            if prev_key is not None:
                m.add(key > prev_key)
            prev_key = key
    m.add_no_overlap_2d(xs, ys)
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 317
    solver.parameters.stop_after_first_solution = True
    solver.parameters.max_time_in_seconds = max(0.005, float(timeout_s))
    code = solver.solve(m)
    if code == cp.INFEASIBLE:
        return "INFEASIBLE"
    if code in (cp.OPTIMAL, cp.FEASIBLE):
        return "FEASIBLE"
    return "UNKNOWN"


def variants(rule: dict) -> list[dict]:
    """展开纯静态无固定边物宽割的主对角线转置变体 (x, y) -> (y, x)。"""
    out = [rule]
    if not rule.get("static_only", True):
        return out
    if not fixture_is_empty(rule["fixture"]):
        return out
    if rule.get("pinned_segments") is not None:
        return out

    flipped = dict(rule)
    flipped["w"] = rule["h"]
    flipped["h"] = rule["w"]
    if rule.get("face"):
        flipped["face"] = sorted(
            [DIAG_SIDE[side], io, item, rate, n]
            for side, io, item, rate, n in rule["face"]
        )
    if flipped != rule:
        out.append(flipped)
    return out


def _windows_subsumed(
    rule_windows: list[list] | None, target_windows: list[list] | None, target_q: dict
) -> bool:
    """若 rule 依赖局部窄段 rule_windows，检查 target 的每个同标签口是否完全落入对应窄段内。"""
    if rule_windows is None:
        return True
    eff_target = target_windows
    if eff_target is None:
        _, _, w, h = (int(v) for v in target_q["框"])
        eff_target = sorted(
            [
                str(r["边"]),
                str(r["向"]),
                str(r["货"]),
                int(r["速"]),
                0,
                (h if str(r["边"]) in ("左", "右") else w) - 1,
            ]
            for r in (target_q.get("过界带") or [])
        )
    if len(eff_target) != len(rule_windows):
        return False
    # 同标签逐条或二分图包含判定
    used = [False] * len(rule_windows)
    for ts, tio, tit, trt, tlo, thi in eff_target:
        matched = False
        for j, (rs, rio, rit, rrt, rlo, rhi) in enumerate(rule_windows):
            if (
                not used[j]
                and (ts, tio, tit, trt) == (rs, rio, rit, rrt)
                and rlo <= tlo
                and thi <= rhi
            ):
                used[j] = True
                matched = True
                break
        if not matched:
            return False
    return True


def assumptions_imply_query(rule: dict, q: dict) -> bool:
    """检查 rule 的放宽前提是否覆盖查询块 q 的前提（防止窄前提误杀宽模式真解）。"""
    if rule["kind"] == "L1":
        return True
    q_asm = extract_boundary_assumptions(q)
    scope = rule.get("power_scope", "relaxed_ignore")
    if scope == "self_contained":
        if q_asm["power_mode"] != "self_contained" or q_asm["has_fixed_poles"]:
            return False
    elif scope != "relaxed_ignore":
        return False

    r_direct = DIRECT_RANK[rule.get("direct_mode", "both")]
    q_direct = DIRECT_RANK.get(q_asm["direct_mode"], 2)
    if r_direct < q_direct:
        return False

    for flag in ("allow_boundary_bridge", "allow_product_merge", "half_leaf_three_way"):
        if q_asm[flag] and not bool(rule.get(flag, False)):
            return False
    return True


def rule_matches_contract(variant_rule: dict, q: dict) -> bool:
    """判断单个已展开变体 variant_rule 是否严格排除子块契约 q。"""
    _, _, qw, qh = (int(v) for v in q["框"])
    rw, rh = variant_rule.get("w"), variant_rule.get("h")

    if variant_rule["kind"] == "L1":
        if rw is not None and qw > int(rw):
            return False
        if rh is not None and qh > int(rh):
            return False
        q_fix = extract_fixture(q, geometry_only=True)
        if q_fix != variant_rule["fixture"]:
            return False
        q_shapes = rigid_shape_counts(q)
        return all(a >= b for a, b in zip(q_shapes, variant_rule["shapes"]))

    # kind == "exact_relaxed"
    if not assumptions_imply_query(variant_rule, q):
        return False
    has_face = bool(variant_rule.get("face"))
    if has_face:
        if rw is not None and qw != int(rw):
            return False
        if rh is not None and qh != int(rh):
            return False
    else:
        if rw is not None and qw > int(rw):
            return False
        if rh is not None and qh > int(rh):
            return False

    q_fix = extract_fixture(q, geometry_only=False)
    if q_fix != variant_rule["fixture"]:
        return False
    q_specs = {k: int(v) for k, v in (q.get("规格") or {}).items() if int(v) > 0}
    if q_specs != variant_rule.get("specs", {}):
        return False
    if normalize_boxes(q) != variant_rule.get("boxes", []):
        return False
    if extract_face(q) != variant_rule.get("face", []):
        return False
    q_win = extract_local_pin_Windows(q)
    return _windows_subsumed(variant_rule.get("pinned_segments"), q_win, q)


def rule_subsumes(broad: dict, narrow: dict) -> bool:
    """判断同向宽割 broad 是否完全逻辑蕴含 narrow（用于活跃池消冗余）。"""
    if broad["kind"] == "L1" and narrow["kind"] == "L1":
        if broad["fixture"] != narrow["fixture"]:
            return False
        for k in ("w", "h"):
            bk, nk = broad.get(k), narrow.get(k)
            if bk is not None and (nk is None or int(nk) > int(bk)):
                return False
        return all(b <= n for b, n in zip(broad["shapes"], narrow["shapes"]))

    if broad["kind"] == "exact_relaxed" and narrow["kind"] == "exact_relaxed":
        if (
            broad["fixture"] != narrow["fixture"]
            or broad.get("specs") != narrow.get("specs")
            or broad.get("boxes") != narrow.get("boxes")
            or broad.get("face") != narrow.get("face")
        ):
            return False
        if broad.get("power_scope") == "self_contained" and narrow.get("power_scope") != "self_contained":
            return False
        if DIRECT_RANK[broad.get("direct_mode", "both")] < DIRECT_RANK[narrow.get("direct_mode", "both")]:
            return False
        for flag in ("allow_boundary_bridge", "allow_product_merge", "half_leaf_three_way"):
            if bool(narrow.get(flag, False)) and not bool(broad.get(flag, False)):
                return False
        if broad.get("pinned_segments") is not None and broad.get("pinned_segments") != narrow.get("pinned_segments"):
            return False
        has_face = bool(broad.get("face"))
        for k in ("w", "h"):
            bk, nk = broad.get(k), narrow.get(k)
            if bk is None:
                continue
            if nk is None:
                return False
            if has_face and int(bk) != int(nk):
                return False
            if not has_face and int(nk) > int(bk):
                return False
        return True
    return False


class CutLibrary:
    """全层级直通共享的完备永久宽割库（原生支持 JSONL 原子增量落盘、断点恢复与 SQLite 持久化）。"""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        jsonl_path: Path | str | None = None,
        load_existing: bool = True,
    ):
        self.db_path: Path | None = None
        self.jsonl_path: Path | None = Path(jsonl_path) if jsonl_path is not None else None
        self.db: sqlite3.Connection | None = None
        self.rules: dict[str, dict] = {}
        self.evidence_map: dict[str, dict] = {}
        self._active_variants: list[tuple[str, dict]] = []

        if db_path is not None:
            p = Path(db_path)
            if p.suffix == ".jsonl":
                self.jsonl_path = p
            elif p.is_dir() or p.suffix == "":
                self.jsonl_path = p / "cuts.jsonl"
            else:
                self.db_path = p

        if self.jsonl_path is not None:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            if load_existing and self.jsonl_path.is_file():
                for rec in load_jsonl_resilient(self.jsonl_path, repair_torn_tail=True):
                    rule = rec.get("rule")
                    ev = rec.get("evidence")
                    if not isinstance(rule, dict) or not isinstance(ev, dict):
                        continue
                    try:
                        self._validate_evidence(rule, ev)
                    except ValueError:
                        continue
                    clean_rule = {k: v for k, v in rule.items() if k != "id"}
                    cid = canonical_digest(clean_rule)
                    if rec.get("id") and rec["id"] != cid:
                        continue
                    self._index_rule(cid, clean_rule, ev)
            elif not load_existing and self.jsonl_path.exists():
                atomic_write_bytes(self.jsonl_path, b"")

        if self.db_path is not None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(str(self.db_path), timeout=30.0)
            self.db.execute(
                """
                CREATE TABLE IF NOT EXISTS cuts (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    rule TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    source TEXT NOT NULL
                )
                """
            )
            if load_existing:
                for cid, r_txt, ev_txt in self.db.execute(
                    "SELECT id, rule, evidence FROM cuts ORDER BY rowid"
                ):
                    rule = json.loads(r_txt)
                    ev = json.loads(ev_txt)
                    self._validate_evidence(rule, ev)
                    clean_rule = {k: v for k, v in rule.items() if k != "id"}
                    self._index_rule(cid, clean_rule, ev)

    @classmethod
    def from_run_dir(cls, run_dir: Path | str, *, resume: bool = True) -> "CutLibrary":
        """从检查点运行目录构建或恢复完备永久宽割库（读写 run_dir/cuts.jsonl）。"""
        rdir = Path(run_dir)
        rdir.mkdir(parents=True, exist_ok=True)
        return cls(jsonl_path=rdir / "cuts.jsonl", load_existing=resume)

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None

    def __len__(self) -> int:
        return len(self.rules)

    def active_variants(self) -> list[tuple[str, dict]]:
        return list(self._active_variants)

    def _validate_evidence(self, rule: dict, evidence: dict) -> None:
        if evidence.get("engine") != "CP-SAT":
            raise ValueError(f"严禁非 CP-SAT 引擎结论入永久割库: {evidence.get('engine')}")
        if evidence.get("status") != "INFEASIBLE":
            raise ValueError(f"严禁非 INFEASIBLE 结论入永久割库: {evidence.get('status')}")
        if not rule.get("static_only", True):
            raise ValueError("永久几何割库仅接纳 static_only=True 的纯静态无解证明")
        if rule.get("kind") not in ("L1", "exact_relaxed"):
            raise ValueError(f"未知的永久割类型: {rule.get('kind')}")

    def _index_rule(self, cid: str, rule: dict, evidence: dict) -> None:
        self.rules[cid] = rule
        self.evidence_map[cid] = evidence
        for var in variants(rule):
            var_with_id = dict(var, id=cid)
            if any(rule_subsumes(existing, var_with_id) for _, existing in self._active_variants):
                continue
            self._active_variants = [
                (eid, ex)
                for eid, ex in self._active_variants
                if not rule_subsumes(var_with_id, ex)
            ]
            self._active_variants.append((cid, var_with_id))

    def publish(self, rule: dict, evidence: dict, source: dict | None = None) -> str:
        """经完备性门禁核验后发布一条永久宽割，返回 cut_id。"""
        self._validate_evidence(rule, evidence)
        clean_rule = {k: v for k, v in rule.items() if k != "id"}
        cid = canonical_digest(clean_rule)
        if cid in self.rules:
            return cid
        src = dict(source or {}, engine="CP-SAT")
        if self.jsonl_path is not None:
            append_jsonl_durable(
                self.jsonl_path,
                {
                    "id": cid,
                    "kind": clean_rule["kind"],
                    "rule": clean_rule,
                    "evidence": evidence,
                    "source": src,
                },
            )
        if self.db is not None:
            with self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO cuts(id, kind, rule, evidence, source) VALUES(?,?,?,?,?)",
                    (
                        cid,
                        clean_rule["kind"],
                        json.dumps(clean_rule, ensure_ascii=False, sort_keys=True),
                        json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                        json.dumps(src, ensure_ascii=False, sort_keys=True),
                    ),
                )
        self._index_rule(cid, clean_rule, evidence)
        return cid

    def violated_by(self, q: dict) -> list[dict]:
        """返回候选子块 q 命中的全部活跃宽割变体字典。"""
        hits: list[dict] = []
        seen_ids: set[str] = set()
        for cid, var in self._active_variants:
            if cid in seen_ids:
                continue
            if rule_matches_contract(var, q):
                seen_ids.add(cid)
                hits.append(var)
        return hits

    def find_violations(self, blocks: list[dict]) -> list[tuple[int, dict]]:
        """供 FreeRectPartitioner 0.01s 惰性割分离调用：返回 [(block_idx, matched_variant), ...]。"""
        out: list[tuple[int, dict]] = []
        for idx, q in enumerate(blocks):
            for var in self.violated_by(q):
                out.append((idx, var))
        return out

    # 兼容别名
    violations = find_violations

    def l1_screen(
        self, q: dict, budget_s: float = 0.12, *, ablate: bool = True, source: dict | None = None
    ) -> tuple[str, dict | None]:
        """执行无桩、无 wall_landings 的 L1 刚体装箱快筛；证死即保底入库并做单轴消融。"""
        _, _, w, h = (int(v) for v in q["框"])
        rw_root, rh_root = root_dims(q)
        shapes = rigid_shape_counts(q)
        fixture = extract_fixture(q, geometry_only=True)
        fixed_rects = fixed_obstacle_rects(fixture)

        # 先尝试零开销裸包络查表：若命中裸包络，用 CP-SAT 快速产正式无解证书入库
        deadline = monotonic() + max(0.01, float(budget_s))
        st = solve_l1_rigid_pack(w, h, shapes, fixed_rects, min(0.08, max(0.01, deadline - monotonic())))
        if st != "INFEASIBLE":
            return st, None

        base_rule = {
            "kind": "L1",
            "static_only": True,
            "w": w,
            "h": h,
            "fixture": fixture,
            "shapes": shapes,
        }
        base_ev = {
            "engine": "CP-SAT",
            "status": "INFEASIBLE",
            "mode": "L1_rigid_pack",
            "tested_size": [w, h],
        }
        # 铁律：保底先入库，防止后续单轴消融超时导致丢割！
        cid = self.publish(base_rule, base_ev, source)
        best_rule = dict(self.rules[cid], id=cid)

        if not ablate:
            return "INFEASIBLE", best_rule

        has_bottom_wall = any(s == "下" for s, *_ in fixture["walls"])
        # 单轴消融 1：测试放宽宽度 w -> rw_root
        rem = deadline - monotonic()
        if w < rw_root and rem > 0.015:
            st_w = solve_l1_rigid_pack(rw_root, h, shapes, fixed_rects, min(0.04, rem))
            if st_w == "INFEASIBLE":
                wide_w = dict(base_rule, w=None)
                cid_w = self.publish(
                    wide_w,
                    {
                        "engine": "CP-SAT",
                        "status": "INFEASIBLE",
                        "mode": "L1_rigid_pack_ablate_w",
                        "tested_size": [rw_root, h],
                    },
                    source,
                )
                return "INFEASIBLE", dict(self.rules[cid_w], id=cid_w)

        # 单轴消融 2：仅当不含底墙口（底墙局部坐标依赖 h - 1）时测试放宽高度 h -> rh_root
        rem = deadline - monotonic()
        if not has_bottom_wall and h < rh_root and rem > 0.015:
            st_h = solve_l1_rigid_pack(w, rh_root, shapes, fixed_rects, min(0.04, rem))
            if st_h == "INFEASIBLE":
                wide_h = dict(base_rule, h=None)
                cid_h = self.publish(
                    wide_h,
                    {
                        "engine": "CP-SAT",
                        "status": "INFEASIBLE",
                        "mode": "L1_rigid_pack_ablate_h",
                        "tested_size": [w, rh_root],
                    },
                    source,
                )
                return "INFEASIBLE", dict(self.rules[cid_h], id=cid_h)

        return "INFEASIBLE", best_rule

    def record_infeasible(
        self,
        q: dict,
        *,
        already_proven_relaxed: bool = False,
        prove_fn: Callable[..., bool] | None = None,
        power_scope: str = "relaxed_ignore",
        budget_s: float = 1.5,
        source: dict | None = None,
    ) -> dict | None:
        """将单块 CP-SAT 无解结论安全入库并做段/单轴消融提宽。

        - 若 q 含跨缝临时冲突禁格（forbid_mouth_cells）：必须通过 prove_fn(..., drop_seam_forbids=True)
          重新证死后方可入全局永久割库；否则返回 None（只作局部冲突回退，绝不污染全局割库）。
        - 保底先入库，随后在剩余时限内尝试放开窄段/钉格为整边自由口（pinned_segments -> None），
          无过界带块进一步尝试单轴 w/h 放宽消融。
        """
        deadline = monotonic() + max(0.02, float(budget_s))
        if prove_fn is None:
            try:
                from .leaf import prove_relaxation_infeasible  # type: ignore

                prove_fn = prove_relaxation_infeasible
            except Exception:
                prove_fn = None

        asm = extract_boundary_assumptions(q)
        if power_scope not in ("relaxed_ignore", "self_contained"):
            return None
        if power_scope == "self_contained" and (
            asm["has_fixed_poles"] or asm["has_forbidden_poles"]
        ):
            return None

        clean_proven = (
            already_proven_relaxed
            and not asm["has_forbid_mouths"]
            and not asm["has_fixed_poles"]
            and not asm["has_forbidden_poles"]
            and asm["power_mode"] == power_scope
        )
        if not clean_proven:
            if prove_fn is None:
                return None
            rem = deadline - monotonic()
            if rem <= 0.01:
                return None
            q_prove = copy.deepcopy(q)
            q_prove["供电"] = {
                "mode": power_scope,
                "fixed_poles": [],
                "forbidden_poles": [],
            }
            if not prove_fn(q_prove, rem, workers=1, drop_pin_slots=False, drop_seam_forbids=True):
                return None

        # 先尝试是否其实连 L1 刚体装箱都已经无解（若是，直接提炼更宽的 L1 割！）
        rem_l1 = min(0.08, max(0.0, deadline - monotonic()))
        if rem_l1 >= 0.015:
            st_l1, l1_rule = self.l1_screen(q, budget_s=rem_l1, ablate=True, source=source)
            if st_l1 == "INFEASIBLE" and l1_rule is not None:
                return l1_rule

        _, _, w, h = (int(v) for v in q["框"])
        fixture = extract_fixture(q, geometry_only=False)
        specs = {k: int(v) for k, v in (q.get("规格") or {}).items() if int(v) > 0}
        boxes = normalize_boxes(q)
        face = extract_face(q)
        pin_windows = extract_local_pin_Windows(q)

        base_rule = {
            "kind": "exact_relaxed",
            "static_only": True,
            "w": w,
            "h": h,
            "fixture": fixture,
            "shapes": rigid_shape_counts(q),
            "specs": specs,
            "boxes": boxes,
            "face": face,
            "pinned_segments": pin_windows,
            "power_scope": power_scope,
            "direct_mode": asm["direct_mode"],
            "allow_boundary_bridge": asm["allow_boundary_bridge"],
            "allow_product_merge": asm["allow_product_merge"],
            "half_leaf_three_way": asm["half_leaf_three_way"],
        }
        cid = self.publish(
            base_rule,
            {
                "engine": "CP-SAT",
                "status": "INFEASIBLE",
                "mode": f"exact_{power_scope}_baseline",
                "pinned": pin_windows is not None,
            },
            source,
        )
        best_rule = dict(self.rules[cid], id=cid)

        # 消融 1：若有窄段或钉死格，在剩余时限内测试整边自由落位（drop_pin_slots=True）
        if pin_windows is not None and prove_fn is not None and power_scope == "relaxed_ignore":
            rem = deadline - monotonic()
            if rem > 0.05:
                q_full_face = copy.deepcopy(q)
                q_full_face.setdefault("供电", {})["mode"] = power_scope
                x0, y0, bw, bh = (int(v) for v in q_full_face["框"])
                for r in q_full_face.get("过界带") or []:
                    r["格"] = None
                    if "段" in r:
                        if str(r["边"]) in ("左", "右"):
                            r["段"] = [y0, y0 + bh - 1]
                        else:
                            r["段"] = [x0, x0 + bw - 1]
                if prove_fn(
                    q_full_face, rem, workers=1, drop_pin_slots=True, drop_seam_forbids=True
                ):
                    wide_face_rule = dict(base_rule, pinned_segments=None)
                    cid2 = self.publish(
                        wide_face_rule,
                        {
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": "exact_relaxed_full_face_ablated",
                            "pinned": False,
                        },
                        source,
                    )
                    best_rule = dict(self.rules[cid2], id=cid2)

        # 消融 2：当无过界带（face == []）且已为整面自由时，可安全测试单轴 w/h -> 根框尺寸
        if (
            not face
            and best_rule.get("pinned_segments") is None
            and prove_fn is not None
            and power_scope == "relaxed_ignore"
        ):
            rw_root, rh_root = root_dims(q)
            has_bottom_wall = any(s == "下" for s, *_ in fixture["walls"])
            rem = deadline - monotonic()
            if w < rw_root and rem > 0.08:
                q_w = copy.deepcopy(q)
                q_w.setdefault("供电", {})["mode"] = power_scope
                dx_shift = -int(q["框"][0])
                q_w["框"] = [0, int(q["框"][1]), rw_root, h]
                for wp in q_w.get("墙口") or []:
                    if wp.get("边") == "下" and "版本" not in q_w and "数" not in wp:
                        wp["起"] = int(wp["起"]) + dx_shift
                if q_w.get("核心"):
                    c_key = "左上" if "左上" in q_w["核心"] else "位置"
                    q_w["核心"][c_key] = [
                        fixture["core"]["rel_pos"][0],
                        int(q["框"][1]) + fixture["core"]["rel_pos"][1],
                    ]
                if q_w.get("空地") and fixture["reserves"]:
                    q_w["空地"] = [
                        [rx, int(q["框"][1]) + ry, rw, rh]
                        for rx, ry, rw, rh in fixture["reserves"]
                    ]
                if prove_fn(q_w, min(0.4, rem), workers=1, drop_pin_slots=True, drop_seam_forbids=True):
                    wide_w = dict(best_rule)
                    wide_w.pop("id", None)
                    wide_w["w"] = None
                    cid_w = self.publish(
                        wide_w,
                        {
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": "exact_relaxed_ablate_w",
                        },
                        source,
                    )
                    return dict(self.rules[cid_w], id=cid_w)

            rem = deadline - monotonic()
            if not has_bottom_wall and h < rh_root and rem > 0.08:
                q_h = copy.deepcopy(q)
                q_h.setdefault("供电", {})["mode"] = power_scope
                dy_shift = -int(q["框"][1])
                q_h["框"] = [int(q["框"][0]), 0, w, rh_root]
                for wp in q_h.get("墙口") or []:
                    if wp.get("边") == "左" and "版本" not in q_h and "数" not in wp:
                        wp["起"] = int(wp["起"]) + dy_shift
                if q_h.get("核心"):
                    c_key = "左上" if "左上" in q_h["核心"] else "位置"
                    q_h["核心"][c_key] = [
                        int(q["框"][0]) + fixture["core"]["rel_pos"][0],
                        fixture["core"]["rel_pos"][1],
                    ]
                if q_h.get("空地") and fixture["reserves"]:
                    q_h["空地"] = [
                        [int(q["框"][0]) + rx, ry, rw, rh]
                        for rx, ry, rw, rh in fixture["reserves"]
                    ]
                if prove_fn(q_h, min(0.4, rem), workers=1, drop_pin_slots=True, drop_seam_forbids=True):
                    wide_h = dict(best_rule)
                    wide_h.pop("id", None)
                    wide_h["h"] = None
                    cid_h = self.publish(
                        wide_h,
                        {
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": "exact_relaxed_ablate_h",
                        },
                        source,
                    )
                    return dict(self.rules[cid_h], id=cid_h)

        return best_rule


def reconstruct_contract_from_rule(rule: dict) -> dict:
    """从一条持久化的永久割反向构造标准测试子块契约，供单核冷重解核验完备性。"""
    fix = rule["fixture"]
    has_left_wall = any(s == "左" for s, *_ in fix.get("walls", []))
    has_bottom_wall = any(s == "下" for s, *_ in fix.get("walls", []))
    w = int(rule["w"] or 70)
    h = int(rule["h"] or 70)
    x0 = 0 if has_left_wall else min(1, 70 - w)
    y0 = (70 - h) if has_bottom_wall else min(1, 70 - h)

    if rule["kind"] == "L1":
        # 用对应尺寸的真实规格填充
        shape_specs = ("炼蓝铁块", "砂叶整圈种植", "研致密蓝铁")
        specs = {
            name: int(n)
            for name, n in zip(shape_specs, rule["shapes"])
            if int(n) > 0
        }
        boxes: list[dict] = []
    else:
        specs = dict(rule.get("specs") or {})
        boxes = [
            {"品": item, "带": [[it, rt] for it, rt in lanes]}
            for item, lanes in (rule.get("boxes") or [])
        ]

    walls = []
    for s, local_t, ore, _ in fix.get("walls", []):
        base = y0 if s == "左" else x0
        walls.append({"边": s, "起": base + int(local_t), "矿": ore or "蓝铁矿"})

    core_obj = None
    if fix.get("core") is not None:
        dx, dy = fix["core"]["rel_pos"]
        core_obj = {
            "左上": [x0 + int(dx), y0 + int(dy)],
            "取货轴": fix["core"].get("取货轴") or "左右",
            "出矿": [
                {"矿": m, "数": cnt, **({"边": side} if side else {})}
                for m, cnt, side in (fix["core"].get("出矿") or [])
            ],
            "收货": [
                {"货": it, "速": rt, "数": cnt}
                for it, rt, cnt in (fix["core"].get("收货") or [])
            ],
        }

    reserves = [
        [x0 + int(rx), y0 + int(ry), int(rw), int(rh)]
        for rx, ry, rw, rh in (fix.get("reserves") or [])
    ]

    pins = []
    fid = 0
    if rule.get("pinned_segments") is not None:
        for side, io, it, rt, lo_rel, hi_rel in rule["pinned_segments"]:
            base = y0 if side in ("左", "右") else x0
            pins.append(
                {
                    "id": fid,
                    "边": side,
                    "向": io,
                    "货": it,
                    "速": int(rt),
                    "段": [base + int(lo_rel), base + int(hi_rel)],
                    "格": (base + int(lo_rel)) if lo_rel == hi_rel else None,
                }
            )
            fid += 1
    else:
        for side, io, it, rt, n in rule.get("face") or []:
            base = y0 if side in ("左", "右") else x0
            span = h if side in ("左", "右") else w
            for _ in range(int(n)):
                pins.append(
                    {
                        "id": fid,
                        "边": side,
                        "向": io,
                        "货": it,
                        "速": int(rt),
                        "段": [base, base + span - 1],
                        "格": None,
                    }
                )
                fid += 1

    return {
        "根框": [70, 70],
        "框": [x0, y0, w, h],
        "规格": specs,
        "成品箱": boxes,
        "墙口": walls,
        **({"核心": core_obj} if core_obj is not None else {}),
        "空地": reserves,
        "过界带": pins,
        "供电": {
            "mode": rule.get("power_scope", "relaxed_ignore"),
            "fixed_poles": [],
            "forbidden_poles": [],
        },
        "边界规则": {
            "direct_mode": rule.get("direct_mode", "both"),
            "allow_boundary_bridge": bool(rule.get("allow_boundary_bridge", False)),
            "allow_product_merge": bool(rule.get("allow_product_merge", False)),
            "half_leaf_three_way": bool(rule.get("half_leaf_three_way", False)),
            "forbid_mouth_cells": [],
        },
    }


def cold_reverify_rule(
    rule: dict,
    *,
    prove_fn: Callable[..., bool] | None = None,
    timeout_s: float = 5.0,
) -> bool:
    """单核冷重解核验一条永久割是否为真实 CP-SAT INFEASIBLE。"""
    q = reconstruct_contract_from_rule(rule)
    if rule["kind"] == "L1":
        _, _, w, h = q["框"]
        fix = extract_fixture(q, geometry_only=True)
        st = solve_l1_rigid_pack(w, h, rule["shapes"], fixed_obstacle_rects(fix), timeout_s)
        return st == "INFEASIBLE"
    if prove_fn is None:
        from .leaf import prove_relaxation_infeasible  # type: ignore

        prove_fn = prove_relaxation_infeasible
    return bool(
        prove_fn(
            q,
            timeout_s,
            workers=1,
            drop_pin_slots=(rule.get("pinned_segments") is None),
            drop_seam_forbids=True,
        )
    )
