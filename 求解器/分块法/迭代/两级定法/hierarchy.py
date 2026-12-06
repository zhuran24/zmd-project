"""单个矩阵点的第一次分解、回割、合法合同摊平。"""

import argparse
from concurrent.futures import ProcessPoolExecutor
from time import monotonic, time_ns
from base import RUN, Allocation, Layout, problem, solve, write, read
from contracts import shape_counts
from regions import Joint, tickets, optimize


def region(args):
    row, ports, k, cap, mode, sec, seed, reserve, physical = args
    start = monotonic()
    a = Joint(
        row["合同"],
        k,
        cap,
        mode,
        ports=ports,
        half=row["半圈拆分"],
        reserve=max(0, reserve - 10),
        cuts=physical,
    )
    build = monotonic() - start
    result, rec = optimize(a, sec, 1, seed)
    rec.update(build=build, total=monotonic() - start)
    return result, rec


def projection(q, k, cap, method):
    """放松墙、设施、路带、专用叶，保留本拓扑、三种身形和桩面积。"""
    p = dict(版本=1, 框=[0, 0, *q["框"][2:]], 规格=q["规格"], 过界带=[])
    t = monotonic()
    alloc = Allocation(Layout(p, k, method), cap, projection=True)
    build = monotonic() - t
    _, r = solve(alloc.m, 1.0, 1)
    return dict(r, build=build)


def run(
    m,
    cap,
    mode,
    workers,
    rounds,
    folder,
    root_sec=20,
    leaf_sec=15,
    reserve=12,
    physical=None,
    wide=False,
    initial_cuts=(),
):
    from checks import flatten

    start = monotonic()
    p = problem(70)
    k = [40 // m + int(i < 40 % m) for i in range(m)]
    cuts, ledger = list(initial_cuts), []
    for turn in range(rounds):
        seed = 317 + turn
        t = monotonic()
        a = Joint(p, m, cap, mode, budgets=k, cuts=cuts, reserve=reserve)
        build = monotonic() - t
        result, rec = optimize(a, root_sec, workers, seed)
        rec["build"] = build
        r = dict(turn=turn + 1, macro=rec, cuts=list(cuts))
        ledger.append(r)
        dest = folder / f"轮{turn+1}"
        if result:
            macro, _ = result
            ports = tickets(macro, seed)
            write(dest / "大区.json", macro)
            write(dest / "外边段.json", ports)
            r["macro_cross"] = sum(x[-1] for x in macro["线路"])
            args = [
                (
                    q,
                    s,
                    n,
                    cap,
                    mode,
                    leaf_sec,
                    seed,
                    reserve,
                    (physical or {}).get(i, []),
                )
                for i, (q, s, n) in enumerate(zip(macro["块"], ports, k, strict=True))
            ]
            with ProcessPoolExecutor(max_workers=m) as pool:
                replies = list(pool.map(region, args))
            r["regions"] = [rec for _, rec in replies]
            for i, (answer, subrec) in enumerate(replies):
                if answer is not None:
                    write(dest / f"大区{i:02d}-小块.json", answer)
            failures = [i for i, (plan, _) in enumerate(replies) if plan is None]
            r["failed"] = failures
            if not failures:
                bundle = dict(
                    macro=macro,
                    tickets=ports,
                    children=[plan for plan, _ in replies],
                    budgets=k,
                    cap=cap,
                )
                flat, audit = flatten(bundle)
                r["cross"] = sum(x[-1] for x in flat["线路"])
                write(dest / "层级.json", bundle)
                write(dest / "全厂.json", flat)
                write(dest / "核验.json", audit)
            for i in failures:
                q = macro["块"][i]["合同"]
                w, h = q["框"][2:]
                if wide:
                    probe = projection(q, k[i], cap, mode)
                    r.setdefault("projection", {})[str(i)] = probe
                    if probe["status"] == "INFEASIBLE":
                        cuts.extend(
                            dict(
                                i=j,
                                shapes=shape_counts(q),
                                size=[w, h],
                                oriented=True,
                                reason="大区形态投影证否",
                            )
                            for j, n in enumerate(k)
                            if n == k[i]
                        )
                        continue
                cuts.append(
                    dict(
                        i=i,
                        n=sum(q["规格"].values()),
                        area=w * h,
                        reason=replies[i][1]["joint"]["status"],
                    )
                )
        r["end"] = monotonic() - start
        write(
            folder / "结果.json",
            dict(
                m=m,
                cap=cap,
                method=mode,
                workers=workers,
                reserve=reserve,
                budgets=k,
                rounds=ledger,
                wide=wide,
            ),
        )
        print(
            folder.name,
            turn + 1,
            rec["joint"]["status"],
            r.get("failed"),
            r.get("cross"),
            flush=True,
        )
        if "cross" in r:
            return


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("m", type=int, choices=(6, 7, 8))
    ap.add_argument("cap", type=int, choices=(6, 8))
    ap.add_argument("mode", choices=("A1", "A2"))
    ap.add_argument("workers", type=int, choices=(1, 8))
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--root-sec", type=int, default=20)
    ap.add_argument("--leaf-sec", type=int, default=15)
    ap.add_argument("--reserve", type=int, default=12)
    ap.add_argument("--wide", action="store_true")
    ap.add_argument("--skip-finished", action="store_true")
    ap.add_argument("--batch", default="两级")
    args = ap.parse_args()
    if args.batch in ("", ".", "..") or "/" in args.batch:
        ap.error("批名")
    folder = (
        RUN
        / args.batch
        / f"{args.mode}-{args.m}-{args.cap}-{args.workers}-{args.reserve}"
    )
    if args.skip_finished and folder.exists():
        path = folder / "结果.json"
        rows = read(path)["rounds"] if path.is_file() else []
        if rows and ("cross" in rows[-1] or len(rows) >= args.rounds):
            raise SystemExit(0)
        archive = RUN / "中断留档" / args.batch / f"{folder.name}-{time_ns()}"
        archive.parent.mkdir(parents=True, exist_ok=True)
        folder.rename(archive)
    run(
        args.m,
        args.cap,
        args.mode,
        args.workers,
        args.rounds,
        folder,
        args.root_sec,
        args.leaf_sec,
        args.reserve,
        wide=args.wide,
    )
