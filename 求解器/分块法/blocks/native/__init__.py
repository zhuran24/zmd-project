"""隔离进程中并行试摆。仅交付经过原题复验的图，构造失败不证否。"""

from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from ..contract import BlockContract, GridLayout
from ..verify import verdict
from ..flow import balance
from ..paths import ROOT, outside_repo
from .adapter import BadCandidate, from_router

SEED_STRIDE = 101
VERIFY_FRACTION = 0.1
COMPILE_TIMEOUT = 180
LOCK_TIMEOUT = COMPILE_TIMEOUT + 5  # 给持锁者一次完整编译及发布、退出的时间。
LOCK_RETRY_S = 0.05

_FAMILY = Path(__file__).resolve().parents[2]
_SOURCE = Path(__file__).with_name("router.cpp").resolve()
_BUILD = Path(os.environ.get("LOWER_BUILD_DIR", Path.home() / "zmd-work/build"))
_FLAGS = ("-std=c++20", "-O3", "-DNDEBUG")


@dataclass(frozen=True, slots=True)
class Trial:
    layout: GridLayout | None
    launched: int
    reason: str


def eligible(q: BlockContract):
    """临时禁口、禁桥、禁桩等条件不能忠实传给独立引擎时走 Python。"""
    return (
        q.machines > 0
        and not q.target
        and not (q.core and q.core.xy is None)
        and not q.rules.forbid_mouth_cells
        and not q.rules.forbid_bridge_cells
        and not q.power.forbidden
        and not q.power.fixed
        and q.power.mode in ("relaxed_shared_pool", "relaxed_ignore")
        and not balance(q)
    )


def _compiler():
    return os.environ.get("CXX") or "g++"


def _binary():
    key = hashlib.sha256(_SOURCE.read_bytes())
    key.update(json.dumps([_compiler(), *_FLAGS]).encode())
    return outside_repo(_BUILD / "blocks" / key.hexdigest() / "bin/router")


def _compile(binary):
    """同目录临时构建，失败不留可被其他进程误用的产物。"""
    limit = os.environ.get("ZMD_LIMIT") or ROOT / "工具/限内存"
    binary.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=binary.parent) as tmp:
        target = Path(tmp) / "router"
        command = [limit, _compiler(), *_FLAGS, _SOURCE, "-o", target]
        # 编译驱动还会派生 cc1plus 等进程。超时先收回整个组，再清理临时目录并释放锁。
        with subprocess.Popen(
            command, env=dict(os.environ, TMPDIR=tmp), start_new_session=True
        ) as compiler:
            try:
                status = compiler.wait(timeout=COMPILE_TIMEOUT)
            except subprocess.TimeoutExpired:
                _stop(compiler)
                raise
            if status:
                raise subprocess.CalledProcessError(status, command)
        target.chmod(0o755)
        target.replace(binary)


def _acquire_build_lock(guard):
    """等其他进程构建时使用独立时限。拿锁失败属于运行环境错误。"""
    deadline = monotonic() + LOCK_TIMEOUT
    while True:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError as exc:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise RuntimeError(
                    f"原生构建环境异常，等待构建锁 {guard.name} 超过 {LOCK_TIMEOUT} 秒"
                ) from exc
            sleep(min(remaining, LOCK_RETRY_S))


def prepare() -> Path:
    binary = _binary()
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary
    directory = binary.parent.parent
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "prepare.lock").open("a") as guard:
        _acquire_build_lock(guard)
        if not binary.is_file() or not os.access(binary, os.X_OK):
            _compile(binary)
        if not os.access(binary, os.X_OK):
            raise RuntimeError(f"布线程序不可执行 {binary}")
    return binary


def _stop(proc):
    if proc.poll() is None:
        # 只处理本次 start_new_session 创建的进程组，包含其派生的子进程。
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()


def _launch(stack, folder, seed, seconds, binary):
    folder.mkdir()
    log = stack.enter_context((folder / "worker.log").open("wb"))
    env = dict(
        os.environ,
        PYTHONPATH=str(_FAMILY),
        PYTHONSAFEPATH="1",
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        NUMEXPR_NUM_THREADS="1",
    )
    cmd = [
        sys.executable,
        "-Bu",
        "-m",
        "blocks.native.worker",
        str(folder),
        str(seed),
        str(seconds),
        str(binary),
    ]
    proc = subprocess.Popen(cmd, env=env, start_new_session=True, stdout=log, stderr=log)
    stack.callback(_stop, proc)
    return proc


def _collect(q, pending, deadline):
    last = "构造窗口用完"
    while pending and monotonic() < deadline:
        for proc, folder in list(pending.items()):
            if proc.poll() is None:
                continue
            del pending[proc]
            if proc.returncode:
                raise RuntimeError((folder / "worker.log").read_text()[-2000:])
            if (folder / "miss").exists():
                last = (folder / "miss").read_text()
                continue
            raw = json.loads((folder / "candidate.json").read_text())
            try:
                image = from_router(q, raw["bodies"], raw["paths"])
            except BadCandidate as exc:
                last = str(exc)
                continue
            answer = verdict(q, image, budget_s=max(0, deadline - monotonic()))
            if answer.status == "VALID":
                return image, "原生候选通过原题复验"
            last = f"{answer.status} {answer.reason}"
        if pending:
            try:
                next(iter(pending)).wait(timeout=min(0.005, max(0, deadline - monotonic())))
            except subprocess.TimeoutExpired:
                pass
    return None, last


def construct(q: BlockContract, *, budget_s: float, workers: int, seed: int) -> Trial:
    if budget_s <= 0 or not eligible(q):
        return Trial(None, 0, "未启动")
    deadline = monotonic() + budget_s
    binary = _binary()
    if not binary.is_file():
        raise FileNotFoundError(f"已准备的原生布线程序丢失或不可访问 {binary}")
    if not os.access(binary, os.X_OK):
        raise PermissionError(f"已准备的原生布线程序没有执行权限 {binary}")
    with TemporaryDirectory(prefix="blocks-native-") as tmp:
        folder = Path(tmp)
        (folder / "contract.json").write_text(json.dumps(q.to_dict(), ensure_ascii=False))
        with ExitStack() as stack:
            pending = {}
            for i in range(workers):
                if monotonic() >= deadline:
                    break
                path = folder / str(i)
                seconds = (deadline - monotonic()) * (1 - VERIFY_FRACTION)
                if seconds <= 0:
                    break
                proc = _launch(stack, path, seed + SEED_STRIDE * i, seconds, binary)
                pending[proc] = path
            layout, reason = _collect(q, pending, deadline)
        launched = sum(1 for _ in folder.glob("*/started"))
        return Trial(layout, launched, reason)
