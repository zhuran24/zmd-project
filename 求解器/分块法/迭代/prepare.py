"""导出内置标准地块题，或从旧六钢题的物料、负荷和墙口记录逐项转换。"""

import argparse
from collections import Counter
from pathlib import Path
from contracts import (
    SPECS,
    cases,
    normalized,
    read,
    output,
    external_work,
    validate_contract,
)


def legacy(old, width):
    left, top, right, bottom = old["plot"]
    if old["base"] != [70, 70] or not 1 <= width <= right - left + 1:
        raise ValueError("底图或试框宽度不合")
    counts = Counter()
    opening = {}
    for r in old["machines"]:
        wanted = [{item: q * 20 for item, q in r[k].items()} for k in ("in", "out")]
        matches = [
            k
            for k, s in SPECS.items()
            if s["机型"] == r["kind"]
            and [{item: q for item, q, _ in s[a]} for a in ("进货", "出货")] == wanted
        ]
        if r["kind"] == "种植机":
            matches = [k for k in matches if "整圈种植" in k]
        if len(matches) != 1:
            raise ValueError(f"旧机项不能唯一匹配规格 {r}")
        k = matches[0]
        counts[k] += r["count"]
        if "initial" in r:
            opening[k] = r["initial"]
    lanes = [
        dict(边=r["side"], 货=r["item"], 向=io, 速=round(20 * r["each_per_tick"]))
        for rows, io in (("imports", "进"), ("exports", "出"))
        for r in old[rows]
        for _ in range(r["belts"])
    ]
    walls = [
        dict(边=r["side"], 起=r["from"], 数=r["count"], 矿=r["item"])
        for r in old["wall"]
    ]
    p = normalized(
        dict(
            版本=1,
            框=[left, top, width, bottom - top + 1],
            规格=dict(counts),
            墙口=walls,
            过界带=lanes,
        )
    )
    validate_contract(p)
    return p, opening


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("out", type=Path)
    ap.add_argument("--width", type=int, default=26)
    a = ap.parse_args()
    p = dict(cases()).get(a.source)
    f = external_work(a.out)
    if p is None:
        p, opening = legacy(read(a.source), a.width)
        output(f.with_name(f.stem + "-原题投种.json"), opening)
    output(f, p)


if __name__ == "__main__":
    main()
