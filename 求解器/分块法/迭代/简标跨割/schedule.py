"""同一一级分法先全区交付、逐叶快扫，再对剩余区逐一求精。"""
from collections import deque
from time import monotonic

from balance import empty_cells
from common_u import RUN, count, digest, log, output, read
from fast_positive import candidate, search
from physical_u import FAILED, certify_leaf
from regions_u import join_region, region, selected_poles
from screens_soft import quick
from split_u import base_count, complete_proof, leaves, topologies, tree_for
from upper_u import macro
from district import macro_screen, fast_district_disproof, avoid_rule, guard_matches, orientations
import regions_u


def delivery_trials(q, seg, pool, seed, end):
    choices = topologies(q)
    active = set()
    for offset in range(len(choices)):
        if monotonic() >= end:
            break
        choice = choices[offset]
        result, rec = leaves(q, seg, pool, (), seed, 0, end, choice=choice, active=active)
        yield result, rec
        if result:
            break


def delivery_worker(pipe, args):
    try:
        for trial in delivery_trials(*args):
            pipe.send(trial)
        pipe.send(None)
    finally:
        pipe.close()


def deliver(q, seg, pool, seed, end):
    import multiprocessing as mp
    from pretable import table
    from wall import bare_table
    start = monotonic()
    deadline = min(end,start+4.80)
    if deadline <= start+.05:
        return None,[],{}
    table()
    bare_table()
    ctx = mp.get_context("fork")
    reader,writer = ctx.Pipe(duplex=False)
    args = q,seg,pool,seed,deadline-.10
    proc = ctx.Process(target=delivery_worker,args=(writer,args))
    proc.start()
    writer.close()
    trace, proof = [], {}
    try:
        while reader.poll(max(0,deadline-monotonic())):
            event = reader.recv()
            if event is None:
                break
            result,rec = event
            for trial in rec["trials"]:
                trace.append(trial)
                if trial["clean"] and trial["status"] == "INFEASIBLE":
                    m, method = trial["m"], trial["method"]
                    proof[f"{m}/{method}"] = dict(m=m, method=method, engine="CP-SAT",
                        status="INFEASIBLE", clean=True, ids=trial["installed"])
            if result:
                rec["delivery_choices"] = [(r["m"],r["method"]) for r in trace]
                return (result,rec,dict(proof)),trace,proof
        return None,trace,proof
    finally:
        reader.close()
        if proc.is_alive():
            proc.kill()
        proc.join()


def snapshot(path, plan, known, joined):
    return dict(path=str(path.relative_to(RUN)), total=len(plan["blocks"]), passed=len(known),
                verified=sorted(known), machines=sum(count(plan["blocks"][i]) for i in known),
                joined=joined, cross=plan["cross"])


def scan(parent, initial, lib, seed, folder, end):
    plan = initial[0]
    output(folder / "分法.json", plan)
    from common_u import body_area
    known, checks = {}, [None]*len(plan["blocks"])
    def order(i):
        q = plan["blocks"][i]
        from common_u import area_account, SHAPE
        area = q["框"][2]*q["框"][3]
        slack = area-body_area(q)-len(q["过界带"])-area_account(q)["固定及预留"]
        burden = .14*any(SHAPE[k]==1 for k in q["规格"]) + .012*len(q["过界带"]) + .016*count(q)
        return count(q), body_area(q), burden-slack/area, i
    for i in sorted(range(len(checks)),key=order):
        q,seg = plan["blocks"][i],plan["segments"][i]
        tick = monotonic()
        target = folder / f"叶{i}"
        donors = selected_poles(plan,i,known)
        seen, hit = regions_u.CACHE.fetch(q,seg,donors,[],target)
        rec = dict(i=i, cache=hit, screens=[], cuts=[], searched=False)
        checks[i] = rec
        if seen is None and regions_u.empty_leaf(q):
            asks = []
            seen = regions_u.attempt(q,seg,donors,[],end,seed+i,target,asks,0)
            rec.update(searched=True,empty=True)
        if seen is None:
            for level in (1,2):
                st, proof = quick(q,level,deadline=min(end,tick+.075))
                rec["screens"].append(st)
                if proof:
                    rule, evidence = proof
                    source = dict(path=str(folder.relative_to(RUN)), i=i,q=q,segments=seg)
                    if lib.publish(rule,evidence,source):
                        rec["cuts"].append(digest(rule))
                    break
            else:
                if monotonic() < end:
                    rec["searched"] = True
                    results, _ = search(q,seg,[],min(end,monotonic()+.35),seed+i,False)
                    for result in results:
                        cand = candidate(q,result)
                        try:
                            seen = certify_leaf(q,seg,cand,donors,target)
                        except FAILED:
                            continue
                        regions_u.CACHE.save(q,seg,cand,seen,target)
                        break
        if seen:
            known[i] = seen
        rec.update(passed=bool(seen), seconds=monotonic()-tick)
    result = None
    if len(known) == len(plan["blocks"]):
        result, chosen, notes = join_region(parent,plan,known,min(end,monotonic()+2),
                                             seed,folder/"对口")
        if chosen:
            output(folder/"定稿叶.json",[chosen[i] for i in range(len(chosen))])
    output(folder/"快扫.json", checks)
    return snapshot(folder,plan,known,bool(result))


