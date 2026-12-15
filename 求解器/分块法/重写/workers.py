"""递归求解的进程与临时目录生命周期。"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
import ctypes
import multiprocessing
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory

from .accept import safe_tmpdir

# 一个工作目录一根管道。fork 会继承全部祖先的写端，exec 时需要显式传递。
# 进程被强制终止时内核也会关闭描述符，最后一个使用者退出后读端才返回 EOF。
_writers: ContextVar[tuple[int, ...]] = ContextVar("workdir_writers", default=())


def writer_fds() -> tuple[int, ...]:
    return _writers.get()


@contextmanager
def worker_directory(prefix: str) -> Iterator[Path]:
    with TemporaryDirectory(prefix=prefix, dir=safe_tmpdir()) as path:
        read_fd, write_fd = os.pipe()
        token = _writers.set((*writer_fds(), write_fd))
        try:
            yield Path(path)
        finally:
            _writers.reset(token)
            os.close(write_fd)
            try:
                # 管道只用来确认目录无人占用，不传数据。
                os.read(read_fd, 1)
            finally:
                os.close(read_fd)


def _exit_on_term(_signum, _frame):
    raise SystemExit(143)


def enter_worker(parent_pid: int, cores: Sequence[int] = (), *, graceful: bool = False) -> None:
    """把每个可以单独取消的任务放进自己的进程组，同时处理父进程提前退出。"""
    os.setpgrp()
    signal.signal(signal.SIGTERM, _exit_on_term if graceful else signal.SIG_DFL)
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        pr_set_pdeathsig = 1
        if libc.prctl(pr_set_pdeathsig, signal.SIGKILL, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "cannot set parent-death signal")
        if os.getppid() != parent_pid:
            os._exit(143)
    for key in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        os.environ[key] = "1"
    if cores and hasattr(os, "sched_setaffinity"):
        allowed = set(cores).intersection(os.sched_getaffinity(0))
        if allowed:
            os.sched_setaffinity(0, allowed)


def stop_worker(process: multiprocessing.Process) -> None:
    """先终止本组。尚未来得及建组的子进程只按自己的 PID 终止。"""
    if process.pid is None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not process.is_alive():
            break
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            if process.is_alive():
                try:
                    os.kill(process.pid, sig)
                except ProcessLookupError:
                    pass
        process.join(timeout=0.1 if sig == signal.SIGTERM else None)
