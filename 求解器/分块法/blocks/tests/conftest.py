"""在收集测试前隔离求解器的输出，子进程沿用同一组临时目录。"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


def pytest_configure(config):
    tmp = TemporaryDirectory(prefix="blocks-pytest-")
    config.add_cleanup(tmp.cleanup)
    paths = pytest.MonkeyPatch()
    config.add_cleanup(paths.undo)
    # 原生模块导入时会读 LOWER_BUILD_DIR，普通 fixture 要到收集完才执行。
    for name in ("BLOCKS_BUILD_DIR", "BLOCKS_TMPDIR", "LOWER_BUILD_DIR", "LOWER_RUN_DIR",
                 "CARGO_TARGET_DIR"):
        paths.setenv(name, str(Path(tmp.name) / name))
    paths.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[2]), prepend=os.pathsep)
