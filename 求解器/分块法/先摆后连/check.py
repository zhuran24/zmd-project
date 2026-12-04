"""小框独立枚举、已知图四档保留、固定路由与原钉机模型交叉验算。"""

import argparse
from collections import Counter
from itertools import combinations, product
from pathlib import Path
from time import monotonic
import sys

sys.dont_write_bytecode = True
from geometry import Instance, Master, Block, SIZES, rect_cells
from config import read, output, external_work
from loop import extract_geometry
from stage import timed_solve
from scan import Scanner
from ledger import parse_lines, geom_key
from seal import certify_exact


def small(specs, w, h):
    from config import SPECS

    bal = Counter()
    for spec, n in specs.items():
        for io, sign in (("进货", -1), ("出货", 1)):
            for k, _, rates in SPECS[spec][io]:
                for q in rates:
                    bal[k, q] += sign * n
    return {
        "版本": 1,
        "框": [20, 20, w, h],
        "规格": specs,
        "过界带": [
            {
                "边": "右" if n > 0 else "左",
                "向": "出" if n > 0 else "进",
                "货": k,
                "速": q,
            }
            for (k, q), n in bal.items()
            for _ in range(abs(n))
        ],
    }


def brute(inst):
    dims = Counter()
    options = {}
    for key, (n, _, _, f) in inst.roles.items():
        dim = tuple(sorted(SIZES[f["kind"]]))
        dims[dim] += n
    for pose in inst.poses:
        options.setdefault(inst.rect(pose), []).append(pose)
    menus = [
        list(combinations([r for r in options if tuple(sorted(r[2:])) == dim], n))
        for dim, n in dims.items()
    ]
    expected = set()
    for picked in product(*menus):
        rects = tuple(sorted(r for group in picked for r in group))
        taken = {c for r in rects for c in rect_cells(r)}
        if len(taken) != sum(r[2] * r[3] for r in rects):
            continue
        free = inst.cells - taken
        if not any(rect_cells((a, b, 2, 2)) <= free for a, b in free):
            continue
        if inst.tier >= 2:
            if not all(
                any(
                    all(
                        len(free.intersection(cs)) >= sum(cnt.values())
                        for _, _, cnt, cs in inst.ports(pose)
                    )
                    for pose in options[r]
                )
                for r in rects
            ):
                continue
            by_side = Counter()
            edge_cells = {}
            for _, side, cnt, cs in inst.groups:
                by_side[side] += sum(cnt.values())
                edge_cells.setdefault(side, set()).update(cs)
            if any(len(edge_cells[side] & free) < n for side, n in by_side.items()):
                continue
        expected.add(rects)
    return expected


def check_scan(binary):
    out = []
    for name, spec, w, h in (
        ("一方", {"炼蓝铁块": 1}, 7, 5),
        ("二方", {"炼蓝铁块": 2}, 8, 7),
        ("长机", {"研致密蓝铁": 1}, 8, 8),
        ("长加方", {"研致密蓝铁": 1, "碎蓝铁块": 1}, 9, 8),
    ):
        for tier in (1, 2):
            inst = Instance(small(spec, w, h), tier)
            expected = brute(inst)
            scanner = Scanner(inst, binary)
            seen = set()
            end = monotonic() + 120
            while True:
                st, rs = scanner.next(end)
                if st == "INFEASIBLE":
                    break
                if st != "FEASIBLE":
                    raise RuntimeError("小框穷尽检查超时")
                key = tuple(sorted(rs))
                if key in seen:
                    raise RuntimeError("重复枚举矩形")
                seen.add(key)
            if seen != expected:
                raise ValueError(
                    (name, tier, len(seen), len(expected), list(seen ^ expected)[:1])
                )
            out.append(
                dict(case=name, tier=tier, geometries=len(seen), nodes=scanner.nodes)
            )
    return out


def pinned_original(inst, geom):
    b = Block(inst.p, False)
    poses, poles = map(set, geom)
    for v, u, *_ in b.places:
        key = (u["name"].split("@")[0], u["x"], u["y"], u["d"])
        b.m.add(v == int(key in poses))
    for c, v in b.poles.items():
        b.m.add(v == int(c in poles))
    return timed_solve(b.m, monotonic() + 30, 1)[1:]


