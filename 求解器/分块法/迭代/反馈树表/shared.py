"""本次现场和沿用的题库、配路、拼验接口。"""
import json
import sys
from pathlib import Path
from subprocess import TimeoutExpired

HERE = Path(__file__).resolve().parent
ITER = HERE.parent
RUN = Path.home() / "zmd-work/runs/分块迭代-反馈树表"
sys.path.insert(0, str(ITER / "树表"))
import grouping  # 初始化迭代、精确块、下层模块的搜索路径

# 旧 fit 和 tree_audit 在导入时使用同名的旧 audit_plan。
# 先让它们绑定原实现，再释放模块名供本轮的 audit.py 使用。
local_audit = sys.modules.pop("audit", None)
sys.path.insert(0, str(ITER))
import fit
import tree_audit
sys.modules.pop("audit", None)
if local_audit is not None:
    sys.modules["audit"] = local_audit
sys.path.insert(0, str(ITER / "二维树表"))
from routing import group_for, materialize
from join2d import matches
from fixture_budget import install
from contracts import key, output, read
from leaf import record, model_key
from plans import segments

sys.path.insert(0, str(HERE))


EXECUTED_FILES = ("driver.py", "leaf_table.py", "native_leaf.py", "shapes.py",
                  "press.py", "join.py", "shared.py", "运行")


def diagnostic(error):
    if isinstance(error, TimeoutExpired):
        program = Path(error.cmd[0]).name
        return f"{program} 超时（{error.timeout:.3f} 秒）"
    return str(error).replace(str(Path.home()), "$HOME")


def join_candidate(p, directory, fetch, free, deadline):
    from join import join_candidate as solve
    return solve(p, directory, fetch, free, deadline)


def batch_path(name):
    path = (RUN / name).resolve()
    if path.parent != RUN.resolve():
        raise ValueError("批目录须在本次运行根下一级")
    return path


def lines(path):
    if not path.exists():
        return []
    return [json.loads(s) for s in path.read_text().splitlines()]


def limit_fixture():
    install(2)
