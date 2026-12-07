"""从冻结的实物、合同与割库单核重建。仅在正式四案退出后运行。"""

import argparse
from collections import Counter, defaultdict
from itertools import product
from random import Random
from pathlib import Path
import sqlite3
import json
from time import monotonic
from common_u import (
    RUN,
    ITER,
    read,
    output,
    digest,
    OK,
    SIDES,
    SHAPE,
    count,
    solve,
    real_neighbours,
    pole_coords,
    body_area,
    area_account,
)
from audit_unshackled import check_map, cold, signature, validate_split
from gate import historical, positives, test
from library import profile, matches, variants, covers
from screens import free_pack, free_edge_proof, obstacles, CLASSES
from split_u import LeafAllocation, leaves, leaf_kind, base_count
from wiring import own, local, OpenPower
from physical_u import exact
from report_u import entries
from contracts import shape_counts
from pretable import inventory, table, blocked
from witnesses import keys


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def database(folder):
    with sqlite3.connect(f"file:{folder/'永久割.sqlite'}?mode=ro", uri=True) as db:
        return {
            i: tuple(json.loads(x) for x in (r, e, s))
            for i, r, e, s in db.execute(
                "SELECT id,rule,evidence,source FROM cuts ORDER BY id"
            )
        }


def verify_table(folder):
    frozen = read(folder / "混装包络证明.json")
    require(frozen == read(RUN / "混装包络证明.json"), "冻结表不同")
    require(set(table()) == set(inventory()) and len(table()) == 83, "库存域不同")
    from pretable import minimum_edges
    from split_u import geometry_clauses
    import numpy as np

    widths = np.arange(1, 71)[:, None]
    heights = np.arange(1, 71)[None, :]
    compiled = geometry_clauses((6, 6, 6))
    cross = Counter()
    boundaries = []
    for shape, row in table().items():
        high = set(map(tuple, row["impossible"]))
        low = set(map(tuple, row["feasible"]))
        for w, h in product(range(1, 71), repeat=2):
            require(
                any(w <= a and h <= b for a, b in high)
                != any(w >= a and h >= b for a, b in low),
                "两侧前沿未闭合",
            )
        body = sum(a * n for a, n in zip((9, 25, 24), shape))
        actual = widths * heights < body
        for minimum, w, h in compiled:
            if all(a <= b for a, b in zip(minimum, shape)):
                actual[:w, :h] = True
        expected = np.zeros((70, 70), dtype=bool)
        for w, h in high:
            require(
                minimum_edges(w, h, shape)["status"] == "INFEASIBLE",
                "冷枚举未重现混装极大不可行框",
            )
            expected[:w, :h] = True
        require(np.array_equal(expected, actual), "编译到二级的子句与预表不等价")
        # Recheck parent-specific minimum cardinalities, including inventories
        # containing only the shapes that this leaf actually owns.
        for minimum_count in range(1, sum(shape) + 1):
            actual = widths * heights < body
            for minimum, w, h in geometry_clauses(shape, minimum_count):
                actual[:w, :h] = True
            require(np.array_equal(expected, actual), "总台数滤割破坏库存包络")
        for qr in row["queries"]:
            w, h = qr["w"], qr["h"]
            if qr["status"] == "INFEASIBLE":
                require(blocked(shape, w, h), "原始反例与前沿不符")
                continue
            poses = qr["poses"]
            require(
                Counter(p[0] for p in poses)
                == Counter({t: n for t, n in enumerate(shape) if n}),
                "库存错误",
            )
            bodies = set()
            ins, outs = Counter(), Counter()
            for t, x, y, d, si, sj, so in poses:
                a, b = ((3, 3), (5, 5), (6, 4))[t]
                span = a
                if d % 2:
                    a, b = b, a
                cells = {(X, Y) for X in range(x, x + a) for Y in range(y, y + b)}
                require(
                    0 <= x <= w - a and 0 <= y <= h - b and not cells & bodies,
                    "机身放置越界或重叠",
                )
                bodies |= cells
                inputs = [si, sj] if t == 2 else [si]
                require(
                    len(set(inputs)) == len(inputs)
                    and all(0 <= s < span for s in [*inputs, so]),
                    "端口槽号不合",
                )
                for side, slot, incoming in [((d + 2) % 4, s, True) for s in inputs] + [
                    (d, so, False)
                ]:
                    cell = (
                        (x + slot, y - 1),
                        (x + a, y + slot),
                        (x + slot, y + b),
                        (x - 1, y + slot),
                    )[side]
                    if incoming:
                        require(0 <= cell[0] < w and 0 <= cell[1] < h, "进口落脚越界")
                    (ins if incoming else outs)[cell, side % 2] += 1
            require(
                all(c not in bodies for c, _ in ins.keys() | outs.keys())
                and max(ins.values(), default=0) <= 2
                and max(outs.values(), default=0) <= 1,
                "匿名端口冲突",
            )
        # An independent CP-SAT encoding checks both polarities for every inventory.
        roles = [
            shape[t] if (ni, no) == ((2 if t == 2 else 1), 1) else 0
            for t, ni, no in CLASSES
        ]
        for boundary, positive in ((high, False), (low, True)):
            for w, h in sorted(boundary):
                if w > h:
                    continue
                attempts = decide(
                    lambda sec: free_edge_proof(w, h, roles, [0] * 8, (), True, sec),
                    (0.35, 2, 12),
                )
                st = attempts[-1]["status"]
                require(
                    st == "UNKNOWN" or (st in OK) == positive,
                    "独立区间模型与穷举相矛盾",
                )
                boundaries.append(
                    dict(shape=shape, size=[w, h], positive=positive, attempts=attempts)
                )
                cross[f"{'可行' if positive else '不可行'}-{st}"] += 1 + (w != h)
        output(folder / "逐界区间复证.json", boundaries)
    return dict(
        inventories=83,
        domain=83 * 70 * 70,
        compiled_clauses=len(compiled),
        negative=sum(len(r["impossible"]) for r in table().values()),
        positive=sum(len(r["feasible"]) for r in table().values()),
        independent=dict(cross),
    )


