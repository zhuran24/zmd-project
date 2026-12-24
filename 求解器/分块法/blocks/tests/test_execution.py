"""交付时只有真正调用且得到通过报告的用例才能计入验收。"""

from types import SimpleNamespace

import pytest

from blocks.tests.check_collection import Execution, TESTS


def record(ledger, name, *outcomes):
    item = SimpleNamespace(nodeid=f"blocks/tests/sample.py::{name}", path=TESTS / "sample.py")
    ledger.pytest_runtest_call(item)
    for result in outcomes:
        report = SimpleNamespace(nodeid=item.nodeid, when="call", outcome=result)
        ledger.pytest_runtest_logreport(report)


def test_reports_without_calls_cannot_complete_acceptance():
    ledger = Execution()
    expected = {"sample.py::one"}
    ledger.pytest_runtest_logreport(SimpleNamespace(
        nodeid="blocks/tests/sample.py::one", when="call", outcome="passed",
    ))
    assert not ledger.matches(expected)


@pytest.mark.parametrize("outcomes", [(), ("skipped",), ("failed",), ("passed", "failed")])
def test_a_call_without_a_clean_result_cannot_pass(outcomes):
    ledger = Execution()
    record(ledger, "one", *outcomes)
    assert not ledger.matches({"sample.py::one"})


def test_duplicate_call_cannot_hide_a_missing_case():
    ledger = Execution()
    record(ledger, "one", "passed")
    record(ledger, "one", "passed")
    assert not ledger.matches({"sample.py::one", "sample.py::two"})
    assert not ledger.matches({"sample.py::one"})


def test_multiple_subtest_reports_still_represent_one_successful_call():
    ledger = Execution()
    record(ledger, "one", "passed", "passed", "passed")
    assert ledger.matches({"sample.py::one"})
    assert not ledger.matches({"sample.py::other"})


@pytest.mark.smoke
def test_release_rejects_config_that_collects_but_never_runs(tmp_path):
    """用两条独立的微型用例试真实验收命令，避免递归运行整套测试。"""
    import os
    import shutil
    import subprocess

    family = tmp_path / "求解器" / "分块法"
    package = family / "blocks"
    tests = package / "tests"
    tests.mkdir(parents=True)
    shutil.copy2(TESTS / "check_collection.py", tests)
    command = package / "验收"
    shutil.copy2(TESTS.parent / "验收", command)
    (tests / "test_sample.py").write_text(
        "import pytest\n"
        "def test_basic(): pass\n"
        "@pytest.mark.smoke\n"
        "def test_process(): pass\n"
    )
    common = '[pytest]\nmarkers = smoke: example\naddopts = -m "not smoke"'
    (family / "pytest.ini").write_text(common + "\n")
    (tmp_path / "pytest.ini").write_text(common + " --collect-only\n")
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(
        [command], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=45,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "应跑 1，实跑 0" in result.stdout
    assert "test_sample.py::test_basic" in result.stderr
