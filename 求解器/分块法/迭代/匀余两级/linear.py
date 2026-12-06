"""把纯线性细网送入单线程 HiGHS，返回值逐行回验原整数模型。"""

import warnings
from time import monotonic
import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix
from ortools.sat.python import cp_model_helper as cm


class Values:
    def __init__(self, x):
        self.x = np.rint(x).astype(int)

    def value(self, v):
        if isinstance(v, int):
            return v
        if hasattr(v, "index"):
            return int(self.x[v.index])
        e = cm.FlatIntExpr(v)
        return int(e.offset) + sum(
            c * int(self.x[z.index]) for c, z in zip(e.coeffs, e.vars)
        )


def integer(m, sec):
    t = monotonic()
    p = m.proto
    n = len(p.variables)
    r = []
    c = []
    v = []
    lo = []
    hi = []
    for j, ct in enumerate(p.constraints):
        if not ct.has_linear():
            if ct.has_bool_or() and not ct.bool_or.literals:
                return None, dict(status="INFEASIBLE", seconds=0)
            if ct.has_bool_and() and not ct.bool_and.literals:
                continue
            if ct.has_bool_or() and all(
                p.variables[k].domain[0] == 1 for k in ct.bool_or.literals
            ):
                continue
            raise ValueError("非线性细网约束")
        a = ct.linear
        if len(a.domain) != 2 or ct.enforcement_literal:
            raise ValueError("非连续线性域")
        j = len(lo)
        lo.append(max(-1e12, a.domain[0]))
        hi.append(min(1e12, a.domain[1]))
        r.extend([j] * len(a.vars))
        c.extend(a.vars)
        v.extend(a.coeffs)
    mat = coo_matrix((v, (r, c)), shape=(len(lo), n)).tocsc()
    bounds = Bounds(
        [z.domain[0] for z in p.variables],
        [z.domain[len(z.domain) - 1] for z in p.variables],
    )
    obj = np.zeros(n)
    obj[list(p.objective.vars)] = list(p.objective.coeffs)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Unrecognized options detected")
        z = milp(
            obj,
            integrality=np.ones(n),
            bounds=bounds,
            constraints=LinearConstraint(mat, lo, hi),
            options=dict(time_limit=sec, threads=1, mip_rel_gap=0.06),
        )
    rec = dict(
        status="INFEASIBLE" if z.status == 2 else "UNKNOWN",
        solver="HiGHS",
        workers=1,
        budget=sec,
        seconds=monotonic() - t,
    )
    if z.x is None:
        return None, rec
    s = Values(z.x)
    lhs = mat @ s.x
    if any(lhs < lo) or any(lhs > hi) or any(s.x < bounds.lb) or any(s.x > bounds.ub):
        raise ValueError("整数解回代失败")
    rec.update(status="FEASIBLE", objective=float(z.fun))
    return s, rec
