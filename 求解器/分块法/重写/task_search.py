"""一条车道内的递归分块。每次派工只推进一个有界的搜索或验收任务。"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
import os
from time import monotonic, process_time
from typing import Any

from . import bare_table, observation as obs, packing, refinement, seam, sections, upper
from .accept import is_strictly_better_score
from .facilities import FIXED, Mobility, Placement
from .spec import compute_true_net_free
from .scheduling import grid_load, cheap_layout
from .work import TaskLimits, Work


@dataclass
class Proposal:
    plan: upper.PartitionPlan
    number: int
    scope: Mobility
    children: list
    cost: float = 0
    elapsed: float = 0
    closed: bool = False
    session: seam.JoinSession = field(default_factory=seam.JoinSession)
    before_repair: list | None = None
    following: Any = None
    pending: set[str] = field(default_factory=set)

    def pools(self):
        return {
            i: [c.result.witness]
            for i, c in enumerate(self.children)
            if c.result is not None and c.result.witness is not None
        }

    def request_repair(self, parent):
        self.before_repair = self.children
        self.children = list(self.children)
        self.pending.clear()
        self.following = None
        for i, q in self.session.pending.items():
            path = f"{parent.path}.a{self.number}.r{self.session.requests}.b{i}"
            self.children[i] = Region(
                q,
                path,
                parent.depth + 1,
                self.scope.for_block(q),
                parent_path=parent.path,
                margin=compute_true_net_free(q)["net_free"],
            )


def _processor_cost():
    usage = os.times()
    return process_time() + usage.children_user + usage.children_system


@dataclass
class Region:
    q: dict
    path: str
    depth: int
    mobility: Mobility = FIXED
    force_split: bool = False
    root_k: int | None = None
    target: Any = None
    lower: tuple[int, int] = (0, 0)
    calls: int = 0
    generated: int = 0
    generator_cost: float = 0
    spent: float = 0
    elapsed: float = 0
    explored: dict = field(default_factory=dict)
    exhausted: set = field(default_factory=set)
    proposals: list = field(default_factory=list)
    result: Any = None
    paused: bool = False
    screened: bool = False
    layout_limit: float | None = None
    layout_cost: float = 0
    seen_witnesses: int = -1
    parent_path: str | None = None
    margin: int = 0
    next_frame: int = 2
    expansion: int | None = None
    current: Proposal | None = None

    @property
    def n(self):
        return sum(self.q["规格"].values())

    def next_slots(self):
        if self.root_k:
            return None if self.root_k in self.exhausted else self.root_k
        if self.expansion and self.expansion not in self.exhausted:
            return self.expansion
        return next((m for m in range(self.next_frame, self.n + 1) if m not in self.exhausted), None)


class TaskSearch:
    def __init__(self, cfg, library, hub, hw, cores, deadline, solve_leaf, prove, history, sync):
        self.cfg, self.library, self.hub = cfg, library, hub
        self.limits = TaskLimits(cfg.plan_work, cfg.leaf_work, cfg.task_limit)
        self.hw = hw
        self.cores = list(cores or hw.allowed_cores or sorted(os.sched_getaffinity(0)))
        self.workers = min(len(self.cores), hw.cores_per_lane)
        self.deadline = deadline
        self.solve_leaf, self.prove = solve_leaf, prove
        self.history, self.sync = history, sync
        self.jobs = 0
        self.layouts = 0

    def remaining(self):
        return max(0, self.deadline - monotonic())

    def run(self, q, mobility, depth, root_k, target, lower, *, force_split):
        from .solver import _NodeOutcome

        root = Region(q, obs.path(), depth, mobility, force_split, root_k, target, lower)
        root.screened = force_split and not q["过界带"] and node_is_factory(q)
        while self.remaining() and not root.result and not root.paused:
            if self.limits.count is not None and self.jobs >= self.limits.count:
                break
            refinement.collect()
            if self.library.shared_jsonl_path is not None:
                self.library.import_external_cuts(force=False)
            self.advance(root)
        self.finish_pending(root, obs.EXHAUSTED if not self.remaining() else obs.UNDECIDED)
        obs.emit(
            "task_stop",
            jobs=self.jobs,
            solved=bool(root.result and root.result.witness),
            remaining_s=self.remaining(),
            proposals=root.generated,
        )
        return root.result or _NodeOutcome(status="UNKNOWN", resolved_q=q, no_setup_time=True)

    def advance(self, node):
        """返回是否出现了需要父层重新选择的结果。单纯下探不打断这条路径。"""
        if not node.screened:
            self.execute(node, "screen", self.limits.leaf, self.screen)
            return False
        if self.hub is not None and len(self.hub) != node.seen_witnesses and not node.force_split:
            self.execute(node, "reuse", 0, self.lookup)
            if node.result:
                return True
            return False
        can_split = node.n > 1 and (
            self.cfg.max_recursion_depth is None or node.depth < self.cfg.max_recursion_depth
        )
        m = node.next_slots() if can_split else None
        if self.cfg.max_plans_per_stage and node.generated >= self.cfg.max_plans_per_stage:
            m = None
        open_plans = [p for p in node.proposals if not p.closed]
        branch = node.current or min(open_plans, key=lambda p: p.cost, default=None)
        # 未决的直摆同重分和续做一样记账。无论收到哪个上限，子题只看自己的条件。
        if (
            node.current is None
            and not node.force_split
            and (not can_split or cheap_layout(node.q))
        ):
            if (m is None or node.layout_cost <= node.generator_cost) and (
                branch is None or node.layout_cost <= branch.cost
            ):
                limit = node.layout_limit or self.limits.leaf
                node.layout_cost += self.execute(node, "layout", limit, self.layout, limit)
                return True
        if (
            node.current is None
            and m is not None
            and (branch is None or branch.cost > node.generator_cost)
        ):
            node.generator_cost += self.execute(node, "plan", self.limits.plan, self.plan, m)
            return node.current is None
        elif branch is not None:
            node.current = branch
            signal = self.follow(node, branch)
            if branch.closed or signal:
                node.current = None
            return signal
        else:
            node.paused = True
            return True

    def finish_pending(self, node, reason):
        for p in node.proposals:
            if not p.closed:
                total, done, machines = obs.production_progress(p.plan.blocks, p.pools())
                obs.emit(
                    "partial_plan",
                    node_path=node.path,
                    depth=node.depth,
                    attempt=p.number,
                    terminal=reason,
                    production_blocks=total,
                    solved_production=done,
                    solved_machines=machines,
                    cost=p.cost,
                    not_started=sum(not c.calls for c in p.children),
                )
                for child in p.children:
                    self.finish_pending(child, reason)
                p.closed = True
        if node.parent_path and node.calls and not node.result:
            obs.emit(
                "node_end",
                node_path=node.path,
                depth=node.depth,
                terminal=reason,
                status="UNKNOWN",
                spent=node.spent,
            )

    def lookup(self, node):
        found = self.hub.lookup_witnesses(node.q, max_witnesses=1)
        node.seen_witnesses = len(self.hub)
        return self.success(node, found[0]) if found else "MISS"

    def screen(self, node):
        from .solver import _NodeOutcome, _is_trivial_zero_block, _make_trivial_zero_witness

        q = node.q
        node.screened = True
        if _is_trivial_zero_block(q):
            return self.success(node, _make_trivial_zero_witness(q))
        if self.hub is not None and self.lookup(node) == obs.SUCCESS:
            return obs.SUCCESS
        work = Work(self.limits.leaf)
        failure = None
        packing_status = None
        if not node.mobility.active and self.library.violated_by(q):
            failure = "library"
        elif not node_is_factory(q):
            bad, reason = bare_table.check_arith_l1_plus_infeasible(
                q, free_facilities=node.mobility.active
            )
            if bad:
                failure = reason
            elif q.get("过界带") and sections.conflict(sections.project(q)):
                failure = "sections"
            elif not node.mobility.active:
                geom = packing.from_contract(q)
                need = packing.demands(q, geom, bare_table.rigid_counts(q))
                packing_status = packing.solve(geom, need, self.remaining(), work=work)
                if packing_status == "INFEASIBLE":
                    failure = "cpsat_l1_plus"
        outcome = "UNDETERMINED" if packing_status == "UNKNOWN" else "PASSED"
        obs.emit(
            "screen",
            reason=failure,
            grid_load=grid_load(q),
            packing=packing_status,
            status="INFEASIBLE" if failure else outcome,
            **work.summary(),
        )
        if not failure:
            return outcome
        node.result = _NodeOutcome("INFEASIBLE", proven_infeasible=True, resolved_q=q)
        obs.deny(failure)
        src = {"stage": "task_screen", "depth": node.depth, "reason": failure}
        if failure == "sections":
            self.library.record_sections(
                q, deadline=self.deadline, source=src, allow_second=refinement.active()
            )
        elif failure == "cpsat_l1_plus":
            self.library.record_packing(q, deadline=self.deadline, source=src, confirmed=True)
        elif failure != "library":
            refinement.submit("reprove", q, self.remaining(), src)
        return obs.PROVEN

    def success(self, node, witness):
        from .solver import _NodeOutcome, _pin_contract_to_witness, _clone_witness_without_bundle

        pose = getattr(witness, "placement", None)
        actual = pose.apply(node.q) if pose else node.q
        pinned = _pin_contract_to_witness(actual, witness)
        bundle = [(pinned, _clone_witness_without_bundle(witness))]
        witness._leaf_bundle = bundle
        node.result = _NodeOutcome("FEASIBLE", witness=witness, resolved_q=actual, leaf_bundle=bundle)
        return obs.SUCCESS

    def layout(self, node, limit):
        from .solver import _NodeOutcome, _call_leaf_solver

        node.layout_limit = limit
        seconds = self.remaining()
        # 快筛、查图库和合拢不消耗直摆种子。第一道实际布局题用车道给定的种子。
        seed = self.cfg.seed + self.layouts
        self.layouts += 1
        lr = _call_leaf_solver(
            self.solve_leaf,
            node.q,
            seconds,
            workers=self.workers,
            core_ids=self.cores,
            seed=seed,
            mobility=node.mobility,
            work_limit=limit,
        )
        obs.emit(
            "leaf",
            seed=seed,
            status=lr.status,
            terminal=obs.terminal(lr, expired=not self.remaining()),
            elapsed_s=lr.elapsed_s,
            engine=lr.engine,
            stats=lr.stats,
            budget_s=seconds,
            workers=self.workers,
        )
        if lr.witnesses:
            wit = lr.witnesses[0]
            if self.hub is not None and not node.mobility.active:
                self.hub.publish_witness(node.q, wit)
            return self.success(node, wit)
        if lr.proven_infeasible and not node.mobility.active:
            obs.deny("leaf")
            node.result = _NodeOutcome("INFEASIBLE", proven_infeasible=True, resolved_q=node.q)
            refinement.submit("reprove", node.q, self.remaining(), {"stage": "task_leaf"})
            return obs.PROVEN
        # 同一题不能再切时，再次派到该题才提高工作量。无进展的返回不重复派发。
        if lr.stats.get("cp_status") == "UNKNOWN" and lr.stats.get("work_used", 0):
            node.layout_limit = 2 * max(limit, lr.stats["work_used"])
        elif node.n < 2:
            node.paused = True
        return obs.UNDECIDED

    def execute(self, node, kind, limit, operation, *args):
        self.jobs += 1
        node.calls += 1
        start = monotonic()
        before = _processor_cost()
        with obs.resume_branch(node.path, node.depth, node.calls):
            if node.parent_path and node.calls == 1:
                obs.emit(
                    "node_start",
                    parent_path=node.parent_path,
                    contract=node.q,
                    frame=node.q["框"],
                    n=node.n,
                    pins=len(node.q["过界带"]),
                    cores=self.workers,
                    budget_s=self.remaining(),
                    seed=self.cfg.seed,
                )
            obs.emit("task_start", task=self.jobs, kind=kind, work_limit=limit, n=node.n)
            status = operation(node, *args)
            cost = max(_processor_cost() - before, 1e-9)
            elapsed = monotonic() - start
            node.spent += cost
            node.elapsed += elapsed
            obs.emit(
                "task_done",
                task=self.jobs,
                kind=kind,
                status=status,
                cost=cost,
                elapsed_s=elapsed,
                work_limit=limit,
                n=node.n,
            )
            if node.result:
                for p in node.proposals:
                    if not p.closed:
                        for c in p.children:
                            self.finish_pending(c, obs.CANCELLED)
                        p.closed = True
            if node.parent_path and node.result:
                obs.emit(
                    "node_end",
                    status=node.result.status,
                    terminal=obs.terminal(node.result),
                    spent=node.spent,
                )
        return cost

    def plan(self, node, m):
        node.generated += 1
        node.expansion = None
        if node.depth == 0 and self.sync is not None and self.cfg.optimize_empty_rect:
            lower = self.sync.read_global_best_L()
            if is_strictly_better_score(lower, node.lower):
                node.lower = lower
        obs.emit(
            "allocation",
            grain="task",
            slots=m,
            cap=node.n - 1,
            remaining_s=self.remaining(),
            plan_work=self.limits.plan,
            avoided=len(node.explored),
        )
        plan = upper.propose_partition(
            node.q,
            mobility=node.mobility,
            m=m,
            optional_slots=False,
            max_machines=node.n - 1,
            cut_library=self.library,
            avoid_plans=list(node.explored.values()),
            facility_policy=self.cfg.facility_policy,
            power_policy=self.cfg.power_policy,
            interface_policy=self.cfg.interface_policy,
            root_decide_facilities=(self.cfg.root_decide_facilities if node.depth == 0 else False),
            target_empty_rect=node.target,
            best_lower_bound=node.lower,
            optimize_empty_rect=bool(
                node.depth == 0 and self.cfg.optimize_empty_rect and node.lower[0]
            ),
            budget_s=self.remaining(),
            work_limit=self.limits.plan,
            workers=self.workers,
            seed=self.cfg.seed + node.depth * 97 + node.generated * 13,
        )
        if plan.status == "INFEASIBLE":
            # 只能关掉本次受限提案，不能给整块开无解证明。
            node.exhausted.add(m)
        if plan.blocks or plan.status == "INFEASIBLE":
            node.next_frame = min(node.n, m + 1)
        else:
            node.next_frame = max(2, m - 1)
        if plan.blocks:
            node.explored[obs.assignment_id(plan.blocks)] = {"blocks": plan.blocks}
            scope = (
                Mobility.from_request(node.q, node.target, resolved=plan.parent_q)
                if (node.depth == 0 and node_is_factory(node.q))
                else FIXED
            )
            children = copy.deepcopy(plan.blocks)
            seam._inject_static_illegal_poles(plan.parent_q, children, scope)
            nested = [
                Region(
                    q,
                    f"{node.path}.a{node.generated}.b{i}",
                    node.depth + 1,
                    scope.for_block(q),
                    parent_path=node.path,
                    margin=compute_true_net_free(q)["net_free"],
                )
                for i, q in enumerate(children)
            ]
            node.current = Proposal(plan, node.generated, scope, nested)
            node.proposals.append(node.current)
            if self.history is not None:
                self.history.append(
                    dict(
                        event="partition_proposed",
                        depth=node.depth,
                        attempt=node.generated,
                        m=m,
                        cross_belts=plan.cross_belts,
                    )
                )
        return plan.status

    def follow(self, node, branch):
        ready = [c for c in branch.children if not c.result and not c.paused]
        start = monotonic()
        if ready:
            if not branch.pending:
                branch.pending.update(c.path for c in ready)
            fresh = [c for c in ready if not c.screened]
            if fresh:
                child = min(fresh, key=lambda c: c.margin)
            else:
                turn = [c for c in ready if c.path in branch.pending]
                child = branch.following or min(turn or ready, key=lambda c: (c.spent, c.margin))
                branch.following = child
            before = child.spent
            signal = self.advance(child)
            cost = child.spent - before
            elapsed = monotonic() - start
            node.spent += cost
            node.elapsed += elapsed
            branch.cost += cost
            branch.elapsed += elapsed
            if signal or child.result or child.paused:
                branch.following = None
                branch.pending.discard(child.path)
            if child.result and child.result.proven_infeasible:
                if branch.before_repair is not None:
                    return self.reject_repair(node, branch, child)
                branch.closed = True
                pools = branch.pools()
                count, solved, units = obs.production_progress(branch.plan.blocks, pools)
                obs.emit(
                    "join",
                    node_path=node.path,
                    depth=node.depth,
                    attempt=branch.number,
                    status="CHILD_INFEASIBLE",
                    terminal=obs.PROVEN,
                    frame=node.q["框"],
                    production_blocks=count,
                    solved_production=solved,
                    solved_machines=units,
                    elapsed_s=branch.elapsed,
                    nblocks=len(branch.children),
                    first_proof_s=branch.elapsed,
                    solved=list(pools),
                    failed=[branch.children.index(child)],
                    unknown=[],
                    conflicts=[],
                    rounds=0,
                    notes=["当前分法被子块否决"],
                )
                for c in branch.children:
                    self.finish_pending(c, obs.CANCELLED)
                return True
            # 一次内部碰壁只交还给上一层。仍在等别的子块首次答复时，不换整棵树。
            return not branch.pending and any(not c.result for c in branch.children)
        if not all(c.result and c.result.witness for c in branch.children):
            if branch.before_repair is not None:
                return self.reject_repair(node, branch, None)
            branch.closed = True
            for c in branch.children:
                self.finish_pending(c, obs.CANCELLED)
            return True
        branch.cost += self.execute(node, "join", self.limits.leaf, self.join, branch)
        return branch.closed

    def reject_repair(self, node, branch, child):
        """被钉死的口位无解，不能据此否决未钉口的原块或其父分法。"""
        state = branch.session
        obs.emit(
            "repair_rejected",
            node_path=node.path,
            depth=node.depth,
            attempt=branch.number,
            slots=state.slots,
            child=child.path if child else None,
            terminal=obs.PROVEN if child else obs.UNDECIDED,
        )
        for i in state.pending:
            self.finish_pending(branch.children[i], obs.CANCELLED)
        state.reject()
        branch.children, branch.before_repair = branch.before_repair, None
        branch.pending.clear()
        branch.following = None
        if state.requests < (self.cfg.max_conflict_rounds or len(branch.children)):
            return False
        self.retire(node, branch)
        return True

    @staticmethod
    def retire(node, branch):
        """不重放完全相同的合拢。把受阻的下一层框数交给父题作一次联合重排。"""
        branch.closed = True
        proposed = len(branch.children)
        for child in branch.children:
            if child.result is not None and child.result.witness:
                parts = next(
                    (
                        p
                        for p in child.proposals
                        if p.plan.blocks and all(c.result and c.result.witness for c in p.children)
                    ),
                    None,
                )
                if parts:
                    proposed += len(parts.children) - 1
        if not node.root_k and len(branch.children) < proposed <= node.n:
            node.expansion = proposed
            obs.emit(
                "expand_request",
                node_path=node.path,
                depth=node.depth,
                attempt=branch.number,
                slots=proposed,
            )

    def join(self, node, branch):
        from .solver import _NodeOutcome, _extract_bundle_from_join

        plan = branch.plan
        obs.attempt(branch.number)
        state = branch.session
        branch.before_repair = None
        state.pending.clear()
        work = Work(self.limits.leaf)
        max_requests = self.cfg.max_conflict_rounds or len(branch.children)
        result = seam.solve_and_join_children(
            plan.parent_q,
            plan.blocks,
            initial_pools=branch.pools(),
            cut_library=self.library,
            witness_hub=self.hub,
            initial_obs_s={i: c.elapsed for i, c in enumerate(branch.children)},
            session=state,
            work=work,
            prove_relaxed_fn=self.prove,
            mobility=branch.scope,
            power_policy=self.cfg.power_policy,
            interface_policy=self.cfg.interface_policy,
            budget_s=self.remaining(),
            workers=self.workers,
            hw=self.hw,
            core_ids=self.cores,
            max_conflict_rounds=max_requests,
        )
        obs.emit("seam_work", **work.summary())
        if result.witness:
            actual = result.resolved_q or plan.parent_q
            if node.mobility.active:
                result.witness.placement = Placement.read(actual, node.mobility)
            bundle = _extract_bundle_from_join(
                result.resolved_blocks or plan.blocks, result.child_witnesses
            )
            result.witness._leaf_bundle = bundle
            node.result = _NodeOutcome(
                "FEASIBLE",
                witness=result.witness,
                resolved_q=actual,
                report=result.report,
                leaf_bundle=bundle,
            )
            branch.closed = True
        elif result.status == "NEED_REPAIR" and state.requests <= max_requests:
            branch.request_repair(node)
        else:
            self.retire(node, branch)
            if result.status == "NEED_REPAIR":
                obs.emit("repair_limit", frame=node.q["框"], limit=max_requests)
                return obs.UNDECIDED
        return result.status


def node_is_factory(q):
    from .solver import _is_full_219_factory

    return _is_full_219_factory(q)
