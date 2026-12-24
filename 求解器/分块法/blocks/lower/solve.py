"""下层单块求解统一入口：按 prefers_exact 分派逐格完备 CP-SAT 或刚体枚举走线，三态判定收口于 verdict.decide。"""
from __future__ import annotations

from time import monotonic

from ..contract import BlockContract, Result
from .exact_cpsat import solve_exact
from .necessary import check_necessary
from .router import solve_with_router
from .shared import assemble_layout
from .verdict import Attempt, decide

EXACT_MAX_AREA = 180
EXACT_MAX_RIGID_UNITS = 8


def prefers_exact(q: BlockContract) -> bool:
    """唯一逐格完备规模判据（lower / policy / engine 共用单一来源）。"""
    rigid_count = q.machines + len(q.boxes)
    return q.frame.area <= EXACT_MAX_AREA and rigid_count <= EXACT_MAX_RIGID_UNITS


def solve(
    q: BlockContract,
    *,
    budget_s: float,
    workers: int = 1,
    seed: int = 317,
) -> Result:
    """在 budget_s 时限内求解单块契约 q，返回 FEASIBLE / INFEASIBLE / UNKNOWN。"""
    if budget_s <= 0:
        return decide(q, (Attempt("INCOMPLETE", None, False, "non_positive_budget"),), deadline=monotonic())

    deadline = monotonic() + float(budget_s)
    nec = check_necessary(q, deadline)
    if nec is not None:
        return decide(q, (nec,), deadline=deadline)

    # 没有货流和设施选择时，保留合同指定的桩就有了候选图。仍按原题验收。
    if not (q.specs or q.boxes or q.core or q.pins) and all(q.is_idle(w) for w in q.walls):
        vacant = assemble_layout(q, [], q.power.fixed, {}, [], "vacant")
        result = decide(q, (Attempt("LAYOUT", vacant, tag="vacant"),), deadline=deadline)
        if result.status == "FEASIBLE":
            return result

    if prefers_exact(q):
        attempt = solve_exact(q, deadline, workers=workers, seed=seed)
    else:
        attempt = solve_with_router(q, deadline, workers=workers, seed=seed)
    return decide(q, (attempt,), deadline=deadline)
