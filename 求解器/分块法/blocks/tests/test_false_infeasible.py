"""拿求解器自己的模型查 OR-Tools 会不会误报无解。模型怎么改都跟着测，不用另外登记。

先跑几道题，记下每个有解的模型和它的解。再把解的一部分固定住重新求解。
解还在，判无解就一定是误报。
"""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from random import Random
import sys
from time import monotonic
from typing import NamedTuple

from ortools.sat.python import cp_model as cp
import pytest

from blocks import cpsat, engine, lower
from blocks.cases import problem
from blocks.contract import Rect
from blocks.lower.placement import PlacementEnumerator
from blocks.native import placement
from blocks.native.state import Body, Network, Wire
from blocks.policy import Search
from blocks.power import select_poles
from blocks.replay import seal
from blocks.seam import slot_choices
from blocks.tests.test_windows import WINDOWS, _pair
from blocks.upper import Choices, Planner
from blocks.upper.facilities import PositionSearch

PACKAGE = Path(cpsat.__file__).parent
FIXED_SHARES = (0.1, 0.4, 0.7, 0.9)
TRIALS_PER_MODULE = 160


class Solved(NamedTuple):
    module: str
    model: cp.CpModel
    values: list[int]
    parameters: dict


def module_name(path: Path) -> str | None:
    """统一入口和测试以外的 blocks 源码，用相对路径称呼。"""
    if PACKAGE not in path.parents or "tests" in path.parts or path.name == "cpsat.py":
        return None
    return path.relative_to(PACKAGE).as_posix()


def modules_that_solve() -> set[str]:
    return {
        module_name(path)
        for path in PACKAGE.rglob("*.py")
        if module_name(path) and "cpsat.solve(" in path.read_text(encoding="utf-8")
    }


def record(monkeypatch) -> list[Solved]:
    solved = []
    real = cpsat._solve

    def spy(model, budget_s, **parameters):
        status, solver = real(model, budget_s, **parameters)
        if status in (cp.OPTIMAL, cp.FEASIBLE):
            frame = sys._getframe(1)
            while not (module := module_name(Path(frame.f_code.co_filename))):
                frame = frame.f_back
            values = list(solver.response_proto.solution)
            solved.append(Solved(module, model.clone(), values, parameters))
        return status, solver

    monkeypatch.setattr(cpsat, "_solve", spy)
    return solved


def run_cases(monkeypatch):
    """每个会求解的模块至少跑到一次。漏了哪个模块，下面的测试会指出来。"""
    planning = dict(constructor="python", workers=2, direct=False)
    engine.solve(problem(44), Search(seconds=4, root_count=2, **planning))
    engine.solve(problem(219), Search(seconds=6, root_count=6, **planning))
    # 以下几步找到解就返回，时限只防卡死。
    PositionSearch(problem(219), Choices()).choose(30, 317)
    plan = Planner(problem(44), 2).next(budget_s=30).plan
    next(slot_choices(plan.children, 30))
    for path in sorted(WINDOWS.glob("实*.json")):
        q, g = _pair(path.stem)
        lower.solve(q, budget_s=1)
        PlacementEnumerator(q, monotonic() + 30).next_candidate()
        select_poles(q, (g,), 30)
        seal(q, g, 30)
    # 原生初摆平时在子进程里跑，而且贪心摆不下才求解。
    monkeypatch.setattr(placement, "_greedy", lambda *args: False)
    pair = [Body("精炼炉", "甲"), Body("精炼炉", "乙")]
    placement.positions(Rect(8, 10, 6, 3), Network(pair, [Wire(0, 1, "蓝铁块", 20)], 0), 3, 30)


def wrongly_infeasible(case: Solved, share: float, seed: int) -> bool:
    model, random = case.model.clone(), Random(seed)
    for i, value in enumerate(case.values):
        if random.random() < share:
            model.add(model.get_int_var_from_proto_index(i) == value)
    return cpsat._solve(model, 2, **case.parameters)[0] == cp.INFEASIBLE


@pytest.mark.smoke
def test_solver_never_calls_our_solvable_models_infeasible(monkeypatch):
    with monkeypatch.context() as patch:
        solved = record(patch)
        run_cases(patch)
    by_module = defaultdict(list)
    for case in solved:
        by_module[case.module].append(case)
    assert by_module.keys() == modules_that_solve(), "有模块的求解没被这里的题跑到"
    # 模型多就跨全程取样，模型少就多换几组固定的变量。
    trials = [
        (cases[i * len(cases) // TRIALS_PER_MODULE], FIXED_SHARES[i % len(FIXED_SHARES)], i)
        for cases in by_module.values()
        for i in range(TRIALS_PER_MODULE)
    ]
    with ThreadPoolExecutor(max(1, os.cpu_count() // 2)) as pool:
        verdicts = list(pool.map(lambda trial: wrongly_infeasible(*trial), trials))
    wrong = [(case.module, share, seed) for (case, share, seed), bad in zip(trials, verdicts) if bad]
    assert not wrong


def test_the_check_reports_a_lying_solver(monkeypatch):
    model = cp.CpModel()
    model.add(model.new_int_var(0, 5, "") >= 3)
    case = Solved("example.py", model, [4], {"num_workers": 1})
    assert not wrongly_infeasible(case, 1, 0)
    monkeypatch.setattr(cpsat, "_solve", lambda *_, **__: (cp.INFEASIBLE, None))
    assert wrongly_infeasible(case, 1, 0)
