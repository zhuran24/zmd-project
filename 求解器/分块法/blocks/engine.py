"""递归分块主循环。节点只接收本题的答案，分法只接收自己这组孩子的答案。

每个生成器一次只做一项工作，随后交还执行权。新切法、旧分支、未定直摆都能再轮到。
子题无解只结束当前分法；枚举器耗尽也不发父题的无解证明。
"""

from __future__ import annotations

from collections import Counter, deque
from traceback import format_exc
import json
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic, process_time

from . import lower, native, seam, verify
from .cache import Pictures
from .contract import BlockContract, Result, Rect, pole_body
from .flow import balance
from .upper.facilities import PositionSearch
from .verify.geometry import find_empty_rect
from .cuts import CutBook
from .partition import Plan
from .replay import record_plan
from .policy import Search, repeated_plan, SEED_RANGE
from .paths import outside_repo
from .upper import Choices, Planner
from .validate import validate


class StopSearch(Exception):
    """仅供整次预算正常结束。其他异常一律向外报告。"""


class Run:
    def __init__(self, settings, output=None):
        self.settings = settings
        self.start = monotonic()
        self._native_setup_s: float | None = None
        self.stream = output
        self.tasks = 0
        self.counts = Counter()

    def prepare_native(self) -> float:
        """整棵树共用首次准备结果，后面的直摆没有准备耗时。"""
        if self._native_setup_s is not None:
            return 0.0
        started = monotonic()
        native.prepare()
        self._native_setup_s = monotonic() - started
        return self._native_setup_s

    def elapsed(self) -> float:
        """整题与单次任务共用搜索时钟，首次编译和等待编译锁单独计时。"""
        return monotonic() - self.start - (self._native_setup_s or 0.0)

    def remaining(self):
        return max(0, self.settings.seconds - self.elapsed())

    def emit(self, kind, path, **fields):
        self.counts[kind] += 1
        if self.stream:
            entry = {"event": kind, "path": path, "t": round(self.elapsed(), 6), **fields}
            self.stream.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n")
            self.stream.flush()

    def check(self):
        if not self.remaining():
            raise StopSearch("BUDGET_EXHAUSTED")
        if self.settings.task_limit is not None and self.tasks >= self.settings.task_limit:
            raise StopSearch("TASK_LIMIT")

    @contextmanager
    def task(self, action, path, budget, **details):
        self.check()
        self.tasks += 1
        task = self.tasks
        now = self.elapsed()
        before = process_time()
        end = min(self.settings.seconds, now + budget)
        self.emit("start", path, task=task, action=action, budget_s=end - now, **details)
        result = {}
        try:
            yield lambda: max(0, end - self.elapsed()), result
        except BaseException:
            self.emit(
                "error", path, task=task, action=action, status="CRASH_ERROR", trace=format_exc()
            )
            raise
        else:
            self.counts[action] += 1
            self.emit(
                "done",
                path,
                task=task,
                action=action,
                elapsed_s=self.elapsed() - now,
                local_cpu_s=process_time() - before,
                **result,
            )


@dataclass(frozen=True)
class Node:
    q: BlockContract
    freedom: Choices
    path: str = "r"
    depth: int = 0


@dataclass(frozen=True)
class Answer:
    question: BlockContract
    result: Result
    verification: dict | None = None

    def __post_init__(self):
        if self.result.temporary != self.question.temporary:
            raise ValueError("答复没有保留这次求解的试探条件")

    @classmethod
    def solved(cls, question, image, reason=""):
        result = Result("FEASIBLE", image, reason, temporary=question.temporary)
        return cls(question, result)


@dataclass(frozen=True)
class Report:
    answer: Answer
    terminal: str
    tasks: int
    elapsed_s: float
    counters: dict[str, int]

    @property
    def status(self):
        return self.answer.result.status


def movable(q, choices: Choices) -> bool:
    return bool(
        q.target
        or (q.core and q.core.xy is None)
        or choices.move_reserve
        or (q.core and (choices.move_core or choices.turn_core))
        or choices.wall_gap
        or choices.ore_split
        or choices.product_sinks != "fixed"
    )


