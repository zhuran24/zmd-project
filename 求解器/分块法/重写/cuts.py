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


def _legal_pin_offsets_for_band(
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


def normalize_cut_rule(raw_rule: dict) -> dict:
    """将新旧永久割规则统一归一化为底墙/左下锚定 3 元组 + wall_ore_quota + 真自由面还原格式（100% 零假割）。"""
    rule = copy.deepcopy({k: v for k, v in raw_rule.items() if k != "id"})
    kind = rule.get("kind")
    w = rule.get("w")
    h = rule.get("h")
    fix = dict(rule.get("fixture") or {})
    raw_walls = list(fix.get("walls") or [])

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
        if kind == "L1":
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
        if kind == "L1":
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
    if kind not in ("L1", "exact_relaxed"):
        raise ValueError(f"未知的外部永久割类型: {kind}")

    for dim_key in ("w", "h"):
        dv = rule.get(dim_key)
        if dv is not None and (not _is_pure_int(dv) or int(dv) < 1 or int(dv) > DEFAULT_ROOT_SPAN):
            raise ValueError(f"非法框尺寸 {dim_key}={dv}")

    _validate_fixture_structure(rule.get("fixture"), kind)

    shapes = rule.get("shapes")
    if kind == "L1" or shapes is not None:
        if (
            not isinstance(shapes, list)
            or len(shapes) != 3
            or not all(_is_pure_int(x) and int(x) >= 0 for x in shapes)
        ):
            raise ValueError("外部割 shapes 须为长度 3 的非负整数列表")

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
    norm_cid = canonical_digest(norm_rule)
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


def fixed_obstacle_rects(
    fixture: dict, h: int | None = None
) -> list[tuple[int, int, int, int]]:
    """将局部 fixture 转为给定高度 h 下的块内 2D 刚体障碍矩形列表 (rx, ry, rw, rh)。0 wall_landings！"""
    eff_h = DEFAULT_ROOT_SPAN if h is None else int(h)
    rects: list[tuple[int, int, int, int]] = []
    for we in fixture.get("walls") or []:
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
        "has_forbid_mouths": bool(
            boundary.get("forbid_mouth_cells")
            or boundary.get("forbid_bridge_cells")
            or q.get("禁用格")
        ),
    }


def is_rule_dim_monotone(rule: dict) -> bool:
    """判断永久割规则在框尺寸 (w, h) 缩小方向 qw <= rw, qh <= rh 上是否严格保持无解单调性。"""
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
    broad_win: list[list] | None, narrow_win: list[list] | None
) -> bool:
    if broad_win is None:
        return True
    if narrow_win is None or len(broad_win) != len(narrow_win):
        return False
    used = [False] * len(broad_win)
    for ns, nio, nit, nrt, nlo, nhi in narrow_win:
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


def _fixture_matches_query(
    rule_fix: dict, q_fix: dict, *, geometry_only: bool
) -> bool:
    if geometry_only:
        r_walls = rule_fix.get("walls") or []
        if r_walls and q_fix.get("walls") != r_walls:
            return False
        r_core = rule_fix.get("core")
        if r_core is not None and q_fix.get("core") != r_core:
            return False
        r_res = rule_fix.get("reserves") or []
        if r_res and q_fix.get("reserves") != r_res:
            return False
        return True
    if (
        rule_fix.get("walls") != q_fix.get("walls")
        or rule_fix.get("core") != q_fix.get("core")
        or rule_fix.get("reserves") != q_fix.get("reserves")
    ):
        return False
    if rule_fix.get("wall_ore_quota", [0, 0]) != q_fix.get("wall_ore_quota", [0, 0]):
        return False
    r_fixed_ores = rule_fix.get("fixed_wall_ores")
    if r_fixed_ores is not None:
        return q_fix.get("fixed_wall_ores") == r_fixed_ores
    return True