def decide(ask, limits=(5, 20, 90)):
    results = []
    for limit in limits:
        start = monotonic()
        status = ask(limit)
        results.append(dict(limit=limit, status=status, seconds=monotonic() - start))
        if status != "UNKNOWN":
            break
    return results


def proof_status(q, r, seconds):
    w, h = r["w"] or 70, r["h"] or 70
    if r["level"] == 1:
        return free_pack(w, h, r["shapes"], obstacles(q), seconds)
    if r["level"] == 2:
        return free_edge_proof(
            w, h, r["roles"], r["loads"], obstacles(q), r["double"], seconds
        )
    if r["level"] == 3:
        return own(q, seconds)
    model = OpenPower(local(q), False, direct=True)
    return solve(model.m, monotonic() + seconds, 1009, 1, True)[1]


def cold_leaves(folder, db):
    by_level = defaultdict(list)
    unique = set()
    for k, (r, _, _) in db.items():
        key = min(digest(v) for v in variants(r))
        if key not in unique:
            by_level[r["level"]].append(k)
            unique.add(key)
    rng = Random(317)
    sample = [rng.choice(keys) for level, keys in sorted(by_level.items())]
    rest = sorted(set(k for group in by_level.values() for k in group) - set(sample))
    sample += rng.sample(rest, min(len(rest), 25 - len(sample)))
    result = []
    for k in sample:
        r, _, src = db[k]
        require(covers(r, src["q"]), "新割未覆盖来源")
        results = dict(
            guard=decide(lambda sec: proof_status(src["q"], r, sec)),
            outside=decide(lambda sec: cold(src, True, sec)),
            free=decide(lambda sec: cold(src, False, sec)),
        )
        result.append(dict(id=k, level=r["level"], source=src["path"], **results))
        output(folder / "抽样冷核.json", result)
    return result


