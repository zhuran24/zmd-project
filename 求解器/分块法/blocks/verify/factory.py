"""全厂静态 + 模拟器零步组装 + 三态并发动态稳态/堵仓恢复验收（离线重建默认关闭，可显式开启）。"""

from __future__ import annotations

from collections import Counter
from fractions import Fraction
from time import monotonic
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from ..catalog import BASE_SIDE, MIN_EMPTY_SIDE, RATE, TARGET_RATES
from ..paths import ROOT, outside_repo
from ..contract import BlockContract, GridLayout, Point, Rect, pole_body
from .check import VerifyUndecidedError, check
from .geometry import find_empty_rect

_RECOVERY_STEPS = (4000, 40000)
_SINGLE_JAM_CASES = frozenset(
    (mode, steps) for mode in ("仓库满", "储存箱仓储模式") for steps in _RECOVERY_STEPS
)
_JOINT_JAM_CASES = frozenset(
    (blocked, steps)
    for blocked in ((True, True), (True, False), (False, True))
    for steps in _RECOVERY_STEPS
)
_OFFLINE_ORDERS = Counter({"原序": 1, "倒序": 1, "随机": 4})


def _work_root() -> Path:
    root = outside_repo(
        Path(os.environ.get("BLOCKS_BUILD_DIR", Path.home() / "zmd-work/build/blocks"))
    )
    root.mkdir(parents=True, exist_ok=True)
    return root


def _remaining(deadline):
    left = deadline - monotonic()
    if left <= 0:
        raise TimeoutError("整厂验收预算耗尽")
    return left


def _binary(env_var: str, crate: Path, name: str, deadline: float) -> Path:
    override = os.environ.get(env_var)
    if override:
        path = Path(override).resolve()
    else:
        # 由 Cargo 自己核对源码和依赖指纹。始终按同一个目标目录构建和读取。
        target = outside_repo(Path(os.environ.get("CARGO_TARGET_DIR", _work_root() / "cargo")))
        cmd = [
            "cargo",
            "build",
            "--release",
            "--locked",
            "--offline",
            "--quiet",
            "--jobs",
            "2",
            "--manifest-path",
            str(crate / "Cargo.toml"),
            "--bin",
            name,
            "--target-dir",
            str(target),
        ]
        subprocess.run(cmd, check=True, timeout=_remaining(deadline))
        path = target / "release" / name
    if not path.is_file() or not os.access(path, os.X_OK):
        raise FileNotFoundError(f"找不到可执行的 {name}，请检查 {env_var} 或 Cargo 输出 {path}")
    return path


def prepare(timeout_s=180.0):
    """单独预编译三个运行工具，便于在计时实验前准备环境。"""
    end = monotonic() + timeout_s
    drivers = ROOT / "工具" / "公共驱动"
    return (
        _binary("ENDFIELD_SIM", ROOT / "规则模拟器", "endfield-sim", end),
        _binary("IP_CHECK", drivers, "ip-check", end),
        _binary("BLOCKS_JOINT_PROBE", drivers, "joint-probe", end),
    )


def validate_joint_report(doc: dict) -> tuple[Literal["PASSED", "FAILED", "UNDECIDED"], list[str]]:
    """三态解析双品联合探针报告：未入环归入 UNDECIDED，入环不达标或组装错误归入 FAILED。"""
    if "错误" in doc:
        return "FAILED", [f"[双品] 错误: {doc['错误']}"]
    first = doc.get("首测", {})
    if "未入环" in first:
        return "UNDECIDED", [f"[双品] 首测在步限内未入环: {first}"]
    if first.get("通过") is not True:
        return "FAILED", [f"[双品] 首测稳态未达标: {first}"]

    jams = doc.get("堵仓")
    if not isinstance(jams, list) or len(jams) != len(_JOINT_JAM_CASES):
        return "FAILED", ["[双品] 堵仓恢复测试项不完整"]

    reasons: list[str] = []
    undecided = False
    seen = set()
    for row in jams:
        blocked = tuple(bool(x) for x in row.get("堵仓", ()))
        step = row.get("步")
        seen.add((blocked, step))
        after = row.get("放开后", {})
        if "未入环" in after:
            undecided = True
            reasons.append(f"[双品] 堵仓 {blocked}@{step} 放开后未入环")
        elif after.get("通过") is not True:
            return "FAILED", [f"[双品] 堵仓 {blocked}@{step} 放开后未恢复"]

    if seen != _JOINT_JAM_CASES:
        return "FAILED", ["[双品] 堵仓恢复组合未全覆盖"]
    if undecided:
        return "UNDECIDED", reasons
    return ("PASSED", []) if doc.get("通过") is True else ("FAILED", ["[双品] 探针未通过"])