def _fixture_subsumes_fixture(
    broad_fix: dict, narrow_fix: dict, *, geometry_only: bool
) -> bool:
    if geometry_only:
        b_walls = broad_fix.get("walls") or []
        if b_walls and narrow_fix.get("walls") != b_walls:
            return False
        b_core = broad_fix.get("core")
        if b_core is not None and narrow_fix.get("core") != b_core:
            return False
        b_res = broad_fix.get("reserves") or []
        if b_res and narrow_fix.get("reserves") != b_res:
            return False
        return True
    if (
        broad_fix.get("walls") != narrow_fix.get("walls")
        or broad_fix.get("core") != narrow_fix.get("core")
        or broad_fix.get("reserves") != narrow_fix.get("reserves")
    ):
        return False
    if broad_fix.get("wall_ore_quota", [0, 0]) != narrow_fix.get("wall_ore_quota", [0, 0]):
        return False
    b_fixed_ores = broad_fix.get("fixed_wall_ores")
    if b_fixed_ores is not None:
        return narrow_fix.get("fixed_wall_ores") == b_fixed_ores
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

    if variant_rule["kind"] == "L1":
        q_fix = extract_fixture(q, geometry_only=True)
        if not _fixture_matches_query(
            variant_rule["fixture"], q_fix, geometry_only=True
        ):
            return False
        q_shapes = rigid_shape_counts(q)
        return all(a >= b for a, b in zip(q_shapes, variant_rule["shapes"]))

    if not assumptions_imply_query(variant_rule, q):
        return False
    q_fix = extract_fixture(q, geometry_only=False)
    if not _fixture_matches_query(
        variant_rule["fixture"], q_fix, geometry_only=False
    ):
        return False
    q_specs = {k: int(v) for k, v in (q.get("规格") or {}).items() if int(v) > 0}
    if q_specs != variant_rule.get("specs", {}):
        return False
    if normalize_boxes(q) != variant_rule.get("boxes", []):
        return False
    if extract_face(q) != variant_rule.get("face", []):
        return False
    if variant_rule.get("pinned_segments") is None:
        return True
    q_win = extract_local_pin_Windows(q)
    return _windows_subsumed(variant_rule.get("pinned_segments"), q_win, q)


def rule_subsumes(broad: dict, narrow: dict) -> bool:
    """判断同向宽割 broad 是否完全逻辑蕴含 narrow（用于活跃池反链消冗余）。"""
    if broad.get("kind") != narrow.get("kind"):
        return False
    b_mono = is_rule_dim_monotone(broad)
    for k in ("w", "h"):
        bk, nk = broad.get(k), narrow.get(k)
        if bk is None:
            continue
        if nk is None:
            return False
        if b_mono:
            if int(nk) > int(bk):
                return False
        else:
            if int(nk) != int(bk):
                return False

    if broad["kind"] == "L1":
        if not _fixture_subsumes_fixture(
            broad["fixture"], narrow["fixture"], geometry_only=True
        ):
            return False
        return all(b <= n for b, n in zip(broad["shapes"], narrow["shapes"]))

    if broad["kind"] == "exact_relaxed":
        if (
            not _fixture_subsumes_fixture(
                broad["fixture"], narrow["fixture"], geometry_only=False
            )
            or broad.get("specs") != narrow.get("specs")
            or broad.get("boxes") != narrow.get("boxes")
            or broad.get("face") != narrow.get("face")
        ):
            return False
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
        if not _rule_windows_subsume_rule_windows(
            broad.get("pinned_segments"), narrow.get("pinned_segments")
        ):
            return False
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
    x0, y0, bw_c, bh_c = (int(v) for v in q_chk["框"])
    if is_bare_impossible(rigid_counts(q_chk), bw_c, bh_c):
        return True
    q_eval = q_chk
    if drop_pin_slots and q_chk.get("过界带"):
        q_eval = copy.deepcopy(q_chk)
        for pin in q_eval.get("过界带") or []:
            pin["格"] = None
            sd = str(pin["边"])
            pin["段"] = (
                [y0, y0 + bh_c - 1]
                if sd in ("左", "右")
                else [x0, x0 + bw_c - 1]
            )
    return bool(check_arith_l1_plus_infeasible(q_eval)[0])