def macro_audit(folder, db, truth):
    output_rows = []
    for f in sorted(folder.glob("*/永久大区割.jsonl")):
        for event in entries(f):
            c = event["cut"]
            q = c["q"]
            tests = {}
            if c["kind"] == "pack":
                tests["pack"] = decide(lambda sec: proof_status(q, c["rule"], sec))
                hits = []
                for key, contract in truth.items():
                    actual = profile(contract)
                    rule = c["rule"]
                    if not any(rule["fixture"].values()):
                        # A bare-body macro cut also applies if the target has more obstacles.
                        actual["fixture"] = rule["fixture"]
                    if any(matches(v, actual) for v in variants(rule)):
                        hits.append(key)
            else:
                hits = [key for key, p in truth.items() if signature(q) == signature(p)]
                expected = {
                    f"{m}/{method}"
                    for m in range(base_count(q), base_count(q) + 1 + (count(q) >= 12))
                    for method in ("A1", "A2", "A1转", "A2转")
                }
                require(set(c["evidence"]) == expected, "大区拓扑证明域缺项")
                for name, e in c["evidence"].items():
                    joint = LeafAllocation(
                        q,
                        c["segments"],
                        e["m"],
                        e["method"],
                        [db[i][0] for i in e["ids"]],
                    )
                    tests[name] = decide(
                        lambda sec: solve(joint.m, monotonic() + sec, 1009, 1, True)[1]
                    )
            output_rows.append(
                dict(
                    id=digest(c),
                    case=f.parent.name,
                    turn=event["turn"],
                    kind=c["kind"],
                    tests=tests,
                    positive_hits=hits,
                )
            )
    output(folder / "大区冷核.json", output_rows)
    return output_rows


def audit_maps(folder):
    maps = []
    suppliers = defaultdict(set)
    loans = []
    controls = {}
    for f in sorted([*folder.rglob("sealed.json"), *folder.rglob("封口.json")]):
        q, seen, info = check_map(f)
        maps.append(info)
        turn = next(
            (p for p in f.parents if p.name.startswith("内") and p.name[1:].isdigit()),
            None,
        )
        if turn:
            frame = tuple(q["框"])
            for pole in pole_coords(seen):
                suppliers[turn, pole].add(frame)
            for p in seen.get("现有桩", []):
                loans.append((turn, tuple(p), frame))
        if info["donated"]:
            seg = read(f.with_name("合同.json"))["segments"]
            key = keys(q, seg)[0]
            if key not in controls:
                _, r = exact(q, seg, "self", monotonic() + 5, 317)
                controls[key] = dict(source=info["path"], cold=r)
    for turn, p, q in loans:
        require(
            any(real_neighbours(q, v) for v in suppliers[turn, p]), "同内轮缺借桩供方"
        )
    mapped = {(RUN / r["path"]).parent for r in maps}
    require(
        all(
            f.parent in mapped
            for name in ("施工.json", "见证.json")
            for f in folder.rglob(name)
        ),
        "实物漏验",
    )
    output(folder / "验图.json", maps)
    output(folder / "借桩归因.json", controls)
    return maps, controls


def translation_replay(folder, maps):
    """Cold transfer of actual production manufacturing witnesses, outside the search."""
    import zlib
    from tempfile import TemporaryDirectory
    from witnesses import Witnesses

    ran = []
    used = set()
    with sqlite3.connect(
        f"file:{folder/'叶见证.sqlite'}?mode=ro", uri=True
    ) as original, TemporaryDirectory(dir=RUN / "临时") as tmp:
        tmp = Path(tmp)
        cache = Witnesses(tmp)
        for row in maps:
            if row["bare"] or row["donated"] or not row["machines"]:
                continue
            src = (RUN / row["path"]).parent
            data = read(src / "合同.json")
            q, seg = data["q"], data["segments"]
            key, rel = keys(q, seg)
            if not rel or rel in used:
                continue
            record = original.execute(
                "SELECT payload FROM witnesses WHERE exact=? AND used='[]' LIMIT 1",
                (key,),
            ).fetchone()
            if not record:
                continue
            old, cand, seen, sealed = json.loads(zlib.decompress(record[0]))
            origin = tmp / str(len(ran)) / "原"
            output(origin / "sealed.json", sealed)
            cache.save(old, seg, cand, seen, origin)
            x, y, w, h = q["框"]
            X, Y = (70 - w) // 2, (70 - h) // 2
            if (x, y) == (X, Y):
                X += 1
            if min(X, Y, 70 - X - w, 70 - Y - h) < 6:
                continue
            target = dict(q, 框=[X, Y, w, h])
            dest = origin.parent / "平移"
            result, rec = cache.fetch(target, seg, [], [], dest)
            require(result and rec["status"] == "relative", "制造叶平移复验失败")
            check_map(dest / "sealed.json")
            used.add(rel)
            ran.append(
                dict(
                    source=row["path"],
                    machines=count(q),
                    size=[w, h],
                    offset=[X - x, Y - y],
                    seconds=rec["seconds"],
                )
            )
            if len(ran) == 5:
                break
        cache.db.close()
    output(folder / "平移复验.json", ran)
    return ran