def validate_ip_report(
    doc: dict,
    label: str,
    *,
    check_offline: bool = False,
) -> tuple[Literal["PASSED", "FAILED", "UNDECIDED"], list[str]]:
    """单品与整厂共用在线、离线两项判定，未执行的步骤不能当作失败。"""
    results = [_online_report(doc, label)]
    if check_offline:
        results.append(_offline_report(doc, label))
    return _combined_status(results), [msg for _, reasons in results for msg in reasons]


def _online_report(doc, label):
    if not str(doc.get("组装", "")).startswith("通过"):
        return "FAILED", [f"[{label}] 组装失败: {doc.get('组装')}"]
    if doc.get("缺电单位") != []:
        return "FAILED", [f"[{label}] 存在缺电单位: {doc.get('缺电单位')}"]

    first = doc.get("开局后零干预", {})
    if "未检出循环" in first:
        return "UNDECIDED", [f"[{label}] 开局零干预未检出循环: {first}"]
    if first.get("达标") is not True:
        return "FAILED", [f"[{label}] 零干预稳态未达标: {first}"]

    jams = doc.get("堵满后放开")
    if not isinstance(jams, list) or len(jams) != len(_SINGLE_JAM_CASES):
        return "FAILED", [f"[{label}] 堵满后放开项数不等于 4"]

    undecided_reasons: list[str] = []
    seen = set()
    for row in jams:
        mode = row.get("堵法")
        held = row.get("堵住", {})
        steps = held.get("堵住步数") if isinstance(held, dict) else None
        seen.add((mode, steps))
        after = row.get("放开后", {})
        if "未检出循环" in after:
            undecided_reasons.append(f"[{label}] {mode}@{steps} 放开后未检出循环")
        elif after.get("达标") is not True:
            return "FAILED", [f"[{label}] {mode}@{steps} 放开后未恢复"]

    if seen != _SINGLE_JAM_CASES:
        return "FAILED", [f"[{label}] 堵满方式或步数覆盖不全: {seen}"]

    if undecided_reasons:
        return "UNDECIDED", undecided_reasons
    return "PASSED", []


def _offline_report(doc, label):
    # ip-check 在组装失败或首测未入环时就返回。正常完成后仍须给齐六种顺序。
    if "离线重建" not in doc:
        if not str(doc.get("组装", "")).startswith("通过"):
            return "UNDECIDED", [f"[{label}] 未通过组装，离线重建未执行"]
        if "未检出循环" in doc.get("开局后零干预", {}):
            return "UNDECIDED", [f"[{label}] 首测未入环，离线重建未执行"]
    undecided_reasons = []
    rebuilds = doc.get("离线重建")
    if (
        not isinstance(rebuilds, list)
        or Counter(r.get("先后") for r in rebuilds) != _OFFLINE_ORDERS
    ):
        return "FAILED", [f"[{label}] 六序离线重建覆盖不全"]
    for r in rebuilds:
        res = r.get("结果", {})
        if isinstance(res, dict) and "离线重建" in res:
            return "FAILED", [f"[{label}] 离线重建({r.get('先后')})报错: {res['离线重建']}"]
        if isinstance(res, dict) and "未检出循环" in res:
            undecided_reasons.append(f"[{label}] 离线重建({r.get('先后')})未检出循环")
        elif not (isinstance(res, dict) and res.get("达标") is True):
            return "FAILED", [f"[{label}] 离线重建({r.get('先后')})未达标"]

    if undecided_reasons:
        return "UNDECIDED", undecided_reasons
    return "PASSED", []


def _pack_result(
    status: Literal["PASSED", "FAILED", "UNDECIDED"],
    best_rect: Rect | None,
    reasons: list[str],
    evidence: dict,
) -> dict:
    passed = status == "PASSED"
    score = (
        (best_rect.area, min(best_rect.w, best_rect.h))
        if (passed and best_rect is not None)
        else (0, 0)
    )
    return {
        "status": status,
        "online_status": status,
        "offline_status": "NOT_CHECKED",
        "passed": passed,
        "undecided": status == "UNDECIDED",
        "score": score,
        "empty_rect": best_rect,
        "reasons": reasons,
        "evidence": evidence,
    }


