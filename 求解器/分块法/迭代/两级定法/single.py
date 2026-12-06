from base import RUN, Layout, Allocation, OK, problem, solve, verify, write, monotonic
import argparse


def run(k, cap, method, mode, budget, workers=8):
    folder = (
        RUN
        / ("单级" if workers == 8 else "单级一核")
        / f"{method}-{k}-{cap}-{mode}-{budget}"
    )
    folder.mkdir(parents=True, exist_ok=True)
    p = problem(70)
    t = monotonic()
    a = Allocation(Layout(p, k, method), cap)
    if mode == "opt":
        a.m.minimize(a.cross)
    build = monotonic() - t
    with (folder / "进度.log").open("w") as log:
        s, row = solve(a.m, budget, workers, log=log)
    row.update(k=k, cap=cap, method=method, mode=mode, build=build)
    if row["status"] in OK:
        plan = a.decode(s)
        row.update(
            verify=verify(p, plan, cap, k), cross=sum(x[-1] for x in plan["线路"])
        )
        write(folder / "合同.json", plan)
    write(folder / "结果.json", row)
    print(folder.name, row["status"], flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("k", type=int, choices=(38, 40))
    ap.add_argument("cap", type=int, choices=(6, 8))
    ap.add_argument("method", choices=("A1", "A2"))
    ap.add_argument("mode", choices=("first", "opt"))
    ap.add_argument("budget", type=int, choices=(60, 180))
    ap.add_argument("--workers", type=int, choices=(1, 8), default=8)
    a = ap.parse_args()
    run(**vars(a))