def audit_splits(folder):
    stats = Counter()
    from common_u import HERE

    intervals = []
    fingerprints = set()
    for f in folder.glob("*/参数.json"):
        p = read(f)
        fingerprints.add(digest(p["sources"]))
        require(
            all(digest((HERE / k).read_text()) == v for k, v in p["sources"].items()),
            "起跑求解源码指纹变化",
        )
        require(len(p["cpus"]) == p["workers"] == 3, "单案席数错误")
        intervals.append(
            (
                f.stat().st_mtime_ns,
                (f.parent / "结果.json").stat().st_mtime_ns,
                set(p["cpus"]),
            )
        )
        for first in f.parent.glob("轮*/一级.json"):
            parent = read(first)
            validate_split(parent["parent"], [], parent)
            for j in first.parent.glob("区*/内循环.jsonl"):
                i = int(j.parent.name[1:])
                q = parent["blocks"][i]
                for row in entries(j):
                    require("shadow" not in row, "在线对照进入限时")
                    if row["relaxed"] is not None:
                        require(row["quick"] == "INFEASIBLE", "错误触发降底线")
                    if "checks" not in row:
                        continue
                    require(
                        not any(
                            a.get("check") for c in row["checks"] for a in c["asked"]
                        ),
                        "在线自供对照",
                    )
                    if row["live_hits"] or any(
                        "INFEASIBLE" in v for v in row["screens"]
                    ):
                        require(not row["checks"], "快筛否证后仍精问")
                    if row["join"] is not None:
                        require(row["join_budget"] >= 15, "叶齐对口余时不足")
                    plan = read(j.parent / f'内{row["turn"]:02}' / "分法.json")
                    validate_split(q, parent["segments"][i], plan, 7)
                    n = count(q)
                    expected = max(
                        2,
                        (n + 5) // 6,
                        1 + (n + 3) // 6 if "核心" in q and n > 2 else 0,
                    )
                    expected += int("空地" in q) + int(n >= 12 and row["turn"] % 4 == 3)
                    require(
                        len(plan["blocks"]) == expected
                        and len(plan["knives"]) == expected - 1,
                        "二级叶数不合",
                    )
                    for leaf in plan["blocks"]:
                        kind = leaf_kind(leaf)
                        if kind in ("核心", "制造"):
                            w, h = leaf["框"][2:]
                            free = (
                                w * h
                                - body_area(leaf)
                                - area_account(leaf)["固定及预留"]
                                - len(leaf["过界带"])
                                - sum(v["数"] for v in leaf.get("墙口", []))
                            )
                            require(
                                free > 0 and 100 * free >= plan["floor"] * w * h,
                                "净余低于交付值或制造叶零净余",
                            )
                    require(
                        row["relaxed"] is not None
                        or plan["floor"] >= row["floor_limit"],
                        "首问绕过健康底线",
                    )
                    stats["plans"] += 1
    require(len(fingerprints) == 1 and len(intervals) == 4, "四案未用同一版本")
    peak = 0
    for tick, _, _ in intervals:
        active = [s for a, b, s in intervals if a <= tick <= b]
        require(
            len(set.union(*active)) == sum(map(len, active)) <= 12, "活跃席位超额或重叠"
        )
        peak = max(peak, sum(map(len, active)))
    return dict(stats, peak=peak)


