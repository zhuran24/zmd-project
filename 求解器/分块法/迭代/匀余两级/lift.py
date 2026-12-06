"""保留已切通的一级区域，在有制造机的大区加一片叶，联合重解该区的库存与流。"""

from copy import deepcopy
from repair import RUN, blanks, monotonic, read, retry, row, subgeometry, write
from validation import flatten


def lift(source, cap, seed, dest):
    start = monotonic()
    original = read(source / "层级.json")
    history = []
    for idx, n in enumerate(original["budgets"]):
        q = original["macro"]["块"][idx]["合同"]
        if n >= 7 or "空地" in q or "核心" in q:
            continue
        layout = subgeometry(q["框"], n + 1, None, seed + idx)
        if not layout:
            continue
        b = deepcopy(original)
        b["budgets"][idx] += 1
        b["children"][idx] = [
            {"块": [row(a, {}) for a in blanks(layout[1], "左右")], "线路": []},
            [],
        ]
        b["macro"]["块"][idx]["电桩"] += 1
        ans, hist, _ = retry((idx, b, [], seed, 3))
        history.append(dict(i=idx, sub=hist))
        if ans:
            b["children"][idx] = ans
            try:
                flat, audit = flatten(b)
            except ValueError as exc:
                history[-1]["reject"] = str(exc)
                continue
            write(dest / "层级.json", b)
            write(dest / "全厂.json", flat)
            write(dest / "核验.json", audit)
            write(
                dest / "搜索.json",
                dict(
                    k=sum(b["budgets"]),
                    m=len(b["budgets"]),
                    cap=cap,
                    source=str(source.relative_to(RUN)),
                    status="合同切通",
                    seconds=monotonic() - start,
                    cross=sum(l[-1] for l in flat["线路"]),
                    history=history,
                ),
            )
            return b
    write(
        dest / "搜索.json",
        dict(status="加叶未切通", history=history, seconds=monotonic() - start),
    )
