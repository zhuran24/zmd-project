"""固定三路独立作业，每路四线程。只在能留足单次预算时发下一题。"""

import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import time

HERE = Path(__file__).resolve().parent
CASES = ("甲4-23x24", "甲4-21x21", "甲3-17x17", "乙26x36", "乙30x36")
SEEDS = (1, 17)
MODES = ("U0", "U1", "U2", "U3")
COORDS = ("C0", "C1")
BUDGET = 900


def name(job):
    case, u, c, seed, h2 = job
    return f"{case}-{u}-{c}-{seed}" + ("-H2" if h2 else "")


def jobs():
    loose = CASES[0]
    rows = []

    def put(case, u, c, seed=1, h2=False):
        job = case, u, c, seed, h2
        if job not in rows:
            rows.append(job)

    for case in (loose, CASES[3], CASES[1]):
        put(case, "U0", "C0")
    # 先在已有人工正例的框配齐各格，穿插放宽乙与紧框的同口径对照。
    for u, c in (
        ("U1", "C1"),
        ("U2", "C1"),
        ("U3", "C1"),
        ("U0", "C1"),
        ("U1", "C0"),
        ("U2", "C0"),
        ("U3", "C0"),
    ):
        put(loose, u, c)
    put(loose, "U3", "C1", 17)
    put(loose, "U0", "C0", 1, True)
    for case in (CASES[4], CASES[2]):
        put(case, "U0", "C0")
    for case in (CASES[4], CASES[1], CASES[2], CASES[3]):
        put(case, "U3", "C1")
        put(case, "U3", "C0")
    for u in MODES:
        for c in COORDS:
            put(loose, u, c, 17)
    put(loose, "U0", "C0", 17, True)
    for case in CASES[1:]:
        put(case, "U0", "C1")
    for seed in SEEDS:
        for u in MODES:
            for c in COORDS:
                for case in CASES:
                    put(case, u, c, seed)
        for case in CASES:
            put(case, "U0", "C0", seed, True)
    assert len(rows) == 90
    return rows


def driver_alive(pid, work):
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        return False
    return os.fsencode(work) in args and any(
        arg.rsplit(b"/", 1)[-1] in (b"loop.py", b"run.py") for arg in args
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    ap.add_argument("--hours", type=float, default=3, help="从第一批启动计总时长")
    a = ap.parse_args()
    root = a.work.resolve()
    if root.is_relative_to(HERE.parents[3]):
        ap.error("运行目录须在仓库外")
    batch = root / "批次"
    logs = root / "日志"
    logs.mkdir(exist_ok=True, parents=True)
    batch.mkdir(exist_ok=True)
    lock = (root / "调度.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    starts = [f.stat().st_mtime for f in batch.glob("*/参数.json")]
    stop = min(starts, default=time.time()) + a.hours * 3600
    active = {}
    adopted = {}
    for job in jobs():
        d = batch / name(job)
        if d.exists() and not (d / "结果.json").exists():
            # 支持接管本批已启动的原循环 U0 对照；有退出无结果时显式报错。
            pid = next(
                (
                    p.name
                    for p in Path("/proc").glob("[0-9]*")
                    if driver_alive(p.name, d)
                ),
                None,
            )
            if pid is None:
                if (d / "结果.json").exists():
                    continue
                # 上次中断的原始证据另存，重跑使用全空目录。
                old = root / "中断记录" / str(time.time_ns())
                old.mkdir(parents=True)
                d.rename(old / d.name)
                log = logs / (d.name + ".log")
                if log.exists():
                    log.rename(old / log.name)
                continue
            adopted[job] = pid
            active[job] = None
    while True:
        for job, proc in list(active.items()):
            d = batch / name(job)
            if (
                proc is None
                and not (d / "结果.json").exists()
                and not driver_alive(adopted[job], d)
            ):
                if not (d / "结果.json").exists():
                    raise RuntimeError(f"{name(job)} 被接管作业结束但缺少结果")
            if (
                proc is not None
                and proc.poll() is not None
                and (proc.returncode or not (d / "结果.json").exists())
            ):
                raise RuntimeError(
                    f"{name(job)} 异常退出 {proc.returncode}，见批次日志"
                )
            if (d / "结果.json").exists() and (proc is None or proc.poll() is not None):
                active.pop(job)
                print("收回", name(job), flush=True)
        missing = [
            job
            for job in jobs()
            if job not in active and not (batch / name(job)).exists()
        ]

        # 根图已成时立即优先换种。顺序只影响发题时间，每题有自己的空缓存。
        def partner_won(job):
            case, u, c, seed, h2 = job
            f = batch / name((case, u, c, 18 - seed, h2)) / "结果.json"
            return f.exists() and json.loads(f.read_text())["状态"] == "摆出"

        missing.sort(key=lambda j: not partner_won(j))
        while missing and len(active) < 3 and time.time() + BUDGET <= stop:
            job = missing.pop(0)
            case, u, c, seed, h2 = job
            cmd = [
                HERE / "运行",
                case,
                batch / name(job),
                "--guide",
                u,
                "--coord",
                c,
                "--seed",
                str(seed),
                "--policy",
                "measured",
                "--budget",
                str(BUDGET),
                "--workers",
                "4",
                "--upper-seconds",
                "5",
                "--upper-budget",
                "12",
                "--inner-rounds",
                "2",
                "--fast-seconds",
                "0",
            ]
            if h2:
                cmd.append("--h2")
            with (logs / (name(job) + ".log")).open("x") as log:
                active[job] = subprocess.Popen(
                    cmd, stdout=log, stderr=subprocess.STDOUT
                )
            print("下发", name(job), flush=True)
        if not active:
            print("停止发题，余", len(missing), flush=True)
            break
        time.sleep(1)


if __name__ == "__main__":
    main()