def delegate(plan: Plan, i: int, node: Node, *, enabled: bool) -> Choices:
    """只有整块预留地随同一个孩子下去时，该孩子才能在框内重新选址。"""
    child = plan.children[i]
    allowed = node.freedom
    common = Choices(all_rates=allowed.all_rates, encoding=allowed.encoding)
    if not enabled:
        return common
    whole = len(plan.parent.reserves) == 1 and child.reserves == plan.parent.reserves
    return replace(
        common,
        move_core=bool(child.core and (allowed.move_core or node.q.core.xy is None)),
        turn_core=bool(allowed.turn_core and child.core),
        move_reserve=bool(whole and (allowed.move_reserve or node.q.target)),
    )


def resolved_plan(request, allowed, plan, permissions, answers):
    """逐层回填。不能在验收前偷偷收回上级已钉死的条件。"""
    children = []
    core = plan.parent.core
    reserves = plan.parent.reserves
    for q, permission, answer in zip(plan.children, permissions, answers, strict=True):
        permission.check_selection(q, answer.question)
        children.append(answer.question)
        if q.core:
            core = answer.question.core
        if permission.move_reserve:
            reserves = answer.question.reserves
    parent = replace(plan.parent, core=core, reserves=reserves)
    final = Plan(parent, tuple(children), plan.exchanges)
    final.verify_for(request, allowed)
    return final


def realized(q, picture):
    """找回逐格求解已经留出的真实空地，然后按该坐标交付原题。"""
    if not q.target:
        return q
    occupied = {xy for u in picture.units for xy in u.rect.cells()}
    occupied.update(c for p in picture.poles for c in pole_body(p).cells())
    area = find_empty_rect(occupied, q.frame, required_size=q.target)
    if area is None:
        raise ValueError("求解结果未留下原题要求的空地")
    return replace(q, reserves=(*q.reserves, Rect(area.x, area.y, *q.target)), target=None)


