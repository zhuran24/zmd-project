"""两道独立精确题并行，搜索对照串行。已完成的结果可用于续跑。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from itertools import combinations, product
import subprocess
import argparse
import sys

sys.dont_write_bytecode = True
from config import HERE, RUN, problem_cases, read, validate, output
from common import edge
from search import search


def exact(job):
    name, order = job
    base = RUN / name
    work = base / "order" if order else base
    work.mkdir(exist_ok=True)
    if (work / "exact.json").exists():
        return
    with (work / "exact.log").open("w") as log:
        cmd = [HERE / "求解", base / "problem.json", work]
        if order:
            cmd.append("--order")
        subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=True)


def shift(p):
    rows = p["过界带"]
    w, h = p["框"][2:]
    for (i, j), (di, dj) in product(
        combinations(range(len(rows)), 2), product((3, -3), repeat=2)
    ):
        q = deepcopy(p)
        v = q["过界带"]
        for idx, delta in ((i, di), (j, dj)):
            v[idx]["格"] += delta
        if any(not 0 <= r["格"] < (h if r["边"] in "左右" else w) for r in v):
            continue
        # Swapping two otherwise identical lanes would reproduce the same puzzle.
        if v[i] == rows[j] and v[j] == rows[i]:
            continue
        if len({edge(p["框"], r["边"], r["格"]) for r in v}) == len(v):
            return q
    raise ValueError("没有两个可平移三格的端口")


def main(phase):
    cases = list(problem_cases())
    for name, p in cases:
        output(RUN / name / "problem.json", p)
    if phase in ("all", "base"):
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(exact, [(n, False) for n, _ in cases]))
    if phase == "base":
        return
    if phase in ("all", "search"):
        for n, _ in cases:
            search(RUN / n, True)
    follow = []
    for family in dict.fromkeys(n.split("-")[0] for n, _ in cases):
        members = [(n, p) for n, p in cases if n.split("-")[0] == family]
        # Prefer the exact solver's own witness. If all of its satisfiable
        # contracts timed out, a certified baseline still supplies real pins.
        selected = None
        for filename, state in (("exact.json", "摆出"), ("search.json", "摆通")):
            for n, p in reversed(members):
                path = RUN / n / filename
                if path.exists() and (r := read(path))["状态"] == state:
                    selected = n, p, r, filename
                    break
            if selected:
                break
        if selected:
            n, p, r, filename = selected
            fixed = deepcopy(p)
            for row, actual in zip(fixed["过界带"], r["实际格位"], strict=True):
                row["格"] = actual["格"]
            for suffix, q in (("定格", fixed), ("移三格", shift(fixed))):
                validate(q)
                folder = RUN / (n + suffix)
                output(folder / "problem.json", q)
                output(folder / "source.json", {"定边题": n, "格位来源": filename})
                follow.append(n + suffix)
    if phase in ("all", "extra"):
        with ThreadPoolExecutor(2) as pool:
            list(
                pool.map(
                    exact,
                    [(n, False) for n in follow]
                    + [
                        (n, True)
                        for n in ("植物1-2.0", "植物1-1.1", "炼钢1-2.0", "炼钢1-1.1")
                    ],
                )
            )
    if phase in ("all", "search"):
        for n in follow:
            search(RUN / n, False)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "phase", choices=["all", "base", "extra", "search"], default="all", nargs="?"
    )
    main(ap.parse_args().phase)
