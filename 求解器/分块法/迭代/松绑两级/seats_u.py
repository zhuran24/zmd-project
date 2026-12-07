"""同批所有入口共用十二个席位，exec 及其子进程继承锁和 CPU 亲和性。"""

import fcntl
import os
from pathlib import Path
import sys
from time import sleep

size = 3 if sys.argv[1:2] == ["experiment.py"] or sys.argv[1:3] == ["-m", "unittest"] else 1
if sys.argv[1:2] == ["-"]:
    size = int(os.environ.get("ZMD_LEAF_SEATS", 1))
    if size not in (1, 2, 3):
        raise ValueError("诊断席位必须在 1 至 3 之间")
seats = Path(os.environ["TMPDIR"]).parent / "席位"
seats.mkdir(exist_ok=True)
cpus = sorted(os.sched_getaffinity(0))[:12]
while True:
    owned = {}
    for cpu in cpus:
        fd = os.open(seats / str(cpu), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            continue
        owned[cpu] = fd
        if len(owned) == min(len(cpus), size):
            os.sched_setaffinity(0, set(owned))
            for lock in owned.values():
                os.set_inheritable(lock, True)
            os.execv(sys.executable, [sys.executable, "-B", *sys.argv[1:]])
    for lock in owned.values():
        os.close(lock)
    sleep(0.25)
