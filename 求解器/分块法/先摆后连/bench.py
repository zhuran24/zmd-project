"""批量复跑，CP 单线程。每道题的墙钟从各自启动算起。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import tempfile
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CONTROL = (
    "炼钢1-1.4",
    "炼钢1-1.25",
    "植物2-1.4",
    "植物2-1.25",
    "炼钢2-1.4",
    "炼钢2-1.25",
)
LARGE = (
    "炼钢3-1.4",
    "炼钢3-1.25",
    "炼钢4-1.6",
    "炼钢4-1.4",
    "炼钢4-1.25",
    "炼钢3-1.6",
    "炼钢4-2.0",
)
BASE = Path.home() / "zmd-work/runs"


def jobs(mode, extra=False):
    if mode in ("主测", "全部"):
        for name in (*CONTROL, *LARGE):
            yield "主测", name, 4
    if mode in ("分档", "全部"):
        for tier in (4, 1, 2, 3):
            for name in (*CONTROL, *(LARGE[:2] if extra else ())):
                yield "分档", name, tier


def target(root, task):
    group, name, tier = task
    return (root / group / str(tier) if group == "分档" else root / group) / name


def execute(root, source, task):
    group, name, tier = task
    out = target(root, task)
    if (out / "result.json").exists():
        return
    out.mkdir(parents=True, exist_ok=True)
    args = [
        HERE / "求解",
        source / name / "problem.json",
        out,
        "--seconds",
        "600" if name in CONTROL else "1800",
    ]
    if group == "分档":
        args += ["--study", "--tier", str(tier), "--scan-pack", root / "packscan"]
    else:
        args += ["--auto", "--bin-dir", root]
    with (out / "run.log").open("a") as f:
        subprocess.run(args, stdout=f, stderr=subprocess.STDOUT, check=True)


def build(root):
    root.mkdir(parents=True, exist_ok=True)
    for exe, standard in (("propose", "c++17"), ("packscan", "c++20")):
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            target = Path(tmp) / exe
            subprocess.run(
                [
                    ROOT / "工具/限内存",
                    "g++",
                    f"-std={standard}",
                    "-O3",
                    "-Wall",
                    "-Wextra",
                    HERE / (exe + ".cpp"),
                    "-o",
                    target,
                ],
                check=True,
            )
            target.replace(root / exe)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("编译", "出题", "主测", "分档", "全部"))
    p.add_argument("--root", type=Path, default=BASE / "先摆后连")
    p.add_argument("--source", type=Path, default=BASE / "精确块")
    p.add_argument("--jobs", type=int, choices=range(1, 9), default=1)
    p.add_argument("--extra", action="store_true", help="分档另测两道紧框18台")
    a = p.parse_args()
    root = a.root.resolve()
    if root.is_relative_to(ROOT):
        p.error("输出必须在仓库外")
    if a.mode == "出题":
        sys.path.insert(0, str(HERE.parent / "精确块"))
        from config import problem_cases, output, read

        for name, prob in problem_cases():
            if name in (*CONTROL, *LARGE):
                out = root / "题目" / name / "problem.json"
                if out.exists() and read(out) != prob:
                    raise ValueError(f"已有不同题目 {name}")
                output(out, prob)
        sys.exit(0)
    if a.mode == "编译" or not all(
        (root / exe).is_file()
        and (root / exe).stat().st_mtime_ns
        >= (HERE / (exe + ".cpp")).stat().st_mtime_ns
        for exe in ("propose", "packscan")
    ):
        build(root)
    with ThreadPoolExecutor(a.jobs) as pool:
        list(
            pool.map(lambda task: execute(root, a.source, task), jobs(a.mode, a.extra))
        )
