"""增量物理反馈。将各区独立最优的结果合并，重用须有完整合同和实边。"""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from time import monotonic
from formal import (
    JointA,
    ROOT,
    RUN,
    accumulate,
    audit_plan,
    check,
    connect,
    corecheck,
    defaultdict,
    initial_all,
    physical,
    probe,
    proofrows,
    read,
    run_joint,
    screen,
    survey,
    verify_survey,
    write,
)
from survey import same
from copy import deepcopy


def score(rs):
    return (sum("witness" in r for r in rs), sum(r["n"] for r in rs if "witness" in r))


def rank(r):
    return (r["result"] != "UNKNOWN", r["transit"], r["ports"], -r["avail"], r["i"])


def region_trial(args):
    b, j, focus, cuts, locked, seed = args
    hist = []
    for attempt in range(3):
        ans, rec = run_joint(
            b,
            cuts,
            [j],
            seed + attempt,
            3.2,
            radius=2 + attempt,
            free_macro=False,
            focus=focus if attempt <= 1 else None,
            workers=1,
            locked=locked,
        )
        hist.append(rec)
        if ans is None:
            continue
        rows = ans["children"][j][0]["块"]
        screens = [probe(r["合同"]) for r in rows]
        rec["screen"] = screens
        bad = [r["合同"] for r, z in zip(rows, screens) if z["status"] == "INFEASIBLE"]
        if not bad:
            return ans, hist, cuts
        new = [physical(q) for q in bad]
        cuts = cuts + new
        rec["cuts"] = new
    return None, hist, cuts


def linked(folder, b, prior):
    if (folder / "普查.json").is_file():
        if b != read(folder / "层级.json"):
            raise ValueError("恢复冲突")
        return read(folder / "普查.json")
    obs = survey(b, folder, prior)
    verify_survey(folder)
    return obs


