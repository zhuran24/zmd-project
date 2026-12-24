"""单项 CP-SAT 工作量。每次重新求解只能申请本次任务尚未消费的余额。"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite


@dataclass(frozen=True)
class TaskLimits:
    # 本机试验起点，只决定一次尝试，绝不参与证否。可在命令行独立调整。
    plan: float = 18
    leaf: float = 2
    count: int | None = None

    def __post_init__(self):
        if not all(isfinite(x) and x > 0 for x in (self.plan, self.leaf)):
            raise ValueError("单任务工作量应为有限正数")
        if self.count is not None and (type(self.count) is not int or self.count < 1):
            raise ValueError("任务数上限应为正整数")


@dataclass
class Work:
    limit: float | None = None
    used: float = 0.0
    calls: list = field(default_factory=list)

    def __post_init__(self):
        if self.limit is not None and (self.limit < 0 or not isfinite(self.limit)):
            raise ValueError("工作量须为非负有限数")

    @property
    def remaining(self):
        return float("inf") if self.limit is None else max(0.0, self.limit - self.used)

    def solve(self, phase, solver, model, callback=None, *, allowance=None):
        cap = self.remaining
        if allowance is not None:
            cap = max(0, min(cap, allowance))
        if isfinite(cap):
            # 并行子求解器在同步点才汇总工作量。分给各工作线程的是申请上限，
            # 下次申请按实际返回的总量扣除，同步延迟引起的超额如实保留。
            solver.parameters.max_deterministic_time = cap / max(1, solver.parameters.num_workers)
        status = solver.solve(model, callback)
        spent = float(solver.response_proto.deterministic_time)
        self.used += spent
        self.calls.append((phase, cap if isfinite(cap) else None, spent))
        return status

    def summary(self):
        return dict(work_limit=self.limit, work_used=self.used, work_calls=self.calls)
