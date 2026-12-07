"""冻结两批实物并核对包络、物理下界及永久守卫。"""

import json
import sqlite3
from collections import Counter
from common_u import RUN, output, read, area_account
from audit_unshackled import signature
from contracts import shape_counts
from screens import quick
from library import profile, matches, variants
from pretable import blocked, table


def positives(root):
    data = {}
    for name in ("sealed.json", "封口.json"):
        for f in sorted(root.rglob(name)):
            record = read(f.with_name("合同.json"))
            q = record.get("q", record)
            data[signature(q)] = q
    return data


def historical():
    a = RUN.with_name("分块迭代-松绑两级")
    b = RUN.with_name("分块迭代-消融宽割") / "四档同口径"
    first, second = positives(a), positives(b)
    for rows, records, size in (
        (first, read(a / "定法A六台-同口径/独立复核.json")["maps"], 737),
        (second, read(b / "验图.json"), 104),
    ):
        assert len(rows) == size and set(rows) == {v["signature"] for v in records}
    assert len(first | second) == 822
    return first | second


def test(qs, rules=()):
    statuses, failures = Counter(), []
    guards = [v for r in rules for v in variants(r)]
    for key, q in qs.items():
        shape = shape_counts(q)
        w, h = q["框"][2:]
        if any(
            blocked(s, w, h) for s in table() if all(a <= b for a, b in zip(s, shape))
        ):
            failures.append([key, "混装包络"])
        a = area_account(q)
        if w * h - a["固定及预留"] - a["机身"] < sum(
            p["向"] == "进" for p in q["过界带"]
        ):
            failures.append([key, "进带落脚"])
        for level in (1, 2):
            status, _ = quick(q, level, False)
            statuses[f"L{level}-{status}"] += 1
            if status == "INFEASIBLE":
                failures.append([key, level])
        p = profile(q)
        for r in guards:
            if matches(r, p):
                failures.append([key, r])
    return dict(
        n=len(qs), guards=len(rules), statuses=dict(statuses), failures=failures
    )


def main():
    qs = historical()
    source = RUN.with_name("分块迭代-消融宽割") / "四档同口径/永久割.sqlite"
    with sqlite3.connect(f"file:{source}?mode=ro", uri=True) as db:
        rules = [json.loads(r) for r, in db.execute("select rule from cuts")]
    supplemental = read(source.parent / "L3同源复核.json")
    rules.append(supplemental["rule"])
    assert {r["level"] for r in rules} == {1, 2, 3, 4}
    res = test(qs, rules)
    output(RUN / "快筛门槛.json", res)
    assert not res["failures"], res["failures"][:3]
    output(RUN / "门槛正例.json", list(qs.values()))
    print(res, flush=True)


if __name__ == "__main__":
    main()
