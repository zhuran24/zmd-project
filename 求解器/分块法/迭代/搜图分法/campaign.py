"""一次给一张分法一个计算席，补协商、缩框串行，支持用同一运行根接续。"""

import argparse
import fcntl
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from settings import HERE, ROOT
from verify import first


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--jobs", type=int, choices=range(1, 11), default=8)
    ap.add_argument("--names", nargs="+")
    ap.add_argument("--exclude", nargs="*", default=[])
    ap.add_argument("--budget", type=float, default=1000, help="每例缩框首批秒数")
    a = ap.parse_args()
    names = a.names or sorted(d.name for d in (ROOT / "分法").iterdir())
    names = [n for n in names if n not in a.exclude]

    def priority(name):
        n, frame, seed, mode = name.split("-")
        return (not bool(first(name)), mode != "护机", seed != "53", frame, -int(n))

    names.sort(key=priority)
    buckets = [[k for k in names if k.startswith(str(n) + "-")] for n in (44, 24, 18)]
    names = [b[i] for i in range(max(map(len, buckets))) for b in buckets if i < len(b)]

    def process(name):
        lock = ROOT / "调度" / (name + ".lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        with lock.open("a") as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)

            def run(script, *args):
                with (lock.parent / (name + "-" + script + ".log")).open("a") as log:
                    r = subprocess.run(
                        [sys.executable, "-B", HERE / (script + ".py"), name, *args],
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        cwd=ROOT,
                    )
                print(script, name, r.returncode, flush=True)
                return r.returncode

            if not (ROOT / "重摆" / name / "结论.json").exists() and run("repack"):
                return 1
            if not first(name) and run("rescue"):
                return 1
            if first(name) and not (ROOT / name / "基本" / "停止.json").exists():
                return run("press", "--budget", str(a.budget))
            return 0

    with ThreadPoolExecutor(a.jobs) as pool:
        if any(list(pool.map(process, names))):
            raise SystemExit("有异常退出，见调度记录")


if __name__ == "__main__":
    main()
