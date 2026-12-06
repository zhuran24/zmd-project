"""最多六个单 worker 子进程，继承限内存的同一个 systemd scope。"""

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from data import RUN


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("batch")
    ap.add_argument("--group", choices=["A", "B", "all"], default="all")
    ap.add_argument("--jobs", type=int, choices=range(1, 7), default=6)
    ap.add_argument("--full-only", action="store_true")
    a = ap.parse_args()
    cases = [(w, 10, 6) for w in [36, 32, 29]] + [
        (70, k, c) for k in [38, 36, 37, 39, 40] for c in [6, 8]
    ]
    tasks = []
    for w, k, c in cases:
        if a.group in ["all", "A"]:
            tasks.extend(
                (m, w, k, c, mode, b)
                for m in ["A1", "A2"]
                for mode, b in [("first", 30), ("opt", 10), ("opt", 30)]
            )
        if a.group in ["all", "B"]:
            tasks.extend(("B", w, k, c, mode, 60) for mode in ["narrow", "wide"])
    if a.group in ["all", "B"]:
        for w, k, c in [(32, 10, 6), (29, 10, 6), (70, 38, 6), (70, 38, 8)]:
            for mode in ["narrow", "wide"]:
                tasks.append(("B", w, k, c, mode, 60, "--initial", "random", "--seed", 318))

    def run(task):
        name = "-".join(map(str, task))
        if "--initial" in task:
            name = "-".join(map(str, task[:6])) + f"-{task[7]}-{task[9]}"
        existing = RUN / a.batch / (name + ".json")
        if existing.exists():
            previous = json.loads(existing.read_text())["args"]
            if task[0] == "B" and previous.get("full_only", False) != a.full_only:
                raise ValueError(f"已有记录使用不同内层协议，请使用新批次 {name}")
            return
        subprocess.run(
            [
                sys.executable,
                "-B",
                str(Path(__file__).with_name("experiment.py")),
                a.batch,
                *map(str, task),
                *(["--full-only"] if a.full_only else []),
            ],
            check=True,
        )

    with ThreadPoolExecutor(a.jobs) as pool:
        list(pool.map(run, tasks))


if __name__ == "__main__":
    main()