class SearchTree:
    def __init__(self, run: Run, cuts: CutBook, pictures: Pictures, factory: bool):
        self.run = run
        self.cfg = run.settings
        self.cuts = cuts
        self.pictures = pictures
        self.factory = factory
        self.seed = self.cfg.seed
        self.failed_images = set()

    def screen(self, node):
        """可移动设施的一次摆位被否决时，不能据此否决整个节点。"""
        q = node.q
        with self.run.task("screen", node.path, self.cfg.screen_s, machines=q.machines) as (
            left,
            event,
        ):
            # 位置可动不改变产耗总额。总额本身矛盾时，不依赖当前摆位。
            if balance(q):
                event["status"] = "PROVEN_INFEASIBLE"
                return Answer(
                    q,
                    Result(
                        "INFEASIBLE",
                        reason="物料收支不平",
                        scope="given_contract",
                        temporary=q.temporary,
                    ),
                )
            if q.target or (q.core and q.core.xy is None):
                event["status"] = "UNPLACED"
                return None
            picture = self.pictures.get(q, excluded=self.failed_images, budget_s=left())
            if picture is not None:
                event["status"] = "CACHE_HIT"
                return Answer.solved(q, picture, "原题重验通过")
            rejected = self.cuts.inspect(q, left())
            if rejected is None:
                event["status"] = "OPEN"
                return None
            event.update(reason=rejected.cause, status="REJECTED_PLACEMENT")
            if movable(q, node.freedom):
                return None
            event["status"] = "PROVEN_INFEASIBLE"
            return Answer(
                q,
                Result(
                    "INFEASIBLE",
                    reason=rejected.cause,
                    scope="given_contract",
                    temporary=q.temporary,
                ),
            )

    def _construct(self, q, attempt, left, event):
        if native.eligible(q) and self.cfg.use_router(q, attempt):
            if left() > 0:
                event["prepare_s"] = self.run.prepare_native()
            trial = native.construct(
                q, budget_s=left(), workers=self.cfg.leaf_threads, seed=self.seed
            )
            self.run.counts["router_starts"] += trial.launched
            event.update(backend="native", launches=trial.launched)
            return Result(
                "FEASIBLE" if trial.layout else "UNKNOWN",
                trial.layout,
                trial.reason,
                temporary=q.temporary,
            )
        event["backend"] = "python"
        return lower.solve(q, budget_s=left(), workers=self.cfg.leaf_threads, seed=self.seed)

    def direct(self, node):
        """保留对原题的引用。选过一个具体姿态后，不能把它的失败写给整题。"""
        attempt = 0
        positions = None
        while True:
            with self.run.task(
                "direct",
                node.path,
                self.cfg.direct_s,
                seed=self.seed,
                workers=self.cfg.leaf_threads,
            ) as (left, event):
                if positions is None:
                    positions = PositionSearch(node.q, node.freedom)
                pose = positions.choose(left(), self.seed)
                if pose.status == "EXHAUSTED":
                    event.update(status="EXHAUSTED", backend="position")
                    return
                q = pose.question
                if pose.status == "UNKNOWN":
                    event["backend"] = "position"
                    result = Result("UNKNOWN", reason="选址未定", temporary=node.q.temporary)
                else:
                    result = self._construct(q, attempt, left, event)
                    attempt += 1
                    self.seed = (self.seed + 1) % SEED_RANGE
                event.update(status=result.status, reason=result.reason, scope=result.scope)
            if result.status == "FEASIBLE":
                yield Answer(realized(q, result.layout), result)
            elif result.status == "INFEASIBLE":
                if result.scope != "given_contract" or result.temporary != q.temporary:
                    raise ValueError("下层否决缺少证明范围或改变了试探前提")
                self.cuts.remember(q, result)
                if q == node.q and not movable(node.q, node.freedom):
                    yield Answer(q, result)
                    return
                if not positions.reject_current():
                    return
                yield None
            else:
                yield None

    def divide(self, node, count):
        """保留同一枚举器。工作量和时间限制只管本次调用。"""
        options = self.cfg.choices_at(node.q, node.depth, node.freedom)
        planner = None
        attempt = 0
        while True:
            attempt += 1
            with self.run.task(
                "plan", node.path, self.cfg.plan_s, parts=count, cap=options.cap, attempt=attempt
            ) as (left, event):
                before = monotonic()
                if planner is None:
                    planner = Planner(node.q, count, options)
                event["model_build_s"] = monotonic() - before
                event["preloaded"] = self.cuts.preload(planner)
                skipped = planner.skipped_families
                proposal = planner.next(
                    budget_s=left(),
                    workers=self.cfg.workers,
                    seed=(self.cfg.seed + attempt - 1) % SEED_RANGE,
                    work_limit=self.cfg.work_limit,
                )
                rejected = planner.skipped_families - skipped
                self.run.counts["excluded_families"] += rejected
                event.update(status=proposal.status, work=proposal.work, excluded_families=rejected)
                if proposal.plan:
                    event["sizes"] = [c.machines for c in proposal.plan.children]
                    event["crossings"] = proposal.plan.crossings
            if proposal.status == "EXHAUSTED":
                return
            yield proposal.plan

    def _check(self, node, answer):
        """对着这一层的原题重验。只有整厂首图还要过真实运行抽查。"""
        question, result = answer.question, answer.result
        if result.status == "INFEASIBLE":
            if question != node.q:
                raise ValueError("不能用另一份题的否决结束当前题")
            return answer
        node.freedom.check_selection(node.q, question)
        try:
            verify.check(question, result.layout, budget_s=self.run.remaining())
        except verify.VerifyUndecidedError as exc:
            self.run.emit("verification_undecided", node.path, reason=str(exc))
            return None
        if node.depth == 0 and self.factory:
            if result.layout in self.failed_images:
                return None
            target = node.q.required_size
            checks = verify.factory(
                question,
                result.layout,
                target=target,
                check_offline=self.cfg.check_offline,
                timeout_s=self.run.remaining(),
            )
            self.run.emit(
                "factory",
                node.path,
                status=checks["status"],
                online=checks["online_status"],
                offline=checks["offline_status"],
                reasons=checks["reasons"],
            )
            if not checks["passed"]:
                if checks["online_status"] == "FAILED":
                    self.failed_images.add(result.layout)
                return None
            answer = replace(answer, verification=checks)
        try:
            self.pictures.add(question, result.layout, budget_s=self.run.remaining())
        except verify.VerifyUndecidedError as exc:
            self.run.emit("cache_undecided", node.path, reason=str(exc))
        return answer

    def _screen_group(self, nodes, path, answers):
        """先检查整批，再启动逐格任务。前面已过筛的孩子仍未真正开搜。"""
        pending = deque()
        for i, child in enumerate(nodes):
            candidate = self.screen(child)
            answer = self._check(child, candidate) if candidate else None
            if answer is None:
                pending.append((i, self._explore(child)))
            elif answer.result.status == "INFEASIBLE":
                self.run.emit(
                    "reject_plan",
                    path,
                    child=i,
                    reason=answer.result.reason,
                    cancelled=[j for j, _ in pending],
                    not_started=list(range(i + 1, len(nodes))),
                )
                return None
            else:
                answers[i] = answer
                self.run.emit("child_ready", path, child=i, machines=child.q.machines)
        return pending

    def _reuse_siblings(self, nodes, pending, path, answers):
        """一块新图入库后再问其余兄弟。逐张按目的题重验，不靠形状相同就交付。"""
        for _ in range(len(pending)):
            i, branch = pending.popleft()
            child = nodes[i]
            image = self.pictures.get(
                child.q,
                excluded=self.failed_images,
                budget_s=min(self.cfg.screen_s, self.run.remaining()),
            )
            if image is None:
                pending.append((i, branch))
            else:
                answers[i] = Answer.solved(child.q, image, "同批图按本题复验通过")
                self.run.emit(
                    "child_ready", path, child=i, machines=child.q.machines, source="sibling"
                )

    def _children(self, node, plan, path):
        choices = [
            delegate(plan, i, node, enabled=self.cfg.allow_reposition)
            for i in range(len(plan.children))
        ]
        nodes = [
            Node(q, permission, f"{path}.b{i}", node.depth + 1)
            for i, (q, permission) in enumerate(zip(plan.children, choices, strict=True))
        ]
        answers = [None] * len(nodes)
        pending = self._screen_group(nodes, path, answers)
        if pending is None:
            return
        while pending:
            i, branch = pending.popleft()
            try:
                answer = next(branch)
            except StopIteration:
                self.run.emit("incomplete", path, child=i)
                return
            if answer is None:
                pending.append((i, branch))
            elif answer.result.status == "INFEASIBLE":
                self.run.emit(
                    "reject_plan",
                    path,
                    child=i,
                    reason=answer.result.reason,
                    cancelled=[j for j, _ in pending],
                    not_started=[],
                )
                return
            else:
                answers[i] = answer
                self.run.emit("child_ready", path, child=i, machines=answer.question.machines)
                self._reuse_siblings(nodes, pending, path, answers)
            if pending:
                yield None

        # 具备全部子图时马上试拼，避免在可交卷时又去搜另一张分法。
        resolved = resolved_plan(node.q, node.freedom, plan, choices, answers)
        yield from self._join(resolved, tuple(a.result.layout for a in answers), path, node)

    def _merge(self, plan, pictures, path):
        # 超时不改变组合，也不生成冲突。下次轮到时仍验同一组图。
        budget = self.cfg.join_s
        while True:
            with self.run.task("join", path, budget) as (left, event):
                result = seam.combine(plan, pictures, left())
                event.update(status=result.status, reason=result.reason)
            if result.status != "UNDECIDED":
                return result.layout
            budget = min(2 * budget, self.run.remaining())
            yield None

    def _repair(self, plan, pictures, trial, path, node):
        revised = list(pictures)
        permission = Choices(all_rates=node.freedom.all_rates, encoding=node.freedom.encoding)
        for i, question in enumerate(trial):
            if not seam.needs_repair(plan.children[i], question, pictures[i]):
                continue
            retry = Node(question, permission, f"{path}.b{i}", node.depth + 1)
            for answer in self.visit(retry):
                if answer is None:
                    yield None
                elif answer.result.status == "INFEASIBLE":
                    self.run.emit("reject_slots", path, child=i, reason=answer.result.reason)
                    return
                else:
                    revised[i] = answer.result.layout
                    break
            else:
                self.run.emit("unresolved_slots", path, child=i)
                return
        if revised != list(pictures):
            merged = yield from self._merge(plan, tuple(revised), path)
            if merged:
                yield Answer.solved(plan.parent, merged)

    def _join(self, plan, pictures, path, node):
        merged = yield from self._merge(plan, pictures, path)
        if merged:
            yield Answer.solved(plan.parent, merged)
            return
        yield None
        # 一次只打开一组新口位，与此前尚未做完的派生题轮换。
        trials = enumerate(seam.repairs(plan, pictures, self.cfg.join_s))
        pending = deque()
        while True:
            self.run.check()
            item = next(trials, None)
            if item is not None:
                k, trial = item
                pending.append(self._repair(plan, pictures, trial, f"{path}.try{k}", node))
            if not pending:
                return
            branch = pending.popleft()
            try:
                value = next(branch)
            except StopIteration:
                yield None
                continue
            pending.append(branch)
            yield value
            if value is not None:
                return

    def _attempts(self, node):
        q = node.q
        counts = self.cfg.splits(q, node.depth)
        attempts = deque()
        if self.cfg.repeat:
            options = self.cfg.choices_at(q, node.depth, node.freedom)
            for count in counts:
                proposal = repeated_plan(q, count, options.cap)
                if proposal is not None:
                    attempts.append(iter((proposal,)))
        can_place = not q.is_factory or not counts or not movable(q, node.freedom)
        first = self.cfg.first_is_direct(q)
        if self.cfg.direct and can_place and first:
            attempts.append(self.direct(node))
        attempts.extend(self.divide(node, m) for m in counts)
        if self.cfg.direct and can_place and not first:
            attempts.append(self.direct(node))
        return attempts

    def visit(self, node):
        checked = self.screen(node)
        if checked is not None:
            accepted = self._check(node, checked)
            if accepted:
                yield accepted
                return
        yield None
        yield from self._explore(node)

    def _explore(self, node):
        attempts = self._attempts(node)
        number = 0
        while attempts:
            self.run.check()
            branch = attempts.popleft()
            try:
                action = next(branch)
            except StopIteration:
                continue
            attempts.append(branch)
            if isinstance(action, Plan):
                number += 1
                path = f"{node.path}.a{number}"
                self.run.emit(
                    "proposal",
                    path,
                    frames=[c.frame for c in action.children],
                    sizes=[c.machines for c in action.children],
                    crossings=action.crossings,
                    plan=record_plan(action) if self.run.stream else None,
                )
                attempts.appendleft(self._children(node, action, path))
            elif isinstance(action, Answer):
                result = self._check(node, action)
                if result is not None:
                    yield result
                    return
            yield None


