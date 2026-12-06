"""从保存的两级合同、线路、候选实物和零步输出独立复验。"""

from survey import (
    Counter,
    RUN,
    check,
    demand_rows,
    flatten,
    key,
    normalized,
    read,
    recheck,
    same,
    subprocess,
    summary_of,
    survey,
    write,
)
from routes import FACTORY, HALF, account
from base import body_area, walls
from core_leaf import margins
from common import SIM


def audit_plan(b):
    flat, audit = flatten(b)
    rows = flat["块"]
    check(sum(q["电桩"] for q in rows) == len(rows) - 2, "电桩")
    check(
        len(FACTORY["规格"]) == 26
        and sum(FACTORY["规格"].values()) == 219
        and len(list(walls(FACTORY))) == 46,
        "原题",
    )
    check(
        sum((Counter(r["半圈拆分"]) for r in rows), Counter()) == Counter(HALF),
        "原题半圈",
    )
    for r in rows:
        q = r["合同"]
        acc = account(r)
        w, h = q["框"][2:]
        if "核心" in q:
            pad = margins(q)
            check(
                min(pad) >= 2
                and max(abs(pad[0] - pad[2]), abs(pad[1] - pad[3])) <= 1
                and acc["transit"] == 0
                and not acc["wall"]
                and len(q["过界带"]) == 12,
                "核心合同",
            )
            check(
                all(
                    (p["向"] == "出") == (p["边"] in q["核心"]["出矿轴"])
                    for p in q["过界带"]
                ),
                "核心分面",
            )
        elif "空地" in q:
            check(36 <= w * h <= 48 and not q["过界带"] and not acc["wall"], "空地合同")
        else:
            check(
                3 <= acc["n"] <= b["cap"]
                and acc["avail"] >= 2 * acc["n"] + acc["wall"] + 3,
                "制造叶",
            )
    check(sum(account(r)["avail"] + 4 * r["电桩"] for r in rows) == 1320, "全厂余量")
    return flat


def verify_survey(folder):
    b = read(folder / "层级.json")
    flat = audit_plan(b)
    check(flat == read(folder / "全厂.json"), "摊平")
    summary = read(folder / "普查.json")
    rows = summary["leaves"]
    check(len(rows) == len(flat["块"]), "普查漏叶")
    verified = []
    for i, (r, leaf, seg) in enumerate(
        zip(rows, flat["块"], flat["segments"], strict=True)
    ):
        d = RUN / r["source"]
        q = leaf["合同"]
        check(d.resolve().is_relative_to(RUN.resolve()), "来源路径")
        check(
            r == read(d / "结果.json")
            and r["i"] == i
            and same(q, seg, read(d / "题目.json"), read(d / "segments.json")),
            "错用叶记录",
        )
        check(
            all(r[k] == v for k, v in account(leaf).items())
            and r["exact"]["workers"] == 1,
            "余量/线程",
        )
        check((r["result"] == "零步通过") == ("witness" in r), "实物标记")
        if "witness" in r:
            recheck((r, seg, q, folder / "独立复验" / f"叶{i:02d}"))
            verified.append(i)
    check(all(summary[k] == v for k, v in summary_of(rows).items()), "通过率及占格")
    if summary.get("join", {}).get("passed"):
        subprocess.run(
            [SIM, folder / "拼图" / "封口.json", "--走", "0"],
            stdout=subprocess.DEVNULL,
            check=True,
        )
    write(
        folder / "复验.json",
        dict(leaves=verified, passed=len(verified), machines=summary["machines"]),
    )
    return len(verified)
