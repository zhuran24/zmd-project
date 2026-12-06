"""从持久日志重建样本池。在派生的、逐货速合法的合同上冷建原精确块。"""

import argparse
import json
from collections import Counter
from copy import deepcopy
from random import Random
from time import monotonic
from modules import SPECS, leaf
from contracts import SHAPE, normalized
from model import loads as recipe_ports

from modules import (
    Block,
    SIDES,
    batch,
    edge,
    fixed_geometry,
    key,
    output,
    read,
    record,
    rect_cells,
    solve,
    step,
    validate_contract,
    shape_counts,
    audit2d,
    parent,
)


def signature(c):
    if c["level"] == 1:
        return (1, sorted(c["size"]), c["shapes"])
    if c["level"] == 2:
        return (2, c["size"], c["specs"])
    return (3, c["size"], c["specs"], c["walls"], c["loads"])


def admitted(c, p):
    w, h = p["框"][2:]
    W, H = c["size"]
    level = c["level"]
    if level == 1:
        return ((w <= W and h <= H) or (w <= H and h <= W)) and all(
            n >= m for n, m in zip(shape_counts(p), c["shapes"])
        )
    if p["规格"] != c["specs"] or w > W or h > H:
        return False
    if level == 2:
        return True
    walls = sorted(
        [r["边"], r["起"] + 3 * i, r["矿"]] for r in p.get("墙口", []) for i in range(r["数"])
    )
    counts = Counter((r["边"], r["向"]) for r in p["过界带"])
    return walls == c["walls"] and all(
        n >= limit
        for n, limit in zip((counts[s, d] for s in SIDES for d in ("进", "出")), c["loads"])
    )


def legal(p):
    validate_contract(p)
    f = p["框"]
    cells = rect_cells(f)
    fixtures = set()
    for _, box in fixed_geometry(p):
        occ = rect_cells(box)
        if occ - cells or occ & fixtures:
            return False
        fixtures |= occ
    counts = Counter(r["边"] for r in p["过界带"])
    for d, s in enumerate(SIDES):
        slots = [edge(f, s, t) for t in range(f[3 if d % 2 else 2])]
        if counts[s] > sum(
            c not in fixtures and all(0 <= a < 70 for a in step(c, d)) for c in slots
        ):
            return False
    return True


def free_net(q, rng):
    balance = Counter()
    for name, count in q["规格"].items():
        for field, sign in (("出货", 1), ("进货", -1)):
            for tag in recipe_ports(SPECS[name][field]):
                balance[tag] += sign * count
    for r in q.get("墙口", []):
        balance[r["矿"], 20] += r["数"]
    return [
        dict(边=rng.choice(SIDES), 向="出" if n > 0 else "进", 货=item, 速=rate)
        for (item, rate), n in balance.items()
        for _ in range(abs(n))
    ]


def instance(c, q, rng):
    w, h = q["框"][2:]
    for _ in range(60):
        t = deepcopy(q)
        a, b = max(1, w - rng.randrange(3)), max(1, h - rng.randrange(3))
        if t.get("墙口"):
            b = h
        elif c["level"] == 1 and rng.randrange(2):
            a, b = b, a
        t["框"] = [0 if t.get("墙口") else 10, 12, a, b]
        if c["level"] == 1 and rng.randrange(2):
            old = rng.choice(sorted(t["规格"]))
            similar = [s for s in sorted(SPECS) if s != old and SHAPE[s] == SHAPE[old]]
            if similar:
                new = rng.choice(similar)
                if sum(t["规格"].values()) >= 6 or rng.randrange(2):
                    t["规格"][old] -= 1
                    if not t["规格"][old]:
                        del t["规格"][old]
                t["规格"][new] = t["规格"].get(new, 0) + 1
                t["过界带"] = free_net(t, rng)
        if c["level"] == 2 and rng.randrange(2):
            t["过界带"] = free_net(t, rng)
        if c["level"] in (1, 2):
            sides = list(SIDES)
            rng.shuffle(sides)
            for r in t["过界带"]:
                r["边"] = sides[SIDES.index(r["边"])]
        if t["过界带"] and (c["level"] == 3 or rng.randrange(2)):
            item = rng.choice(t["过界带"])
            s, d = rng.sample(list(SIDES), 2)
            for side, io in ((s, "进"), (d, "出")):
                t["过界带"].append(dict(边=side, 向=io, 货=item["货"], 速=item["速"]))
        if admitted(c, t) and legal(t) and t != q:
            return t
    if not admitted(c, q) or not legal(q):
        raise ValueError("割的原合同未通过独立校验")
    return deepcopy(q)


def candidates(roots):
    unique = {}
    for base in roots:
        for path in sorted(base.glob("*-wide/永久割.jsonl")):
            for row in map(json.loads, path.read_text().splitlines()):
                c = row["割"]
                if c["level"] not in (1, 2, 3):
                    continue
                receipt = read(path.parent / row["实证"] / "结果.json")
                original = read(path.parent / row["实证"] / "题目.json")
                q = row["合同"]
                if leaf.model_key(normalized(original, True)) != leaf.model_key(
                    normalized(q, True)
                ):
                    raise ValueError("精确否证的规格、尺寸、四边货速或地边与合同不合")
                if not admitted(c, q):
                    raise ValueError("来源合同未命中永久割")
                if (receipt["CP"], receipt["工作线程"]) != ("INFEASIBLE", 1):
                    raise ValueError("缺少基础精确否证")
                name = {1: "裸机身含桩", 2: "机器自由四边", 3: "匿名四边最低负荷"}[c["level"]]
                if not row["提升"] or (row["提升"][-1]["CP"], row["提升"][-1]["模型"]) != (
                    "INFEASIBLE",
                    name,
                ):
                    raise ValueError("缺少推广否证")
                unique.setdefault(key(signature(c)), (path.parent, row))
    return unique


