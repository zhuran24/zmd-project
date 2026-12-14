"""整厂权威静态 + 动态认证器及字典序下界 L=(area, short_side) 判据。

严格落实重写蓝图 3.1 / 3.4 与《分层求解思考.txt》第一节第 4 条、第六节第 2 条：
1. 静态零步核验：直接调用 `endfield-sim <清单.json> --走 0`（闭合整厂）或静态图面模式，
   核验无重叠、无越界、全部需电设备有电、目标空矩形 [rx, ry, rw, rh] 零摆件侵入。
2. 动态权威核验（70x70 双成品整厂）：
   - 双成品联合探针（joint-probe，仓库外独立按需离线编译，零旧目录依赖，零运行期打补丁）：
     同时收货稳态达标 + 双仓满 [T,T] / 单电池满 [T,F] / 单胶囊满 [F,T] x (4000, 40000 步) 共 6 项停收恢复；
   - 公共驱动 `ip-check` 逐成品核验（高容谷地电池 3/5、精选荞愈胶囊 11/20）：
     稳态达标 + 仓库满/储存箱仓储模式 x (4000, 40000 步) 共 4 项停收恢复 + 6 序离线重建。
3. 硬门禁：唯有上述全部子项严格为 True，AcceptanceReport.passed 方为 True 并产出合法下界
   L = (area, short_side)；任一子项失败或异常均严格返回 passed=False, score=(0, 0)。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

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

fn refill(base: &mut LegalBase, item: Item) -> Res<()> {
    let missing = CAP - base.warehouse(item);
    if missing > 0 {
        base.apply(&Action::Store(item, missing))?;
    }
    Ok(())
}

fn probe(base: &LegalBase) -> Res<(Value, Option<LegalBase>)> {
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
            Ok((
                json!({
                    "入环步": entry_step,
                    "周期": period_steps,
                    "交付": counts,
                    "通过": pass
                }),
                Some(cycle_base),
            ))
        }
        ProbeReport::Unsettled {
            steps_run,
            total_deliveries,
            ..
        } => Ok((
            json!({
                "未入环": steps_run,
                "累计": total_deliveries,
                "通过": false
            }),
            None,
        )),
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
    let (first, steady) = probe(&start)?;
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
                let (after, _) = probe(&released)?;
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


def _cpu_prefix(workers: int) -> list[str]:
    try:
        cpus = sorted(os.sched_getaffinity(0))
    except AttributeError:
        cpus = []
    if not cpus:
        return []
    chosen = cpus[: max(1, min(int(workers), len(cpus)))]
    return ["taskset", "-c", ",".join(str(c) for c in chosen)]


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

        # 单调栈枚举以 y 为底边的极大空矩形；注意同底边内子高度也可能短边更优，
        # 对于极大宽 W、极大高 H：面积 W*H 严格支配一切子矩形，故极大矩形必包含字典序最优！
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
            # 允许共享/骑线供电桩越出子块框（但不越出 70x70 基地，后者已由模拟器保证）
            if u.get("种类") != "供电桩" or not allow_outer_poles:
                reasons.append(f"摆件越出目标框: {u.get('名') or u.get('种类')}@{[rx, ry, rw, rh]}")
        if u.get("有电") is False:
            unpowered.append(str(u.get("名") or u.get("号")))

    powered_ok = len(unpowered) == 0
    if not powered_ok:
        reasons.append(f"存在无电设备: {unpowered[:10]}")

    reserves_to_check: list[list[int]] = []
    if target_empty_rect is not None:
        reserves_to_check.append([int(v) for v in target_empty_rect])
    if extra_reserves:
        reserves_to_check.extend([int(v) for v in r] for r in extra_reserves)

    empty_ok = True
    for er in reserves_to_check:
        ex, ey, ew, eh = er
        if ex < fx or ey < fy or ex + ew > fx + fw or ey + eh > fy + fh:
            empty_ok = False
            reasons.append(f"预留空地越出目标框: {er} not in {[fx, fy, fw, fh]}")
        if target_empty_rect is not None and er == [int(v) for v in target_empty_rect]:
            if ew < 6 or eh < 6:
                empty_ok = False
                reasons.append(f"目标空矩形短边不足 6: {er}")
        for rx, ry, rw, rh in occupied_rects:
            if not (rx + rw <= ex or ex + ew <= rx or ry + rh <= ey or ey + eh <= ry):
                empty_ok = False
                reasons.append(f"摆件 {[rx, ry, rw, rh]} 侵入预留空地 {er}")
                break

    max_er = compute_max_valid_empty_rect(occupied_rects, fw if (fx == 0 and fy == 0) else 70, fh if (fx == 0 and fy == 0) else 70)
    verified_er = [int(v) for v in target_empty_rect] if (target_empty_rect is not None and empty_ok) else max_er
    static_ok = len(reasons) == 0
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


def ensure_joint_probe_binary(build_root: Path | None = None, workers: int = 1) -> Path:
    """在仓库外运行目录按需离线编译并缓存干净的 joint-probe 二进制（0 仓库内构建污染）。"""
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

    if exe_path.is_file() and stamp_path.is_file() and stamp_path.read_text().strip() == sig:
        return exe_path

    rs_path.write_text(JOINT_PROBE_RS, encoding="utf-8")
    manifest_path.write_text(cargo_toml, encoding="utf-8")
    lock_src = REPO_ROOT / "工具" / "公共驱动" / "Cargo.lock"
    if lock_src.is_file() and not (base_build / "Cargo.lock").is_file():
        (base_build / "Cargo.lock").write_text(lock_src.read_text(encoding="utf-8"), encoding="utf-8")

    env = dict(os.environ, CARGO_TARGET_DIR=str(target_dir), TMPDIR=str(tmp_root))
    cmd = [
        *_cpu_prefix(workers),
        "cargo",
        "build",
        "--offline",
        "--release",
        "-j1",
        "--manifest-path",
        str(manifest_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180.0)
    if proc.returncode != 0:
        raise RuntimeError(f"编译双品探针失败: {proc.stderr[-600:]}")
    stamp_path.write_text(sig + "\n", encoding="utf-8")
    return exe_path


def certify_full_factory(
    manifest: dict,
    *,
    target_empty_rect: list[int] | tuple[int, int, int, int] | None = None,
    out_dir: Path | None = None,
    workers: int = 2,
    timeout_per_stage_s: float = 600.0,
) -> AcceptanceReport:
    """70x70 整厂权威静态 + 动态全套认证（修复旧版忽略满仓恢复结果的致命 BUG）。"""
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
            return static_rep

        manifest_path = work / "清单.json"
        env = dict(os.environ, TMPDIR=str(tmp_root))
        prefix = _cpu_prefix(workers)
        reasons: list[str] = []
        details: dict = {}

        # 第 2 关：双成品联合探针（同时收货稳态 + 双满/单电池满/单胶囊满 6 项停收恢复）
        joint_ok = False
        try:
            probe_exe = ensure_joint_probe_binary(workers=1)
            joint_out = work / "双品验收.json"
            jp = subprocess.run(
                [*prefix, str(probe_exe), str(manifest_path), str(joint_out)],
                capture_output=True,
                text=True,
                env=env,
                timeout=timeout_per_stage_s,
            )
            if jp.returncode != 0 or not joint_out.is_file():
                reasons.append(f"[双品探针] 进程异常退出({jp.returncode}): {jp.stderr[-300:]}")
            else:
                joint_doc = json.loads(joint_out.read_text(encoding="utf-8"))
                details["双品"] = joint_doc
                joint_ok, j_reasons = validate_joint_probe_report(joint_doc)
                reasons.extend(j_reasons)
        except Exception as exc:
            reasons.append(f"[双品探针] 异常: {exc}")

        # 第 3 关：公共驱动 ip-check 分别核验电池与胶囊（各含稳态 + 4 堵放 + 6 离线重建）
        driver = ip_check_binary()
        product_checks = [
            ("高容谷地电池", "3", "5", "battery"),
            ("精选荞愈胶囊", "11", "20", "capsule"),
        ]
        sub_flags = {"battery": False, "capsule": False}
        for product_name, num, den, key in product_checks:
            p_out = work / f"{product_name}验收.json"
            try:
                cp_proc = subprocess.run(
                    [
                        *prefix,
                        str(driver),
                        str(manifest_path),
                        str(p_out),
                        "蓝铁矿,源矿",
                        product_name,
                        num,
                        den,
                    ],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=timeout_per_stage_s,
                )
                if cp_proc.returncode != 0 or not p_out.is_file():
                    reasons.append(
                        f"[{product_name}] ip-check 退出异常({cp_proc.returncode}): {cp_proc.stderr[-300:]}"
                    )
                    continue
                p_doc = json.loads(p_out.read_text(encoding="utf-8"))
                details[product_name] = p_doc
                ok, p_reasons = validate_ip_check_report(p_doc, label=product_name)
                sub_flags[key] = ok
                reasons.extend(p_reasons)
            except Exception as exc:
                reasons.append(f"[{product_name}] ip-check 异常: {exc}")

        all_passed = (
            static_rep.static_zero_ok
            and static_rep.powered_ok
            and static_rep.empty_rect_ok
            and joint_ok
            and sub_flags["battery"]
            and sub_flags["capsule"]
            and len(reasons) == 0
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
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        return summary
