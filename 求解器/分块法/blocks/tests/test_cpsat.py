"""无解结论要两条求解路线一致才采信。这里替换求解结果，逐一检查每种分歧怎样收场。"""

from pathlib import Path
import tempfile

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
    """前几次求解按给定状态作答，用完后真算。返回每次用的参数。"""
    real, calls = cpsat._solve, []

    def install(*statuses):
        answers = iter(statuses)

        def fake(model, budget_s, **parameters):
            calls.append((budget_s, parameters))
            status = next(answers, None)
            return real(model, budget_s, **parameters) if status is None else (status, None)

        monkeypatch.setattr(cpsat, "_solve", fake)
        return calls

    return install


def test_agreed_infeasible_is_accepted(scripted):
    calls = scripted()
    status, _ = cpsat.solve(pigeons(2), 5, random_seed=7)
    assert status == cp.INFEASIBLE
    assert calls[0][1] == {"num_workers": 1, "random_seed": 7}
    assert calls[1][1] == cpsat.RECHECK
    assert 0 < calls[1][0] <= calls[0][0]


def test_recheck_finding_a_solution_replaces_the_wrong_answer(scripted, monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    scripted(cp.INFEASIBLE)
    model = pigeons(3)
    with pytest.warns(UserWarning, match="把有解的模型报成无解"):
        status, solver = cpsat.solve(model, 5)
    assert status in (cp.OPTIMAL, cp.FEASIBLE)
    values = {solver.value(model.get_int_var_from_proto_index(i)) for i in range(3)}
    assert values == {1, 2, 3}
    (saved,) = tmp_path.glob("cpsat-误报无解-*.pb")
    assert saved.stat().st_size > 0


def test_unfinished_recheck_is_undecided(scripted):
    calls = scripted(cp.INFEASIBLE, cp.UNKNOWN)
    assert cpsat.solve(pigeons(2), 5)[0] == cp.UNKNOWN
    assert len(calls) == 2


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
    users = {
        path.relative_to(PACKAGE).as_posix()
        for path in PACKAGE.rglob("*.py")
        if "tests" not in path.parts and "CpSolver()" in path.read_text(encoding="utf-8")
    }
    assert users == {"cpsat.py"}
