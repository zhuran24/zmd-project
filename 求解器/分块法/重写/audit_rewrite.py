"""重写包独立完备性冷核与零耦合脱敏门禁（Gate 2）。

用法：
  ./求解器/分块法/重写/运行 taskset -c 0 python3 -B -m 重写.audit_rewrite \
      --runs-root "$HOME/zmd-work/runs/分块重写" \
      --out "$HOME/zmd-work/runs/分块重写/cold_audit.json"
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import ast
from collections import Counter, defaultdict, deque
import copy
from hashlib import sha256
import json
import os
from pathlib import Path
from random import Random
import re
import sqlite3
from time import monotonic, time
from typing import Any

from . import accept, bare_table, cuts, leaf, parallel, sections, spec

REWRITE_DIR = Path(__file__).resolve().parent
SOLVER_DIR = REWRITE_DIR.parent
REPO_ROOT = SOLVER_DIR.parents[1]

TRANS_KINDS: frozenset[str] = frozenset(
    {"传送带", "桥接器", "分流器", "汇流器", "物品准入口"}
)
DIRS_4: tuple[tuple[str, int, int], ...] = (
    ("右", 1, 0),
    ("下", 0, 1),
    ("上", 0, -1),
    ("左", -1, 0),
)
STEP_MAP: dict[str, tuple[int, int]] = {
    "上": (0, -1),
    "下": (0, 1),
    "左": (-1, 0),
    "右": (1, 0),
}
OPP_MAP: dict[str, str] = {"上": "下", "下": "上", "左": "右", "右": "左"}


def legacy_digest(obj: Any) -> str:
    """与历史前十四代冷核一致的 JSON SHA-256 指纹。"""
    return sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _sanitize_path_str(p: Path) -> str:
    home = Path.home().resolve()
    rp = p.resolve()
    if rp.is_relative_to(REPO_ROOT):
        return str(rp.relative_to(REPO_ROOT))
    if rp.is_relative_to(home):
        return "$HOME/" + str(rp.relative_to(home))
    return p.name


def load_historical_6901(
    legacy_runs_root: Path,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """加载并去重核对前十四代全量 6,901 份历史正例契约，转为统一全局坐标契约。"""
    formal14 = legacy_runs_root / "正式五档"
    gate_file = formal14 / "门槛正例.json"
    if not gate_file.is_file():
        gate_file = legacy_runs_root / "门槛正例.json"
    if not gate_file.is_file():
        raise FileNotFoundError(f"未找到历史冻结正例文件: {_sanitize_path_str(gate_file)}")

    raw_frozen = json.loads(gate_file.read_text(encoding="utf-8"))
    frozen_1_to_13: dict[str, dict[str, Any]] = {
        legacy_digest(q): q for q in raw_frozen
    }
    if len(frozen_1_to_13) != 6565:
        raise AssertionError(
            f"前十三代冻结正例去重数应为 6565，实得 {len(frozen_1_to_13)}"
        )

    # 扫描第 12/13/14 代见证文件以识别借用了外部供电桩 (--outside) 的历史正例
    borrowed_pole_digests: set[str] = set()
    runs_parent = legacy_runs_root.parent
    for gen_name in ("分块迭代-动态二分", "分块迭代-宽避二分", legacy_runs_root.name):
        g_dir = runs_parent / gen_name
        if not g_dir.is_dir():
            continue
        for wit_path in g_dir.rglob("见证.json"):
            c_path = wit_path.with_name("合同.json")
            if not c_path.is_file():
                continue
            try:
                rec = json.loads(c_path.read_text(encoding="utf-8"))
                q_raw = rec.get("q", rec)
                wit = json.loads(wit_path.read_text(encoding="utf-8"))
                if wit.get("现有桩"):
                    borrowed_pole_digests.add(legacy_digest(q_raw))
            except Exception:
                continue

    gen14_pos: dict[str, dict[str, Any]] = {}
    for sub_root in (formal14, legacy_runs_root / "单测实物"):
        if not sub_root.is_dir():
            continue
        for marker in ("sealed.json", "封口.json"):
            for f_seal in sorted(sub_root.rglob(marker)):
                c_path = f_seal.with_name("合同.json")
                if not c_path.is_file():
                    continue
                rec = json.loads(c_path.read_text(encoding="utf-8"))
                q_raw = rec.get("q", rec)
                gen14_pos[legacy_digest(q_raw)] = q_raw

    union_raw = dict(frozen_1_to_13)
    union_raw.update(gen14_pos)
    new_14_count = len(set(gen14_pos) - set(frozen_1_to_13))
    if new_14_count != 336 or len(union_raw) != 6901:
        raise AssertionError(
            f"历史正例并集计数异常: frozen={len(frozen_1_to_13)}, "
            f"gen14_new={new_14_count}, union={len(union_raw)} (预期 6565 + 336 = 6901)"
        )

    converted: dict[str, dict[str, Any]] = {}
    for dig, p_old in union_raw.items():
        pmode = (
            "relaxed_shared_pool"
            if dig in borrowed_pole_digests
            else "self_contained"
        )
        converted[dig] = spec.from_legacy_contract(
            p_old,
            direct_mode="out_only",
            allow_boundary_bridge=False,
            power_mode=pmode,
        )

    meta = {
        "frozen_gen1_to_13": len(frozen_1_to_13),
        "new_gen14": new_14_count,
        "historical_union_total": len(converted),
        "borrowed_outer_pole_contracts": len(
            borrowed_pole_digests & set(union_raw)
        ),
    }
    return converted, meta


def build_and_verify_8_unlocked_categories() -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """构造并用 solve_leaf 实解核验 8 类新解锁真规则正例（共 12 份具体契约）。"""

    def make_q(
        frame: list[int],
        specs_map: dict[str, int],
        pins: list[dict[str, Any]],
        *,
        boxes: list[dict[str, Any]] | None = None,
        walls: list[dict[str, Any]] | None = None,
        core: dict[str, Any] | None = None,
        empty: list[list[int]] | None = None,
        power_mode: str = "relaxed_shared_pool",
        fixed_poles: list[list[int]] | None = None,
        direct_mode: str = "both",
        allow_boundary_bridge: bool = True,
        allow_product_merge: bool = False,
        half_leaf_three_way: bool = True,
        forbid_mouth_cells: list[list[Any]] | None = None,
    ) -> dict[str, Any]:
        raw: dict[str, Any] = {
            "根框": [70, 70],
            "框": frame,
            "规格": specs_map,
            "成品箱": boxes or [],
            "墙口": walls or [],
            "空地": empty or [],
            "过界带": pins,
            "供电": {
                "mode": power_mode,
                "fixed_poles": fixed_poles or [],
                "forbidden_poles": [],
            },
            "边界规则": {
                "direct_mode": direct_mode,
                "allow_boundary_bridge": allow_boundary_bridge,
                "allow_product_merge": allow_product_merge,
                "half_leaf_three_way": half_leaf_three_way,
                "forbid_mouth_cells": forbid_mouth_cells or [],
            },
        }
        if core is not None:
            raw["核心"] = core
        return spec.normalize_contract(raw)

    cases: list[tuple[str, str, dict[str, Any], Any]] = [
        (
            "cat1_3x3_dual_direct_outer_pole",
            "① 3×3 机入 3×3 紧框（双侧顶线+外共享桩）",
            make_q(
                [20, 20, 3, 3],
                {"炼蓝铁块": 1},
                [
                    {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [20, 22], "格": None},
                    {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [20, 22], "格": None},
                ],
                power_mode="relaxed_shared_pool",
                direct_mode="both",
            ),
            lambda wit, chk: chk["运输格"] == 0 and all(p["非运输顶线"] for p in wit.pins),
        ),
        (
            "cat2_straddling_2x2_shared_pole",
            "② 骑分界线 2×2 共享桩",
            make_q(
                [20, 20, 4, 3],
                {"炼蓝铁块": 1},
                [
                    {"id": 0, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [21, 22], "格": 21},
                    {"id": 1, "边": "右", "向": "出", "货": "蓝铁块", "速": 20, "段": [20, 22], "格": None},
                ],
                power_mode="fixed_shared",
                fixed_poles=[[19, 19]],
                direct_mode="both",
                forbid_mouth_cells=[[20, 20, "左"], [20, 21, "左"], [20, 22, "左"]],
            ),
            lambda wit, chk: (19, 19) in wit.poles and (20, 20) in wit.occupied_cells,
        ),
        (
            "cat3_w1_left_wall_direct_strip",
            "③ w=1 左墙口直出窄条",
            make_q(
                [0, 15, 1, 3],
                {},
                [{"id": 0, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [15, 17], "格": None}],
                walls=[{"边": "左", "起": 15, "矿": "蓝铁矿"}],
                power_mode="self_contained",
                direct_mode="both",
            ),
            lambda wit, chk: chk["运输格"] == 0 and wit.pins[0]["口坐标"] == 16,
        ),
        (
            "cat4_y0_top_wall_core_gap0",
            "④ Y=0 贴上墙核心（取货轴=左右, gap=0 跨缝直出直收）",
            make_q(
                [20, 0, 9, 9],
                {},
                [
                    {"id": 0, "边": "左", "向": "出", "货": "源矿", "速": 20, "段": [0, 8], "格": None},
                    {"id": 1, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [0, 8], "格": None},
                    {"id": 2, "边": "下", "向": "进", "货": "高容谷地电池", "速": 4, "段": [20, 28], "格": None},
                ],
                core={
                    "左上": [20, 0],
                    "取货轴": "左右",
                    "出矿": [{"边": "左", "矿": "源矿", "数": 1}, {"边": "右", "矿": "蓝铁矿", "数": 1}],
                    "收货": [{"货": "高容谷地电池", "速": 4, "数": 1}],
                },
                power_mode="self_contained",
                direct_mode="both",
            ),
            lambda wit, chk: chk["运输格"] == 0,
        ),
        (
            "cat5_x61_right_wall_core_gap0",
            "⑤ X=61 贴右墙核心（取货轴=上下, gap=0 跨缝直出直收）",
            make_q(
                [61, 20, 9, 9],
                {},
                [
                    {"id": 0, "边": "上", "向": "出", "货": "源矿", "速": 20, "段": [61, 69], "格": None},
                    {"id": 1, "边": "下", "向": "出", "货": "蓝铁矿", "速": 20, "段": [61, 69], "格": None},
                    {"id": 2, "边": "左", "向": "进", "货": "精选荞愈胶囊", "速": 4, "段": [20, 28], "格": None},
                ],
                core={
                    "左上": [61, 20],
                    "取货轴": "上下",
                    "出矿": [{"边": "上", "矿": "源矿", "数": 1}, {"边": "下", "矿": "蓝铁矿", "数": 1}],
                    "收货": [{"货": "精选荞愈胶囊", "速": 4, "数": 1}],
                },
                power_mode="self_contained",
                direct_mode="both",
            ),
            lambda wit, chk: chk["运输格"] == 0,
        ),
        (
            "cat6_wireless_storage_box_product_merger",
            "⑥ 3×3 专用无线协议储存箱 + 汇流器成品合流",
            make_q(
                [20, 20, 7, 7],
                {},
                [
                    {"id": 0, "边": "左", "向": "进", "货": "高容谷地电池", "速": 4, "段": [20, 26], "格": None},
                    {"id": 1, "边": "左", "向": "进", "货": "高容谷地电池", "速": 4, "段": [20, 26], "格": None},
                    {"id": 2, "边": "左", "向": "进", "货": "高容谷地电池", "速": 4, "段": [20, 26], "格": None},
                ],
                boxes=[{"品": "高容谷地电池", "带": [("高容谷地电池", 12)]}],
                power_mode="self_contained",
                allow_product_merge=True,
            ),
            lambda wit, chk: (
                any(u["种类"][0] == "协议储存箱" for u in wit.manifest["施工"])
                and any(u["种类"][0] == "汇流器" for u in wit.manifest["施工"])
            ),
        ),
        (
            "cat7a_blocked_half_plant_single_port_splitter",
            "⑦a 出货面受阻 5×5 砂叶半圈种植（[10,10,5,7] + 空地 [[10,15,4,2]] 走单口 [20] + 1×1 分流器）",
            make_q(
                [10, 10, 5, 7],
                {"砂叶半圈种植": 1},
                [
                    {"id": 0, "边": "上", "向": "进", "货": "砂叶种子", "速": 20, "段": [10, 14], "格": None},
                    {"id": 1, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [15, 16], "格": None},
                    {"id": 2, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [15, 16], "格": None},
                ],
                empty=[[10, 15, 4, 2]],
                power_mode="relaxed_ignore",
                direct_mode="both",
            ),
            lambda wit, chk: any(u["种类"][0] == "分流器" for u in wit.manifest["施工"]),
        ),
        (
            "cat7b_blocked_half_crusher_dual_port_splitter",
            "⑦b 出货面受阻 3×3 砂叶半载粉碎（[10,10,3,5] + 空地 [[10,13,1,2]] 走双口 [20,10] + 1×1 分流器）",
            make_q(
                [10, 10, 3, 5],
                {"砂叶半载粉碎": 1},
                [
                    {"id": 0, "边": "上", "向": "进", "货": "砂叶", "速": 10, "段": [10, 12], "格": None},
                    {"id": 1, "边": "右", "向": "出", "货": "砂叶粉末", "速": 10, "段": [13, 14], "格": None},
                    {"id": 2, "边": "右", "向": "出", "货": "砂叶粉末", "速": 10, "段": [13, 14], "格": None},
                    {"id": 3, "边": "下", "向": "出", "货": "砂叶粉末", "速": 10, "段": [11, 12], "格": None},
                ],
                empty=[[10, 13, 1, 2]],
                power_mode="relaxed_ignore",
                direct_mode="both",
                half_leaf_three_way=True,
            ),
            lambda wit, chk: any(u["种类"][0] == "分流器" for u in wit.manifest["施工"]),
        ),
    ]

    for dmode in ("out_only", "none"):
        cases.append(
            (
                f"cat8a_1x1_boundary_splitter_{dmode}",
                f"⑧a [10,10,1,1] 边界单格分流器块 (direct_mode={dmode})",
                make_q(
                    [10, 10, 1, 1],
                    {},
                    [
                        {"id": 0, "边": "左", "向": "进", "货": "砂叶", "速": 20, "段": [10, 10], "格": 10},
                        {"id": 1, "边": "上", "向": "出", "货": "砂叶", "速": 10, "段": [10, 10], "格": 10},
                        {"id": 2, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [10, 10], "格": 10},
                    ],
                    power_mode="relaxed_ignore",
                    direct_mode=dmode,
                ),
                lambda wit, chk: any(u["种类"][0] == "分流器" for u in wit.manifest["施工"]),
            )
        )
        cases.append(
            (
                f"cat8b_1x3_boundary_dual_axis_bridge_{dmode}",
                f"⑧b [10,10,1,3] 1×L 边界双轴桥接器走廊块 (direct_mode={dmode})",
                make_q(
                    [10, 10, 1, 3],
                    {},
                    [
                        {"id": 0, "边": "上", "向": "进", "货": "源矿", "速": 20, "段": [10, 10], "格": 10},
                        {"id": 1, "边": "下", "向": "出", "货": "源矿", "速": 20, "段": [10, 10], "格": 10},
                        {"id": 2, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [10, 10], "格": 10},
                        {"id": 3, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [10, 10], "格": 10},
                        {"id": 4, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                        {"id": 5, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [11, 11], "格": 11},
                        {"id": 6, "边": "左", "向": "进", "货": "蓝铁矿", "速": 20, "段": [12, 12], "格": 12},
                        {"id": 7, "边": "右", "向": "出", "货": "蓝铁矿", "速": 20, "段": [12, 12], "格": 12},
                    ],
                    power_mode="relaxed_ignore",
                    direct_mode=dmode,
                    allow_boundary_bridge=True,
                ),
                lambda wit, chk: sum(1 for u in wit.manifest["施工"] if u["种类"][0] == "桥接器") == 3,
            )
        )

    out_contracts: dict[str, dict[str, Any]] = {}
    details: list[dict[str, Any]] = []
    for key, label, q_obj, pred in cases:
        spec.validate_subblock_contract(q_obj)
        t0 = monotonic()
        res = leaf.solve_leaf(q_obj, budget_s=10.0, max_witnesses=1, workers=1)
        elapsed = round(monotonic() - t0, 4)
        if res.status != "FEASIBLE" or not res.witnesses:
            raise AssertionError(f"新解锁真规则正例 {key} ({label}) 求解失败: {res.status}")
        wit = res.witnesses[0]
        chk = leaf.verify_leaf_contract_in_memory(q_obj, wit)
        if not chk.get("通过") or not pred(wit, chk):
            raise AssertionError(f"新解锁真规则正例 {key} 内存见证校验未过: {chk}")
        if leaf.prove_relaxation_infeasible(q_obj, budget_s=4.0, workers=1):
            raise AssertionError(f"新解锁真规则正例 {key} 被 prove_relaxation_infeasible 误判无解!")
        out_contracts[key] = q_obj
        details.append(
            {
                "key": key,
                "label": label,
                "frame": q_obj["框"],
                "status": res.status,
                "elapsed_s": elapsed,
                "occupied_cells": chk["占用格"],
                "transport_cells": chk["运输格"],
                "relaxation_false_kill": False,
            }
        )
    return out_contracts, details


def _is_excluded_subpath(path: Path, runs_root: Path) -> bool:
    rel_parts = path.relative_to(runs_root).parts
    if not rel_parts:
        return False
    return rel_parts[0] in {"tmp", "bw_tmp", "bw_worktree", "audit_lab", "build", "gate1", "lower_build", "lower_run", "lower_indep", "lower_indep_build"}


def collect_new_benchmark_positives(runs_root: Path) -> dict[str, dict[str, Any]]:
    """收集本次基准实测落盘的全部新正例契约（与清单.json 成对的契约.json）。"""
    found: dict[str, dict[str, Any]] = {}
    for c_path in sorted(runs_root.rglob("契约.json")):
        if _is_excluded_subpath(c_path, runs_root):
            continue
        m_path = c_path.with_name("清单.json")
        if not m_path.is_file():
            continue
        q_raw = json.loads(c_path.read_text(encoding="utf-8"))
        qn = spec.normalize_contract(q_raw)
        dig = cuts.canonical_digest(qn)
        found[dig] = qn
    return found


def collect_all_permanent_cuts(
    runs_root: Path,
) -> tuple[cuts.CutLibrary, dict[str, Any], list[tuple[str, dict[str, Any]]]]:
    """汇总 runs_root 下全部 cuts.jsonl / cuts.sqlite 永久割，审计血统并构建统一割库。"""
    unified = cuts.CutLibrary()
    cut_files: list[str] = []
    raw_records_total = 0
    heuristic_cuts = 0
    unknown_timeout_cuts = 0
    non_static_cuts = 0
    digest_mismatch_cuts = 0
    by_kind: Counter[str] = Counter()
    by_power_scope: Counter[str] = Counter()
    def collect(record: dict) -> None:
        nonlocal raw_records_total, heuristic_cuts, unknown_timeout_cuts, non_static_cuts
        nonlocal digest_mismatch_cuts
        raw_records_total += 1
        rule = record.get("rule") or {}
        ev = record.get("evidence") or {}
        src = record.get("source") or {}
        if (
            ev.get("engine") != "CP-SAT"
            or src.get("engine", "CP-SAT") != "CP-SAT"
            or "摆块" in str(src)
        ):
            heuristic_cuts += 1
        if ev.get("status") != "INFEASIBLE":
            unknown_timeout_cuts += 1
        if rule.get("static_only") is not True:
            non_static_cuts += 1
        try:
            unified.restore_record(record)
        except ValueError:
            digest_mismatch_cuts += 1

    for jl_path in sorted(runs_root.rglob("cuts.jsonl")):
        if _is_excluded_subpath(jl_path, runs_root):
            continue
        cut_files.append(_sanitize_path_str(jl_path))
        for rec in cuts.load_jsonl_resilient(jl_path, repair_torn_tail=False):
            collect(rec)

    for db_path in sorted(runs_root.rglob("*.sqlite")):
        if _is_excluded_subpath(db_path, runs_root):
            continue
        cut_files.append(_sanitize_path_str(db_path))
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "cuts" not in tables:
                continue
            for row in conn.execute(
                "SELECT id, rule, evidence, source FROM cuts ORDER BY rowid"
            ):
                collect(cuts.sqlite_cut_record(row))
        finally:
            conn.close()

    for rule in unified.rules.values():
        by_kind[str(rule.get("kind", "unknown"))] += 1
        by_power_scope[str(rule.get("power_scope", "L1_universal"))] += 1

    if heuristic_cuts != 0 or unknown_timeout_cuts != 0 or non_static_cuts != 0 or digest_mismatch_cuts != 0:
        raise AssertionError(
            f"永久割血统门禁违规: heuristic={heuristic_cuts}, "
            f"unknown_timeout={unknown_timeout_cuts}, non_static={non_static_cuts}, "
            f"digest_mismatch={digest_mismatch_cuts}"
        )

    lineage = {
        "cut_files_scanned": len(cut_files),
        "cut_files": cut_files,
        "raw_records_total": raw_records_total,
        "unique_rules_total": len(unified.rules),
        "superseded_cuts": len(unified.superseded_ids),
        "active_variants_with_transpose": len(unified.active_variants()),
        "by_kind": dict(by_kind),
        "by_power_scope": dict(by_power_scope),
        "heuristic_cuts": heuristic_cuts,
        "unknown_timeout_cuts": unknown_timeout_cuts,
        "non_static_cuts": non_static_cuts,
        "digest_mismatch_cuts": digest_mismatch_cuts,
    }
    return unified, lineage, sorted(unified.rules.items())


def scan_positives_zero_false_kill(
    groups: list[tuple[str, dict[str, dict[str, Any]]]],
    unified_lib: cuts.CutLibrary,
) -> dict[str, Any]:
    """用 bare_table.is_bare_impossible、CutLibrary.l1_screen 与全部新永久割（含对角转置）逐一扫描全部正例。"""
    probe_lib = cuts.CutLibrary()
    false_kills: list[dict[str, Any]] = []
    per_group_stats: dict[str, Any] = {}
    total_scanned = 0

    for group_name, cmap in groups:
        t0 = monotonic()
        bare_hits = 0
        l1_hits = 0
        cut_hits = 0
        l1_retries = 0
        for key, q in cmap.items():
            total_scanned += 1
            arith_bad, _ = bare_table.check_arith_l1_plus_infeasible(q)
            if bare_table.is_bare_impossible(q) or arith_bad:
                bare_hits += 1
                false_kills.append({"group": group_name, "key": key, "gate": "bare_or_arith_l1_plus"})
                continue

            st_l1, _ = probe_lib.l1_screen(q, budget_s=0.15, ablate=False)
            if st_l1 == "UNKNOWN":
                l1_retries += 1
                for retry_s in (2.0, 12.0):
                    _, _, w, h = (int(v) for v in q["框"])
                    fix = cuts.extract_fixture(q, geometry_only=True)
                    st_l1 = cuts.solve_l1_rigid_pack(
                        w, h, cuts.rigid_shape_counts(q), cuts.fixed_obstacle_rects(fix, h=h), retry_s
                    )
                    if st_l1 != "UNKNOWN":
                        break
            if st_l1 == "INFEASIBLE":
                l1_hits += 1
                false_kills.append({"group": group_name, "key": key, "gate": "l1_screen"})
                continue

            viol = unified_lib.violated_by(q)
            if viol:
                cut_hits += 1
                false_kills.append(
                    {
                        "group": group_name,
                        "key": key,
                        "gate": "permanent_cuts",
                        "matched_cut_id": viol[0].get("id"),
                    }
                )

        per_group_stats[group_name] = {
            "count": len(cmap),
            "bare_false_kills": bare_hits,
            "l1_false_kills": l1_hits,
            "cut_lib_false_kills": cut_hits,
            "l1_extended_retries": l1_retries,
            "elapsed_s": round(monotonic() - t0, 3),
        }

    if false_kills:
        raise AssertionError(f"检出正例误杀 ({len(false_kills)} 起): {false_kills[:3]}")

    return {
        "total_positives_scanned": total_scanned,
        "false_kills": len(false_kills),
        "groups": per_group_stats,
    }


def cold_reverify_permanent_cuts(
    unique_rules: list[tuple[str, dict[str, Any]]],
    *,
    sample_min: int = 50,
) -> dict[str, Any]:
    """单核冷重解复核新产永久割（<=80 条全量冷证；>80 条分层抽样 >=50 条原式 + 全部对应转置变体）。"""
    orig_affinity = os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else set()
    single_cpu = {min(orig_affinity)} if orig_affinity else set()
    if single_cpu and hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, single_cpu)

    try:
        total_unique = len(unique_rules)
        if total_unique <= 80:
            mode = "full_100_percent"
            selected = list(unique_rules)
        else:
            mode = "stratified_sample"
            strata: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = defaultdict(list)
            for cid, r in unique_rules:
                strata[str(r.get("kind")), str(r.get("power_scope", "L1"))].append((cid, r))
            rng = Random(317)
            chosen_ids: set[str] = set()
            selected = []
            target_n = max(50, int(sample_min))
            # 先从每个非空分层各取至少 1 条，再按比例/随机补齐至 target_n
            for skey in sorted(strata):
                pool_s = list(strata[skey])
                pick = rng.choice(pool_s)
                selected.append(pick)
                chosen_ids.add(pick[0])
            rem_pool = [(cid, r) for cid, r in unique_rules if cid not in chosen_ids]
            if len(selected) < target_n and rem_pool:
                extra = rng.sample(rem_pool, min(len(rem_pool), target_n - len(selected)))
                selected.extend(extra)

        primary_checked = 0
        transpose_checked = 0
        failures: list[dict[str, Any]] = []
        records: list[dict[str, Any]] = []

        t0_all = monotonic()
        for cid, rule in selected:
            vars_list = cuts.variants(rule)
            for v_idx, v_rule in enumerate(vars_list):
                is_transpose = v_idx > 0
                ok = False
                used_budget = 0.0
                t_start = monotonic()
                for b_sec in (8.0, 30.0, 90.0):
                    used_budget = b_sec
                    if cuts.cold_reverify_rule(
                        v_rule,
                        prove_fn=leaf.prove_relaxation_infeasible,
                        timeout_s=b_sec,
                    ):
                        ok = True
                        break
                dt = round(monotonic() - t_start, 4)
                if is_transpose:
                    transpose_checked += 1
                else:
                    primary_checked += 1
                rec_item = {
                    "id": cid,
                    "is_transpose": is_transpose,
                    "kind": v_rule.get("kind"),
                    "power_scope": v_rule.get("power_scope", "L1"),
                    "w": v_rule.get("w"),
                    "h": v_rule.get("h"),
                    "infeasible_confirmed": ok,
                    "budget_s": used_budget,
                    "elapsed_s": dt,
                }
                records.append(rec_item)
                if not ok:
                    failures.append(rec_item)

        if failures:
            raise AssertionError(
                f"单核冷重解失败 {len(failures)} 条: {failures[:3]}"
            )

        return {
            "mode": mode,
            "single_core_affinity": sorted(single_cpu),
            "unique_rules_total": total_unique,
            "primary_rules_verified": primary_checked,
            "transpose_variants_verified": transpose_checked,
            "total_cold_proofs": primary_checked + transpose_checked,
            "failed_proofs": len(failures),
            "elapsed_s": round(monotonic() - t0_all, 3),
            "sample_records": records[:30],
        }
    finally:
        if orig_affinity and hasattr(os, "sched_setaffinity"):
            os.sched_setaffinity(0, orig_affinity)


def _seal_open_subblock_for_zero_step(
    manifest: dict[str, Any], q: dict[str, Any]
) -> dict[str, Any]:
    """在不修改原清单任何摆件的前提下，于框外空白走廊接协议储存箱与供电桩以执行 endfield-sim --走 0。"""
    fx, fy, fw, fh = (int(v) for v in q["框"])
    allow_outer = str((q.get("供电") or {}).get("mode", "")) != "self_contained"
    rep_stat = accept.run_simulator_check(
        manifest,
        zero_step=False,
        frame=[fx, fy, fw, fh],
        extra_reserves=q.get("空地") or [],
        allow_outer_poles=allow_outer,
    )
    if not rep_stat.passed or rep_stat.drawing is None:
        raise RuntimeError(f"子块静态图面未通过: {rep_stat.reasons}")

    occ: set[tuple[int, int]] = set()
    for u in rep_stat.drawing.get("摆件") or []:
        rx, ry, rw, rh = (int(v) for v in u["矩形"])
        for gx in range(rx, rx + rw):
            for gy in range(ry, ry + rh):
                occ.add((gx, gy))

    border_ports: dict[tuple[str, bool], list[tuple[int, tuple[int, int], tuple[int, int]]]] = defaultdict(list)
    for u in rep_stat.drawing.get("摆件") or []:
        ukind = str(u.get("种类", ""))
        per_side_out: dict[tuple[str, bool], list[tuple[int, tuple[int, int], tuple[int, int]]]] = defaultdict(list)
        conn_dirs_on_cell: set[tuple[int, int, str, bool]] = set()
        for p in u.get("端口") or []:
            if p.get("接通"):
                conn_dirs_on_cell.add(
                    (int(p["格"][0]), int(p["格"][1]), str(p["边"]), bool(p["出"]))
                )
        for p in u.get("端口") or []:
            if p.get("接通"):
                continue
            gx, gy = int(p["格"][0]), int(p["格"][1])
            sd = str(p["边"])
            is_out = bool(p["出"])
            on_edge = (
                (sd == "左" and gx == fx)
                or (sd == "右" and gx == fx + fw - 1)
                or (sd == "上" and gy == fy)
                or (sd == "下" and gy == fy + fh - 1)
            )
            if not on_edge:
                continue
            dx, dy = STEP_MAP[sd]
            ox, oy = gx + dx, gy + dy
            if not (0 <= ox < 70 and 0 <= oy < 70) or (ox, oy) in occ:
                continue
            if ukind == "桥接器":
                opp_sd = OPP_MAP[sd]
                if (gx, gy, opp_sd, not is_out) not in conn_dirs_on_cell:
                    continue
            coord = gy if sd in ("左", "右") else gx
            per_side_out[sd, is_out].append((coord, (gx, gy), (ox, oy)))

        for key_so, items in per_side_out.items():
            items.sort(key=lambda t: t[0])
            if ukind not in TRANS_KINDS:
                border_ports[key_so].append(items[len(items) // 2])
            else:
                border_ports[key_so].extend(items)

    need_counts: Counter[tuple[str, bool]] = Counter(
        (str(pin["边"]), str(pin["向"]) == "出") for pin in (q.get("过界带") or [])
    )

    extra_units: list[dict[str, Any]] = []
    # 使用带正交双轴桥容许的框外独立通道布线：允许不同外口的直线干道正交跨越（自动合成为桥接器）
    ext_tracks: dict[tuple[int, int], list[tuple[str, str]]] = defaultdict(list)

    for sd in sorted({side for side, _ in need_counts}):
        # 同一面上的进带和出带共用一排箱、桩和接线通道。先按方向选口，再按坐标分箱。
        picked = []
        for is_out in (False, True):
            count = need_counts[sd, is_out]
            ports = sorted(border_ports[sd, is_out])
            if len(ports) < count:
                raise RuntimeError(
                    f"边 {sd} (out={is_out}) 外露可用口不足: {len(ports)} < {count}"
                )
            picked.extend((t, inside, outside, is_out) for t, inside, outside in ports[:count])
        picked.sort()
        need_n = len(picked)
        facings = [sd if outgoing else OPP_MAP[sd] for _, _, _, outgoing in picked]
        goals: list[tuple[tuple[int, int], tuple[int, int]]] = []
        if sd == "右":
            box_x = min(63, max(fx + fw + 10, 54))
            pole_x = box_x + 3
            for idx in range(need_n):
                by = 5 * idx + 2
                for dx in range(3):
                    for dy in range(3):
                        occ.add((box_x + dx, by + dy))
                extra_units.append(
                    {
                        "种类": ["协议储存箱", facings[idx]],
                        "名": f"封口右箱_{idx}",
                        "位置": [box_x, by],
                    }
                )
                goals.append(((box_x - 1, by + 1), (box_x, by + 1)))
            for idx_p, py in enumerate(range(2, min(66, 5 * need_n + 4), 10)):
                for dx in range(2):
                    for dy in range(2):
                        occ.add((pole_x + dx, py + dy))
                extra_units.append({"种类": ["供电桩"], "名": f"封口右桩_{idx_p}", "位置": [pole_x, py]})
            region_ok = lambda nx, ny, bx=box_x: fx + fw <= nx <= bx - 1 and 0 <= ny < 70
        elif sd == "左":
            box_x = max(3, min(fx - 12, 6))
            pole_x = box_x - 3
            for idx in range(need_n):
                by = 5 * idx + 2
                for dx in range(3):
                    for dy in range(3):
                        occ.add((box_x + dx, by + dy))
                extra_units.append(
                    {
                        "种类": ["协议储存箱", facings[idx]],
                        "名": f"封口左箱_{idx}",
                        "位置": [box_x, by],
                    }
                )
                goals.append(((box_x + 3, by + 1), (box_x + 2, by + 1)))
            for idx_p, py in enumerate(range(2, min(66, 5 * need_n + 4), 10)):
                for dx in range(2):
                    for dy in range(2):
                        occ.add((pole_x + dx, py + dy))
                extra_units.append({"种类": ["供电桩"], "名": f"封口左桩_{idx_p}", "位置": [pole_x, py]})
            region_ok = lambda nx, ny, bx=box_x: bx + 3 <= nx <= fx - 1 and 0 <= ny < 70
        elif sd == "上":
            box_y = max(3, min(fy - 11, 5))
            pole_y = box_y - 3
            for idx in range(need_n):
                bx = fx + 4 * idx
                for dx in range(3):
                    for dy in range(3):
                        occ.add((bx + dx, box_y + dy))
                extra_units.append(
                    {
                        "种类": ["协议储存箱", facings[idx]],
                        "名": f"封口上箱_{idx}",
                        "位置": [bx, box_y],
                    }
                )
                goals.append(((bx + 1, box_y + 3), (bx + 1, box_y + 2)))
            for idx_p, px in enumerate(range(fx, min(fx + fw - 1, fx + 4 * need_n + 2), 8)):
                for dx in range(2):
                    for dy in range(2):
                        occ.add((px + dx, pole_y + dy))
                extra_units.append({"种类": ["供电桩"], "名": f"封口上桩_{idx_p}", "位置": [px, pole_y]})
            region_ok = lambda nx, ny, by=box_y: fx <= nx < fx + fw and by + 3 <= ny <= fy - 1
        else:
            box_y = min(63, max(fy + fh + 9, 58))
            pole_y = box_y + 3
            for idx in range(need_n):
                bx = fx + 4 * idx
                for dx in range(3):
                    for dy in range(3):
                        occ.add((bx + dx, box_y + dy))
                extra_units.append(
                    {
                        "种类": ["协议储存箱", facings[idx]],
                        "名": f"封口下箱_{idx}",
                        "位置": [bx, box_y],
                    }
                )
                goals.append(((bx + 1, box_y - 1), (bx + 1, box_y)))
            for idx_p, px in enumerate(range(fx, min(fx + fw - 1, fx + 4 * need_n + 2), 8)):
                for dx in range(2):
                    for dy in range(2):
                        occ.add((px + dx, pole_y + dy))
                extra_units.append({"种类": ["供电桩"], "名": f"封口下桩_{idx_p}", "位置": [px, pole_y]})
            region_ok = lambda nx, ny, by=box_y: fx <= nx < fx + fw and fy + fh <= ny <= by - 1

        # 先走法向优先搜索方向，防止首条路径紧贴目标列筑墙堵死相邻箱口
        pref_dirs = (
            [("上", 0, -1), ("下", 0, 1), ("右", 1, 0), ("左", -1, 0)]
            if sd in ("左", "右")
            else [("左", -1, 0), ("右", 1, 0), ("上", 0, -1), ("下", 0, 1)]
        )
        res_starts = {ot for _, _, ot, _ in picked}
        res_goals = {g_entry for g_entry, _ in goals}
        # 同时预留每个 goal 向外延伸 1 格的笔直引线格，彻底杜绝绕路封死邻口
        fdx, fdy = STEP_MAP[OPP_MAP[sd]]
        res_stems = {(gx + fdx, gy + fdy) for gx, gy in res_goals}

        for idx, (_, in_pt, out_pt, is_out) in enumerate(picked):
            g_entry, b_port = goals[idx]
            my_stem = (g_entry[0] + fdx, g_entry[1] + fdy)
            forbid = (
                occ
                | (res_starts - {out_pt})
                | (res_goals - {g_entry})
                | (res_stems - {my_stem, out_pt})
            )
            # 在已有外带格中：仅允许纯直线格做正交跨越（变双轴桥），禁止与拐弯带或同轴带重叠
            turn_or_end_tracks = {
                pt
                for pt, arcs in ext_tracks.items()
                if len(arcs) >= 2 or arcs[0][0] != OPP_MAP[arcs[0][1]]
            }
            hard_forbid = forbid | turn_or_end_tracks | set(ext_tracks.keys())

            # 优先走零交叉纯传送带 BFS；若极端拥挤则允许正交跨直线带架桥
            found_chain: list[tuple[int, int]] | None = None
            for allow_bridge_cross in (False, True):
                start_state = (out_pt[0], out_pt[1], 0, 0)
                q_bfs_st: deque[tuple[int, int, int, int]] = deque([start_state])
                parent_st: dict[tuple[int, int, int, int], tuple[int, int, int, int] | None] = {start_state: None}
                goal_state: tuple[int, int, int, int] | None = None
                while q_bfs_st:
                    cx, cy, pdx, pdy = q_bfs_st.popleft()
                    if (cx, cy) == g_entry:
                        goal_state = (cx, cy, pdx, pdy)
                        break
                    must_straight = allow_bridge_cross and (cx, cy) in ext_tracks and (pdx, pdy) != (0, 0)
                    for _, dx, dy in pref_dirs:
                        if must_straight and (dx, dy) != (pdx, pdy):
                            continue
                        nx, ny = cx + dx, cy + dy
                        if not region_ok(nx, ny):
                            continue
                        nxt_st = (nx, ny, dx, dy)
                        if nxt_st in parent_st:
                            continue
                        if not allow_bridge_cross:
                            if (nx, ny) in hard_forbid:
                                continue
                        else:
                            if (nx, ny) in forbid or (nx, ny) in turn_or_end_tracks:
                                continue
                            if (nx, ny) in ext_tracks:
                                ex_in, _ = ext_tracks[nx, ny][0]
                                ex_horiz = ex_in in ("左", "右")
                                step_horiz = dx != 0
                                if ex_horiz == step_horiz or (nx, ny) in (out_pt, g_entry):
                                    continue
                        parent_st[nxt_st] = (cx, cy, pdx, pdy)
                        q_bfs_st.append(nxt_st)
                if goal_state is not None:
                    chain = []
                    cur_st: tuple[int, int, int, int] | None = goal_state
                    while cur_st is not None:
                        chain.append((cur_st[0], cur_st[1]))
                        cur_st = parent_st[cur_st]
                    chain.reverse()
                    found_chain = chain
                    break

            if found_chain is None:
                raise RuntimeError(f"外部零步封口寻路失败: side={sd} {out_pt} -> {g_entry}")

            directed = (
                ([in_pt] + found_chain + [b_port])
                if is_out
                else ([b_port] + list(reversed(found_chain)) + [in_pt])
            )
            for k_i in range(1, len(directed) - 1):
                prv, cur_c, nxt = directed[k_i - 1], directed[k_i], directed[k_i + 1]
                in_d = next(nm for nm, dx, dy in DIRS_4 if (cur_c[0] + dx, cur_c[1] + dy) == prv)
                out_d = next(nm for nm, dx, dy in DIRS_4 if (cur_c[0] + dx, cur_c[1] + dy) == nxt)
                ext_tracks[cur_c].append((in_d, out_d))

    for pt, arcs in sorted(ext_tracks.items()):
        if len(arcs) == 1:
            extra_units.append({"种类": ["传送带", arcs[0][0], arcs[0][1]], "位置": [pt[0], pt[1]]})
        else:
            extra_units.append({"种类": ["桥接器", "上"], "位置": [pt[0], pt[1]]})

    sealed = copy.deepcopy(manifest)
    sealed["施工"] = list(manifest.get("施工") or []) + extra_units
    return sealed


def reverify_all_manifests_zero_step(runs_root: Path) -> dict[str, Any]:
    """对 runs_root 下所有基准产出的 清单.json 逐张独立运行 run_simulator_check(..., zero_step=True)。"""
    manifest_paths = [
        p
        for p in sorted(runs_root.rglob("清单.json"))
        if not _is_excluded_subpath(p, runs_root)
    ]
    checked: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    t0 = monotonic()

    for mp in manifest_paths:
        rel_str = _sanitize_path_str(mp)
        manifest = json.loads(mp.read_text(encoding="utf-8"))
        # 查找同级或父级契约.json
        c_path = mp.with_name("契约.json")
        if not c_path.is_file() and mp.parent.name == "verify":
            c_path = mp.parent.parent / "契约.json"
            if not c_path.is_file():
                c_path = mp.parent.parent / "best" / "契约.json"

        is_already_closed = mp.parent.name == "zero_step_sealed"
        q_doc: dict[str, Any] | None = None
        if c_path.is_file() and not is_already_closed:
            q_doc = json.loads(c_path.read_text(encoding="utf-8"))
            if not (q_doc.get("过界带") or []):
                is_already_closed = True

        try:
            if is_already_closed or q_doc is None:
                rep = accept.run_simulator_check(
                    manifest, zero_step=True, frame=[0, 0, 70, 70]
                )
                mode = "direct_zero_step"
            else:
                sealed = _seal_open_subblock_for_zero_step(manifest, q_doc)
                rep = accept.run_simulator_check(
                    sealed, zero_step=True, frame=[0, 0, 70, 70]
                )
                mode = "sealed_zero_step"
            ok = bool(rep.passed and rep.powered_ok)
            reasons = list(rep.reasons)
        except Exception as exc:
            ok = False
            mode = "exception"
            reasons = [str(exc)]

        item = {
            "path": rel_str,
            "mode": mode,
            "zero_step_passed": ok,
            "units": len(manifest.get("施工") or []),
            "reasons": reasons,
        }
        checked.append(item)
        if not ok:
            failures.append(item)

    if not checked:
        raise AssertionError("未在 runs_root 下找到任何基准产出的 清单.json")
    if failures:
        raise AssertionError(
            f"清单.json 独立零步复验失败 ({len(failures)}/{len(checked)}): {failures[:3]}"
        )

    return {
        "manifests_verified_total": len(checked),
        "direct_zero_step_count": sum(1 for r in checked if r["mode"] == "direct_zero_step"),
        "sealed_zero_step_count": sum(1 for r in checked if r["mode"] == "sealed_zero_step"),
        "failed_count": len(failures),
        "elapsed_s": round(monotonic() - t0, 3),
        "records": checked,
    }


def scan_source_hygiene_and_zero_coupling() -> dict[str, Any]:
    """AST + 正则扫描 求解器/分块法/重写/ 全部文件：零迭代耦合、零补丁/信号、零本机/临时路径泄露、零字节码残留。"""
    legacy_mod_names = {
        "迭代",
        "common_u",
        "upper_u",
        "split_u",
        "adaptive",
        "district",
        "exterior",
        "screens",
        "screens_soft",
        "library",
        "library_soft",
        "physical_u",
        "regions_u",
        "audit_slider",
        "audit_exact",
        "macro_common",
        "join2d",
    }
    tok_tmp = "/" + "t" + "mp"
    tok_home = "/" + "h" + "ome" + "/"
    tok_umock = "unittest" + "." + "mock"
    tok_mpatch = "mock" + "." + "patch"
    tok_alrm = "SIG" + "ALRM"
    cur_user = Path.home().name
    env_user = os.environ.get("USER", "")
    user_tokens = {u for u in (cur_user, env_user) if len(u) >= 3}

    re_sys_tmp = re.compile(r"(?<![/\w-])" + re.escape(tok_tmp) + r"(?=$|[^\w-])")

    bytecode_hits: list[str] = []
    for sub_dir in (REWRITE_DIR, SOLVER_DIR / "精确块", SOLVER_DIR / "下层", SOLVER_DIR / "先摆后连"):
        if not sub_dir.is_dir():
            continue
        for p in sub_dir.rglob("*"):
            if p.name == "__pycache__" or p.suffix in {".pyc", ".pyo"}:
                bytecode_hits.append(_sanitize_path_str(p))

    legacy_imports: list[str] = []
    banned_ast_hits: list[str] = []
    desensitize_hits: list[str] = []
    files_scanned: list[str] = []

    for fpath in sorted(REWRITE_DIR.rglob("*")):
        if not fpath.is_file():
            continue
        if fpath.name == "__pycache__" or fpath.suffix in {".pyc", ".pyo"}:
            continue
        rel = str(fpath.relative_to(REPO_ROOT))
        files_scanned.append(rel)
        text = fpath.read_text(encoding="utf-8")

        for lineno, line in enumerate(text.splitlines(), 1):
            if re_sys_tmp.search(line):
                desensitize_hits.append(f"{rel}:{lineno}:sys_tmp")
            if tok_home in line:
                desensitize_hits.append(f"{rel}:{lineno}:home_prefix")
            for utok in user_tokens:
                if utok in line:
                    desensitize_hits.append(f"{rel}:{lineno}:username")
            for btok in (
                tok_umock,
                tok_mpatch,
                tok_alrm,
                "滑块" + "多块",
                "松绑" + "两级",
                "消融" + "宽割",
                "预表" + "合拢",
            ):
                if btok in line:
                    banned_ast_hits.append(f"{rel}:{lineno}:{btok}")

        if fpath.suffix == ".py":
            tree = ast.parse(text, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        parts = set(alias.name.split("."))
                        if parts & legacy_mod_names:
                            legacy_imports.append(f"{rel}:{node.lineno}:{alias.name}")
                        if alias.name == tok_umock or "mock" in parts:
                            banned_ast_hits.append(f"{rel}:{node.lineno}:{alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    parts = set(mod.split(".")) if mod else set()
                    names = {a.name for a in node.names}
                    if (parts | names) & legacy_mod_names:
                        legacy_imports.append(f"{rel}:{node.lineno}:{mod}")
                    if mod == tok_umock or "mock" in parts or "patch" in names:
                        banned_ast_hits.append(f"{rel}:{node.lineno}:{mod}.{sorted(names)}")
                elif isinstance(node, ast.Name) and node.id == tok_alrm:
                    banned_ast_hits.append(f"{rel}:{node.lineno}:{node.id}")
                elif isinstance(node, ast.Attribute) and node.attr == tok_alrm:
                    banned_ast_hits.append(f"{rel}:{node.lineno}:{node.attr}")

    if bytecode_hits or legacy_imports or banned_ast_hits or desensitize_hits:
        raise AssertionError(
            f"源码零耦合与脱敏自检未通过: bytecode={bytecode_hits}, "
            f"legacy_imports={legacy_imports}, banned={banned_ast_hits}, "
            f"desensitize={desensitize_hits}"
        )

    return {
        "files_scanned_count": len(files_scanned),
        "files_scanned": files_scanned,
        "legacy_iter_imports": len(legacy_imports),
        "mock_or_sigalrm_hits": len(banned_ast_hits),
        "literal_tmp_home_user_hits": len(desensitize_hits),
        "bytecode_or_pycache_hits": len(bytecode_hits),
    }


def scan_zero_magic_and_banned_symbols() -> dict[str, Any]:
    """Gate 1：AST + 源码扫描 求解器/分块法/重写/*.py，确认旧废除符号与旧拍脑袋常数 100% 清零。"""
    banned_symbols = {
        "_".join(("DEFAULT", "219", "EMPTY", "RECT", "SCHEDULE")),
        "_" + "_".join(("assign", "upper", "coordinated", "poles")),
        "_" + "_".join(("build", "interface", "cut")),
        "_" + "_".join(("direct", "leaf", "budget")),
        "_" + "_".join(("block", "slack", "weight")),
        "_".join(("compute", "leaf", "heuristic", "budget")),
        "_".join(("slider", "schedule")),
        "_".join(("wall", "gap", "hint")),
        "_".join(("target", "empty", "area")),
    }
    banned_float_constants = {
        78 / 100,
        54 / 100,
        68 / 100,
        135 / 100,
        130 / 100,
        9000 / 10,
    }
    banned_int_constants = {45 * 10}

    symbol_hits: list[str] = []
    magic_num_hits: list[str] = []
    float_free_violations: list[str] = []
    py_files_checked: list[str] = []

    for fpath in sorted(REWRITE_DIR.glob("*.py")):
        rel = str(fpath.relative_to(REPO_ROOT))
        py_files_checked.append(rel)
        text = fpath.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            for sym in banned_symbols:
                if sym in line:
                    symbol_hits.append(f"{rel}:{lineno}:{sym}")

        tree = ast.parse(text, filename=rel)
        file_floats: set[float] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name in banned_symbols:
                    symbol_hits.append(f"{rel}:{node.lineno}:def:{node.name}")
            elif isinstance(node, ast.Name) and node.id in banned_symbols:
                symbol_hits.append(f"{rel}:{node.lineno}:name:{node.id}")
            elif isinstance(node, ast.Attribute) and node.attr in banned_symbols:
                symbol_hits.append(f"{rel}:{node.lineno}:attr:{node.attr}")
            elif isinstance(node, ast.Constant):
                val = node.value
                if isinstance(val, float) and not isinstance(val, bool):
                    file_floats.add(val)
                    if val in banned_float_constants:
                        magic_num_hits.append(f"{rel}:{node.lineno}:{val!r}")
                elif isinstance(val, int) and not isinstance(val, bool):
                    if val in banned_int_constants:
                        magic_num_hits.append(f"{rel}:{node.lineno}:{val!r}")

        if fpath.name in {"spec.py", "cuts.py", "solver.py"}:
            illegal_fl = sorted(v for v in file_floats if v != 0.0)
            if illegal_fl:
                float_free_violations.append(f"{rel}:{illegal_fl}")

    if symbol_hits or magic_num_hits or float_free_violations:
        raise AssertionError(
            f"Gate 1 零魔数与废除符号扫描未通过: symbols={symbol_hits}, "
            f"magic_nums={magic_num_hits}, float_violations={float_free_violations}"
        )

    return {
        "passed": True,
        "py_files_checked": len(py_files_checked),
        "banned_symbol_hits": len(symbol_hits),
        "banned_magic_constant_hits": len(magic_num_hits),
        "core_module_nonzero_float_violations": len(float_free_violations),
    }


def reconstruct_witness_contract(rec: dict[str, Any]) -> dict[str, Any]:
    """新记录直接恢复原题。旧记录按相对实物、开局和接线还原可核实的条件。"""
    origin = rec.get("source", {}).get("contract")
    if origin is not None:
        q = spec.normalize_contract(origin)
        if parallel.witness_bucket_key(q) != rec["bucket_key"]:
            raise ValueError("见证与保存的原题不匹配")
    else:
        q = _recover_legacy_contract(rec)
    spec.validate_subblock_contract(q)
    if parallel._match_and_translate_witness(rec, q) is None:
        raise ValueError(f"无法在还原题上验证实物 {rec.get('id')}")
    return q


def _recover_legacy_contract(rec: dict[str, Any]) -> dict[str, Any]:
    w, h = int(rec["w"]), int(rec["h"])
    witness = rec["witness"]
    manifest = witness["manifest"]
    walls = [u for u in manifest["施工"] if u["种类"][0] == "仓库取货口"]
    core = next((u for u in manifest["施工"] if u["种类"][0] == "协议核心"), None)
    settings = {}
    for action in manifest.get("开局", []):
        if action[0] == "指向":
            settings.setdefault(action[1], []).append(action[-1])
    # 旧库桩位可在框外。非贴墙方向置于根框中间，给共享桩留足空间。
    x0 = 0 if any(u["种类"][1] == "右" for u in walls) else (70 - w) // 2
    y0 = 70 - h if any(u["种类"][1] == "上" for u in walls) else (70 - h) // 2
    pins: list[dict[str, Any]] = []
    for idx, row in enumerate(rec.get("rel_pin_coords") or []):
        sd, io, it, rt, rc = str(row[0]), str(row[1]), str(row[2]), int(row[3]), int(row[4])
        base = y0 if sd in ("左", "右") else x0
        coord = base + rc
        pins.append(
            {
                "id": idx,
                "边": sd,
                "向": io,
                "货": it,
                "速": rt,
                "段": [coord, coord],
                "格": coord,
            }
        )
    boxes = [
        {"品": str(b[0]), "带": [(str(x[0]), int(x[1])) for x in b[1]]}
        for b in (rec.get("boxes") or [])
    ]
    wit_units = ((rec.get("witness") or {}).get("manifest") or {}).get("施工") or []
    has_merger = any(
        (u["种类"][0] if isinstance(u.get("种类"), list) and u["种类"] else u.get("种类"))
        == "汇流器"
        for u in wit_units
        if isinstance(u, dict)
    )
    raw = {
        "根框": [70, 70],
        "框": [x0, y0, w, h],
        "规格": {str(k): int(v) for k, v in (rec.get("specs") or {}).items() if int(v) > 0},
        "成品箱": boxes,
        "墙口": [],
        "空地": [],
        "过界带": pins,
        "供电": {
            "mode": str(rec.get("power_mode", "relaxed_shared_pool")),
            "fixed_poles": [],
            "forbidden_poles": [],
        },
        "边界规则": {
            "direct_mode": str(rec.get("direct_mode", "both")),
            "allow_boundary_bridge": bool(rec.get("allow_boundary_bridge", True)),
            "allow_product_merge": bool(rec.get("allow_product_merge", True)) or has_merger,
            "half_leaf_three_way": bool(rec.get("half_leaf_three_way", True)),
            "forbid_mouth_cells": [],
        },
    }
    for u in walls:
        left = u["种类"][1] == "右"
        start = y0 + u["位置"][1] if left else x0 + u["位置"][0]
        raw["墙口"].append(
            {"边": "左" if left else "下", "起": start, "矿": settings[u["名"]][0]}
        )
    if core:
        incoming = Counter(
            (net["货"], net["速"]) for net in witness["nets"] if net["到"] == core["名"]
        )
        raw["核心"] = {
            "左上": [core["位置"][0] + x0, core["位置"][1] + y0],
            "取货轴": core["种类"][1],
            "出矿": [
                {"矿": ore, "数": n} for ore, n in Counter(settings.get(core["名"], ())).items()
            ],
            "收货": [{"货": item, "速": rate, "数": n} for (item, rate), n in incoming.items()],
        }
    if walls:
        totals = Counter(wp["矿"] for wp in raw["墙口"])
        raw["墙口配额"] = {ore: totals[ore] for ore in spec.ORES}
        if parallel.witness_bucket_key(raw) != rec["bucket_key"]:
            # 最早的索引将每一口矿种写死，并未使用块级配额。
            raw.pop("墙口配额")
    return spec.normalize_contract(raw)


def run_stage_a_28_and_ablation_gate(
    prod_hub_dir: Path | None = None,
    *,
    extra_positives: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Gate 2：3x3 塞 5x5 三步消融正交单轴检验 + 生产割库 0 拒收 + 28 真解与全量正例 0 误杀门禁。"""
    t0 = monotonic()
    eff_hub = (
        Path(prod_hub_dir)
        if prod_hub_dir is not None
        else (
            Path.home()
            / "zmd-work"
            / "runs"
            / "colab-fleet"
            / "zmd-219-prod"
            / "hub"
        )
    )

    # 1. 3x3 框塞 5x5 种植砂叶机：三步虚拟外邻边沙盒消融必须精确产出两条正交单轴割且绝不发双 None！
    q_3x3_5x5 = spec.normalize_contract(
        {
            "根框": [70, 70],
            "框": [1, 1, 3, 3],
            "规格": {"砂叶半圈种植": 1},
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": [
                {"id": 0, "边": "左", "向": "进", "货": "砂叶种子", "速": 20, "段": [1, 3], "格": None},
                {"id": 1, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [1, 3], "格": None},
                {"id": 2, "边": "右", "向": "出", "货": "砂叶", "速": 10, "段": [1, 3], "格": None},
            ],
            "供电": {"mode": "relaxed_ignore", "fixed_poles": [], "forbidden_poles": []},
            "边界规则": {
                "direct_mode": "both",
                "allow_boundary_bridge": True,
                "allow_product_merge": True,
                "half_leaf_three_way": True,
                "forbid_mouth_cells": [],
            },
        }
    )
    lib_l1_ab = cuts.CutLibrary()
    st_ab, _ = lib_l1_ab.l1_screen(q_3x3_5x5, ablate=True)
    l1_dims = sorted(
        [(r.get("w"), r.get("h")) for r in lib_l1_ab.rules.values()],
        key=lambda x: (x[0] is None, x[1] is None, x[0] or 0, x[1] or 0),
    )
    if (
        st_ab != "INFEASIBLE"
        or (None, None) in l1_dims
        or (None, 3) not in l1_dims
        or (3, None) not in l1_dims
    ):
        raise AssertionError(f"L1 3x3 塞 5x5 三步消融异常: {l1_dims}")

    lib_er_ab = cuts.CutLibrary()
    lib_er_ab.record_infeasible(
        q_3x3_5x5,
        already_proven_relaxed=True,
        prove_fn=leaf.prove_relaxation_infeasible,
        power_scope="relaxed_ignore",
    )
    er_dims = sorted(
        [(r.get("w"), r.get("h")) for r in lib_er_ab.rules.values()],
        key=lambda x: (x[0] is None, x[1] is None, x[0] or 0, x[1] or 0),
    )
    if (None, None) in er_dims or (None, 3) not in er_dims or (3, None) not in er_dims:
        raise AssertionError(f"exact_relaxed 3x3 塞 5x5 三步消融异常: {er_dims}")

    # 2. 组装 18/24/44 + 生产库 shared_witnesses Top-25 共 28 个真解门禁集及全量生产正例
    sc_path = eff_hub / "shared_cuts.jsonl"
    sw_path = eff_hub / "shared_witnesses.jsonl"
    prod_lib = cuts.CutLibrary(shared_jsonl_path=sc_path if sc_path.is_file() else None)
    hub = parallel.WitnessHub(shared_jsonl_path=sw_path if sw_path.is_file() else None)
    prod_cuts_loaded = len(prod_lib)
    prod_cuts_rejected = prod_lib.external_stats["rejected"]
    if prod_cuts_rejected or hub.stats["rejected"]:
        raise AssertionError(f"未能加载全部记录: {prod_lib.external_stats}, {hub.stats}")
    positives = {
        wid: reconstruct_witness_contract(rec)
        for wid, rec in hub.records_by_id.items()
        if rec.get("specs") or rec.get("boxes")
    }
    ranked = sorted(
        positives,
        key=lambda k: (
            -sum(positives[k]["规格"].values()),
            -positives[k]["框"][2] * positives[k]["框"][3],
            k,
        ),
    )
    benchmark = {f"bench_{n}": spec.make_problem(str(n)) for n in (18, 24, 44)}
    truth_count = len(benchmark) + min(25, len(ranked))
    all_checks = list(benchmark.items()) + [(k, positives[k]) for k in ranked]
    all_checks.extend((extra_positives or {}).items())
    probe_lib = cuts.CutLibrary()
    false_kills = []
    unknown = []
    for key, q in all_checks:
        arith_bad, reason = bare_table.check_arith_l1_plus_infeasible(q)
        if arith_bad:
            false_kills.append({"key": key, "gate": "arith", "reason": reason})
        st, reason = bare_table.solve_l1_plus_cpsat(q, budget_s=2, workers=1)
        rigid, _ = probe_lib.l1_screen(q, ablate=False)
        for gate, result in (("L1+", st), ("L1", rigid)):
            if result == "INFEASIBLE":
                false_kills.append({"key": key, "gate": gate})
            elif result not in ("FEASIBLE", "OPTIMAL"):
                unknown.append((key, gate))
        if sections.conflict(sections.project(q)):
            false_kills.append({"key": key, "gate": "L2"})
        viol = prod_lib.violated_by(q)
        if viol:
            false_kills.append({"key": key, "gate": "prod_cuts", "cut_id": viol[0].get("id")})

    if false_kills:
        raise AssertionError(
            f"Gate 2 检出正例误杀 ({len(false_kills)} 起): {false_kills[:3]}"
        )

    return {
        "passed": bool(prod_cuts_loaded and truth_count == 28 and not unknown),
        "unresolved": unknown,
        "superseded_cuts": len(prod_lib.superseded_ids),
        "ablation_3x3_5x5_l1_dims": l1_dims,
        "ablation_3x3_5x5_exact_dims": er_dims,
        "prod_hub_found": eff_hub.is_dir(),
        "prod_unique_cuts_loaded": prod_cuts_loaded,
        "prod_cuts_rejected": prod_cuts_rejected,
        "truth_set_count": truth_count,
        "total_positives_checked": len(all_checks),
        "false_kills": len(false_kills),
        "elapsed_s": round(monotonic() - t0, 3),
    }


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="重写.audit_rewrite",
        description="分块法重写包零魔数扫描（Gate 1）与完备性冷核脱敏门禁（Gate 2）",
    )
    default_runs = Path.home() / "zmd-work" / "runs" / "分块重写"
    default_prod_hub = (
        Path.home() / "zmd-work" / "runs" / "colab-fleet" / "zmd-219-prod" / "hub"
    )
    p.add_argument(
        "--runs-root",
        type=Path,
        default=default_runs,
        help="重写基准实测运行根目录",
    )
    p.add_argument(
        "--legacy-runs-root",
        type=Path,
        default=None,
        help="可选历史运行目录（存在时只读加载 6,901 份历史正例）",
    )
    p.add_argument(
        "--prod-hub-dir",
        type=Path,
        default=default_prod_hub,
        help="生产集群 hub 目录（校验 shared_cuts.jsonl 0 拒收与 28 真解集 0 误杀）",
    )
    p.add_argument(
        "--out",
        type=Path,
        default=None,
        help="冷核汇总 JSON 输出路径（默认: <runs-root>/cold_audit.json）",
    )
    p.add_argument(
        "--cold-sample-min",
        type=int,
        default=50,
        help="当唯一永久割总数 > 80 时的最小分层抽样原式条数（<= 80 时 100%% 全量冷证）",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    runs_root = Path(args.runs_root).resolve()
    legacy_root = (
        Path(args.legacy_runs_root).resolve()
        if args.legacy_runs_root is not None
        else None
    )
    prod_hub_dir = (
        Path(args.prod_hub_dir).resolve()
        if args.prod_hub_dir is not None
        else None
    )
    out_path = (
        Path(args.out).resolve()
        if args.out is not None
        else (runs_root / "cold_audit.json")
    )

    t0 = monotonic()
    # 1. Gate 1：源码零耦合、脱敏与零魔数自检
    hygiene = scan_source_hygiene_and_zero_coupling()
    zero_magic = scan_zero_magic_and_banned_symbols()

    # 2. 加载历史正例（若提供）+ 实解 8 类新解锁真规则正例 + 收集基准新产正例 + Gate 2 28 真解与三步消融门禁
    if legacy_root is not None and legacy_root.is_dir():
        hist_contracts, hist_meta = load_historical_6901(legacy_root)
    else:
        hist_contracts, hist_meta = {}, {"historical_union_total": 0}
    unlocked_contracts, unlocked_details = build_and_verify_8_unlocked_categories()
    bench_contracts = collect_new_benchmark_positives(runs_root)

    stage_a_28_report = run_stage_a_28_and_ablation_gate(
        prod_hub_dir,
        extra_positives={**hist_contracts, **unlocked_contracts, **bench_contracts},
    )

    # 3. 汇总全部新永久割并审计血统
    unified_lib, cut_lineage, unique_rules = collect_all_permanent_cuts(runs_root)

    # 4. 全量正例零误杀门禁核验
    false_kill_report = scan_positives_zero_false_kill(
        [
            ("historical_6901", hist_contracts),
            ("unlocked_8_categories_12_cases", unlocked_contracts),
            ("new_benchmark_positives", bench_contracts),
        ],
        unified_lib,
    )

    # 5. 新产永久割单核冷重解复核
    cold_cuts_report = cold_reverify_permanent_cuts(
        unique_rules, sample_min=args.cold_sample_min
    )

    # 6. 落盘整图/子树清单 endfield-sim --走 0 独立复验
    manifests_report = reverify_all_manifests_zero_step(runs_root)

    # 7. 收尾再次核验零字节码残留
    hygiene_after = scan_source_hygiene_and_zero_coupling()

    report = {
        "passed": stage_a_28_report["passed"],
        "timestamp": round(time(), 3),
        "total_elapsed_s": round(monotonic() - t0, 3),
        "zero_magic_gate1": zero_magic,
        "stage_a_28_and_ablation_gate2": stage_a_28_report,
        "historical_positives": hist_meta,
        "unlocked_8_categories": {
            "categories_count": 8,
            "contracts_verified_count": len(unlocked_details),
            "cases": unlocked_details,
        },
        "new_benchmark_positives_count": len(bench_contracts),
        "zero_false_kill_gate": false_kill_report,
        "permanent_cuts_lineage": cut_lineage,
        "single_core_cold_reverify": cold_cuts_report,
        "manifests_zero_step_reverify": {
            k: v for k, v in manifests_report.items() if k != "records"
        },
        "manifests_records": manifests_report["records"],
        "source_hygiene_and_zero_coupling": hygiene_after,
    }
    cuts.atomic_write_json(out_path, report)
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "total_elapsed_s": report["total_elapsed_s"],
                "positives_scanned": false_kill_report["total_positives_scanned"],
                "false_kills": false_kill_report["false_kills"],
                "unique_cuts": cut_lineage["unique_rules_total"],
                "cold_proofs": cold_cuts_report["total_cold_proofs"],
                "manifests_zero_step_passed": manifests_report["manifests_verified_total"],
                "hygiene": {
                    k: v
                    for k, v in hygiene_after.items()
                    if k != "files_scanned"
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