def _drive(tree: SearchTree, root: Node):
    """这一步只处理搜索是否结束。没有证明的退出路径统一回到未定。"""
    answer = None
    terminal = "NO_MORE_ATTEMPTS"
    try:
        for response in tree.visit(root):
            if response:
                answer = response
                terminal = "SOLVED" if answer.result.status == "FEASIBLE" else "PROVEN_INFEASIBLE"
                break
    except StopSearch as ended:
        terminal = str(ended)
    if answer is None:
        answer = Answer(root.q, Result("UNKNOWN", reason=terminal, temporary=root.q.temporary))
    return answer, terminal


def solve(
    question: BlockContract,
    settings: Search = Search(),
    *,
    choices: Choices = Choices(),
    store: Path | None = None,
    events=None,
    factory: bool | None = None,
) -> Report:
    """搜索一个具体任务。找不到图时，只有直接覆盖入口的否决才算已证无解。"""
    validate(question)
    if factory is not None and factory != question.is_factory:
        raise ValueError("验收范围与原题不一致")
    factory = question.is_factory
    choices.validate(question)
    if store is not None:
        store = outside_repo(store)
    run = Run(settings, events)
    run.emit("ready", "r")
    if store:
        store.mkdir(parents=True, exist_ok=True)
    path = store / "search.db" if store else None
    with CutBook(path, replay_s=min(settings.replay_s, run.remaining())) as cuts, Pictures(
        path
    ) as pictures:
        tree = SearchTree(run, cuts, pictures, factory)
        answer, terminal = _drive(tree, Node(question, choices))
        counters = dict(
            run.counts,
            learned=cuts.learned,
            imported=cuts.imported,
            cut_hits=cuts.hits,
            cached=pictures.hits,
            exact_rejections=len(cuts.exact),
            discarded_images=pictures.rejected,
            unverified_images=pictures.undecided,
        )
        run.emit("finished", "r", terminal=terminal, tasks=run.tasks, counters=counters)
    return Report(answer, terminal, run.tasks, run.elapsed(), counters)
