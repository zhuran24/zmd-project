"""按真实见证重算预算。整厂观测、合同下界和分层条件外推分账。"""

import warnings
from collections import Counter, defaultdict
from statistics import median
from audit_run import FACTORY, RUN, check, demand_rows, key, normalized, read
from allocation_a import INS, SHAPE
from contracts import shape_counts, body_area

EXTRA = ("带", "桥", "分汇", "桩")


def structure(q):
    s = shape_counts(q)
    return "+".join(name for name, n in zip(("3×3", "5×5", "6×4"), s) if n)


def density(folder):
    summary = read(folder / "普查.json")
    flat = read(folder / "全厂.json")
    covered = Counter()
    whole = Counter()
    allocated = defaultdict(Counter)
    measured = defaultdict(Counter)
    floor = real = known_floor = dedicated_budget = dedicated_spare = 0
    for r, leaf in zip(summary["leaves"], flat["块"], strict=True):
        q = leaf["合同"]
        n = r["n"]
        whole.update(q["规格"])
        group = structure(q) if n else next(s for s in ("核心", "空地") if s in q)
        allocated[group].update(dict(n=n, body=body_area(q), leaves=1))
        incoming = sum(p["向"] == "进" for p in q["过界带"])
        sinks = sum(sum(INS[k].values()) * v for k, v in q["规格"].items()) + len(
            demand_rows(q.get("核心", {}).get("收货", []))
        )
        # 一格入带至多提供一个交接，余下每桥两轴；墙口的出带也占实体格。
        lb = (
            max(r["wall"], incoming + (max(0, sinks - incoming) + 1) // 2)
            + 4 * leaf["电桩"]
        )
        floor += lb
        if not n:
            dedicated_budget += r["avail"]
        if "witness" in r:
            covered.update(q["规格"])
            a = r["area"]
            extra = sum(a[k] for k in EXTRA)
            check(extra >= lb, "合同下界超过实物")
            real += extra
            known_floor += lb
            if not n:
                dedicated_spare += a["碎空"]
            measured[group].update(dict(leaves=1, n=n, extra=extra, **a))
    strata = []
    est = 0
    uncovered = 0
    for name, a in sorted(allocated.items()):
        z = measured[name]
        proj = None
        if z["leaves"]:
            proj = z["extra"] * a["body"] / z["机身"] if a["body"] else z["extra"]
            est += proj
        else:
            uncovered += a["n"]
        strata.append(
            dict(group=name, target=dict(a), measured=dict(z), projection=proj)
        )
    return dict(
        target_specs=whole,
        observed_specs=covered,
        strata=strata,
        full_floor=floor,
        conditional_floor=real + floor - known_floor,
        observed=real,
        supported_projection=est,
        unsupported_machines=uncovered,
        dedicated_budget=dedicated_budget,
        manufacturing_budget=1320 - dedicated_budget,
        dedicated_spare=dedicated_spare,
        target_budget=1320,
        observed_machines=sum(covered.values()),
    )


def alternative_sample():
    groups = defaultdict(Counter)
    seen = set()
    for p in sorted((RUN / "正式").glob("**/普查.json")):
        if not p.with_name("复验.json").is_file():
            continue
        flat = read(p.with_name("全厂.json"))
        for r, leaf in zip(read(p)["leaves"], flat["块"], strict=True):
            if not r["n"] or "witness" not in r:
                continue
            i = r["i"]
            q = leaf["合同"]
            sig = key([normalized(q, True), flat["segments"][i]])
            if sig in seen:
                continue
            seen.add(sig)
            a = r["area"]
            groups[structure(q)].update(dict(leaf=1, n=r["n"], **a))
    return groups


def composition(folder):
    """合并同框同库存的变体，再检验样本能否按整厂三形与叶数重加权。"""
    import numpy as np
    from scipy.optimize import linprog, nnls

    samples = defaultdict(dict)

    def include(r):
        if not r["n"] or "witness" not in r:
            return
        d = RUN / r["source"]
        q = read(d / "题目.json")
        a = r["area"]
        group = (tuple(q["框"]), tuple(sorted(q["规格"].items())))
        # 除基本一桩，运输和额外桩均计入与机身结构有关的响应量。
        samples[group][r["source"]] = (shape_counts(q), sum(a[k] for k in EXTRA) - 4)

    for p in (RUN / "正式").glob("**/普查.json"):
        if "中断" in str(p.relative_to(RUN)) or not p.with_name("复验.json").exists():
            continue
        for r in read(p)["leaves"]:
            include(r)
    for p in (RUN / "正式").glob("cap*/延时/延时.json"):
        for r in read(p)["trials"]:
            include(r)
    for p in (RUN / "正式").glob("cap*/反馈.json"):
        for z in read(p)["rounds"]:
            for t in z.get("trials", []):
                if "trial" in t:
                    include(t["trial"])
    xs = []
    ys = []
    for obs in samples.values():
        xs.append(next(iter(obs.values()))[0])
        ys.append(median(z[1] for z in obs.values()))
    flat = read(folder / "全厂.json")
    sur = read(folder / "普查.json")
    count = sum(bool(q["合同"]["规格"]) for q in flat["块"])
    dedicated = sum(
        sum(r["area"][k] for k in EXTRA)
        for r in sur["leaves"]
        if not r["n"] and "witness" in r
    )
    total = shape_counts(FACTORY)
    fixed = 4 * count + dedicated
    res = dict(
        groups=len(xs),
        target=total,
        baseline=fixed,
        machine_observations=sum(map(sum, xs)),
        specs=sorted({k for _, specs in samples for k, _ in specs}),
    )
    if not xs:
        return res
    X = np.array(xs, dtype=float)
    y = np.array(ys)
    res["observed"] = X.sum(axis=0).astype(int).tolist()
    res["rank"] = int(np.linalg.matrix_rank(X))
    if res["rank"] == 3:
        beta, err = nnls(X, y)
        res.update(
            beta=beta.tolist(),
            estimate=float(np.dot(total, beta) + fixed),
            residual=float(err / (len(y) ** 0.5)),
        )
        loo = []
        for i in range(len(y)):
            keep = np.arange(len(y)) != i
            if np.linalg.matrix_rank(X[keep]) == 3:
                fitted, _ = nnls(X[keep], y[keep])
                loo.append(float(np.dot(total, fitted) + fixed))
        if loo:
            res["sensitivity"] = [min(loo), max(loo)]
        res["estimable_loo"] = len(loo)
    system = np.vstack([np.ones(len(X)), X.T])
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Unrecognized options detected")
        results = [
            linprog(
                sign * y,
                A_eq=system,
                b_eq=[count, *total],
                bounds=(0, None),
                method="highs",
                options={"threads": 1},
            )
            for sign in (1, -1)
        ]
    if all(r.success for r in results):
        res["calibrated"] = [
            float(fixed + results[0].fun),
            float(fixed - results[1].fun),
        ]
    else:
        res["calibration_status"] = [r.message for r in results]
    return res
