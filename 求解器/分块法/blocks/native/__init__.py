"""用原有的独立 C++ 布线器补足中型块搜图速度。

只复用 下层/src 的 network.py（建网）、placement.py（初摆）、router.cpp
和它们的 common、problem、min_assignment。旧分块程序、证否和验收不参与。
worker 只生成原始候选，收到原题验证通过的图才允许返回。可预编译，也可由搜索树首次选用原生构造时准备。
"""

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
from ..catalog import CATALOG_PATH
from ..paths import outside_repo
from .adapter import BadCandidate, from_router, to_router

SEED_STRIDE = 101
VERIFY_FRACTION = 0.1
COMPILE_TIMEOUT = 180
LOCK_TIMEOUT = COMPILE_TIMEOUT + 5  # 给持锁者一次完整编译及发布、退出的时间。
LOCK_RETRY_S = 0.05

_FAMILY = Path(__file__).resolve().parents[2]
_SOURCE = _FAMILY / "下层"
_BUILD = Path(os.environ.get("LOWER_BUILD_DIR", Path.home() / "zmd-work/build/下层"))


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


def _binary():
    # 不同工作树、不同源码版本不复用来路不明的旧二进制。
    h = hashlib.sha256()
    for source in (_SOURCE / "src/router.cpp", _SOURCE / "编译"):
        h.update(source.read_bytes())
    return outside_repo(_BUILD / "blocks" / h.hexdigest() / "bin/router")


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
    # 下层编译脚本另有 compiler.lock，并原子发布。这里只串行检查和首次启动。
    with (directory / "prepare.lock").open("a") as guard:
        _acquire_build_lock(guard)
        if not binary.is_file():
            subprocess.run(
                [str(_SOURCE / "编译")],
                env=dict(os.environ, LOWER_BUILD_DIR=str(directory)),
                check=True,
                timeout=COMPILE_TIMEOUT,
            )
        if not os.access(binary, os.X_OK):
            raise RuntimeError(f"布线程序不可执行 {binary}")
    return binary


def _stop(proc):
    if proc.poll() is None:
        # 只处理本次 start_new_session 创建的进程组，连同该进程启动的布线器。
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
        LOWER_CATALOG=str(CATALOG_PATH),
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
    proc = subprocess.Popen(
        cmd, env=env, cwd=_SOURCE / "src", start_new_session=True, stdout=log, stderr=log
    )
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
        (folder / "network.json").write_text(json.dumps(to_router(q), ensure_ascii=False))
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
