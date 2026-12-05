"""每个案例在单独进程内串行求叶，共用按合同去重的叶缓存。"""

import argparse
import fcntl
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from settings import HERE, ROOT


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "stage",
        choices=["repack", "press", "rescue", "finish", "untangle", "pair_slots"],
    )
    ap.add_argument("--jobs", type=int, choices=range(1, 11), default=8)
    ap.add_argument("--names", nargs="+")
    a, opts = ap.parse_known_args()
    names = a.names or sorted(p.name for p in (ROOT / "分法").iterdir())
    # 交错题型，以便每题先有松、紧及两种切法的数据。
    buckets = [
        [name for name in names if name.startswith(str(n) + "-")] for n in (18, 24, 44)
    ]
    names = [b[i] for i in range(max(map(len, buckets))) for b in buckets if i < len(b)]

    def one(name):
        d = ROOT / "调度"
        d.mkdir(parents=True, exist_ok=True)
        with (d / f"{name}.lock").open("a") as lock, (d / f"{name}-{a.stage}.log").open(
            "a"
        ) as f:
            fcntl.flock(lock, fcntl.LOCK_EX)
            r = subprocess.run(
                [sys.executable, "-B", HERE / (a.stage + ".py"), name, *opts],
                cwd=ROOT,
                stdout=f,
                stderr=subprocess.STDOUT,
            )
        print(a.stage, name, r.returncode, flush=True)
        return r.returncode

    with ThreadPoolExecutor(a.jobs) as pool:
        failed = sum(bool(rc) for rc in pool.map(one, names))
    if failed:
        raise SystemExit(f"{failed} 个进程异常，详见调度日志")


if __name__ == "__main__":
    main()
