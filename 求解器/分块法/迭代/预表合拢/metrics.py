"""按归档的选轮规则，从原始日志重算三档算法对照所需的分母和成本。"""

from collections import Counter, defaultdict
from statistics import median
from common_u import RUN, read, output, count, area_account, body_area
from report_u import entries, state_total, ranking
from wiring import transit
from audit_pretable import database
import sys


def spread(xs):
    return [min(xs), median(xs), max(xs)] if xs else None


def net(q):
    w, h = q["框"][2:]
    return (
        w * h
        - body_area(q)
        - area_account(q)["固定及预留"]
        - sum(r["数"] for r in q.get("墙口", []))
        - len(q["过界带"])
    )


def tally(case):
    outer = entries(case / "外循环.jsonl")
    successful = [r for r in outer if "cross_macro" in r and not r.get("repeated")]
    selected = max(successful, key=ranking) if successful else None
    peak = (
        max(successful, key=lambda r: (state_total(r)["covered"], ranking(r)))
        if successful
        else None
    )
    durations = defaultdict(list)
    count_by = Counter()
    outcomes = Counter()
    distribution = defaultdict(list)
    chosen_regions = []
    chosen = []
    if selected:
        for i, s in enumerate(selected["states"]):
            if not s:
                chosen_regions.append(dict(i=i))
                continue
            folder = RUN / s["path"]
            p = read(folder / "分法.json")
            check = next(
                r
                for r in entries(folder.parent / "内循环.jsonl")
                if r["turn"] == s["turn"]
            )
            chosen_regions.append(
                dict(
                    i=i,
                    turn=s["turn"],
                    verified=s["verified"],
                    passed=s["passed"],
                    total=s["total"],
                    machines=s["machines"],
                    floor=p["floor"],
                    cross=p["cross"],
                    joined=s["joined"],
                    screens=check["screens"],
                    asks=[
                        (c["i"], c["asked"][0]["status"], c["passed"])
                        for c in check["checks"]
                    ],
                )
            )
            chosen.extend(p["blocks"])
    for r in outer:
        durations["upper"].append(r["upper"]["seconds"])
    for j in case.glob("轮*/区*/内循环.jsonl"):
        for row in entries(j):
            durations["split"].append(row["seconds"])
            durations["split_build"].append(row["build"])
            if "screen_seconds" in row:
                durations["screens"].append(row["screen_seconds"])
                distribution["screen_seconds"].append(row["screen_seconds"])
            count_by["relaxed"] += row["relaxed"] is not None
            outcomes["split " + row["status"]] += 1
            count_by["topology_no_conditional"] += int(row["conditional"] == 0)
            if "screens" not in row:
                continue
            folder = j.parent / f'内{row["turn"]:02}'
            plan = read(folder / "分法.json")
            count_by["plans"] += 1
            count_by["leaves"] += len(plan["blocks"])
            screens = row["screens"]
            screened = any("INFEASIBLE" in v for v in screens)
            count_by["fast_recut"] += int(screened)
            if screened:
                count_by["fast_avoided_slots"] += len(screens)
            count_by["exact_recut"] += int(
                not screened and bool(row["cuts"]) and bool(row["checks"])
            )
            checks = {c["i"]: c for c in row["checks"]}
            if len(plan["blocks"]) == 1 + sum(c["passed"] for c in checks.values()):
                missing = next(
                    i
                    for i in range(len(plan["blocks"]))
                    if not checks.get(i, {}).get("passed", False)
                )
                why = (
                    checks[missing]["asked"][0]["status"]
                    if missing in checks
                    else "未问"
                )
                count_by["one_short_" + why] += 1
            if row["cuts"] and not screened and checks:
                count_by["unasked_after_exact_cut"] += len(screens) - len(checks)
            if row["join"] is not None:
                count_by["join_calls"] += 1
                count_by["join_ok"] += int((folder / "对口/大区/封口.json").exists())
                distribution["join_budget"].append(row["join_budget"])
                for note in row["join"]:
                    if isinstance(note, dict):
                        for query in note["st"]:
                            durations["join_reask"].append(query["seconds"])
            for i, q in enumerate(plan["blocks"]):
                ck = checks.get(i, {})
                for lv, st in enumerate(screens[i], 1):
                    outcomes[f"L{lv} {st}"] += 1
                for ask in ck.get("asked", []):
                    outcomes[ask["mode"] + " " + ask["status"]] += 1
                    if "seconds" in ask:
                        durations[ask["mode"]].append(ask["seconds"])
                if ck and ck["asked"][0]["mode"] == "cache":
                    count_by["cache_" + ck["asked"][0]["status"]] += 1
                    distribution[
                        "cache_" + ck["asked"][0]["status"] + "_seconds"
                    ].append(ck["asked"][0]["seconds"])
                elif ck:
                    count_by["main"] += 1
                    count_by["main_pass"] += int(ck["passed"])
                    count_by["rescued"] += int(ck["rescued"])
                if "核心" in q:
                    count_by["core"] += 1
                    count_by["core_mixed"] += int(bool(count(q)))
                    count_by["core_ok"] += int(ck.get("passed", False))
                    distribution["core_pins"].append(len(q["过界带"]))
                elif not count(q) and "空地" not in q:
                    distribution["corridor_short_side"].append(min(q["框"][2:]))
                    count_by["corridors"] += 1
                    count_by["corridor_ok"] += int(ck.get("passed", False))
            distribution["floor"].append(plan["floor"])
            count_by["zero_floor"] += plan["floor"] == 0
            distribution["observed_net"].extend(
                net(q) for q in plan["blocks"] if count(q) or "核心" in q
            )
            real = [
                100 * net(q) / (q["框"][2] * q["框"][3])
                for q in plan["blocks"]
                if count(q) or "核心" in q
            ]
            if real:
                distribution["observed_floor"].append(min(real))

    for q in chosen:
        if count(q):
            distribution["selected_net"].append(net(q))
            distribution["selected_pins"].append(len(q["过界带"]))
            distribution["selected_transit"].append(transit(q))
    count_by["reuse"] = sum(len(r["reused"]) for r in outer)
    count_by["macro_cuts"] = len(entries(case / "永久大区割.jsonl"))
    sig = Counter()
    for f in case.rglob("sealed.json"):
        v = read(f.with_name("见证.json"))
        if v.get("现有桩"):
            sig["borrow"] += 1
            if not any(b["种类"] == ["供电桩"] for b in v["施工清单"]["施工"]):
                sig["no_inside_pole"] += 1
    return dict(
        outer=len(outer),
        proposals=len(successful),
        effective=sum(
            any(
                s and s["path"].split("/")[-3] == f'轮{r["turn"]:04}'
                for s in r["states"]
            )
            for r in successful
        ),
        elapsed=round(sum(r["seconds"] for r in outer), 2),
        accepted=read(case / "结果.json")["successes"],
        selected=(
            dict(
                turn=selected["turn"],
                macro=selected["cross_macro"],
                **state_total(selected),
            )
            if selected
            else None
        ),
        coverage_peak=(
            dict(turn=peak["turn"], macro=peak["cross_macro"], **state_total(peak))
            if peak
            else None
        ),
        cross_range=spread([r["cross_macro"] for r in successful]),
        complete_cross=spread(
            [state_total(r)["cross"] for r in successful if state_total(r)["complete"]]
        ),
        regions=chosen_regions,
        counts=dict(count_by),
        physical=dict(sig),
        outcomes=dict(outcomes),
        distributions={k: spread(v) for k, v in distribution.items()},
        costs={
            k: [len(v), round(sum(v), 2), round(sum(v) / len(v), 3)]
            for k, v in durations.items()
        },
    )


