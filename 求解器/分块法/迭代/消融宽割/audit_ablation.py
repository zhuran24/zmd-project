"""从落盘合同、静态实物及事务库独立重算，不使用搜索进程的统计计数器。"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from random import Random
import subprocess, sys
import sqlite3
from time import monotonic
from common_u import (
    RUN,
    SIDES,
    SHAPE,
    cp,
    solve,
    read,
    output,
    digest,
    count,
    body_area,
    area_account,
)
from audit_unshackled import check_map, cold, signature, validate_split
from gate import positives, test
from library import covers, profile, variants, matches
from screens import free_pack, free_edge_proof, obstacles
from wiring import own, local, OpenPower, transit
from split_u import LeafAllocation
from report_u import entries, ranking, state_total

OLD = RUN.with_name("分块迭代-松绑两级")
BASE = OLD / "定法A六台-同口径"
SEED = 317


def ensure(value, message):
    if not value:
        raise ValueError(message)


def database(folder):
    with sqlite3.connect(f"file:{folder/'永久割.sqlite'}?mode=ro", uri=True) as db:
        return {
            i: tuple(json.loads(v) for v in (r, e, s))
            for i, r, e, s in db.execute(
                "SELECT id,rule,evidence,source FROM cuts ORDER BY id"
            )
        }


def proof_status(q, r, seconds):
    w, h = r["w"] or 70, r["h"] or 70
    if r["level"] == 1:
        return free_pack(w, h, r["shapes"], obstacles(q), seconds, False)
    if r["level"] == 2:
        return free_edge_proof(
            w, h, r["roles"], r["loads"], obstacles(q), r["double"], seconds
        )
    if r["level"] == 3:
        return own(q, seconds)
    model = OpenPower(local(q), False, direct=True)
    return solve(model.m, monotonic() + seconds, 1009, 1, first=True)[1]


def first_decision(ask, limits=(5, 20, 90)):
    history = []
    for sec in limits:
        start = monotonic()
        status = ask(sec)
        history.append(dict(limit=sec, status=status, seconds=monotonic() - start))
        if status != "UNKNOWN":
            break
    return history


def verify_cold(ident, db):
    rule, ev, source = db[ident]
    q = source["q"]
    ensure(covers(rule, q), "割未覆盖证据源")
    check = dict(id=ident, level=rule["level"], source=source["path"])
    for outside, field in ((True, "outside"), (False, "free")):
        check[field] = first_decision(lambda sec: cold(source, outside, sec))
    check["guard"] = first_decision(lambda sec: proof_status(q, rule, sec))
    return check


def additional_wiring_check(db, truth):
    """Independently ask L3 on an actual proven leaf if production never learned L3.
    This evidence stays outside the formal database and contributes zero search hits.
    """
    from screens import fixture

    candidates = sorted(i for i, (_, _, source) in db.items() if transit(source["q"]))
    Random(SEED).shuffle(candidates)
    trials = []
    for ident in candidates[:40]:
        source = db[ident][2]
        q = source["q"]
        st = own(q, 1.2)
        trials.append([ident, st])
        if st != "INFEASIBLE":
            continue
        r = dict(
            level=3, w=q["框"][2], h=q["框"][3], fixture=fixture(q), specs=q["规格"]
        )
        k = digest(r)
        failures = [key for key, z in truth.items() if covers(r, z)]
        check = verify_cold(k, {k: (r, [], source)})
        return dict(
            trials=trials, origin=ident, rule=r, positive_hits=failures, cold=check
        )
    return dict(trials=trials)


def macro_options(q):
    from problem import core_options, core_bound

    return (
        [(option, core_bound(q, option)) for option in core_options(q)]
        if "核心" in q
        else []
    )


def cold_macro(c, outside):
    from common_u import Block
    from audit_unshackled import UnlimitedPower

    q = c["q"]
    model = (
        Block(q, False, direct=True, outside=True)
        if outside
        else UnlimitedPower(dict(q, 允许新桩=False), False, direct=True)
    )
    if outside:
        ensure(model.outside, "无原生外桩")
        for r in c["segments"]:
            side = SIDES.index(r["side"])
            tag = model.tags[r["item"], r["rate"]]
            slots = set(r["slots"])
            vs = [
                v
                for _, cell, d, io, t, v in model.pins
                if (d, io, t) == (side, r["io"], tag)
                and cell[d % 2] - q["框"][d % 2] in slots
            ]
            model.m.add(sum(vs) == r["n"])
    # Independent physical cut-set bound from the common simulator geometry:
    # a 1- or 2-cell strip cannot hold a consuming machine. Ore must leave via
    # a permitted face export or through either end, at most 20 per cut edge.
    # The uniform proof is independent of all tree decisions and learned leaf clauses.
    for (option, reason), flag in zip(
        macro_options(q), model.core_choices, strict=True
    ):
        if reason:
            model.m.add(flag == 0)
    return solve(model.m, monotonic() + 90, 1009, 1, True)[1]


def macro_physics(c, outside):
    # Isolate the large single-worker model so allocation failure has an explicit audit result.
    worker = [
        sys.executable,
        "-B",
        str(Path(__file__).resolve()),
        "--physical-worker",
        "outside" if outside else "free",
    ]
    begin = monotonic()
    try:
        cp_result = subprocess.run(
            worker,
            input=json.dumps(c, ensure_ascii=False),
            text=True,
            capture_output=True,
            timeout=210,
        )
    except subprocess.TimeoutExpired:
        status = "UNKNOWN (建模与求解墙钟到期)"
    else:
        status = (
            cp_result.stdout.strip()
            if cp_result.returncode == 0
            else f"进程退出 {cp_result.returncode}: {cp_result.stderr[-240:]}"
        )
    return [dict(limit=90, status=status, seconds=monotonic() - begin)]


def tree_or_pack(c, db):
    """切树结论在四种搜索拓扑内检验；裸物理模型的独立结论另记。"""
    q = c["q"]
    result = {"core_flow_bounds": macro_options(q)}
    if c["kind"] == "trees":
        result["trees"] = {}
        from math import ceil

        n = max(2, ceil(2 * count(q) / 11))
        if "核心" in q:
            n = max(n, 1 + ceil((count(q) - 2) / 6))
        for method, e in c["evidence"].items():
            joint = LeafAllocation(
                q, c["segments"], n, method, [db[i][0] for i in e["ids"]]
            )
            result["trees"][method] = first_decision(
                lambda sec: solve(joint.m, monotonic() + sec, 1009, 1, first=True)[1]
            )
    else:
        result["pack"] = first_decision(lambda sec: proof_status(q, c["rule"], sec))
    # A topology-domain contradiction has no logical implication for free unpartitioned wiring.
    for outside, field in ((True, "outside"), (False, "free")):
        result[field] = macro_physics(c, outside)
    return result


def test_installed(parent, outer, plan, i, r):
    a = LeafAllocation(parent, outer, len(plan["blocks"]), plan["topology"])
    q = plan["blocks"][i]
    for z, n in zip(a.layout.cuts, plan["knives"], strict=True):
        a.m.add(z == n)
    for k, z in a.counts[i].items():
        a.m.add(z == q["规格"].get(k, 0))
    from common_u import labels

    need = labels(q)
    for (tag, d, io), vals in a.ports[i].items():
        a.m.add(sum(vals) == need.pop((SIDES[d], io, *tag), 0))
    ensure(not need, "二级无法表示已发合同的口")
    before = first_decision(
        lambda sec: solve(a.m, monotonic() + sec, 1009, 1, True)[1], (3, 15)
    )
    a.install_rules([r])
    after = first_decision(
        lambda sec: solve(a.m, monotonic() + sec, 1009, 1, True)[1], (3, 15)
    )
    return [before[-1]["status"], after[-1]["status"]]


def feedback(folder, db):
    counts = Counter()
    hits = []
    replays = {}
    for path in sorted(folder.glob("*/轮*/区*/内循环.jsonl")):
        parent = read(path.parents[1] / "一级.json")
        region = int(path.parent.name[1:])
        for row in entries(path):
            ids = row["installed"]
            turn = row["turn"]
            planfile = path.parent / f"内{turn:02}" / "分法.json"
            if ids and planfile.exists():
                counts["guarded_plans"] += 1
                counts["guarded_leaves"] += len(read(planfile)["blocks"])
            for kind, plan in (
                ("shadow", row.get("shadow")),
                ("live", read(planfile) if planfile.exists() else None),
            ):
                if not plan:
                    continue
                ledger = defaultdict(list)
                if kind == "shadow":
                    counts["shadow_plans"] += 1
                    counts["shadow_leaves"] += len(plan["blocks"])
                    for i, q in enumerate(plan["blocks"]):
                        p = profile(q)
                        ledger[i] = [
                            k
                            for k in ids
                            if any(matches(v, p) for v in variants(db[k][0]))
                        ]
                else:
                    for i, k in row.get("live_hits", []):
                        ledger[i].append(k)
                    installed = [
                        k
                        for i, q in enumerate(plan["blocks"])
                        for k in ids
                        if covers(db[k][0], q)
                    ]
                    ensure(
                        all(any(k in v for v in ledger.values()) for k in installed),
                        "已生效割覆盖分法却未回切",
                    )
                for i, matching in ledger.items():
                    if not matching:
                        continue
                    q = plan["blocks"][i]
                    counts[kind + "_hits"] += 1
                    crosspos = crossround = crossregion = crosscase = False
                    target = planfile.parent.relative_to(folder)
                    for k in matching:
                        source = db[k][2]
                        src = Path(source["path"]).relative_to(folder.name)
                        crosspos |= q["框"][:2] != source["q"]["框"][:2]
                        crosscase |= src.parts[0] != target.parts[0]
                        crossround |= (
                            src.parts[:2] != target.parts[:2]
                            and src.parts[0] == target.parts[0]
                        )
                        crossregion |= (
                            src.parts[:2] == target.parts[:2]
                            and src.parts[2] != target.parts[2]
                        )
                    for field, value in dict(
                        cross_position=crosspos,
                        cross_outer=crossround,
                        same_outer_other_region=crossregion,
                        cross_case=crosscase,
                    ).items():
                        counts[kind + "_" + field] += int(value)
                    key = digest(
                        [
                            signature(q),
                            matching[0],
                            parent["blocks"][region],
                            plan["knives"],
                            plan["topology"],
                            i,
                        ]
                    )
                    if key not in replays:
                        replays[key] = test_installed(
                            parent["blocks"][region],
                            parent["segments"][region],
                            plan,
                            i,
                            db[matching[0]][0],
                        )
                    hits.append(
                        dict(
                            kind=kind,
                            target=str(target),
                            i=i,
                            rules=matching,
                            verification=key,
                        )
                    )
    return dict(counts=dict(counts), events=hits, cp_replays=replays)


def frozen(db):
    olddb = defaultdict(set)
    for f in (OLD / "修后全时").glob("*/永久叶割.jsonl"):
        for row in entries(f):
            olddb[f.parent.name].add(signature(row["rule"]["q"]))
    previous = set.union(*olddb.values())
    totals = Counter()
    for case in BASE.glob("*/参数.json"):
        seen = set()
        for top in entries(case.with_name("外循环.jsonl")):
            rd = case.parent / f'轮{top["turn"]:04}'
            for region in sorted(rd.glob("区*")):
                for row in entries(region / "内循环.jsonl"):
                    f = region / f'内{row["turn"]:02}' / "分法.json"
                    if not f.exists():
                        continue
                    qs = read(f)["blocks"]
                    for q in qs:
                        p = profile(q)
                        new = any(
                            matches(v, p)
                            for r, _, _ in db.values()
                            for v in variants(r)
                        )
                        prior = signature(q) in previous
                        for group in (["all", "guarded"] if seen else ["all"]):
                            totals[group + "_n"] += 1
                            totals[group + "_old"] += int(prior)
                            totals[group + "_wide"] += int(new)
                    for c in row.get("checks", []):
                        if any(
                            z["mode"] == "free" and z["status"] == "INFEASIBLE"
                            for z in c["asked"]
                        ):
                            seen.add(signature(qs[c["i"]]))
    return dict(totals, old_rules=len(previous))


def audit(folder, resume=False):
    frozen_envelopes = folder / "包络证明.json"
    if frozen_envelopes.exists():
        import split_u
        from functools import lru_cache

        records = read(frozen_envelopes)

        @lru_cache(None)
        def frozen_steps(t, n):
            return [
                (r["w"], r["h"])
                for r in records
                if r["t"] == t and r["n"] == n and r["status"] == "INFEASIBLE"
            ]

        split_u.envelopes = frozen_steps
    db = database(folder)
    maps = []
    for name in ("sealed.json", "封口.json"):
        for f in sorted(folder.rglob(name)):
            maps.append(check_map(f)[2])
    mapped = {str((RUN / r["path"]).parent) for r in maps}
    for name in ("见证.json", "施工.json"):
        ensure(
            all(str(f.parent) in mapped for f in folder.rglob(name)), "实物缺少独立零步"
        )
    from common_u import pole_coords, real_neighbours

    suppliers = defaultdict(set)
    loans = []
    for line in maps:
        dest = (RUN / line["path"]).parent
        turn = next(
            (
                f
                for f in dest.parents
                if f.name.startswith("内") and f.name[1:].isdigit()
            ),
            None,
        )
        if turn is None:
            continue
        seen = read(dest / "见证.json")
        contract = read(dest / "合同.json")
        box = tuple(contract.get("q", contract)["框"])
        for pole in pole_coords(seen):
            suppliers[turn, pole].add(box)
        loans.extend((turn, tuple(p), box) for p in seen.get("现有桩", []))
    for turn, p, box in loans:
        ensure(
            any(real_neighbours(box, other) for other in suppliers[turn, p]),
            "受方封口图缺本内轮相邻供方",
        )
    output(folder / "验图.json", maps)
    old, new = positives(OLD), positives(folder)
    ensure(len(old) == 737, "旧正例基数变化")
    rules = [r for r, _, _ in db.values()]
    pos = dict(
        old=test(old, rules), new=test(new, rules), unique=len(set(old) | set(new))
    )
    output(folder / "正例复核.json", pos)
    rng = Random(SEED)
    levels = defaultdict(list)
    for k, (r, _, _) in db.items():
        levels[r["level"]].append(k)
    semantic = {}
    for k, (r, _, _) in db.items():
        semantic.setdefault(min(digest(v) for v in variants(r)), k)
    unique = set(semantic.values())
    sample = [
        rng.choice(sorted(set(keys) & unique)) for lv, keys in sorted(levels.items())
    ]
    sample += rng.sample(
        sorted(unique - set(sample)), min(25, len(unique)) - len(sample)
    )
    tests = []
    cert_path = folder / "抽样冷核.json"
    done = (
        {r["id"]: r for r in read(cert_path)} if resume and cert_path.exists() else {}
    )
    for k in sample:
        previous = done.get(k)
        if (
            previous
            and previous["source"] == db[k][2]["path"]
            and all(
                previous[t][-1]["status"] == "INFEASIBLE"
                for t in ("guard", "outside", "free")
            )
        ):
            tests.append(previous)
        else:
            tests.append(verify_cold(k, db))
        output(folder / "抽样冷核.json", tests)
    supplemental = additional_wiring_check(db, old | new) if 3 not in levels else None
    if supplemental:
        output(folder / "L3同源复核.json", supplemental)
    regions = []
    macro_path = folder / "大区冷核.json"
    saved = (
        {r["id"]: r for r in read(macro_path)} if resume and macro_path.exists() else {}
    )
    for f in sorted(folder.glob("*/永久大区割.jsonl")):
        for event in entries(f):
            ident = digest(event["cut"])
            if ident in saved:
                regions.append(saved[ident])
            else:
                regions.append(
                    dict(
                        id=ident,
                        case=f.parent.name,
                        turn=event["turn"],
                        i=event["cut"]["i"],
                        kind=event["cut"]["kind"],
                        results=tree_or_pack(event["cut"], db),
                    )
                )
            output(folder / "大区冷核.json", regions)
    lifted = [
        row["cut"] for f in folder.glob("*/永久大区割.jsonl") for row in entries(f)
    ]
    for q in (old | new).values():
        for c in lifted:
            if c["kind"] == "pack":
                ensure(not covers(c["rule"], q), "大区装箱割误杀")
    tree_truths = sum(
        signature(c["q"]) in (set(old) | set(new))
        for c in lifted
        if c["kind"] == "trees"
    )
    fb = feedback(folder, db)
    hist = frozen(db)
    output(folder / "命中复核.json", dict(formal=fb, historical=hist))
    all_maps = []
    active = []
    for f in folder.glob("*/参数.json"):
        params = read(f)
        ensure(params["workers"] == 3 and len(params["cpus"]) == 3, "案例席位数不合")
        active.append(
            (
                f.stat().st_mtime_ns,
                (f.parent / "结果.json").stat().st_mtime_ns,
                set(params["cpus"]),
            )
        )
        for top in f.parent.glob("轮*/一级.json"):
            plan = read(top)
            validate_split(plan["parent"], [], plan)
            for sub in top.parent.glob("区*/内*/分法.json"):
                i = int(sub.parents[1].name[1:])
                subplan = read(sub)
                validate_split(plan["blocks"][i], plan["segments"][i], subplan, 7)
                for q in subplan["blocks"]:
                    ensure(count(q) <= 6, "制造数超上限")
                    if "核心" in q:
                        ensure(
                            count(q) <= 2
                            and not any(SHAPE[k] for k in q["规格"])
                            and transit(q) == 0,
                            "核心借道或机型违规",
                        )
                all_maps.append(str(sub.relative_to(folder)))
        for j in f.parent.glob("轮*/区*/内循环.jsonl"):
            for row in entries(j):
                if "screens" not in row:
                    continue
                if (
                    any("INFEASIBLE" in leaf for leaf in row["screens"])
                    or row["live_hits"]
                ):
                    ensure(not row["checks"], "快筛已证否后仍作精确问")
                if row["join"] is not None:
                    ensure(row["join_budget"] >= 15, "全过叶对口不足十五秒")
    peak = 0
    for tick, _, _ in active:
        cpus = [s for a, b, s in active if a <= tick <= b]
        ensure(len(set.union(*cpus)) == sum(map(len, cpus)) <= 12, "席位重叠")
        peak = max(peak, sum(map(len, cpus)))
    res = dict(
        maps=len(maps),
        joined=sum(r["bare"] for r in maps),
        donor_references=len(loans),
        positives=pos,
        cuts={k: len(v) for k, v in levels.items()},
        unique_guards=len(unique),
        unsampled_levels=sorted({1, 2, 3, 4} - set(levels)),
        seed=SEED,
        samples=tests,
        supplemental_L3=supplemental,
        regions=regions,
        feedback=fb["counts"],
        historical=hist,
        verified_splits=len(all_maps),
        peak=peak,
        cp_replays=Counter(" / ".join(v) for v in fb["cp_replays"].values()),
    )
    res["tree_source_positive_overlap"] = tree_truths
    res["targets"] = dict(
        old_737=len(old) == 737 and not pos["old"]["failures"],
        new_zero=not pos["new"]["failures"],
        sample_25=len(tests) >= 25,
        all_four_levels={t["level"] for t in tests} == {1, 2, 3, 4},
        leaf_cold=all(
            t[key][-1]["status"] == "INFEASIBLE"
            for t in tests
            for key in ("guard", "outside", "free")
        ),
        tree_cold=all(
            len(r["results"]["trees"]) == 4
            and all(
                v[-1]["status"] == "INFEASIBLE" for v in r["results"]["trees"].values()
            )
            for r in regions
            if r["kind"] == "trees"
        ),
        macro_physical_cold=all(
            r["results"][key][-1]["status"] == "INFEASIBLE"
            for r in regions
            for key in ("outside", "free")
        ),
        replay_blocked=all(
            v[0] in ("FEASIBLE", "OPTIMAL") and v[1] == "INFEASIBLE"
            for v in fb["cp_replays"].values()
        ),
    )
    output(folder / "独立复核.json", res)
    from metrics import summarize

    summarize(folder)
    ensure(not pos["old"]["failures"] and not pos["new"]["failures"], "正例误杀")
    ensure(
        all(
            t[key][-1]["status"] == "INFEASIBLE"
            for t in tests
            for key in ("guard", "outside", "free")
        ),
        "抽样叶割冷核未全部证否",
    )
    print(
        json.dumps(
            {
                k: v
                for k, v in res.items()
                if k not in ("regions", "samples", "positives")
            },
            ensure_ascii=False,
        ),
        flush=True,
    )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--physical-worker"]:
        print(cold_macro(json.load(sys.stdin), sys.argv[2] == "outside"))
        sys.exit()
    parser = argparse.ArgumentParser()
    parser.add_argument("batch")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    name = args.batch
    if Path(name).name != name or name in ("", ".", ".."):
        raise ValueError("批次名须为一层")
    audit(RUN / name, args.resume)
