"""所有 CP-SAT 求解都从这里走。判了无解要换一条求解路线复查，两次一致才采信。

OR-Tools 偶尔把有解的模型报成无解，换随机种子查不出来，换预处理和搜索策略多半能查出来。
复查没有算完时按未定处理。复查找到了解，就直接用这个解。
"""

import os
from tempfile import mkstemp
from time import monotonic
from warnings import warn

from ortools.sat.python import cp_model as cp

# 已知的误报多出在预处理，这里关掉其中两步，再同时跑几种搜索策略。用时和第一次相当。
RECHECK = dict(num_workers=4, cp_model_use_sat_presolve=False, cp_model_probing_level=0)


def _solve(model, budget_s, **parameters):
    solver = cp.CpSolver()
    solver.parameters.max_time_in_seconds = max(0, budget_s)
    for name, value in parameters.items():
        setattr(solver.parameters, name, value)
    status = solver.solve(model)
    if status == cp.MODEL_INVALID:
        raise RuntimeError(f"CP-SAT 模型非法 {solver.solution_info()}")
    return status, solver


def solve(model: cp.CpModel, budget_s: float, *, workers: int = 1, **parameters):
    """返回状态和对应的求解器。其余参数用 SatParameters 的字段名，只影响第一次求解。"""
    deadline = monotonic() + budget_s
    status, solver = _solve(model, budget_s, num_workers=workers, **parameters)
    if status != cp.INFEASIBLE:
        return status, solver
    remaining = deadline - monotonic()
    if remaining <= 0:
        return cp.UNKNOWN, solver
    status, solver = _solve(model, remaining, **RECHECK)
    if status in (cp.OPTIMAL, cp.FEASIBLE):
        handle, path = mkstemp(prefix="cpsat-误报无解-", suffix=".pb")
        os.close(handle)
        model.export_to_file(path)
        warn(f"OR-Tools 把有解的模型报成无解，已改用复查找到的解。模型存在 {path}", stacklevel=2)
    return status, solver
