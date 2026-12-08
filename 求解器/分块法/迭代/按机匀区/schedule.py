"""一级短期轮换、单区攻坚和冻结同一套一级分法的全覆盖回测。"""
from collections import defaultdict, deque
from time import monotonic
from common_u import RUN, read, output, log, count, digest, body_area, pins_from
from balance import empty_cells
from library import assert_proof
from macro_cache import MacroCache
from preflight import preflight
from regions_u import region
from report_u import entries, ranking
from upper_u import macro


def archive_baseline(case, parent, k):
    """仅取历史最佳完整轮的两级合同。所有叶从本批缓存或当次双引擎验收。"""
    from split_u import fixtures, contains, base_count, LEAF_BODY_CAP
    # Look for compatible archived contracts in quality order. Only fresh
    # re-sealing can introduce a historical construction into this batch.
    old = RUN.with_name("分块迭代-逐区合拢")
    case_dir = old / "正式四档" / case
    rows = [r for r in entries(case_dir / "外循环.jsonl")
            if r["width"] == parent["框"][2] and all(r["states"])]
    tried = set()
    for row in sorted(rows, key=ranking, reverse=True):
        plan = read(case_dir / f'轮{row["turn"]:04}' / "一级.json")
        plan.pop("parent")
        sig = digest(plan)
        if sig in tried:
            continue
        tried.add(sig)
        floor = 84*empty_cells(parent)//count(parent)
        if any(100*empty_cells(q) < floor*count(q) or
               any(not contains(q["框"], f) for _,_,f in fixtures(q))
               for q in plan["blocks"]):
            continue
        initial = {}
        for i, state in enumerate(row["states"]):
            split = read(old / state["path"] / "分法.json")
            q = plan["blocks"][i]
            m = len(split["blocks"])
            if (base_count(q) <= m <= base_count(q)+(count(q)>=12)
                    and all(body_area(child) <= LEAF_BODY_CAP and
                            all(contains(child["框"], f) for _,_,f in fixtures(child))
                            and (not count(child) or empty_cells(child) -
                                 sum(r["向"] == "进" for r in child["过界带"])
                                 >= (84*empty_cells(q)//(100*count(q)))*count(child))
                            for child in split["blocks"])):
                initial[i] = (split, dict(m=m, method=split["topology"], quick="历史分法",
                              positive=None, relaxed=None, retained=[], clean_floor_zero=False,
                              seconds=0, status="合同复问"), [])
        return plan, None, row["upper"]["method"], initial, f'归档轮{row["turn"]:04}'
    return None


def run_column(case, parent, k, cap, workers, region_limit, healthy, library, dest, end,
               turn, combine, reserve=160):
    avoid = deque(maxlen=6)
    keep = {}
    wide = []
    cache = MacroCache()
    retry = best = None
    best_rank = None
    main_end = end - reserve
    evaluated = set()
    remembered = {}
    archive = archive_baseline(case,parent,k)
    while monotonic() < end-2:
        turn += 1
        tick = monotonic()
        seed = 317+13*turn
        source = None
        if tick >= main_end-2:
            source = next((p for p in (best, archive) if p and digest(p[0]) not in evaluated), None)
            main_end = end
        baseline = source is not None
        initial = {}
        method = (("横带","A2","A1","竖带") if k <= 3 else ("A1","A2"))[(turn-1) % (4 if k<=3 else 2)]
        tries = 0
        if baseline:
            plan, values, method, initial, reason = source
            rec = dict(method=method, baseline=reason)
            evaluated.add(digest(plan))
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
            cache.enable_archive()
            phase = monotonic()
            notes, pilots, cut = preflight(plan,cache,library.entries(),seed,healthy,stop)
            row.update(phase_a=notes,phase_a_seconds=monotonic()-phase)
            pilots = {**pilots, **initial}
            if baseline:
                for i,q in enumerate(plan["blocks"]):
                    key = digest([q,plan["segments"][i]])
                    if key in remembered:
                        pilots[i] = remembered[key]
            order = list(range(k))
            shift = (turn-1)%k
            order = order[shift:]+order[:shift]
            if not baseline and not tries:
                order.sort(key=lambda i: ("核心" in plan["blocks"][i] or "空地" in plan["blocks"][i],
                                          len(plan["blocks"][i]["过界带"])/max(1,count(plan["blocks"][i]))))
            order.sort(key=lambda i: cache.lookup(plan["blocks"][i], plan["segments"][i]) is None)
            row["order"] = order
            failed = []
            if cut:
                lift(*cut)
            else:
                # Look up each sibling again after any preceding sibling has joined.
                for j,i in enumerate(order):
                    q, seg = plan["blocks"][i], plan["segments"][i]
                    original = seg
                    if tries < 2 and not baseline:
                        seg = []
                        for r in original:
                            peer = r["peer"]
                            sibling = row["states"][peer] if peer is not None else None
                            if sibling and sibling["joined"]:
                                witness = read(RUN/sibling["path"]/"对口/大区/见证.json")
                                slots = pins_from(q,r,witness)
                                if len(slots) == r["n"]:
                                    r = dict(r,slots=slots)
                            seg.append(r)
                    conditional_outer = seg != original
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
                        leaf_end = join_end-min(1 if baseline else 15, allowance/10)
                        state, proofs = region(q,seg,seed+97*i,leaf_end,rd/f"区{i}",library,
                            healthy,join_end,initial=None if conditional_outer else pilots.get(i),
                            max_turns=1 if baseline else 24, baseline=baseline)
                        if state and state["joined"]:
                            cache.save(q,seg,state)
                        elif not conditional_outer and len(proofs) == (8 if count(q)>=12 else 4):
                            lift(i,"trees",None,proofs)
                            cut = True
                    if state and not baseline and not state["joined"]:
                        loc = RUN/state["path"]
                        from report_u import entries
                        detail = next(r for r in entries(loc.parent/"内循环.jsonl") if r["turn"]==state["turn"])
                        # This is a stored proposal, independently screened again. Never
                        # carry its temporary conditions or proof status into a new round.
                        info = dict(m=state["total"], method=detail["method"], quick="已搜分法",
                                    retained=[], positive=None, relaxed=None, clean_floor_zero=False,
                                    seconds=0,status="合同复问")
                        remembered[digest([q,seg])] = read(loc/"分法.json"),info,[]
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
