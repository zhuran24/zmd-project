"""定时实验。每个任务写入独立 JSON，详细计时使用 monotonic。"""

import argparse
import json
import time
from pathlib import Path
from ortools.sat.python import cp_model as cp
from data import RUN, problem
from layout import Layout
from geometry import Features
from allocation import Allocation

now = time.monotonic
SUCCESS = (cp.OPTIMAL, cp.FEASIBLE)


def solve(model, seconds, watch=False):
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.random_seed = 317
    s.parameters.max_time_in_seconds = max(0.001, seconds)
    history = []

    class Observer(cp.CpSolverSolutionCallback):
        def on_solution_callback(self):
            history.append([self.wall_time, self.objective_value])

    started = now()
    status = s.solve(model, Observer() if watch else None)
    if status == cp.MODEL_INVALID:
        raise ValueError(model.validate())
    return (
        s,
        status,
        dict(
            status=s.status_name(status),
            elapsed=now() - started,
            cp=s.wall_time,
            branches=s.num_branches,
            conflicts=s.num_conflicts,
            history=history,
        ),
    )


def accept(allocation, s):
    from verify import verify

    plan = allocation.decode(s)
    audit = verify(allocation.p, plan, allocation.cap, allocation.K)
    return dict(plan=plan, verify=audit, cross=sum(r[-1] for r in plan["线路"]))


def joint(p, k, cap, method, mode, budget):
    start = now()
    layout = Layout(p, k, method)
    alloc = Allocation(layout, cap)
    if mode == "opt":
        alloc.m.minimize(alloc.cross)
    build = now() - start
    s, st, rec = solve(alloc.m, budget, True)
    rec.update(
        build=build,
        solve_end=now() - start,
        variables=len(alloc.m.proto.variables),
        constraints=len(alloc.m.proto.constraints),
        bound=s.best_objective_bound if mode == "opt" else None,
    )
    if st in SUCCESS:
        rec.update(accept(alloc, s))
    rec["total"] = now() - start
    return rec


def mismatch(layout, feature, fact, value):
    key, op = fact
    current = feature.get(key)
    if isinstance(value, tuple):
        return [v for a, b in zip(current, value) for v in different(layout, a, b)]
    if op == "eq":
        return different(layout, current, value)
    return [layout.ge(current, value + 1) if op == "le" else layout.ge(value - 1, current)]


def different(layout, a, b):
    return [layout.ge(a, b + 1), layout.ge(b - 1, a)]


def cut_core(layout, outer, inner, facts):
    literals = []
    for fact in facts:
        literals += mismatch(layout, outer, fact, inner.g.get(fact[0]))
    layout.model.add_bool_or(literals)


def core(inner, s, deadline, shrink, cuts):
    started = now()
    index = {v.index: k for k, v in inner.facts.items()}
    facts = [index[i] for i in s.sufficient_assumptions_for_infeasibility()]
    original = list(facts)
    trials = []
    extracted = now() - started
    probe_inner = inner
    if shrink and facts and inner.projection and now() < deadline:
        # Shape infeasibility lifts to the full inner model. Feasibility after
        # deleting a literal must also be witnessed in the FULL model.
        probe_inner = Allocation(inner.layout, inner.cap, cuts)
    probe_build = now() - started - extracted
    if shrink:
        for f in original:
            if now() >= deadline:
                break
            probe = [k for k in facts if k != f]
            probe_inner.m.clear_assumptions()
            probe_inner.m.add_assumptions([probe_inner.facts[k] for k in probe])
            _, st, rec = solve(probe_inner.m, min(0.2, deadline - now()))
            trials.append(dict(feature=f, status=rec["status"], elapsed=rec["elapsed"]))
            if st == cp.INFEASIBLE:
                facts = probe

    def serial(f):
        return [*f, inner.g.get(f[0])]

    return facts, dict(
        initial=[serial(f) for f in original],
        kept=[serial(f) for f in facts],
        trials=trials,
        extract=extracted,
        probe_build=probe_build,
        shrink=now() - started - extracted - probe_build,
        minimal=(
            not facts
            or (
                shrink
                and len(trials) == len(original)
                and all(t["status"] != "UNKNOWN" for t in trials)
            )
        ),
    )


