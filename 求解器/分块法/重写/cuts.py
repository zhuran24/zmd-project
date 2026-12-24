"""完备永久宽割库 CutLibrary（零误杀、真自由面还原、底墙锚定、配额归一、三步沙盒消融）。

严守《分层求解思考.txt》第一节第 2 条完备性铁律：
1. 唯有严密放宽模型经 CP-SAT 严格返回 INFEASIBLE 方可入库；
   UNKNOWN 超时与启发式搜索（摆块）严格 0 永久割、0 多轮单调封杀。
2. L1 无桩刚体装箱割彻底移除 wall_landings（放行 w=1 贴墙直出条与任意 47 种空隙），
   证死后经删除法提炼极小不可行刚体子多重集（MIS）再入库与三步单轴/双轴沙盒消融。
3. 墙口几何签名统一为底墙/左下角平移不变 3 元组 [side, offset, anchor]，
   exact_relaxed 统一存块级配额 wall_ore_quota=[n_iron, n_src]（固定混合矿种保留 fixed_wall_ores 防误杀），
   原生兼容并自动归一化历史 4 元组旧割与假窄段割。
4. 宽高单调匹配 is_rule_dim_monotone(rule) 与反链消冗余 rule_subsumes 严格受物理充要条件保护；
   含核心、截交空地、窄段钉口、自包含供电或对侧双固定物时严格保等号，确保 100% 零假割。
5. 主对角线转置对称仅对无固定边物（无墙口/核心/空地）的纯静态割启用，严禁用于任何动态判据。
"""

from __future__ import annotations

from collections import Counter, defaultdict
import copy
from functools import partial
from hashlib import sha256
import itertools
import json
import os
from pathlib import Path
import sqlite3
import sys
from time import monotonic
from typing import Any, Callable

from ortools.sat.python import cp_model as cp

from . import observation as obs
from . import refinement
from . import packing, sections
from .bare_table import prove_l1_plus_infeasible
from 精确块.role_groups import UnbalancedFlow, role_groups
from .spec import PRODUCTS, junction_review, relaxed_contract

SIZES3: tuple[tuple[int, int], ...] = ((3, 3), (5, 5), (6, 4))
SIDES: tuple[str, ...] = ("上", "右", "下", "左")
DIAG_SIDE: dict[str, str] = {"上": "左", "左": "上", "右": "下", "下": "右"}
DIRECT_RANK: dict[str, int] = {"none": 0, "out_only": 1, "both": 2}
ORES_SET: frozenset[str] = frozenset({"蓝铁矿", "源矿"})
CORE_OUTLET_OFFSETS: frozenset[int] = frozenset({1, 4, 7})
CORE_INLET_OFFSETS: frozenset[int] = frozenset({1, 2, 3, 4, 5, 6, 7})
CORE_SPAN: int = 9
WALL_SPAN: int = 3
DEFAULT_ROOT_SPAN: int = 70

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

D4_OPS: tuple[str, ...] = (
    "id",
    "flip_x",
    "flip_y",
    "rot_180",
    "diag_main",
    "rot_ccw",
    "rot_cw",
    "diag_anti",
)

D4_SWAPS_AXES: dict[str, bool] = {
    "id": False,
    "flip_x": False,
    "flip_y": False,
    "rot_180": False,
    "diag_main": True,
    "rot_ccw": True,
    "rot_cw": True,
    "diag_anti": True,
}

D4_SIDE_MAP: dict[str, dict[str, str]] = {
    "id": {"上": "上", "下": "下", "左": "左", "右": "右"},
    "flip_x": {"上": "上", "下": "下", "左": "右", "右": "左"},
    "flip_y": {"上": "下", "下": "上", "左": "左", "右": "右"},
    "rot_180": {"上": "下", "下": "上", "左": "右", "右": "左"},
    "diag_main": {"上": "左", "下": "右", "左": "上", "右": "下"},
    "rot_ccw": {"左": "下", "下": "右", "右": "上", "上": "左"},
    "rot_cw": {"上": "右", "右": "下", "下": "左", "左": "上"},
    "diag_anti": {"上": "右", "下": "左", "左": "下", "右": "上"},
}

D4_SIDE_REV: dict[str, dict[str, bool]] = {
    "id": {"上": False, "下": False, "左": False, "右": False},
    "flip_x": {"上": True, "下": True, "左": False, "右": False},
    "flip_y": {"上": False, "下": False, "左": True, "右": True},
    "rot_180": {"上": True, "下": True, "左": True, "右": True},
    "diag_main": {"上": False, "下": False, "左": False, "右": False},
    "rot_ccw": {"左": False, "右": False, "上": True, "下": True},
    "rot_cw": {"下": False, "上": False, "左": True, "右": True},
    "diag_anti": {"上": True, "下": True, "左": True, "右": True},
}

PHYS_KIND_MAP: dict[str, str] = {
    "精炼炉": "3x3_mach",
    "粉碎机": "3x3_mach",
    "配件机": "3x3_mach",
    "塑形机": "3x3_mach",
    "协议储存箱": "3x3_box",
    "种植机": "5x5",
    "采种机": "5x5",
    "研磨机": "6x4",
    "封装机": "6x4",
    "灌装机": "6x4",
    "分流器": "1x1_split",
    "汇流器": "1x1_merge",
}

_SPEC_SHAPE_CACHE: dict[str, int] | None = None
_SPEC_CATALOG_CACHE: dict[str, dict[str, Any]] | None = None
_SPEC_ITEMS_MAP_CACHE: dict[str, frozenset[str]] | None = None


def _spec_catalog() -> dict[str, dict[str, Any]]:
    global _SPEC_CATALOG_CACHE, _SPEC_SHAPE_CACHE
    if _SPEC_CATALOG_CACHE is not None:
        return _SPEC_CATALOG_CACHE
    catalog_path = Path(__file__).resolve().parents[1] / "规格清单" / "规格表.json"
    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    cat: dict[str, dict[str, Any]] = {}
    mapping: dict[str, int] = {}
    for row in data["制造规格"]:
        sp = str(row["编号"])
        kind = str(row["机型"])
        ins = tuple(
            (str(it), int(rt))
            for it, _tot, rates in row["进货"]
            for rt in rates
        )
        outs = tuple(
            (str(it), int(rt))
            for it, _tot, rates in row["出货"]
            for rt in rates
        )
        items = frozenset(it for it, _ in ins) | frozenset(it for it, _ in outs)
        cat[sp] = {
            "kind": kind,
            "shape_idx": MACHINE_SHAPE_INDEX[kind],
            "ins": ins,
            "outs": outs,
            "items": items,
        }
        mapping[sp] = MACHINE_SHAPE_INDEX[kind]
    _SPEC_SHAPE_CACHE = mapping
    _SPEC_CATALOG_CACHE = cat
    return cat


def _spec_shape_map() -> dict[str, int]:
    if _SPEC_SHAPE_CACHE is not None:
        return _SPEC_SHAPE_CACHE
    _spec_catalog()
    assert _SPEC_SHAPE_CACHE is not None
    return _SPEC_SHAPE_CACHE


def spec_items_map() -> dict[str, frozenset[str]]:
    global _SPEC_ITEMS_MAP_CACHE
    if _SPEC_ITEMS_MAP_CACHE is None:
        _SPEC_ITEMS_MAP_CACHE = {sp: info["items"] for sp, info in _spec_catalog().items()}
    return _SPEC_ITEMS_MAP_CACHE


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
    """持久化新记录。"""
    append_indexed_rows(target, [record])


