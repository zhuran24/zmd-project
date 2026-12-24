"""求解过程记录。每次求解单独编号，同机子进程只追加完整事件。"""

from __future__ import annotations
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
import itertools
from hashlib import sha256
import json
import os
from pathlib import Path
from time import monotonic, time
import traceback
from typing import Any, Callable
from uuid import uuid4

PROVEN = "PROVEN_INFEASIBLE"
EXHAUSTED = "BUDGET_EXHAUSTED"
CANCELLED = "CANCELLED_BY_SIBLING"
NOT_STARTED = "NOT_STARTED"
ERROR = "CRASH_ERROR"
UNDECIDED = "UNDETERMINED"
SUCCESS = "FEASIBLE"


def terminal(result, *, expired=False):
    """可行性与停止原因分开。耗尽时限不能覆盖有效证明。"""
    if getattr(result, "proven_infeasible", False):
        return PROVEN
    status = getattr(result, "status", None)
    if status == "CHILD_INFEASIBLE":
        return PROVEN
    if status in (SUCCESS, "SEAM_CONFLICT", "CERTIFICATION_FAILED"):
        return status
    explicit = getattr(result, "terminal", None)
    if explicit:
        return explicit
    return EXHAUSTED if expired else UNDECIDED


def read_events(directory, run_id=None, offset=0):
    path = Path(directory) / "events.jsonl"
    if not path.exists():
        return
    with path.open("rb") as f:
        f.seek(offset)
        for line in f:
            if not line.endswith(b"\n"):
                break
            row = json.loads(line)
            if run_id is None or row["run_id"] == run_id:
                yield row


@dataclass
class _Run:
    directory: Path
    run_id: str
    shard: int
    started: float
    offset: int
    baseline: frozenset[str] | None = None

    def rows(self):
        return read_events(self.directory, self.run_id, self.offset)

    def summarize(self):
        own, received = set(), set()
        witnesses = intercepts = preinstalled = 0
        reasons = Counter()
        for row in self.rows():
            kind = row["event"]
            if kind == "cut":
                own.add(row["id"])
            elif kind == "import":
                received.update(row["ids"])
                own.update(row.get("recovered", ()))
            elif kind == "witness_hit":
                witnesses += 1
            elif kind == "cut_hit":
                intercepts += 1
            elif kind == "partition":
                preinstalled += row["preinstalled"]
                intercepts += row["cut_intercept_hits"]
            elif kind in ("batch", "precheck"):
                reasons.update(row["terminals"].values())
        return dict(
            run_id=self.run_id,
            self_generated_cuts=len(own),
            imported_cuts=len(received - own),
            cut_intercept_hits=intercepts,
            preinstalled_cuts=preinstalled,
            witness_hub_hits=witnesses,
            child_terminals=dict(reasons),
        )


@dataclass
class _Node:
    path: str
    depth: int
    parent: str | None = None
    attempt: int = 0
    seq: int = 0
    proof: Callable | None = None
    proof_at: float | None = None


_current: ContextVar[_Run | None] = ContextVar("solver_run", default=None)
_node: ContextVar[_Node | None] = ContextVar("solver_node", default=None)
_pending: ContextVar[tuple[str, Any] | None] = ContextVar("solver_task", default=None)
_ids = itertools.count()


def run_id():
    run = _current.get()
    return run.run_id if run else None


def enabled():
    return _current.get() is not None


def path():
    node = _node.get()
    return node.path if node else "r"


def next_path(kind):
    node = _node.get()
    if not node:
        return f"r.{kind}{os.getpid()}-{next(_ids)}"
    node.seq += 1
    return f"{node.path}.a{node.attempt}.{kind}{node.seq}"


def attempt(k):
    node = _node.get()
    if node:
        node.attempt = k


@contextmanager
def resume_branch(label, depth, number):
    """恢复树中已有子题。每个任务用独立编号，路径只在新建子题时分配。"""
    previous = _node.get()
    state = _Node(label, depth, previous.path if previous else None, attempt=number)
    token = _node.set(state)
    try:
        yield
    finally:
        _node.reset(token)