def propose(layout, target, deadline):
    m = layout.model
    m.clear_hints()
    for var, t in zip(layout.cuts, target):
        m.add_hint(var, t)
    # Try the common sample first. If it violates learned cuts, project it back
    # by minimizing L1 displacement with the same deterministic time allowance.
    copy = m.clone()
    for v, t in zip(layout.cuts, target):
        copy.add(v == t)
    s, st, rec = solve(copy, min(0.4, deadline - now()))
    logs = [rec]
    if st not in SUCCESS and now() < deadline:
        copy = m.clone()
        dist = []
        for v, t in zip(layout.cuts, target):
            d = copy.new_int_var(0, 70, "")
            copy.add_abs_equality(d, v - t)
            dist.append(d)
        copy.minimize(sum(dist))
        s, st, rec = solve(copy, min(0.7, deadline - now()))
        logs.append(rec)
    return ([s.value(v) for v in layout.cuts] if st in SUCCESS else None), logs


def layered(p, k, cap, mode, budget, seed=317, initial="even", full_only=False):
    start = now()
    deadline = start + budget
    layout = Layout(p, k, "A1")
    outer = Features(layout, layout.model)
    result = dict(rounds=[], status="LIMIT")
    for r in range(60):
        if now() >= deadline:
            break
        target = layout.sample(seed + r, even=r == 0 and initial == "even")
        cuts, logs = propose(layout, target, deadline)
        row = dict(target=target, cuts=cuts, outer=logs, inner=[])
        result["rounds"].append(row)
        if cuts is None:
            if len(logs) > 1 and logs[-1]["status"] == "INFEASIBLE":
                result["status"] = "EXHAUSTED"
                break
            continue
        for projection in ([False] if full_only else [True, False]):
            if now() >= deadline:
                break
            t = now()
            inner = Allocation(layout, cap, cuts, projection)
            build = now() - t
            if now() >= deadline:
                row["inner"].append(
                    dict(
                        stage="shape" if projection else "full",
                        status="BUILD_LIMIT",
                        build=build,
                        elapsed=0,
                    )
                )
                break
            s, st, rec = solve(inner.m, min(1.1 if projection else 5.0, deadline - now()))
            rec.update(stage="shape" if projection else "full", build=build)
            row["inner"].append(rec)
            if st == cp.INFEASIBLE:
                facts, proof = core(inner, s, deadline, mode == "wide", cuts)
                row["core"] = proof
                if mode == "wide":
                    cut_core(layout, outer, inner, facts)
                else:
                    layout.model.add_forbidden_assignments(layout.cuts, [cuts])
                break
            if not projection and st in SUCCESS:
                result["solve_end"] = now() - start
                result.update(accept(inner, s), status="FEASIBLE")
                break
        row["end"] = now() - start
        if result["status"] == "FEASIBLE":
            break
    result["total"] = now() - start
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("directory")
    ap.add_argument("method", choices=["A1", "A2", "B"])
    ap.add_argument("width", type=int)
    ap.add_argument("k", type=int)
    ap.add_argument("cap", type=int)
    ap.add_argument("mode", choices=["first", "opt", "narrow", "wide"])
    ap.add_argument("budget", type=int)
    ap.add_argument("--full-only", action="store_true")
    ap.add_argument("--initial", choices=["even", "random"], default="even")
    ap.add_argument("--seed", type=int, default=317)
    a = ap.parse_args()
    if Path(a.directory).name != a.directory or a.directory in ("", ".", ".."):
        ap.error("需要批次名")
    valid_modes = ("narrow", "wide") if a.method == "B" else ("first", "opt")
    if (
        a.mode not in valid_modes
        or a.width not in (29, 32, 36, 70)
        or min(a.k, a.cap, a.budget) < 1
    ):
        ap.error("方法、模式或题面参数不匹配")
    p = problem(a.width)
    out = RUN / a.directory
    out.mkdir(parents=True, exist_ok=True)
    name = f"{a.method}-{a.width}-{a.k}-{a.cap}-{a.mode}-{a.budget}"
    if a.initial != "even" or a.seed != 317:
        name += f"-{a.initial}-{a.seed}"
    dst = out / (name + ".json")
    if dst.exists():
        raise FileExistsError(name)
    if a.method == "B":
        rec = layered(p, a.k, a.cap, a.mode, a.budget, a.seed, a.initial, a.full_only)
    else:
        rec = joint(p, a.k, a.cap, a.method, a.mode, a.budget)
    rec["args"] = vars(a)
    tmp = dst.with_suffix(".part")
    tmp.write_text(json.dumps(rec, ensure_ascii=False))
    tmp.replace(dst)
    print(name, rec["status"], round(rec["total"], 3), flush=True)


if __name__ == "__main__":
    main()
