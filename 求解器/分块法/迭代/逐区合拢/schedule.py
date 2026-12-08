"""一级短期轮换、单区攻坚和冻结同一套一级分法的全覆盖回测。"""
from collections import defaultdict, deque
from time import monotonic
from common_u import RUN, read, output, log, count
from library import assert_proof
from macro_cache import MacroCache
from preflight import preflight
from regions_u import region
from report_u import entries, ranking
from upper_u import macro


def archive_baseline(case, parent, k):
    """仅取历史最佳完整轮的两级合同。所有叶从本批缓存或当次双引擎验收。"""
    old = RUN.with_name("分块迭代-双引擎合拢")
    case_dir = old / "四档定稿" / case
    rows = [r for r in entries(case_dir / "外循环.jsonl") if r["width"] == parent["框"][2]
            and all(r["states"]) and not r.get("repeated")]
    if not rows:
        return None
    row = max(rows, key=ranking)
    plan = read(case_dir / f'轮{row["turn"]:04}' / "一级.json")
    plan.pop("parent")
    initial = {}
    for i,s in enumerate(row["states"]):
        split = read(old / s["path"] / "分法.json")
        initial[i] = (split, dict(m=len(split["blocks"]), method=split["topology"],
                         quick="历史分法", positive=None, relaxed=None, retained=[],
                         clean_floor_zero=False, seconds=0, status="合同复问"), [])
    return plan, None, row["upper"]["method"], initial, f'归档轮{row["turn"]:04}'


def run_column(case, parent, k, cap, workers, region_limit, healthy, library, dest, end,
               turn, combine, reserve=160):
    avoid = deque(maxlen=6)
    keep = {}
    wide = []
    cache = MacroCache()
    retry = best = None
    best_rank = None
    main_end = end - reserve
    baselines = 0
    archive = archive_baseline(case,parent,k)
    while monotonic() < end-1:
        turn += 1
        tick = monotonic()
        seed = 317+13*turn
        baseline = tick >= main_end-1
        initial = {}
        method = (("横带","A2","A1","竖带") if k <= 3 else ("A1","A2"))[(turn-1) % (4 if k<=3 else 2)]
        tries = 0
        if baseline and (best or archive):
            source = (archive if archive and (best is None or baselines == 0 and len(best[3]) < k
                                              or baselines == 1) else best or archive)
            plan, values, method, initial, reason = source
            rec = dict(method=method, baseline=reason)
            baselines += 1
        elif retry and not baseline:
            plan, values, method, tries = retry
            rec = dict(method=method, retry=tries)
        else:
            active = [(i,v) for expiry,m,i,v in avoid if m==method and expiry>=turn]
            plan, values, rec = macro(parent,k,cap,method,wide,active,seed,
                    min(main_end if not baseline else end,tick+(12 if k>3 else 2.5)),
                    workers, keep=keep.get(method, ()))
        retry = None
        rd = dest / f"轮{turn:04}"
        row = dict(turn=turn,width=parent["框"][2],height=parent["框"][3],upper=rec,
                   states=[None]*k,reused=[],baseline=baseline,accepted=False)
        whole = None
        root = dict(parent)
        if plan:
            for key in ("核心","空地"):
                if key in root:
                    root[key] = next(q[key] for q in plan["blocks"] if key in q)
            output(rd / "一级.json",dict(parent=root,**plan))
            def lift(i,kind,rule,evidence):
                if kind == "pack":
                    assert_proof(rule,evidence)
                if values is None and kind == "trees":
                    # Historical pilot has no level-one solver tuple.
                    row["baseline_dead"] = i
                    return
                cut = dict(engine="CP-SAT",kind=kind,rule=rule,i=i,method=method,
                           values=values[i] if values is not None else None,
                           q=plan["blocks"][i],segments=plan["segments"][i],evidence=evidence)
                wide.append(cut)
                log(dest/"永久大区割.jsonl",turn=turn,cut=cut)
            row["cross_macro"] = plan["cross"]
            stop = end if baseline else main_end
            if tries:
                cache.enable_archive()
            phase = monotonic()
            notes, pilots, cut = preflight(plan,cache,library.entries(),seed,healthy,stop)
            row.update(phase_a=notes,phase_a_seconds=monotonic()-phase)
            pilots = {**pilots, **initial}
            order = list(range(k))
            shift = (turn-1)%k
            order = order[shift:]+order[:shift]
            row["order"] = order
            failed = []
            if cut:
                lift(*cut)
            else:
                # Look up each sibling again after any preceding sibling has joined.
                for j,i in enumerate(order):
                    q, seg = plan["blocks"][i], plan["segments"][i]
                    now = monotonic()
                    state, mode = cache.fetch(q,seg,rd / f"区{i}/平移")
                    if state:
                        row["reused"].append(dict(i=i, mode=mode, seconds=monotonic()-now))
                    else:
                        if now >= stop-0.25:
                            break
                        allowance = (min(region_limit,(stop-now)/(k-j)) if baseline
                                     else min(region_limit,stop-now))
                        join_end = min(stop, now+allowance)
                        leaf_end = join_end-(min(1,allowance/10) if baseline else 15)
                        state, proofs = region(q,seg,seed+97*i,leaf_end,rd/f"区{i}",library,
                            healthy,join_end,initial=pilots.get(i),
                            max_turns=(1 if i in pilots else 8) if baseline else 24, baseline=baseline)
                        if state and state["joined"]:
                            cache.save(q,seg,state)
                        elif len(proofs) == (8 if count(q)>=12 else 4):
                            lift(i,"trees",None,proofs)
                            cut = True
                    row["states"][i] = state
                    if not state or not state["joined"]:
                        failed.append(i)
                        if not baseline or cut:
                            break
                if not cut and all(s and s["joined"] for s in row["states"]):
                    whole, row["final_join"] = combine(root,plan,row["states"],end,seed,rd/"合拢")
                    row["accepted"] = bool(whole)
                    if not whole:
                        failed = order[:]
                if not baseline and not cut:
                    rank = (sum(s is not None and s["joined"] for s in row["states"]),
                            len(pilots),*ranking(row))
                    if best_rank is None or rank>best_rank:
                        best_rank = rank
                        best = (plan,values,method,pilots,f"本批轮{turn:04}")
                    if failed:
                        keep[method] = [(i,values[i]) for i,s in enumerate(row["states"]) if s and s["joined"]]
                        if tries < 2:
                            retry = plan,values,method,tries+1
                        else:
                            ids = tuple(failed)
                            avoid.append((turn+6,method,ids,[values[i] for i in ids]))
            row.update(failed=failed,avoid_size=len(avoid))
        row["seconds"] = monotonic()-tick
        log(dest/"外循环.jsonl",**row)
        if whole:
            return turn, (root,whole,rd/"合拢/全厂")
    return turn,None
