"""从归档的全部实物重建 737 个合同，与归档审计清单交叉核对。"""

from collections import Counter
from common_u import RUN, read, output
from audit_unshackled import signature
from screens import quick
from library import covers


def positives(root):
    data = {}
    for name in ("sealed.json", "封口.json"):
        for f in sorted(root.rglob(name)):
            row = read(f.with_name("合同.json"))
            q = row.get("q", row)
            data[signature(q)] = q
    return data


def test(qs, rules=()):
    statuses = Counter()
    failures = []
    for k, q in qs.items():
        for lv in (1, 2):
            s, _ = quick(q, lv, False)
            statuses[lv, s] += 1
            if s == "INFEASIBLE":
                failures.append((k, lv))
        for r in rules:
            if covers(r, q):
                failures.append((k, r))
    return dict(
        n=len(qs),
        statuses={f"L{lv}-{s}": n for (lv, s), n in statuses.items()},
        failures=failures,
    )


if __name__ == "__main__":
    old = RUN.with_name("分块迭代-松绑两级")
    qs = positives(old)
    expected = {
        v["signature"] for v in read(old / "定法A六台-同口径/独立复核.json")["maps"]
    }
    assert len(qs) == 737 and set(qs) == expected
    res = test(qs)
    output(RUN / "快筛门槛.json", res)
    assert not res["failures"], res["failures"][:4]
    output(RUN / "门槛正例.json", list(qs.values()))
    print(res, flush=True)
