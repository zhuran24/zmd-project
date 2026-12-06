"""复用已核验的题库、精确块和模拟器封口链，所有账写入本实验。"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "两级定法"))
import base

RUN = Path.home() / "zmd-work/runs/分块迭代-匀余两级"
base.RUN = RUN
from base import (
    OK,
    SIDES,
    problem,
    solve,
    write,
    read,
    edge,
    step,
    rect_cells,
    demand_rows,
)
from census import Block, decode, certify_one, ports, one
from checks import check, segment_rows
