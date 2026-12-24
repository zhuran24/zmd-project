"""一条搜索车道共用一个低优先级的可选复证进程。

只有已经得到有效否决的节点才能发任务。主进程只接收写完整的证明，
不等后台队列清空。子进程提前退出、满队列和超时都不能凭空产生割。
"""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import json
import multiprocessing
import os
import socket
from time import monotonic

from . import observation as obs
from .workers import enter_worker, stop_worker, worker_directory

_current = ContextVar("active_refiner", default=None)


def _serve(inbox, owner, core, path, stop):
    enter_worker(owner, core)
    os.nice(15)
    from .cuts import CutLibrary

    lib = CutLibrary(jsonl_path=path, load_existing=False)
    while True:
        job = json.loads(inbox.recv(1 << 20))
        start = monotonic()
        end = min(stop, start + job["allowance"])
        if start >= end:
            continue
        kind, q, src = job["kind"], job["q"], job["source"]
        before = len(lib)
        try:
            if kind == "packing":
                lib.record_packing(q, deadline=end, source=src, confirmed=True)
            elif kind == "section":
                lib.record_sections(q, deadline=end, source=src, allow_second=False)
            elif kind == "without_transit":
                lib.record_infeasible(q, budget_s=end - start, generalize=False, source=src)
            elif kind == "reprove":
                lib.record_infeasible(q, budget_s=end - start, source=src)
            elif kind == "exact":
                lib.record_infeasible(
                    q,
                    already_proven_relaxed=True,
                    budget_s=end - start,
                    power_scope=job["power_scope"],
                    prove_elapsed_s=job["prove_s"],
                    source=src,
                )
            else:
                raise ValueError(kind)
        except Exception:
            obs.emit("error", terminal=obs.ERROR, origin="refinement", traceback=obs.exception_text())
            raise
        obs.emit(
            "background_done",
            task=kind,
            origin=src["from_node"],
            added=len(lib) - before,
            elapsed_s=monotonic() - start,
        )


class _Service:
    def __init__(self, library, path, sender, proc):
        self.library = library
        self.owner = os.getpid()
        self.path = path
        self.sender = sender
        self.process = proc
        self.cursor = None

    def collect(self):
        if os.getpid() != self.owner:
            return
        from .cuts import read_jsonl_incremental, validate_external_cut_record

        if self.process.exitcode is not None:
            raise obs.failure("refinement", f"后台复证提前退出 {self.process.exitcode}")
        rows, self.cursor = read_jsonl_incremental(self.path, self.cursor)
        for row in rows:
            cid, rule, evidence, source = validate_external_cut_record(row)
            if cid not in self.library.rules:
                self.library.publish(rule, evidence, source)


def active():
    return _current.get() is not None


def collect():
    service = _current.get()
    if service is not None:
        service.collect()


def submit(kind, q, allowance, source=None, **kw):
    service = _current.get()
    if service is None or allowance <= 0:
        return
    source = dict(source or {}, from_node=obs.path(), background=True)
    data = json.dumps(
        dict(kind=kind, q=q, source=source, allowance=allowance, **kw),
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    try:
        # 一次发送一份完整任务，避免并发 fork 的写入者拼接半条记录。
        service.sender.send(data, socket.MSG_DONTWAIT)
    except BlockingIOError:
        obs.emit("background_skipped", task=kind, reason="queue_full")
    else:
        obs.emit("background_submit", task=kind, allowance_s=allowance)


@contextmanager
def background(library, deadline, cores=()):
    if active() or "fork" not in multiprocessing.get_all_start_methods():
        yield _current.get()
        return
    with worker_directory("refine-") as folder:
        path = folder / "results.jsonl"
        sender, inbox = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        core = list(cores or sorted(os.sched_getaffinity(0)))[-1:]
        proc = multiprocessing.get_context("fork").Process(
            target=_serve, args=(inbox, os.getpid(), core, path, deadline)
        )
        proc.start()
        inbox.close()
        service = _Service(library, path, sender, proc)
        token = _current.set(service)
        try:
            yield service
        finally:
            _current.reset(token)
            sender.close()
            try:
                service.collect()
            finally:
                stop_worker(proc)


def with_background(fn):
    @wraps(fn)
    def run(q, *args, **kw):
        cfg = kw["config"]
        if (
            active()
            or cfg.workers <= 1
            or not cfg.run_dir
            or multiprocessing.current_process().daemon
        ):
            return fn(q, *args, **kw)
        with background(kw["cut_library"], kw["deadline"], kw.get("core_ids")):
            return fn(q, *args, **kw)

    return run
