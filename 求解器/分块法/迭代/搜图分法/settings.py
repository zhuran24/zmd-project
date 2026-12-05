"""实验的路径、基准题与单线程下层环境。"""

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ITER = HERE.parent
sys.path[:0] = [str(ITER / "挤"), str(ITER), str(ITER / "读账找量")]
from contracts import cases, external_work, output, read

ROOT = external_work(
    Path(os.environ.get("GRAPH_RUN", Path.home() / "zmd-work/runs/分块迭代-搜图分法"))
)
ROOT.mkdir(parents=True, exist_ok=True)
BASE = dict(cases())
CASES = {18: "甲3-17x17", 24: "甲4-23x24", 44: "乙26x36"}


def problem(n, w, h):
    x, y = (0, 0) if n == 44 else ((70 - w) // 2, (70 - h) // 2)
    return dict(BASE[CASES[n]], 框=[x, y, w, h])


# Leaf CP and parent acceptance are run on each worker process's main thread.
from fixture_limit import install

install()
