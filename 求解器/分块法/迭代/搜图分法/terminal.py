"""接续已验证分法，先补未试过的等面积动作，再复核最后一圈的直接缩法。"""

import argparse
import fcntl
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from settings import HERE, ROOT, read
from verify import first, accepted


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--jobs", type=int, choices=range(1, 11), default=8)
    ap.add_argument("--names", nargs="+")
    ap.add_argument("--exclude", nargs="*", default=[])
    ap.add_argument("--extend", type=float, default=550)
    ap.add_argument("--verify-seconds", type=float, default=600)
    a = ap.parse_args()
    names = a.names or [d.name for d in (ROOT / "分法").iterdir()]
    names = [n for n in names if n not in a.exclude and first(n) and accepted(n)]

    def area(n):
        x, y, w, h = accepted(n)[-1]["父框"]
        return w * h, n

    buckets = [
        sorted([n for n in names if n.startswith(str(k) + "-")], key=area)
        for k in (44, 24, 18)
    ]
    order = [b[i] for i in range(max(map(len, buckets))) for b in buckets if i < len(b)]

    def work(name):
        d = ROOT / name / "基本"
        with (ROOT / "调度" / (name + ".lock")).open("a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)

            def run(script, *args):
                with (ROOT / "调度" / (name + "-末轮接续.log")).open("a") as log:
                    res = subprocess.run(
                        [sys.executable, "-B", HERE / (script + ".py"), name, *args],
                        cwd=ROOT,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                    )
                print(script, name, res.returncode, flush=True)
                if res.returncode:
                    raise RuntimeError(name + " " + script)

            stop = read(d / "停止.json") if (d / "停止.json").exists() else {}
            if a.extend and stop.get("原因") != "枚举的等面积调整已试完":
                run(
                    "press",
                    "--seconds",
                    "2",
                    "--min-seconds",
                    "4",
                    "--budget",
                    str(a.extend),
                )
            summary = (
                read(d / "末轮核账.json") if (d / "末轮核账.json").exists() else {}
            )
            if a.verify_seconds and (
                not summary or summary["证堵"] < summary["不同直接缩法"]
            ):
                run("finish", "--seconds", "25", "--budget", str(a.verify_seconds))

    with ThreadPoolExecutor(a.jobs) as pool:
        list(pool.map(work, order))


if __name__ == "__main__":
    main()
