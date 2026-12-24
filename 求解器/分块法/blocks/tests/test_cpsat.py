"""无解结论要两条求解路线一致才采信。这里替换求解结果，逐一检查每种分歧怎样收场。"""

from pathlib import Path
from types import SimpleNamespace

from ortools.sat.python import cp_model as cp
import pytest

from blocks import cpsat

PACKAGE = Path(cpsat.__file__).parent


def pigeons(holes):
    """三只鸽子进 holes 个笼子。"""
    model = cp.CpModel()
    model.add_all_different([model.new_int_var(1, holes, "") for _ in range(3)])
    return model


@pytest.fixture
def scripted(monkeypatch):
    """前几次求解按给定状态作答，各报用时 1 秒、工作量 2，用完后真算。返回每次收到的参数。"""
    real, calls = cpsat._solve, []

    def install(*statuses):
        answers = iter(statuses)

        def fake(model, *call):
            calls.append(call)
            status = next(answers, None)
            if status is None:
                return real(model, *call)
            spent = SimpleNamespace(wall_time=1, deterministic_time=2)
            return status, SimpleNamespace(response_proto=spent)

        monkeypatch.setattr(cpsat, "_solve", fake)
        return calls

    return install


def test_agreed_infeasible_is_accepted(scripted):
    calls = scripted()
    status, _ = cpsat.solve(pigeons(2), 5, random_seed=7)
    assert status == cp.INFEASIBLE
    assert [parameters for *_, parameters in calls] == [{"random_seed": 7}, cpsat.RECHECK]


def test_both_solves_share_the_limits(scripted):
    calls = scripted(cp.INFEASIBLE, cp.INFEASIBLE)
    _, solver = cpsat.solve(pigeons(2), 5, workers=3, work_limit=10)
    (first_s, *first, _), (second_s, *second, _) = calls
    assert (first, second) == ([3, 10], [3, 8])
    assert 0 < second_s <= first_s == 5
    assert vars(solver.response_proto) == {"wall_time": 2, "deterministic_time": 4}


def test_recheck_finding_a_solution_replaces_the_wrong_answer(scripted, monkeypatch, tmp_path):
    monkeypatch.setattr(cpsat, "ARCHIVE", tmp_path / "留档")
    scripted(cp.INFEASIBLE)
    model = pigeons(3)
    with pytest.warns(UserWarning, match="把有解的模型报成无解.*1 个线程.*'random_seed': 7"):
        status, solver = cpsat.solve(model, 5, random_seed=7)
    assert status in (cp.OPTIMAL, cp.FEASIBLE)
    values = {solver.value(model.get_int_var_from_proto_index(i)) for i in range(3)}
    assert values == {1, 2, 3}
    (saved,) = cpsat.ARCHIVE.glob("*.pb")
    assert saved.stat().st_size > 0


def test_unfinished_recheck_is_undecided(scripted):
    calls = scripted(cp.INFEASIBLE, cp.UNKNOWN)
    assert cpsat.solve(pigeons(2), 5)[0] == cp.UNKNOWN
    assert len(calls) == 2


def test_no_work_left_for_the_recheck_is_undecided(scripted):
    calls = scripted(cp.INFEASIBLE)
    assert cpsat.solve(pigeons(2), 5, work_limit=2)[0] == cp.UNKNOWN
    assert len(calls) == 1


def test_no_time_left_for_the_recheck_is_undecided(scripted, monkeypatch):
    calls = scripted(cp.INFEASIBLE)
    clock = iter((0.0, 5.0))
    monkeypatch.setattr(cpsat, "monotonic", lambda: next(clock))
    assert cpsat.solve(pigeons(2), 5)[0] == cp.UNKNOWN
    assert len(calls) == 1


def test_other_answers_are_not_solved_twice(scripted):
    calls = scripted(cp.UNKNOWN)
    assert cpsat.solve(pigeons(3), 5)[0] == cp.UNKNOWN
    assert len(calls) == 1


def test_invalid_model_is_a_program_error():
    model = cp.CpModel()
    model.new_int_var(3, 1, "")
    with pytest.raises(RuntimeError, match="模型非法"):
        cpsat.solve(model, 1)


def test_no_module_bypasses_the_shared_entry():
    bypasses = ("CpSolver(", "cpsat._solve", ".cpsat import")
    users = {
        path.relative_to(PACKAGE).as_posix()
        for path in PACKAGE.rglob("*.py")
        if "tests" not in path.parts
        and any(text in path.read_text(encoding="utf-8") for text in bypasses)
    }
    assert users == {"cpsat.py"}