def frozen(db):
    old = RUN.with_name("分块迭代-松绑两级")
    prior = {
        signature(row["rule"]["q"])
        for f in (old / "修后全时").glob("*/永久叶割.jsonl")
        for row in entries(f)
    }
    guards = [v for r, _, _ in db.values() for v in variants(r)]
    totals = Counter()
    for path in (old / "定法A六台-同口径").glob("*/参数.json"):
        seen = False
        for top in entries(path.with_name("外循环.jsonl")):
            rd = path.parent / f'轮{top["turn"]:04}'
            for j in sorted(rd.glob("区*/内循环.jsonl")):
                for row in entries(j):
                    f = j.parent / f'内{row["turn"]:02}' / "分法.json"
                    if not f.exists():
                        continue
                    for q in read(f)["blocks"]:
                        p = profile(q)
                        envelope = blocked(shape_counts(q), p["w"], p["h"])
                        cut = any(matches(r, p) for r in guards)
                        for group in (["all", "guarded"] if seen else ["all"]):
                            totals[group + "_n"] += 1
                            totals[group + "_old"] += signature(q) in prior
                            totals[group + "_table"] += envelope
                            totals[group + "_wide"] += cut
                            totals[group + "_either"] += cut or envelope
                    seen |= any(
                        a["mode"] == "free" and a["status"] == "INFEASIBLE"
                        for c in row.get("checks", [])
                        for a in c["asked"]
                    )
    return dict(totals)


def check_replay(parent, outer, candidate, i, rule):
    from common_u import labels

    a = LeafAllocation(parent, outer, len(candidate["blocks"]), candidate["topology"])
    for v, n in zip(a.layout.cuts, candidate["knives"], strict=True):
        a.m.add(v == n)
    q = candidate["blocks"][i]
    for k, v in a.counts[i].items():
        a.m.add(v == q["规格"].get(k, 0))
    needed = labels(q)
    for (tag, d, io), vs in a.ports[i].items():
        a.m.add(sum(vs) == needed.pop((SIDES[d], io, *tag), 0))
    require(not needed, "重建候选失去货速")

    def ask():
        return decide(
            lambda sec: solve(a.m, monotonic() + sec, 1009, 1, True)[1], (3, 15)
        )[-1]["status"]

    before = ask()
    a.install_rules([rule])
    return [before, ask()]


def replay(folder, db):
    counts = Counter()
    hits = []
    verified = {}
    for j in sorted(folder.glob("*/轮*/区*/内循环.jsonl")):
        plan = read(j.parents[1] / "一级.json")
        i = int(j.parent.name[1:])
        for row in entries(j):
            ids = row["installed"]
            if not ids:
                continue
            # Cold single-worker control. Retain the historical time-of-install snapshot.
            joint = LeafAllocation(
                plan["blocks"][i],
                plan["segments"][i],
                row["m"],
                row["method"],
                (),
                row["local_rules"],
            )
            from split_u import retain_witnesses

            retain_witnesses(joint, row["retained"])
            joint.floor.proto.domain[0] = row["floor_limit"]
            solver, st = solve(joint.m, monotonic() + 0.35, row["seed"], 1, True)
            counts[st] += 1
            if st not in OK:
                continue
            try:
                candidate = joint.plan(solver)
            except ValueError as exc:
                if "去环" in str(exc) or "走廊最低流量" in str(exc):
                    continue
                raise
            counts["candidates"] += len(candidate["blocks"])
            for leaf, q in enumerate(candidate["blocks"]):
                p = profile(q)
                matching = [
                    k for k in ids if any(matches(v, p) for v in variants(db[k][0]))
                ]
                if matching:
                    key = digest(
                        [
                            plan["blocks"][i],
                            plan["segments"][i],
                            candidate["topology"],
                            candidate["knives"],
                            leaf,
                            q,
                            matching[0],
                        ]
                    )
                    if key not in verified:
                        verified[key] = check_replay(
                            plan["blocks"][i],
                            plan["segments"][i],
                            candidate,
                            leaf,
                            db[matching[0]][0],
                        )
                    hits.append(
                        dict(
                            source=str(j.relative_to(folder)),
                            turn=row["turn"],
                            leaf=leaf,
                            contract=q,
                            ids=matching,
                            verification=key,
                        )
                    )
    return dict(counts=dict(counts), hits=hits, verified=verified)


