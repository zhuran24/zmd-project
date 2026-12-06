"""题面、受控时钟与只写运行根的原子账。"""

import json
import sys
from pathlib import Path
from time import monotonic

HERE = Path(__file__).resolve().parent
RUN = Path.home() / "zmd-work/runs/分块迭代-两级定法"
sys.path.insert(0, str(HERE.parent / "上层定法"))
from data import (
    problem,
    walls,
    recipes,
    SPECS,
    SIDES,
    SHAPE,
    SIZES3,
    demand_rows,
    validate_contract,
)
from layout import Layout
from allocation import Allocation
from verify import verify, packing
from contracts import rect_cells, edge, step, body_area
from problem import geometry
from ortools.sat.python import cp_model as cp

OK = ("FEASIBLE", "OPTIMAL")


def write(path, data):
    if not path.resolve().is_relative_to(RUN.resolve()):
        raise ValueError("运行账越界")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=1).replace(
            str(Path.home()) + "/", "$HOME/"
        )
    )
    tmp.replace(path)


def read(path):
    return json.loads(path.read_text())


def solve(m, secs, workers, seed=317, log=None):
    s = cp.CpSolver()
    s.parameters.random_seed = seed
    s.parameters.max_time_in_seconds = secs
    s.parameters.num_workers = workers
    history = []

    class Watch(cp.CpSolverSolutionCallback):
        def on_solution_callback(self):
            history.append([self.wall_time, self.objective_value])

    if log:
        s.parameters.log_search_progress = True
        s.parameters.log_to_stdout = False
        s.log_callback = lambda line: log.write(line.rstrip() + "\n")
    t = monotonic()
    code = s.solve(m, Watch())
    if code == cp.MODEL_INVALID:
        raise ValueError(m.validate())
    return s, dict(
        status=s.status_name(code),
        solve=monotonic() - t,
        workers=workers,
        budget=secs,
        seed=seed,
        history=history,
        bound=s.best_objective_bound,
        branches=s.num_branches,
        conflicts=s.num_conflicts,
        variables=len(m.proto.variables),
        constraints=len(m.proto.constraints),
    )