def factory(
    q: BlockContract,
    layout: GridLayout,
    *,
    target: Point = (MIN_EMPTY_SIDE, MIN_EMPTY_SIDE),
    check_offline: bool = False,
    timeout_s: float = 180.0,
) -> dict:
    """对 70×70 全厂执行静态 check、零步组装与三态动态验收（check_offline 默认关闭）。"""
    evidence: dict = {}
    end = monotonic() + timeout_s
    if timeout_s <= 0:
        return _pack_result("UNDECIDED", None, ["整厂验收没有剩余时间"], evidence)
    if len(target) != 2 or any(type(n) is not int or n < MIN_EMPTY_SIDE for n in target):
        return _pack_result("FAILED", None, ["整厂留空的短边必须至少为六格"], evidence)
    full_frame = Rect(0, 0, BASE_SIDE, BASE_SIDE)
    if q.frame != full_frame or q.root != (BASE_SIDE, BASE_SIDE):
        return _pack_result("FAILED", None, [f"全厂验收要求 70×70 根框，收到 {q.frame}"], evidence)

    try:
        check(q, layout, budget_s=max(0, end - monotonic()))
    except VerifyUndecidedError as exc:
        return _pack_result("UNDECIDED", None, [f"[静态 check 未决] {exc}"], evidence)
    except ValueError as exc:
        return _pack_result("FAILED", None, [f"[静态 check] {exc}"], evidence)

    occupied = {c for u in layout.units if u.kind[0] != "供电桩" for c in u.rect.cells()} | {
        c
        for pt in (set(layout.poles) | {u.xy for u in layout.units if u.kind[0] == "供电桩"})
        for c in pole_body(pt).cells()
    }
    best_rect = find_empty_rect(occupied, full_frame, required_size=target)
    if best_rect is None:
        return _pack_result("FAILED", None, [f"图面不存在满足 {target} 的空矩形"], evidence)

    try:
        return _run_dynamic_probes(layout, best_rect, check_offline, end)
    except (TimeoutError, subprocess.TimeoutExpired) as exc:
        return _pack_result("UNDECIDED", best_rect, [f"验收超时 {exc}"], {})


def _target(item):
    target = Fraction(TARGET_RATES[item], RATE)
    return ["蓝铁矿,源矿", item, str(target.numerator), str(target.denominator)]


def _run_dynamic_probes(layout, best_rect, check_offline, deadline):
    sim, ip, joint = prepare(_remaining(deadline))
    evidence = {"check_offline": check_offline}
    with TemporaryDirectory(dir=_work_root()) as tmp:
        directory = Path(tmp)
        source = directory / "manifest.json"
        source.write_text(json.dumps(layout.manifest, ensure_ascii=False), encoding="utf-8")
        result = subprocess.run(
            [sim, source, "--走", "0"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=_remaining(deadline),
        )
        if result.returncode < 0:
            raise RuntimeError(f"模拟器异常终止 {result.returncode}")
        if result.returncode:
            return _pack_result(
                "FAILED", best_rect, [f"零步组装未过 {result.stderr[-300:]}"], evidence
            )
        evidence["static_zero"] = "ok"
        jobs = {
            "joint": (joint, []),
            "battery": (ip, _target("高容谷地电池")),
            "capsule": (ip, _target("精选荞愈胶囊")),
        }

        def probe(key):
            program, args = jobs[key]
            destination = directory / f"{key}.json"
            subprocess.run(
                [program, source, destination, *args],
                check=True,
                stdout=subprocess.DEVNULL,
                timeout=_remaining(deadline),
            )
            return key, json.loads(destination.read_text(encoding="utf-8"))

        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            evidence.update(pool.map(probe, jobs))
    return evaluate_probes(evidence, best_rect, check_offline=check_offline)


def _combined_status(results):
    statuses = {status for status, _ in results}
    if "FAILED" in statuses:
        return "FAILED"
    if "UNDECIDED" in statuses:
        return "UNDECIDED"
    return "PASSED"


def evaluate_probes(evidence, best_rect, *, check_offline):
    """在线和离线各自报告。离线失败不能成为在线搜索排除同一图的依据。"""
    products = (("battery", "高容谷地电池"), ("capsule", "精选荞愈胶囊"))
    online = [validate_joint_report(evidence["joint"])]
    online.extend(_online_report(evidence[key], label) for key, label in products)
    offline = (
        [] if not check_offline else [_offline_report(evidence[k], name) for k, name in products]
    )
    records = online + offline
    result = _pack_result(
        _combined_status(records),
        best_rect,
        [msg for _, reasons in records for msg in reasons],
        evidence,
    )
    result["online_status"] = _combined_status(online)
    if offline:
        result["offline_status"] = _combined_status(offline)
    return result
