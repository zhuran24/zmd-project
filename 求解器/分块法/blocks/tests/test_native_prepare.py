"""真实占住临时构建目录的锁，分开验证等待、失败上报和产物丢失。"""

from contextlib import nullcontext
import fcntl
from io import StringIO
import json
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from blocks import engine, native
from blocks.cases import problem
from blocks.policy import Search


@pytest.fixture
def locked_build(tmp_path, monkeypatch):
    binary = tmp_path / "bin" / "router"
    binary.parent.mkdir()
    monkeypatch.setattr(native, "_binary", lambda: binary)
    monkeypatch.setattr(native.subprocess, "Popen", Mock(side_effect=AssertionError("不应启动编译")))
    with (tmp_path / "prepare.lock").open("a") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        real_lock = fcntl.flock

        def try_lock(file, flags):
            # 即使恢复了无限阻塞的旧调用，也让测试立即失败，避免挂住整个测试进程。
            assert flags & fcntl.LOCK_NB
            return real_lock(file, flags)

        monkeypatch.setattr(native.fcntl, "flock", try_lock)
        yield binary, holder


def test_busy_lock_expires_as_environment_error_not_a_solver_result(locked_build, monkeypatch):
    clock = Mock(return_value=100.0)
    waits = []

    def wait(seconds):
        assert 0 < seconds <= 0.125
        waits.append(seconds)
        assert len(waits) < 20, "超过等待上限仍未退出"
        clock.return_value += seconds

    monkeypatch.setattr(native, "LOCK_TIMEOUT", 0.125, raising=False)
    monkeypatch.setattr(native, "monotonic", clock)
    monkeypatch.setattr(native, "sleep", wait, raising=False)
    stream = StringIO()
    with pytest.raises(RuntimeError, match=r"prepare\.lock"):
        engine.solve(problem(18), Search(direct_first=24, counts=()), events=stream)
    assert sum(waits) == pytest.approx(0.125)
    events = list(map(json.loads, stream.getvalue().splitlines()))
    assert events[-1]["event"] == "error"
    assert events[-1]["action"] == "direct"
    assert events[-1]["status"] == "CRASH_ERROR"


def test_waiter_reuses_the_binary_published_by_the_lock_holder(locked_build, monkeypatch):
    binary, holder = locked_build

    def publish(seconds):
        assert seconds > 0
        binary.touch(mode=0o700)
        holder.close()

    wait = Mock(side_effect=publish)
    monkeypatch.setattr(native, "sleep", wait, raising=False)
    assert native.prepare() == binary
    wait.assert_called_once()
    native.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("missing,error", [(True, FileNotFoundError), (False, PermissionError)])
def test_construct_reports_missing_or_inaccessible_prepared_binary(tmp_path, monkeypatch, missing, error):
    binary = tmp_path / "router"
    binary.touch(mode=0o700)
    monkeypatch.setattr(native, "_binary", lambda: binary)
    assert native.prepare() == binary
    if missing:
        binary.unlink()
    else:
        binary.chmod(0o600)
    monkeypatch.setattr(native, "_launch", Mock(side_effect=AssertionError("不可用产物不许启动")))
    with pytest.raises(error) as failure:
        native.construct(problem(18), budget_s=1, workers=1, seed=317)
    assert str(binary) in str(failure.value)
    assert "已准备" in str(failure.value)
    assert "搜索前需调用" not in str(failure.value)


def test_compiler_failure_never_publishes_a_partial_binary(tmp_path, monkeypatch):
    binary = tmp_path / "bin" / "router"
    monkeypatch.setattr(native, "_binary", lambda: binary)

    def fail_after_write(command, **kwargs):
        target = Path(command[command.index("-o") + 1])
        target.write_bytes(b"partial")
        assert not binary.exists()
        compiler = Mock()
        compiler.wait.return_value = 1
        return nullcontext(compiler)

    monkeypatch.setattr(native.subprocess, "Popen", fail_after_write)
    with pytest.raises(subprocess.CalledProcessError):
        native.prepare()
    assert not binary.exists()
    assert not list(binary.parent.iterdir())
