"""隔离同名的 geometry；下层仅加载求解/验图函数，不读前轮的成员或见证。"""

import sys
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ITER = HERE.parent
ROOT = Path.home() / "zmd-work/runs/分块迭代-正序闭环"
sys.path.insert(0, str(ITER / "反馈树表"))
import shared
import leaf_table
import join
import press
import audit2d
import plans
import leaf
from contracts import cases, normalized, body_area, shape_counts, SIZES3, SIDES, SPECS
from contracts import key, output, read, rect_cells, edge, step, validate_contract
from problem import geometry as fixed_geometry
from model import cp, Block, roles
from join2d import transport_cycles
from leaf import record
from time import monotonic

sys.path.insert(0, str(ITER / "上层定法"))
with patch.dict(sys.modules):
    sys.modules.pop("geometry", None)
    from layout import Layout, partition
    from allocation import Allocation
    from verify import packing
sys.path.insert(0, str(HERE))
shared.limit_fixture()

CASES = {
    18: ("甲3-17x17", 20, 19, 3, 600),
    24: ("甲4-23x24", 21, 24, 4, 600),
    44: ("乙26x36", 38, 36, 10, 1200),
}


def parent(n, w, h):
    p = dict(dict(cases())[CASES[n][0]])
    x, y = (0, 0) if p.get("墙口") else ((70 - w) // 2, (70 - h) // 2)
    return dict(p, 框=[x, y, w, h])


def batch(name):
    if not name or Path(name).name != name or name in (".", ".."):
        raise ValueError("批次须为单层目录名")
    return ROOT / name


def solve(m, seconds, seed=317):
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.random_seed = seed
    s.parameters.max_time_in_seconds = max(0.001, seconds)
    st = s.solve(m)
    if st == cp.MODEL_INVALID:
        raise ValueError(m.validate())
    return s, s.status_name(st)
