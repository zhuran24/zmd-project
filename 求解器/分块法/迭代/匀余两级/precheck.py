from repair import (
    ProcessPoolExecutor,
    RUN,
    apply_regions,
    capacity,
    physical,
    read,
    retry,
    screen,
    shape_counts,
    sys,
    write,
)
from validation import flatten
from core_leaf import straight


def inspect(bundle, dest):
    flat, audit = flatten(bundle)
    with ProcessPoolExecutor(max_workers=8) as pool:
        reports = list(pool.map(screen, [r["合同"] for r in flat["块"]]))
    for r, z in zip(flat["块"], reports):
        q = r["合同"]
        if any(n > lim for n, lim in zip(shape_counts(q), capacity(*q["框"][2:]))):
            z["corridor"] = "准入不合"
    off = 0
    args = []
    seed = 1091
    for i, n in enumerate(bundle["budgets"]):
        bad = [
            off + j
            for j in range(n)
            if reports[off + j]["status"] == "INFEASIBLE"
            or "corridor" in reports[off + j]
        ]
        if bad:
            args.append(
                (
                    i,
                    bundle,
                    [
                        physical(flat["块"][j]["合同"])
                        for j in bad
                        if reports[j]["status"] == "INFEASIBLE"
                    ],
                    seed + i,
                    3,
                )
            )
        off += n
    rec = dict(screen=reports, regions={}, failed=[])
    changes = {}
    if args:
        with ProcessPoolExecutor(max_workers=min(8, len(args))) as pool:
            for (i, *_), (ans, hist, cuts) in zip(args, pool.map(retry, args)):
                rec["regions"][str(i)] = dict(history=hist, cuts=cuts)
                if ans:
                    changes[i] = ans
                else:
                    rec["failed"].append(i)
    b = apply_regions(bundle, changes)
    flat, audit = flatten(b)
    for i, (r, seg) in enumerate(zip(flat["块"], flat["segments"])):
        if "核心" in r["合同"]:
            rec["core"] = straight(r["合同"], seg, dest / "核心门验")
    write(dest / "层级.json", b)
    write(dest / "全厂.json", flat)
    write(dest / "核验.json", audit)
    write(dest / "快筛.json", rec)
    return b, rec


if __name__ == "__main__":
    import sys

    d = RUN / "矩阵" / sys.argv[1]
    inspect(read(d / "层级.json"), d / "快筛")
