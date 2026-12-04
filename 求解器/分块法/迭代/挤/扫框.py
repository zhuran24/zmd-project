"""同边向的单块钢线，逐尺寸逐种子冷搜。"""

import argparse
import fcntl
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from contracts import cases, external_work, output, read

RUN = Path.home() / "zmd-work/runs/分块迭代-挤"
SIZES = {
    4: [
        (23, 24),
        (23, 22),
        (22, 22),
        (21, 22),
        (21, 21),
        (20, 21),
        (20, 20),
        (20, 19),
        (19, 19),
        (19, 18),
    ],
    3: [(23, 18), (20, 19), (19, 19), (18, 19), (18, 18), (17, 18), (17, 17), (16, 17)],
}

EXTRA = {
    4: [
        (22, 20),
        (20, 22),
        (23, 19),
        (18, 24),
        (24, 18),
        (21, 20),
        (22, 19),
        (23, 18),
        (18, 23),
        (24, 17),
        (21, 19),
        (18, 22),
    ],
    3: [(18, 17), (19, 16), (20, 15), (15, 20), (21, 14), (14, 21), (16, 18), (18, 16)],
}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=RUN)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--seconds", type=float, default=300)
    ap.add_argument("--series", choices=("主扫", "横纵补扫"), default="主扫")
    ap.add_argument(
        "--start", type=int, default=0, help="本系列发题序号起点（从零开始）"
    )
    ap.add_argument(
        "--stop", type=int, help="开区间终点，可让额外空闲工作者接一段互异的题"
    )
    args = ap.parse_args()
    if not 1 <= args.jobs <= 12 or args.seconds <= 0:
        ap.error("并行数须在 1 至 12 之间，时限须为正数")
    sizes = SIZES if args.series == "主扫" else EXTRA
    root = external_work(args.root) / "不分块"
    env = dict(
        os.environ, LOWER_RUN_DIR=str(root / "临时"), PYTHONDONTWRITEBYTECODE="1"
    )
    ps = dict(cases())

    def run(job):
        n, w, h, seed = job
        d = root / f"{n*6}台" / f"{w}x{h}" / str(seed)
        d.mkdir(parents=True, exist_ok=True)
        with (d / "运行锁").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if (d / "结果.json").exists():
                return
            p = dict(
                ps["甲4-23x24" if n == 4 else "甲3-17x17"],
                框=[(70 - w) // 2, (70 - h) // 2, w, h],
            )
            output(d / "题目.json", p)
            with (d / "搜索.log").open("w") as log:
                subprocess.run(
                    [
                        HERE.parents[1] / "下层/摆块",
                        d / "题目.json",
                        d / "结果.json",
                        "--seconds",
                        str(args.seconds),
                        "--seed",
                        str(seed),
                        "--mode",
                        "free",
                    ],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=env,
                    check=True,
                )
            print(n, w, h, seed, read(d / "结果.json")["状态"], flush=True)

    jobs = [
        (n, w, h, s)
        for i in range(max(map(len, sizes.values())))
        for n in (3, 4)
        for w, h in sizes[n][i : i + 1]
        for s in (17, 53)
    ]
    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(run, jobs[args.start : args.stop]))


if __name__ == "__main__":
    main()