def emit(event, **payload):
    run = _current.get()
    if not run:
        return
    node = _node.get()
    record = dict(
        run_id=run.run_id,
        t=round(monotonic() - run.started, 6),
        pid=os.getpid(),
        shard=run.shard,
        node_path=path(),
        depth=node.depth if node else None,
        attempt=node.attempt if node else None,
        event=event,
    )
    record.update(payload)
    buf = (
        json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()
    # 每行一次 O_APPEND 写。进度事件无 fsync，不与断点或证明共用文件。
    with (run.directory / "events.jsonl").open("ab", buffering=0) as f:
        if f.write(buf) != len(buf):
            raise OSError("事件记录写入不完整")


@contextmanager
def recording(directory, shard=0):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    out = directory / "events.jsonl"
    run = _Run(
        directory, uuid4().hex, shard, monotonic(), out.stat().st_size if out.exists() else 0
    )
    tok = _current.set(run)
    try:
        emit("run_start", wall_time=time())
        yield run
    finally:
        _current.reset(tok)


def failure(origin, message, **extra):
    emit("error", terminal=ERROR, origin=origin, traceback=message, **extra)
    return RuntimeError(f"{origin}: {message}")


def exception_text():
    return traceback.format_exc()


@contextmanager
def task(child_path, notify=None):
    token = _pending.set((child_path, notify))
    try:
        yield
    finally:
        _pending.reset(token)


def deny(source):
    """只向本调用的直接上级报告，内部某个切法失败不能证否当前节点。"""
    node = _node.get()
    if node is None or node.proof_at is not None:
        return
    node.proof_at = monotonic()
    if node.proof is not None:
        node.proof(node.proof_at, source)
    emit("proof", source=source)


def observe_node(fn, *, placement_trial=False):
    @wraps(fn)
    def wrapper(q, *args, **kwargs):
        depth = kwargs.get("depth", 0)
        pending = _pending.get()
        label, notify = pending or (next_path("n"), None)
        node = _Node(label, depth, path() if _node.get() else None, proof=notify)
        token = _node.set(node)
        clear = _pending.set(None)
        start = monotonic()
        cfg = kwargs["config"]
        try:
            emit(
                "node_start",
                parent_path=node.parent,
                placement_trial=placement_trial,
                frame=q["框"],
                # 在求解开始前保留实发契约，含父层临时限制。进程中途退出也能按原题复查。
                contract=q,
                medium_probe=getattr(cfg, "medium_probe", None),
                n=sum(q["规格"].values()),
                pins=len(q.get("过界带") or ()),
                seed=cfg.seed,
                budget_s=max(0.0, kwargs["deadline"] - start),
                cores=cfg.workers,
                unit=getattr(cfg, "work_unit", None),
            )
            result = fn(q, *args, **kwargs)
            if result.proven_infeasible:
                deny("node")
            result.terminal = terminal(result, expired=monotonic() >= kwargs["deadline"])
            emit(
                "node_end",
                terminal=result.terminal,
                status=result.status,
                proof_s=None if node.proof_at is None else node.proof_at - start,
                elapsed_s=monotonic() - start,
            )
            return result
        except Exception:
            emit("error", origin="node", terminal=ERROR, traceback=exception_text())
            raise
        finally:
            _pending.reset(clear)
            _node.reset(token)

    return wrapper


def observe_contract(fn):
    @wraps(fn)
    def wrapper(q, *a, **kw):
        cfg = kw.get("config")
        if not (cfg and cfg.run_dir and cfg.trace) or enabled():
            return fn(q, *a, **kw)
        with recording(cfg.run_dir, cfg.shard_id) as run:
            try:
                res = fn(q, *a, **kw)
                counters = run.summarize()
                counters["terminal"] = res.stats.get("terminal") or terminal(res)
                sessions = (
                    Path(cfg.shared_hub_dir) / "active_sessions.json"
                    if cfg.shared_hub_dir
                    else None
                )
                if sessions is not None and sessions.is_file():
                    counters["lease_slots"] = json.loads(sessions.read_text()).get(
                        "lease_slots", []
                    )
                res.stats.update(counters)
                emit(
                    "run_end",
                    status=res.status,
                    certified=res.certified,
                    elapsed_s=res.elapsed_s,
                    **counters,
                )
                return res
            except Exception:
                emit("error", terminal=ERROR, origin="contract", traceback=exception_text())
                raise

    return wrapper


def assignment(blocks):
    """各区的物理分配。保留过界带的配对、速率和段，去掉临时拼接限制。"""
    keys = ("框", "规格", "核心", "空地", "成品箱", "墙口", "墙口配额", "过界带")
    return [{k: b[k] for k in keys if k in b} for b in blocks]


def assignment_id(blocks):
    return sha256(
        json.dumps(assignment(blocks), ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


class PartitionCurve:
    """The CP callbacks only update memory. One record per partition call."""

    def __init__(self, start):
        self.start = start
        self.first_raw = None
        # raw/valid 始终只计自由搜索的回调。固定几何的求解另记，避免改变旧数据口径。
        self.first_valid = None
        self.fixed_valid_s = None
        self.fixed_attempts = []
        self.applied_avoids = []
        self.solution_source = None
        self.points = []
        self.round = 0
        self.raw_count = 0
        self.valid_count = 0
        self.preinstalled = 0
        self.after_preload = None
        self.after_warm = None
        self.stop = None
        self.last_status = None
        self.watchdog = {}
        self.intercepts = Counter()
        self.rejections = Counter()

    def relative(self):
        return round(monotonic() - self.start, 6)

    def raw(self):
        self.raw_count += 1
        if self.first_raw is None:
            self.first_raw = self.relative()

    def accepted(self, improved, cross, starve, deficit, objective, empty_score=None):
        self.valid_count += 1
        now = self.relative()
        if self.first_valid is None:
            self.first_valid = now
        if improved:
            self.points.append(
                dict(
                    t_rel=now,
                    lazy_round=self.round,
                    cross_belts=cross,
                    max_starve=starve,
                    max_deficit=deficit,
                    objective=objective,
                    empty_score=empty_score,
                )
            )

    def rejected(self, violation):
        for key in ("bare_bad", "core_bad", "contract_bad", "empty_bad", "placement_bad", "retry_duplicate"):
            if violation.get(key):
                self.rejections[key] += 1
        self.rejections.update(v[-1] for v in violation.get("arith_bad", ()))
        for idx, r, _ in violation.get("cut_hits", ()):
            self.intercepts[r.get("id") or r.get("kind", "cut")] += 1

    def finish(self, part, plan, initial, budget, seed, workers):
        reason = self.stop
        if plan.stats.get("pruned_by_bound"):
            reason = "bound"
        elif self.last_status == "OPTIMAL" and not self.stop:
            reason = "solution" if part.proof_mode else "optimal"
        elif self.last_status == "INFEASIBLE":
            reason = "restricted_infeasible"
        elif not reason:
            reason = "budget_exhausted" if plan.status != "FEASIBLE" else "solution"
        return dict(
            frame=part.raw_parent["框"],
            n=part.total_machines,
            cap=part.cap,
            seed=seed,
            workers=workers,
            status=plan.status,
            stop_reason=reason,
            budget_s=budget,
            t_model_built=part._built_at - self.start,
            **part.work.summary(),
            model_complete=not part.build_interrupted,
            t_preinstalled=self.after_preload,
            t_warmed=self.after_warm,
            t_first_raw_sol=self.first_raw,
            t_first_valid_sol=self.first_valid,
            fixed_attempts=self.fixed_attempts,
            applied_avoids=self.applied_avoids,
            root_assignment=(
                assignment(plan.blocks) if part.root_decide and plan.blocks else None
            ),
            assignment_id=(
                assignment_id(plan.blocks) if part.root_decide and plan.blocks else None
            ),
            t_first_usable_s=(
                self.fixed_valid_s if self.fixed_valid_s is not None else self.first_valid
            ),
            solution_source=(self.solution_source or "free") if plan.blocks else None,
            raw_count=self.raw_count,
            valid_count=self.valid_count,
            improvements=self.points,
            elapsed_s=self.relative(),
            lazy_rounds=plan.lazy_rounds,
            preinstalled=self.preinstalled,
            installed=plan.stats.get("installed_cuts", 0),
            cut_intercept_hits=sum(self.intercepts.values()),
            intercept_ids=self.intercepts,
            rejections=self.rejections,
            initial_estimate_s=initial,
            watchdog=self.watchdog,
            m=len(plan.blocks),
            sizes=[sum(b["规格"].values()) for b in plan.blocks],
            cross_belts=plan.cross_belts if plan.blocks else None,
        )


def observe_partition(fn):
    @wraps(fn)
    def wrapper(self, **kw):
        self.curve = PartitionCurve(self.t_build_start)
        try:
            plan = fn(self, **kw)
        except Exception:
            emit("error", terminal=ERROR, origin="partition", traceback=exception_text())
            raise
        data = self.curve.finish(
            self,
            plan,
            kw.get("est_verify_s"),
            kw.get("budget_s", 5.0),
            kw.get("seed", 317),
            kw.get("workers", 2),
        )
        plan.stats["curve"] = data
        emit("partition", **data)
        return plan

    return wrapper


@dataclass
class ProofResult:
    """A denial that arrived before the worker finished generalizing its cut."""

    status: str = "INFEASIBLE"
    proven_infeasible: bool = True
    power_mode: str = "relaxed_ignore"
    elapsed_s: float = 0.0
    terminal: str = PROVEN
    attribution_attempted: bool = True


class Batch:
    def __init__(self, indices, start, deadline):
        self.indices = indices
        self.start = start
        self.deadline = deadline
        self.name = next_path("j")
        self.tasks = []
        self.started = set()
        self.notices = {}

    def launch(self, idx, budget, workers, extra=False):
        child = f"{self.name}.b{idx}.s{len(self.tasks)}"
        self.tasks.append(
            dict(
                index=idx,
                path=child,
                budget_s=budget,
                workers=workers,
                booster=extra,
                start_s=monotonic() - self.start,
            )
        )
        self.started.add(idx)
        return child

    def notice(self, idx, timepoint, source):
        if idx not in self.notices:
            self.notices[idx] = (max(0.0, timepoint - self.start), source)

    def finish(self, output):
        results = output.results
        for idx, (elapsed, _) in self.notices.items():
            result = results.get(idx)
            if result is None or not getattr(result, "proven_infeasible", False):
                if getattr(result, "status", None) == "FEASIBLE":
                    raise failure("batch", "同一任务同时报告可行和证否", index=idx)
                results[idx] = ProofResult(elapsed_s=elapsed)
        trigger = output.trigger_infeasible_idx
        if trigger is None:
            trigger = output.trigger_unknown_idx
        states = {}
        budgets = {t["index"]: t["budget_s"] for t in self.tasks}
        for i in self.indices:
            res = results.get(i)
            if i not in self.started:
                reason = NOT_STARTED
            elif i in self.notices:
                reason = PROVEN
            elif i in output.cancelled_indices or res is None:
                reason = (
                    CANCELLED
                    if trigger is not None
                    else (EXHAUSTED if monotonic() >= self.deadline else UNDECIDED)
                )
            else:
                reason = terminal(res, expired=output.block_obs_s.get(i, 0) >= budgets[i])
            states[i] = reason
        output.terminals = states
        output.first_proof_s = min((t for t, _ in self.notices.values()), default=None)
        output.terminal = (
            PROVEN
            if PROVEN in states.values()
            else (
                EXHAUSTED
                if EXHAUSTED in states.values()
                else (
                    SUCCESS
                    if all(v == SUCCESS for v in states.values())
                    else NOT_STARTED if not self.started else UNDECIDED
                )
            )
        )
        emit(
            "batch",
            batch=self.name,
            tasks=self.tasks,
            terminals=states,
            terminal=output.terminal,
            trigger=trigger,
            first_proof_s=output.first_proof_s,
            proofs=self.notices,
            elapsed_s=output.elapsed_s,
            waves=output.waves,
            planned_workers=output.parallel_workers,
        )
        return output


def initial_library(library):
    run = _current.get()
    if run:
        run.baseline = frozenset(library.rules)
        emit("library", preexisting=len(run.baseline))


def imported(ids, *, recovered=()):
    run = _current.get()
    if not run or run.baseline is None:
        return
    added = set(ids) - run.baseline
    recovered = set(recovered) - run.baseline
    if added or recovered:
        emit("import", ids=sorted(added), recovered=sorted(recovered))


def observe_refinement(fn):
    @wraps(fn)
    def wrapper(self, q, *a, **kwargs):
        begin = monotonic()
        previous = kwargs.get("on_proven")
        source = kwargs.get("source") or {}
        certified_at = None

        def accepted():
            nonlocal certified_at
            certified_at = monotonic()
            if previous:
                previous()
            emit(
                "refine_start",
                stage=source.get("stage"),
                frame=q["框"],
                reproof_s=certified_at - begin,
            )

        kwargs["on_proven"] = accepted
        result = fn(self, q, *a, **kwargs)
        end = monotonic()
        emit(
            "refine_end",
            stage=source.get("stage"),
            frame=q["框"],
            validated=certified_at is not None,
            rule_id=result.get("id") if result else None,
            total_s=end - begin,
            refinement_s=end - certified_at if certified_at is not None else None,
        )
        return result

    return wrapper


def production_progress(blocks, pools) -> tuple[int, int, int]:
    """分别统计含制造机的块数、已交回摆法的块数及其覆盖台数。"""
    counts = [sum(q["规格"].values()) for q in blocks]
    solved = [n for i, n in enumerate(counts) if n and pools.get(i)]
    return sum(n > 0 for n in counts), len(solved), sum(solved)


def observe_join(fn):
    @wraps(fn)
    def wrapper(parent_q, blocks, **kwargs):
        start = monotonic()
        out = fn(parent_q, blocks, **kwargs)
        elapsed = monotonic() - start
        if out.status == "NEED_REPAIR":
            session = kwargs["session"]
            emit("repair_request", slots=session.slots, children=sorted(session.pending),
                 frame=parent_q["框"], elapsed_s=elapsed, request=session.requests)
            return out
        out.terminal = terminal(out, expired=elapsed >= kwargs.get("budget_s", float("inf")))
        precheck = out.stats.get("precheck")
        if precheck:
            states = {
                i: (
                    PROVEN
                    if i in out.failed_indices
                    else SUCCESS if out.pools.get(i) else NOT_STARTED
                )
                for i in range(len(blocks))
            }
            emit("precheck", reason=precheck, terminals=states)
        production, completed, machines = production_progress(blocks, out.pools)
        emit(
            "join",
            production_blocks=production,
            solved_production=completed,
            solved_machines=machines,
            status=out.status,
            terminal=out.terminal,
            frame=parent_q["框"],
            elapsed_s=elapsed,
            budget_s=kwargs.get("budget_s"),
            per_child_s=kwargs.get("per_child_budget_s"),
            nblocks=len(blocks),
            solved=[i for i, v in out.pools.items() if v],
            failed=out.failed_indices,
            unknown=out.unknown_indices,
            conflicts=out.conflict_pairs,
            rounds=out.conflict_rounds,
            first_proof_s=out.stats.get("first_proof_s"),
            notes=out.notes[-2:],
        )
        return out

    return wrapper
