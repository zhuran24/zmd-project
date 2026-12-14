"""整厂权威静态 + 动态认证器及字典序下界 L=(area, short_side) 判据。

严格落实重写蓝图 3.1 / 3.4 与《分层求解思考.txt》第一节第 4 条、第六节第 2 条：
1. 静态零步核验：直接调用 `endfield-sim <清单.json> --走 0`（闭合整厂）或静态图面模式，
   核验无重叠、无越界、全部需电设备有电、目标空矩形 [rx, ry, rw, rh] 零摆件侵入。
2. 动态权威核验（70x70 双成品整厂，三进程并发执行）：
   - 双成品联合探针（joint-probe，仓库外独立按需多核离线编译，零旧目录依赖，零运行期打补丁）：
     同时收货稳态达标 + 双仓满 [T,T] / 单电池满 [T,F] / 单胶囊满 [F,T] x (4000, 40000 步) 共 6 项停收恢复；
   - 公共驱动 `ip-check` 逐成品并发核验（高容谷地电池 3/5、精选荞愈胶囊 11/20）：
     稳态达标 + 仓库满/储存箱仓储模式 x (4000, 40000 步) 共 4 项停收恢复 + 6 序离线重建。
3. 硬门禁：唯有上述全部子项严格为 True，AcceptanceReport.passed 方为 True 并产出合法下界
   L = (area, short_side)；任一子项失败或异常均严格返回 passed=False, score=(0, 0)，
   并结构化透传堵塞/饥饿/缺电/未达标链摆件坐标供局部墓碑抢救溯源。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import threading
from time import monotonic
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]

JOINT_PROBE_RS = r"""//! 双成品同时收货与三类堵仓（双满/单电池满/单胶囊满）恢复探针。
use endfield_sim::{
    Action, Item, LegalBase, Res,
    probe::{ProbeReport, ProbeSpec, meets_problem_target, probe_cycle},
    sketch,
};
use serde_json::{Value, json};
use std::{env, fs};

const ORES: [Item; 2] = [Item::蓝铁矿, Item::源矿];
const GOODS: [Item; 2] = [Item::高容谷地电池, Item::精选荞愈胶囊];
const CAP: usize = 80_000;
const MACHINE_KINDS: [&str; 10] = [
    "制造",
    "粉碎机",
    "精炼炉",
    "配件机",
    "塑形机",
    "采种机",
    "种植机",
    "研磨机",
    "封装机",
    "灌装机",
];

fn refill(base: &mut LegalBase, item: Item) -> Res<()> {
    let missing = CAP - base.warehouse(item);
    if missing > 0 {
        base.apply(&Action::Store(item, missing))?;
    }
    Ok(())
}

fn extract_abnormal_units(doc: &Value, failed_base: &LegalBase) -> Res<Vec<Value>> {
    let mut diag_sk = sketch::assemble(doc)?;
    diag_sk.base = failed_base.clone();
    let d = diag_sk.drawing(true)?;
    let mut out = Vec::new();
    let Some(units) = d.get("摆件").and_then(Value::as_array) else {
        return Ok(out);
    };
    for u in units {
        let kind_str = u.get("种类").and_then(Value::as_str).unwrap_or("");
        let is_machine = MACHINE_KINDS.contains(&kind_str);
        let Some(st) = u.get("状态") else {
            continue;
        };
        let jammed = st.get("堵塞").and_then(Value::as_bool).unwrap_or(false);
        let enabled = st.get("开机").and_then(Value::as_bool).unwrap_or(true);
        let mut has_cache_slot = false;
        let mut has_out_slot = false;
        let mut cache_empty = true;
        let mut out_empty = true;
        if let Some(slots) = st.get("物品格").and_then(Value::as_array) {
            for entry in slots {
                let Some(arr) = entry.as_array() else {
                    continue;
                };
                if arr.len() < 3 {
                    continue;
                }
                match arr[1].as_str() {
                    Some("缓存") => {
                        has_cache_slot = true;
                        cache_empty = arr[2].as_array().is_some_and(|a| a.is_empty());
                    }
                    Some("取货") => {
                        has_out_slot = true;
                        out_empty = arr[2].as_array().is_some_and(|a| a.is_empty());
                    }
                    _ => {}
                }
            }
        }
        let starved = is_machine
            && (!enabled || (has_cache_slot && has_out_slot && cache_empty && out_empty));
        if jammed || starved {
            out.push(json!({
                "号": u.get("号").cloned().unwrap_or(Value::Null),
                "名": u.get("名").cloned().unwrap_or(Value::Null),
                "种类": u.get("种类").cloned().unwrap_or(Value::Null),
                "矩形": u.get("矩形").cloned().unwrap_or(Value::Null),
                "堵塞": jammed,
                "饥饿": starved,
            }));
        }
    }
    Ok(out)
}

fn probe(doc: &Value, base: &LegalBase) -> Res<(Value, Option<LegalBase>)> {
    match probe_cycle(base, &ProbeSpec::problem(), 160_000)? {
        ProbeReport::Cycled {
            entry_step,
            period_steps,
            cycle_deliveries,
            cycle_base,
        } => {
            let counts = GOODS.map(|item| {
                cycle_deliveries
                    .iter()
                    .find(|r| r.0 == item)
                    .map_or(0, |r| r.1)
            });
            let pass = meets_problem_target(period_steps, counts[0], counts[1]);
            let mut obj = json!({
                "入环步": entry_step,
                "周期": period_steps,
                "交付": counts,
                "通过": pass
            });
            if !pass {
                obj["异常摆件"] = json!(extract_abnormal_units(doc, &cycle_base)?);
            }
            Ok((obj, Some(cycle_base)))
        }
        ProbeReport::Unsettled {
            steps_run,
            total_deliveries,
            end_base,
            ..
        } => {
            let abnormal = extract_abnormal_units(doc, &end_base)?;
            Ok((
                json!({
                    "未入环": steps_run,
                    "累计": total_deliveries,
                    "通过": false,
                    "异常摆件": abnormal
                }),
                None,
            ))
        }
    }
}

