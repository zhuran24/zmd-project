"""在原大区及真实边界协调格内重切。保留固定设施的绝对位置。"""

from time import monotonic
from copy import deepcopy
from slicing import subgeometry
from search_a import (
    ProcessPoolExecutor,
    RUN,
    SIDES,
    blanks,
    capacity,
    edge,
    lanes,
    present,
    read,
    rect_cells,
    row,
    side_of,
    sys,
    write,
)
from screen import screen, rule
from contracts import shape_counts


def strip(r):
    return dict(r, 合同=dict(r["合同"], 过界带=[]))


def physical(q):
    cut = rule(q)
    if screen(q, True)["status"] == "INFEASIBLE":
        cut.update(shape=list(shape_counts(q)))
    return cut


def retry(args):
    idx, bundle, learned, seed, attempts = args
    macro = bundle["macro"]["块"][idx]["合同"]
    old, old_owners = bundle["children"][idx]
    slots = bundle["tickets"][idx]
    cap = bundle["cap"]
    n = len(old["块"])
    facility = next((s for s in ("核心", "空地") if s in macro), None)
    cuts = list(learned)
    history = []
    for j in range(attempts):
        begin = monotonic()
        qs = [strip(r)["合同"] for r in old["块"]]
        for q in qs:
            q["规格"] = {}
        if j > 0:
            fixed = present(macro, facility) if facility else None
            layout = subgeometry(
                macro["框"], n, facility, seed + 7919 * j, variant=True, fixed=fixed
            )
            if layout:
                qs = blanks(layout[1], macro.get("核心", {}).get("出矿轴", "左右"))
        owners = []
        for _, side, io, it, rt, lo, hi, t in slots:
            axis = SIDES.index(side) % 2
            c = edge(macro["框"], side, t - macro["框"][axis])
            owners.append(next(i for i, q in enumerate(qs) if c in rect_cells(q["框"])))
        ext = [(i, s, io, it, rt) for i, (_, s, io, it, rt, *_) in zip(owners, slots)]
        # 固定邻区协调格，空地与核心不接不相干借道。
        rr = dict(attempt=j + 1)
        history.append(rr)
        rows = [row(q, {}) for q in qs]
        focus = next(
            (
                i
                for i, q in enumerate(qs)
                if any(
                    c["frame"] == q["框"] and "避让" in c.get("reason", "")
                    for c in cuts
                )
            ),
            None,
        )
        lines, rr["flow"] = lanes(
            rows, [idx] * n, 4, seed + j, ext, macro["规格"], cap, cuts, focus
        )
        if lines is None:
            rr.update(status="段网未切通", seconds=monotonic() - begin)
            continue
        screens = [screen(r["合同"]) for r in rows]
        rr["screen"] = screens
        bad = [i for i, r in enumerate(screens) if r["status"] == "INFEASIBLE"]
        if bad:
            new = [physical(rows[i]["合同"]) for i in bad]
            cuts += new
            rr.update(status="快筛回割", new=new, seconds=monotonic() - begin)
            continue
        for a, b, it, rt, num in lines:
            side, _, _ = side_of(rows[a]["合同"]["框"], rows[b]["合同"]["框"])
            for z, d, io in (
                (a, side, "出"),
                (b, SIDES[(SIDES.index(side) + 2) % 4], "进"),
            ):
                rows[z]["合同"]["过界带"].extend(
                    [dict(边=d, 向=io, 货=it, 速=rt)] * num
                )
        for z, s, io, it, rt in ext:
            rows[z]["合同"]["过界带"].append(dict(边=s, 向=io, 货=it, 速=rt))
        rr.update(status="大区切通", seconds=monotonic() - begin)
        return [dict(块=rows, 线路=lines), owners], history, cuts
    return None, history, cuts


def apply_regions(bundle, changes):
    b = deepcopy(bundle)
    for i, sub in changes.items():
        b["children"][i] = sub
    return b