def summarize(folder):
    db = database(folder)
    cuts = Counter()
    origin = defaultdict(Counter)
    for r, ev, s in db.values():
        lv = r["level"]
        origin[s["path"].split("/")[1]][lv] += 1
        cuts[f"L{lv}"] += 1
        if not any(r["fixture"].values()):
            cuts["no_fixture"] += 1
        if lv <= 2 and (r["w"] is None or r["h"] is None):
            cuts["one_dimension"] += 1
        if lv == 2 and not any(r["loads"]):
            cuts["no_edge"] += 1
        if lv <= 2:
            for ob in ev[1:]:
                if 70 in ob["size"]:
                    cuts["enlarged_" + ob["status"]] += 1
    fields = {
        f.parent.name: tally(f.parent) for f in sorted(folder.glob("*/参数.json"))
    }
    from library import profile, slim, variants

    all_rules = [r for r, _, _ in db.values()]
    raw = sum(len(list(variants(r))) for r in all_rules)
    sizes = {}
    for case, values in fields.items():
        if values["selected"]:
            plan = read(
                folder / case / f"轮{values['selected']['turn']:04}" / "一级.json"
            )
            sizes[case] = dict(
                raw_variants=raw,
                retained_by_region=[
                    len(slim(all_rules, profile(q))) for q in plan["blocks"]
                ],
            )
    output(folder / "装割规模复算.json", sizes)
    result = dict(cases=fields, cuts=cuts, origin=origin)
    output(folder / "逐档汇总.json", result)
    return result


if __name__ == "__main__":
    summarize(RUN / sys.argv[1])