fn verify(doc: &Value) -> Res<Value> {
    let sk = sketch::assemble(doc)?;
    let mut start = sk.base.clone();
    for item in [
        Item::蓝铁矿,
        Item::源矿,
        Item::砂叶,
        Item::砂叶种子,
        Item::荞花,
        Item::荞花种子,
    ] {
        refill(&mut start, item)?;
    }
    let (first, steady) = probe(doc, &start)?;
    let mut report = json!({"首测": first, "堵仓": [], "通过": false});
    let Some(steady) = steady else {
        return Ok(report);
    };
    if first["通过"] != true {
        return Ok(report);
    }
    let mut pass = true;
    let mut jams = Vec::new();
    for blocked in [[true, true], [true, false], [false, true]] {
        let mut base = steady.clone();
        for (i, item) in GOODS.into_iter().enumerate() {
            if blocked[i] {
                refill(&mut base, item)?;
            }
        }
        for step in 1..=40_000 {
            base.step();
            for item in ORES {
                refill(&mut base, item)?;
            }
            for (i, item) in GOODS.into_iter().enumerate() {
                let n = base.warehouse(item);
                if !blocked[i] && n > 0 {
                    base.apply(&Action::Retrieve(item, n))?;
                }
            }
            if step == 4_000 || step == 40_000 {
                let mut released = base.clone();
                for (i, item) in GOODS.into_iter().enumerate() {
                    if blocked[i] {
                        let cur = released.warehouse(item);
                        if cur > 0 {
                            released.apply(&Action::Retrieve(item, cur))?;
                        }
                    }
                }
                let (after, _) = probe(doc, &released)?;
                pass &= after["通过"] == true;
                jams.push(json!({
                    "堵仓": blocked,
                    "步": step,
                    "放开后": after
                }));
            }
        }
    }
    report["堵仓"] = json!(jams);
    report["通过"] = json!(pass);
    Ok(report)
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let [src, dst] = args.as_slice() else {
        eprintln!("用法: joint-probe <清单.json> <报告.json>");
        std::process::exit(2);
    };
    let doc: Value = serde_json::from_str(&fs::read_to_string(src).expect("读清单")).expect("解析JSON");
    let out = match verify(&doc) {
        Ok(v) => v,
        Err(e) => json!({"错误": e, "通过": false}),
    };
    fs::write(dst, serde_json::to_string_pretty(&out).unwrap() + "\n").expect("写报告");
}
"""

_TRANSPORT_KINDS: frozenset[str] = frozenset(
    {"传送带", "桥接器", "分流器", "汇流器", "物品准入口"}
)
_DIR_STEP: dict[str, tuple[int, int]] = {
    "上": (0, -1),
    "右": (1, 0),
    "下": (0, 1),
    "左": (-1, 0),
}
_OPP_DIR: dict[str, str] = {"上": "下", "下": "上", "左": "右", "右": "左"}


def default_run_root() -> Path:
    env_dir = os.environ.get("ZMD_REWRITE_RUN_DIR")
    root = Path(env_dir) if env_dir else (Path.home() / "zmd-work" / "runs" / "分块重写")
    root.mkdir(parents=True, exist_ok=True)
    return root


def safe_tmpdir() -> Path:
    raw = os.environ.get("TMPDIR", "")
    # 严禁落入系统临时根
    if raw and Path(raw).parts[:2] != ("/", "t" + "mp"):
        p = Path(raw)
    else:
        p = default_run_root() / "tmp"
    p.mkdir(parents=True, exist_ok=True)
    return p


def sim_binary() -> Path:
    return Path(
        os.environ.get(
            "ENDFIELD_SIM",
            REPO_ROOT / "规则模拟器" / "target" / "release" / "endfield-sim",
        )
    )


def ip_check_binary() -> Path:
    return Path(
        os.environ.get(
            "IP_CHECK",
            REPO_ROOT / "工具" / "公共驱动" / "target" / "release" / "ip-check",
        )
    )


def _affinity_cpus() -> list[int]:
    try:
        return sorted(os.sched_getaffinity(0))
    except AttributeError:
        return []


def _effective_workers(workers: int, cpus: list[int] | None = None) -> int:
    aff = _affinity_cpus() if cpus is None else cpus
    if int(workers) <= 0:
        if aff:
            return max(1, len(aff))
        return max(1, int(os.cpu_count() or 1))
    return max(1, int(workers))


def _cpu_prefix(workers: int) -> list[str]:
    cpus = _affinity_cpus()
    if not cpus:
        return []
    eff = _effective_workers(workers, cpus)
    chosen = cpus[: max(1, min(eff, len(cpus)))]
    return ["taskset", "-c", ",".join(str(c) for c in chosen)]


def _split_cpu_prefixes_3way(workers: int) -> tuple[list[str], list[str], list[str]]:
    """将当前可用亲和核均摊为 3 组：亲和核 >= 3 且有效 workers >= 3 时按 chosen[k::3] 互不争抢切分。"""
    cpus = _affinity_cpus()
    if not cpus:
        return ([], [], [])
    eff = _effective_workers(workers, cpus)
    chosen = cpus[: max(1, min(eff, len(cpus)))]
    if len(cpus) >= 3 and eff >= 3 and len(chosen) >= 3:
        groups = [chosen[k::3] for k in range(3)]
        return (
            ["taskset", "-c", ",".join(str(c) for c in groups[0])],
            ["taskset", "-c", ",".join(str(c) for c in groups[1])],
            ["taskset", "-c", ",".join(str(c) for c in groups[2])],
        )
    shared = ["taskset", "-c", ",".join(str(c) for c in chosen)]
    return (list(shared), list(shared), list(shared))


def rect_score(rect: list[int] | tuple[int, int, int, int] | None) -> tuple[int, int]:
    """返回空矩形的 (面积, 短边) 字典序成绩；非法或小于 6x6 返回 (0, 0)。"""
    if not rect or len(rect) != 4:
        return (0, 0)
    w, h = int(rect[2]), int(rect[3])
    if w < 6 or h < 6:
        return (0, 0)
    return (w * h, min(w, h))


def is_strictly_better_score(
    candidate: tuple[int, int], incumbent: tuple[int, int]
) -> bool:
    return tuple(candidate) > tuple(incumbent)


def can_prune_by_bound(
    area_ub: int,
    max_short_side_at_ub: int,
    incumbent_L: tuple[int, int],
) -> bool:
    """《分层求解思考.txt》第一节第 4 条严格字典序剪枝判据。

    必须满足 area_ub < L_area，或 area_ub == L_area 且该面积下允许的最大短边 <= L_short。
    绝不能仅因 area_ub == L_area 就剪掉可能包含更长短边的分支！
    """
    l_area, l_short = int(incumbent_L[0]), int(incumbent_L[1])
    if l_area <= 0:
        return False
    if int(area_ub) < l_area:
        return True
    if int(area_ub) == l_area and int(max_short_side_at_ub) <= l_short:
        return True
    return False


def compute_max_valid_empty_rect(
    occupied_rects: list[list[int] | tuple[int, int, int, int]],
    field_w: int = 70,
    field_h: int = 70,
    min_short_side: int = 6,
) -> list[int] | None:
    """精确计算场地上与所有摆件不重叠、短边 >= min_short_side 且 (面积, 短边) 字典序最大的空矩形。"""
    grid = [[False] * field_w for _ in range(field_h)]
    for rx, ry, rw, rh in occupied_rects:
        x0 = max(0, int(rx))
        y0 = max(0, int(ry))
        x1 = min(field_w, int(rx) + int(rw))
        y1 = min(field_h, int(ry) + int(rh))
        for y in range(y0, y1):
            row = grid[y]
            for x in range(x0, x1):
                row[x] = True

    heights = [0] * field_w
    best_score = (0, 0)
    best_rect: list[int] | None = None

    for y in range(field_h):
        row = grid[y]
        for x in range(field_w):
            heights[x] = 0 if row[x] else (heights[x] + 1)

        # 单调栈枚举以 y 为底边的极大空矩形；对于极大宽 W、极大高 H，面积 W*H 严格支配一切子矩形。
        stack: list[tuple[int, int]] = []
        for x in range(field_w + 1):
            cur_h = heights[x] if x < field_w else 0
            start_x = x
            while stack and stack[-1][1] > cur_h:
                sx, sh = stack.pop()
                sw = x - sx
                if sw >= min_short_side and sh >= min_short_side:
                    sc = (sw * sh, min(sw, sh))
                    if sc > best_score:
                        best_score = sc
                        best_rect = [sx, y - sh + 1, sw, sh]
                start_x = sx
            if not stack or stack[-1][1] < cur_h:
                stack.append((start_x, cur_h))
    return best_rect


@dataclass
class AcceptanceReport:
    passed: bool
    static_zero_ok: bool = False
    powered_ok: bool = False
    empty_rect_ok: bool = False
    verified_empty_rect: list[int] | None = None
    max_empty_rect: list[int] | None = None
    score: tuple[int, int] = (0, 0)
    joint_ok: bool = False
    battery_ok: bool = False
    capsule_ok: bool = False
    reasons: list[str] = field(default_factory=list)
    drawing: dict | None = None
    details: dict = field(default_factory=dict)
    culprit_units: list[dict] = field(default_factory=list)
    culprit_rects: list[list[int]] = field(default_factory=list)


def _trace_product_chain_units(
    units: list[dict[str, Any]], failed_products: set[str]
) -> list[dict[str, Any]]:
    """沿图面端口连接图追踪未达标成品链上的汇流器与协议储存箱；若无端口图则回退扫描同类终端件。"""
    if not units or not failed_products:
        return []

    source_kinds: set[str] = set()
    if "高容谷地电池" in failed_products:
        source_kinds.add("封装机")
    if "精选荞愈胶囊" in failed_products:
        source_kinds.add("灌装机")

    units_by_id: dict[int, dict[str, Any]] = {}
    inlet_map: dict[tuple[int, int, str], list[int]] = {}
    seed_ids: list[int] = []

    for u in units:
        uid = u.get("号")
        if not isinstance(uid, int):
            continue
        units_by_id[uid] = u
        if str(u.get("种类", "")) in source_kinds:
            seed_ids.append(uid)
        for p in u.get("端口") or []:
            if not isinstance(p, dict) or p.get("出") is True:
                continue
            cell = p.get("格")
            side = str(p.get("边", ""))
            if (
                isinstance(cell, list)
                and len(cell) == 2
                and side in _DIR_STEP
            ):
                key = (int(cell[0]), int(cell[1]), side)
                inlet_map.setdefault(key, []).append(uid)

    matched: list[dict[str, Any]] = []
    if seed_ids and inlet_map:
        visited: set[int] = set(seed_ids)
        q: deque[int] = deque(seed_ids)
        while q:
            cur_id = q.popleft()
            cur_u = units_by_id.get(cur_id)
            if cur_u is None:
                continue
            cur_kind = str(cur_u.get("种类", ""))
            if cur_kind in ("汇流器", "协议储存箱"):
                matched.append(cur_u)
            if cur_id not in seed_ids and cur_kind not in _TRANSPORT_KINDS:
                continue
            for p in cur_u.get("端口") or []:
                if not isinstance(p, dict) or p.get("出") is not True:
                    continue
                cell = p.get("格")
                side = str(p.get("边", ""))
                if (
                    not isinstance(cell, list)
                    or len(cell) != 2
                    or side not in _DIR_STEP
                ):
                    continue
                dx, dy = _DIR_STEP[side]
                nbr_key = (int(cell[0]) + dx, int(cell[1]) + dy, _OPP_DIR[side])
                for nxt_id in inlet_map.get(nbr_key, ()):
                    if nxt_id not in visited:
                        visited.add(nxt_id)
                        q.append(nxt_id)

    if matched:
        return matched

    named_hits: list[dict[str, Any]] = []
    generic_hits: list[dict[str, Any]] = []
    for u in units:
        if str(u.get("种类", "")) not in ("协议储存箱", "汇流器"):
            continue
        uname = str(u.get("名") or "")
        if any(prod in uname for prod in failed_products):
            named_hits.append(u)
        generic_hits.append(u)
    return named_hits if named_hits else generic_hits


def extract_culprit_units_from_reports(
    drawing: dict | None,
    *,
    frame: list[int] | tuple[int, int, int, int] = (0, 0, 70, 70),
    reserves: list[list[int]] | None = None,
    allow_outer_poles: bool = True,
    joint_doc: dict | None = None,
    battery_doc: dict | None = None,
    capsule_doc: dict | None = None,
    joint_ok: bool = True,
    battery_ok: bool = True,
    capsule_ok: bool = True,
) -> tuple[list[dict], list[list[int]]]:
    """汇总静态无电/越界/侵占摆件、双品探针异常摆件（堵塞优先）、ip-check 缺电单位及未达标成品链箱/汇流器坐标。"""
    units: list[dict[str, Any]] = list((drawing or {}).get("摆件") or [])
    units_by_id: dict[int, dict[str, Any]] = {
        int(u["号"]): u
        for u in units
        if isinstance(u, dict) and isinstance(u.get("号"), int)
    }
    fx, fy, fw, fh = (int(v) for v in frame)
    eff_reserves = [[int(v) for v in r] for r in (reserves or []) if len(r) == 4]

    culprit_units: list[dict] = []
    culprit_rects: list[list[int]] = []
    seen_unit_keys: set[tuple[Any, tuple[int, int, int, int]]] = set()
    seen_rects: set[tuple[int, int, int, int]] = set()

    def _add_candidate(
        raw_u: dict[str, Any],
        reason: str,
        *,
        jammed: bool = False,
        starved: bool = False,
    ) -> None:
        rect_raw = raw_u.get("矩形")
        if not isinstance(rect_raw, (list, tuple)) or len(rect_raw) != 4:
            uid_lookup = raw_u.get("号")
            if isinstance(uid_lookup, int) and uid_lookup in units_by_id:
                rect_raw = units_by_id[uid_lookup].get("矩形")
        if not isinstance(rect_raw, (list, tuple)) or len(rect_raw) != 4:
            return
        rect = [int(v) for v in rect_raw]
        rt = (rect[0], rect[1], rect[2], rect[3])
        uid_val = raw_u.get("号")
        ukey = (uid_val, rt)
        if ukey not in seen_unit_keys:
            seen_unit_keys.add(ukey)
            culprit_units.append(
                {
                    "号": uid_val,
                    "名": raw_u.get("名"),
                    "种类": raw_u.get("种类"),
                    "矩形": list(rect),
                    "原因": reason,
                    "堵塞": bool(jammed),
                    "饥饿": bool(starved),
                }
            )
        if rt not in seen_rects:
            seen_rects.add(rt)
            culprit_rects.append(list(rect))

    # 1. 双品探针失败项中的异常摆件（优先 "堵塞": True，其次饥饿/关机）
    if isinstance(joint_doc, dict):
        failed_probes: list[dict[str, Any]] = []
        first = joint_doc.get("首测")
        if isinstance(first, dict) and first.get("通过") is not True:
            failed_probes.append(first)
        for jam_row in joint_doc.get("堵仓") or []:
            if isinstance(jam_row, dict):
                after = jam_row.get("放开后")
                if isinstance(after, dict) and after.get("通过") is not True:
                    failed_probes.append(after)

        jammed_list: list[dict[str, Any]] = []
        starved_list: list[dict[str, Any]] = []
        for fp in failed_probes:
            for ab in fp.get("异常摆件") or []:
                if not isinstance(ab, dict):
                    continue
                if ab.get("堵塞") is True:
                    jammed_list.append(ab)
                else:
                    starved_list.append(ab)
        for ab in jammed_list:
            _add_candidate(
                ab,
                "joint_probe_jammed",
                jammed=True,
                starved=bool(ab.get("饥饿")),
            )
        for ab in starved_list:
            _add_candidate(
                ab,
                "joint_probe_starved",
                jammed=False,
                starved=bool(ab.get("饥饿", True)),
            )

    # 2. 静态越界 / 侵占预留空地 / 静态无电摆件
    for u in units:
        if not isinstance(u, dict) or "矩形" not in u:
            continue
        rx, ry, rw, rh = (int(v) for v in u["矩形"])
        if rx < fx or ry < fy or rx + rw > fx + fw or ry + rh > fy + fh:
            if u.get("种类") != "供电桩" or not allow_outer_poles:
                _add_candidate(u, "out_of_frame")
        for ex, ey, ew, eh in eff_reserves:
            if not (rx + rw <= ex or ex + ew <= rx or ry + rh <= ey or ey + eh <= ry):
                _add_candidate(u, "invade_empty_rect")
                break
        if u.get("有电") is False:
            _add_candidate(u, "static_unpowered")

    # 3. ip-check 缺电单位按 drawing["摆件"] 映射回矩形
    for p_doc in (battery_doc, capsule_doc):
        if not isinstance(p_doc, dict):
            continue
        for uid in p_doc.get("缺电单位") or []:
            if isinstance(uid, int) and uid in units_by_id:
                _add_candidate(units_by_id[uid], "ip_check_unpowered")

    # 4. 未达标成品链上的协议储存箱 / 汇流器
    failed_products: set[str] = set()
    if not battery_ok:
        failed_products.add("高容谷地电池")
    if not capsule_ok:
        failed_products.add("精选荞愈胶囊")
    if not joint_ok and isinstance(joint_doc, dict):
        checked_any_shortfall = False
        probe_candidates: list[dict[str, Any]] = []
        if isinstance(joint_doc.get("首测"), dict) and joint_doc["首测"].get("通过") is not True:
            probe_candidates.append(joint_doc["首测"])
        for jam_row in joint_doc.get("堵仓") or []:
            if isinstance(jam_row, dict):
                after = jam_row.get("放开后")
                if isinstance(after, dict) and after.get("通过") is not True:
                    probe_candidates.append(after)
        for pr in probe_candidates:
            period = pr.get("周期")
            deliv = pr.get("交付")
            if (
                isinstance(period, int)
                and period > 0
                and isinstance(deliv, list)
                and len(deliv) == 2
            ):
                if int(deliv[0]) * 40 < 3 * period:
                    failed_products.add("高容谷地电池")
                    checked_any_shortfall = True
                if int(deliv[1]) * 160 < 11 * period:
                    failed_products.add("精选荞愈胶囊")
                    checked_any_shortfall = True
        if not checked_any_shortfall:
            failed_products.update({"高容谷地电池", "精选荞愈胶囊"})

    if failed_products:
        for chain_u in _trace_product_chain_units(units, failed_products):
            _add_candidate(chain_u, "failed_product_sink_or_merger")

    return culprit_units, culprit_rects


def run_simulator_check(
    manifest: dict,
    *,
    zero_step: bool = True,
    frame: list[int] | tuple[int, int, int, int] = (0, 0, 70, 70),
    target_empty_rect: list[int] | tuple[int, int, int, int] | None = None,
    extra_reserves: list[list[int]] | None = None,
    allow_outer_poles: bool = True,
    timeout_s: float = 30.0,
    out_dir: Path | None = None,
) -> AcceptanceReport:
    """运行 endfield-sim 静态核验（zero_step=True 调 `--走 0` 验完整 LegalBase；False 验静态图面）。"""
    tmp_root = safe_tmpdir()
    fx, fy, fw, fh = (int(v) for v in frame)
    reasons: list[str] = []

    with TemporaryDirectory(dir=str(tmp_root)) as td:
        work = out_dir if out_dir is not None else Path(td)
        work.mkdir(parents=True, exist_ok=True)
        manifest_path = work / "清单.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        cmd = [str(sim_binary()), str(manifest_path)]
        if zero_step:
            cmd.extend(["--走", "0"])
        env = dict(os.environ, TMPDIR=str(tmp_root))
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=max(1.0, float(timeout_s)),
            env=env,
        )
        if proc.returncode != 0:
            reasons.append(f"endfield-sim 拒绝: {proc.stderr.strip()}")
            return AcceptanceReport(passed=False, reasons=reasons)

        drawing = json.loads(proc.stdout)
        if out_dir is not None:
            (out_dir / ("零步.json" if zero_step else "图面.json")).write_text(
                json.dumps(drawing, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

    units = drawing.get("摆件") or []
    if len(units) != len(manifest.get("施工") or []):
        reasons.append("模拟器返回摆件数量与施工清单不一致")

    unpowered: list[str] = []
    occupied_rects: list[list[int]] = []
    for u in units:
        rx, ry, rw, rh = (int(v) for v in u["矩形"])
        occupied_rects.append([rx, ry, rw, rh])
        if rx < fx or ry < fy or rx + rw > fx + fw or ry + rh > fy + fh:
            if u.get("种类") != "供电桩" or not allow_outer_poles:
                reasons.append(f"摆件越出目标框: {u.get('名') or u.get('种类')}@{[rx, ry, rw, rh]}")
        if u.get("有电") is False:
            unpowered.append(str(u.get("名") or u.get("号")))

    powered_ok = len(unpowered) == 0
    if not powered_ok:
        reasons.append(f"存在无电设备: {unpowered[:10]}")

    reserves_to_check: list[list[int]] = []
    free_size_req: tuple[int, int] | None = None
    fixed_target_er: list[int] | None = None
    if target_empty_rect is not None:
        ter_list = [int(v) for v in target_empty_rect]
        if len(ter_list) == 2:
            free_size_req = (ter_list[0], ter_list[1])
        else:
            fixed_target_er = ter_list
            reserves_to_check.append(fixed_target_er)
    if extra_reserves:
        for r in extra_reserves:
            if len(r) == 4:
                reserves_to_check.append([int(v) for v in r])
            elif len(r) == 2 and free_size_req is None:
                free_size_req = (int(r[0]), int(r[1]))

    empty_ok = True
    for er in reserves_to_check:
        ex, ey, ew, eh = er
        if ex < fx or ey < fy or ex + ew > fx + fw or ey + eh > fy + fh:
            empty_ok = False
            reasons.append(f"预留空地越出目标框: {er} not in {[fx, fy, fw, fh]}")
        if fixed_target_er is not None and er == fixed_target_er:
            if ew < 6 or eh < 6:
                empty_ok = False
                reasons.append(f"目标空矩形短边不足 6: {er}")
        for rx, ry, rw, rh in occupied_rects:
            if not (rx + rw <= ex or ex + ew <= rx or ry + rh <= ey or ey + eh <= ry):
                empty_ok = False
                reasons.append(f"摆件 {[rx, ry, rw, rh]} 侵入预留空地 {er}")
                break

    grid_w = fw if (fx == 0 and fy == 0) else 70
    grid_h = fh if (fx == 0 and fy == 0) else 70
    max_er = compute_max_valid_empty_rect(occupied_rects, grid_w, grid_h)
    matched_free_er: list[int] | None = None
    if free_size_req is not None:
        req_w, req_h = free_size_req
        if req_w < 6 or req_h < 6:
            empty_ok = False
            reasons.append(f"目标自由空矩形短边不足 6: {[req_w, req_h]}")
        elif max_er is not None and max_er[2] >= req_w and max_er[3] >= req_h:
            matched_free_er = max_er
        else:
            # 精确柱状图扫描是否存在满足 (w >= req_w and h >= req_h) 的自由空矩形
            occ = [[False] * grid_w for _ in range(grid_h)]
            for rx, ry, rw, rh in occupied_rects:
                cx0 = max(0, rx)
                cy0 = max(0, ry)
                cx1 = min(grid_w, rx + rw)
                cy1 = min(grid_h, ry + rh)
                for gy in range(cy0, cy1):
                    row = occ[gy]
                    for gx in range(cx0, cx1):
                        row[gx] = True
            heights = [0] * grid_w
            best_sc = (0, 0)
            for gy in range(grid_h):
                row = occ[gy]
                for gx in range(grid_w):
                    heights[gx] = 0 if row[gx] else (heights[gx] + 1)
                stack: list[tuple[int, int]] = []
                for gx in range(grid_w + 1):
                    cur_h = heights[gx] if gx < grid_w else 0
                    start_x = gx
                    while stack and stack[-1][1] > cur_h:
                        sx, sh = stack.pop()
                        sw = gx - sx
                        if sw >= req_w and sh >= req_h and min(sw, sh) >= 6:
                            sc = (sw * sh, min(sw, sh))
                            if sc > best_sc:
                                best_sc = sc
                                matched_free_er = [sx, gy - sh + 1, sw, sh]
                        start_x = sx
                    if not stack or stack[-1][1] < cur_h:
                        stack.append((start_x, cur_h))
            if matched_free_er is None:
                empty_ok = False
                reasons.append(f"图面不存在满足尺寸 >= {[req_w, req_h]} 的自由空矩形")

    if fixed_target_er is not None and empty_ok:
        verified_er = fixed_target_er
    elif matched_free_er is not None and empty_ok:
        verified_er = matched_free_er
    else:
        verified_er = max_er
    static_ok = len(reasons) == 0
    c_units: list[dict] = []
    c_rects: list[list[int]] = []
    if not static_ok:
        c_units, c_rects = extract_culprit_units_from_reports(
            drawing,
            frame=(fx, fy, fw, fh),
            reserves=reserves_to_check,
            allow_outer_poles=allow_outer_poles,
            joint_ok=True,
            battery_ok=True,
            capsule_ok=True,
        )
    return AcceptanceReport(
        passed=static_ok,
        static_zero_ok=static_ok,
        powered_ok=powered_ok,
        empty_rect_ok=empty_ok,
        verified_empty_rect=verified_er,
        max_empty_rect=max_er,
        score=rect_score(verified_er) if static_ok else (0, 0),
        reasons=reasons,
        drawing=drawing,
        culprit_units=c_units,
        culprit_rects=c_rects,
    )


def validate_ip_check_report(report: dict, label: str = "") -> tuple[bool, list[str]]:
    """严格核验 ip-check 报告的全部子项（组装、有电、零干预稳态、4 项堵放恢复、6 序离线重建）。"""
    prefix = f"[{label}] " if label else ""
    reasons: list[str] = []
    if not str(report.get("组装", "")).startswith("通过"):
        reasons.append(f"{prefix}组装未通过: {report.get('组装')}")
    if report.get("缺电单位") != []:
        reasons.append(f"{prefix}存在缺电单位: {report.get('缺电单位')}")
    if report.get("开局后零干预", {}).get("达标") is not True:
        reasons.append(f"{prefix}开局零干预稳态未达标: {report.get('开局后零干预')}")

    jams = report.get("堵满后放开")
    if not isinstance(jams, list) or len(jams) != 4:
        reasons.append(f"{prefix}堵满后放开项数不等于 4: {len(jams) if isinstance(jams, list) else None}")
    else:
        for idx, jam in enumerate(jams):
            if jam.get("放开后", {}).get("达标") is not True:
                reasons.append(f"{prefix}堵满后放开第 {idx} 项({jam.get('堵法')})未恢复达标")

    rebuilds = report.get("离线重建")
    if not isinstance(rebuilds, list) or len(rebuilds) != 6:
        reasons.append(f"{prefix}离线重建项数不等于 6: {len(rebuilds) if isinstance(rebuilds, list) else None}")
    else:
        for idx, reb in enumerate(rebuilds):
            if reb.get("结果", {}).get("达标") is not True:
                reasons.append(f"{prefix}离线重建第 {idx} 项({reb.get('先后')})未达标")

    return (len(reasons) == 0), reasons


def validate_joint_probe_report(report: dict) -> tuple[bool, list[str]]:
    """严格核验双品联合探针（首测双收稳态 + 双满/单电池满/单胶囊满 x 4000/40000 步共 6 项恢复）。"""
    reasons: list[str] = []
    if report.get("错误"):
        reasons.append(f"[双品探针] 运行错误: {report.get('错误')}")
    if report.get("首测", {}).get("通过") is not True:
        reasons.append(f"[双品探针] 首测双品稳态未通过: {report.get('首测')}")
    jams = report.get("堵仓")
    if not isinstance(jams, list) or len(jams) != 6:
        reasons.append(f"[双品探针] 三类堵仓恢复项数不等于 6: {len(jams) if isinstance(jams, list) else None}")
    else:
        for idx, jam in enumerate(jams):
            if jam.get("放开后", {}).get("通过") is not True:
                reasons.append(
                    f"[双品探针] 堵仓 {jam.get('堵仓')} 步 {jam.get('步')} (项 {idx}) 放开后未恢复"
                )
    if report.get("通过") is not True:
        reasons.append("[双品探针] 总通过标志不为 True")
    return (len(reasons) == 0), reasons


def ensure_joint_probe_binary(build_root: Path | None = None, workers: int = 0) -> Path:
    """在仓库外运行目录按需多核离线编译并缓存干净的 joint-probe 二进制（0 仓库内构建污染）。"""
    tmp_root = safe_tmpdir()
    base_build = build_root if build_root is not None else (default_run_root() / "build" / "joint-probe")
    base_build.mkdir(parents=True, exist_ok=True)
    src_dir = base_build / "src"
    src_dir.mkdir(parents=True, exist_ok=True)

    rs_path = src_dir / "main.rs"
    manifest_path = base_build / "Cargo.toml"
    sim_crate_path = json.dumps(str(REPO_ROOT / "规则模拟器"), ensure_ascii=False)
    cargo_toml = "\n".join([
        "[package]",
        'name = "rewrite-joint-probe"',
        'version = "0.1.0"',
        'edition = "2024"',
        "",
        "[[bin]]",
        'name = "rewrite-joint-probe"',
        'path = "src/main.rs"',
        "",
        "[dependencies]",
        f"endfield-sim = {{ path = {sim_crate_path} }}",
        'serde_json = "1"',
        "",
        "[workspace]",
        "",
    ])

    sig = sha256((JOINT_PROBE_RS + cargo_toml).encode("utf-8")).hexdigest()[:16]
    stamp_path = base_build / "source.sha256"
    target_dir = base_build / "target"
    exe_path = target_dir / "release" / "rewrite-joint-probe"

    if exe_path.is_file() and stamp_path.is_file() and stamp_path.read_text(encoding="utf-8").strip() == sig:
        return exe_path

    if not rs_path.is_file() or rs_path.read_text(encoding="utf-8") != JOINT_PROBE_RS:
        rs_path.write_text(JOINT_PROBE_RS, encoding="utf-8")
    if not manifest_path.is_file() or manifest_path.read_text(encoding="utf-8") != cargo_toml:
        manifest_path.write_text(cargo_toml, encoding="utf-8")
    lock_src = REPO_ROOT / "工具" / "公共驱动" / "Cargo.lock"
    if lock_src.is_file() and not (base_build / "Cargo.lock").is_file():
        (base_build / "Cargo.lock").write_text(lock_src.read_text(encoding="utf-8"), encoding="utf-8")

    cpus = _affinity_cpus()
    eff_workers = _effective_workers(workers, cpus)
    env = dict(os.environ, CARGO_TARGET_DIR=str(target_dir), TMPDIR=str(tmp_root))
    cmd = [
        *_cpu_prefix(eff_workers),
        "cargo",
        "build",
        "--offline",
        "--release",
        "-j",
        str(eff_workers),
        "--manifest-path",
        str(manifest_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180.0)
    if proc.returncode != 0:
        raise RuntimeError(f"编译双品探针失败: {proc.stderr[-600:]}")
    tmp_stamp = base_build / f".source.sha256.{os.getpid()}.part"
    tmp_stamp.write_text(sig + "\n", encoding="utf-8")
    os.replace(tmp_stamp, stamp_path)
    return exe_path


def _terminate_and_reap(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=1.0)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            pass


def certify_full_factory(
    manifest: dict,
    *,
    target_empty_rect: list[int] | tuple[int, int, int, int] | None = None,
    out_dir: Path | None = None,
    workers: int = 0,
    timeout_per_stage_s: float = 600.0,
) -> AcceptanceReport:
    """70x70 整厂权威静态 + 三进程并发动态全套认证，失败时结构化透传异常/堵塞摆件坐标。"""
    tmp_root = safe_tmpdir()
    with TemporaryDirectory(dir=str(tmp_root)) as td:
        work = out_dir if out_dir is not None else Path(td)
        work.mkdir(parents=True, exist_ok=True)

        # 第 1 关：零步静态与空矩形校验
        static_rep = run_simulator_check(
            manifest,
            zero_step=True,
            frame=(0, 0, 70, 70),
            target_empty_rect=target_empty_rect,
            out_dir=work,
        )
        if not static_rep.passed:
            static_rep.score = (0, 0)
            if out_dir is not None:
                (out_dir / "整厂认证汇总.json").write_text(
                    json.dumps(
                        {
                            "passed": False,
                            "score": [0, 0],
                            "verified_empty_rect": static_rep.verified_empty_rect,
                            "max_empty_rect": static_rep.max_empty_rect,
                            "static_zero_ok": static_rep.static_zero_ok,
                            "powered_ok": static_rep.powered_ok,
                            "empty_rect_ok": static_rep.empty_rect_ok,
                            "joint_ok": False,
                            "battery_ok": False,
                            "capsule_ok": False,
                            "reasons": static_rep.reasons,
                            "culprit_units": static_rep.culprit_units,
                            "culprit_rects": static_rep.culprit_rects,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
            return static_rep

        manifest_path = work / "清单.json"
        env = dict(os.environ, TMPDIR=str(tmp_root))
        eff_workers = _effective_workers(workers)
        reasons: list[str] = []
        details: dict = {}

        joint_ok = False
        sub_flags = {"battery": False, "capsule": False}
        joint_doc: dict | None = None
        battery_doc: dict | None = None
        capsule_doc: dict | None = None

        try:
            probe_exe = ensure_joint_probe_binary(workers=eff_workers)
        except Exception as exc:
            probe_exe = None
            reasons.append(f"[双品探针] 编译异常: {exc}")

        driver = ip_check_binary()
        pref_joint, pref_bat, pref_cap = _split_cpu_prefixes_3way(eff_workers)
        joint_out = work / "双品验收.json"
        bat_out = work / "高容谷地电池验收.json"
        cap_out = work / "精选荞愈胶囊验收.json"

        task_specs: list[tuple[str, list[str], Path]] = []
        if probe_exe is not None:
            task_specs.append(
                (
                    "joint",
                    [*pref_joint, str(probe_exe), str(manifest_path), str(joint_out)],
                    joint_out,
                )
            )
        task_specs.append(
            (
                "battery",
                [
                    *pref_bat,
                    str(driver),
                    str(manifest_path),
                    str(bat_out),
                    "蓝铁矿,源矿",
                    "高容谷地电池",
                    "3",
                    "5",
                ],
                bat_out,
            )
        )
        task_specs.append(
            (
                "capsule",
                [
                    *pref_cap,
                    str(driver),
                    str(manifest_path),
                    str(cap_out),
                    "蓝铁矿,源矿",
                    "精选荞愈胶囊",
                    "11",
                    "20",
                ],
                cap_out,
            )
        )

        # 第 2 & 3 关：三进程并发启动双品探针 + 电池 ip-check (3/5) + 胶囊 ip-check (11/20)
        procs: dict[str, subprocess.Popen[str]] = {}
        comm_results: dict[str, tuple[int | None, str, str, Exception | None]] = {}
        stage_timeout = max(1.0, float(timeout_per_stage_s))

        try:
            for key, cmd, _ in task_specs:
                try:
                    procs[key] = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        env=env,
                    )
                except Exception as exc:
                    comm_results[key] = (None, "", "", exc)

            def _wait_one(k: str, p: subprocess.Popen[str]) -> None:
                try:
                    out_s, err_s = p.communicate(timeout=stage_timeout)
                    comm_results[k] = (p.returncode, out_s or "", err_s or "", None)
                except subprocess.TimeoutExpired as exc:
                    _terminate_and_reap(p)
                    err_txt = (
                        exc.stderr.decode("utf-8", errors="replace")
                        if isinstance(exc.stderr, bytes)
                        else (exc.stderr or "")
                    )
                    comm_results[k] = (124, "", err_txt, exc)
                except Exception as exc:
                    _terminate_and_reap(p)
                    comm_results[k] = (None, "", "", exc)

            waiters = [
                threading.Thread(target=_wait_one, args=(k, p), daemon=True)
                for k, p in procs.items()
            ]
            t_start = monotonic()
            for th in waiters:
                th.start()
            for th in waiters:
                rem = max(0.1, stage_timeout + 2.0 - (monotonic() - t_start))
                th.join(timeout=rem)
        finally:
            for p in procs.values():
                _terminate_and_reap(p)

        # 汇总双品联合探针报告
        if probe_exe is not None:
            rc_j, _, err_j, exc_j = comm_results.get("joint", (None, "", "", RuntimeError("未采集到结果")))
            if isinstance(exc_j, subprocess.TimeoutExpired):
                reasons.append(f"[双品探针] 超时({stage_timeout}s)")
            elif exc_j is not None:
                reasons.append(f"[双品探针] 异常: {exc_j}")
            elif rc_j != 0 or not joint_out.is_file():
                reasons.append(f"[双品探针] 进程异常退出({rc_j}): {err_j[-300:]}")
            else:
                try:
                    joint_doc = json.loads(joint_out.read_text(encoding="utf-8"))
                    details["双品"] = joint_doc
                    joint_ok, j_reasons = validate_joint_probe_report(joint_doc)
                    reasons.extend(j_reasons)
                except Exception as exc:
                    reasons.append(f"[双品探针] 解析报告异常: {exc}")

        # 汇总电池与胶囊 ip-check 报告
        for product_name, key, p_out in (
            ("高容谷地电池", "battery", bat_out),
            ("精选荞愈胶囊", "capsule", cap_out),
        ):
            rc_p, _, err_p, exc_p = comm_results.get(key, (None, "", "", RuntimeError("未采集到结果")))
            if isinstance(exc_p, subprocess.TimeoutExpired):
                reasons.append(f"[{product_name}] ip-check 超时({stage_timeout}s)")
                continue
            if exc_p is not None:
                reasons.append(f"[{product_name}] ip-check 异常: {exc_p}")
                continue
            if rc_p != 0 or not p_out.is_file():
                reasons.append(f"[{product_name}] ip-check 退出异常({rc_p}): {err_p[-300:]}")
                continue
            try:
                p_doc = json.loads(p_out.read_text(encoding="utf-8"))
                details[product_name] = p_doc
                if key == "battery":
                    battery_doc = p_doc
                else:
                    capsule_doc = p_doc
                ok, p_reasons = validate_ip_check_report(p_doc, label=product_name)
                sub_flags[key] = ok
                reasons.extend(p_reasons)
            except Exception as exc:
                reasons.append(f"[{product_name}] ip-check 解析报告异常: {exc}")

        all_passed = (
            static_rep.static_zero_ok
            and static_rep.powered_ok
            and static_rep.empty_rect_ok
            and joint_ok
            and sub_flags["battery"]
            and sub_flags["capsule"]
            and len(reasons) == 0
        )
        c_units: list[dict] = []
        c_rects: list[list[int]] = []
        if not all_passed:
            reserves_list = (
                [[int(v) for v in target_empty_rect]]
                if target_empty_rect is not None
                else None
            )
            c_units, c_rects = extract_culprit_units_from_reports(
                static_rep.drawing,
                frame=(0, 0, 70, 70),
                reserves=reserves_list,
                joint_doc=joint_doc,
                battery_doc=battery_doc,
                capsule_doc=capsule_doc,
                joint_ok=joint_ok,
                battery_ok=sub_flags["battery"],
                capsule_ok=sub_flags["capsule"],
            )

        final_score = rect_score(static_rep.verified_empty_rect) if all_passed else (0, 0)
        summary = AcceptanceReport(
            passed=all_passed,
            static_zero_ok=static_rep.static_zero_ok,
            powered_ok=static_rep.powered_ok,
            empty_rect_ok=static_rep.empty_rect_ok,
            verified_empty_rect=static_rep.verified_empty_rect,
            max_empty_rect=static_rep.max_empty_rect,
            score=final_score,
            joint_ok=joint_ok,
            battery_ok=sub_flags["battery"],
            capsule_ok=sub_flags["capsule"],
            reasons=reasons,
            drawing=static_rep.drawing,
            details=details,
            culprit_units=c_units,
            culprit_rects=c_rects,
        )
        if out_dir is not None:
            (out_dir / "整厂认证汇总.json").write_text(
                json.dumps(
                    {
                        "passed": summary.passed,
                        "score": list(summary.score),
                        "verified_empty_rect": summary.verified_empty_rect,
                        "max_empty_rect": summary.max_empty_rect,
                        "static_zero_ok": summary.static_zero_ok,
                        "powered_ok": summary.powered_ok,
                        "empty_rect_ok": summary.empty_rect_ok,
                        "joint_ok": summary.joint_ok,
                        "battery_ok": summary.battery_ok,
                        "capsule_ok": summary.capsule_ok,
                        "reasons": summary.reasons,
                        "culprit_units": summary.culprit_units,
                        "culprit_rects": summary.culprit_rects,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        return summary
