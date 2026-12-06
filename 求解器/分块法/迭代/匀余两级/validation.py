"""用实体坐标核层级投影。独立从平面恢复段，不读取模型的刀号。"""

from collections import Counter, defaultdict
import shared
from base import (
    problem,
    verify,
    validate_contract,
    geometry,
    rect_cells,
    SIDES,
    edge,
    step,
    walls,
)


def check(value, msg):
    if not value:
        raise ValueError(msg)


def fixtures(q):
    ox, oy = q["框"][:2]
    return Counter(
        (side, t + (oy if side == "左" else ox), ore) for side, t, ore in walls(q)
    )


def segment_rows(flat):
    leaves = [r["合同"] for r in flat["块"]]
    frames = [q["框"] for q in leaves]
    owners = {c: i for i, f in enumerate(frames) for c in rect_cells(f)}
    fixed = {c for q in leaves for _, f in geometry(q) for c in rect_cells(f)}
    demands = defaultdict(Counter)
    for a, b, item, rate, n in flat["线路"]:
        demands[a, b]["出", item, rate] += n
        demands[b, a]["进", item, rate] += n
    result = [[] for _ in leaves]
    for (i, j), wants in demands.items():
        found = []
        for d, side in enumerate(SIDES):
            ts = []
            for t in range(frames[i][3 if d % 2 else 2]):
                c = edge(frames[i], side, t)
                other = step(c, d)
                if owners.get(other) == j and c not in fixed and other not in fixed:
                    ts.append(t)
            if ts:
                found.append((side, ts))
        check(len(found) == 1, "缺共享实边")
        side, ts = found[0]
        check(sum(wants.values()) <= len(ts), "边段超容")
        for (io, item, rate), n in sorted(wants.items()):
            # slots 是完整可用坐标集，容许被固定件截成多段。
            result[i].append(
                dict(neighbor=j, side=side, io=io, item=item, rate=rate, slots=ts, n=n)
            )
    return result


def flatten(bundle, factory=None):
    macro = bundle["macro"]
    parents = macro["块"]
    children = bundle["children"]
    ports = bundle["tickets"]
    cap = bundle["cap"]
    k = bundle["budgets"]
    check(len(parents) == len(k) == len(ports) == len(children), "大区数")
    if factory is None:
        check(
            6 <= len(k) <= 8 and 38 <= sum(k) <= 40 and cap in (6, 7, 8), "整厂实验规模"
        )
    p = problem(70) if factory is None else factory
    allcells = set()
    leaves, lines = [], []
    ends = defaultdict(list)
    macroflows = Counter()
    for m, (parent, (child, assignment), external, nleaf) in enumerate(
        zip(parents, children, ports, k, strict=True)
    ):
        q = parent["合同"]
        validate_contract(q)
        region = rect_cells(q["框"])
        check(not (allcells & region), "大区重叠")
        allcells |= region
        off = len(leaves)
        check(len(child["块"]) == nleaf and 3 <= nleaf <= 7, "大区叶数")
        union = set()
        totals, ores, halves = Counter(), Counter(), Counter()
        for row in child["块"]:
            leaf = row["合同"]
            pts = rect_cells(leaf["框"])
            check(not (union & pts) and pts <= region, "子叶越界或重叠")
            union |= pts
            totals.update(leaf["规格"])
            ores.update(fixtures(leaf))
            halves.update(row["半圈拆分"])
        check(
            union == region
            and totals == Counter(q["规格"])
            and ores == fixtures(q)
            and halves == Counter(parent["半圈拆分"]),
            "大区机器/墙口/半圈/覆盖投影",
        )
        for name in ("核心", "空地"):
            check(
                [r["合同"][name] for r in child["块"] if name in r["合同"]]
                == ([q[name]] if name in q else []),
                "大区设施投影",
            )
        dedicated = sum(name in q for name in ("核心", "空地"))
        check(sum(totals.values()) <= cap * (nleaf - dedicated), "专用叶容量")
        check(parent["电桩"] >= (sum(totals.values()) + cap - 1) // cap, "大区桩下界")
        for j, row in enumerate(child["块"]):
            if "核心" in row["合同"] or "空地" in row["合同"]:
                check(not sum(row["合同"]["规格"].values()), "设施专用叶台数")
        leaves.extend(child["块"])
        for a, b, it, rate, n in child["线路"]:
            check(
                type(a) == type(b) == type(n) == int
                and 0 <= a < nleaf
                and 0 <= b < nleaf
                and a != b
                and n > 0,
                "大区内部线路编号或条数",
            )
            lines.append([a + off, b + off, it, rate, n])
        check(len(assignment) == len(external), "外口指派数")
        counts = Counter()
        occupied = set()
        for (nb, side, io, it, rate, lo, hi, t), i in zip(
            external, assignment, strict=True
        ):
            check(
                0 <= i < nleaf
                and 0 <= nb < len(k)
                and nb != m
                and side in SIDES
                and io in ("进", "出"),
                "外口编号",
            )
            d = SIDES.index(side)
            f = child["块"][i]["合同"]["框"]
            pos = edge(f, side, t - f[d % 2])
            peer = step(pos, d)
            near = parents[nb]["合同"]["框"]
            L = max(q["框"][d % 2], near[d % 2])
            H = min(q["框"][d % 2] + q["框"][d % 2 + 2], near[d % 2] + near[d % 2 + 2])
            check(
                (lo, hi) == (L, H)
                and lo <= t < hi
                and pos in rect_cells(f)
                and peer in rect_cells(near),
                "外口串段",
            )
            check((side, t) not in occupied, "大区协调格重复")
            occupied.add((side, t))
            check(
                all(pos not in rect_cells(box) for _, box in geometry(q))
                and all(
                    peer not in rect_cells(box)
                    for _, box in geometry(parents[nb]["合同"])
                ),
                "协调格受设施遮挡",
            )
            a, b = (m, nb) if io == "出" else (nb, m)
            ends[a, b, it, rate, t].append((io, i + off))
            counts[side, io, it, rate] += 1
            if io == "出":
                macroflows[a, b, it, rate] += 1
        check(
            counts
            == Counter((r["边"], r["向"], r["货"], r["速"]) for r in q["过界带"]),
            "大区外带合同",
        )
    check(allcells == rect_cells(p["框"]), "整厂覆盖")
    expected = Counter()
    for a, b, it, rate, n in macro["线路"]:
        expected[a, b, it, rate] += n
    check(expected == macroflows, "大区线路投影")
    outer = Counter()
    for (a, b, it, rate, t), pair in ends.items():
        check(sorted(x for x, _ in pair) == ["出", "进"], "外口配对")
        ids = dict(pair)
        outer[ids["出"], ids["进"], it, rate] += 1
    lines.extend([*key, n] for key, n in sorted(outer.items()))
    flat = dict(块=leaves, 线路=lines)
    audit = verify(p, flat, cap, sum(k))
    flat["segments"] = segment_rows(flat)
    check(
        sum((fixtures(r["合同"]) for r in leaves), Counter()) == fixtures(p),
        "原题逐口矿",
    )
    return flat, audit


if __name__ == "__main__":
    import sys
    from base import read, RUN

    path = (RUN / sys.argv[1]).resolve()
    check(path.is_relative_to(RUN.resolve()), "路径")
    flat, audit = flatten(read(path))
    print(len(flat["块"]), sum(v[-1] for v in flat["线路"]), audit)