def run(roots, dest, seed):
    rng = Random(seed)
    pool = candidates(roots)
    results = []
    sizes = {}
    for level in (1, 2, 3):
        rows = sorted(k for k, (_, r) in pool.items() if r["割"]["level"] == level)
        sizes[level] = len(rows)
        primary = [k for k in rows if pool[k][0].parent == roots[0]]
        extra = [k for k in rows if k not in primary]
        sample = rng.sample(primary, min(15, len(primary)))
        sample += rng.sample(extra, min(15 - len(sample), len(extra)))
        for digest in sample:
            folder, r = pool[digest]
            c, q = r["割"], r["合同"]
            target = instance(c, q, rng)
            if not admitted(c, target) or not legal(target):
                raise ValueError("冷题未被相应硬割命中")
            t = monotonic()
            outcomes = []
            for seconds in (8, 30, 120):
                m = Block(target, False, True)
                _, st = solve(m.m, seconds, seed)
                outcomes.append([seconds, st])
                if st != "UNKNOWN":
                    break
            row = dict(
                级=level,
                割签名=digest,
                来源=[folder.parent.name, folder.name, r["轮"]],
                主试在线=folder.parent == roots[0],
                原题=q,
                派生题=target,
                割=c,
                冷解=outcomes,
                CP=st,
                线程=1,
                秒=monotonic() - t,
            )
            record(dest / "冷解.jsonl", row)
            results.append(row)
            if st in ("OPTIMAL", "FEASIBLE"):
                raise ValueError("实测反例，停止采用该类硬割")
    out = dict(
        种子=seed,
        候选数=sizes,
        样本数=dict(Counter(r["级"] for r in results)),
        状态=dict(Counter(r["CP"] for r in results)),
        通过=len(results) == 45 and all(r["CP"] == "INFEASIBLE" for r in results),
    )
    pairs = 0
    positives = 0
    for adopted in roots[0].glob("*-*/采用.jsonl"):
        for row in map(json.loads, adopted.read_text().splitlines()):
            plan = read(adopted.parent / row["目录"] / "分法.json")
            for q in plan["叶"].values():
                positives += 1
                for _, certificate in pool.values():
                    pairs += 1
                    if admitted(certificate["割"], q):
                        raise ValueError("推广割命中独立零步验过的可行叶")
    out.update(已验图叶次=positives, 可行叶与割交叉检查数=pairs)
    output(dest / "汇总.json", out)
    return out


def render(folder, title, acc):
    from PIL import Image, ImageDraw
    from 画图 import panel, fonts

    output(folder / "用地.json", dict(占格=acc["占格"]))
    _, _, w, h = acc["框"]
    scale = 22
    img = Image.new("RGB", (w * scale + 42, h * scale + 110), "#ffffff")
    panel(ImageDraw.Draw(img), folder, 20, 14, scale, title, fonts())
    img.save(folder / "终图.png")


def audit_maps(base, dest):
    measures = []
    for case in sorted(base.glob("*-*")):
        p = case / "采用.jsonl"
        if not (case / "参数.json").is_file():
            continue
        rows = [json.loads(s) for s in p.read_text().splitlines()] if p.exists() else []
        n = int(case.name.split("-")[0])
        seen = {r["目录"] for r in rows}
        found = {
            str(f.parent.relative_to(case))
            for f in case.rglob("叶见证.json")
            if "独立复拼" not in f.parts and (f.parent / "分法.json").exists()
        }
        if found != seen:
            raise ValueError("过程图清单不合")
        for r in rows:
            ref = case / r["目录"]
            acc = audit2d.verify_stage(parent(n, *r["外框"]), ref, dest / case.name / r["目录"], 6)
            if acc != r["复核"]:
                raise ValueError("独立复拼与采用账不合")
            measures.append(dict(案=case.name, 目录=r["目录"], 结果=acc))
        if rows:
            best = read(case / "最佳.json")
            if rows[-1] != best or best["面积"] != min(r["面积"] for r in rows):
                raise ValueError("最终面积与过程账不合")
            final = dest / case.name / "终图"
            ref = case / best["目录"]
            acc = audit2d.verify_stage(parent(n, *best["外框"]), ref, final, 6)
            if acc != best["复核"]:
                raise ValueError("终图复验与采用账不合")
            render(final, case.name, acc)
    output(dest / "逐图.json", measures)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("batch")
    ap.add_argument("--pool", nargs="*", default=[])
    ap.add_argument("--name", default="独立复核")
    ap.add_argument("--seed", type=int, default=5903)
    ap.add_argument("--only", choices=("maps", "cuts", "all"), default="all")
    args = ap.parse_args()
    base = batch(args.batch)
    dest = base / batch(args.name).name
    dest.mkdir(exist_ok=False)
    if args.only != "cuts":
        audit_maps(base, dest)
    if args.only != "maps":
        ans = run([base, *map(batch, args.pool)], dest, args.seed)
        print(ans)
        raise SystemExit(0 if ans["通过"] else 1)
