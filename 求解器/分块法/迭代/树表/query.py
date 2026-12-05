"""从实际宽高回话重建树根表，可限定父框。只列全部叶在实际尺寸已有自由见证的组合。"""

import argparse
from collections import defaultdict
from grouping import read, output, key
from contracts import external_work
from frontier import contexts, combine, signature
from geometry import tree_for
from measure import rows


def confirmed(root, name, broad, limit=None, before_squeeze=False):
    base = root / name
    g = read(base / "分组.json")
    observed = {}
    profiles = defaultdict(dict)
    history = rows(base / "宽高表.jsonl")
    certified = {}
    first = base / "首次.json"
    stages = [base / read(first)["目录"]] if first.exists() else []
    if not before_squeeze:
        stages.extend(base / "基本" / r["目录"] for r in rows(base / "基本/接受.jsonl"))
    for stage in stages:
        p = read(stage / "分法.json")
        w, h = p["父"]["框"][2:]
        ref = str(stage.relative_to(root))
        if not limit or w <= limit[0] and h <= limit[1]:
            certified[w, h] = dict(
                宽=w, 高=h, 树=tree_for(p["叶"]), 已过正式零步=True, 整图目录=ref
            )
        for k, q in p["叶"].items():
            history.append(dict(合同=q, 状态="摆出", 记录=f"{ref}/叶见证.json#{k}"))
    for row in history:
        q = row["合同"]
        sig = signature(q)
        w, h = q["框"][2:]
        prior = observed.get((sig, w, h))
        if prior and {prior["状态"], row["状态"]} == {"证无解", "摆出"}:
            raise AssertionError("同一自由合同的实物与否证冲突")
        observed[sig, w, h] = row
        ident = key([list(pair) for pair in sig[:3]] + list(sig[3:]))
        profiles[ident].setdefault(w, {})[h] = (row["状态"], row["记录"])
    result = {}
    source_table = base / "回话根表.json"
    if source_table.exists():
        for row in read(source_table):
            w, h = row["宽"], row["高"]
            if not limit or w <= limit[0] and h <= limit[1]:
                result[w, h] = row
    for c in (
        []
        if source_table.exists()
        else contexts(g, read(base / "切割树目录.json"), broad)
    ):
        tables = []
        for band in c.tables:
            subs = []
            for k, items in band:
                sub = {}
                for (w, h), sig, _, d in items:
                    row = observed.get((sig, w, h))
                    if row and row["状态"] == "摆出":
                        sub[w, h] = (0, (d,))
                subs.append(sub)
            tables.append(combine(0, len(subs), 1 - c.axis, subs, True))
        for (w, h), (_, ds) in combine(0, len(tables), c.axis, tables, False).items():
            if limit and (w > limit[0] or h > limit[1]):
                continue
            r = dict(树号=c.idx, 树=c.layout["树"], 跨度=c.span, 带厚=ds, 宽=w, 高=h)
            result.setdefault((w, h), r)
    result.update(certified)
    heights = []
    for contract, widths in profiles.items():
        for width, entries in sorted(widths.items()):
            levels = sorted(entries)
            ys = [h for h in levels if entries[h][0] == "摆出"]
            heights.append(
                dict(
                    合同号=contract,
                    宽=width,
                    已见最矮=min(ys, default=None),
                    逐高=[
                        dict(高=h, 状态=entries[h][0], 证据=entries[h][1])
                        for h in levels
                    ],
                )
            )
    frontier = [
        row
        for (w, h), row in result.items()
        if not any(u <= w and v <= h and (u, v) != (w, h) for u, v in result)
    ]
    return dict(
        限定父框=limit,
        数据截止="首次拼成或上层停止" if before_squeeze else "包含已接受的缩框",
        已有整图满足限定=bool(certified),
        已有整图最小面积=min((w * h for w, h in certified), default=None),
        已有整图=list(certified.values()),
        有自由见证的根尺寸数=len(result),
        已问表内最小面积=min((w * h for w, h in result), default=None),
        根前沿=sorted(frontier, key=lambda r: r["宽"]),
        叶宽高前沿=heights,
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=external_work)
    ap.add_argument("case")
    ap.add_argument("--broad", action="store_true")
    ap.add_argument(
        "--before-squeeze",
        action="store_true",
        help="只查上层截至首次拼成的表，不计后来接受的缩框",
    )
    ap.add_argument("--fit", type=int, nargs=2, metavar=("W", "H"))
    ap.add_argument("--out", required=True, type=external_work)
    a = ap.parse_args()
    res = confirmed(a.root, a.case, a.broad, a.fit, a.before_squeeze)
    output(a.out, res)
    print(res["有自由见证的根尺寸数"], res["已问表内最小面积"], res["根前沿"][:3])
