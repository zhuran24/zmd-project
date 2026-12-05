"""为三题独立冷搜。父子求解进程均继承运行器的内存上限。"""

import argparse
import os
import subprocess
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from settings import ITER, ROOT, output, problem, read

SIZES = {
    18: [(18, 18), (20, 19), (24, 20)],
    24: [(21, 22), (23, 24), (26, 26)],
    44: [(28, 36), (33, 36), (39, 36)],
}


def search(args):
    n, w, h, seed, seconds = args
    d = ROOT / "原图" / f"{n}-{w}x{h}-{seed}"
    d.mkdir(parents=True, exist_ok=True)
    result = d / "结果.json"
    if result.exists():
        return
    output(d / "题目.json", problem(n, w, h))
    tmp = d / "临时"
    (tmp / "search").mkdir(parents=True, exist_ok=True)
    env = dict(
        os.environ,
        LOWER_RUN_DIR=str(tmp),
        LOWER_BUILD_DIR=os.environ.get(
            "LOWER_BUILD_DIR", str(Path.home() / "zmd-work/build/下层")
        ),
    )
    with (d / "搜索.log").open("w") as log:
        subprocess.run(
            [
                sys.executable,
                "-B",
                ITER.parent / "下层/src/solve.py",
                d / "题目.json",
                result,
                "--seconds",
                str(seconds),
                "--seed",
                str(seed),
                "--mode",
                "free",
            ],
            check=True,
            cwd=d,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    print(d.name, read(result)["状态"], flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--jobs", type=int, choices=range(1, 11), default=6)
    ap.add_argument("--seconds", type=int, default=180)
    ap.add_argument("--seeds", nargs="+", type=int, default=[17, 53])
    ap.add_argument("--only", nargs=3, type=int, metavar=("台", "宽", "高"))
    a = ap.parse_args()
    jobs = [
        (n, *SIZES[n][j], s, a.seconds)
        for j in (1, 2, 0)
        for n in (44, 18, 24)
        for s in a.seeds
    ]
    if a.only:
        jobs = [(*a.only, s, a.seconds) for s in a.seeds]
    with ThreadPoolExecutor(a.jobs) as pool:
        list(pool.map(search, jobs))