def run_column(case, parent, k, cap, workers, region_limit, library, dest,
               end, turn, combine, cache, wide):
    avoid = deque(maxlen=8)
    methods = ("A1","A1转","A2","A2转")
    stalled = 0
    best_horizontal = None
    while monotonic() < end-2:
        turn += 1
        tick = monotonic()
        method = methods[(turn-1) % len(methods)]
        if k == 2:
            method = "竖带" if stalled >= 3 else "横带"
        seed = 317+13*turn
        active = [rule for expiry,rule in avoid if expiry >= turn]
        plan,_,upper = macro(parent,k,cap,method,wide,active,seed,
                                  min(end,tick+(14 if k>=6 else 2.5)),workers)
        rd = dest / f"轮{turn:04}"
        row = dict(turn=turn,width=parent["框"][2],height=parent["框"][3],upper=upper,
                   delivery=[],states=[None]*k,fast=[],reused=[],accepted=False)
        whole = None
        if plan:
            root = dict(parent)
            for key in ("核心","空地"):
                if key in root:
                    root[key] = next(q[key] for q in plan["blocks"] if key in q)
            output(rd/"一级.json",dict(parent=root,**plan))
            qs,outer = plan["blocks"],plan["segments"]
            row["cross_macro"] = plan["cross"]
            initial = {}
            failed = None
            def publish(i, cut, stage):
                if cut is None:
                    return False
                if any(c["kind"] == cut["kind"] and c["rule"] == cut["rule"] for c in wide):
                    return True
                cut.update(source=dict(i=i, method=method, turn=turn, stage=stage,
                                       q=qs[i], segments=outer[i]))
                wide.append(cut)
                log(dest/"永久大区割.jsonl", turn=turn, cut=cut)
                return True

            permanent = False
            order = sorted(range(k), key=lambda i: ("核心" not in qs[i],"空地" not in qs[i],i))
            leaf_bound = sum(max(base_count(q),min(8,base_count(q)+1)) for q in qs)
            scan_reserve = .72 * leaf_bound + 2.5*k + 1
            split_end = end - scan_reserve
            if monotonic() >= split_end:
                row.update(all_delivered=False, budget_stop="剩余时间不足以交付并扫完全厂",
                           seconds=monotonic()-tick)
                log(dest/"外循环.jsonl",**row)
                break
            for i in order:
                q, seg = qs[i],outer[i]
                t = monotonic()
                state,mode = cache.fetch(q,seg,rd/f"区{i}/平移")
                if state:
                    row["reused"].append(dict(i=i,mode=mode))
                    row["states"][i] = state
                    trace = []
                else:
                    screen_status, cut = macro_screen(q)
                    row.setdefault("macro_screens", []).append(dict(i=i, status=screen_status, seconds=monotonic()-t))
                    if cut:
                        result, trace = None, []
                        permanent = publish(i, cut, "跨层快检")
                    else:
                        result,trace,_ = deliver(q,seg,library.pool,seed+97*i,split_end)
                    if result:
                        initial[i] = result
                        output(rd/f"区{i}/交付.json",result[0])
                    else:
                        failed = i
                        if not permanent:
                            permanent = publish(i, fast_district_disproof(q,seg,library.pool,
                                                min(end,monotonic()+4.8)), "交付失败")
                row["delivery"].append(dict(i=i,core="核心" in q,reserve="空地" in q,
                    passed=failed is None,trials=trace,seconds=monotonic()-t))
                if failed is not None:
                    break
            row["all_delivered"] = failed is None
            if failed is None:
                for i,result in initial.items():
                    folder = rd/f"区{i}/快扫"
                    state = scan(qs[i], result, library, seed+97*i,folder,end)
                    row["states"][i] = state
                    if state["joined"]:
                        cache.save(qs[i],outer[i],state)
                row["fast"] = list(row["states"])
                order = sorted((i for i in initial if not row["states"][i]["joined"]),
                               key=lambda i:(row["states"][i]["total"]-row["states"][i]["passed"],
                                             empty_cells(qs[i])/max(1,count(qs[i]))))
                row["deep_order"] = order
                for i in order:
                    now = monotonic()
                    stop = min(end,now+region_limit)
                    state,proof = region(qs[i],outer[i],seed+97*i,stop-min(5,(stop-now)*.09),
                                rd/f"区{i}",library,stop,initial=initial[i])
                    before = row["states"][i]
                    if state and (state["joined"] or state["machines"] >= before["machines"]):
                        row["states"][i] = state
                    if state and state["joined"]:
                        cache.save(qs[i],outer[i],state)
                    else:
                        permanent = publish(i, fast_district_disproof(qs[i],outer[i],library.pool,
                                              min(end,monotonic()+4.8)), "深攻退出")
                        failed = i
                        break
                if failed is None:
                    whole,row["final_join"] = combine(root,plan,row["states"],end,seed,rd/"合拢")
                    row["accepted"] = bool(whole)
                    if not whole:
                        failed = row["final_join"][-1].get("i",0) if row["final_join"] and isinstance(row["final_join"][-1],dict) else 0
            if failed is not None:
                row["failed"] = failed
                if not permanent:
                    avoid.append((turn+6,avoid_rule(qs[failed])))
                    row["avoided"] = failed
        if k == 2:
            states = [s for s in row["states"] if s]
            score = (sum(d["passed"] for d in row["delivery"]),
                     sum(s["joined"] for s in states), sum(s["machines"] for s in states),
                     sum(s["passed"] for s in states))
            if method == "竖带":
                stalled = 0
            elif plan and (best_horizontal is None or score > best_horizontal):
                best_horizontal, stalled = score, 0
            else:
                stalled += 1
            row.update(horizontal_best=best_horizontal, horizontal_stalled=stalled)
        row["seconds"] = monotonic()-tick
        log(dest/"外循环.jsonl",**row)
        if whole:
            return turn,(root,whole,rd/"合拢/全厂")
    return turn,None
