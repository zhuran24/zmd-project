"""只读逐刀和外轮记录，按实交合同独立计数，既不求解也不回灌。"""
from collections import Counter
from pathlib import Path
from statistics import median

from common_u import RUN, count, output, read, wall_cells
from contracts import shape_counts
from district import district_hits
from experiment import CASES
from audit_dynamic import events, require


def geometry(q):
    return (q["框"],shape_counts(q),wall_cells(q),len(q["过界带"]),
            "核心" in q,"空地" in q,
            any(q.get(k) for k in ("核心","空地","墙口","成品箱")))


def repeats(old, new):
    (_,_,W,H),sh,wall,port,core,reserve,fixture = old
    (_,_,w,h),s,b,p,c,r,_ = new
    fits = w<=W and h<=H or not fixture and w<=H and h<=W
    return fits and all(a>=z for a,z in zip(s,sh)) and b>=wall and p>=port and (
        not core or c) and (not reserve or r)


def recuts(root):
    totals = Counter()
    for f in root.rglob("结点.json"):
        node = read(f)
        if "leaf_growth" in node:
            require(node["leaf_growth"][1]>node["leaf_growth"][0],"满刀复证未见新割")
            totals["limit_checks"]+=1
            totals["limit_proved"]+=int(node["reason"]=="满刀新增叶割复证")
        earlier = []
        seams = set()
        for turn,event in enumerate(node["trials"]):
            totals["lazy_region_hits"] += sum(len(r.get("region_hits",[]))
                for d in event["directions"] for r in d.get("rounds",[]))
            if "children" not in event:
                continue
            totals["knives"] += 1
            plan = read(f.parent/f"刀{turn:02}/二分.json")
            children = list(map(geometry,plan["blocks"]))
            asked = {c["i"] for c in event["children"]}
            for i,child in enumerate(children):
                hits = [g for g in earlier if repeats(g,child)]
                if hits:
                    totals["proposed_again"] += 1
                    totals["asked_again"] += int(i in asked)
                    totals["same_box_asked"] += int(i in asked and any(
                        g[0]==child[0] and g[1]==child[1] for g in hits))
                point = (plan["topology"],tuple(plan["knives"]),i,tuple(plan["raw"][i]))
                totals["seam_repeat"] += int(point in seams)
            failed = [c for c in event["children"] if c["status"]!="FEASIBLE"]
            if failed:
                earlier.append(children[failed[0]["i"]])
                totals["failed_children"] += 1
            elif "join" in event and not node.get("chosen","").endswith(f"/刀{turn:02}"):
                i=event["children"][-1]["i"]
                seams.add((plan["topology"],tuple(plan["knives"]),i,tuple(plan["raw"][i])))
                totals["failed_seams"] += 1
    return totals


def scheduler(root,k):
    rows=list(events(root/"外循环.jsonl"))
    ledger=list(events(root/"永久大区割.jsonl"))
    cuts_by_turn={}
    for line in ledger:
        c=line["cut"]
        rd=Path(c["source"]["path"]).relative_to(root.relative_to(RUN)).parts[0]
        cuts_by_turn.setdefault(int(rd.removeprefix("轮")),[]).append(c)
    permanent,avoid=[],[]
    stats=Counter()
    durations=[]
    last_width=None
    for idx,row in enumerate(rows):
        turn=row["turn"]
        if last_width!=row["width"]:
            avoid=[]
            last_width=row["width"]
        avoid=[(expiry,q) for expiry,q in avoid if expiry>=turn]
        last=idx==len(rows)-1 or rows[idx+1]["width"]!=row["width"]
        rd=root/f"轮{turn:04}"
        if k>1:
            stats["pilot_hits"]+=len(row["upper"]["pilot_hits"])
            require(row["upper"]["cuts"]==len(permanent) and row["upper"]["avoid"]==len(avoid),
                    (root.name,turn,"一级守卫或有效期断路"))
        if (rd/"一级.json").is_file():
            qs=read(rd/"一级.json")["blocks"]
            if k>1:
                require(not list(district_hits(permanent,qs)),"一级重提已知永久守卫")
                for q in qs:
                    w,h=q["框"][2:]
                    for _,old in avoid:
                        W,H=old["框"][2:]
                        require(not (w<=W and h<=H and wall_cells(q)>=wall_cells(old) and
                                    all(a>=b for a,b in zip(shape_counts(q),shape_counts(old)))),
                                "一级滚动规避失效")
            screens=row["screens"]
            require([s["i"] for s in screens]==list(range(len(screens))),"一级快检漏区")
            if "screen_rejected" in row:
                require(screens[-1]==dict(i=row["screen_rejected"],status="INFEASIBLE")
                        and not row["states"] and not row["scan"],"快检证死后继续深攻")
                stats["screen_stops"]+=1
            else:
                require(len(screens)==k or last,"一级快检未跑齐")
                require(all(s["status"]!="INFEASIBLE" for s in screens),"快检证死未反馈")
            scan=row["scan"]
            deep=[s for s in row["states"] if s["phase"]=="深攻"]
            known={s["i"] for s in scan if s["status"]=="FEASIBLE"}
            good_scan=[s for s in scan if s["i"] in known]
            require(row["states"]==good_scan+deep,"同一轮重复计算扫到的区")
            order=sorted((i for i in range(k) if i not in known),key=lambda i:(count(qs[i]),i))
            require([s["i"] for s in deep]==order[:len(deep)],"深攻顺序错误")
            if k>=6 and "screen_rejected" not in row:
                require([s["i"] for s in scan]==list(range(len(scan))) and
                        (len(scan)==k or last and not deep),"快扫未完成就深攻")
                require(all(s["status"]=="FEASIBLE" for s in deep[:-1]),"首败后仍深攻")
                machines=sum(s["machines"] for s in good_scan)
                require(row.get("scan_machines",0)==machines,"快扫覆盖错账")
                stats["full_scans"]+=int(len(scan)==k)
                stats["scan_visits"]+=len(scan)
                stats["scan_closed"]+=len(known)
                stats["scan_peak"]=max(stats["scan_peak"],machines)
                if len(scan)==k:
                    durations.append(row["scan_seconds"])
            for s in deep:
                if s["status"]!="FEASIBLE" and k>1:
                    expiry=turn+(6 if k>=6 else 3)
                    avoid.append((expiry,qs[s["i"]]))
                    if k>=6:
                        require(row["first_failure"]==dict(i=s["i"],status=s["status"],expiry=expiry),
                                "首败有效期错误")
                        stats["deep_stops"]+=1
            stats["deep_visits"]+=len(deep)
            stats["deep_closed"]+=sum(s["status"]=="FEASIBLE" for s in deep)
            require(row["machines"]==sum(s["machines"] for s in row["states"])<=
                    sum(map(count,qs)) and row["joined"]==sum(s["status"]=="FEASIBLE"
                    for s in row["states"]),"同轮覆盖错误")
        permanent.extend(cuts_by_turn.get(turn,[]))
    return dict(stats,scan_median_s=median(durations) if durations else None)


def audit(folder):
    prev=RUN.with_name("分块迭代-动态二分")/"定稿五档"
    result={}
    for case,(_,_,_,k,_,_) in CASES.items():
        now=recuts(folder/case)
        require(not now["proposed_again"] and not now["seam_repeat"],(case,"重现已规避决策",now))
        result[case]=dict(before=recuts(prev/case),after=now,scheduler=scheduler(folder/case,k))
    output(folder/"逐刀与外轮复核.json",result)
    return result
