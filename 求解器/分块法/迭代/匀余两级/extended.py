"""每档至多三个 UNKNOWN 制造叶，一池九个单线程、新种子 60 秒。"""

from concurrent.futures import ProcessPoolExecutor
from audit_run import RUN, read, write, audit_plan, verify_survey
from survey import test_leaf, recheck, summary_of, attempt_join, survey


def run():
    cases = []
    work = []
    for path in sorted((RUN / "正式").glob("cap*/反馈.json")):
        src = RUN / read(path)["best"]
        result = read(src / "普查.json")
        b = read(src / "层级.json")
        flat = audit_plan(b)
        unresolved = [r for r in result["leaves"] if r["result"] == "UNKNOWN"]
        unresolved.sort(key=lambda r: (r["transit"], r["ports"], -r["avail"], r["i"]))
        folder = path.parent / "延时"
        if (folder / "延时.json").exists():
            continue
        begin = len(work)
        for r in unresolved[:3]:
            i = r["i"]
            work.append((i, flat["块"][i], flat["segments"][i], folder, 60, 4300 + i))
        cases.append((folder, src, b, flat, result, begin, len(work)))
    with ProcessPoolExecutor(max_workers=min(9, max(1, len(work)))) as pool:
        replies = list(pool.map(test_leaf, work))
    for folder, src, b, flat, result, begin, end in cases:
        trials = replies[begin:end]
        rows = list(result["leaves"])
        for r in trials:
            i = r["i"]
            if "witness" in r:
                recheck(
                    (
                        r,
                        flat["segments"][i],
                        flat["块"][i]["合同"],
                        folder / "独立复验" / f"叶{i:02d}",
                    )
                )
                rows[i] = r
        summary = summary_of(rows)
        if summary["passed"] == len(rows):
            summary["join"] = attempt_join(flat, rows, folder)
        write(
            folder / "延时.json",
            dict(source=str(src.relative_to(RUN)), trials=trials, updated=summary),
        )
        if summary["passed"] > result["passed"]:
            combined = folder / "合案"
            survey(b, combined, rows)
            verify_survey(combined)
        print(
            folder.parent.name,
            len(trials),
            summary["passed"],
            summary["machines"],
            flush=True,
        )


if __name__ == "__main__":
    run()
