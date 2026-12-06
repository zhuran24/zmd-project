"""最后三轮先用焦点叶实际零步见证选择区域方案，再增量验其余受影响叶。"""

from feedback_a import (
    ProcessPoolExecutor,
    ROOT,
    RUN,
    accumulate,
    audit_plan,
    connect,
    corecheck,
    linked,
    monotonic,
    physical,
    probe,
    proofrows,
    read,
    run_joint,
    score,
    write,
)
from survey import test_leaf, recheck
from contracts import key, normalized


def try_focus(args):
    b, j, i, style, seed, locked, previous, folder = args
    q = previous[i]
    cuts = [dict(frame=q["框"], specs=q["规格"], reason="上轮未通过的框和库存")]
    result = dict(region=j, i=i, style=style, attempts=[])
    for attempt in range(3):
        candidate, rec = run_joint(
            b,
            cuts,
            [j],
            seed + attempt,
            6,
            radius=3 + style,
            focus=(i, style),
            workers=1,
            locked=locked,
        )
        result["attempts"].append(rec)
        if not candidate:
            return None, None, result
        sub = candidate["children"][j][0]["块"]
        checks = [probe(r["合同"]) for r in sub]
        rec["screen"] = checks
        failed = [r["合同"] for r, z in zip(sub, checks) if z["status"] == "INFEASIBLE"]
        if not failed:
            break
        added = [physical(q) for q in failed]
        rec["cuts"] = added
        cuts.extend(added)
    else:
        result["root_pending"] = True
        return None, None, result
    try:
        flat = audit_plan(candidate)
    except ValueError as err:
        result["reject"] = str(err)
        return None, None, result
    leaf = flat["块"][i]
    seg = flat["segments"][i]
    t = test_leaf((i, leaf, seg, folder, 25, 317 + i))
    if "witness" in t:
        recheck((t, seg, leaf["合同"], folder / "独验"))
    result["trial"] = t
    return candidate, t, result


def extra(cap):
    dest = ROOT / f"cap{cap}"
    manifest = dest / "反馈.json"
    for turn in range(6, 9):
        old = read(manifest)
        ledger = old["rounds"]
        if len(ledger) >= turn:
            continue
        if len(ledger) != turn - 1:
            raise ValueError("须先完成前序反馈轮")
        start = monotonic()
        source = RUN / old["best"]
        b = read(source / "层级.json")
        obs = read(source / "普查.json")
        rs = obs["leaves"]
        if obs["count"] == obs["passed"]:
            return
        prev = [r["合同"] for s, _ in b["children"] for r in s["块"]]
        offsets = [0, *accumulate(b["budgets"])]
        locked = [r["i"] for r in rs if r["n"] and "witness" in r]
        d = dest / f"反馈{turn}"
        args = []
        targets = []
        for j in range(len(b["budgets"])):
            failures = [
                r
                for r in rs[offsets[j] : offsets[j + 1]]
                if r["n"] and "witness" not in r
            ]
            if not failures:
                continue
            # 焦点必须是当前整厂的真实失败叶，按负荷和少借道排序。
            failures.sort(
                key=lambda r: (
                    r["transit"],
                    r["ports"],
                    r["machine_ports"],
                    -r["avail"],
                )
            )
            r = failures[(turn - 6) % min(3, len(failures))]
            targets.append((r["ports"] + 2 * r["transit"], j, r["i"]))
        opts = sorted(targets)[:4]
        for _, j, i in opts:
            for style in (1, 2):
                seed = 16700 + turn * 57 + j * 7 + style
                args.append(
                    (b, j, i, style, seed, locked, prev, d / f"试区{j}-{style}")
                )
        with ProcessPoolExecutor(max_workers=min(8, len(args))) as pool:
            replies = list(pool.map(try_focus, args))
        choices = {}
        rec = dict(turn=turn, chosen=[z[1] for z in opts], regions={}, trials=[])
        for candidate, r, detail in replies:
            rec["trials"].append(detail)
            j = detail["region"]
            rec["regions"].setdefault(str(j), dict(cuts=[], history=[]))
            if not candidate:
                continue
            order = ("witness" in r, -r["ports"], r["avail"])
            if j not in choices or order > choices[j][0]:
                choices[j] = (order, candidate, r)
        if not choices:
            pending = next((z for z in rec["trials"] if z.get("root_pending")), None)
            if pending:
                j = pending["region"]
                neighbor = (j + 1) % len(b["budgets"])
                cuts = [c for h in pending["attempts"] for c in h.get("cuts", [])]
                proposal, rec["root"] = run_joint(
                    b,
                    cuts,
                    [j, neighbor],
                    20800 + turn,
                    8,
                    radius=3,
                    free_macro=True,
                    workers=8,
                    locked=locked,
                )
                if proposal:
                    bad, _ = proofrows(proposal)
                    if not bad:
                        corecheck(proposal, d)
                        new = linked(d, proposal, rs)
                        rec.update(
                            passed=new["passed"],
                            machines=new["machines"],
                            retested=new["retested"],
                        )
                        if score(new["leaves"]) >= score(rs):
                            source = d
                            obs = new
        if choices:
            passing = {j: v for j, v in choices.items() if v[0][0]}
            chosen = passing or dict(
                sorted(choices.items(), key=lambda v: v[1][0], reverse=True)[:2]
            )
            combined = connect(b, {j: val[1] for j, val in chosen.items()})
            corecheck(combined, d)
            prior = list(rs)
            for _, _, r in chosen.values():
                prior[r["i"]] = r
            new = linked(d, combined, prior)
            rec.update(
                passed=new["passed"], machines=new["machines"], retested=new["retested"]
            )
            if score(new["leaves"]) >= score(rs):
                source = d
                obs = new
        rec.update(best=[obs["passed"], obs["machines"]], seconds=monotonic() - start)
        ledger.append(rec)
        write(manifest, dict(best=str(source.relative_to(RUN)), rounds=ledger))
        print("选叶反馈", cap, turn, rec["best"], len(choices), flush=True)


if __name__ == "__main__":
    for cap in (6, 7, 8):
        extra(cap)
