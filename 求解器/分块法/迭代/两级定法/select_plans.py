"""按跨块数选择已独验的全厂合同，冷测、分因并重新封口复验所有正例。"""

import argparse
from collections import Counter
from base import RUN, read, write, problem, verify
from contracts import normalized
from checks import flatten, check
from census import census, certify_one, segment_rows
from diagnosis import measure


def ranking():
    out = []
    for path in sorted(
        p
        for group in ("两级", "投影回割", "投影实割", "初测")
        for p in (RUN / group).glob("*/轮*/层级.json")
    ):
        plan = read(path.with_name("全厂.json"))
        cap = read(path)["cap"]
        out.append(
            (sum(r[-1] for r in plan["线路"]), str(path.relative_to(RUN)), cap, "两级")
        )
    for path in sorted((RUN / "单级").glob("*/合同.json")):
        r = read(path.with_name("结果.json"))
        out.append((r["cross"], str(path.relative_to(RUN)), r["cap"], "单级"))
    return sorted(out)


def audit(flat, folder):
    seg = segment_rows(flat)
    out = []
    summary = read(folder / "汇总.json")
    rows = summary["leaves"]
    check([r["i"] for r in rows] == list(range(len(flat["块"]))), "普查叶数和顺序")
    for i, (row, leaf) in enumerate(zip(rows, flat["块"], strict=True)):
        d = folder / f"叶{i:02d}"
        q = leaf["合同"]
        check(
            q == read(d / "题目.json") and seg[i] == read(d / "segments.json"),
            "普查原题和实边",
        )
        check(
            row == read(d / "结果.json")
            and row["exact"]["workers"] == 1
            and 20 <= row["exact"]["budget"] <= 30,
            "逐叶精确账",
        )
        if "witness" not in row:
            continue
        src = d / row["witness"]
        candidate = read(src / "候选.json")
        trial = read(src / "试题.json") if (src / "试题.json").is_file() else q
        check(
            normalized(trial, True) == normalized(q, True), "原生临时定格改变了自由题"
        )
        nets = [
            (a, b, it, rate, list(map(tuple, path)))
            for a, b, it, rate, path in candidate["nets"]
        ]
        area = certify_one(trial, seg[i], candidate["bodies"], nets, d / "独立复验")
        check(area == row["area"], "独立复验面积")
        out.append(dict(i=i, area=area))
    check(
        summary["count"] == len(rows)
        and Counter(summary["status"]) == Counter(r["result"] for r in rows),
        "全厂通过率总账",
    )
    check(
        Counter(summary["area"]) == sum((Counter(r["area"]) for r in out), Counter()),
        "已验叶占格汇总",
    )
    write(
        folder / "逐叶复核.json",
        dict(total=len(rows), status=Counter(r["result"] for r in rows), verified=out),
    )
    return out


def inspect(path, cap, jobs=6):
    if path.name == "层级.json":
        flat, _ = flatten(read(path))
        check(flat == read(path.with_name("全厂.json")), "层级/摊平持久账")
    else:
        flat = read(path)
        verify(problem(70), flat, cap, len(flat["块"]))
    folder = path.parent / "普查"
    if not (folder / "汇总.json").is_file():
        census(flat, cap, folder, 22, jobs)
    measure(folder, jobs)
    audit(flat, folder)


def run(jobs):
    rows = ranking()
    rechecked = []
    for cross, rel, cap, kind in rows:
        path = RUN / rel
        if kind == "两级":
            flat, certificate = flatten(read(path))
            check(flat == read(path.with_name("全厂.json")), "完整候选的持久合同")
        else:
            flat = read(path)
            certificate = verify(problem(70), flat, cap, len(flat["块"]))
        check(cross == sum(line[-1] for line in flat["线路"]), "全厂排序跨带")
        rechecked.append(
            dict(source=rel, leaves=len(flat["块"]), cross=cross, verify=certificate)
        )
    write(RUN / "逐方案核验.json", rechecked)
    best = {}
    for row in rows:
        best.setdefault((row[2], row[3]), row)
    write(RUN / "选案.json", dict(ranking=rows, selected=list(best.values())))
    for cross, name, cap, group in best.values():
        inspect(RUN / name, cap, jobs)
        print(group, cap, cross, name, flush=True)
    return best


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, choices=range(1, 13), default=6)
    a = ap.parse_args()
    run(a.jobs)