def _next_subtest_budget(
    deadline: float, t_prove: float | None
) -> float | None:
    """根据外层 deadline 与实测 CP-SAT 耗时 t_prove 计算下一次消融/MIS 子测试预算（0 硬编码秒数）。"""
    rem = deadline - monotonic()
    if rem <= 0.0:
        return 0.0
    if t_prove is not None and t_prove > 0.0:
        return min(rem, t_prove)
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

    walls: list[dict] = []
    quota_dict: dict[str, int] | None = None
    if nrule["kind"] == "L1":
        for we in walls_list:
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
            + [""] * max(0, len(walls_list) - n_iron - n_src)
        )
        for idx, we in enumerate(walls_list):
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
    ):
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
        self.external_stats: dict[str, int] = {
            "imported": 0,
            "duplicates": 0,
            "rejected": 0,
        }
        self.db: sqlite3.Connection | None = None
        self.rules: dict[str, dict] = {}
        self.evidence_map: dict[str, dict] = {}
        # 二级桶索引: (kind, has_core) -> sum(shapes) -> [(cid, variant_with_id), ...]
        self._buckets: dict[tuple[str, bool], dict[int, list[tuple[str, dict]]]] = (
            defaultdict(lambda: defaultdict(list))
        )
        # exact_relaxed 反链精化子索引: (has_core, total_rigids, specs_sig, n_boxes, n_face) -> [(cid, var), ...]
        self._exact_subbuckets: dict[tuple, list[tuple[str, dict]]] = defaultdict(list)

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
                        raw_id = rec.get("id")
                        norm_cid, norm_rule, ev, _ = validate_external_cut_record(rec)
                    except ValueError:
                        continue
                    if isinstance(raw_id, str):
                        self._known_cut_ids.add(raw_id)
                    self._known_cut_ids.add(norm_cid)
                    if norm_cid not in self.rules:
                        self._index_rule(norm_cid, norm_rule, ev)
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
                for raw_cid, r_txt, ev_txt in self.db.execute(
                    "SELECT id, rule, evidence FROM cuts ORDER BY rowid"
                ):
                    rule = json.loads(r_txt)
                    ev = json.loads(ev_txt)
                    self._validate_evidence(rule, ev)
                    clean_rule = normalize_cut_rule(rule)
                    norm_cid = canonical_digest(clean_rule)
                    self._known_cut_ids.update({str(raw_cid), norm_cid})
                    if norm_cid not in self.rules:
                        self._index_rule(norm_cid, clean_rule, ev)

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

        imported = 0
        duplicates = 0
        rejected = 0
        same_as_local = (
            self.jsonl_path is not None and self.jsonl_path.resolve() == key_path
        )

        for rec in rows:
            raw_id = rec.get("id")
            if isinstance(raw_id, str) and raw_id in self._known_cut_ids:
                if target == self.shared_jsonl_path:
                    self._shared_exported_ids.add(raw_id)
                duplicates += 1
                self.external_stats["duplicates"] += 1
                continue

            try:
                cid, clean_rule, ev, src_dict = validate_external_cut_record(rec)
            except ValueError:
                rejected += 1
                self.external_stats["rejected"] += 1
                continue

            if isinstance(raw_id, str):
                self._known_cut_ids.add(raw_id)
            self._known_cut_ids.add(cid)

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
                    append_jsonl_durable(self.jsonl_path, rec_payload)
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
                if self.db is not None:
                    with self.db:
                        self.db.execute(
                            "INSERT OR IGNORE INTO cuts(id, kind, rule, evidence, source) VALUES(?,?,?,?,?)",
                            (
                                cid,
                                clean_rule["kind"],
                                json.dumps(clean_rule, ensure_ascii=False, sort_keys=True),
                                json.dumps(ev, ensure_ascii=False, sort_keys=True),
                                json.dumps(src_dict, ensure_ascii=False, sort_keys=True),
                            ),
                        )
            self._index_rule(cid, clean_rule, ev)
            imported += 1
            self.external_stats["imported"] += 1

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

    def active_variants(self) -> list[tuple[str, dict]]:
        out: list[tuple[str, dict]] = []
        for (_, _), by_tot in self._buckets.items():
            for _, bucket_list in by_tot.items():
                out.extend(bucket_list)
        return out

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
        if rule.get("kind") not in ("L1", "exact_relaxed"):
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

    def _index_rule(self, cid: str, rule: dict, evidence: dict) -> None:
        self.rules[cid] = rule
        self.evidence_map[cid] = evidence
        kind = str(rule["kind"])
        has_core = rule["fixture"].get("core") is not None
        total_rigids = self._rule_total_rigids(rule)
        top_group = self._buckets[(kind, has_core)]

        for var in variants(rule):
            var_with_id = dict(var, id=cid)
            if kind == "exact_relaxed":
                skey = self._exact_subbucket_key(var_with_id, has_core, total_rigids)
                sub_list = self._exact_subbuckets[skey]
                if any(rule_subsumes(existing, var_with_id) for _, existing in sub_list):
                    continue
                evicted_objs = {
                    id(ex)
                    for _, ex in sub_list
                    if rule_subsumes(var_with_id, ex)
                }
                if evicted_objs:
                    self._exact_subbuckets[skey] = [
                        (eid, ex) for eid, ex in sub_list if id(ex) not in evicted_objs
                    ]
                    top_group[total_rigids] = [
                        (eid, ex)
                        for eid, ex in top_group[total_rigids]
                        if id(ex) not in evicted_objs
                    ]
                self._exact_subbuckets[skey].append((cid, var_with_id))
                top_group[total_rigids].append((cid, var_with_id))
            else:
                # kind == "L1": 无核心 L1 割亦可蕴含含核心 L1 割
                check_core_flags = (True, False) if has_core else (False,)
                dominated = False
                for c_flag in check_core_flags:
                    grp = self._buckets.get(("L1", c_flag), {})
                    for tot, b_list in grp.items():
                        if tot <= total_rigids:
                            if any(
                                rule_subsumes(existing, var_with_id)
                                for _, existing in b_list
                            ):
                                dominated = True
                                break
                    if dominated:
                        break
                if dominated:
                    continue
                evict_core_flags = (True,) if has_core else (False, True)
                for c_flag in evict_core_flags:
                    grp = self._buckets.get(("L1", c_flag))
                    if not grp:
                        continue
                    for tot in list(grp.keys()):
                        if tot >= total_rigids:
                            grp[tot] = [
                                (eid, ex)
                                for eid, ex in grp[tot]
                                if not rule_subsumes(var_with_id, ex)
                            ]
                top_group[total_rigids].append((cid, var_with_id))

    def publish(self, rule: dict, evidence: dict, source: dict | None = None) -> str:
        """经完备性门禁核验与归一化后发布一条永久宽割，返回 cut_id。"""
        self._validate_evidence(rule, evidence)
        clean_rule = normalize_cut_rule(rule)
        cid = canonical_digest(clean_rule)
        self._known_cut_ids.add(cid)
        if cid in self.rules:
            return cid
        src = dict(source or {}, engine="CP-SAT")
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
            append_jsonl_durable(self.jsonl_path, record_doc)
        if self.shared_jsonl_path is not None and cid not in self._shared_exported_ids:
            same_file = (
                self.jsonl_path is not None
                and self.jsonl_path.resolve() == self.shared_jsonl_path.resolve()
            )
            if not same_file:
                append_jsonl_durable(self.shared_jsonl_path, record_doc)
            self._shared_exported_ids.add(cid)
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
        if self.log_stderr:
            print(
                f"[solver] cut+1 id={cid[:10]} kind={clean_rule['kind']} "
                f"size={clean_rule.get('w')}x{clean_rule.get('h')} "
                f"mode={evidence.get('mode', 'cp')} total={len(self.rules)} pid={os.getpid()}",
                file=sys.stderr,
                flush=True,
            )
        return cid

    def violated_by(self, q: dict) -> list[dict]:
        """利用 (kind, has_core) -> sum(shapes) 二级桶索引极速返回候选子块 q 命中的活跃宽割变体列表。"""
        if self.shared_jsonl_path is not None:
            self.import_external_cuts(self.shared_jsonl_path, force=False)
        q_core = extract_local_core(q)
        er_has_core = q_core is not None
        l1_has_core = q_core is not None and q_core.get("rel_pos") is not None
        q_total_rigids = int(sum(rigid_shape_counts(q)))

        hits: list[dict] = []
        seen_ids: set[str] = set()

        # 1. exact_relaxed 精确查同刚体总数桶
        exact_bucket = self._buckets.get(("exact_relaxed", er_has_core), {}).get(
            q_total_rigids, ()
        )
        for cid, var in exact_bucket:
            if cid in seen_ids:
                continue
            if rule_matches_contract(var, q):
                seen_ids.add(cid)
                hits.append(var)

        # 2. L1 仅查 <= q_total_rigids 各桶（含核查询同时查 ("L1", True) 与无核通配 ("L1", False) 桶）
        l1_core_keys = (True, False) if l1_has_core else (False,)
        for c_flag in l1_core_keys:
            l1_group = self._buckets.get(("L1", c_flag), {})
            for tot, b_list in l1_group.items():
                if tot > q_total_rigids:
                    continue
                for cid, var in b_list:
                    if cid in seen_ids:
                        continue
                    if rule_matches_contract(var, q):
                        seen_ids.add(cid)
                        hits.append(var)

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
        w_ablated = False
        h_ablated = False

        # 三步消融格 ①：单轴消宽测 (W_sb, h_0)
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
        else:
            w_ablated = True

        # 三步消融格 ②：绝不早退，独立单轴消高测 (w_0, H_sb)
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

    def record_infeasible(
        self,
        q: dict,
        *,
        already_proven_relaxed: bool = False,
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

        if power_scope == "relaxed_ignore":
            clean_proven = (
                already_proven_relaxed
                and not asm["has_forbid_mouths"]
                and not asm.get("has_forbid_bridges", False)
                and not asm["has_fixed_poles"]
                and not asm["has_forbidden_poles"]
                and asm["power_mode"] == "relaxed_ignore"
            )
        else:
            clean_proven = (
                already_proven_relaxed
                and not asm["has_forbid_mouths"]
                and not asm.get("has_forbid_bridges", False)
                and not asm["has_fixed_poles"]
                and not asm["has_forbidden_poles"]
                and asm["power_mode"] == power_scope
            )
        if not clean_proven:
            if prove_fn is None:
                return None
            sub_b = _next_subtest_budget(deadline, t_prove)
            if sub_b is None or sub_b <= 0.0:
                return None
            q_prove = copy.deepcopy(q)
            q_prove["供电"] = {
                "mode": power_scope,
                "fixed_poles": [],
                "forbidden_poles": [],
            }
            t0 = monotonic()
            if not prove_fn(
                q_prove, sub_b, workers=1, drop_pin_slots=False, drop_seam_forbids=True
            ):
                return None
            dt = monotonic() - t0
            if dt > 0.0 and not _is_zero_cost_arith_kill(q_prove, drop_pin_slots=False):
                t_prove = dt if t_prove is None else max(t_prove, dt)

        # 先检查是否 L1 刚体装箱本身即无解（若是，直接提炼更宽的 L1 MIS + 三步消融割）
        rem_l1 = _next_subtest_budget(deadline, t_prove)
        if rem_l1 is not None and rem_l1 > 0.0:
            st_l1, l1_rule = self.l1_screen(
                q,
                budget_s=rem_l1,
                ablate=True,
                prove_elapsed_s=t_prove,
                source=source,
            )
            if st_l1 == "INFEASIBLE" and l1_rule is not None:
                return l1_rule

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
            {
                "engine": "CP-SAT",
                "status": "INFEASIBLE",
                "mode": f"exact_{power_scope}_baseline",
                "pinned": pin_windows is not None,
            },
            source,
        )
        best_rule = dict(self.rules[cid], id=cid)

        # 消融 0：若原契约是固定混合矿种，测自由 "墙口配额" 亦证死时升级为不带 fixed_wall_ores 的通用配额宽割
        if "fixed_wall_ores" in best_rule["fixture"] and prove_fn is not None:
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
                        {
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": f"exact_{power_scope}_quota_ablated",
                            "pinned": best_rule.get("pinned_segments") is not None,
                        },
                        source,
                    )
                    best_rule = dict(self.rules[cid_q], id=cid_q)

        # 消融 1：若有真受限窄段或钉格，测试整边自由落位（pinned_segments -> None）
        if (
            best_rule.get("pinned_segments") is not None
            and prove_fn is not None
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
                        {
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": "exact_relaxed_full_face_ablated",
                            "pinned": False,
                        },
                        source,
                    )
                    best_rule = dict(self.rules[cid2], id=cid2)

        # 消融 2：当满足单调充要条件 is_rule_dim_monotone 时，在虚拟外邻边沙盒内执行统一三步轴消融格
        cand_base = {k: v for k, v in best_rule.items() if k != "id"}
        if prove_fn is not None and is_rule_dim_monotone(cand_base):
            rw_root, rh_root = root_dims(q)
            w_sb, h_sb = int(rw_root), int(rh_root)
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

            # ① 单轴消宽测 (W_sb, h_0)
            if w < w_sb:
                sub_b = _next_subtest_budget(deadline, t_prove)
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
                            {
                                "engine": "CP-SAT",
                                "status": "INFEASIBLE",
                                "mode": "exact_relaxed_ablate_w",
                                "tested_size": [w_sb, h],
                            },
                            source,
                        )
                        best_rule = dict(self.rules[cid_w], id=cid_w)
                        w_ablated = True
            else:
                w_ablated = True

            # ② 绝不早退，独立单轴消高测 (w_0, H_sb)
            if h < h_sb:
                sub_b = _next_subtest_budget(deadline, t_prove)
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
                            {
                                "engine": "CP-SAT",
                                "status": "INFEASIBLE",
                                "mode": "exact_relaxed_ablate_h",
                                "tested_size": [w, h_sb],
                            },
                            source,
                        )
                        if not (w < w_sb and w_ablated):
                            best_rule = dict(self.rules[cid_h], id=cid_h)
                        h_ablated = True
            else:
                h_ablated = True

            # ③ 唯有 R_w 与 R_h 双双证死时，再跑双轴联合 (W_sb, H_sb)，严格 INFEASIBLE 才发双 None
            if w_ablated and h_ablated:
                if w == w_sb and h == h_sb:
                    joint_infeas = True
                else:
                    sub_b = _next_subtest_budget(deadline, t_prove)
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
                        {
                            "engine": "CP-SAT",
                            "status": "INFEASIBLE",
                            "mode": "exact_relaxed_ablate_wh",
                            "tested_size": [w_sb, h_sb],
                        },
                        source,
                    )
                    best_rule = dict(self.rules[cid_wh], id=cid_wh)

        return best_rule


def reconstruct_contract_from_rule(rule: dict) -> dict:
    """从一条持久化的永久割在虚拟外邻边沙盒中反向构造标准测试子块契约，供单核冷重解核验完备性。"""
    return _build_sandbox_contract(rule)


def cold_reverify_rule(
    rule: dict,
    *,
    prove_fn: Callable[..., bool] | None = None,
    timeout_s: float | None = None,
) -> bool:
    """单核冷重解核验一条永久割是否为真实 CP-SAT INFEASIBLE。"""
    q = reconstruct_contract_from_rule(rule)
    if rule["kind"] == "L1":
        _, _, w, h = q["框"]
        fix = extract_fixture(q, geometry_only=True)
        st = solve_l1_rigid_pack(
            w, h, rule["shapes"], fixed_obstacle_rects(fix, h=h), timeout_s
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