def append_indexed_rows(target: Path, rows, cursors=None) -> None:
    """一次写入已建索引的连续记录。只接续已知前缀，不跳过并发写入。"""
    if not rows:
        return
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = b"".join(
        (json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
        .encode("utf-8") for row in rows
    )
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        view = memoryview(data)
        written = os.write(fd, view)
        uninterrupted = written == len(data)
        while written < len(data):
            written += os.write(fd, view[written:])
        os.fsync(fd)
        if cursors is not None and uninterrupted:
            # O_APPEND 的本次写入终点来自该文件描述符。stat 的文件大小
            # 可能还包含另一个写者刚刚追加的行。
            end = os.lseek(fd, 0, os.SEEK_CUR)
            st = os.fstat(fd)
            identity = st.st_dev, st.st_ino
            key = target.resolve()
            if end == written or cursors.get(key) == (*identity, end - written):
                cursors[key] = (*identity, end)
    finally:
        os.close(fd)


def load_jsonl_resilient(
    target: Path, *, repair_torn_tail: bool = True
) -> list[dict]:
    """容错加载 JSONL：若上次进程在写最后一行途中被强杀留下半截残行，自动剥离残行并原子修复文件尾。"""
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


def read_jsonl_incremental(
    target: Path,
    cursor: tuple[int, int, int] | None = None,
) -> tuple[list[dict], tuple[int, int, int]]:
    """无锁增量按字节偏移游标读取 JSONL（兼容 O_APPEND 并发追加与 rsync 原子替换文件）。"""
    target = Path(target)
    try:
        st = target.stat()
    except FileNotFoundError:
        return [], (0, 0, 0)

    prev_dev, prev_ino, prev_off = cursor if cursor is not None else (0, 0, 0)
    if (st.st_dev, st.st_ino) != (prev_dev, prev_ino) or st.st_size < prev_off:
        prev_dev, prev_ino, prev_off = st.st_dev, st.st_ino, 0

    if st.st_size == prev_off:
        return [], (prev_dev, prev_ino, prev_off)

    try:
        with open(target, "rb") as f:
            f.seek(prev_off)
            chunk = f.read()
    except FileNotFoundError:
        return [], (0, 0, 0)

    if not chunk:
        return [], (prev_dev, prev_ino, prev_off)

    last_nl = chunk.rfind(b"\n")
    if last_nl < 0:
        return [], (prev_dev, prev_ino, prev_off)

    complete = chunk[: last_nl + 1]
    new_off = prev_off + last_nl + 1
    out: list[dict] = []
    for b_line in complete.splitlines():
        stripped = b_line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out, (prev_dev, prev_ino, new_off)


_EXACT_RELAXED_REQUIRED_KEYS: tuple[str, ...] = (
    "boxes",
    "direct_mode",
    "allow_boundary_bridge",
    "allow_product_merge",
    "half_leaf_three_way",
    "power_scope",
    "static_only",
)


def _is_pure_int(val: object) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _wall_entry_to_local_rect(
    wall_entry: list | tuple, h: int
) -> tuple[str, int, int, int, int]:
    """将新 3 元组 [side, offset, anchor] 或旧 4 元组 [side, t, ore, depth] 还原为局部矩形 (side, rx, ry, rw, rh)。"""
    if len(wall_entry) == 3:
        side, offset, anchor = str(wall_entry[0]), int(wall_entry[1]), str(wall_entry[2])
        if side == "左":
            ly = ((int(h) - 1) - offset) if anchor == "左下" else offset
            return ("左", 0, ly, 1, WALL_SPAN)
        return ("下", offset, int(h) - 1, WALL_SPAN, 1)
    side, t, _ore, depth = (
        str(wall_entry[0]),
        int(wall_entry[1]),
        str(wall_entry[2]),
        int(wall_entry[3]),
    )
    if side == "左":
        return ("左", 0, t, 1, WALL_SPAN)
    by = (int(h) - 1) if int(h) > 0 else depth
    return ("下", t, by, WALL_SPAN, 1)


_LEGAL_OFFSETS_CACHE: dict[tuple, tuple[int, ...]] = {}


def _legal_pin_offsets_for_band(
    w: int,
    h: int,
    fixture: dict,
    side: str,
    io: str,
    item: str,
) -> list[int]:
    walls_raw = fixture.get("walls")
    core = fixture.get("core")
    res_raw = fixture.get("reserves")
    if not walls_raw and core is None and not res_raw:
        span = h if side in ("左", "右") else w
        return list(range(span)) if span > 0 else []
    walls_t = tuple(tuple(x) for x in (walls_raw or []))
    core_t = (
        (
            tuple(core.get("rel_pos") or ()),
            core.get("取货轴"),
        )
        if isinstance(core, dict)
        else None
    )
    res_t = tuple(tuple(r) for r in (res_raw or []))
    is_ore = item in ORES_SET
    ckey = (w, h, side, io, is_ore, walls_t, core_t, res_t)
    hit = _LEGAL_OFFSETS_CACHE.get(ckey)
    if hit is not None:
        return list(hit)
    res_lst = _legal_pin_offsets_for_band_uncached(w, h, fixture, side, io, item)
    if len(_LEGAL_OFFSETS_CACHE) < 32768:
        _LEGAL_OFFSETS_CACHE[ckey] = tuple(res_lst)
    return res_lst


def _legal_pin_offsets_for_band_uncached(
    w: int,
    h: int,
    fixture: dict,
    side: str,
    io: str,
    item: str,
) -> list[int]:
    """计算块边 side 上对指定 (io, item) 过界带扣除空地/墙口/贴边核心死格后的全部合法局部偏移集合。"""
    span = h if side in ("左", "右") else w
    if span <= 0:
        return []
    reserves = [
        (int(rx), int(ry), int(rw), int(rh))
        for rx, ry, rw, rh in (fixture.get("reserves") or [])
    ]
    wall_rects = [
        _wall_entry_to_local_rect(we, h) for we in (fixture.get("walls") or [])
    ]
    core = fixture.get("core")
    core_rect: tuple[int, int] | None = None
    core_axis = ""
    if isinstance(core, dict) and isinstance(core.get("rel_pos"), (list, tuple)):
        core_rect = (int(core["rel_pos"][0]), int(core["rel_pos"][1]))
        core_axis = str(core.get("取货轴") or "")

    legal: list[int] = []
    for c in range(span):
        if side == "左":
            bx, by = 0, c
        elif side == "右":
            bx, by = w - 1, c
        elif side == "上":
            bx, by = c, 0
        else:
            bx, by = c, h - 1

        # 1. 局部空地覆盖的边界格 100% 禁落口
        if any(rx <= bx < rx + rw and ry <= by < ry + rh for rx, ry, rw, rh in reserves):
            continue

        # 2. 左墙口 [0, ly, 1, 3] 仅在 (0, ly+1) 朝右出矿；底墙口 [lx, h-1, 3, 1] 仅在 (lx+1, h-1) 朝上出矿
        blocked_by_wall = False
        for w_side, wx, wy, ww, wh in wall_rects:
            if wx <= bx < wx + ww and wy <= by < wy + wh:
                if (
                    w_side == "左"
                    and side == "右"
                    and w == 1
                    and by == wy + 1
                    and io == "出"
                    and item in ORES_SET
                ):
                    continue
                if (
                    w_side == "下"
                    and side == "上"
                    and h == 1
                    and bx == wx + 1
                    and io == "出"
                    and item in ORES_SET
                ):
                    continue
                blocked_by_wall = True
                break
        if blocked_by_wall:
            continue

        # 3. 核心 [cx, cy, 9, 9] 贴边时，非核心合法端口偏移的贴边格禁落口
        if core_rect is not None:
            cx, cy = core_rect
            if cx <= bx < cx + CORE_SPAN and cy <= by < cy + CORE_SPAN:
                off = (by - cy) if side in ("左", "右") else (bx - cx)
                if core_axis in ("上下", "左右"):
                    is_outlet_face = (
                        (side in ("上", "下"))
                        if core_axis == "上下"
                        else (side in ("左", "右"))
                    )
                    if is_outlet_face:
                        if not (
                            off in CORE_OUTLET_OFFSETS
                            and io == "出"
                            and item in ORES_SET
                        ):
                            continue
                    else:
                        if not (off in CORE_INLET_OFFSETS and io == "进"):
                            continue
                else:
                    if io == "出":
                        if not (off in CORE_OUTLET_OFFSETS and item in ORES_SET):
                            continue
                    else:
                        if off not in CORE_INLET_OFFSETS:
                            continue

        legal.append(c)
    return legal


def _restore_true_free_pin_windows(
    windows: list[list] | None,
    w: int | None,
    h: int | None,
    fixture: dict,
    *,
    pinned_flags: list[bool] | None = None,
) -> list[list] | None:
    """对过界带窗口列表执行真自由面还原：覆盖全部剩余合法格的非钉格段等效扩展为 [0, span-1]；全自由返 None。"""
    if windows is None:
        return None
    if w is None or h is None or int(w) <= 0 or int(h) <= 0:
        out_copy = [list(row) for row in windows]
        out_copy.sort()
        return out_copy

    W, H = int(w), int(h)
    restricted = False
    normalized: list[list] = []
    for idx, row in enumerate(windows):
        side, io, item, rate, lo_rel, hi_rel = (
            str(row[0]),
            str(row[1]),
            str(row[2]),
            int(row[3]),
            int(row[4]),
            int(row[5]),
        )
        span = H if side in ("左", "右") else W
        is_slot_pinned = bool(pinned_flags[idx]) if pinned_flags is not None else False
        if is_slot_pinned:
            restricted = True
        else:
            legal = _legal_pin_offsets_for_band(W, H, fixture, side, io, item)
            if not legal or (lo_rel <= legal[0] and legal[-1] <= hi_rel):
                lo_rel, hi_rel = 0, span - 1
            else:
                restricted = True
        normalized.append([side, io, item, rate, int(lo_rel), int(hi_rel)])

    if not restricted:
        return None
    normalized.sort()
    return normalized


def _shallow_clone_rule_no_id(raw_rule: dict) -> dict:
    rule = {k: v for k, v in raw_rule.items() if k != "id" and not k.startswith("_")}
    if "shapes" in rule and isinstance(rule["shapes"], (list, tuple)):
        rule["shapes"] = [int(x) for x in rule["shapes"]]
    if "specs" in rule and isinstance(rule["specs"], dict):
        rule["specs"] = {str(k): int(v) for k, v in rule["specs"].items()}
    if "boxes" in rule and isinstance(rule["boxes"], list):
        rule["boxes"] = [
            [str(b[0]), [[str(ln[0]), int(ln[1])] for ln in b[1]]]
            for b in rule["boxes"]
        ]
    if "face" in rule and isinstance(rule["face"], list):
        rule["face"] = [
            [str(r[0]), str(r[1]), str(r[2]), int(r[3]), int(r[4])]
            for r in rule["face"]
        ]
    if rule.get("pinned_segments") is not None:
        rule["pinned_segments"] = [
            [str(r[0]), str(r[1]), str(r[2]), int(r[3]), int(r[4]), int(r[5])]
            for r in rule["pinned_segments"]
        ]
    raw_fix = raw_rule.get("fixture") or {}
    fix: dict[str, Any] = {}
    if "walls" in raw_fix and raw_fix["walls"] is not None:
        fix["walls"] = [list(w) for w in raw_fix["walls"]]
    else:
        fix["walls"] = []
    raw_core = raw_fix.get("core")
    if isinstance(raw_core, dict):
        c_copy: dict[str, Any] = {}
        if raw_core.get("rel_pos") is not None:
            c_copy["rel_pos"] = [int(x) for x in raw_core["rel_pos"]]
        if "取货轴" in raw_core:
            c_copy["取货轴"] = raw_core["取货轴"]
        if "出矿" in raw_core and raw_core["出矿"] is not None:
            c_copy["出矿"] = [list(x) for x in raw_core["出矿"]]
        if "收货" in raw_core and raw_core["收货"] is not None:
            c_copy["收货"] = [list(x) for x in raw_core["收货"]]
        fix["core"] = c_copy
    else:
        fix["core"] = None
    fix["reserves"] = [list(r) for r in (raw_fix.get("reserves") or [])]
    if "wall_ore_quota" in raw_fix and raw_fix["wall_ore_quota"] is not None:
        wq = raw_fix["wall_ore_quota"]
        fix["wall_ore_quota"] = list(wq) if isinstance(wq, (list, tuple)) else dict(wq)
    if "fixed_wall_ores" in raw_fix and raw_fix["fixed_wall_ores"] is not None:
        fwo = raw_fix["fixed_wall_ores"]
        fix["fixed_wall_ores"] = [list(r) for r in fwo] if isinstance(fwo, list) else fwo
    rule["fixture"] = fix
    return rule


def normalize_cut_rule(raw_rule: dict) -> dict:
    """将新旧永久割规则统一归一化为底墙/左下锚定 3 元组 + wall_ore_quota + 真自由面还原格式（100% 零假割）。"""
    rule = _shallow_clone_rule_no_id(raw_rule)
    kind = rule.get("kind")
    w = rule.get("w")
    h = rule.get("h")
    fix = rule["fixture"]
    raw_walls = fix["walls"]

    if not raw_walls:
        fix["walls"] = []
        fix.pop("fixed_wall_ores", None)
        if kind == "exact_relaxed":
            raw_q = fix.get("wall_ore_quota")
            if isinstance(raw_q, (list, tuple)) and len(raw_q) == 2:
                fix["wall_ore_quota"] = [int(raw_q[0]), int(raw_q[1])]
            else:
                fix["wall_ore_quota"] = [0, 0]
        else:
            fix.pop("wall_ore_quota", None)
    elif len(raw_walls[0]) == 4:
        # 历史 4 元组 [side, t, ore, depth] 自动升级为 3 元组 anchor + wall_ore_quota
        parsed_legacy = [
            (str( entry[0] ), int(entry[1]), str(entry[2]), int(entry[3]))
            for entry in raw_walls
        ]
        has_left = any(s == "左" for s, *_ in parsed_legacy)
        has_bottom = any(s == "下" for s, *_ in parsed_legacy)
        if h is not None:
            h_ref = int(h)
        elif has_bottom:
            h_ref = max(d for s, _, _, d in parsed_legacy if s == "下") + 1
        else:
            h_ref = DEFAULT_ROOT_SPAN

        walls_with_ore: list[tuple[list, str]] = []
        for s, t, ore, _depth in parsed_legacy:
            if s == "左":
                if has_bottom:
                    w3 = ["左", (h_ref - 1) - t, "左下"]
                else:
                    w3 = ["左", t, "左"]
            else:
                w3 = ["下", t, "下"]
            walls_with_ore.append((w3, ore))

        norm_walls = sorted(w3 for w3, _ in walls_with_ore)
        fix["walls"] = norm_walls
        if kind in {"L1", "L1_plus"}:
            fix.pop("wall_ore_quota", None)
            fix.pop("fixed_wall_ores", None)
        else:
            n_iron = sum(1 for _, ore in walls_with_ore if ore == "蓝铁矿")
            n_src = sum(1 for _, ore in walls_with_ore if ore == "源矿")
            fix["wall_ore_quota"] = [int(n_iron), int(n_src)]
            if (n_iron > 0 and n_src > 0) or (n_iron + n_src != len(walls_with_ore)):
                fix["fixed_wall_ores"] = sorted(
                    [w3[0], w3[1], w3[2], ore] for w3, ore in walls_with_ore
                )
            else:
                fix.pop("fixed_wall_ores", None)
    else:
        # 已是新 3 元组 [side, offset, anchor]
        norm_walls = sorted(
            [str(entry[0]), int(entry[1]), str(entry[2])] for entry in raw_walls
        )
        fix["walls"] = norm_walls
        if kind in {"L1", "L1_plus"}:
            fix.pop("wall_ore_quota", None)
            fix.pop("fixed_wall_ores", None)
        else:
            raw_q = fix.get("wall_ore_quota")
            if isinstance(raw_q, (list, tuple)) and len(raw_q) == 2:
                fix["wall_ore_quota"] = [int(raw_q[0]), int(raw_q[1])]
            else:
                fwo = fix.get("fixed_wall_ores") or []
                ni = sum(1 for r in fwo if len(r) >= 4 and r[3] == "蓝铁矿")
                ns = sum(1 for r in fwo if len(r) >= 4 and r[3] == "源矿")
                fix["wall_ore_quota"] = [int(ni), int(ns)]
            if "fixed_wall_ores" in fix:
                if fix["fixed_wall_ores"]:
                    fix["fixed_wall_ores"] = sorted(
                        [str(r[0]), int(r[1]), str(r[2]), str(r[3])]
                        for r in fix["fixed_wall_ores"]
                    )
                else:
                    fix.pop("fixed_wall_ores", None)

    if kind == "L1_plus" and fix.get("core"):
        data = fix["core"]
        fix["core"] = {"rel_pos": data["rel_pos"]}
        if rule["core_cells"]:
            fix["core"]["取货轴"] = data["取货轴"]
    if kind == "L1" and isinstance(fix.get("core"), dict):
        fix["core"] = {"rel_pos": [int(v) for v in fix["core"]["rel_pos"]]}
    if isinstance(fix.get("reserves"), list):
        fix["reserves"] = sorted(
            [int(r[0]), int(r[1]), int(r[2]), int(r[3])] for r in fix["reserves"]
        )
    rule["fixture"] = fix

    if kind == "exact_relaxed":
        if "shapes" not in rule or rule.get("shapes") is None:
            smap = _spec_shape_map()
            counts = [0, 0, 0]
            for sp_name, cnt in (rule.get("specs") or {}).items():
                if cnt and sp_name in smap:
                    counts[smap[sp_name]] += int(cnt)
            counts[0] += len(rule.get("boxes") or [])
            rule["shapes"] = counts
        if rule.get("pinned_segments") is not None:
            rule["pinned_segments"] = _restore_true_free_pin_windows(
                rule["pinned_segments"], w, h, fix
            )
    raw_pwa = rule.get("periodic_wall_axes")
    if raw_pwa:
        clean_pwa = sorted({str(ax) for ax in raw_pwa if str(ax) in ("w", "h")})
        if clean_pwa:
            rule["periodic_wall_axes"] = clean_pwa
        else:
            rule.pop("periodic_wall_axes", None)
    else:
        rule.pop("periodic_wall_axes", None)
    return rule


def _validate_fixture_structure(fixture: object, kind: str) -> None:
    if not isinstance(fixture, dict):
        raise ValueError("外部割缺少 fixture 字典")
    walls = fixture.get("walls")
    reserves = fixture.get("reserves")
    core = fixture.get("core")
    if (
        not isinstance(walls, list)
        or not isinstance(reserves, list)
        or (core is not None and not isinstance(core, dict))
    ):
        raise ValueError("外部割 fixture 结构非法")
    for w_row in walls:
        if not isinstance(w_row, list) or len(w_row) not in (3, 4):
            raise ValueError(f"非法 fixture.walls 项: {w_row}")
        if w_row[0] not in ("左", "下") or not _is_pure_int(w_row[1]):
            raise ValueError(f"非法 fixture.walls 坐标或边: {w_row}")
        if len(w_row) == 3:
            if w_row[2] not in ("左", "下", "左下"):
                raise ValueError(f"非法 fixture.walls anchor: {w_row}")
            if (w_row[0] == "左" and w_row[2] not in ("左", "左下")) or (
                w_row[0] == "下" and w_row[2] != "下"
            ):
                raise ValueError(f"fixture.walls 边与 anchor 不匹配: {w_row}")
        else:
            if not isinstance(w_row[2], str) or not _is_pure_int(w_row[3]):
                raise ValueError(f"非法旧格式 fixture.walls 项: {w_row}")
    for r_row in reserves:
        if (
            not isinstance(r_row, list)
            or len(r_row) != 4
            or not all(_is_pure_int(x) for x in r_row)
        ):
            raise ValueError(f"非法 fixture.reserves 项: {r_row}")
    if isinstance(core, dict):
        rpos = core.get("rel_pos")
        if (
            not isinstance(rpos, list)
            or len(rpos) != 2
            or not all(_is_pure_int(x) for x in rpos)
        ):
            raise ValueError("外部割 fixture.core.rel_pos 非法")
    if "wall_ore_quota" in fixture:
        wq = fixture["wall_ore_quota"]
        if (
            not isinstance(wq, list)
            or len(wq) != 2
            or not all(_is_pure_int(x) and int(x) >= 0 for x in wq)
        ):
            raise ValueError(f"非法 fixture.wall_ore_quota: {wq}")
    if "fixed_wall_ores" in fixture and fixture["fixed_wall_ores"] is not None:
        fwo = fixture["fixed_wall_ores"]
        if not isinstance(fwo, list):
            raise ValueError("非法 fixture.fixed_wall_ores")
        for f_row in fwo:
            if (
                not isinstance(f_row, list)
                or len(f_row) != 4
                or f_row[0] not in ("左", "下")
                or not _is_pure_int(f_row[1])
                or f_row[2] not in ("左", "下", "左下")
                or not isinstance(f_row[3], str)
            ):
                raise ValueError(f"非法 fixed_wall_ores 项: {f_row}")


def sqlite_cut_record(row: tuple) -> dict:
    cid, rule_text, evidence_text, source_text = row
    rule = json.loads(rule_text)
    return {
        "id": cid,
        "kind": rule.get("kind"),
        "rule": rule,
        "evidence": json.loads(evidence_text),
        "source": json.loads(source_text) if source_text else {},
    }


def validate_external_cut_record(rec: dict) -> tuple[str, dict, dict, dict]:
    """跨进程/跨机器外部永久割入库强门禁校验：先校验原始 SHA-256 摘要零拒收历史割，再自动归一化升级。"""
    if not isinstance(rec, dict):
        raise ValueError("外部割记录不是字典")
    rule = rec.get("rule")
    evidence = rec.get("evidence")
    source = rec.get("source")
    if not isinstance(rule, dict) or not isinstance(evidence, dict):
        raise ValueError("外部割记录缺少 rule 或 evidence 字典")
    if source is not None and not isinstance(source, dict):
        raise ValueError("外部割记录 source 字段须为字典或省略")
    src_dict = dict(source or {})

    if evidence.get("engine") != "CP-SAT" or evidence.get("status") != "INFEASIBLE":
        raise ValueError("严禁非 CP-SAT INFEASIBLE 结论入库")
    if src_dict.get("engine", "CP-SAT") != "CP-SAT":
        raise ValueError("外部割 source.engine 必须为 CP-SAT")
    if "摆块" in str(evidence.get("mode", "")) or "摆块" in str(src_dict):
        raise ValueError("严禁启发式摆块来源进入永久割库")

    if rule.get("static_only") is not True:
        raise ValueError("外部永久割必须显式声明 static_only=True")

    kind = rule.get("kind")
    if kind not in ("L1", "L1_plus", "L2", "exact_relaxed"):
        raise ValueError(f"未知的外部永久割类型: {kind}")

    for dim_key in ("w", "h"):
        dv = rule.get(dim_key)
        if dv is not None and (not _is_pure_int(dv) or int(dv) < 1 or int(dv) > DEFAULT_ROOT_SPAN):
            raise ValueError(f"非法框尺寸 {dim_key}={dv}")

    pwa = rule.get("periodic_wall_axes")
    if pwa is not None:
        if not isinstance(pwa, list) or any(ax not in ("w", "h") for ax in pwa):
            raise ValueError(f"非法 periodic_wall_axes: {pwa}")

    _validate_fixture_structure(rule.get("fixture"), kind)

    shapes = rule.get("shapes")
    if kind in {"L1", "L1_plus"} or shapes is not None:
        if (
            not isinstance(shapes, list)
            or len(shapes) != 3
            or not all(_is_pure_int(x) and int(x) >= 0 for x in shapes)
        ):
            raise ValueError("外部割 shapes 须为长度 3 的非负整数列表")

    if kind == "L1_plus":
        packing.validate(rule)
    if kind == "L2":
        sections.validate(rule)
    if kind == "exact_relaxed":
        for req_k in _EXACT_RELAXED_REQUIRED_KEYS:
            if req_k not in rule:
                raise ValueError(f"exact_relaxed 外部割缺失必选前提字段: {req_k}")

        if rule["direct_mode"] not in DIRECT_RANK:
            raise ValueError(f"非法 direct_mode: {rule['direct_mode']}")
        if rule["power_scope"] not in ("relaxed_ignore", "self_contained"):
            raise ValueError(f"非法 power_scope: {rule['power_scope']}")
        for bflag in ("allow_boundary_bridge", "allow_product_merge", "half_leaf_three_way"):
            if not isinstance(rule[bflag], bool):
                raise ValueError(f"前提开关 {bflag} 必须为严格布尔值")

        boxes = rule["boxes"]
        if not isinstance(boxes, list):
            raise ValueError("boxes 前提必须为列表")
        for b_entry in boxes:
            if (
                not isinstance(b_entry, list)
                or len(b_entry) != 2
                or not isinstance(b_entry[0], str)
                or not isinstance(b_entry[1], list)
            ):
                raise ValueError(f"非法成品箱签名项: {b_entry}")
            for lane in b_entry[1]:
                if (
                    not isinstance(lane, list)
                    or len(lane) != 2
                    or not isinstance(lane[0], str)
                    or not _is_pure_int(lane[1])
                    or int(lane[1]) <= 0
                ):
                    raise ValueError(f"非法成品箱收货带签名: {lane}")

        specs = rule.get("specs")
        smap = _spec_shape_map()
        if not isinstance(specs, dict) or any(
            (not isinstance(k, str) or k not in smap or not _is_pure_int(v) or int(v) <= 0)
            for k, v in specs.items()
        ):
            raise ValueError("外部割 specs 字段含未知规格或非法台数")

        face = rule.get("face")
        if not isinstance(face, list):
            raise ValueError("外部割 face 须为列表")
        for f_row in face:
            if (
                not isinstance(f_row, list)
                or len(f_row) != 5
                or f_row[0] not in SIDES
                or f_row[1] not in ("进", "出")
                or not isinstance(f_row[2], str)
                or not _is_pure_int(f_row[3])
                or not _is_pure_int(f_row[4])
                or int(f_row[4]) <= 0
            ):
                raise ValueError(f"非法 face 签名项: {f_row}")

        pseg = rule.get("pinned_segments")
        if pseg is not None:
            if not isinstance(pseg, list):
                raise ValueError("pinned_segments 须为 None 或列表")
            for w_row in pseg:
                if (
                    not isinstance(w_row, list)
                    or len(w_row) != 6
                    or w_row[0] not in SIDES
                    or w_row[1] not in ("进", "出")
                    or not isinstance(w_row[2], str)
                    or not _is_pure_int(w_row[3])
                    or not _is_pure_int(w_row[4])
                    or not _is_pure_int(w_row[5])
                    or int(w_row[4]) > int(w_row[5])
                ):
                    raise ValueError(f"非法 pinned_segments 签名项: {w_row}")

    raw_clean_rule = {k: v for k, v in rule.items() if k != "id"}
    raw_cid = canonical_digest(raw_clean_rule)
    rec_id = rec.get("id")
    if not isinstance(rec_id, str) or rec_id != raw_cid:
        raise ValueError("外部割顶层摘要 id 缺失或与规则内容不一致")
    if "id" in rule and rule["id"] != raw_cid:
        raise ValueError("外部割 rule.id 与规则摘要不一致")

    norm_rule = normalize_cut_rule(raw_clean_rule)
    norm_cid = raw_cid if norm_rule == raw_clean_rule else canonical_digest(norm_rule)
    src_dict["engine"] = "CP-SAT"
    return norm_cid, norm_rule, evidence, src_dict


def root_dims(q: dict) -> tuple[int, int]:
    rk = q.get("根框")
    if isinstance(rk, (list, tuple)) and len(rk) == 2:
        return int(rk[0]), int(rk[1])
    return DEFAULT_ROOT_SPAN, DEFAULT_ROOT_SPAN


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
    return int(raw_pos - base)


def _extract_raw_walls_with_ores(q: dict) -> list[tuple[list, str]]:
    """提取块内全部墙口的排序 3 元组几何槽位及单口矿种 ( [side, offset, anchor], ore )。"""
    _, _, _, h = (int(v) for v in q["框"])
    legacy_q = "版本" in q
    raw_items: list[tuple[str, int, str]] = []
    for row in q.get("墙口") or []:
        side = str(row["边"])
        ore = str(row.get("矿") or "")
        count = int(row.get("数", 1))
        is_legacy = legacy_q or ("数" in row)
        base_t = _wall_local_offset(q, side, int(row["起"]), is_legacy)
        for j in range(count):
            t = base_t + WALL_SPAN * j
            raw_items.append((side, int(t), ore))

    has_left = any(s == "左" for s, _, _ in raw_items)
    has_bottom = any(s == "下" for s, _, _ in raw_items)
    out: list[tuple[list, str]] = []
    for side, t, ore in raw_items:
        if side == "左":
            if has_bottom:
                w3 = ["左", int((h - 1) - t), "左下"]
            else:
                w3 = ["左", int(t), "左"]
        else:
            w3 = ["下", int(t), "下"]
        out.append((w3, ore))
    out.sort(key=lambda pair: (pair[0], pair[1]))
    return out


def extract_local_walls(q: dict) -> list[list]:
    """提取块内墙口为排序 3 元组几何槽位：[[side, offset, anchor], ...]。

    - 仅左墙：["左", local_y, "左"]（占局部 [0, offset, 1, 3]）；
    - 仅底墙：["下", local_x, "下"]（占局部 [offset, h - 1, 3, 1]，彻底解除 h-1 硬绑定）；
    - 左+底双墙：共享左下角锚点，底墙 ["下", local_x, "下"]，
      左墙记距底偏移 ["左", (h - 1) - local_y, "左下"]（占局部 [0, (h - 1) - offset, 1, 3]）。
    """
    walls = [w3 for w3, _ in _extract_raw_walls_with_ores(q)]
    walls.sort()
    return walls


def _raw_free_wall_ore_quota(q: dict) -> Any:
    quota = q.get("墙口配额")
    if quota is not None:
        return quota
    br = q.get("边界规则")
    if isinstance(br, dict):
        return br.get("墙口配额")
    return None


def extract_wall_ore_quota(q: dict) -> list[int]:
    """返回块级墙口矿种配额 [n_蓝铁矿, n_源矿]。"""
    quota = _raw_free_wall_ore_quota(q)
    if isinstance(quota, dict):
        return [int(quota.get("蓝铁矿", 0)), int(quota.get("源矿", 0))]
    if isinstance(quota, (list, tuple)) and len(quota) == 2:
        return [int(quota[0]), int(quota[1])]
    n_iron = 0
    n_src = 0
    for row in q.get("墙口") or []:
        cnt = int(row.get("数", 1))
        ore = str(row.get("矿") or "")
        if ore == "蓝铁矿":
            n_iron += cnt
        elif ore == "源矿":
            n_src += cnt
    return [int(n_iron), int(n_src)]


def extract_local_core(q: dict) -> dict | None:
    core = q.get("核心")
    if not core:
        return None
    x0, y0, _, _ = (int(v) for v in q["框"])
    pos = core.get("左上") if "左上" in core else core.get("位置")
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
        "rel_pos": ([int(pos[0]) - x0, int(pos[1]) - y0] if pos is not None else None),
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
        # 2 元组 [ew, eh] 为根层自由空地尺寸声明，尚未固定坐标，局部截交为空
        return []
    elif (
        isinstance(raw, (list, tuple))
        and len(raw) == 4
        and all(isinstance(v, int) for v in raw)
    ):
        rects_global.append((int(raw[0]), int(raw[1]), int(raw[2]), int(raw[3])))
    else:
        for item in raw:
            if len(item) == 2:
                continue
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

    - geometry_only=True（L1 刚体装箱割）：不绑矿种、不绑核心轴向与配方；
    - geometry_only=False（exact_relaxed 割）：绑定几何槽位 + wall_ore_quota=[n_iron, n_src]；
      若 q 不含自由 "墙口配额" 且存在混合或部分闲置固定单口矿种，附带 fixed_wall_ores 防误杀自由配额查询。
    """
    walls_with_ore = _extract_raw_walls_with_ores(q)
    walls_3tuple = sorted(w3 for w3, _ in walls_with_ore)
    core = extract_local_core(q)
    reserves = extract_local_reserves(q)
    if geometry_only:
        geom_core = (
            {"rel_pos": core["rel_pos"]}
            if (core is not None and core.get("rel_pos") is not None)
            else None
        )
        return {"walls": walls_3tuple, "core": geom_core, "reserves": reserves}

    quota = extract_wall_ore_quota(q)
    n_iron, n_src = int(quota[0]), int(quota[1])
    out: dict[str, Any] = {
        "walls": walls_3tuple,
        "wall_ore_quota": [n_iron, n_src],
        "core": core,
        "reserves": reserves,
    }
    has_free_quota = _raw_free_wall_ore_quota(q) is not None
    if not has_free_quota and walls_3tuple:
        if (n_iron > 0 and n_src > 0) or (n_iron + n_src != len(walls_3tuple)):
            out["fixed_wall_ores"] = sorted(
                [w3[0], w3[1], w3[2], ore] for w3, ore in walls_with_ore
            )
    return out


def fixture_is_empty(fixture: dict) -> bool:
    return (
        not fixture.get("walls")
        and fixture.get("core") is None
        and not fixture.get("reserves")
    )


def _extended_periodic_wall_entries(
    walls_list: list[list],
    w: int,
    h: int,
    periodic_wall_axes: list[str] | tuple[str, ...] | None,
) -> list[list]:
    """在沿单侧外墙轴扩至沙盒尺寸时，按真实基地周期 3（保留 1 格合法缺口裕度）补齐外扩段刚体墙口。"""
    out = [list(we) for we in walls_list]
    if not periodic_wall_axes or not walls_list:
        return out
    pwa_set = set(periodic_wall_axes)
    has_left = any(we[0] == "左" for we in walls_list)
    has_bot = any(we[0] == "下" for we in walls_list)
    if "h" in pwa_set and has_left and not has_bot:
        max_end = max(int(we[1]) + WALL_SPAN for we in walls_list)
        seen_gaps = max(0, max_end - WALL_SPAN * len(walls_list))
        rem_gap_margin = 0 if seen_gaps >= 1 else 1
        y_cur = max_end
        while y_cur + WALL_SPAN <= int(h) - rem_gap_margin:
            out.append(["左", int(y_cur), "左"])
            y_cur += WALL_SPAN
    if "w" in pwa_set and has_bot and not has_left:
        max_end = max(int(we[1]) + WALL_SPAN for we in walls_list)
        seen_gaps = max(0, max_end - WALL_SPAN * len(walls_list))
        rem_gap_margin = 0 if seen_gaps >= 1 else 1
        x_cur = max_end
        while x_cur + WALL_SPAN <= int(w) - rem_gap_margin:
            out.append(["下", int(x_cur), "下"])
            x_cur += WALL_SPAN
    out.sort()
    return out


def fixed_obstacle_rects(
    fixture: dict,
    h: int | None = None,
    *,
    w: int | None = None,
    periodic_wall_axes: list[str] | tuple[str, ...] | None = None,
) -> list[tuple[int, int, int, int]]:
    """将局部 fixture 转为给定宽高下的块内 2D 刚体障碍矩形列表 (rx, ry, rw, rh)。0 wall_landings！"""
    eff_h = DEFAULT_ROOT_SPAN if h is None else int(h)
    eff_w = DEFAULT_ROOT_SPAN if w is None else int(w)
    walls_eff = _extended_periodic_wall_entries(
        list(fixture.get("walls") or []), eff_w, eff_h, periodic_wall_axes
    )
    rects: list[tuple[int, int, int, int]] = []
    for we in walls_eff:
        _, wx, wy, ww, wh = _wall_entry_to_local_rect(we, eff_h)
        rects.append((int(wx), int(wy), int(ww), int(wh)))
    core = fixture.get("core")
    if isinstance(core, dict) and isinstance(core.get("rel_pos"), (list, tuple)):
        cx, cy = core["rel_pos"]
        rects.append((int(cx), int(cy), CORE_SPAN, CORE_SPAN))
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
    """检查过界带是否有窄于该边真自由合法格集合的段或钉死格；若全部真自由面整边自由则返回 None。"""
    x0, y0, w, h = (int(v) for v in q["框"])
    pins = q.get("过界带") or []
    if not pins:
        return None
    fixture = extract_fixture(q, geometry_only=False)
    raw_windows: list[list] = []
    pinned_flags: list[bool] = []
    for r in pins:
        side = str(r["边"])
        base = y0 if side in ("左", "右") else x0
        span = h if side in ("左", "右") else w
        slot = r.get("格")
        seg = r.get("段")
        if slot is not None:
            s_val = int(slot)
            if "版本" in q and "段" not in r:
                lo_rel = hi_rel = s_val
            else:
                lo_rel = hi_rel = s_val - base
            pinned_flags.append(True)
        elif seg is not None:
            lo_rel = max(0, int(seg[0]) - base)
            hi_rel = min(span - 1, int(seg[1]) - base)
            pinned_flags.append(False)
        else:
            lo_rel, hi_rel = 0, span - 1
            pinned_flags.append(False)
        raw_windows.append(
            [side, str(r["向"]), str(r["货"]), int(r["速"]), int(lo_rel), int(hi_rel)]
        )
    return _restore_true_free_pin_windows(
        raw_windows, w, h, fixture, pinned_flags=pinned_flags
    )


def extract_boundary_assumptions(q: dict) -> dict:
    power = q.get("供电") or {}
    boundary = q.get("边界规则") or {}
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
        "has_forbid_bridges": bool(boundary.get("forbid_bridge_cells")),
    }


def is_rule_dim_monotone(rule: dict) -> bool:
    """判断永久割规则在框尺寸 (w, h) 缩小方向 qw <= rw, qh <= rh 上是否严格保持无解单调性。"""
    cached = rule.get("_dim_mono")
    if isinstance(cached, bool):
        return cached
    fix = rule.get("fixture") or {}
    walls = fix.get("walls") or []
    if any(
        isinstance(w, (list, tuple)) and len(w) >= 4 and str(w[0]) == "下"
        for w in walls
    ):
        return False
    has_bottom_anchor = any(
        len(w) == 3 and w[2] in ("下", "左下")
        for w in walls
    )
    has_top_left_wall = any(
        (len(w) == 3 and w[2] == "左")
        or (len(w) == 4 and w[0] == "左" and not has_bottom_anchor)
        for w in walls
    )
    has_top_anchor = (
        (fix.get("core") is not None)
        or bool(fix.get("reserves"))
        or (has_bottom_anchor and has_top_left_wall)
    )
    has_opposite_anchors = has_bottom_anchor and has_top_anchor

    kind = rule.get("kind")
    if kind == "L1":
        return not has_opposite_anchors
    if kind == "exact_relaxed":
        return (
            rule.get("power_scope") == "relaxed_ignore"
            and rule.get("pinned_segments") is None
            and not bool(fix.get("reserves"))
            and fix.get("core") is None
            and not has_opposite_anchors
        )
    return False


def _solve_l1_rigid_pack_measured(
    w: int,
    h: int,
    shapes: list[int] | tuple[int, int, int],
    fixed_rects: list[tuple[int, int, int, int]] | tuple[tuple[int, int, int, int], ...] = (),
    timeout_s: float | None = None,
) -> tuple[str, float | None]:
    """无桩、无 wall_landings 的 2D 刚体不重叠 CP-SAT 判定器；仅在实际调用 CP-SAT 时返回实测 wall_time。"""
    W, H = int(w), int(h)
    n0, n1, n2 = int(shapes[0]), int(shapes[1]), int(shapes[2])
    if W <= 0 or H <= 0:
        return "INFEASIBLE", None

    clean_fixed: list[tuple[int, int, int, int]] = []
    fixed_area = 0
    for i, (rx, ry, rw, rh) in enumerate(fixed_rects):
        irx, iry, irw, irh = int(rx), int(ry), int(rw), int(rh)
        if irw <= 0 or irh <= 0:
            continue
        if irx < 0 or iry < 0 or irx + irw > W or iry + irh > H:
            return "INFEASIBLE", None
        for ox, oy, ow, oh in clean_fixed:
            if not (irx + irw <= ox or ox + ow <= irx or iry + irh <= oy or oy + oh <= iry):
                return "INFEASIBLE", None
        clean_fixed.append((irx, iry, irw, irh))
        fixed_area += irw * irh

    body_area = sum(a * b * int(n) for (a, b), n in zip(SIZES3, (n0, n1, n2)))
    if fixed_area + body_area > W * H:
        return "INFEASIBLE", None
    try:
        from .bare_table import is_bare_impossible  # type: ignore

        if is_bare_impossible((n0, n1, n2), W, H):
            return "INFEASIBLE", None
    except Exception:
        pass
    if body_area == 0:
        return "FEASIBLE", None

    if timeout_s is not None and float(timeout_s) <= 0.0:
        return "UNKNOWN", None

    m = cp.CpModel()
    xs = [m.new_fixed_size_interval_var(rx, rw, "") for rx, _, rw, _ in clean_fixed]
    ys = [m.new_fixed_size_interval_var(ry, rh, "") for _, ry, _, rh in clean_fixed]
    for (a, b), count in zip(SIZES3, (n0, n1, n2)):
        prev_key = None
        for _ in range(int(count)):
            if a == b:
                if a > W or b > H:
                    return "INFEASIBLE", None
                x = m.new_int_var(0, W - a, "")
                y = m.new_int_var(0, H - b, "")
                xs.append(m.new_fixed_size_interval_var(x, a, ""))
                ys.append(m.new_fixed_size_interval_var(y, b, ""))
            else:
                can0 = a <= W and b <= H
                can1 = b <= W and a <= H
                if not can0 and not can1:
                    return "INFEASIBLE", None
                if can0 and not can1:
                    x = m.new_int_var(0, W - a, "")
                    y = m.new_int_var(0, H - b, "")
                    xs.append(m.new_fixed_size_interval_var(x, a, ""))
                    ys.append(m.new_fixed_size_interval_var(y, b, ""))
                elif can1 and not can0:
                    x = m.new_int_var(0, W - b, "")
                    y = m.new_int_var(0, H - a, "")
                    xs.append(m.new_fixed_size_interval_var(x, b, ""))
                    ys.append(m.new_fixed_size_interval_var(y, a, ""))
                else:
                    rot = m.new_bool_var("")
                    lo_d = min(a, b)
                    x = m.new_int_var(0, W - lo_d, "")
                    y = m.new_int_var(0, H - lo_d, "")
                    u = m.new_int_var(lo_d, W, "")
                    v = m.new_int_var(lo_d, H, "")
                    dx = a + (b - a) * rot
                    dy = b + (a - b) * rot
                    xs.append(m.new_interval_var(x, dx, u, ""))
                    ys.append(m.new_interval_var(y, dy, v, ""))
            key = x * (H + 1) + y
            if prev_key is not None:
                m.add(key > prev_key)
            prev_key = key

    m.add_no_overlap_2d(xs, ys)
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.stop_after_first_solution = True
    if timeout_s is not None:
        solver.parameters.max_time_in_seconds = float(timeout_s)
    code = solver.solve(m)
    cp_dt = float(solver.wall_time)
    if code == cp.INFEASIBLE:
        obs = cp_dt if (cp_dt > 0.0 and int(solver.num_branches) > 0) else None
        return "INFEASIBLE", obs
    if code in (cp.OPTIMAL, cp.FEASIBLE):
        return "FEASIBLE", None
    return "UNKNOWN", None


def solve_l1_rigid_pack(
    w: int,
    h: int,
    shapes: list[int] | tuple[int, int, int],
    fixed_rects: list[tuple[int, int, int, int]] | tuple[tuple[int, int, int, int], ...] = (),
    timeout_s: float | None = None,
) -> str:
    """无桩、无 wall_landings 的纯 2D 刚体不重叠 CP-SAT 判定器。"""
    st, _ = _solve_l1_rigid_pack_measured(w, h, shapes, fixed_rects, timeout_s)
    return st


def _d4_transform_rect(
    rx: int, ry: int, rw: int, rh: int, W: int | None, H: int | None, op: str
) -> list[int] | None:
    if op == "id":
        return [rx, ry, rw, rh]
    if op == "flip_x":
        return None if W is None else [W - rx - rw, ry, rw, rh]
    if op == "flip_y":
        return None if H is None else [rx, H - ry - rh, rw, rh]
    if op == "rot_180":
        return None if (W is None or H is None) else [W - rx - rw, H - ry - rh, rw, rh]
    if op == "diag_main":
        return [ry, rx, rh, rw]
    if op == "rot_ccw":
        return None if W is None else [ry, W - rx - rw, rh, rw]
    if op == "rot_cw":
        return None if H is None else [H - ry - rh, rx, rh, rw]
    if op == "diag_anti":
        return None if (W is None or H is None) else [H - ry - rh, W - rx - rw, rh, rw]
    raise ValueError(f"Unknown D4 op: {op}")


def _d4_transform_wall_3tuple(
    w3: list, W: int | None, H: int | None, op: str, wall_cls: str
) -> list | None:
    s, off, anc = str(w3[0]), int(w3[1]), str(w3[2])
    if op == "id":
        return [s, off, anc]
    if wall_cls == "left_only":
        if anc == "左下":
            if H is None:
                return None
            ly = H - 1 - off
        else:
            ly = off
        if op == "flip_y":
            return None if H is None else ["左", H - WALL_SPAN - ly, "左"]
        if op == "rot_ccw":
            return ["下", ly, "下"]
        if op == "diag_anti":
            return None if H is None else ["下", H - WALL_SPAN - ly, "下"]
        return None
    if wall_cls == "bottom_only":
        if op == "flip_x":
            return None if W is None else ["下", W - WALL_SPAN - off, "下"]
        if op == "rot_cw":
            return ["左", off, "左"]
        if op == "diag_anti":
            return None if W is None else ["左", W - WALL_SPAN - off, "左"]
        return None
    if wall_cls == "double":
        if op == "diag_anti":
            if s == "左" and anc == "左下":
                return ["下", off - 2, "下"]
            if s == "下" and anc == "下":
                return ["左", off + 2, "左下"]
        return None
    return None


def d4_transform_rule(rule: dict, op: str) -> dict | None:
    """在正方形 D4 八向对称群下变换静态永久割规则（8/4/2 合法变体，打通左墙<->底墙旋转互通与核取货轴翻转）。"""
    if not rule.get("static_only", True):
        return rule if op == "id" else None
    if op == "id":
        return {k: v for k, v in rule.items() if k != "id"}

    if rule["kind"] == "L2":
        # 截面位置和方向依赖原坐标系；尚未对它们做镜像或转轴。
        return None
    W: int | None = int(rule["w"]) if rule.get("w") is not None else None
    H: int | None = int(rule["h"]) if rule.get("h") is not None else None
    fix = rule["fixture"]
    walls = fix.get("walls") or []
    core = fix.get("core")
    reserves = fix.get("reserves") or []

    has_left = any(w[0] == "左" for w in walls)
    has_bot = any(w[0] == "下" for w in walls)

    if not walls:
        wall_cls = "none"
        if core is not None or reserves:
            if W is not None and H is not None:
                allowed: tuple[str, ...] = D4_OPS
            elif W is None and H is not None:
                allowed = ("id", "flip_y")
            elif W is not None and H is None:
                allowed = ("id", "flip_x")
            else:
                allowed = ("id",)
            if op not in allowed:
                return None
    elif has_left and not has_bot:
        wall_cls = "left_only"
        if op not in ("id", "flip_y", "rot_ccw", "diag_anti"):
            return None
    elif has_bot and not has_left:
        wall_cls = "bottom_only"
        if op not in ("id", "flip_x", "rot_cw", "diag_anti"):
            return None
    else:
        wall_cls = "double"
        if op not in ("id", "diag_anti"):
            return None

    swaps = D4_SWAPS_AXES[op]
    new_w, new_h = (H, W) if swaps else (W, H)
    smap = D4_SIDE_MAP[op]
    srev = D4_SIDE_REV[op]

    new_walls = []
    for w3 in walls:
        tw = _d4_transform_wall_3tuple(w3, W, H, op, wall_cls)
        if tw is None:
            return None
        new_walls.append(tw)
    new_walls.sort()

    new_fwo = None
    if fix.get("fixed_wall_ores") is not None:
        new_fwo = []
        for f_row in fix["fixed_wall_ores"]:
            tw = _d4_transform_wall_3tuple(f_row[:3], W, H, op, wall_cls)
            if tw is None:
                return None
            new_fwo.append([tw[0], tw[1], tw[2], str(f_row[3])])
        new_fwo.sort()

    new_core = None
    if core is not None:
        rpos = core.get("rel_pos")
        if rpos is None:
            return None
        tr = _d4_transform_rect(int(rpos[0]), int(rpos[1]), CORE_SPAN, CORE_SPAN, W, H, op)
        if tr is None:
            return None
        if rule["kind"] == "L1":
            new_core = {"rel_pos": [tr[0], tr[1]]}
        else:
            old_ax = str(core.get("取货轴") or "")
            if swaps:
                new_ax = "左右" if old_ax == "上下" else ("上下" if old_ax == "左右" else old_ax)
            else:
                new_ax = old_ax
            new_cores = sorted(
                [str(m_ore), int(cnt), (smap[str(sd)] if sd else "")]
                for m_ore, cnt, sd in (core.get("出矿") or [])
            )
            new_sinks = sorted(
                [str(it), int(rt), int(cnt)]
                for it, rt, cnt in (core.get("收货") or [])
            )
            new_core = {
                "rel_pos": [tr[0], tr[1]],
                "取货轴": new_ax,
                "出矿": new_cores,
                "收货": new_sinks,
            }

    new_res = []
    for rx, ry, rw, rh in reserves:
        tr = _d4_transform_rect(int(rx), int(ry), int(rw), int(rh), W, H, op)
        if tr is None:
            return None
        new_res.append(tr)
    new_res.sort()

    new_fix: dict[str, Any] = {
        "walls": new_walls,
        "core": new_core,
        "reserves": new_res,
    }
    if rule["kind"] == "L1_plus" and new_core:
        new_fix["core"] = {"rel_pos": new_core["rel_pos"]}
        if rule["core_cells"]:
            new_fix["core"]["取货轴"] = new_core["取货轴"]
    if rule["kind"] == "exact_relaxed":
        wq = fix.get("wall_ore_quota") or [0, 0]
        new_fix["wall_ore_quota"] = [int(wq[0]), int(wq[1])]
        if new_fwo is not None:
            new_fix["fixed_wall_ores"] = new_fwo

    out = {k: v for k, v in rule.items() if k != "id"}
    if "shapes" in out and isinstance(out["shapes"], list):
        out["shapes"] = list(out["shapes"])
    if "specs" in out and isinstance(out["specs"], dict):
        out["specs"] = dict(out["specs"])
    if "boxes" in out and isinstance(out["boxes"], list):
        out["boxes"] = [[b[0], [list(ln) for ln in b[1]]] for b in out["boxes"]]
    out["w"] = new_w
    out["h"] = new_h
    out["fixture"] = new_fix

    raw_pwa = rule.get("periodic_wall_axes")
    if raw_pwa:
        if swaps:
            out["periodic_wall_axes"] = sorted(
                {"h" if ax == "w" else "w" for ax in raw_pwa if ax in ("w", "h")}
            )
        else:
            out["periodic_wall_axes"] = sorted({str(ax) for ax in raw_pwa if ax in ("w", "h")})

    if rule["kind"] == "exact_relaxed":
        out["face"] = sorted(
            [smap[str(sd)], str(io), str(it), int(rt), int(n)]
            for sd, io, it, rt, n in (rule.get("face") or [])
        )
        pseg = rule.get("pinned_segments")
        if pseg is not None:
            new_pseg = []
            for sd, io, it, rt, lo_r, hi_r in pseg:
                sd_s = str(sd)
                old_span = H if sd_s in ("左", "右") else W
                nsd = smap[sd_s]
                lo_i, hi_i = int(lo_r), int(hi_r)
                if srev[sd_s]:
                    if old_span is None:
                        return None
                    nlo, nhi = old_span - 1 - hi_i, old_span - 1 - lo_i
                else:
                    nlo, nhi = lo_i, hi_i
                new_pseg.append([nsd, str(io), str(it), int(rt), int(nlo), int(nhi)])
            new_pseg.sort()
            out["pinned_segments"] = new_pseg

    if rule.get("_is_norm"):
        if "periodic_wall_axes" in out and not out["periodic_wall_axes"]:
            out.pop("periodic_wall_axes", None)
        if out.get("pinned_segments") is not None and (new_walls or new_core is not None or new_res):
            out["pinned_segments"] = _restore_true_free_pin_windows(
                out["pinned_segments"], new_w, new_h, new_fix
            )
        return out
    return normalize_cut_rule(out)


def _variant_dedup_key(tr: dict) -> tuple:
    fix = tr["fixture"]
    walls_t = tuple(tuple(w) for w in (fix.get("walls") or []))
    res_t = tuple(tuple(r) for r in (fix.get("reserves") or []))
    core = fix.get("core")
    if core is None:
        core_t: Any = None
    elif tr["kind"] == "L1":
        core_t = tuple(core["rel_pos"])
    else:
        core_t = (
            tuple(core["rel_pos"]),
            core.get("取货轴"),
            tuple(tuple(x) for x in (core.get("出矿") or [])),
            tuple(tuple(x) for x in (core.get("收货") or [])),
        )
    fwo_t = (
        tuple(tuple(x) for x in fix["fixed_wall_ores"])
        if fix.get("fixed_wall_ores") is not None
        else None
    )
    pwa_t = tuple(tr.get("periodic_wall_axes") or ())
    if tr["kind"] == "L1":
        return (tr.get("w"), tr.get("h"), walls_t, core_t, res_t, pwa_t)
    face_t = tuple(tuple(r) for r in (tr.get("face") or []))
    pseg = tr.get("pinned_segments")
    pseg_t = tuple(tuple(r) for r in pseg) if pseg is not None else None
    return (tr.get("w"), tr.get("h"), walls_t, core_t, res_t, fwo_t, pwa_t, face_t, pseg_t)


def symmetric_variants(rule: dict, *, _already_normalized: bool = False) -> list[dict]:
    """展开静态永久割在正方形 D4 对称群下的全部去重合法变体（空/定框核空地 8 变体、单墙左<->底 4 变体、双墙 2 变体）。"""
    if rule["kind"] == "L2" or not rule.get("static_only", True):
        return [{k: v for k, v in rule.items() if k != "id" and not k.startswith("_")}]
    base = dict(rule) if _already_normalized else normalize_cut_rule(rule)
    base.pop("id", None)
    base["_is_norm"] = True
    out: list[dict] = []
    seen: set[tuple] = set()
    for op in D4_OPS:
        tr = d4_transform_rule(base, op)
        if tr is None:
            continue
        tr.pop("_is_norm", None)
        dk = _variant_dedup_key(tr)
        if dk not in seen:
            seen.add(dk)
            out.append(tr)
    base.pop("_is_norm", None)
    return out if out else [base]


variants = symmetric_variants


def _flexible_role_groups_from_rule(rule: dict):
    cat = _spec_catalog()
    units = []
    balance = Counter()
    for sp, n in sorted((rule.get("specs") or {}).items()):
        if n > 0:
            info = cat[sp]
            units.append((sp, n, info["ins"], info["outs"], {"kind": info["kind"], "spec": sp}))

    pseg = rule.get("pinned_segments")
    if pseg is not None:
        for _sd, io, it, rt, _lo, _hi in pseg:
            balance[(str(it), int(rt))] += 1 if str(io) == "进" else -1
    else:
        for _sd, io, it, rt, cnt in (rule.get("face") or []):
            balance[(str(it), int(rt))] += int(cnt) if str(io) == "进" else -int(cnt)

    fix = rule["fixture"]
    if fix.get("fixed_wall_ores") is not None:
        for _s, _off, _anc, ore in fix["fixed_wall_ores"]:
            if ore:
                balance[(str(ore), 20)] += 1
    else:
        wq = fix.get("wall_ore_quota") or [0, 0]
        if int(wq[0]) > 0:
            balance[("蓝铁矿", 20)] += int(wq[0])
        if int(wq[1]) > 0:
            balance[("源矿", 20)] += int(wq[1])

    core = fix.get("core")
    if core is not None:
        for m_ore, cnt, _sd in (core.get("出矿") or []):
            if int(cnt) > 0:
                balance[(str(m_ore), 20)] += int(cnt)
        for it, rt, cnt in (core.get("收货") or []):
            if int(cnt) > 0:
                balance[(str(it), int(rt))] -= int(cnt)

    for b_idx, (_b_item, lanes) in enumerate(rule.get("boxes") or []):
        b_ins = tuple((str(it), int(rt)) for it, rt in lanes)
        units.append((f"箱{b_idx}", 1, b_ins, (), {"kind": "协议储存箱", "box": b_idx}))
    return role_groups(
        units,
        balance,
        PRODUCTS,
        half_three=bool(rule.get("half_leaf_three_way")),
        allow_product_merge=bool(rule.get("allow_product_merge")),
    )


def _physical_role(mode, payload):
    """保留同时生效的端口和接法分组。重命名只作用于货物标签。"""
    if mode == "fixed":
        name, count, ins, outs, fields = payload
        members = [(name, ins, outs, fields)]
        counts = ()
    elif mode == "flex_split":
        base, multi, split, total, need = payload
        members = [base, multi, split]
        count, counts = 1, (total, need)
    else:
        junction, choices = payload
        members = [member for choice in choices for member in choice]
        if not choices:
            name, _, ins, outs, fields = junction
            members = [(name, ins, outs, fields)]
        count, counts = 1, tuple(map(len, choices))
    kinds = tuple(PHYS_KIND_MAP[fields["kind"]] for _, _, _, fields in members)
    ports = tuple(
        tuple(sorted(Counter(channels).items()))
        for _, ins, outs, _ in members
        for channels in (ins, outs)
    )
    return ((mode, kinds, counts), ports), count


def extract_colored_hypergraph(rule: dict) -> dict[str, Any]:
    """按精确模型允许的接法建图，包括串联合流的中间带和禁止合流的情形。"""
    fix = rule["fixture"]
    agg_roles: Counter[tuple] = Counter()
    for mode, payload in _flexible_role_groups_from_rule(rule):
        role, count = _physical_role(mode, payload)
        agg_roles[role] += count
    role_items = tuple(sorted(agg_roles.items()))

    pwa = tuple(rule.get("periodic_wall_axes") or ())
    if pwa:
        # 周期外墙消融规则不锚定具体墙口个数，仅锚定周期轴向（匹配时由 _periodic_walls_match 严控）
        walls_geom: tuple = ("periodic", pwa)
    else:
        walls_geom = tuple((str(w[0]), int(w[1]), str(w[2])) for w in (fix.get("walls") or []))

    if fix.get("fixed_wall_ores") is not None:
        fwo_list = tuple(
            ((str(r[0]), int(r[1]), str(r[2])), ((str(r[3]), 20) if r[3] else None))
            for r in fix["fixed_wall_ores"]
        )
        wall_colors: tuple = ("fixed_wall_ores", fwo_list)
    else:
        wq = fix.get("wall_ore_quota") or [0, 0]
        wq_cnt: Counter[tuple[str, int]] = Counter()
        if int(wq[0]) > 0:
            wq_cnt[("蓝铁矿", 20)] += int(wq[0])
        if int(wq[1]) > 0:
            wq_cnt[("源矿", 20)] += int(wq[1])
        wall_colors = ("wall_quota", tuple(sorted(wq_cnt.items())))

    core = fix.get("core")
    if core is None:
        core_struct = None
    else:
        c_ores_cnt: Counter[tuple[str, tuple[str, int]]] = Counter()
        for m_ore, cnt, sd in (core.get("出矿") or []):
            if int(cnt) > 0:
                c_ores_cnt[(str(sd or ""), (str(m_ore), 20))] += int(cnt)
        c_sinks_cnt: Counter[tuple[str, int]] = Counter()
        for it, rt, cnt in (core.get("收货") or []):
            if int(cnt) > 0:
                c_sinks_cnt[(str(it), int(rt))] += int(cnt)
        core_struct = (
            (int(core["rel_pos"][0]), int(core["rel_pos"][1])),
            str(core.get("取货轴") or ""),
            tuple(sorted(c_ores_cnt.items())),
            tuple(sorted(c_sinks_cnt.items())),
        )

    res_geom = tuple((int(r[0]), int(r[1]), int(r[2]), int(r[3])) for r in (fix.get("reserves") or []))

    pseg = rule.get("pinned_segments")
    if pseg is not None:
        win_cnt: Counter[tuple] = Counter()
        for sd, io, it, rt, lo_r, hi_r in pseg:
            win_cnt[(str(sd), str(io), (str(it), int(rt)), int(lo_r), int(hi_r))] += 1
        face_struct: tuple = ("pinned", tuple(sorted(win_cnt.items())))
    else:
        f_cnt: Counter[tuple] = Counter()
        for sd, io, it, rt, n in (rule.get("face") or []):
            f_cnt[(str(sd), str(io), (str(it), int(rt)))] += int(n)
        face_struct = ("free", tuple(sorted(f_cnt.items())))

    return {
        "roles": role_items,
        "walls_geom": walls_geom,
        "wall_colors": wall_colors,
        "core": core_struct,
        "reserves": res_geom,
        "face": face_struct,
    }


def _collect_tags_in_hg(hg: dict[str, Any]) -> list[tuple[str, int]]:
    tags: set[tuple[str, int]] = set()
    for (_, ports), _ in hg["roles"]:
        tags.update(tag for group in ports for tag, _ in group)
    wmode, wpayload = hg["wall_colors"]
    if wmode == "fixed_wall_ores":
        for _, t in wpayload:
            if t is not None:
                tags.add(t)
    else:
        for t, _ in wpayload:
            tags.add(t)
    if hg["core"] is not None:
        for (_, t), _ in hg["core"][2]:
            tags.add(t)
        for t, _ in hg["core"][3]:
            tags.add(t)
    fmode, fpayload = hg["face"]
    if fmode == "pinned":
        for (_, _, t, _, _), _ in fpayload:
            tags.add(t)
    else:
        for (_, _, t), _ in fpayload:
            tags.add(t)
    return sorted(tags)


def _apply_tag_renaming_hg(hg: dict[str, Any], mapping: dict[tuple[str, int], int]) -> tuple:
    new_roles = []
    for (shape, ports), cnt in hg["roles"]:
        mapped = tuple(tuple(sorted((mapping[t], c) for t, c in group)) for group in ports)
        new_roles.append(((shape, mapped), cnt))
    new_roles.sort()

    wmode, wpayload = hg["wall_colors"]
    if wmode == "fixed_wall_ores":
        nw = (wmode, tuple((w3, (mapping[t] if t is not None else -1)) for w3, t in wpayload))
    else:
        nw = (wmode, tuple(sorted((mapping[t], c) for t, c in wpayload)))

    if hg["core"] is None:
        nc = None
    else:
        rpos, cax, cores, csinks = hg["core"]
        nc = (
            rpos,
            cax,
            tuple(sorted(((sd, mapping[t]), c) for (sd, t), c in cores)),
            tuple(sorted((mapping[t], c) for t, c in csinks)),
        )

    fmode, fpayload = hg["face"]
    if fmode == "pinned":
        nf = (fmode, tuple(sorted(((sd, io, mapping[t], lo, hi), c) for (sd, io, t, lo, hi), c in fpayload)))
    else:
        nf = (fmode, tuple(sorted(((sd, io, mapping[t]), c) for (sd, io, t), c in fpayload)))

    return (tuple(new_roles), hg["walls_geom"], nw, nc, hg["reserves"], nf)


def _project_hg_to_tags(hg: dict[str, Any], keep_tags: set[tuple[str, int]]) -> dict[str, Any]:
    roles_sub = []
    for (shape, ports), cnt in hg["roles"]:
        if any(tag in keep_tags for group in ports for tag, _ in group):
            roles_sub.append(((shape, ports), cnt))
    wmode, wpayload = hg["wall_colors"]
    if wmode == "fixed_wall_ores":
        wc_sub = (wmode, tuple((w3, (t if t in keep_tags else None)) for w3, t in wpayload))
    else:
        wc_sub = (wmode, tuple((t, c) for t, c in wpayload if t in keep_tags))
    if hg["core"] is None:
        core_sub = None
    else:
        rpos, cax, cores, csinks = hg["core"]
        core_sub = (
            rpos,
            cax,
            tuple(((sd, t), c) for (sd, t), c in cores if t in keep_tags),
            tuple((t, c) for t, c in csinks if t in keep_tags),
        )
    fmode, fpayload = hg["face"]
    if fmode == "pinned":
        f_sub = (fmode, tuple(((sd, io, t, lo, hi), c) for (sd, io, t, lo, hi), c in fpayload if t in keep_tags))
    else:
        f_sub = (fmode, tuple(((sd, io, t), c) for (sd, io, t), c in fpayload if t in keep_tags))
    return {
        "roles": tuple(roles_sub),
        "walls_geom": (),
        "wall_colors": wc_sub,
        "core": core_sub,
        "reserves": (),
        "face": f_sub,
    }


def _canonicalize_tag_subset_with_order(
    hg_sub: dict[str, Any],
    sub_tags: list[tuple[str, int]],
    role_hyperedges: list[tuple[Any, set[tuple[str, int]]]],
    base_color: dict[tuple[str, int], tuple],
) -> tuple[tuple, list[tuple[str, int]]]:
    if len(sub_tags) <= 1:
        mapping = {t: i for i, t in enumerate(sub_tags)}
        return _apply_tag_renaming_hg(hg_sub, mapping), list(sub_tags)

    col: dict[tuple[str, int], Any] = {t: base_color[t] for t in sub_tags}
    for _ in range(2):
        nxt = {}
        for t in sub_tags:
            nbrs = []
            for r_shape, tset in role_hyperedges:
                if t in tset:
                    nbrs.append((r_shape, tuple(sorted(col[u] for u in tset if u != t))))
            nxt[t] = (col[t], tuple(sorted(nbrs)))
        uniq_c = {c: idx for idx, c in enumerate(sorted(set(nxt.values())))}
        col = {t: uniq_c[nxt[t]] for t in sub_tags}

    # Precompute exact incidence signature per tag for twin-automorphism pruning
    exact_inc_by_tag: dict[tuple[str, int], tuple] = {}
    for t in sub_tags:
        role_occ = []
        for idx_r, ((_, ports), cnt) in enumerate(hg_sub["roles"]):
            vec = tuple(sum(n for label, n in group if label == t) for group in ports)
            if any(vec):
                others = tuple(tuple(pair for pair in group if pair[0] != t) for group in ports)
                role_occ.append((idx_r, vec, others, cnt))
        exact_inc_by_tag[t] = (base_color[t], tuple(role_occ))

    best_sig: tuple | None = None
    best_map: dict[tuple[str, int], int] | None = None
    assigned: dict[tuple[str, int], int] = {}
    leaves_seen = 0

    def search(cur_col: dict[tuple[str, int], Any]) -> None:
        nonlocal best_sig, best_map, leaves_seen
        if leaves_seen >= 32:
            return
        local_assigned = dict(assigned)
        c_map = dict(cur_col)
        while len(local_assigned) < len(sub_tags):
            unassigned = [t for t in sub_tags if t not in local_assigned]
            ref_sig = {}
            for t in unassigned:
                inc_a = []
                for idx_he, (r_shape, tset) in enumerate(role_hyperedges):
                    if t in tset:
                        a_nbrs = tuple(sorted(local_assigned[u] for u in tset if u in local_assigned))
                        u_nbrs = tuple(sorted(c_map[u] for u in tset if u != t and u not in local_assigned))
                        inc_a.append((idx_he, r_shape, a_nbrs, u_nbrs))
                ref_sig[t] = (c_map[t], tuple(inc_a))
            uniq_r = {c: idx for idx, c in enumerate(sorted(set(ref_sig.values())))}
            c_map = {
                t: ((-1, local_assigned[t]) if t in local_assigned else (0, uniq_r[ref_sig[t]]))
                for t in sub_tags
            }
            by_c: dict[Any, list[tuple[str, int]]] = defaultdict(list)
            for t in unassigned:
                by_c[c_map[t]].append(t)
            singletons = [by_c[k][0] for k in sorted(by_c.keys()) if len(by_c[k]) == 1]
            if singletons:
                for st in singletons:
                    local_assigned[st] = len(local_assigned)
                continue
            target_key = min(by_c.keys(), key=lambda k: (len(by_c[k]), k))
            branch_grp = by_c[target_key]
            # Twin-automorphism orbit deduplication: tags with identical exact incidence to all hyperedges are interchangeable
            dedup_cands: list[tuple[str, int]] = []
            seen_twins: set[tuple] = set()
            for cand_t in branch_grp:
                tsig = exact_inc_by_tag[cand_t]
                if tsig not in seen_twins:
                    seen_twins.add(tsig)
                    dedup_cands.append(cand_t)
            next_id = len(local_assigned)
            saved_keys = list(assigned.keys())
            for k_f, v_f in local_assigned.items():
                assigned[k_f] = v_f
            for cand_t in dedup_cands:
                assigned[cand_t] = next_id
                search(c_map)
                del assigned[cand_t]
                if leaves_seen >= 32:
                    break
            for k_now in list(assigned.keys()):
                if k_now not in saved_keys:
                    del assigned[k_now]
            return

        leaves_seen += 1
        cand_sig = _apply_tag_renaming_hg(hg_sub, local_assigned)
        if best_sig is None or cand_sig < best_sig:
            best_sig = cand_sig
            best_map = dict(local_assigned)

    search(col)
    assert best_sig is not None and best_map is not None
    ordered_tags = [t for t, _ in sorted(best_map.items(), key=lambda kv: kv[1])]
    return best_sig, ordered_tags


def canonicalize_hypergraph(hg: dict[str, Any]) -> tuple:
    """连通颜色分量分解 + Nauty 个体化精化求严格双射 S_|T| 下的字典序最小规范型。"""
    tags = _collect_tags_in_hg(hg)
    if len(tags) <= 1:
        mapping = {t: i for i, t in enumerate(tags)}
        return _apply_tag_renaming_hg(hg, mapping)

    tag_inc: dict[tuple[str, int], list[Any]] = {t: [] for t in tags}
    role_hyperedges: list[tuple[Any, set[tuple[str, int]]]] = []
    adj: dict[tuple[str, int], set[tuple[str, int]]] = {t: set() for t in tags}

    for (shape, ports), cnt in hg["roles"]:
        multiplicities = tuple(tuple(sorted(n for _, n in group)) for group in ports)
        r_shape = (shape, multiplicities, cnt)
        tset = set()
        for pos, group in enumerate(ports):
            for t, c in group:
                tag_inc[t].append(("role", r_shape, pos, c))
                tset.add(t)
        if tset:
            role_hyperedges.append((r_shape, tset))
            for u in tset:
                adj[u].update(tset - {u})

    wmode, wpayload = hg["wall_colors"]
    if wmode == "fixed_wall_ores":
        for w3, t in wpayload:
            if t is not None:
                tag_inc[t].append(("fwo", w3))
    else:
        for t, c in wpayload:
            tag_inc[t].append(("wq", c))

    if hg["core"] is not None:
        for (sd, t), c in hg["core"][2]:
            tag_inc[t].append(("core_ore", sd, c))
        for t, c in hg["core"][3]:
            tag_inc[t].append(("core_sink", c))

    fmode, fpayload = hg["face"]
    if fmode == "pinned":
        for (sd, io, t, lo, hi), c in fpayload:
            tag_inc[t].append(("pseg", sd, io, lo, hi, c))
    else:
        for (sd, io, t), c in fpayload:
            tag_inc[t].append(("face", sd, io, c))

    base_color = {t: tuple(sorted(tag_inc[t])) for t in tags}

    visited: set[tuple[str, int]] = set()
    comp_results: list[tuple[tuple, list[tuple[str, int]]]] = []
    for t0 in tags:
        if t0 in visited:
            continue
        comp: list[tuple[str, int]] = []
        queue = [t0]
        visited.add(t0)
        while queue:
            u = queue.pop()
            comp.append(u)
            for v in sorted(adj[u]):
                if v not in visited:
                    visited.add(v)
                    queue.append(v)
        comp.sort()
        comp_set = set(comp)
        sub_he = [(rs, ts & comp_set) for rs, ts in role_hyperedges if ts & comp_set]
        hg_sub = _project_hg_to_tags(hg, comp_set)
        comp_sig, comp_order = _canonicalize_tag_subset_with_order(hg_sub, comp, sub_he, base_color)
        comp_results.append((comp_sig, comp_order))

    comp_results.sort(key=lambda pair: pair[0])
    global_map: dict[tuple[str, int], int] = {}
    for _csig, corder in comp_results:
        for t in corder:
            global_map[t] = len(global_map)
    return _apply_tag_renaming_hg(hg, global_map)


def _hg_fast_fingerprint(rule: dict, *, inv_cache: tuple | None = None) -> tuple:
    fix = rule.get("fixture") or {}
    if inv_cache is not None:
        phys_sig, box_mults, wq_multiset_cached = inv_cache
    else:
        cat = _spec_catalog()
        phys_cnt: Counter[tuple] = Counter()
        for sp, raw_n in (rule.get("specs") or {}).items():
            n = int(raw_n)
            if n <= 0 or sp not in cat:
                continue
            info = cat[sp]
            pkind = PHYS_KIND_MAP[str(info["kind"])]
            in_m = tuple(sorted(Counter(info["ins"]).values()))
            out_m = tuple(sorted(Counter(info["outs"]).values()))
            is_flex = ("半圈种植" in sp) or (sp == "砂叶半载粉碎" and bool(rule.get("half_leaf_three_way", False)))
            phys_cnt[(pkind, in_m, out_m, is_flex)] += n
        phys_sig = tuple(sorted(phys_cnt.items()))
        box_mults = tuple(
            sorted(tuple(sorted(Counter((str(it), int(rt)) for it, rt in lanes).values())) for _, lanes in (rule.get("boxes") or []))
        )
        wq_multiset_cached = None

    pseg = rule.get("pinned_segments")
    if pseg is not None:
        p_grp: dict[tuple[str, str], Counter[tuple[str, int, int, int]]] = defaultdict(Counter)
        for sd, io, it, rt, lo, hi in pseg:
            p_grp[(str(sd), str(io))][(str(it), int(rt), int(lo), int(hi))] += 1
        side_sig: tuple = tuple(
            (k, tuple(sorted((lo, hi, c) for (_it, _rt, lo, hi), c in cnt_m.items())))
            for k, cnt_m in sorted(p_grp.items())
        )
    else:
        f_grp: dict[tuple[str, str], list[int]] = defaultdict(list)
        for sd, io, _it, _rt, n in (rule.get("face") or []):
            f_grp[(str(sd), str(io))].append(int(n))
        side_sig = tuple((k, tuple(sorted(vs))) for k, vs in sorted(f_grp.items()))

    pwa = tuple(rule.get("periodic_wall_axes") or ())
    walls_key = pwa if pwa else tuple((str(w[0]), int(w[1]), str(w[2])) for w in (fix.get("walls") or []))
    if inv_cache is not None and wq_multiset_cached is not None:
        wq_multiset = wq_multiset_cached
    else:
        wq = fix.get("wall_ore_quota") or [0, 0]
        wq_multiset = tuple(sorted(int(x) for x in wq if int(x) > 0))
    core = fix.get("core")
    core_geom = (
        (tuple(int(x) for x in (core.get("rel_pos") or ())), str(core.get("取货轴") or ""))
        if isinstance(core, dict)
        else None
    )
    res_geom = tuple(tuple(int(x) for x in r) for r in (fix.get("reserves") or []))
    return (
        core_geom,
        phys_sig,
        box_mults,
        side_sig,
        pseg is not None,
        res_geom,
        walls_key,
        wq_multiset,
    )


def rule_canonical_hypergraph_key(rule: dict) -> tuple | None:
    if rule.get("kind") != "exact_relaxed":
        return None
    try:
        graph = extract_colored_hypergraph(rule)
    except UnbalancedFlow:
        return None
    return canonicalize_hypergraph(graph)


def rule_involved_items(rule: dict) -> set[str]:
    """提取 exact_relaxed 割涉及的完整物料集合 I0（用于颜色投影子集单调匹配与上层编译）。"""
    items: set[str] = set()
    if rule.get("kind") != "exact_relaxed":
        return items
    s_items = spec_items_map()
    for sp, cnt in (rule.get("specs") or {}).items():
        if int(cnt) > 0 and sp in s_items:
            items.update(s_items[sp])
    for b_item, lanes in (rule.get("boxes") or []):
        if b_item:
            items.add(str(b_item))
        for it, _rt in lanes:
            items.add(str(it))
    fix = rule.get("fixture") or {}
    wq = fix.get("wall_ore_quota")
    if isinstance(wq, dict):
        if int(wq.get("蓝铁矿", 0)) > 0:
            items.add("蓝铁矿")
        if int(wq.get("源矿", 0)) > 0:
            items.add("源矿")
    elif isinstance(wq, (list, tuple)) and len(wq) >= 2:
        if int(wq[0]) > 0:
            items.add("蓝铁矿")
        if int(wq[1]) > 0:
            items.add("源矿")
    fwo = fix.get("fixed_wall_ores")
    if isinstance(fwo, list):
        for row in fwo:
            if isinstance(row, (list, tuple)) and len(row) >= 4 and row[3]:
                items.add(str(row[3]))
    core = fix.get("core")
    if isinstance(core, dict):
        for m_ore, cnt, _sd in (core.get("出矿") or []):
            if int(cnt) > 0:
                items.add(str(m_ore))
        for it, _rt, cnt in (core.get("收货") or []):
            if int(cnt) > 0:
                items.add(str(it))
    for _sd, _io, it, _rt, n in (rule.get("face") or []):
        if int(n) > 0:
            items.add(str(it))
    for _sd, _io, it, _rt, _lo, _hi in (rule.get("pinned_segments") or []):
        items.add(str(it))
    return items


def _internal_device_items(rule: dict) -> set[str]:
    """提取块内物理设施（specs/boxes/core/walls）真正生产或消耗的物料集合（不含纯过路 face 物料）。"""
    items: set[str] = set()
    s_items = spec_items_map()
    for sp, cnt in (rule.get("specs") or {}).items():
        if int(cnt) > 0 and sp in s_items:
            items.update(s_items[sp])
    for b_item, lanes in (rule.get("boxes") or []):
        if b_item:
            items.add(str(b_item))
        for it, _rt in lanes:
            items.add(str(it))
    fix = rule.get("fixture") or {}
    wq = fix.get("wall_ore_quota")
    if isinstance(wq, dict):
        if int(wq.get("蓝铁矿", 0)) > 0:
            items.add("蓝铁矿")
        if int(wq.get("源矿", 0)) > 0:
            items.add("源矿")
    elif isinstance(wq, (list, tuple)) and len(wq) >= 2:
        if int(wq[0]) > 0:
            items.add("蓝铁矿")
        if int(wq[1]) > 0:
            items.add("源矿")
    fwo = fix.get("fixed_wall_ores")
    if isinstance(fwo, list):
        for row in fwo:
            if isinstance(row, (list, tuple)) and len(row) >= 4 and row[3]:
                items.add(str(row[3]))
    core = fix.get("core")
    if isinstance(core, dict):
        for m_ore, cnt, _sd in (core.get("出矿") or []):
            if int(cnt) > 0:
                items.add(str(m_ore))
        for it, _rt, cnt in (core.get("收货") or []):
            if int(cnt) > 0:
                items.add(str(it))
    return items


def _connected_item_components_of_rule(rule: dict) -> list[set[str]]:
    """将 exact_relaxed 规则按内部机器/成品箱/核心共现关系分解为连通物料子集。"""
    all_items = rule_involved_items(rule)
    if len(all_items) <= 1:
        return [all_items] if all_items else []
    adj: dict[str, set[str]] = {it: set() for it in all_items}
    s_items = spec_items_map()
    for sp, cnt in (rule.get("specs") or {}).items():
        if int(cnt) > 0 and sp in s_items:
            grp = s_items[sp] & all_items
            for u in grp:
                adj[u].update(grp - {u})
    for b_item, lanes in (rule.get("boxes") or []):
        grp_b = ({str(b_item)} if b_item else set()) | {str(it) for it, _ in lanes}
        grp_b &= all_items
        for u in grp_b:
            adj[u].update(grp_b - {u})
    core = (rule.get("fixture") or {}).get("core")
    if isinstance(core, dict):
        grp_c = (
            {str(m_ore) for m_ore, cnt, _ in (core.get("出矿") or []) if int(cnt) > 0}
            | {str(it) for it, _, cnt in (core.get("收货") or []) if int(cnt) > 0}
        ) & all_items
        for u in grp_c:
            adj[u].update(grp_c - {u})
    visited: set[str] = set()
    comps: list[set[str]] = []
    for it0 in sorted(all_items):
        if it0 in visited:
            continue
        comp: set[str] = set()
        stack = [it0]
        visited.add(it0)
        while stack:
            u = stack.pop()
            comp.add(u)
            for v in adj[u]:
                if v not in visited:
                    visited.add(v)
                    stack.append(v)
        comps.append(comp)
    return comps


def _project_rule_to_items(rule: dict, keep_items: set[str]) -> dict:
    """将无核 exact_relaxed 规则精确投影到连通物料子集 keep_items。"""
    s_items = spec_items_map()
    proj = copy.deepcopy({k: v for k, v in rule.items() if k != "id"})
    proj["specs"] = {
        sp: int(cnt)
        for sp, cnt in (rule.get("specs") or {}).items()
        if int(cnt) > 0 and bool(s_items[sp] & keep_items)
    }
    proj["boxes"] = [
        b
        for b in (rule.get("boxes") or [])
        if (str(b[0]) in keep_items) or any(str(it) in keep_items for it, _ in b[1])
    ]
    smap = _spec_shape_map()
    sh = [0, 0, 0]
    for sp, cnt in proj["specs"].items():
        sh[smap[sp]] += int(cnt)
    sh[0] += len(proj["boxes"])
    proj["shapes"] = sh
    proj["face"] = [
        row for row in (rule.get("face") or []) if str(row[2]) in keep_items
    ]
    if rule.get("pinned_segments") is not None:
        proj["pinned_segments"] = [
            row for row in rule["pinned_segments"] if str(row[2]) in keep_items
        ]
    fix = proj["fixture"]
    wq = fix.get("wall_ore_quota") or [0, 0]
    fix["wall_ore_quota"] = [
        int(wq[0]) if "蓝铁矿" in keep_items else 0,
        int(wq[1]) if "源矿" in keep_items else 0,
    ]
    if fix.get("fixed_wall_ores") is not None:
        fix["fixed_wall_ores"] = [
            [r[0], r[1], r[2], (r[3] if r[3] in keep_items else "")]
            for r in fix["fixed_wall_ores"]
        ]
    return normalize_cut_rule(proj)


def _windows_subsumed(
    rule_windows: list[list] | None,
    target_windows: list[list] | None,
    target_q: dict,
    *,
    i0_items: set[str] | None = None,
) -> bool:
    """若 rule 依赖局部窄段 rule_windows，检查 target（在 i0_items 投影上）的每个同标签口是否完全落入对应窄段内。"""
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
    if i0_items is not None:
        eff_target = [row for row in eff_target if str(row[2]) in i0_items]
    if len(eff_target) != len(rule_windows):
        return False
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


def _rule_windows_subsume_rule_windows(
    broad_win: list[list] | None,
    narrow_win: list[list] | None,
    *,
    i0_items: set[str] | None = None,
) -> bool:
    if broad_win is None:
        return True
    if narrow_win is None:
        return False
    eff_narrow = (
        [row for row in narrow_win if str(row[2]) in i0_items]
        if i0_items is not None
        else narrow_win
    )
    if len(broad_win) != len(eff_narrow):
        return False
    used = [False] * len(broad_win)
    for ns, nio, nit, nrt, nlo, nhi in eff_narrow:
        matched = False
        for j, (bs, bio, bit, brt, blo, bhi) in enumerate(broad_win):
            if (
                not used[j]
                and (ns, nio, nit, nrt) == (bs, bio, bit, brt)
                and blo <= nlo
                and nhi <= bhi
            ):
                used[j] = True
                matched = True
                break
        if not matched:
            return False
    return True


def _periodic_walls_match_query(
    r_walls: list[list],
    q_walls: list[list],
    qw: int,
    qh: int,
    periodic_axes: list[str] | tuple[str, ...],
    *,
    geometry_only: bool,
) -> bool:
    """严格验证候选块 q 的墙口是否嵌入周期外墙消融沙盒（100% 放行稀疏墙合成块，绝不假杀）。"""
    pwa = set(periodic_axes)
    if "h" in pwa and "w" not in pwa:
        if not r_walls or not q_walls or any(w[0] != "左" or w[2] != "左" for w in q_walls):
            return False
        max_r_end = max(int(w[1]) + WALL_SPAN for w in r_walls)
        r_gaps = max(0, max_r_end - WALL_SPAN * len(r_walls))
        if r_gaps > 1 or len(q_walls) < len(r_walls) or qh - WALL_SPAN * len(q_walls) > 1:
            return False
        if geometry_only:
            return True
        if r_gaps == 1:
            return qh == WALL_SPAN * len(q_walls) + 1 and q_walls == _extended_periodic_wall_entries(
                r_walls, qw, qh, ["h"]
            )
        std_q = [["左", WALL_SPAN * j, "左"] for j in range(len(q_walls))]
        return q_walls == std_q and qh in (
            WALL_SPAN * len(q_walls),
            WALL_SPAN * len(q_walls) + 1,
        )
    if "w" in pwa and "h" not in pwa:
        if not r_walls or not q_walls or any(w[0] != "下" or w[2] != "下" for w in q_walls):
            return False
        max_r_end = max(int(w[1]) + WALL_SPAN for w in r_walls)
        r_gaps = max(0, max_r_end - WALL_SPAN * len(r_walls))
        if r_gaps > 1 or len(q_walls) < len(r_walls) or qw - WALL_SPAN * len(q_walls) > 1:
            return False
        if geometry_only:
            return True
        if r_gaps == 1:
            return qw == WALL_SPAN * len(q_walls) + 1 and q_walls == _extended_periodic_wall_entries(
                r_walls, qw, qh, ["w"]
            )
        std_q = [["下", WALL_SPAN * j, "下"] for j in range(len(q_walls))]
        return q_walls == std_q and qw in (
            WALL_SPAN * len(q_walls),
            WALL_SPAN * len(q_walls) + 1,
        )
    return False


def _fixture_matches_query(
    rule_fix: dict,
    q_fix: dict,
    *,
    geometry_only: bool,
    i0_items: set[str] | None = None,
    periodic_wall_axes: list[str] | tuple[str, ...] | None = None,
    qw: int | None = None,
    qh: int | None = None,
) -> bool:
    r_walls = rule_fix.get("walls") or []
    q_walls = q_fix.get("walls") or []
    if geometry_only:
        if r_walls:
            if periodic_wall_axes and qw is not None and qh is not None:
                if not _periodic_walls_match_query(
                    r_walls, q_walls, qw, qh, periodic_wall_axes, geometry_only=True
                ):
                    return False
            elif q_walls != r_walls:
                return False
        r_core = rule_fix.get("core")
        if r_core is not None and q_fix.get("core") != r_core:
            return False
        r_res = rule_fix.get("reserves") or []
        if r_res and q_fix.get("reserves") != r_res:
            return False
        return True

    if periodic_wall_axes and qw is not None and qh is not None:
        if not _periodic_walls_match_query(
            r_walls, q_walls, qw, qh, periodic_wall_axes, geometry_only=False
        ):
            return False
    elif r_walls != q_walls:
        return False

    if (rule_fix.get("reserves") or []) != (q_fix.get("reserves") or []):
        return False

    r_core = rule_fix.get("core")
    q_core = q_fix.get("core")
    if i0_items is None:
        if r_core != q_core:
            return False
        if rule_fix.get("wall_ore_quota", [0, 0]) != q_fix.get("wall_ore_quota", [0, 0]):
            return False
        r_fixed_ores = rule_fix.get("fixed_wall_ores")
        if r_fixed_ores is not None:
            return q_fix.get("fixed_wall_ores") == r_fixed_ores
        return True

    # Color-Projection on I0 for core & wall ores
    if r_core is None:
        if q_core is not None:
            return False
    else:
        if q_core is None:
            return False
        if (
            r_core.get("rel_pos") != q_core.get("rel_pos")
            or r_core.get("取货轴") != q_core.get("取货轴")
        ):
            return False
        r_co = [r for r in (r_core.get("出矿") or []) if str(r[0]) in i0_items]
        q_co = [r for r in (q_core.get("出矿") or []) if str(r[0]) in i0_items]
        r_cs = [r for r in (r_core.get("收货") or []) if str(r[0]) in i0_items]
        q_cs = [r for r in (q_core.get("收货") or []) if str(r[0]) in i0_items]
        if r_co != q_co or r_cs != q_cs:
            return False

    r_wq = rule_fix.get("wall_ore_quota") or [0, 0]
    q_wq = q_fix.get("wall_ore_quota") or [0, 0]
    if "蓝铁矿" in i0_items and int(r_wq[0]) != int(q_wq[0]):
        return False
    if "源矿" in i0_items and int(r_wq[1]) != int(q_wq[1]):
        return False
    r_fixed_ores = rule_fix.get("fixed_wall_ores")
    if r_fixed_ores is not None:
        q_fixed_ores = q_fix.get("fixed_wall_ores")
        if q_fixed_ores is None:
            return False
        r_fwo_i0 = [r for r in r_fixed_ores if str(r[3]) in i0_items]
        q_fwo_i0 = [r for r in q_fixed_ores if str(r[3]) in i0_items]
        if r_fwo_i0 != q_fwo_i0:
            return False
    return True


def _fixture_subsumes_fixture(
    broad_fix: dict,
    narrow_fix: dict,
    *,
    geometry_only: bool,
    i0_items: set[str] | None = None,
    broad_pwa: list[str] | tuple[str, ...] | None = None,
    narrow_pwa: list[str] | tuple[str, ...] | None = None,
    narrow_w: int | None = None,
    narrow_h: int | None = None,
) -> bool:
    b_walls = broad_fix.get("walls") or []
    n_walls = narrow_fix.get("walls") or []
    b_pwa = list(broad_pwa or [])
    n_pwa = list(narrow_pwa or [])
    if geometry_only:
        if b_walls:
            if b_pwa:
                if n_pwa == b_pwa:
                    if len(n_walls) < len(b_walls):
                        return False
                elif not n_pwa and narrow_w is not None and narrow_h is not None:
                    if not _periodic_walls_match_query(
                        b_walls, n_walls, narrow_w, narrow_h, b_pwa, geometry_only=True
                    ):
                        return False
                else:
                    return False
            else:
                if n_pwa or n_walls != b_walls:
                    return False
        b_core = broad_fix.get("core")
        if b_core is not None and narrow_fix.get("core") != b_core:
            return False
        b_res = broad_fix.get("reserves") or []
        if b_res and narrow_fix.get("reserves") != b_res:
            return False
        return True

    if b_pwa:
        if n_pwa == b_pwa:
            if n_walls[: len(b_walls)] != b_walls:
                return False
        elif not n_pwa and narrow_w is not None and narrow_h is not None:
            if not _periodic_walls_match_query(
                b_walls, n_walls, narrow_w, narrow_h, b_pwa, geometry_only=False
            ):
                return False
        else:
            return False
    else:
        if n_pwa or b_walls != n_walls:
            return False

    if (broad_fix.get("reserves") or []) != (narrow_fix.get("reserves") or []):
        return False

    b_core = broad_fix.get("core")
    n_core = narrow_fix.get("core")
    if i0_items is None:
        if b_core != n_core:
            return False
        if broad_fix.get("wall_ore_quota", [0, 0]) != narrow_fix.get("wall_ore_quota", [0, 0]):
            return False
        b_fixed_ores = broad_fix.get("fixed_wall_ores")
        if b_fixed_ores is not None:
            return narrow_fix.get("fixed_wall_ores") == b_fixed_ores
        return True

    if b_core is None:
        if n_core is not None:
            return False
    else:
        if n_core is None:
            return False
        if (
            b_core.get("rel_pos") != n_core.get("rel_pos")
            or b_core.get("取货轴") != n_core.get("取货轴")
        ):
            return False
        b_co = [r for r in (b_core.get("出矿") or []) if str(r[0]) in i0_items]
        n_co = [r for r in (n_core.get("出矿") or []) if str(r[0]) in i0_items]
        b_cs = [r for r in (b_core.get("收货") or []) if str(r[0]) in i0_items]
        n_cs = [r for r in (n_core.get("收货") or []) if str(r[0]) in i0_items]
        if b_co != n_co or b_cs != n_cs:
            return False

    b_wq = broad_fix.get("wall_ore_quota") or [0, 0]
    n_wq = narrow_fix.get("wall_ore_quota") or [0, 0]
    if "蓝铁矿" in i0_items and int(b_wq[0]) != int(n_wq[0]):
        return False
    if "源矿" in i0_items and int(b_wq[1]) != int(n_wq[1]):
        return False
    b_fixed_ores = broad_fix.get("fixed_wall_ores")
    if b_fixed_ores is not None:
        n_fixed_ores = narrow_fix.get("fixed_wall_ores")
        if n_fixed_ores is None:
            return False
        b_fwo_i0 = [r for r in b_fixed_ores if str(r[3]) in i0_items]
        n_fwo_i0 = [r for r in n_fixed_ores if str(r[3]) in i0_items]
        if b_fwo_i0 != n_fwo_i0:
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
    """判断单个已展开变体 variant_rule 是否严格排除子块契约 q（支持擦除引理边界内的颜色投影子集单调性）。"""
    if variant_rule["kind"] == "L2":
        return sections.matches(variant_rule, q)
    if variant_rule["kind"] == "L1_plus":
        if any(
            v is not None and v != sz
            for v, sz in zip((variant_rule["w"], variant_rule["h"]), q["框"][2:])
        ):
            return False
        fix = extract_fixture(q, geometry_only=True)
        if fix.get("core") and variant_rule["core_cells"]:
            fix["core"]["取货轴"] = q["核心"].get("取货轴")
        if variant_rule["fixture"] != fix:
            return False
        grid = packing.from_contract(q)
        actual = packing.demands(q, grid, rigid_shape_counts(q))
        return packing.dominates(packing.vector(variant_rule), actual)
    if len(variant_rule.get("fixture", {}).get("walls") or [()]) > 0 and len(
        (variant_rule["fixture"]["walls"] or [[]])[0]
    ) == 4:
        variant_rule = normalize_cut_rule(variant_rule)

    _, _, qw, qh = (int(v) for v in q["框"])
    rw, rh = variant_rule.get("w"), variant_rule.get("h")
    monotone = is_rule_dim_monotone(variant_rule)
    if monotone:
        if rw is not None and qw > int(rw):
            return False
        if rh is not None and qh > int(rh):
            return False
    else:
        if rw is not None and qw != int(rw):
            return False
        if rh is not None and qh != int(rh):
            return False

    pwa = variant_rule.get("periodic_wall_axes")
    if variant_rule["kind"] == "L1":
        q_fix = extract_fixture(q, geometry_only=True)
        if not _fixture_matches_query(
            variant_rule["fixture"],
            q_fix,
            geometry_only=True,
            periodic_wall_axes=pwa,
            qw=qw,
            qh=qh,
        ):
            return False
        q_shapes = rigid_shape_counts(q)
        return all(a >= b for a, b in zip(q_shapes, variant_rule["shapes"]))

    if not assumptions_imply_query(variant_rule, q):
        return False
    i0_items = rule_involved_items(variant_rule)
    eff_i0 = i0_items if i0_items else None
    q_fix = extract_fixture(q, geometry_only=False)
    if not _fixture_matches_query(
        variant_rule["fixture"],
        q_fix,
        geometry_only=False,
        i0_items=eff_i0,
        periodic_wall_axes=pwa,
        qw=qw,
        qh=qh,
    ):
        return False

    r_specs = variant_rule.get("specs") or {}
    s_items = spec_items_map()
    if eff_i0 is None:
        q_specs = {k: int(v) for k, v in (q.get("规格") or {}).items() if int(v) > 0}
        if q_specs != r_specs:
            return False
        if normalize_boxes(q) != (variant_rule.get("boxes") or []):
            return False
        if extract_face(q) != (variant_rule.get("face") or []):
            return False
        if variant_rule.get("pinned_segments") is None:
            return True
        q_win = extract_local_pin_Windows(q)
        return _windows_subsumed(variant_rule.get("pinned_segments"), q_win, q)

    q_specs_i0 = {
        k: int(v)
        for k, v in (q.get("规格") or {}).items()
        if int(v) > 0 and k in s_items and bool(s_items[k] & eff_i0)
    }
    if q_specs_i0 != r_specs:
        return False
    q_boxes_i0 = [
        b
        for b in normalize_boxes(q)
        if (str(b[0]) in eff_i0) or any(str(it) in eff_i0 for it, _ in b[1])
    ]
    if q_boxes_i0 != (variant_rule.get("boxes") or []):
        return False
    q_face_i0 = [row for row in extract_face(q) if str(row[2]) in eff_i0]
    if q_face_i0 != (variant_rule.get("face") or []):
        return False
    if variant_rule.get("pinned_segments") is None:
        return True
    q_win = extract_local_pin_Windows(q)
    return _windows_subsumed(
        variant_rule.get("pinned_segments"), q_win, q, i0_items=eff_i0
    )


def _assumptions_and_dims_subsume(broad: dict, narrow: dict) -> bool:
    bw, bh = broad.get("w"), broad.get("h")
    nw, nh = narrow.get("w"), narrow.get("h")
    need_mono = False
    if bw is not None:
        if nw is None:
            return False
        dw = int(nw) - int(bw)
        if dw > 0:
            return False
        if dw < 0:
            need_mono = True
    if bh is not None:
        if nh is None:
            return False
        dh = int(nh) - int(bh)
        if dh > 0:
            return False
        if dh < 0:
            need_mono = True
    if need_mono and not is_rule_dim_monotone(broad):
        return False
    if broad["kind"] == "exact_relaxed":
        if (
            broad.get("power_scope") == "self_contained"
            and narrow.get("power_scope") != "self_contained"
        ):
            return False
        if (
            DIRECT_RANK[broad.get("direct_mode", "both")]
            < DIRECT_RANK[narrow.get("direct_mode", "both")]
        ):
            return False
        for flag in ("allow_boundary_bridge", "allow_product_merge", "half_leaf_three_way"):
            if bool(narrow.get(flag, False)) and not bool(broad.get(flag, False)):
                return False
    return True


def _color_projection_subsumes(broad: dict, narrow: dict) -> bool:
    """快速 O(1) 判定同色投影子集单调包含（不重算超图双射规范型）。"""
    kind = broad.get("kind")
    if kind != narrow.get("kind"):
        return False
    if not _assumptions_and_dims_subsume(broad, narrow):
        return False

    if kind == "L1":
        b_sh = broad["shapes"]
        n_sh = narrow["shapes"]
        if b_sh[0] > n_sh[0] or b_sh[1] > n_sh[1] or b_sh[2] > n_sh[2]:
            return False
        b_pwa = broad.get("periodic_wall_axes")
        n_pwa = narrow.get("periodic_wall_axes")
        nw = int(narrow["w"]) if narrow.get("w") is not None else None
        nh = int(narrow["h"]) if narrow.get("h") is not None else None
        return _fixture_subsumes_fixture(
            broad["fixture"],
            narrow["fixture"],
            geometry_only=True,
            broad_pwa=b_pwa,
            narrow_pwa=n_pwa,
            narrow_w=nw,
            narrow_h=nh,
        )

    if kind == "exact_relaxed":
        b_specs = broad.get("specs") or {}
        n_specs = narrow.get("specs") or {}
        if len(b_specs) > len(n_specs):
            return False
        b_face = broad.get("face") or []
        n_face = narrow.get("face") or []
        if len(b_face) > len(n_face):
            return False
        for sp_k, cnt_v in b_specs.items():
            if n_specs.get(sp_k) != cnt_v:
                return False

        b_pwa = broad.get("periodic_wall_axes")
        n_pwa = narrow.get("periodic_wall_axes")
        nw = int(narrow["w"]) if narrow.get("w") is not None else None
        nh = int(narrow["h"]) if narrow.get("h") is not None else None
        i0_items = rule_involved_items(broad)
        eff_i0 = i0_items if i0_items else None
        if not _fixture_subsumes_fixture(
            broad["fixture"],
            narrow["fixture"],
            geometry_only=False,
            i0_items=eff_i0,
            broad_pwa=b_pwa,
            narrow_pwa=n_pwa,
            narrow_w=nw,
            narrow_h=nh,
        ):
            return False
        s_items = spec_items_map()
        if eff_i0 is None:
            same_proj = (
                n_specs == b_specs
                and (narrow.get("boxes") or []) == (broad.get("boxes") or [])
                and n_face == b_face
            )
        else:
            if len(n_specs) > len(b_specs):
                for sp_k, cnt_v in n_specs.items():
                    if sp_k not in b_specs and int(cnt_v) > 0 and sp_k in s_items and bool(s_items[sp_k] & eff_i0):
                        return False
            n_boxes_i0 = [
                b
                for b in (narrow.get("boxes") or [])
                if (str(b[0]) in eff_i0) or any(str(it) in eff_i0 for it, _ in b[1])
            ]
            if n_boxes_i0 != (broad.get("boxes") or []):
                return False
            n_face_i0 = [row for row in n_face if str(row[2]) in eff_i0]
            same_proj = n_face_i0 == b_face
        return bool(
            same_proj
            and _rule_windows_subsume_rule_windows(
                broad.get("pinned_segments"),
                narrow.get("pinned_segments"),
                i0_items=eff_i0,
            )
        )
    return False


def rule_subsumes(broad: dict, narrow: dict) -> bool:
    """判断同向宽割 broad 是否完全逻辑蕴含 narrow（支持颜色投影子集单调与彩色角色超图严格双射反链消冗余）。"""
    if "L2" in (broad["kind"], narrow["kind"]):
        return broad["kind"] == narrow["kind"] and sections.implies(broad, narrow)
    if "L1_plus" in (broad["kind"], narrow["kind"]):
        return (
            broad["kind"] == narrow["kind"]
            and broad["fixture"] == narrow["fixture"]
            and all(broad[k] in (None, narrow[k]) for k in ("w", "h"))
            and packing.dominates(packing.vector(broad), packing.vector(narrow))
        )
    if _color_projection_subsumes(broad, narrow):
        return True
    if broad.get("kind") == "exact_relaxed" and narrow.get("kind") == "exact_relaxed":
        if not _assumptions_and_dims_subsume(broad, narrow):
            return False
        b_pwa = broad.get("periodic_wall_axes")
        n_pwa = narrow.get("periodic_wall_axes")
        if (
            (b_pwa or []) == (n_pwa or [])
            and bool(broad.get("half_leaf_three_way", False))
            == bool(narrow.get("half_leaf_three_way", False))
            and _hg_fast_fingerprint(broad) == _hg_fast_fingerprint(narrow)
        ):
            b_hg = rule_canonical_hypergraph_key(broad)
            n_hg = rule_canonical_hypergraph_key(narrow)
            if b_hg is not None and b_hg == n_hg:
                return True
    return False


def _is_zero_cost_arith_kill(q_chk: dict, *, drop_pin_slots: bool = False) -> bool:
    """判定契约是否由 0ms 刚体包络表或纯算术/Hall 筛短路秒杀（未触发真实 CP-SAT，不用于标定 t_prove）。"""
    try:
        from .bare_table import (
            check_arith_l1_plus_infeasible,
            is_bare_impossible,
            rigid_counts,
        )
    except Exception:
        return False
    _, _, bw_c, bh_c = (int(v) for v in q_chk["框"])
    if is_bare_impossible(rigid_counts(q_chk), bw_c, bh_c):
        return True
    q_eval = relaxed_contract(q_chk, drop_pin_slots=drop_pin_slots)
    return bool(check_arith_l1_plus_infeasible(q_eval)[0])


def _next_subtest_budget(
    deadline: float,
    t_prove: float | None,
    *,
    base_cells: int = 1,
    target_cells: int = 1,
) -> float | None:
    """根据外层 deadline、实测 CP-SAT 耗时 t_prove 与沙盒网格格数比 target_cells/base_cells 计算子测试预算（0 魔数）。"""
    rem = deadline - monotonic()
    if rem <= 0.0:
        return 0.0
    if t_prove is not None and t_prove > 0.0:
        b_c = max(1, int(base_cells))
        t_c = max(b_c, int(target_cells))
        return min(rem, (t_prove * t_c) / b_c)
    return rem


def _build_sandbox_contract(
    rule: dict,
    *,
    w_test: int | None = None,
    h_test: int | None = None,
) -> dict:
    """构造虚拟外邻边沙盒契约（同时用于三步轴消融与 reconstruct_contract_from_rule）。

    非贴外墙侧（无左墙 pad_left=1，无底墙 pad_bottom=1，上与右恒外扩 pad_top=1, pad_right=1）
    构造虚拟 根框 = [pad_left + w + pad_right, pad_top + h + pad_bottom] 与 框 = [pad_left, pad_top, w, h]，
    彻底消除 face != [] 扩至 70 时撞根框外边界异常！
    """
    nrule = normalize_cut_rule(rule)
    fix = nrule["fixture"]
    walls_list = fix.get("walls") or []
    has_left_wall = any(s == "左" for s, *_ in walls_list)
    has_bottom_wall = any(s == "下" for s, *_ in walls_list)

    w = int(w_test if w_test is not None else (nrule.get("w") or DEFAULT_ROOT_SPAN))
    h = int(h_test if h_test is not None else (nrule.get("h") or DEFAULT_ROOT_SPAN))

    pad_left = 0 if has_left_wall else 1
    pad_bottom = 0 if has_bottom_wall else 1
    pad_top = 1
    pad_right = 1

    has_fixed_wall_ores = (
        nrule["kind"] == "exact_relaxed" and fix.get("fixed_wall_ores") is not None
    )
    if has_fixed_wall_ores:
        # 保留单口固定矿种时不注入自由 "墙口配额"，须保持虚拟根框不超过 70x70
        face_sides = {str(r[0]) for r in (nrule.get("face") or [])}
        if pad_left + w + pad_right > DEFAULT_ROOT_SPAN and "右" not in face_sides:
            pad_right = 0
        if (
            pad_left + w + pad_right > DEFAULT_ROOT_SPAN
            and not has_left_wall
            and "左" not in face_sides
        ):
            pad_left = 0
        if pad_left + w + pad_right > DEFAULT_ROOT_SPAN:
            w = DEFAULT_ROOT_SPAN - pad_left - pad_right

        if pad_top + h + pad_bottom > DEFAULT_ROOT_SPAN and "上" not in face_sides:
            pad_top = 0
        if (
            pad_top + h + pad_bottom > DEFAULT_ROOT_SPAN
            and not has_bottom_wall
            and "下" not in face_sides
        ):
            pad_bottom = 0
        if pad_top + h + pad_bottom > DEFAULT_ROOT_SPAN:
            h = DEFAULT_ROOT_SPAN - pad_top - pad_bottom

    w_root = pad_left + w + pad_right
    h_root = pad_top + h + pad_bottom
    x0 = pad_left
    y0 = pad_top

    if nrule["kind"] == "L1":
        shape_specs = ("炼蓝铁块", "砂叶整圈种植", "研致密蓝铁")
        specs = {
            name: int(n)
            for name, n in zip(shape_specs, nrule["shapes"])
            if int(n) > 0
        }
        boxes: list[dict] = []
    else:
        specs = dict(nrule.get("specs") or {})
        boxes = [
            {"品": item, "带": [[it, rt] for it, rt in lanes]}
            for item, lanes in (nrule.get("boxes") or [])
        ]

    eff_walls_list = _extended_periodic_wall_entries(
        list(walls_list), w, h, nrule.get("periodic_wall_axes")
    )
    walls: list[dict] = []
    quota_dict: dict[str, int] | None = None
    if nrule["kind"] == "L1":
        for we in eff_walls_list:
            w_side, wx, wy, _, _ = _wall_entry_to_local_rect(we, h)
            g_start = (y0 + wy) if w_side == "左" else (x0 + wx)
            walls.append({"边": w_side, "起": int(g_start), "矿": "蓝铁矿"})
    elif has_fixed_wall_ores:
        for s, off, anc, ore in fix["fixed_wall_ores"]:
            w_side, wx, wy, _, _ = _wall_entry_to_local_rect([s, off, anc], h)
            g_start = (y0 + wy) if w_side == "左" else (x0 + wx)
            walls.append({"边": w_side, "起": int(g_start), "矿": ore or "蓝铁矿"})
    else:
        wq = fix.get("wall_ore_quota") or [0, 0]
        n_iron, n_src = int(wq[0]), int(wq[1])
        quota_dict = {"蓝铁矿": n_iron, "源矿": n_src}
        ore_pool = (
            ["蓝铁矿"] * n_iron
            + ["源矿"] * n_src
            + [""] * max(0, len(eff_walls_list) - n_iron - n_src)
        )
        for idx, we in enumerate(eff_walls_list):
            w_side, wx, wy, _, _ = _wall_entry_to_local_rect(we, h)
            g_start = (y0 + wy) if w_side == "左" else (x0 + wx)
            assigned_ore = ore_pool[idx] if idx < len(ore_pool) else ""
            w_doc: dict[str, Any] = {"边": w_side, "起": int(g_start)}
            if assigned_ore:
                w_doc["矿"] = assigned_ore
            walls.append(w_doc)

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

    pins: list[dict] = []
    fid = 0
    if nrule.get("pinned_segments") is not None:
        for side, io, it, rt, lo_rel, hi_rel in nrule["pinned_segments"]:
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
        for side, io, it, rt, n in nrule.get("face") or []:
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

    out_q: dict[str, Any] = {
        "根框": [int(w_root), int(h_root)],
        "框": [int(x0), int(y0), int(w), int(h)],
        "规格": specs,
        "成品箱": boxes,
        "墙口": walls,
        **({"墙口配额": quota_dict} if quota_dict is not None else {}),
        **({"核心": core_obj} if core_obj is not None else {}),
        "空地": reserves,
        "过界带": pins,
        "供电": {
            "mode": nrule.get("power_scope", "relaxed_ignore"),
            "fixed_poles": [],
            "forbidden_poles": [],
        },
        "边界规则": {
            "direct_mode": nrule.get("direct_mode", "both"),
            "allow_boundary_bridge": bool(nrule.get("allow_boundary_bridge", False)),
            "allow_product_merge": bool(nrule.get("allow_product_merge", False)),
            "half_leaf_three_way": bool(nrule.get("half_leaf_three_way", False)),
            "forbid_mouth_cells": [],
        },
    }
    return out_q


def check_has_unbalanced_material_fast(q: dict) -> bool:
    try:
        from .spec import check_material_balance  # type: ignore

        return bool(check_material_balance(q))
    except Exception:
        return False


def _rule_to_unit_pins(rule: dict) -> list[tuple[str, str, str, int, tuple[int, int] | None]]:
    out: list[tuple[str, str, str, int, tuple[int, int] | None]] = []
    pseg = rule.get("pinned_segments")
    if pseg is not None:
        for sd, io, it, rt, lo_r, hi_r in pseg:
            out.append((str(sd), str(io), str(it), int(rt), (int(lo_r), int(hi_r))))
    else:
        for sd, io, it, rt, n in (rule.get("face") or []):
            for _ in range(int(n)):
                out.append((str(sd), str(io), str(it), int(rt), None))
    return out


def _set_rule_unit_pins(
    rule: dict, pins: list[tuple[str, str, str, int, tuple[int, int] | None]]
) -> dict:
    cand = copy.deepcopy({k: v for k, v in rule.items() if k not in ("id", "_hg_key")})
    f_cnt: Counter[tuple[str, str, str, int]] = Counter()
    has_win = rule.get("pinned_segments") is not None
    new_pseg: list[list] = []
    for sd, io, it, rt, win in pins:
        f_cnt[(sd, io, it, rt)] += 1
        if has_win and win is not None:
            new_pseg.append([sd, io, it, rt, int(win[0]), int(win[1])])
    cand["face"] = [[sd, io, it, rt, int(n)] for (sd, io, it, rt), n in sorted(f_cnt.items())]
    cand["pinned_segments"] = sorted(new_pseg) if has_win else None
    return normalize_cut_rule(cand)


def _eligible_periodic_wall_axis(fixture: dict, w: int, h: int) -> str | None:
    """判定单侧贴外墙块是否满足真实周期墙口密度（至多 1 格合法缺口且无定口混合矿），返回可沿墙周期扩轴的轴名 'h' 或 'w'。"""
    if fixture.get("fixed_wall_ores") is not None:
        return None
    walls = fixture.get("walls") or []
    if not walls:
        return None
    has_left = any(we[0] == "左" for we in walls)
    has_bot = any(we[0] == "下" for we in walls)
    if has_left and not has_bot and all(we[2] == "左" for we in walls):
        if int(h) - WALL_SPAN * len(walls) <= 1:
            return "h"
    if has_bot and not has_left and all(we[2] == "下" for we in walls):
        if int(w) - WALL_SPAN * len(walls) <= 1:
            return "w"
    return None


PROOF_VERSION = 3


def reusable_proof(rule: dict, evidence: dict) -> bool:
    """按证明所用的模型继承旧数据，不改写原始记录。"""
    version = evidence.get("proof_version", 1)
    if version not in (1, 2, PROOF_VERSION):
        return False
    kind = rule["kind"]
    if kind == "L2":
        return version >= 2 and evidence.get("mode") == "section_capacity"
    if kind == "L1_plus":
        return version >= 2 and evidence.get("mode") == "packing_fronts"
    if kind == "L1" or version == PROOF_VERSION:
        return True

    # 旧逐格模型预先抵消同速端口，闲置墙槽也注册物理口。消过轴的
    # 记录同样检查端口和机型，不能只看某一张有坐标的原题。
    fix = rule["fixture"]
    walls = fix.get("walls", [])
    if walls:
        quota = fix.get("wall_ore_quota")
        if quota is not None and sum(quota) < len(walls):
            return False
        if any(not w[3] for w in fix.get("fixed_wall_ores") or ()):
            return False
        if version == 1 and (quota is None or (
            rule["shapes"][1] and any(rule.get(k) in (None, 5) for k in ("w", "h"))
        )):
            return False
    # 包含成品或非满速带本身不改变证明。还原真实端口后与新题共用
    # 同一个判据，保留独立的旧墙口、周期扩大和证明版本限制。
    try:
        original = reconstruct_contract_from_rule(rule)
    except (ValueError, KeyError, TypeError):
        return False
    if original.get("墙口配额") is not None and sum(
        original["墙口配额"].values()
    ) < len(original.get("墙口", ())):
        return False
    return not junction_review(original)


class CutLibrary:
    """全层级直通共享的完备永久宽割库（二级桶索引、反链消冗余、JSONL 原子增量落盘与 SQLite 持久化）。"""

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        jsonl_path: Path | str | None = None,
        shared_jsonl_path: Path | str | None = None,
        shard_id: int | None = None,
        sync_interval_s: float = 0.0,
        load_existing: bool = True,
        log_stderr: bool = False,
        skip_arith_redundant: bool = False,
    ):
        self.skip_arith_redundant: bool = bool(skip_arith_redundant)
        self.arith_filtered_count: int = 0
        self.db_path: Path | None = None
        self.jsonl_path: Path | None = Path(jsonl_path) if jsonl_path is not None else None
        self.shared_jsonl_path: Path | None = (
            Path(shared_jsonl_path) if shared_jsonl_path is not None else None
        )
        self.shard_id: int | None = int(shard_id) if shard_id is not None else None
        self.sync_interval_s: float = max(0.0, float(sync_interval_s))
        self.log_stderr: bool = bool(log_stderr)
        self._last_sync_t: float = 0.0
        self._external_cursors: dict[Path, tuple[int, int, int]] = {}
        self._shared_exported_ids: set[str] = set()
        self._known_cut_ids: set[str] = set()
        self.superseded_ids: set[str] = set()
        self.external_stats: dict[str, int] = {
            "imported": 0,
            "duplicates": 0,
            "rejected": 0,
        }
        self.db: sqlite3.Connection | None = None
        self.rules: dict[str, dict] = {}
        self.evidence_map: dict[str, dict] = {}
        # 二级桶索引: (kind, has_core) -> sum(shapes) -> {obj_id: (cid, variant_with_id)}
        self._buckets: dict[tuple[str, bool], dict[int, dict[int, tuple[str, dict]]]] = (
            defaultdict(lambda: defaultdict(dict))
        )
        # L1 固定物精确子桶: (w_key, c_key, r_key) -> (w, h) -> {obj_id: (cid, var)}
        self._l1_fix_buckets: dict[
            tuple[Any, Any, Any], dict[tuple[int | None, int | None], dict[int, tuple[str, dict]]]
        ] = defaultdict(lambda: defaultdict(dict))
        self._l1_keys_by_w: dict[Any, set[tuple[Any, Any, Any]]] = defaultdict(set)
        self._l1_keys_by_c: dict[Any, set[tuple[Any, Any, Any]]] = defaultdict(set)
        self._l1_keys_by_r: dict[Any, set[tuple[Any, Any, Any]]] = defaultdict(set)
        # exact_relaxed 同规格精确反链桶与严格真子集颜色投影桶
        self._fkeys_by_obj_id: dict[int, frozenset] = {}
        self._same_specs_buckets: dict[
            tuple, dict[Any, dict[tuple[int | None, int | None], dict[int, tuple[str, dict]]]]
        ] = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
        self._cp_spec_buckets: dict[
            tuple, dict[int, dict[tuple[int | None, int | None], dict[int, tuple[str, dict]]]]
        ] = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
        # exact_relaxed 零规格割索引: (has_core, nw_k) -> anc_fk -> (w, h) -> {obj_id: (cid, var)}
        self._cp_nospec_buckets: dict[
            tuple[bool, int], dict[Any, dict[tuple[int | None, int | None], dict[int, tuple[str, dict]]]]
        ] = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
        # exact_relaxed (规格, 边流) 出席反向表（含墙数分桶 + 宽高二级键）
        self._by_spec_face_presence: dict[
            tuple, dict[int, dict[tuple[int | None, int | None], dict[int, tuple[str, dict]]]]
        ] = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
        self._by_spec_noface_presence: dict[
            tuple, dict[int, dict[tuple[int | None, int | None], dict[int, tuple[str, dict]]]]
        ] = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
        self._er_nws_seen: set[int] = set()
        # exact_relaxed 彩色角色超图严格双射规范型索引（按快速指纹延迟物化）
        self._hg_fp_raw: dict[tuple, dict[int, tuple[str, dict]]] = defaultdict(dict)
        self._hg_fp_by_obj_id: dict[int, tuple] = {}
        self._hg_buckets: dict[tuple[bool, tuple], dict[int, tuple[str, dict]]] = defaultdict(dict)
        self._hg_key_by_obj_id: dict[int, tuple] = {}
        self._mono_by_obj_id: dict[int, bool] = {}
        self._variants_by_cid: dict[str, dict[int, dict]] = defaultdict(dict)
        self._projected = defaultdict(dict)
        self._preinstall_cache: tuple[list[tuple[str, dict]], list[tuple[str, dict]]] | None = None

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
                    try:
                        self.restore_record(rec)
                    except ValueError:
                        continue
            elif not load_existing and self.jsonl_path.exists():
                atomic_write_bytes(self.jsonl_path, b"")
            if self.jsonl_path.is_file():
                try:
                    st_jl = self.jsonl_path.stat()
                    self._external_cursors[self.jsonl_path.resolve()] = (
                        int(st_jl.st_dev),
                        int(st_jl.st_ino),
                        int(st_jl.st_size),
                    )
                except OSError:
                    pass

        if self.db_path is not None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(str(self.db_path))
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
                for row in self.db.execute(
                    "SELECT id, rule, evidence, source FROM cuts ORDER BY rowid"
                ):
                    self.restore_record(sqlite_cut_record(row))

        if self.shared_jsonl_path is not None:
            self.shared_jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            self.import_external_cuts(self.shared_jsonl_path, force=True)

    @classmethod
    def from_run_dir(
        cls,
        run_dir: Path | str,
        *,
        resume: bool = True,
        shared_hub_dir: Path | str | None = None,
        shard_id: int | None = None,
        log_stderr: bool = False,
        skip_arith_redundant: bool = False,
    ) -> "CutLibrary":
        """从检查点运行目录构建或恢复完备永久宽割库（读写 run_dir/cuts.jsonl，可选绑定 shared_hub_dir/shared_cuts.jsonl）。"""
        rdir = Path(run_dir)
        rdir.mkdir(parents=True, exist_ok=True)
        shared_jl = (Path(shared_hub_dir) / "shared_cuts.jsonl") if shared_hub_dir is not None else None
        return cls(
            jsonl_path=rdir / "cuts.jsonl",
            shared_jsonl_path=shared_jl,
            shard_id=shard_id,
            load_existing=resume,
            log_stderr=log_stderr,
            skip_arith_redundant=skip_arith_redundant,
        )

    def attach_shared_hub(
        self,
        shared_hub_dir: Path | str,
        *,
        shard_id: int | None = None,
        export_existing: bool = True,
    ) -> dict[str, int]:
        """动态绑定跨进程/跨机热共享目录（自动增量导入外部永久割并可选导出本机已有割）。"""
        hdir = Path(shared_hub_dir)
        hdir.mkdir(parents=True, exist_ok=True)
        self.shared_jsonl_path = hdir / "shared_cuts.jsonl"
        if shard_id is not None:
            self.shard_id = int(shard_id)
        stats = self.import_external_cuts(self.shared_jsonl_path, force=True)
        if export_existing and self.rules:
            same_file = (
                self.jsonl_path is not None
                and self.jsonl_path.resolve() == self.shared_jsonl_path.resolve()
            )
            if not same_file:
                for cid, clean_rule in list(self.rules.items()):
                    if cid in self._shared_exported_ids:
                        continue
                    ev = self.evidence_map.get(
                        cid, {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "exported"}
                    )
                    src_meta: dict = {"engine": "CP-SAT"}
                    if self.shard_id is not None:
                        src_meta["shard_id"] = self.shard_id
                    append_jsonl_durable(
                        self.shared_jsonl_path,
                        {
                            "id": cid,
                            "kind": clean_rule["kind"],
                            "rule": clean_rule,
                            "evidence": ev,
                            "source": src_meta,
                        },
                    )
                    self._shared_exported_ids.add(cid)
        return stats

    def import_external_cuts(
        self,
        external_path: Path | str | None = None,
        *,
        persist_to_local: bool = True,
        force: bool = False,
    ) -> dict[str, int]:
        """按字节偏移游标无锁增量热加载外部永久割（兼容旧 4 元组签名自动归一化升级，0 拒收、0 假割）。"""
        target = Path(external_path) if external_path is not None else self.shared_jsonl_path
        if target is None:
            return {"imported": 0, "duplicates": 0, "rejected": 0}
        now = monotonic()
        if (
            not force
            and target == self.shared_jsonl_path
            and (now - self._last_sync_t) < self.sync_interval_s
        ):
            return {"imported": 0, "duplicates": 0, "rejected": 0}
        if target == self.shared_jsonl_path:
            self._last_sync_t = now

        key_path = target.resolve()
        rows, new_cursor = read_jsonl_incremental(key_path, self._external_cursors.get(key_path))
        self._external_cursors[key_path] = new_cursor

        same_as_local = (
            self.jsonl_path is not None and self.jsonl_path.resolve() == key_path
        )

        return self._import_rows_inner(rows, target=target, key_path=key_path, persist_to_local=persist_to_local, same_as_local=same_as_local)

    def _accept_proof(self, cid: str, rule: dict, evidence: dict) -> bool:
        if not reusable_proof(rule, evidence):
            if cid not in self.rules:
                self.superseded_ids.add(cid)
            return False
        self.superseded_ids.discard(cid)
        return True

    def _prepare_import(self, record: dict) -> tuple[str, dict, dict, dict] | None:
        cid, rule, evidence, source = validate_external_cut_record(record)
        if not self._accept_proof(cid, rule, evidence):
            return None
        self._known_cut_ids.update((record["id"], cid))
        return cid, rule, evidence, source

    def restore_record(self, record: dict) -> None:
        """只加载历史证明，不写文件、不提升证明版本。"""
        parsed = self._prepare_import(record)
        if parsed is not None:
            cid, rule, evidence, _ = parsed
            if cid not in self.rules:
                self._index_rule(cid, rule, evidence, allow_arith_skip=True)

    def _save_sqlite_record(self, record: dict) -> None:
        if self.db is None:
            return
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO cuts(id, kind, rule, evidence, source) VALUES(?,?,?,?,?)",
                (
                    record["id"],
                    record["kind"],
                    *(
                        json.dumps(record[key], ensure_ascii=False, sort_keys=True)
                        for key in ("rule", "evidence", "source")
                    ),
                ),
            )

    def _import_rows_inner(
        self,
        rows: list[dict],
        *,
        target: Path,
        key_path: Path,
        persist_to_local: bool,
        same_as_local: bool,
    ) -> dict[str, int]:
        imported = 0
        duplicates = 0
        rejected = 0
        received = []
        recovered = []
        local_rows = []
        run_id = obs.run_id()
        for rec in rows:
            raw_id = rec.get("id")
            if isinstance(raw_id, str) and raw_id in self._known_cut_ids:
                if target == self.shared_jsonl_path:
                    self._shared_exported_ids.add(raw_id)
                duplicates += 1
                self.external_stats["duplicates"] += 1
                continue

            try:
                parsed = self._prepare_import(rec)
            except ValueError:
                rejected += 1
                self.external_stats["rejected"] += 1
                continue

            if parsed is None:
                continue
            cid, clean_rule, ev, src_dict = parsed

            if target == self.shared_jsonl_path:
                self._shared_exported_ids.add(cid)
                if isinstance(raw_id, str):
                    self._shared_exported_ids.add(raw_id)

            if cid in self.rules:
                duplicates += 1
                self.external_stats["duplicates"] += 1
                continue

            rec_payload = {
                "id": cid,
                "kind": clean_rule["kind"],
                "rule": clean_rule,
                "evidence": ev,
                "source": src_dict,
            }
            if persist_to_local:
                if self.jsonl_path is not None and not same_as_local:
                    local_rows.append(rec_payload)
                if (
                    self.shared_jsonl_path is not None
                    and cid not in self._shared_exported_ids
                    and self.shared_jsonl_path.resolve() != key_path
                ):
                    same_local_shared = (
                        self.jsonl_path is not None
                        and self.jsonl_path.resolve() == self.shared_jsonl_path.resolve()
                    )
                    if not same_local_shared:
                        append_jsonl_durable(self.shared_jsonl_path, rec_payload)
                    self._shared_exported_ids.add(cid)
                self._save_sqlite_record(rec_payload)
            if self.skip_arith_redundant and is_rule_covered_by_static_arith(clean_rule):
                self.arith_filtered_count += 1
                duplicates += 1
                self.external_stats["duplicates"] += 1
                continue
            if run_id:
                # 发证者可能在写完记录、上报事件之前被同批兄弟取消。
                if src_dict.get("run_id") == run_id:
                    recovered.append(cid)
                else:
                    received.append(cid)
            if (
                len(rows) >= 256
                and self.shared_jsonl_path is not None
                and target.resolve() == self.shared_jsonl_path.resolve()
                and _is_rule_covered_by_arith_fast(clean_rule)
            ):
                self.rules[cid] = clean_rule
                self.evidence_map[cid] = ev
                self.arith_filtered_count += 1
                imported += 1
                self.external_stats["imported"] += 1
                continue
            self._index_rule(cid, clean_rule, ev)
            imported += 1
            self.external_stats["imported"] += 1

        if local_rows:
            append_indexed_rows(self.jsonl_path, local_rows, self._external_cursors)
        obs.imported(received, recovered=recovered)
        return {"imported": imported, "duplicates": duplicates, "rejected": rejected}

    def detach_db_after_fork(self) -> None:
        """在 fork 子进程中剥离父进程 SQLite 连接句柄，改走无锁 JSONL 追加并由父进程 sync_from_disk 汇总。"""
        self.db = None

    def sync_from_disk(self, extra_jsonl: Path | str | None = None) -> int:
        """增量重读本地 cuts.jsonl、跨机 shared_cuts.jsonl 及多进程批次临时割文件，返回新增永久割条数。"""
        added = 0
        if self.jsonl_path is not None:
            r_loc = self.import_external_cuts(
                self.jsonl_path, persist_to_local=True, force=True
            )
            added += int(r_loc["imported"])
        if self.shared_jsonl_path is not None:
            r_shr = self.import_external_cuts(
                self.shared_jsonl_path, persist_to_local=True, force=True
            )
            added += int(r_shr["imported"])
        if extra_jsonl is not None:
            r_ext = self.import_external_cuts(
                extra_jsonl, persist_to_local=True, force=True
            )
            added += int(r_ext["imported"])
        return added

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None

    def __len__(self) -> int:
        return len(self.rules)

    def export_antichain_records(self, *, drop_arith_covered: bool = True) -> list[dict]:
        """导出活跃规则。默认省略可以由静态筛代替的规则。"""
        active_cids: set[str] = {cid_v for cid_v, _ in self.active_variants()}
        out_recs: list[dict] = []
        for cid, clean_rule in self.rules.items():
            if cid not in active_cids:
                continue
            if drop_arith_covered and is_rule_covered_by_static_arith(clean_rule):
                continue
            ev = self.evidence_map.get(
                cid, {"engine": "CP-SAT", "status": "INFEASIBLE", "mode": "compacted"}
            )
            out_recs.append(
                {
                    "id": cid,
                    "kind": clean_rule["kind"],
                    "rule": clean_rule,
                    "evidence": ev,
                    "source": {"engine": "CP-SAT"},
                }
            )
        return out_recs

    def active_variants(self) -> list[tuple[str, dict]]:
        out: list[tuple[str, dict]] = []
        for (_, _), by_tot in self._buckets.items():
            for _, bucket_map in by_tot.items():
                out.extend(bucket_map.values())
        return out

    def preinstall_candidates(
        self, *, root_decide: bool, warm_ids: set[str]
    ) -> list[tuple[str, dict]]:
        """缓存可预装的几何规则、子层周期墙口规则和近期命中的活跃规则。"""
        if self._preinstall_cache is None:
            root_list: list[tuple[str, dict]] = []
            sub_list: list[tuple[str, dict]] = []
            # 1) 纯无墙/无核/无空地 L1 割
            wh_none = self._l1_fix_buckets.get((None, None, None), {})
            for sub_m in wh_none.values():
                for cid_v, var in sub_m.values():
                    sh_sum = sum(int(x) for x in (var.get("shapes") or (0, 0, 0)))
                    if (
                        (var.get("w") is None)
                        or (var.get("h") is None)
                        or sh_sum <= 10
                    ) and not is_rule_covered_by_static_arith(var):
                        sub_list.append((cid_v, var))
            # 2) 周期外墙单轴割（子层静态预装，根层走 0ms 惰性回调免 47 间隙膨胀）
            for (wk, ck, rk), wh_m in self._l1_fix_buckets.items():
                if isinstance(wk, tuple) and len(wk) == 2 and wk[0] == "p" and ck is None and rk is None:
                    for sub_m in wh_m.values():
                        for cid_v, var in sub_m.values():
                            if not is_rule_covered_by_static_arith(var):
                                sub_list.append((cid_v, var))
            for (_, by_tot) in (
                (k_b, bt) for k_b, bt in self._buckets.items() if k_b[0] == "exact_relaxed" and not k_b[1]
            ):
                for b_map in by_tot.values():
                    for cid_v, var in b_map.values():
                        if var.get("periodic_wall_axes") and not is_rule_covered_by_static_arith(var):
                            sub_list.append((cid_v, var))
            for bucket in self._projected.values():
                for cid, rule in bucket.values():
                    root_list.append((cid, rule))
                    sub_list.append((cid, rule))
            self._preinstall_cache = (root_list, sub_list)

        base_cands = list(self._preinstall_cache[0] if root_decide else self._preinstall_cache[1])
        if warm_ids:
            for wid in warm_ids:
                vmap = self._variants_by_cid.get(wid)
                if vmap:
                    for var in vmap.values():
                        base_cands.append((wid, var))
        return base_cands

    @property
    def _active_variants(self) -> list[tuple[str, dict]]:
        return self.active_variants()

    def _validate_evidence(self, rule: dict, evidence: dict) -> None:
        if evidence.get("engine") != "CP-SAT":
            raise ValueError(f"严禁非 CP-SAT 引擎结论入永久割库: {evidence.get('engine')}")
        if evidence.get("status") != "INFEASIBLE":
            raise ValueError(f"严禁非 INFEASIBLE 结论入永久割库: {evidence.get('status')}")
        if not rule.get("static_only", True):
            raise ValueError("永久几何割库仅接纳 static_only=True 的纯静态无解证明")
        if rule.get("kind") not in ("L1", "L1_plus", "L2", "exact_relaxed"):
            raise ValueError(f"未知的永久割类型: {rule.get('kind')}")

    @staticmethod
    def _exact_subbucket_key(var: dict, has_core: bool, total_rigids: int) -> tuple:
        specs_sig = tuple(sorted((var.get("specs") or {}).items()))
        n_boxes = len(var.get("boxes") or [])
        n_face = len(var.get("face") or [])
        return (has_core, total_rigids, specs_sig, n_boxes, n_face)

    @staticmethod
    def _rule_total_rigids(rule: dict) -> int:
        raw_shapes = rule.get("shapes")
        if isinstance(raw_shapes, (list, tuple)):
            return int(sum(int(x) for x in raw_shapes))
        n_specs = sum(int(v) for v in (rule.get("specs") or {}).values())
        n_boxes = len(rule.get("boxes") or [])
        return int(n_specs + n_boxes)

    @staticmethod
    def _l1_fixture_bucket_key(var: dict) -> tuple[Any, Any, Any]:
        fix = var["fixture"]
        walls = fix.get("walls") or []
        pwa = var.get("periodic_wall_axes")
        if not walls:
            w_key: Any = None
        elif pwa:
            w_key = ("p", tuple(pwa))
        else:
            w_key = tuple((str(w[0]), int(w[1]), str(w[2])) for w in walls)
        core = fix.get("core")
        c_key: Any = (
            (int(core["rel_pos"][0]), int(core["rel_pos"][1]))
            if (core is not None and core.get("rel_pos") is not None)
            else None
        )
        res = fix.get("reserves") or []
        r_key: Any = (
            tuple((int(r[0]), int(r[1]), int(r[2]), int(r[3])) for r in res)
            if res
            else None
        )
        return (w_key, c_key, r_key)

    @staticmethod
    def _wh_can_subsume(
        bw: int | None,
        bh: int | None,
        b_may_mono: bool,
        nw: int | None,
        nh: int | None,
    ) -> bool:
        if bw is not None:
            if nw is None or nw > bw:
                return False
            if nw < bw and not b_may_mono:
                return False
        if bh is not None:
            if nh is None or nh > bh:
                return False
            if nh < bh and not b_may_mono:
                return False
        return True

    def _evict_exact_variants_by_obj_ids(
        self, has_core: bool, evicted_map: dict[int, dict]
    ) -> None:
        if not evicted_map:
            return
        top_group = self._buckets[("exact_relaxed", has_core)]
        self._preinstall_cache = None
        for obj_id, ex in evicted_map.items():
            self._mono_by_obj_id.pop(obj_id, None)
            ex_fks = self._fkeys_by_obj_id.pop(obj_id, None)
            ecid = ex.get("id")
            if ecid in self._variants_by_cid:
                self._variants_by_cid[ecid].pop(obj_id, None)
            ex_tot = self._rule_total_rigids(ex)
            if ex_tot in top_group:
                top_group[ex_tot].pop(obj_id, None)

            ex_wh = (
                int(ex["w"]) if ex.get("w") is not None else None,
                int(ex["h"]) if ex.get("h") is not None else None,
            )
            ex_nw = -1 if ex.get("periodic_wall_axes") else len(ex["fixture"].get("walls") or [])
            ex_nres = len(ex["fixture"].get("reserves") or [])
            v_sp = ex.get("specs") or {}
            n_vsp = len(v_sp)
            v_face = [tuple(r) for r in (ex.get("face") or [])]
            anc_f = min(v_face) if v_face else None
            if ex_fks is None:
                ex_fks = frozenset((r[0], r[1], r[2], int(r[3])) for r in v_face)
            anc_fk_ex = min(ex_fks) if ex_fks else None
            if v_sp:
                sp_sig_ex = tuple(sorted((str(k), int(v)) for k, v in v_sp.items()))
                ssk = (has_core, ex_nw, ex_nres, sp_sig_ex)
                fk_m = self._same_specs_buckets.get(ssk)
                if fk_m and anc_fk_ex in fk_m and ex_wh in fk_m[anc_fk_ex]:
                    fk_m[anc_fk_ex][ex_wh].pop(obj_id, None)
                    if not fk_m[anc_fk_ex][ex_wh]:
                        fk_m[anc_fk_ex].pop(ex_wh, None)
                anc = min(v_sp.keys())
                ak = (has_core, ex_nw, ex_nres, anc, int(v_sp[anc]), anc_f)
                if ak in self._cp_spec_buckets and n_vsp in self._cp_spec_buckets[ak] and ex_wh in self._cp_spec_buckets[ak][n_vsp]:
                    self._cp_spec_buckets[ak][n_vsp][ex_wh].pop(obj_id, None)
                    if not self._cp_spec_buckets[ak][n_vsp][ex_wh]:
                        self._cp_spec_buckets[ak][n_vsp].pop(ex_wh, None)

            else:
                nsk = (has_core, ex_nw)
                fk_ns = self._cp_nospec_buckets.get(nsk)
                if fk_ns and anc_fk_ex in fk_ns and ex_wh in fk_ns[anc_fk_ex]:
                    fk_ns[anc_fk_ex][ex_wh].pop(obj_id, None)
                    if not fk_ns[anc_fk_ex][ex_wh]:
                        fk_ns[anc_fk_ex].pop(ex_wh, None)
            fp_ex = self._hg_fp_by_obj_id.pop(obj_id, None)
            if fp_ex is not None and fp_ex in self._hg_fp_raw:
                self._hg_fp_raw[fp_ex].pop(obj_id, None)
                if not self._hg_fp_raw[fp_ex]:
                    self._hg_fp_raw.pop(fp_ex, None)
            hg_k = self._hg_key_by_obj_id.pop(obj_id, None)
            if hg_k is not None and (has_core, hg_k) in self._hg_buckets:
                self._hg_buckets[(has_core, hg_k)].pop(obj_id, None)

    def _index_rule(self, cid: str, rule: dict, evidence: dict, *, allow_arith_skip: bool = False) -> None:
        if allow_arith_skip and self.skip_arith_redundant and is_rule_covered_by_static_arith(rule):
            self.arith_filtered_count += 1
            return
        self.rules[cid] = rule
        self.evidence_map[cid] = evidence
        kind = str(rule["kind"])
        has_core = rule["fixture"].get("core") is not None
        total_rigids = self._rule_total_rigids(rule)
        top_group = self._buckets[(kind, has_core)]

        if kind in ("L1_plus", "L2"):
            self._preinstall_cache = None
            for var in symmetric_variants(rule, _already_normalized=True):
                var["id"] = cid
                group = self._projected[(var["w"], var["h"])]
                if any(rule_subsumes(other, var) for _, other in group.values()):
                    continue
                for oid, (previous, other) in list(group.items()):
                    if rule_subsumes(var, other):
                        del group[oid]
                        top_group[self._rule_total_rigids(other)].pop(oid, None)
                        self._variants_by_cid[previous].pop(oid, None)
                key = id(var)
                group[key] = (cid, var)
                top_group[total_rigids][key] = (cid, var)
                self._variants_by_cid[cid][key] = var
            return

        inv_fp_cache: tuple | None = None
        if kind == "exact_relaxed":
            fix0 = rule.get("fixture") or {}
            cat0 = _spec_catalog()
            pc0: Counter[tuple] = Counter()
            for sp0, rn0 in (rule.get("specs") or {}).items():
                n0 = int(rn0)
                if n0 <= 0 or sp0 not in cat0:
                    continue
                inf0 = cat0[sp0]
                pk0 = PHYS_KIND_MAP[str(inf0["kind"])]
                im0 = tuple(sorted(Counter(inf0["ins"]).values()))
                om0 = tuple(sorted(Counter(inf0["outs"]).values()))
                fl0 = ("半圈种植" in sp0) or (sp0 == "砂叶半载粉碎" and bool(rule.get("half_leaf_three_way", False)))
                pc0[(pk0, im0, om0, fl0)] += n0
            psig0 = tuple(sorted(pc0.items()))
            bm0 = tuple(
                sorted(tuple(sorted(Counter((str(it), int(rt)) for it, rt in lns).values())) for _, lns in (rule.get("boxes") or []))
            )
            wq0 = fix0.get("wall_ore_quota") or [0, 0]
            wqm0 = tuple(sorted(int(x) for x in wq0 if int(x) > 0)) if isinstance(wq0, (list, tuple)) else ()
            inv_fp_cache = (psig0, bm0, wqm0)

        r_specs0 = (rule.get("specs") or {}) if kind == "exact_relaxed" else {}
        n_vsp = len(r_specs0)
        sp_sig_v = tuple(sorted((str(k), int(v)) for k, v in r_specs0.items())) if n_vsp else ()
        anc_sp0 = min(r_specs0.keys()) if n_vsp else ""
        anc_sp_cnt0 = int(r_specs0[anc_sp0]) if n_vsp else 0
        v_nw = -1 if rule.get("periodic_wall_axes") else len(rule["fixture"].get("walls") or [])
        v_nres = len(rule["fixture"].get("reserves") or [])
        probe_nws = (-1,) if v_nw == -1 else (v_nw, -1)
        fks_map = self._fkeys_by_obj_id

        for var_with_id in symmetric_variants(rule, _already_normalized=True):
            var_mono = is_rule_dim_monotone(var_with_id)
            var_with_id["id"] = cid
            v_obj_id = id(var_with_id)
            v_w = int(var_with_id["w"]) if var_with_id.get("w") is not None else None
            v_h = int(var_with_id["h"]) if var_with_id.get("h") is not None else None
            v_wh = (v_w, v_h)

            if kind == "exact_relaxed":
                v_specs = r_specs0
                v_face_tuples = [tuple(r) for r in (var_with_id.get("face") or [])]
                v_fkeys = frozenset((r[0], r[1], r[2], int(r[3])) for r in v_face_tuples)
                anc_fk = min(v_fkeys) if v_fkeys else None
                probe_fks: list[tuple | None] = [None, *v_fkeys]

                # 1a) O(1) 零规格与同规格反链快查（按 (has_core, nw_k) -> anc_fk -> (w, h) 三级索引 + frozenset.issubset 快筛）
                dominated = False
                b_may_mono = (not has_core) and (v_nres == 0)
                for nw_k in probe_nws:
                    fk_ns_m = self._cp_nospec_buckets.get((has_core, nw_k))
                    if not fk_ns_m:
                        continue
                    for p_fk in probe_fks:
                        wh_ns = fk_ns_m.get(p_fk)
                        if not wh_ns:
                            continue
                        if not b_may_mono:
                            sub_ns = wh_ns.get(v_wh)
                            if sub_ns:
                                for ex_oid, (_, existing) in sub_ns.items():
                                    if fks_map[ex_oid].issubset(v_fkeys) and _color_projection_subsumes(existing, var_with_id):
                                        dominated = True
                                        break
                        else:
                            for (bw, bh), sub_ns in wh_ns.items():
                                if (bw, bh) != v_wh and not self._wh_can_subsume(bw, bh, True, v_w, v_h):
                                    continue
                                for ex_oid, (_, existing) in sub_ns.items():
                                    if (bw, bh) != v_wh and not self._mono_by_obj_id.get(ex_oid, False):
                                        continue
                                    if fks_map[ex_oid].issubset(v_fkeys) and _color_projection_subsumes(existing, var_with_id):
                                        dominated = True
                                        break
                                if dominated:
                                    break
                        if dominated:
                            break
                    if dominated:
                        break
                if not dominated and v_specs:
                    for nw_k in probe_nws:
                        fk_ss_m = self._same_specs_buckets.get((has_core, nw_k, v_nres, sp_sig_v))
                        if not fk_ss_m:
                            continue
                        for p_fk in probe_fks:
                            wh_same = fk_ss_m.get(p_fk)
                            if not wh_same:
                                continue
                            if not b_may_mono:
                                sub_s = wh_same.get(v_wh)
                                if sub_s:
                                    for ex_oid, (_, existing) in sub_s.items():
                                        if fks_map[ex_oid].issubset(v_fkeys) and _color_projection_subsumes(existing, var_with_id):
                                            dominated = True
                                            break
                            else:
                                for (bw, bh), sub_s in wh_same.items():
                                    if (bw, bh) != v_wh and not self._wh_can_subsume(bw, bh, True, v_w, v_h):
                                        continue
                                    for ex_oid, (_, existing) in sub_s.items():
                                        if (bw, bh) != v_wh and not self._mono_by_obj_id.get(ex_oid, False):
                                            continue
                                        if fks_map[ex_oid].issubset(v_fkeys) and _color_projection_subsumes(existing, var_with_id):
                                            dominated = True
                                            break
                                    if dominated:
                                        break
                            if dominated:
                                break
                        if dominated:
                            break
                if dominated:
                    continue

                fp_var = _hg_fast_fingerprint(var_with_id, inv_cache=inv_fp_cache)

                # 2) Evict narrower same-spec active variants dominated by var_with_id in O(1)
                evicted_map: dict[int, dict] = {}
                anc_f = min(v_face_tuples) if v_face_tuples else None
                if v_specs:
                    ev_nws = sorted(self._er_nws_seen | {-1}) if v_nw == -1 else (v_nw,)
                    for nw_t in ev_nws:
                        fk_ss_ev = self._same_specs_buckets.get((has_core, nw_t, v_nres, sp_sig_v))
                        if not fk_ss_ev:
                            continue
                        for fk_t, wh_same_ev in fk_ss_ev.items():
                            if anc_fk is not None and (fk_t is None or fk_t > anc_fk):
                                continue
                            if not var_mono:
                                sub_s = wh_same_ev.get(v_wh)
                                if sub_s:
                                    for ex_oid, (_, ex) in sub_s.items():
                                        if ex_oid not in evicted_map and v_fkeys.issubset(fks_map[ex_oid]) and _color_projection_subsumes(var_with_id, ex):
                                            evicted_map[ex_oid] = ex
                            else:
                                for (ew, eh), sub_s in wh_same_ev.items():
                                    if not self._wh_can_subsume(v_w, v_h, True, ew, eh):
                                        continue
                                    for ex_oid, (_, ex) in sub_s.items():
                                        if ex_oid not in evicted_map and v_fkeys.issubset(fks_map[ex_oid]) and _color_projection_subsumes(var_with_id, ex):
                                            evicted_map[ex_oid] = ex
                else:
                    ev_nws_ns = sorted(self._er_nws_seen | {-1}) if v_nw == -1 else (v_nw,)
                    for nw_t in ev_nws_ns:
                        fk_ns_ev = self._cp_nospec_buckets.get((has_core, nw_t))
                        if not fk_ns_ev:
                            continue
                        for fk_t, wh_ns_ev in fk_ns_ev.items():
                            if anc_fk is not None and (fk_t is None or fk_t > anc_fk):
                                continue
                            if not var_mono:
                                sub_ns = wh_ns_ev.get(v_wh)
                                if sub_ns:
                                    for ex_oid, (_, ex) in sub_ns.items():
                                        if ex_oid not in evicted_map and v_fkeys.issubset(fks_map[ex_oid]) and _color_projection_subsumes(var_with_id, ex):
                                            evicted_map[ex_oid] = ex
                            else:
                                for (ew, eh), sub_ns in wh_ns_ev.items():
                                    if not self._wh_can_subsume(v_w, v_h, True, ew, eh):
                                        continue
                                    for ex_oid, (_, ex) in sub_ns.items():
                                        if ex_oid not in evicted_map and v_fkeys.issubset(fks_map[ex_oid]) and _color_projection_subsumes(var_with_id, ex):
                                            evicted_map[ex_oid] = ex

                if evicted_map:
                    self._evict_exact_variants_by_obj_ids(has_core, evicted_map)

                # 3) Insert var_with_id into all active O(1) dict indices
                self._mono_by_obj_id[v_obj_id] = var_mono
                fks_map[v_obj_id] = v_fkeys
                if v_nw >= 0:
                    self._er_nws_seen.add(v_nw)
                top_group[total_rigids][v_obj_id] = (cid, var_with_id)
                self._variants_by_cid[cid][v_obj_id] = var_with_id
                self._preinstall_cache = None
                if v_specs:
                    self._same_specs_buckets[(has_core, v_nw, v_nres, sp_sig_v)][anc_fk][v_wh][v_obj_id] = (
                        cid,
                        var_with_id,
                    )
                    self._cp_spec_buckets[
                        (has_core, v_nw, v_nres, anc_sp0, anc_sp_cnt0, anc_f)
                    ][n_vsp][v_wh][v_obj_id] = (cid, var_with_id)

                else:
                    self._cp_nospec_buckets[(has_core, v_nw)][anc_fk][v_wh][v_obj_id] = (cid, var_with_id)
                if not bool(evidence.get("custom_oracle", False)):
                    self._hg_fp_raw[fp_var][v_obj_id] = (cid, var_with_id)
                    self._hg_fp_by_obj_id[v_obj_id] = fp_var
                self._variants_by_cid[cid][v_obj_id] = var_with_id
                self._preinstall_cache = None
            else:
                # kind == "L1": O(1) 固定物 + 三元组整数 shapes 极速反链（免调通用超图/颜色投影）
                vw, vc, vr = self._l1_fixture_bucket_key(var_with_id)
                vs0, vs1, vs2 = (int(x) for x in (var_with_id.get("shapes") or (0, 0, 0)))
                vp = var_with_id.get("power_scope", "relaxed_ignore")
                vd = var_with_id.get("direct_mode", "both")
                vb = bool(var_with_id.get("allow_boundary_bridge", False))
                vm = bool(var_with_id.get("allow_product_merge", False))

                def _l1_pair_subsumes(rb: dict, rn: dict, need_fix_chk: bool) -> bool:
                    bs = rb.get("shapes") or (0, 0, 0)
                    ns = rn.get("shapes") or (0, 0, 0)
                    if int(bs[0]) > int(ns[0]) or int(bs[1]) > int(ns[1]) or int(bs[2]) > int(ns[2]):
                        return False
                    bp = rb.get("power_scope", "relaxed_ignore")
                    if bp != "relaxed_ignore" and bp != rn.get("power_scope", "relaxed_ignore"):
                        return False
                    bd = rb.get("direct_mode", "both")
                    if bd != "both" and bd != rn.get("direct_mode", "both"):
                        return False
                    if (not bool(rb.get("allow_boundary_bridge", False))) and bool(rn.get("allow_boundary_bridge", False)):
                        return False
                    if (not bool(rb.get("allow_product_merge", False))) and bool(rn.get("allow_product_merge", False)):
                        return False
                    if not self._wh_can_subsume(
                        int(rb["w"]) if rb.get("w") is not None else None,
                        int(rb["h"]) if rb.get("h") is not None else None,
                        self._mono_by_obj_id.get(id(rb), True),
                        int(rn["w"]) if rn.get("w") is not None else None,
                        int(rn["h"]) if rn.get("h") is not None else None,
                    ):
                        return False
                    if need_fix_chk:
                        return _fixture_subsumes_fixture(
                            rb["fixture"],
                            rn["fixture"],
                            geometry_only=True,
                            broad_pwa=rb.get("periodic_wall_axes"),
                            narrow_pwa=rn.get("periodic_wall_axes"),
                            narrow_w=int(rn["w"]) if rn.get("w") is not None else None,
                            narrow_h=int(rn["h"]) if rn.get("h") is not None else None,
                        )
                    return True

                w_broader: list[Any] = [None]
                if vw is not None:
                    w_broader.append(vw)
                    if not (isinstance(vw, tuple) and len(vw) == 2 and vw[0] == "p"):
                        w_broader.extend([("p", ("h",)), ("p", ("w",))])
                c_broader = [None, vc] if vc is not None else [None]
                r_broader = [None, vr] if vr is not None else [None]

                dominated = False
                for wk in w_broader:
                    for ck in c_broader:
                        for rk in r_broader:
                            wh_map = self._l1_fix_buckets.get((wk, ck, rk))
                            if not wh_map:
                                continue
                            need_f = (wk is not None and wk != vw) or (ck is not None) or (rk is not None)
                            for (bw, bh), sub_m in wh_map.items():
                                if not self._wh_can_subsume(bw, bh, True, v_w, v_h):
                                    continue
                                for _, existing in sub_m.values():
                                    exs = existing.get("shapes") or (0, 0, 0)
                                    if int(exs[0]) <= vs0 and int(exs[1]) <= vs1 and int(exs[2]) <= vs2:
                                        if _l1_pair_subsumes(existing, var_with_id, need_f):
                                            dominated = True
                                            break
                                if dominated:
                                    break
                            if dominated:
                                break
                        if dominated:
                            break
                    if dominated:
                        break
                if dominated:
                    continue

                self._mono_by_obj_id[v_obj_id] = var_mono
                wh_map = self._l1_fix_buckets.get((vw, vc, vr))
                if wh_map:
                    need_f_ev = (vw is not None) or (vc is not None) or (vr is not None)
                    wh_keys_to_check = (
                        [v_wh]
                        if not var_mono
                        else [
                            (ew, eh)
                            for (ew, eh) in list(wh_map.keys())
                            if self._wh_can_subsume(v_w, v_h, True, ew, eh)
                        ]
                    )
                    for wh_k in wh_keys_to_check:
                        sub_m = wh_map.get(wh_k)
                        if not sub_m:
                            continue
                        to_del: list[tuple[int, dict]] = []
                        for ex_oid, (_, ex) in sub_m.items():
                            exs = ex.get("shapes") or (0, 0, 0)
                            if vs0 <= int(exs[0]) and vs1 <= int(exs[1]) and vs2 <= int(exs[2]):
                                if _l1_pair_subsumes(var_with_id, ex, need_f_ev):
                                    to_del.append((ex_oid, ex))
                        for ex_oid, ex in to_del:
                            sub_m.pop(ex_oid, None)
                            self._mono_by_obj_id.pop(ex_oid, None)
                            ecid_l1 = ex.get("id")
                            if ecid_l1 in self._variants_by_cid:
                                self._variants_by_cid[ecid_l1].pop(ex_oid, None)
                            c_fl = ex["fixture"].get("core") is not None
                            t_tot = self._rule_total_rigids(ex)
                            grp_c = self._buckets.get(("L1", c_fl))
                            if grp_c and t_tot in grp_c:
                                grp_c[t_tot].pop(ex_oid, None)
                        if not sub_m:
                            wh_map.pop(wh_k, None)

                fk = (vw, vc, vr)
                self._mono_by_obj_id[v_obj_id] = var_mono
                self._l1_fix_buckets[fk][v_wh][v_obj_id] = (cid, var_with_id)
                self._l1_keys_by_w[vw].add(fk)
                self._l1_keys_by_c[vc].add(fk)
                self._l1_keys_by_r[vr].add(fk)
                top_group[total_rigids][v_obj_id] = (cid, var_with_id)

    def publish(self, rule: dict, evidence: dict, source: dict | None = None) -> str:
        """发布本次求解新证明的规则。已有记录使用 restore_record，保留原证明版本。"""
        self._validate_evidence(rule, evidence)
        if rule["kind"] == "L1_plus":
            packing.validate(rule)
        if rule["kind"] == "L2":
            sections.validate(rule)
        clean_rule = normalize_cut_rule(rule)
        cid = canonical_digest(clean_rule)
        evidence = dict(evidence, proof_version=PROOF_VERSION)
        self.superseded_ids.discard(cid)
        self._known_cut_ids.add(cid)
        if cid in self.rules:
            return cid
        src = dict(source or {}, engine="CP-SAT")
        if run_id := obs.run_id():
            src["run_id"] = run_id
        if self.shard_id is not None and "shard_id" not in src:
            src["shard_id"] = self.shard_id
        record_doc = {
            "id": cid,
            "kind": clean_rule["kind"],
            "rule": clean_rule,
            "evidence": evidence,
            "source": src,
        }
        if self.jsonl_path is not None:
            append_indexed_rows(self.jsonl_path, [record_doc], self._external_cursors)
        if self.shared_jsonl_path is not None and cid not in self._shared_exported_ids:
            same_file = (
                self.jsonl_path is not None
                and self.jsonl_path.resolve() == self.shared_jsonl_path.resolve()
            )
            if not same_file:
                append_jsonl_durable(self.shared_jsonl_path, record_doc)
            self._shared_exported_ids.add(cid)
        self._save_sqlite_record(record_doc)
        self._index_rule(cid, clean_rule, evidence)
        obs.emit(
            "cut",
            id=cid,
            kind=clean_rule["kind"],
            mode=evidence.get("mode"),
            stage=src.get("stage"),
            shape=clean_rule.get("shapes"),
            size=[clean_rule.get("w"), clean_rule.get("h")],
        )
        if self.log_stderr:
            print(
                f"[solver] cut+1 id={cid[:10]} kind={clean_rule['kind']} "
                f"size={clean_rule.get('w')}x{clean_rule.get('h')} "
                f"mode={evidence.get('mode', 'cp')} total={len(self.rules)} pid={os.getpid()}",
                file=sys.stderr,
                flush=True,
            )
        return cid

    @staticmethod
    def _contract_to_probe_rule(q: dict) -> dict:
        _, _, qw, qh = (int(v) for v in q["框"])
        asm = extract_boundary_assumptions(q)
        return {
            "kind": "exact_relaxed",
            "static_only": True,
            "w": qw,
            "h": qh,
            "fixture": extract_fixture(q, geometry_only=False),
            "shapes": rigid_shape_counts(q),
            "specs": {str(k): int(v) for k, v in (q.get("规格") or {}).items() if int(v) > 0},
            "boxes": normalize_boxes(q),
            "face": extract_face(q),
            "pinned_segments": extract_local_pin_Windows(q),
            "power_scope": (
                "self_contained"
                if asm["power_mode"] == "self_contained" and not asm["has_fixed_poles"]
                else "relaxed_ignore"
            ),
            "direct_mode": asm["direct_mode"],
            "allow_boundary_bridge": asm["allow_boundary_bridge"],
            "allow_product_merge": asm["allow_product_merge"],
            "half_leaf_three_way": asm["half_leaf_three_way"],
        }

    def violated_by(self, q: dict) -> list[dict]:
        """利用 L1 固定物子桶、颜色投影双锚点索引与彩色角色超图双射索引极速返回 q 命中的活跃宽割变体列表。"""
        if self.shared_jsonl_path is not None:
            self.import_external_cuts(self.shared_jsonl_path, force=False)
        q_core = extract_local_core(q)
        er_has_core = q_core is not None
        q_walls = extract_local_walls(q)
        q_res = extract_local_reserves(q)

        hits: list[dict] = []
        seen_ids: set[str] = set()

        # 1. L1 O(1) 固定物子桶快查
        w_keys_l1: list[Any] = [None]
        if q_walls:
            w_keys_l1.append(tuple((str(w[0]), int(w[1]), str(w[2])) for w in q_walls))
            w_keys_l1.extend([("p", ("h",)), ("p", ("w",))])
        c_keys_l1: list[Any] = [None]
        if q_core is not None and q_core.get("rel_pos") is not None:
            c_keys_l1.append((int(q_core["rel_pos"][0]), int(q_core["rel_pos"][1])))
        r_keys_l1: list[Any] = [None]
        if q_res:
            r_keys_l1.append(tuple((int(r[0]), int(r[1]), int(r[2]), int(r[3])) for r in q_res))

        _, _, qw_i, qh_i = (int(v) for v in q["框"])
        for dim in ((qw_i, qh_i), (qw_i, None), (None, qh_i)):
            for cid, var in self._projected.get(dim, {}).values():
                if cid not in seen_ids and rule_matches_contract(var, q):
                    hits.append(var)
                    seen_ids.add(cid)
        for wk in w_keys_l1:
            for ck in c_keys_l1:
                for rk in r_keys_l1:
                    wh_map = self._l1_fix_buckets.get((wk, ck, rk))
                    if not wh_map:
                        continue
                    for (bw, bh), sub_m in wh_map.items():
                        if (bw is not None and bw < qw_i) or (bh is not None and bh < qh_i):
                            continue
                        for cid, var in sub_m.values():
                            if cid in seen_ids:
                                continue
                            if rule_matches_contract(var, q):
                                seen_ids.add(cid)
                                hits.append(var)

        # 2. exact_relaxed 同色投影子集单调 O(|specs| * |face|) 双锚点快查
        q_specs = {str(k): int(v) for k, v in (q.get("规格") or {}).items() if int(v) > 0}
        q_face_tuples: list[tuple | None] = [None, *(tuple(r) for r in extract_face(q))]
        q_nw = len(q_walls)
        q_nres = len(q_res)
        q_nw_keys = (q_nw, -1) if q_nw > 0 else (0,)
        b_may_mono_q = (not er_has_core) and (q_nres == 0)
        n_qsp = len(q_specs)
        for sp_k, cnt_v in q_specs.items():
            cnt_i = int(cnt_v)
            for nw_k in q_nw_keys:
                for ft in q_face_tuples:
                    by_len = self._cp_spec_buckets.get((er_has_core, nw_k, q_nres, sp_k, cnt_i, ft))
                    if not by_len:
                        continue
                    for b_len, wh_map in by_len.items():
                        if b_len > n_qsp:
                            continue
                        if not b_may_mono_q:
                            sub_m = wh_map.get((qw_i, qh_i))
                            if sub_m:
                                for cid, var in sub_m.values():
                                    if cid in seen_ids:
                                        continue
                                    if rule_matches_contract(var, q):
                                        seen_ids.add(cid)
                                        hits.append(var)
                        else:
                            for (bw, bh), sub_m in wh_map.items():
                                if (bw is not None and bw < qw_i) or (bh is not None and bh < qh_i):
                                    continue
                                for ex_oid, (cid, var) in sub_m.items():
                                    if cid in seen_ids:
                                        continue
                                    if (bw, bh) != (qw_i, qh_i) and not self._mono_by_obj_id.get(ex_oid, False):
                                        continue
                                    if rule_matches_contract(var, q):
                                        seen_ids.add(cid)
                                        hits.append(var)
        q_fks_probe: list[tuple | None] = [None, *((ft[0], ft[1], ft[2], int(ft[3])) for ft in q_face_tuples if ft is not None)]
        for nw_k in q_nw_keys:
            fk_ns_q = self._cp_nospec_buckets.get((er_has_core, nw_k))
            if not fk_ns_q:
                continue
            for qfk in q_fks_probe:
                wh_ns_q = fk_ns_q.get(qfk)
                if not wh_ns_q:
                    continue
                if not b_may_mono_q:
                    sub_ns_q = wh_ns_q.get((qw_i, qh_i))
                    if sub_ns_q:
                        for cid, var in sub_ns_q.values():
                            if cid in seen_ids:
                                continue
                            if rule_matches_contract(var, q):
                                seen_ids.add(cid)
                                hits.append(var)
                else:
                    for (bw, bh), sub_ns_q in wh_ns_q.items():
                        if (bw is not None and bw < qw_i) or (bh is not None and bh < qh_i):
                            continue
                        for ex_oid, (cid, var) in sub_ns_q.items():
                            if cid in seen_ids:
                                continue
                            if (bw, bh) != (qw_i, qh_i) and not self._mono_by_obj_id.get(ex_oid, False):
                                continue
                            if rule_matches_contract(var, q):
                                seen_ids.add(cid)
                                hits.append(var)

        # 3. exact_relaxed 跨色彩色角色超图严格双射快查（O(1) 指纹延迟物化 + 多连通物料分量投影 -> 自动实例化为 q 的原生颜色！）
        if self._hg_fp_raw and not check_has_unbalanced_material_fast(q):
            q_probe = self._contract_to_probe_rule(q)
            probe_candidates: list[dict] = [q_probe]
            if not er_has_core and q_probe.get("pinned_segments") is None:
                comps = _connected_item_components_of_rule(q_probe)
                if len(comps) >= 2:
                    for comp_items in comps:
                        probe_candidates.append(_project_rule_to_items(q_probe, comp_items))

            for cand_p in probe_candidates:
                cand_variants = [cand_p]
                if cand_p.get("pinned_segments") is not None:
                    cand_variants.append(dict(cand_p, pinned_segments=None))
                per_ax_q = _eligible_periodic_wall_axis(
                    cand_p["fixture"], int(cand_p["w"]), int(cand_p["h"])
                )
                if per_ax_q is not None and cand_p.get("pinned_segments") is None:
                    cand_variants.append(dict(cand_p, periodic_wall_axes=[per_ax_q]))

                for cp_rule in cand_variants:
                    fp_cp = _hg_fast_fingerprint(cp_rule)
                    fp_peers = self._hg_fp_raw.get(fp_cp)
                    if not fp_peers:
                        continue
                    for p_obj_id, (p_cid, p_var) in list(fp_peers.items()):
                        if p_obj_id not in self._hg_key_by_obj_id:
                            pk = rule_canonical_hypergraph_key(p_var)
                            if pk is not None:
                                self._hg_key_by_obj_id[p_obj_id] = pk
                                self._hg_buckets[(er_has_core, pk)][p_obj_id] = (p_cid, p_var)
                    hg_q = rule_canonical_hypergraph_key(cp_rule)
                    if hg_q is None:
                        continue
                    for cid, var in self._hg_buckets.get((er_has_core, hg_q), {}).values():
                        if cid in seen_ids:
                            continue
                        if var.get("w") is None and var.get("h") is None:
                            continue
                        if var["fixture"].get("fixed_wall_ores") is not None:
                            if var["fixture"].get("fixed_wall_ores") != cp_rule["fixture"].get("fixed_wall_ores"):
                                continue
                        if not assumptions_imply_query(var, q):
                            continue
                        if bool(var.get("half_leaf_three_way", False)) != bool(
                            cp_rule.get("half_leaf_three_way", False)
                        ):
                            continue
                        inst = dict(cp_rule)
                        inst["w"] = var.get("w")
                        inst["h"] = var.get("h")
                        if var.get("periodic_wall_axes"):
                            inst["periodic_wall_axes"] = list(var["periodic_wall_axes"])
                            inst["fixture"] = dict(
                                inst["fixture"], walls=copy.deepcopy(var["fixture"]["walls"])
                            )
                        inst["power_scope"] = var.get("power_scope", "relaxed_ignore")
                        inst["direct_mode"] = var.get("direct_mode", "both")
                        inst["allow_boundary_bridge"] = bool(var.get("allow_boundary_bridge", False))
                        inst["allow_product_merge"] = bool(var.get("allow_product_merge", False))
                        inst["half_leaf_three_way"] = bool(var.get("half_leaf_three_way", False))
                        inst["id"] = cid
                        if rule_matches_contract(inst, q):
                            seen_ids.add(cid)
                            hits.append(inst)

        return hits

    def find_violations(self, blocks: list[dict]) -> list[tuple[int, dict]]:
        """供上层惰性割分离调用：返回 [(block_idx, matched_variant), ...]。"""
        out: list[tuple[int, dict]] = []
        for idx, q in enumerate(blocks):
            for var in self.violated_by(q):
                out.append((idx, var))
        return out

    violations = find_violations

    def _minimize_l1_shapes_mis(
        self,
        w: int,
        h: int,
        shapes: list[int],
        fixed_rects: list[tuple[int, int, int, int]],
        deadline: float,
        t_prove: float | None,
    ) -> tuple[list[int], float | None]:
        """用二分+贪心删除法提炼极小不可行刚体子多重集 mis_shapes（只接受严格 INFEASIBLE 缩减）。"""
        cur = [int(shapes[0]), int(shapes[1]), int(shapes[2])]
        obs_t = t_prove
        # 按面积从小到大 (3x3=9 -> 6x4=24 -> 5x5=25) 优先尝试整类剔除与二分收敛
        for idx in (0, 2, 1):
            if cur[idx] <= 0:
                continue
            sub_b = _next_subtest_budget(deadline, obs_t)
            if sub_b is not None and sub_b <= 0.0:
                break
            cand_zero = list(cur)
            cand_zero[idx] = 0
            st0, dt0 = _solve_l1_rigid_pack_measured(
                w, h, cand_zero, fixed_rects, sub_b
            )
            if dt0 is not None and st0 != "UNKNOWN":
                obs_t = dt0 if obs_t is None else max(obs_t, dt0)
            if st0 == "INFEASIBLE":
                cur[idx] = 0
                continue

            lo = 1
            hi = cur[idx]
            while lo < hi:
                mid = (lo + hi) // 2
                sub_b = _next_subtest_budget(deadline, obs_t)
                if sub_b is not None and sub_b <= 0.0:
                    break
                cand_mid = list(cur)
                cand_mid[idx] = mid
                stm, dtm = _solve_l1_rigid_pack_measured(
                    w, h, cand_mid, fixed_rects, sub_b
                )
                if dtm is not None and stm != "UNKNOWN":
                    obs_t = dtm if obs_t is None else max(obs_t, dtm)
                if stm == "INFEASIBLE":
                    hi = mid
                else:
                    lo = mid + 1
            cur[idx] = hi
        return cur, obs_t

    def l1_screen(
        self,
        q: dict,
        budget_s: float | None = None,
        *,
        ablate: bool = True,
        prove_elapsed_s: float | None = None,
        source: dict | None = None,
    ) -> tuple[str, dict | None]:
        """执行无桩 L1 刚体装箱快筛；证死后先提炼删除法 MIS 保底入库，再执行三步消融格。"""
        eff_budget = float("inf") if budget_s is None else float(budget_s)
        if eff_budget <= 0.0:
            return "UNKNOWN", None
        deadline = monotonic() + eff_budget
        t_prove: float | None = (
            float(prove_elapsed_s)
            if (
                prove_elapsed_s is not None
                and float(prove_elapsed_s) > 0.0
                and not _is_zero_cost_arith_kill(q)
            )
            else None
        )

        _, _, w, h = (int(v) for v in q["框"])
        rw_root, rh_root = root_dims(q)
        shapes = rigid_shape_counts(q)
        fixture = extract_fixture(q, geometry_only=True)
        fixed_rects_h0 = fixed_obstacle_rects(fixture, h=h)

        init_b = _next_subtest_budget(deadline, t_prove)
        st, dt_init = _solve_l1_rigid_pack_measured(
            w, h, shapes, fixed_rects_h0, init_b
        )
        if t_prove is None and dt_init is not None:
            t_prove = dt_init
        if st != "INFEASIBLE":
            return st, None

        mis_shapes, t_prove = self._minimize_l1_shapes_mis(
            w, h, shapes, fixed_rects_h0, deadline, t_prove
        )

        base_rule = {
            "kind": "L1",
            "static_only": True,
            "w": w,
            "h": h,
            "fixture": fixture,
            "shapes": mis_shapes,
        }
        base_ev = {
            "engine": "CP-SAT",
            "status": "INFEASIBLE",
            "mode": "L1_rigid_pack_mis",
            "tested_size": [w, h],
        }
        # 铁律：保底先入库，防止后续消融超时丢割
        cid = self.publish(base_rule, base_ev, source)
        best_rule = dict(self.rules[cid], id=cid)

        if not ablate or not is_rule_dim_monotone(base_rule):
            return "INFEASIBLE", best_rule

        w_sb, h_sb = int(rw_root), int(rh_root)
        per_axis = _eligible_periodic_wall_axis(fixture, w, h)
        w_ablated = False
        h_ablated = False

        # 三步消融格 ①：单轴消宽测 (W_sb, h_0)（若贴周期底墙且白地假可行，自动测周期底墙沙盒！）
        if w < w_sb:
            sub_b = _next_subtest_budget(deadline, t_prove)
            if sub_b is not None and sub_b > 0.0:
                st_w, dt_w = _solve_l1_rigid_pack_measured(
                    w_sb, h, mis_shapes, fixed_rects_h0, sub_b
                )
                if dt_w is not None and st_w != "UNKNOWN":
                    t_prove = dt_w if t_prove is None else max(t_prove, dt_w)
                if st_w == "INFEASIBLE":
                    wide_w = dict(base_rule, w=None, h=h)
                    cid_w = self.publish(
                        wide_w,
                        {
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": "L1_rigid_pack_ablate_w",
                            "tested_size": [w_sb, h],
                        },
                        source,
                    )
                    best_rule = dict(self.rules[cid_w], id=cid_w)
                    w_ablated = True
                elif mis_shapes != shapes:
                    sub_b2 = _next_subtest_budget(deadline, t_prove)
                    if sub_b2 is not None and sub_b2 > 0.0:
                        st_wf, dt_wf = _solve_l1_rigid_pack_measured(
                            w_sb, h, shapes, fixed_rects_h0, sub_b2
                        )
                        if dt_wf is not None and st_wf != "UNKNOWN":
                            t_prove = dt_wf if t_prove is None else max(t_prove, dt_wf)
                        if st_wf == "INFEASIBLE":
                            mis_w, t_prove = self._minimize_l1_shapes_mis(
                                w_sb, h, shapes, fixed_rects_h0, deadline, t_prove
                            )
                            wide_wf = dict(base_rule, w=None, h=h, shapes=mis_w)
                            cid_wf = self.publish(
                                wide_wf,
                                {
                                    "engine": "CP-SAT",
                                    "status": "INFEASIBLE",
                                    "mode": "L1_rigid_pack_ablate_w",
                                    "tested_size": [w_sb, h],
                                },
                                source,
                            )
                            best_rule = dict(self.rules[cid_wf], id=cid_wf)
                if not w_ablated and per_axis == "w":
                    fixed_rects_per_w = fixed_obstacle_rects(
                        fixture, h=h, w=w_sb, periodic_wall_axes=["w"]
                    )
                    for cand_sh in ([mis_shapes] if mis_shapes == shapes else [mis_shapes, shapes]):
                        sub_bp = _next_subtest_budget(deadline, t_prove)
                        if sub_bp is None or sub_bp <= 0.0:
                            break
                        st_pw, dt_pw = _solve_l1_rigid_pack_measured(
                            w_sb, h, cand_sh, fixed_rects_per_w, sub_bp
                        )
                        if dt_pw is not None and st_pw != "UNKNOWN":
                            t_prove = dt_pw if t_prove is None else max(t_prove, dt_pw)
                        if st_pw == "INFEASIBLE":
                            eff_sh = cand_sh
                            if cand_sh != mis_shapes:
                                eff_sh, t_prove = self._minimize_l1_shapes_mis(
                                    w_sb, h, cand_sh, fixed_rects_per_w, deadline, t_prove
                                )
                            wide_pw = dict(
                                base_rule, w=None, h=h, shapes=eff_sh, periodic_wall_axes=["w"]
                            )
                            cid_pw = self.publish(
                                wide_pw,
                                {
                                    "engine": "CP-SAT",
                                    "status": "INFEASIBLE",
                                    "mode": "L1_rigid_pack_ablate_w_periodic",
                                    "tested_size": [w_sb, h],
                                },
                                source,
                            )
                            best_rule = dict(self.rules[cid_pw], id=cid_pw)
                            break
        else:
            w_ablated = True

        # 三步消融格 ②：绝不早退，独立单轴消高测 (w_0, H_sb)（若贴周期左墙且白地假可行，自动测周期左墙沙盒！）
        fixed_rects_hsb = fixed_obstacle_rects(fixture, h=h_sb)
        if h < h_sb:
            sub_b = _next_subtest_budget(deadline, t_prove)
            if sub_b is not None and sub_b > 0.0:
                st_h, dt_h = _solve_l1_rigid_pack_measured(
                    w, h_sb, mis_shapes, fixed_rects_hsb, sub_b
                )
                if dt_h is not None and st_h != "UNKNOWN":
                    t_prove = dt_h if t_prove is None else max(t_prove, dt_h)
                if st_h == "INFEASIBLE":
                    wide_h = dict(base_rule, w=w, h=None)
                    cid_h = self.publish(
                        wide_h,
                        {
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": "L1_rigid_pack_ablate_h",
                            "tested_size": [w, h_sb],
                        },
                        source,
                    )
                    if not (w < w_sb and w_ablated):
                        best_rule = dict(self.rules[cid_h], id=cid_h)
                    h_ablated = True
                elif mis_shapes != shapes:
                    sub_b2 = _next_subtest_budget(deadline, t_prove)
                    if sub_b2 is not None and sub_b2 > 0.0:
                        st_hf, dt_hf = _solve_l1_rigid_pack_measured(
                            w, h_sb, shapes, fixed_rects_hsb, sub_b2
                        )
                        if dt_hf is not None and st_hf != "UNKNOWN":
                            t_prove = dt_hf if t_prove is None else max(t_prove, dt_hf)
                        if st_hf == "INFEASIBLE":
                            mis_h, t_prove = self._minimize_l1_shapes_mis(
                                w, h_sb, shapes, fixed_rects_hsb, deadline, t_prove
                            )
                            wide_hf = dict(base_rule, w=w, h=None, shapes=mis_h)
                            cid_hf = self.publish(
                                wide_hf,
                                {
                                    "engine": "CP-SAT",
                                    "status": "INFEASIBLE",
                                    "mode": "L1_rigid_pack_ablate_h",
                                    "tested_size": [w, h_sb],
                                },
                                source,
                            )
                            if not (w < w_sb and w_ablated):
                                best_rule = dict(self.rules[cid_hf], id=cid_hf)
                if not h_ablated and per_axis == "h":
                    fixed_rects_per_h = fixed_obstacle_rects(
                        fixture, h=h_sb, w=w, periodic_wall_axes=["h"]
                    )
                    for cand_sh in ([mis_shapes] if mis_shapes == shapes else [mis_shapes, shapes]):
                        sub_bp = _next_subtest_budget(deadline, t_prove)
                        if sub_bp is None or sub_bp <= 0.0:
                            break
                        st_ph, dt_ph = _solve_l1_rigid_pack_measured(
                            w, h_sb, cand_sh, fixed_rects_per_h, sub_bp
                        )
                        if dt_ph is not None and st_ph != "UNKNOWN":
                            t_prove = dt_ph if t_prove is None else max(t_prove, dt_ph)
                        if st_ph == "INFEASIBLE":
                            eff_sh = cand_sh
                            if cand_sh != mis_shapes:
                                eff_sh, t_prove = self._minimize_l1_shapes_mis(
                                    w, h_sb, cand_sh, fixed_rects_per_h, deadline, t_prove
                                )
                            wide_ph = dict(
                                base_rule, w=w, h=None, shapes=eff_sh, periodic_wall_axes=["h"]
                            )
                            cid_ph = self.publish(
                                wide_ph,
                                {
                                    "engine": "CP-SAT",
                                    "status": "INFEASIBLE",
                                    "mode": "L1_rigid_pack_ablate_h_periodic",
                                    "tested_size": [w, h_sb],
                                },
                                source,
                            )
                            if not (w < w_sb and w_ablated):
                                best_rule = dict(self.rules[cid_ph], id=cid_ph)
                            break
        else:
            h_ablated = True

        # 三步消融格 ③：唯有 R_w 与 R_h 双双证死时，再跑双轴联合 (W_sb, H_sb) 模型，严格 INFEASIBLE 才发双 None
        if w_ablated and h_ablated:
            if w == w_sb and h == h_sb:
                st_wh = "INFEASIBLE"
            else:
                sub_b = _next_subtest_budget(deadline, t_prove)
                if sub_b is not None and sub_b > 0.0:
                    st_wh, _ = _solve_l1_rigid_pack_measured(
                        w_sb, h_sb, mis_shapes, fixed_rects_hsb, sub_b
                    )
                else:
                    st_wh = "UNKNOWN"
            if st_wh == "INFEASIBLE":
                wide_wh = dict(base_rule, w=None, h=None)
                cid_wh = self.publish(
                    wide_wh,
                    {
                        "engine": "CP-SAT",
                        "status": "INFEASIBLE",
                        "mode": "L1_rigid_pack_ablate_wh",
                        "tested_size": [w_sb, h_sb],
                    },
                    source,
                )
                best_rule = dict(self.rules[cid_wh], id=cid_wh)

        return "INFEASIBLE", best_rule

    def record_sections(
        self,
        q: dict,
        *,
        deadline: float,
        source: dict | None = None,
        allow_second=True,
        on_proven=None,
        second_budget_s: float | None = None,
    ) -> list[dict]:
        """两份证据分别重证。删借道以后仍然无解才允许发布第二份。"""
        start = monotonic()
        base = sections.project(q)
        if refinement.active():
            if not sections.conflict(base) or sections.prove(base, deadline-start) != "INFEASIBLE":
                return []
            rule = base
        else:
            rule = sections.reduce_failure(base, deadline)
        if rule is None:
            return []
        cid = self.publish(
            rule, dict(engine="CP-SAT", status="INFEASIBLE", mode="section_capacity"), source
        )
        if on_proven is not None:
            on_proven()
        out = [dict(self.rules[cid], id=cid)]
        after = monotonic()
        obs.emit(
            "refine_end",
            stage="section_capacity",
            frame=q["框"],
            validated=True,
            rule_id=cid,
            total_s=after - start,
            refinement_s=after - start,
        )
        without = sections.without_transit(q) if allow_second else None
        if refinement.active():
            refinement.submit("section", q, deadline-after, source)
        if second_budget_s is not None:
            deadline = min(deadline, after + second_budget_s)
        if without is not None and after < deadline:
            wide = relaxed_contract(without, drop_pin_slots=True)
            if not self.violated_by(wide):
                if refinement.active():
                    refinement.submit("without_transit", wide, deadline-monotonic(),
                                      dict(source or {}, stage="without_transit"))
                    return out
                other = self.record_infeasible(
                    wide,
                    already_proven_relaxed=False,
                    budget_s=max(0.0, deadline - monotonic()),
                    source={"stage": "without_transit"},
                    generalize=False,
                )
                if other is not None:
                    out.append(other)
        return out

    def record_packing(
        self, q: dict, *, deadline: float, source: dict | None = None, confirmed: bool = False
    ) -> list[dict]:
        """在同一固定几何下分别从机身和落脚格开始消融，只提交已证无解的向量。"""
        grid = packing.from_contract(q)
        if grid.free_squares or any(len(r) != 4 for r in q.get("空地") or []):
            return []
        demands = packing.demands(q, grid, rigid_shape_counts(q))
        t = monotonic()
        extent = dict(w=grid.w, h=grid.h)

        def publish(pt):
            fixture = extract_fixture(q, geometry_only=True)
            if pt[3]:
                fixture["core"]["取货轴"] = q["核心"]["取货轴"]
            rule = dict(static_only=True, **extent, fixture=fixture, shapes=list(pt[:3]))
            if not any(pt[3:]):
                rule["kind"] = "L1"
            else:
                rule.update(kind="L1_plus", core_cells=pt[3], wall_cells=pt[4])
            cid = self.publish(
                rule, dict(engine="CP-SAT", status="INFEASIBLE", mode="packing_fronts"), source
            )
            return dict(self.rules[cid], id=cid)

        # 与前置筛共用同一份几何模型。即使没有落脚格，已有的纯装箱
        # 证明也应立即可用，不能为它重新解一次原题再等待消融。
        if confirmed:
            base = publish(demands)
            if refinement.active():
                refinement.submit("packing", q, deadline-t, source)
                return [base]
        fixture = extract_fixture(q, geometry_only=True)
        axes = []
        if axis := packing.expandable_axis(fixture):
            axes = [axis]
        elif not (fixture["walls"] or fixture.get("core") or fixture["reserves"]):
            # 空框纯 L1 的两个轴都可以试放宽。优先放宽长边，不从原框的失败推断结果。
            axes = sorted(extent, key=extent.get, reverse=True)
        for axis in axes:
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            expanded = dict(extent, fixture=fixture)
            expanded[axis] = None
            large = packing.from_rule(expanded)
            if packing.solve(large, demands, remaining / 2) == "INFEASIBLE":
                grid = large
                extent[axis] = None
                confirmed = True
                break
        frontier = packing.reduce_failure(grid, demands, deadline, confirmed=confirmed)
        rules = [publish(pt) for pt in frontier]
        obs.emit(
            "refine_end",
            stage="packing_fronts",
            frame=q["框"],
            validated=bool(frontier),
            total_s=monotonic() - t,
            refinement_s=monotonic() - t,
            initial=demands,
            frontier=frontier,
        )
        return rules

    @obs.observe_refinement
    def record_infeasible(
        self,
        q: dict,
        *,
        already_proven_relaxed: bool = False,
        on_proven: Callable[[], None] | None = None,
        generalize: bool = True,
        refinement_budget_s: float | None = None,
        prove_fn: Callable[..., bool] | None = None,
        power_scope: str = "relaxed_ignore",
        budget_s: float | None = None,
        prove_elapsed_s: float | None = None,
        source: dict | None = None,
    ) -> dict | None:
        """将单块 CP-SAT 无解结论安全入库并按实测耗时执行配额解冻、整面自由还原与三步虚拟沙盒轴消融。"""
        eff_budget = float("inf") if budget_s is None else float(budget_s)
        if eff_budget <= 0.0:
            return None
        deadline = monotonic() + eff_budget
        t_prove: float | None = (
            float(prove_elapsed_s)
            if (
                prove_elapsed_s is not None
                and float(prove_elapsed_s) > 0.0
                and not _is_zero_cost_arith_kill(q, drop_pin_slots=False)
            )
            else None
        )

        from .leaf import prove_relaxation_infeasible

        if prove_fn is None:
            prove_fn = prove_relaxation_infeasible
        is_custom_oracle = (
            prove_fn is not prove_relaxation_infeasible
            and prove_fn is not prove_l1_plus_infeasible
        )

        if prove_fn is prove_relaxation_infeasible:
            prove_fn = partial(prove_fn, outer_deadline=deadline)

        def _tag_ev(ev_d: dict[str, Any]) -> dict[str, Any]:
            return dict(ev_d, custom_oracle=True) if is_custom_oracle else ev_d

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
            and not asm["has_forbid_bridges"]
            and not asm["has_fixed_poles"]
            and not asm["has_forbidden_poles"]
            and asm["power_mode"] == power_scope
        )
        if not clean_proven:
            sub_b = _next_subtest_budget(deadline, t_prove)
            if sub_b is None or sub_b <= 0.0:
                return None
            q_prove = relaxed_contract(q, power_scope=power_scope)
            t0 = monotonic()
            if not prove_fn(
                q_prove, sub_b, workers=1, drop_pin_slots=False, drop_seam_forbids=True
            ):
                return None
            dt = monotonic() - t0
            if dt > 0.0 and not _is_zero_cost_arith_kill(q_prove, drop_pin_slots=False):
                t_prove = dt if t_prove is None else max(t_prove, dt)

        if on_proven is not None:
            on_proven()
        if refinement_budget_s is not None:
            # 独立限制证明后的可选消融。计时从重证完成算起，不占用重证本身的预算。
            deadline = min(deadline, monotonic() + max(0.0, refinement_budget_s))
            if isinstance(prove_fn, partial) and prove_fn.func is prove_relaxation_infeasible:
                prove_fn = partial(prove_fn, outer_deadline=deadline)

        # 先检查是否 L1 刚体装箱本身即无解（若是，直接提炼更宽的 L1 MIS + 三步消融割）
        # L1 自己给每次缩减和消轴分配时间，不能把单次估时再当成整组的时限。
        start_l1 = monotonic()
        rem_l1 = deadline - start_l1
        defer = generalize and not is_custom_oracle and refinement.active()
        if generalize and not defer and rem_l1 > 0.0:
            st_l1, l1_rule = self.l1_screen(
                q,
                budget_s=rem_l1,
                ablate=True,
                prove_elapsed_s=t_prove,
                source=source,
            )
            if st_l1 == "INFEASIBLE" and l1_rule is not None:
                return l1_rule
            if (q.get("核心") or q.get("墙口")) and not is_custom_oracle:
                # 其余判定可能用到了配方。只在纯装箱重新证否后推广。
                limit = min(deadline, monotonic() + max(monotonic() - start_l1, t_prove or 0.0))
                wide = self.record_packing(q, deadline=limit, source=source)
                if wide:
                    return wide[0]

        _, _, w, h = (int(v) for v in q["框"])
        fixture = extract_fixture(q, geometry_only=False)
        specs = {k: int(v) for k, v in (q.get("规格") or {}).items() if int(v) > 0}
        boxes = normalize_boxes(q)
        face = extract_face(q)
        pin_windows = extract_local_pin_Windows(q)

        base_rule: dict[str, Any] = {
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
            _tag_ev({
                "engine": "CP-SAT",
                "status": "INFEASIBLE",
                "mode": f"exact_{power_scope}_baseline",
                "pinned": pin_windows is not None,
            }),
            source,
        )
        best_rule = dict(self.rules[cid], id=cid)
        if defer:
            cleaned = relaxed_contract(q, power_scope=power_scope)
            refinement.submit("exact", cleaned, deadline-monotonic(), source,
                              power_scope=power_scope, prove_s=t_prove)
            return best_rule
        if not generalize:
            return best_rule

        # 消融 0：若原契约是固定混合矿种，测自由 "墙口配额" 亦证死时升级为不带 fixed_wall_ores 的通用配额宽割
        if "fixed_wall_ores" in best_rule["fixture"]:
            sub_b = _next_subtest_budget(deadline, t_prove)
            if sub_b is not None and sub_b > 0.0:
                free_fix = {
                    k: v
                    for k, v in best_rule["fixture"].items()
                    if k != "fixed_wall_ores"
                }
                cand_quota_rule = {k: v for k, v in best_rule.items() if k != "id"}
                cand_quota_rule["fixture"] = free_fix
                q_quota = _build_sandbox_contract(
                    cand_quota_rule, w_test=w, h_test=h
                )
                t0 = monotonic()
                drop_q_slots = best_rule.get("pinned_segments") is None
                if prove_fn(
                    q_quota,
                    sub_b,
                    workers=1,
                    drop_pin_slots=drop_q_slots,
                    drop_seam_forbids=True,
                ):
                    dt = monotonic() - t0
                    if dt > 0.0 and not _is_zero_cost_arith_kill(
                        q_quota, drop_pin_slots=drop_q_slots
                    ):
                        t_prove = dt if t_prove is None else max(t_prove, dt)
                    cid_q = self.publish(
                        cand_quota_rule,
                        _tag_ev({
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": f"exact_{power_scope}_quota_ablated",
                            "pinned": best_rule.get("pinned_segments") is not None,
                        }),
                        source,
                    )
                    best_rule = dict(self.rules[cid_q], id=cid_q)

        # 消融 1：若有真受限窄段或钉格，测试整边自由落位（pinned_segments -> None）
        if (
            best_rule.get("pinned_segments") is not None
            and power_scope == "relaxed_ignore"
        ):
            sub_b = _next_subtest_budget(deadline, t_prove)
            if sub_b is not None and sub_b > 0.0:
                wide_face_rule = {k: v for k, v in best_rule.items() if k != "id"}
                wide_face_rule["pinned_segments"] = None
                q_full_face = _build_sandbox_contract(
                    wide_face_rule, w_test=w, h_test=h
                )
                t0 = monotonic()
                if prove_fn(
                    q_full_face,
                    sub_b,
                    workers=1,
                    drop_pin_slots=True,
                    drop_seam_forbids=True,
                ):
                    dt = monotonic() - t0
                    if dt > 0.0 and not _is_zero_cost_arith_kill(
                        q_full_face, drop_pin_slots=True
                    ):
                        t_prove = dt if t_prove is None else max(t_prove, dt)
                    cid2 = self.publish(
                        wide_face_rule,
                        _tag_ev({
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": "exact_relaxed_full_face_ablated",
                            "pinned": False,
                        }),
                        source,
                    )
                    best_rule = dict(self.rules[cid2], id=cid2)

        # 消融 1.5：按实测 t_prove 尺度贪心剥离纯借道过路物料与同 (item, rate) 一进一出借道带对（MIS）
        cand_mis = {k: v for k, v in best_rule.items() if k not in ("id", "_hg_key")}
        if cand_mis.get("face"):
            dev_its = _internal_device_items(cand_mis)
            cur_pins = _rule_to_unit_pins(cand_mis)
            tags_in_chk: Counter[tuple[str, int]] = Counter()
            tags_out_chk: Counter[tuple[str, int]] = Counter()
            for _sd, io_p, it_p, rt_p, _win in cur_pins:
                if io_p == "进":
                    tags_in_chk[(it_p, rt_p)] += 1
                else:
                    tags_out_chk[(it_p, rt_p)] += 1
            has_reducible_pair = any(
                tags_in_chk[t] > 0 and tags_out_chk[t] > 0 for t in tags_in_chk
            )
            if has_reducible_pair:
                if t_prove is None:
                    cal_b0 = _next_subtest_budget(deadline, None)
                    if cal_b0 is not None and cal_b0 > 0.0:
                        drop_s0 = cand_mis.get("pinned_segments") is None
                        q_cal0 = _build_sandbox_contract(cand_mis, w_test=w, h_test=h)
                        t0_c = monotonic()
                        if prove_fn(
                            q_cal0,
                            cal_b0,
                            workers=1,
                            drop_pin_slots=drop_s0,
                            drop_seam_forbids=True,
                        ):
                            dt_c = monotonic() - t0_c
                            if not _is_zero_cost_arith_kill(q_cal0, drop_pin_slots=drop_s0):
                                t_prove = dt_c if dt_c > 0.0 else (1 / 1000)

                mis_changed = False

                def _try_mis_cand(cand_r: dict) -> bool:
                    nonlocal t_prove
                    sub_bm = _next_subtest_budget(deadline, t_prove)
                    if sub_bm is None or sub_bm <= 0.0:
                        return False
                    drop_sm = cand_r.get("pinned_segments") is None
                    q_cm = _build_sandbox_contract(cand_r, w_test=w, h_test=h)
                    if check_has_unbalanced_material_fast(q_cm):
                        return False
                    t0_m = monotonic()
                    ok_m = bool(
                        prove_fn(
                            q_cm,
                            sub_bm,
                            workers=1,
                            drop_pin_slots=drop_sm,
                            drop_seam_forbids=True,
                        )
                    )
                    if ok_m:
                        dt_m = monotonic() - t0_m
                        if dt_m > 0.0 and not _is_zero_cost_arith_kill(q_cm, drop_pin_slots=drop_sm):
                            t_prove = dt_m if t_prove is None else max(t_prove, dt_m)
                    return ok_m

                # 1.5a) 优先整批剥离与块内机器/箱/核/墙完全无关的纯借道物料
                pure_items = sorted({it_p for _, _, it_p, _, _ in cur_pins if it_p not in dev_its})
                if len(pure_items) >= 2:
                    pure_set = set(pure_items)
                    rem_all_pure = [p for p in cur_pins if p[2] not in pure_set]
                    cand_all_pure = _set_rule_unit_pins(cand_mis, rem_all_pure)
                    if _try_mis_cand(cand_all_pure):
                        cand_mis = cand_all_pure
                        cur_pins = _rule_to_unit_pins(cand_mis)
                        pure_items = []
                        mis_changed = True
                for pit in pure_items:
                    rem_pit = [p for p in cur_pins if p[2] != pit]
                    cand_pit = _set_rule_unit_pins(cand_mis, rem_pit)
                    if _try_mis_cand(cand_pit):
                        cand_mis = cand_pit
                        cur_pins = _rule_to_unit_pins(cand_mis)
                        mis_changed = True

                # 1.5b) 贪心按唯一对称类逐对剥离同一 (item, rate) 一进一出可对消过界带
                opp_map = {"左": "右", "右": "左", "上": "下", "下": "上"}
                pair_loop = True
                while pair_loop:
                    pair_loop = False
                    cur_pins = _rule_to_unit_pins(cand_mis)
                    in_by_tag: dict[tuple[str, int], list[int]] = defaultdict(list)
                    out_by_tag: dict[tuple[str, int], list[int]] = defaultdict(list)
                    for idx_p, (_sd, io_p, it_p, rt_p, _win) in enumerate(cur_pins):
                        if io_p == "进":
                            in_by_tag[(it_p, rt_p)].append(idx_p)
                        else:
                            out_by_tag[(it_p, rt_p)].append(idx_p)
                    cand_tags = sorted(
                        (t for t in in_by_tag if t in out_by_tag),
                        key=lambda t: (0 if t[0] not in dev_its else 1, t),
                    )
                    tested_pair_sigs: set[tuple] = set()
                    for t in cand_tags:
                        pairs_t: list[tuple[int, int, int]] = []
                        for i_in in in_by_tag[t]:
                            for i_out in out_by_tag[t]:
                                prio = 0 if opp_map[cur_pins[i_in][0]] == cur_pins[i_out][0] else 1
                                pairs_t.append((prio, i_in, i_out))
                        pairs_t.sort()
                        for _prio, i_in, i_out in pairs_t:
                            psig = (cur_pins[i_in], cur_pins[i_out])
                            if psig in tested_pair_sigs:
                                continue
                            tested_pair_sigs.add(psig)
                            rem_b = _next_subtest_budget(deadline, t_prove)
                            if rem_b is None or rem_b <= 0.0:
                                break
                            rem_pins = [
                                p for k_i, p in enumerate(cur_pins) if k_i not in (i_in, i_out)
                            ]
                            cand_pair = _set_rule_unit_pins(cand_mis, rem_pins)
                            if _try_mis_cand(cand_pair):
                                cand_mis = cand_pair
                                mis_changed = True
                                pair_loop = True
                                break
                        if pair_loop:
                            break

                if mis_changed:
                    cid_mis = self.publish(
                        cand_mis,
                        _tag_ev({
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": f"exact_{power_scope}_mis_passthrough",
                            "pinned": cand_mis.get("pinned_segments") is not None,
                        }),
                        source,
                    )
                    best_rule = dict(self.rules[cid_mis], id=cid_mis)
                    # 若此前带钉窗在未剥离借道带时未能解钉，剥离后再测一次整面自由落位！
                    if (
                        best_rule.get("pinned_segments") is not None
                        and power_scope == "relaxed_ignore"
                    ):
                        unpin_after_mis = {
                            k: v for k, v in best_rule.items() if k not in ("id", "_hg_key")
                        }
                        unpin_after_mis["pinned_segments"] = None
                        if _try_mis_cand(unpin_after_mis):
                            cid_up = self.publish(
                                unpin_after_mis,
                                _tag_ev({
                                    "engine": "CP-SAT",
                                    "status": "INFEASIBLE",
                                    "mode": "exact_relaxed_mis_full_face_ablated",
                                    "pinned": False,
                                }),
                                source,
                            )
                            best_rule = dict(self.rules[cid_up], id=cid_up)

        # 消融 2：当满足单调充要条件 is_rule_dim_monotone 时，在虚拟外邻边沙盒内执行统一三步轴消融格（含贴单侧外墙周期墙口沙盒消融！）
        cand_base = {k: v for k, v in best_rule.items() if k not in ("id", "_hg_key")}
        if is_rule_dim_monotone(cand_base):
            rw_root, rh_root = root_dims(q)
            w_sb, h_sb = int(rw_root), int(rh_root)
            per_axis = _eligible_periodic_wall_axis(cand_base["fixture"], w, h)
            if t_prove is None and (w < w_sb or h < h_sb):
                cal_b = _next_subtest_budget(deadline, None)
                if cal_b is None or cal_b <= 0.0:
                    return best_rule
                drop_cal_slots = cand_base.get("pinned_segments") is None
                q_cal = _build_sandbox_contract(cand_base, w_test=w, h_test=h)
                t0_cal = monotonic()
                if not prove_fn(
                    q_cal,
                    cal_b,
                    workers=1,
                    drop_pin_slots=drop_cal_slots,
                    drop_seam_forbids=True,
                ):
                    return best_rule
                dt_cal = monotonic() - t0_cal
                if not _is_zero_cost_arith_kill(
                    q_cal, drop_pin_slots=drop_cal_slots
                ):
                    t_prove = dt_cal if dt_cal > 0.0 else (1 / 1000)
            w_ablated = False
            h_ablated = False

            base_cells = max(1, w * h)
            # ① 单轴消宽测 (W_sb, h_0)
            if w < w_sb:
                sub_b = _next_subtest_budget(
                    deadline, t_prove, base_cells=base_cells, target_cells=w_sb * h
                )
                if sub_b is not None and sub_b > 0.0:
                    q_w = _build_sandbox_contract(cand_base, w_test=w_sb, h_test=h)
                    t0 = monotonic()
                    if prove_fn(
                        q_w,
                        sub_b,
                        workers=1,
                        drop_pin_slots=True,
                        drop_seam_forbids=True,
                    ):
                        dt = monotonic() - t0
                        if dt > 0.0 and not _is_zero_cost_arith_kill(
                            q_w, drop_pin_slots=True
                        ):
                            t_prove = dt if t_prove is None else max(t_prove, dt)
                        wide_w = dict(cand_base, w=None, h=h)
                        cid_w = self.publish(
                            wide_w,
                            _tag_ev({
                                "engine": "CP-SAT",
                                "status": "INFEASIBLE",
                                "mode": "exact_relaxed_ablate_w",
                                "tested_size": [w_sb, h],
                            }),
                            source,
                        )
                        best_rule = dict(self.rules[cid_w], id=cid_w)
                        w_ablated = True
                if not w_ablated and per_axis == "w":
                    sub_bp = _next_subtest_budget(
                        deadline, t_prove, base_cells=base_cells, target_cells=w_sb * h
                    )
                    if sub_bp is not None and sub_bp > 0.0:
                        cand_pw = dict(cand_base, periodic_wall_axes=["w"])
                        q_pw = _build_sandbox_contract(cand_pw, w_test=w_sb, h_test=h)
                        t0_pw = monotonic()
                        if prove_fn(
                            q_pw,
                            sub_bp,
                            workers=1,
                            drop_pin_slots=True,
                            drop_seam_forbids=True,
                        ):
                            dt_pw = monotonic() - t0_pw
                            if dt_pw > 0.0 and not _is_zero_cost_arith_kill(
                                q_pw, drop_pin_slots=True
                            ):
                                t_prove = dt_pw if t_prove is None else max(t_prove, dt_pw)
                            wide_pw = dict(cand_pw, w=None, h=h)
                            cid_pw = self.publish(
                                wide_pw,
                                _tag_ev({
                                    "engine": "CP-SAT",
                                    "status": "INFEASIBLE",
                                    "mode": "exact_relaxed_ablate_w_periodic",
                                    "tested_size": [w_sb, h],
                                }),
                                source,
                            )
                            best_rule = dict(self.rules[cid_pw], id=cid_pw)
            else:
                w_ablated = True

            # ② 绝不早退，独立单轴消高测 (w_0, H_sb)
            if h < h_sb:
                sub_b = _next_subtest_budget(
                    deadline, t_prove, base_cells=base_cells, target_cells=w * h_sb
                )
                if sub_b is not None and sub_b > 0.0:
                    q_h = _build_sandbox_contract(cand_base, w_test=w, h_test=h_sb)
                    t0 = monotonic()
                    if prove_fn(
                        q_h,
                        sub_b,
                        workers=1,
                        drop_pin_slots=True,
                        drop_seam_forbids=True,
                    ):
                        dt = monotonic() - t0
                        if dt > 0.0 and not _is_zero_cost_arith_kill(
                            q_h, drop_pin_slots=True
                        ):
                            t_prove = dt if t_prove is None else max(t_prove, dt)
                        wide_h = dict(cand_base, w=w, h=None)
                        cid_h = self.publish(
                            wide_h,
                            _tag_ev({
                                "engine": "CP-SAT",
                                "status": "INFEASIBLE",
                                "mode": "exact_relaxed_ablate_h",
                                "tested_size": [w, h_sb],
                            }),
                            source,
                        )
                        if not (w < w_sb and w_ablated):
                            best_rule = dict(self.rules[cid_h], id=cid_h)
                        h_ablated = True
                if not h_ablated and per_axis == "h":
                    sub_bp = _next_subtest_budget(
                        deadline, t_prove, base_cells=base_cells, target_cells=w * h_sb
                    )
                    if sub_bp is not None and sub_bp > 0.0:
                        cand_ph = dict(cand_base, periodic_wall_axes=["h"])
                        q_ph = _build_sandbox_contract(cand_ph, w_test=w, h_test=h_sb)
                        t0_ph = monotonic()
                        if prove_fn(
                            q_ph,
                            sub_bp,
                            workers=1,
                            drop_pin_slots=True,
                            drop_seam_forbids=True,
                        ):
                            dt_ph = monotonic() - t0_ph
                            if dt_ph > 0.0 and not _is_zero_cost_arith_kill(
                                q_ph, drop_pin_slots=True
                            ):
                                t_prove = dt_ph if t_prove is None else max(t_prove, dt_ph)
                            wide_ph = dict(cand_ph, w=w, h=None)
                            cid_ph = self.publish(
                                wide_ph,
                                _tag_ev({
                                    "engine": "CP-SAT",
                                    "status": "INFEASIBLE",
                                    "mode": "exact_relaxed_ablate_h_periodic",
                                    "tested_size": [w, h_sb],
                                }),
                                source,
                            )
                            if not (w < w_sb and w_ablated):
                                best_rule = dict(self.rules[cid_ph], id=cid_ph)
            else:
                h_ablated = True

            # ③ 唯有 R_w 与 R_h 双双证死时，再跑双轴联合 (W_sb, H_sb)，严格 INFEASIBLE 才发双 None
            if w_ablated and h_ablated:
                if w == w_sb and h == h_sb:
                    joint_infeas = True
                else:
                    sub_b = _next_subtest_budget(
                        deadline, t_prove, base_cells=base_cells, target_cells=w_sb * h_sb
                    )
                    if sub_b is not None and sub_b > 0.0:
                        q_wh = _build_sandbox_contract(
                            cand_base, w_test=w_sb, h_test=h_sb
                        )
                        joint_infeas = bool(
                            prove_fn(
                                q_wh,
                                sub_b,
                                workers=1,
                                drop_pin_slots=True,
                                drop_seam_forbids=True,
                            )
                        )
                    else:
                        joint_infeas = False
                if joint_infeas:
                    wide_wh = dict(cand_base, w=None, h=None)
                    cid_wh = self.publish(
                        wide_wh,
                        _tag_ev({
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": "exact_relaxed_ablate_wh",
                            "tested_size": [w_sb, h_sb],
                        }),
                        source,
                    )
                    best_rule = dict(self.rules[cid_wh], id=cid_wh)

        return best_rule


def wall_front_rule(q: dict) -> dict:
    """全部墙口必须出矿时，用实际的墙前落脚格集描述连续空隙矛盾。"""
    grid = packing.from_contract(q)
    if not grid.wall_points or grid.outside_walls or grid.free_squares:
        raise ValueError("墙前空隙投影需要框内落脚格和具体设施位置")
    return dict(
        kind="L1_plus", static_only=True, w=grid.w, h=grid.h,
        fixture=extract_fixture(q, geometry_only=True),
        shapes=list(rigid_shape_counts(q)), core_cells=0, wall_cells=len(grid.wall_points),
    )


def record_l1_plus_failure(
    library: CutLibrary | None,
    q: dict,
    deadline: float,
    elapsed_s: float,
    stage: str,
    reason: str,
    *,
    depth: int | None = None,
) -> int:
    """求解和拼接共用的回割入口。L1+ 不使用供电桩及局部禁令。"""
    if library is None or monotonic() >= deadline or library.violated_by(q):
        return 0
    source = {"stage": stage, "reason": reason}
    if depth is not None:
        source["depth"] = depth
    before = len(library)
    if reason in ("wall_front_gap", "arith:wall_front_gap"):
        rule = wall_front_rule(q)
        if cold_reverify_rule(rule, timeout_s=max(0, deadline - monotonic())):
            library.publish(rule, dict(engine="CP-SAT", status="INFEASIBLE", mode="packing_fronts"), source)
        return max(0, len(library) - before)
    if reason == "cpsat_l1_plus":
        started = monotonic()
        # 按一次实测装箱耗时给两条消融路径留出尝试量，不占用整轮外层预算。
        demand = packing.demands(q, packing.from_contract(q), rigid_shape_counts(q))
        probes = sum(1 + n.bit_length() for n in demand if n)
        # 自适应标定对毫秒级小题有效。昂贵的原题只把剩余时间中的
        # 一份用于额外提炼，不能因初证慢而让上层停在已否决的分法上。
        optional = max(0.0, deadline - started) / max(1, probes)
        limit = started + min(optional, elapsed_s * 2 * probes)
        if library.record_packing(q, deadline=limit, source=source, confirmed=True):
            return max(0, len(library) - before)
    library.record_infeasible(
        relaxed_contract(q),
        already_proven_relaxed=True,
        prove_fn=prove_l1_plus_infeasible,
        power_scope="relaxed_ignore",
        budget_s=max(0.0, deadline - monotonic()),
        prove_elapsed_s=elapsed_s,
        source=source,
    )
    return max(0, len(library) - before)


def _is_rule_covered_by_arith_fast(rule: dict) -> bool:
    """O(1) 零沙盒分配快判永久割是否已被刚体包络表与 A1..A5/C1..C2/B1 静态算术不等式 100% 覆盖。"""
    w = rule.get("w")
    h = rule.get("h")
    if w is None or h is None:
        return False
    wi, hi = int(w), int(h)
    sh = rule.get("shapes") or (0, 0, 0)
    r0, r1, r2 = int(sh[0]), int(sh[1]), int(sh[2])
    if r0 + r1 + r2 == 0:
        return False
    s_min, s_max = (wi, hi) if wi <= hi else (hi, wi)
    if (r1 > 0 and s_min < 5) or (r2 > 0 and (s_min < 4 or s_max < 6)) or (r0 > 0 and s_min < 3):
        return True
    fix = rule.get("fixture") or {}
    c_area = 81 if fix.get("core") is not None else 0
    r_area = sum(int(rx[2]) * int(rx[3]) for rx in (fix.get("reserves") or []))
    w_eff = wi * hi - c_area - r_area
    body_area = 9 * r0 + 25 * r1 + 24 * r2
    if body_area > w_eff:
        return True
    if not fix.get("walls") and c_area == 0 and r_area == 0:
        from .bare_table import IMPOSSIBLE_ENVELOPES
        envs = IMPOSSIBLE_ENVELOPES.get((r0, r1, r2))
        if envs:
            for mw, mh in envs:
                if (wi <= mw and hi <= mh) or (wi <= mh and hi <= mw):
                    return True
        if s_min < 6 and (r0 + r1 + r2) > (s_max // 3):
            return True
        if s_min < 8 and (r1 + r2) > (s_max // 4):
            return True
        if s_min < 9 and r1 > (s_max // 5):
            return True
        if r1 > (wi // 5) * (hi // 5):
            return True
    if rule.get("kind") == "exact_relaxed":
        if not fix.get("walls") and c_area == 0 and r_area == 0:
            f_tot = sum(int(fr[4]) for fr in (rule.get("face") or []))
            if f_tot > 2 * (wi + hi):
                return True
    if rule.get("kind") == "exact_relaxed" and rule.get("power_scope") == "self_contained":
        m_cnt = sum(int(v) for v in (rule.get("specs") or {}).values())
        if m_cnt > 0 and body_area + 4 * ((m_cnt + 19) // 20) > w_eff:
            return True
    return False


def is_rule_covered_by_static_arith(rule: dict) -> bool:
    """按规则实际提供的条件检查静态筛是否已覆盖。纯装箱规则不带生产条件。"""
    from .bare_table import check_arith_l1_plus_infeasible, is_bare_impossible

    kind = rule.get("kind")
    if kind in ("L1_plus", "L2"):
        return False
    w = rule.get("w")
    h = rule.get("h")
    fix = rule.get("fixture") or {}
    if (
        kind == "L1"
        and w is not None
        and h is not None
        and not fix.get("walls")
        and fix.get("core") is None
        and not fix.get("reserves")
    ):
        sh = rule.get("shapes") or (0, 0, 0)
        if is_bare_impossible((int(sh[0]), int(sh[1]), int(sh[2])), int(w), int(h)):
            return True
    if kind == "exact_relaxed" and rule.get("pinned_segments") is not None:
        return False
    q_sb = _build_sandbox_contract(rule)
    killed, reason = check_arith_l1_plus_infeasible(q_sb, geometry_only=kind == "L1")
    if not killed or not reason:
        return False
    if kind == "L1":
        return True
    # B2_strict / D3_strict / C2_w5_right_pins / D4 depend on pin presence that extra I\I0 passthroughs could add:
    # re-test with dummy extra non-wall passthrough pins on all 4 sides to guarantee 100% Color-Projection monotonicity!
    if any(
        reason.startswith(pfx)
        for pfx in ("B2_strict", "D3_strict", "C2_w5_right_pins", "C2_h5_top_pins", "D4_")
    ):
        bx, by, bw, bh = (int(v) for v in q_sb["框"])
        pins_pad = list(q_sb.get("过界带") or [])
        nid = len(pins_pad)
        has_lw = any(wp["边"] == "左" for wp in (q_sb.get("墙口") or []))
        has_bw = any(wp["边"] == "下" for wp in (q_sb.get("墙口") or []))
        for idx_s, (sd_p, lo_p, hi_p, skip_w) in enumerate(
            (
                ("左", by, by + bh - 1, has_lw),
                ("右", by, by + bh - 1, False),
                ("上", bx, bx + bw - 1, False),
                ("下", bx, bx + bw - 1, has_bw),
            )
        ):
            if not skip_w:
                pins_pad.append(
                    {
                        "id": nid + idx_s,
                        "边": sd_p,
                        "向": "进" if idx_s % 2 == 0 else "出",
                        "货": "__pad__",
                        "速": 20,
                        "段": [lo_p, hi_p],
                        "格": None,
                    }
                )
        q_pad = dict(q_sb, 过界带=pins_pad)
        killed2, _ = check_arith_l1_plus_infeasible(q_pad)
        return bool(killed2)
    return True


def reconstruct_contract_from_rule(rule: dict) -> dict:
    """从一条持久化的永久割在虚拟外邻边沙盒中反向构造标准测试子块契约，供单核冷重解核验完备性。"""
    if rule["kind"] in ("L1_plus", "L2"):
        raise ValueError("投影没有保留完整配方和连线，请用 cold_reverify_rule 重证原投影")
    return _build_sandbox_contract(rule)


def cold_reverify_rule(
    rule: dict,
    *,
    prove_fn: Callable[..., bool] | None = None,
    timeout_s: float | None = None,
) -> bool:
    """单核冷重解核验一条永久割是否为真实 CP-SAT INFEASIBLE。"""
    if rule["kind"] == "L2":
        return (
            sections.prove(rule, timeout_s if timeout_s is not None else float("inf"))
            == "INFEASIBLE"
        )
    if rule["kind"] == "L1_plus":
        return (
            packing.solve(
                packing.from_rule(rule),
                packing.vector(rule),
                float("inf") if timeout_s is None else timeout_s,
            )
            == "INFEASIBLE"
        )
    q = reconstruct_contract_from_rule(rule)
    if rule["kind"] == "L1":
        _, _, w, h = q["框"]
        fix = extract_fixture(q, geometry_only=True)
        st = solve_l1_rigid_pack(
            w, h, rule["shapes"], fixed_obstacle_rects(fix, h=h, w=w), timeout_s
        )
        return st == "INFEASIBLE"
    if prove_fn is None:
        from .leaf import prove_relaxation_infeasible  # type: ignore

        prove_fn = prove_relaxation_infeasible
    eff_timeout = float("inf") if timeout_s is None else float(timeout_s)
    return bool(
        prove_fn(
            q,
            eff_timeout,
            workers=1,
            drop_pin_slots=(rule.get("pinned_segments") is None),
            drop_seam_forbids=True,
        )
    )