def protocol(folder):
    res = read(folder / "result.json")
    rows = parse_lines(folder / "rounds.jsonl")
    if len(rows) != res["rounds"]:
        raise ValueError(f"{folder.name} 轮数不符")
    for j, row in enumerate(rows, 1):
        failed = row.get("second") == "INFEASIBLE"
        returned = row["first"] in ("OPTIMAL", "FEASIBLE")
        if (
            row["round"] != j
            or failed != bool(row.get("feedback"))
            or returned != ("second" in row)
        ):
            raise ValueError(f"{folder.name} 第{j}轮的回话或提交条件不符")
        if j < len(rows) and not failed:
            raise ValueError("仅第二步的证明失败能开始下轮")
    if res["status"] == "摆出":
        if (
            rows[-1].get("second") not in ("FEASIBLE", "OPTIMAL")
            or not read(folder / "witness.json")["静态检查"]["通过"]
        ):
            raise ValueError("摆出缺少验收记录")
    if res["status"] == "证出摆不出" and rows[-1]["first"] != "INFEASIBLE":
        raise ValueError("整题否定缺少全域第一步证明")
    return dict(rounds=len(rows), submitted=sum("second" in row for row in rows))


def audit(root, source):
    work = root / "自检"
    work.mkdir(exist_ok=True)
    result = {
        "枚举": check_scan(root / "packscan"),
        "四档保留": {},
        "原模型复核": [],
        "重新封口": [],
    }
    for name in ("炼钢1-1.4", "植物2-1.4", "炼钢2-1.4", "炼钢3-1.6", "炼钢4-2.0"):
        p = read(source / name / "problem.json")
        sts = []
        for tier in range(1, 5):
            inst = Instance(p, tier)
            g = extract_geometry(read(source / name / "search.json"), inst)
            t = monotonic()
            m = Master(inst, fixed=g)
            _, st, sec = timed_solve(m.m, monotonic() + 30, 1)
            if st != "OPTIMAL":
                raise ValueError((name, tier, st))
            sts.append(
                dict(
                    tier=tier,
                    status=st,
                    cp=sec,
                    total=round(monotonic() - t, 4),
                    variables=len(m.m.proto.variables),
                    constraints=len(m.m.proto.constraints),
                )
            )
        result["四档保留"][name] = sts
    for d in sorted((root / "主测").glob("*")):
        if not (d / "result.json").exists():
            continue
        p = read(d / "problem.json")
        inst = Instance(p)
        rows = parse_lines(d / "rounds.jsonl")
        negatives = [r for r in rows if r.get("second") == "INFEASIBLE"]
        positives = [r for r in rows if r.get("second") in ("FEASIBLE", "OPTIMAL")]
        for row in negatives[:1] + positives:
            st, sec = pinned_original(inst, geom_key(row["geometry"]))
            if st != row["second"]:
                raise ValueError((d.name, row["round"], st, row["second"]))
            result["原模型复核"].append(
                dict(case=d.name, round=row["round"], status=st, seconds=sec)
            )
        if positives:
            candidate = read(d / "candidate.json")
            nets = [
                (a, b, k, q, list(map(tuple, path)))
                for a, b, k, q, path in candidate["nets"]
            ]
            checkdir = work / d.name
            checkdir.mkdir(exist_ok=True)
            sealed = certify_exact(p, candidate["bodies"], nets, checkdir)
            if sealed["静态检查"] != read(d / "witness.json")["静态检查"]:
                raise ValueError(d.name)
            result["重新封口"].append([d.name, sealed["静态检查"]])
    result["逐轮协议"] = {}
    from bench import CONTROL

    all_runs = list((root / "主测").glob("*/result.json")) + list(
        (root / "分档").glob("*/*/result.json")
    )
    for f in sorted(all_runs):
        d = f.parent
        result["逐轮协议"][str(d.relative_to(root))] = protocol(d)
        status = read(f)["status"]
        if d.name in CONTROL and status != "到时限":
            expected = "证出摆不出" if d.name.endswith("-1.25") else "摆出"
            if status != expected:
                raise ValueError(f"{d.name} 与已知结论相反")
    output(work / "结果.json", result)
    print(
        "枚举、四档保留、原模型钉机、重新封口、运行协议",
        *(len(x) for x in result.values()),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    base = Path.home() / "zmd-work/runs"
    ap.add_argument("--root", type=Path, default=base / "先摆后连")
    ap.add_argument("--source", type=Path, default=base / "精确块")
    a = ap.parse_args()
    audit(external_work(a.root), a.source)
