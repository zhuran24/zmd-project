"""在 15 分钟小试中比较全厂逐叶通过数。仅尺寸/机身含桩投影作为跨区物理割。"""

from concurrent.futures import ProcessPoolExecutor
from time import monotonic
from copy import deepcopy
from base import RUN, problem, read, write
from checks import flatten
from regions import Joint, optimize, tickets
from hierarchy import region
from mouths import input_packing
from census import census


def iterate(source, dest, budget=900, rounds=5, jobs=8):
    start = monotonic()
    end = start + budget
    case = read(source.parent / "结果.json")
    idx = int(source.name[1:]) - 1
    current = read(source / "层级.json")
    observations = read(source / "普查" / "汇总.json")
    cuts_values = [r["cut_values"] for r in case["rounds"][idx]["regions"]]
    cap = current["cap"]
    k = current["budgets"]
    mode = case["method"]
    reserve = case["reserve"]
    ledger = []
    physical = set()
    mouth_cuts = {}
    mouth_checked = set()
    avoid = [[] for _ in k]
    rootcuts = []
    current_pass = observations["status"].get("零步通过", 0)
    summary = dict(
        source=str(source.relative_to(RUN)),
        initial_pass=current_pass,
        rounds=ledger,
        best=current_pass,
        budget=budget,
    )
    for turn in range(1, rounds + 1):
        # 保留最后完整普查的墙钟。即使矩阵有 UNKNOWN 也须逐叶问完。
        if end - monotonic() < 190:
            break
        seed = 1600 + turn
        r = dict(turn=turn, start=monotonic() - start)
        dest_r = dest / f"轮{turn}"
        queries = {}
        for row, leaf in zip(
            observations["leaves"],
            (row for plan, _ in current["children"] for row in plan["块"]),
            strict=True,
        ):
            q = leaf["合同"]
            sig = (tuple(q["框"][2:]), tuple(sorted(q["规格"].items())))
            if row["result"] != "零步通过" and q["规格"] and sig not in mouth_checked:
                queries[sig] = q
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            for sig, result in zip(
                queries, pool.map(input_packing, queries.values()), strict=True
            ):
                mouth_checked.add(sig)
                if result == "INFEASIBLE":
                    mouth_cuts[sig] = dict(size=sig[0], specs=dict(sig[1]))
        r["mouth_cuts"] = list(mouth_cuts.values())
        cursor = 0
        need = []
        for m, n in enumerate(k):
            sub = observations["leaves"][cursor : cursor + n]
            cursor += n
            failures = [x for x in sub if x["result"] != "零步通过"]
            if not failures:
                continue
            need.append(m)
            for x in failures:
                if "证无解" in x.get("packing", []):
                    physical.add((tuple(x["frame"][2:]), tuple(x["shapes"])))
            avoid[m].append(
                dict(i=0, subplan=current["children"][m], cuts=cuts_values[m])
            )
        if not need:
            break
        # 固定当前大区先改分机。若这种分法的子问题卡住，下轮把负荷偏好传回大区。
        macro = current["macro"]
        ports = current["tickets"]
        refreshed = bool(rootcuts)
        if refreshed:
            a = Joint(
                problem(70),
                len(k),
                cap,
                mode,
                budgets=k,
                cuts=rootcuts,
                reserve=reserve,
            )
            root, rec = optimize(a, 20, 8, seed)
            r["macro"] = rec
            if root:
                macro, _ = root
                ports = tickets(macro, seed)
                avoid = [[] for _ in k]
                need = list(range(len(k)))
            else:
                refreshed = False
        r.update(
            changed_regions=need,
            physical=[list(x) for x in sorted(physical)],
            rootcuts=list(rootcuts),
        )
        args = []
        for m in need:
            # 旋转和缩框均保留“不够摆这些机身及其必需一桩”的证据。
            cuts = [
                dict(i=i, size=size, shapes=counts)
                for size, counts in sorted(physical)
                for i in range(k[m])
            ]
            cuts.extend(
                dict(rule, i=i) for rule in mouth_cuts.values() for i in range(k[m])
            )
            args.append(
                (
                    macro["块"][m],
                    ports[m],
                    k[m],
                    cap,
                    mode,
                    15,
                    seed,
                    reserve,
                    cuts + avoid[m],
                )
            )
        with ProcessPoolExecutor(max_workers=min(jobs, len(args))) as pool:
            replies = list(pool.map(region, args))
        bad = []
        bundle = deepcopy(current)
        bundle.update(macro=macro, tickets=ports)
        newcuts = list(cuts_values)
        for m, (answer, rec) in zip(need, replies, strict=True):
            if answer:
                bundle["children"][m] = answer
                newcuts[m] = rec["cut_values"]
            else:
                bad.append(m)
        r["regions"] = [rec for _, rec in replies]
        r["failed"] = bad
        rootcuts = []
        for m in bad:
            q = macro["块"][m]["合同"]
            w, h = q["框"][2:]
            rootcuts.append(dict(i=m, n=sum(q["规格"].values()), area=w * h))
        # 未换大区时可保留未切通区的旧合同，仍需对新的全厂方案重新逐叶普查。
        if not (refreshed and bad) and any(ans for ans, _ in replies):
            flat, audit = flatten(bundle)
            write(dest_r / "层级.json", bundle)
            write(dest_r / "全厂.json", flat)
            write(dest_r / "核验.json", audit)
            obs = census(flat, cap, dest_r / "普查", 22, jobs)
            count = obs["status"].get("零步通过", 0)
            r.update(
                passed=count,
                status=obs["status"],
                cross=sum(x[-1] for x in flat["线路"]),
            )
            if count >= current_pass:
                current, current_pass, observations, cuts_values = (
                    bundle,
                    count,
                    obs,
                    newcuts,
                )
                if refreshed:
                    avoid = [[] for _ in k]
            summary["best"] = max(summary["best"], count)
        r["end"] = monotonic() - start
        ledger.append(r)
        summary["elapsed"] = r["end"]
        write(dest / "结果.json", summary)
        print(turn, r.get("passed"), summary["best"], round(r["end"], 1), flush=True)
    summary["elapsed"] = monotonic() - start
    write(dest / "结果.json", summary)
    return summary


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("--batch", default="物理回传")
    ap.add_argument("--rounds", type=int, choices=(3, 4, 5), default=5)
    a = ap.parse_args()
    if a.batch in ("", ".", "..") or "/" in a.batch:
        ap.error("批名")
    src = (RUN / a.source).resolve()
    if not src.is_relative_to(RUN.resolve()):
        ap.error("路径")
    dest = RUN / a.batch
    rec = iterate(src, dest, rounds=a.rounds)
    from select_plans import audit

    for row in rec["rounds"]:
        if "passed" in row:
            folder = dest / f"轮{row['turn']}"
            flat, _ = flatten(read(folder / "层级.json"))
            audit(flat, folder / "普查")
