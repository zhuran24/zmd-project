"""把本组限内存进程绑定到至多十二个实际 CPU。席位锁随 exec 继承。"""

import fcntl
import os
import sys
import time
from pathlib import Path


def main(args):
    size = 1
    if len(args) > 1 and args[0] == "experiment.py":
        from experiment import MATRIX

        if args[1] in MATRIX:
            size = MATRIX[args[1]][-1]
    cpus = sorted(os.sched_getaffinity(0))[:12]
    slots = Path(os.environ["TMPDIR"]).parent / "席位"
    slots.mkdir(exist_ok=True)
    while True:
        acquired = []
        for cpu in cpus:
            fd = os.open(slots / str(cpu), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                continue
            acquired.append((fd, cpu))
            if len(acquired) == min(size, len(cpus)):
                os.sched_setaffinity(0, {c for _, c in acquired})
                for f, _ in acquired:
                    os.set_inheritable(f, True)
                os.execv(sys.executable, [sys.executable, "-B", *args])
        for f, _ in acquired:
            os.close(f)
        time.sleep(0.2)


if __name__ == "__main__":
    main(sys.argv[1:])