def refine(cap, rounds=5):
    dest = ROOT / f"cap{cap}"
    first = dest / "首轮"
    b = read(first / "层级.json")
    obs = read(first / "普查.json")
    source = first
    hits = Counter()
    tried = defaultdict(list)
    ledger = []
    manifest = dest / "反馈.json"
    if manifest.is_file():
        old = read(manifest)
        ledger = old["rounds"]
        source = RUN / old["best"]
        b = read(source / "层级.json")
        obs = read(source / "普查.json")
        for r in ledger:
            hits.update(r["chosen"])
            for k, z in r["regions"].items():
                tried[int(k)] = z["cuts"]
    for turn in range(len(ledger) + 1, rounds + 1):
        if obs["passed"] == obs["count"]:
            break
        d = dest / f"反馈{turn}"
        t = monotonic()
        if d.exists():
            from time import time_ns

            d.rename(dest / f"中断轮{turn}-{time_ns()}")
        off = [0, *accumulate(b["budgets"])]
        rs = obs["leaves"]
        chosen = []
        focus = {}
        rec = dict(turn=turn, regions={}, baseline=str(source.relative_to(RUN)))
        for j, n in enumerate(b["budgets"]):
            failures = [
                r for r in rs[off[j] : off[j + 1]] if r["n"] and "witness" not in r
            ]
            if failures:
                fs = sorted(failures, key=rank)
                target = fs[hits[j] % min(3, len(fs))]
                focus[j] = target
                chosen.append((hits[j], rank(target), j))
        chosen = [p[-1] for p in sorted(chosen)[:4]]
        rec["chosen"] = chosen
        args = []
        locked = [r["i"] for r in rs if r["n"] and "witness" in r]
        for j in chosen:
            i = focus[j]["i"]
            hits[j] += 1
            q = b["children"][j][0]["块"][i - off[j]]["合同"]
            learned = (
                physical(q)
                if screen(q)["status"] == "INFEASIBLE"
                else dict(
                    frame=q["框"],
                    specs=q["规格"],
                    reason="本轮精确段网避让 " + focus[j]["result"],
                )
            )
            if learned not in tried[j]:
                tried[j].append(learned)
            args.append((b, j, i, tried[j], locked, 5400 + 89 * turn + j))
        with ProcessPoolExecutor(max_workers=len(args)) as pool:
            replies = list(pool.map(region_trial, args))
        parts = {}
        failed = []
        for j, (ans, hist, cuts) in zip(chosen, replies):
            tried[j] = cuts
            rec["regions"][str(j)] = dict(history=hist, cuts=cuts, focus=focus[j]["i"])
            if ans:
                parts[j] = ans
            else:
                failed.append(j)
        proposed = connect(b, parts) if parts else None
        # 只在三次局部重切均失败时尝试移动一级刀线。
        if failed:
            adj = failed[:2]
            if len(adj) == 1:
                adj.append((adj[0] + 1) % len(b["budgets"]))
            physical_cuts = [
                c for j in failed for c in tried[j] if "必要条件" in c["reason"]
            ]
            joint, root = run_joint(
                proposed or b,
                physical_cuts,
                adj,
                6000 + turn,
                8,
                radius=2,
                free_macro=True,
                focus=focus[failed[0]]["i"],
                workers=8,
                locked=locked,
            )
            rec["root"] = root
            if joint:
                rejected, _ = proofrows(joint)
                if not rejected:
                    proposed = joint
                    parts = {}
                    rec["new_root"] = True
        if proposed:
            try:
                corecheck(proposed, d)
            except ValueError as exc:
                rec["reject"] = str(exc)
                proposed = None
        if proposed:
            new = linked(d, proposed, rs)
            rec.update(
                passed=new["passed"], machines=new["machines"], retested=new["retested"]
            )
            chosen_plan, chosen_obs, chosen_dir = proposed, new, d
            if parts:
                improved = {
                    j: v
                    for j, v in parts.items()
                    if score(new["leaves"][off[j] : off[j + 1]])
                    > score(rs[off[j] : off[j + 1]])
                }
                if improved and len(improved) != len(parts):
                    merged = connect(b, improved)
                    md = d / "择区合并"
                    try:
                        corecheck(merged, md)
                    except ValueError as exc:
                        rec["merge_reject"] = str(exc)
                    else:
                        # 每叶先挑已有同合同同边段记录，无法复用的邻叶再实测。
                        rows = read(md / "全厂.json")
                        cache = []
                        for i, (leaf, seg) in enumerate(
                            zip(rows["块"], rows["segments"])
                        ):
                            other = new["leaves"][i]
                            src = RUN / other["source"]
                            cache.append(
                                other
                                if same(
                                    leaf["合同"],
                                    seg,
                                    read(src / "题目.json"),
                                    read(src / "segments.json"),
                                )
                                else rs[i]
                            )
                        merged_obs = linked(md, merged, cache)
                        if score(merged_obs["leaves"]) >= score(chosen_obs["leaves"]):
                            chosen_plan, chosen_obs, chosen_dir = merged, merged_obs, md
                        rec["merge"] = dict(
                            regions=sorted(improved),
                            retested=merged_obs["retested"],
                            passed=merged_obs["passed"],
                            machines=merged_obs["machines"],
                        )
            if score(chosen_obs["leaves"]) >= score(rs):
                b, obs, source = chosen_plan, chosen_obs, chosen_dir
        rec.update(best=[obs["passed"], obs["machines"]], seconds=monotonic() - t)
        ledger.append(rec)
        write(manifest, dict(best=str(source.relative_to(RUN)), rounds=ledger))
        print(
            "正式反馈",
            cap,
            turn,
            rec.get("passed"),
            rec["best"],
            round(rec["seconds"], 1),
            flush=True,
        )


def finish(caps, rounds):
    for cap in caps:
        if not (ROOT / f"cap{cap}" / "首轮" / "复验.json").exists():
            initial_all([cap])
    # 交错各档，便于在同一墙钟预算比较相同轮数。
    for n in range(1, rounds + 1):
        for cap in caps:
            refine(cap, n)
    candidates = []
    for cap in caps:
        p = ROOT / f"cap{cap}" / "反馈.json"
        d = RUN / read(p)["best"]
        candidates.append(
            (score(read(d / "普查.json")["leaves"]), str(d.relative_to(RUN)))
        )
    _, src = max(candidates)
    b = read(RUN / src / "层级.json")
    d = ROOT / "最佳冷核"
    if not (d / "普查.json").is_file():
        survey(b, d)
        verify_survey(d)
        write(d / "选择.json", dict(source=src))


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=5)
    a = ap.parse_args()
    finish([6, 7, 8], a.rounds)
