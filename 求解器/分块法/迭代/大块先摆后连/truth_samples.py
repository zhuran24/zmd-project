"""从已验叶实物合并贯通条带。独立回归入口，计时主程序没有导入本模块。"""

from collections import Counter
from pathlib import Path
from macro_common import (
    RUN,
    SIDES,
    read,
    rect_cells,
    step,
    edge,
    sections,
    validate_contract,
)


def truth_samples():
    src = RUN.parent / "分块迭代-正序闭环/成对主试/图面复核/44-wide/终图"
    plan = read(src / "分法.json")
    witnesses = read(src / "叶见证.json")
    qs = plan["叶"]
    parent = plan["父"]
    frame = parent["框"]
    # The through cuts are read from the actual tiling, not prescribed coordinates.
    axes = []
    for ax in (0, 1):
        positions = {q["框"][ax] for q in qs.values()} | {frame[ax] + frame[ax + 2]}
        axes.append(
            [
                v
                for v in sorted(positions)
                if all(
                    not q["框"][ax] < v < q["框"][ax] + q["框"][ax + 2]
                    for q in qs.values()
                )
            ]
        )
    ax = max(range(2), key=lambda a: min(4, len(axes[a])))
    bounds = axes[ax]
    if len(bounds) > 4:
        bounds = [
            bounds[0],
            bounds[len(bounds) // 3],
            bounds[2 * len(bounds) // 3],
            bounds[-1],
        ]
    for lo, hi in zip(bounds, bounds[1:]):
        f = list(frame)
        f[ax] = lo
        f[ax + 2] = hi - lo
        q = dict(版本=1, 框=f, 规格={}, 过界带=[])
        g = dict(poses=[], poles=[], axis=None)
        stocks = Counter()
        for i, z in qs.items():
            if not lo <= z["框"][ax] < hi:
                continue
            stocks.update(z["规格"])
            for wall in z.get("墙口", []):
                ix = int(wall["边"] == "左")
                q.setdefault("墙口", []).append(
                    dict(wall, 起=wall["起"] + z["框"][ix] - f[ix])
                )
            seen = witnesses[i]
            for row in seen["施工清单"]["施工"]:
                kind = row["种类"]
                x, y = row["位置"]
                if kind[0] == "供电桩":
                    g["poles"].append((x, y))
                if kind[0] == "制造":
                    spec = row["名"].split("/")[-1].split("@")[0]
                    g["poses"].append((spec, x, y, SIDES.index(kind[-1])))
            for pin in seen["实际格位"]:
                d = SIDES.index(pin["边"])
                c = tuple(pin["位置"])
                if step(c, d) not in rect_cells(f):
                    r = {k: pin[k] for k in ("边", "向", "货", "速")}
                    q["过界带"].append(dict(r, 格=c[d % 2] - f[d % 2]))
        q["规格"] = dict(stocks)
        validate_contract(q)
        yield q, sections(q), g