def audit_whole(folder, maps):
    verified = {r["path"] for r in maps}
    outcomes = {}
    for f in sorted(folder.glob("*/参数.json")):
        case = f.parent
        settings = read(f)
        base = settings["题目"]
        result = read(case / "结果.json")["successes"]
        squeezed = {r["width"]: r["passed"] for r in entries(case / "缩框.jsonl")}
        proofs = []
        for index, entry in enumerate(result):
            dest = RUN / entry["path"]
            require(
                str((dest / "封口.json").relative_to(RUN)) in verified,
                "成功列缺整图零步证据",
            )
            q = read(dest / "合同.json")
            require(
                q["框"][2:] == [entry["width"], entry["height"]]
                and q["规格"] == base["规格"],
                "整图框或库存不合",
            )
            if "核心" not in base:
                require(
                    entry["width"] == 36 - index and entry["height"] == 36,
                    "缩框列不连续",
                )
                if entry["width"] > 29:
                    require(entry["width"] - 1 in squeezed, "成功后未尝试下一列挤空格")
            proof = dict(width=entry["width"], area=entry["area"], path=entry["path"])
            if "核心" in base:
                proof["dynamic"] = read(dest / "满仓恢复.json")
            proofs.append(proof)
        outcomes[case.name] = dict(columns=proofs, squeeze=squeezed)
    return outcomes


def audit(folder):
    require(
        all(
            (folder / k / "结果.json").is_file()
            for k in ("44-2", "44-3", "219-6", "219-8")
        ),
        "四档未齐",
    )
    db = database(folder)
    envelope = verify_table(folder)
    output(folder / "包络独验.json", envelope)
    maps, controls = audit_maps(folder)
    transfers = translation_replay(folder, maps)
    whole = audit_whole(folder, maps)
    old, new = historical(), positives(folder)
    rules = [r for r, _, _ in db.values()]
    archive = RUN.with_name("分块迭代-消融宽割") / "四档同口径"
    archived = database(archive)
    retired = Counter()
    for rule, _, source in archived.values():
        if rule["level"] == 1 or (rule["level"] == 2 and not any(rule["loads"])):
            k = f'L{rule["level"]}'
            q = source["q"]
            retired[k + "_total"] += 1
            retired[k + "_blocked"] += blocked(shape_counts(q), *q["框"][2:])
    old_guards = [r for r, _, _ in archived.values()] + [
        read(archive / "L3同源复核.json")["rule"]
    ]
    guards = list({digest(r): r for r in [*old_guards, *rules]}.values())
    pos = dict(old=test(old, guards), new=test(new, guards), unique=len(old | new))
    output(folder / "正例复核.json", pos)
    splits = audit_splits(folder)
    samples = cold_leaves(folder, db)
    macro = macro_audit(folder, db, old | new)
    feedback = replay(folder, db)
    hist = frozen(db)
    output(folder / "命中复核.json", dict(offline=feedback, historical=hist))
    res = dict(
        envelope=envelope,
        maps=len(maps),
        independent_transfers=len(transfers),
        whole=whole,
        joined=sum(r["bare"] for r in maps),
        loans=sum(bool(r["donated"]) for r in maps),
        attribution=dict(Counter(r["cold"]["status"] for r in controls.values())),
        positives=pos,
        levels=dict(Counter(r["level"] for r in rules)),
        splits=splits,
        sample=len(samples),
        cold=sum(
            all(
                t[k][-1]["status"] == "INFEASIBLE" for k in ("guard", "outside", "free")
            )
            for t in samples
        ),
        macro=len(macro),
        macro_pass=sum(
            not r["positive_hits"]
            and all(v[-1]["status"] == "INFEASIBLE" for v in r["tests"].values())
            for r in macro
        ),
        historical=hist,
        historical_geometry=dict(retired),
        offline=dict(
            feedback["counts"],
            hits=len(feedback["hits"]),
            verified=dict(
                Counter("/".join(pair) for pair in feedback["verified"].values())
            ),
        ),
    )
    output(folder / "独立复核.json", res)
    from metrics import summarize

    summarize(folder)
    require(not pos["old"]["failures"] and not pos["new"]["failures"], "正例误杀")
    require(res["cold"] == len(samples) >= 25, "抽样数或冷核不合")
    require(
        all(
            a != "INFEASIBLE" and b not in OK for a, b in feedback["verified"].values()
        ),
        "离线候选的加割前后状态矛盾",
    )
    require(res["macro_pass"] == len(macro), "大区割冷核不合")
    print(json.dumps(res, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("batch")
    args = parser.parse_args()
    require(
        Path(args.batch).name == args.batch and args.batch not in (".", "..", ""),
        "批次名须为一层",
    )
    audit(RUN / args.batch)
