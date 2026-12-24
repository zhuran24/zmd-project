"""所有 CP-SAT 求解都从这里走。判了无解要换一条求解路线复查，两次一致才采信。

OR-Tools 偶尔把有解的模型报成无解，换随机种子查不出来，换预处理和搜索策略多半能查出来。
复查没有算完时按未定处理。复查找到了解，就直接用这个解，并把模型留档。
"""

from math import inf
import os
from pathlib import Path
from time import monotonic, time_ns
from warnings import warn

from ortools.sat.python import cp_model as cp

# 已知的误报多出在预处理，这里关掉其中两步，再改用随机搜索。用时和第一次相当。
RECHECK = dict(
    cp_model_use_sat_presolve=False,
    cp_model_probing_level=0,
    search_branching=cp.RANDOMIZED_SEARCH,
)
ARCHIVE = Path.home() / "zmd-work/runs/cpsat-误报无解"


def _solve(model, budget_s, workers, work_limit, parameters):
    solver = cp.CpSolver()
    solver.parameters.max_time_in_seconds = max(0, budget_s)
    solver.parameters.num_workers = workers
    solver.parameters.max_deterministic_time = work_limit
    for name, value in parameters.items():
        setattr(solver.parameters, name, value)
    status = solver.solve(model)
    if status == cp.MODEL_INVALID:
        raise RuntimeError(f"CP-SAT 模型非法 {solver.solution_info()}")
    return status, solver


def solve(
    model: cp.CpModel, budget_s: float, *, workers: int = 1, work_limit: float = inf, **parameters
):
    """返回状态和对应的求解器。

    时限和确定性工作量上限由两次求解共用，求解器里的用时和工作量是两次合计。
    其余参数用 SatParameters 的字段名，只影响第一次求解。
    """
    deadline = monotonic() + budget_s
    status, first = _solve(model, budget_s, workers, work_limit, parameters)
    if status != cp.INFEASIBLE:
        return status, first
    spent = first.response_proto
    time_left, work_left = deadline - monotonic(), work_limit - spent.deterministic_time
    if time_left <= 0 or work_left <= 0:
        return cp.UNKNOWN, first
    status, second = _solve(model, time_left, workers, work_left, RECHECK)
    second.response_proto.wall_time += spent.wall_time
    second.response_proto.deterministic_time += spent.deterministic_time
    if status in (cp.OPTIMAL, cp.FEASIBLE):
        _report(model, workers, parameters)
    return status, second


def _report(model, workers, parameters):
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    path = ARCHIVE / f"{time_ns()}-{os.getpid()}.pb"
    saved = f"模型存在 {path}" if model.export_to_file(str(path)) else "模型没能存下"
    warn(
        f"OR-Tools 把有解的模型报成无解，已改用复查找到的解。{saved}，"
        f"第一次求解用 {workers} 个线程，参数 {parameters}",
        stacklevel=3,
    )
