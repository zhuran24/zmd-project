"""只读取各案现场，在独立单核运行中验图和重建证明。"""
import argparse
from collections import Counter
from functools import lru_cache
import json
import os
from pathlib import Path
import sqlite3
from time import monotonic
import zlib

from common_u import HERE, RUN, OK, count, digest, output, read, solve
from audit_pretable import database, decide, require
from audit_unshackled import check_map, signature
from experiment import CASES
from gate import historical, archived_rules, positives, test
from library import assert_proof, covers, variants
from report_u import entries
from split_u import LeafAllocation, topologies, tree_for


def resources(folder):
    cpus, scopes, hashes = set(), set(), set()
    rows = {}
    for case,(_,w,h,k,cap,seconds) in CASES.items():
        params = read(folder/case/"参数.json")
        cores = set(params["cpus"])
        require(not cores & cpus and len(cores)==params["workers"]==3,"席位重叠或数量不符")
        require(params["seconds"]==seconds and params["memory_max"] == 6*1024**3,"资源或时限不符")
        require(params["cgroup"] not in scopes,"共用了计算域")
        scopes.add(params["cgroup"])
        cpus.update(cores)
        for filename, checksum in params["sources"].items():
            require(digest((HERE/filename).read_text())==checksum, ("源码指纹",filename))
        require(read(folder/case/"空库.json")==dict(永久割=0,叶见证=0,大区=0),"启动库非空")
        peak=read(folder/case/"资源.json")["peak"]
        require(0 < peak <= params["memory_max"], "内存高水位异常")
        hashes.add(digest(params["sources"]))
        rows[case] = dict(cpus=sorted(cores), memory=params["memory_max"], seconds=seconds,
                          sources=digest(params["sources"]),peak=peak)
    require(len(hashes)==1,"四案源码不同")
    return rows


def inspect_maps(folder):
    result, kinds = [], Counter()
    paths = sorted([*folder.rglob("sealed.json"), *folder.rglob("封口.json")])
    for path in paths:
        q,_,info = check_map(path)
        kind = ("叶" if path.name=="sealed.json" else "缩框" if "缩框" in path.parts
                else "整图" if path.parent.name=="全厂" else "大区")
        kinds[kind] += 1
        result.append(dict(info,kind=kind, core="核心" in q, reserve="空地" in q))
    require({p.parent for p in paths} == {p.parent for p in folder.rglob("见证.json")},
            "落盘见证和封口清单未一一对应")
    for case in CASES:
        case_dir=folder/case
        by_path = {r["path"]:r for r in result}
        res=read(case_dir/"结果.json")
        require(res["minimum"]==min(res["successes"],key=lambda r:r["area"],default=None),"最小框记账不符")
        for row in res["successes"]:
            path=RUN/row["path"]
            q=read(path/"合同.json")
            require(q["框"][2:]==[row["width"],row["height"]] and
                    q["规格"]==read(case_dir/"参数.json")["题目"]["规格"] and
                    row["path"]+"/封口.json" in by_path,"有整图缺物证")
            if "核心" in q:
                for name in ("满仓恢复","双品验收","高容谷地电池验收","精选荞愈胶囊验收"):
                    require((path/(name+".json")).is_file(),"缺动态报告")
    output(folder/"验图.json",result)
    return kinds


@lru_cache(None)
def inner_rows(folder):
    return {r["turn"]:r for r in entries(folder/"内循环.jsonl")}


def source(case, key, rule, ev, src):
    folder = RUN/src["path"]
    i=src["i"]
    plan=read(folder/"分法.json")
    require(folder.is_relative_to(case) and src["engine"]=="CP-SAT" and digest(rule)==key
            and plan["blocks"][i]==src["q"] and plan["segments"][i]==src["segments"]
            and covers(rule,src["q"]), ("来源合同不符",key))
    assert_proof(rule,ev)
    from library_soft import profile
    p=profile(src["q"])
    require(p["fixture"]==rule["fixture"] and all(rule[a] in (None,p[a]) for a in ("w","h")),
            "守卫几何域与原问不符")
    require(all(e.get("mode") in (None,"free","outside","self","L1","L2","L3","L4")
                for e in ev),"非严格问参与出割")
    if rule["level"]<=2:
        require(any(e.get("size")==[p["w"],p["h"]] and e["status"]=="INFEASIBLE" and
                    e["loads"]==p["loads"] for e in ev),"快筛原尺寸或负荷证据不符")
        if rule["level"]==1:
            require(rule["shapes"]==p["shapes"],"机身库存与原问不符")
        else:
            require(rule["roles"]==p["roles"] and rule["double"]==p["double"] and
                    rule["loads"] in (p["loads"],[0]*8),"角色或负荷消融与原问不符")
    else:
        require(rule["specs"]==p["specs"] and (rule["level"]==3 or rule["face"]==p["face"]),
                "精确守卫与原问不符")
    if folder.name=="快扫":
        row=read(folder/"快扫.json")[i]
        cuts, screens, asks=row["cuts"],row["screens"],[]
    else:
        row=inner_rows(folder.parent)[int(folder.name[1:])]
        cuts,screens=row["cuts"], row["screens"][i]
        asks=[e for c in row["checks"] if c["i"]==i for e in c["asked"]]
    require(key in cuts,"来源轮未记出割")
    if rule["level"]<=2 and not any(e.get("mode") for e in ev):
        require(screens[rule["level"]-1]=="INFEASIBLE","首问状态不符")
    else:
        require(all(e in asks for e in ev),"证据链与精解原问不合")


def independent_domain(q):
    # 独立枚举每个非对称节点的两种左右次序，再与在线拓扑逐棵树对账。
    from layout import topology
    from math import ceil
    from common_u import body_area
    base=max(2,ceil(count(q)/6),ceil(body_area(q)/125))+("核心" in q)+("空地" in q)
    found=set(topologies(q))
    expected=set()
    for m in sorted({base,min(8,base+1)}):
        for name in ("A1","A2","A1转","A2转"):
            def visit(t):
                if t is None:
                    return {None}
                axis=t[0]^name.endswith("转")
                return {(axis,a,b) for left in visit(t[1]) for right in visit(t[2])
                        for a,b in ((left,right),(right,left))}
            expected.update((m,tree) for tree in visit(topology(m,name.removesuffix("转"))))
    actual={(m,tree_for(m,name)) for m,name in found}
    require(len(found)==len(actual) and actual==expected,"叶数或镜像拓扑覆盖不全")
    return {f"{m}/{t}" for m,t in found}


def replay_rounds(folder):
    """从逐叶清单重算各快照，重放未验通数和均衡排序。"""
    from balance import empty_cells
    from split_u import leaf_kind, fixtures, contains
    counters=Counter()
    for case in CASES:
        path=folder/case
        for row in entries(path/"外循环.jsonl"):
            if "cross_macro" not in row:
                continue
            rd=path/f'轮{row["turn"]:04}'
            p=read(rd/"一级.json")
            require(sum(count(q) for q in p["blocks"])==count(p["parent"]), "一级库存不守恒")
            for event in row["delivery"]:
                if not event["passed"]:
                    require(row["avoided"]==event["i"] and not row["fast"],"二级失败后未回避或已开始快扫")
                    continue
                i=event["i"]
                src=rd/f"区{i}/交付.json"
                if not src.exists():
                    require(any(v["i"]==i for v in row["reused"]),"交付分法缺失")
                    continue
                split=read(src)
                parent=p["blocks"][i]
                require((len(split["blocks"]),split["topology"]) in topologies(parent),"拓扑越域")
                for child in split["blocks"]:
                    leaf_kind(child)
                    require(all(contains(child["框"],f) for _,_,f in fixtures(child)),"设施包络未完整交付")
                counters["交付分法"]+=1
            if not row.get("all_delivered"):
                continue
            k=len(p["blocks"])
            require(len(row["fast"])==len(row["delivery"])==k and all(d["passed"] for d in row["delivery"]),
                    "非全区轮进入快扫榜")
            for state in [*row["fast"],*row["states"]]:
                loc=RUN/state["path"]
                sub=read(loc/"分法.json")
                ids=state["verified"]
                require(len(set(ids))==state["passed"]==len(ids) and len(sub["blocks"])==state["total"] and
                        state["machines"]==sum(count(sub["blocks"][i]) for i in ids) and state["cross"]==sub["cross"],
                        "同轮台数、叶数或跨带数不符")
                if state["joined"]:
                    require((loc/"对口/大区/封口.json").exists() and state["total"]==len(ids),
                            "无完整区实物")
                else:
                    require(all((loc/f"叶{i}/sealed.json").exists() for i in ids),"通过叶缺零步图")
            order=sorted((i for i,s in enumerate(row["fast"]) if not s["joined"]),
                         key=lambda i:(row["fast"][i]["total"]-row["fast"][i]["passed"],
                                       empty_cells(p["blocks"][i])/max(1,count(p["blocks"][i]))))
            # Ties with identical slack may follow the original facility-first order.
            key=lambda i:(row["fast"][i]["total"]-row["fast"][i]["passed"],
                          empty_cells(p["blocks"][i])/max(1,count(p["blocks"][i])))
            require(set(order)==set(row["deep_order"]) and list(map(key,order))==list(map(key,row["deep_order"])),
                    "深攻顺序不符")
            for i,s in enumerate(row["fast"]):
                checks=rd/f"区{i}/快扫/快扫.json"
                if checks.exists():
                    scan=read(checks)
                    require(len(scan)==s["total"] and {j for j,c in enumerate(scan) if c["passed"]}==set(s["verified"]),
                            "快扫未逐叶记账")
                    counters["预算截止前未启动摆块"]+=sum(not c["cache"] and not c["searched"] and
                                    "INFEASIBLE" not in c["screens"] for c in scan)
            counters["全区交付轮"]+=1
    require(counters["预算截止前未启动摆块"]==0,"有全区轮未扫完全厂")
    return counters


def replay_separation(case):
    """Rebuild the complete published guard prefix at each accepted solve."""
    from contextlib import closing
    from library_soft import matches, profile
    with closing(sqlite3.connect(f"file:{case/'永久割.sqlite'}?mode=ro", uri=True)) as db:
        rules = [(key, list(variants(json.loads(rule)))) for key, rule in
                 db.execute("SELECT id,rule FROM cuts ORDER BY rowid")]
    counts = Counter()
    def check(plan, t):
        size = t["pool"]
        require(0 <= size <= len(rules) and t["status"] in OK and
                1 <= len(t["rounds"]) <= 9 and t["rounds"][-1]["violated"] == [],
                "交付缺完整分离记录")
        prefix = rules[:size]
        require(set(t["installed"]) <= {key for key, _ in prefix}, "安装了未发布的割")
        for child in plan["blocks"]:
            prof = profile(child)
            require(not any(matches(v, prof) for _, vs in prefix for v in vs),
                    "交付合同命中当时的完整割库")
            counts["leaves"] += 1
        counts["plans"] += 1
    for row in entries(case/"外循环.jsonl"):
        rd = case/f'轮{row["turn"]:04}'
        for delivery in row["delivery"]:
            path = rd/f'区{delivery["i"]}/交付.json'
            if path.is_file():
                check(read(path), delivery["trials"][-1])
    for path in case.glob("轮*/区*/内循环.jsonl"):
        for r in entries(path):
            if r["status"] in OK:
                check(read(path.parent/f'内{r["turn"]:02}'/"分法.json"), r)
    return counts


def inner_limits(folder):
    from common_u import wall_cells
    from contracts import shape_counts
    counts=Counter()
    for path in sorted(folder.glob("*/轮*/区*/内循环.jsonl")):
        rows=entries(path)
        require(len(rows)<=72,"区内总轮超过 72")
        active=[]
        deep=0
        for row in rows:
            window=[entry for entry,_ in active[-8:]]
            require(window==row["local_rules"] and row["local"]==len(window)
                    and row["clean"]==(not window),"短期规避窗口或干净标记不符")
            if row["status"] in OK:
                plan=read(path.parent/f'内{row["turn"]:02}'/"分法.json")
                for old,method in active[-8:]:
                    q=old["q"]
                    counts["跨拓扑规避重用"]+=plan["topology"]!=method
                    for child in plan["blocks"]:
                        dominates=(child["框"][2]<=q["框"][2] and child["框"][3]<=q["框"][3]
                                   and wall_cells(child)>=wall_cells(q)
                                   and all(a>=b for a,b in zip(shape_counts(child),shape_counts(q))))
                        require(not dominates,"已交付拓扑违反当前短期规避")
                rejected=bool(row["live_hits"]) or any("INFEASIBLE" in v for v in row["screens"])
                deep+=not rejected
                require(row["deep_turns"]==deep<=24,"深解配额与预筛记录不符")
                counts["预筛退回"]+=rejected
                for entry in row["added_conditions"]:
                    i=entry["i"]
                    require(entry["q"]==plan["blocks"][i] and any(
                        c["i"]==i and not c["passed"] and any(a.get("mode")==entry["mode"]
                        and a.get("status")=="UNKNOWN" for a in c["asked"]) for c in row["checks"]),
                        "临时条件缺原问")
                    active.append((entry,plan["topology"]))
                    counts["短期规避"]+=1
        counts["总内轮"]+=len(rows)
        counts["实解内轮"]+=deep
    return counts


def wall_replay(truth):
    from types import SimpleNamespace
    from common_u import cp,walls
    from contracts import shape_counts
    result=Counter()
    for key,q in truth.items():
        x,y,w,h=q["框"]
        j=object.__new__(LeafAllocation)
        j.p,j.ox,j.oy=q,x,y
        j.m=cp.CpModel()
        j.layout=SimpleNamespace(w=w,h=h)
        j.g=SimpleNamespace(bounds=[(0,0,w,h)])
        j.width,j.height=[j.var(w,w)],[j.var(h,h)]
        j.shape=[[j.var(n,n) for n in shape_counts(q)]]
        j.thresholds={}
        j.wallcounts=[[1 for _ in walls(q)]]
        j.fit_walls()
        _,st=solve(j.m,monotonic()+3,workers=1,first=True)
        require(st in OK,("贴墙编译模型拒绝正例或未决",key,st))
        result[st]+=1
    return result


def guard_status(rule,seconds):
    from screens_soft import free_pack,free_edge_proof
    from wiring import own,OpenPower,local
    w,h=rule["w"] or 70,rule["h"] or 70
    f=rule["fixture"]
    if rule["level"] in (1,2):
        fixed=[(0,t,1,3) if side=="左" else (t,depth,3,1)
               for side,t,_,depth in f["walls"]]
        if f["core"]:
            fixed.append((*f["core"]["位置"],9,9))
        if f["reserve"]:
            fixed.append((*f["reserve"],6,6))
        if rule["level"]==1:
            return free_pack(w,h,rule["shapes"],fixed,seconds)
        return free_edge_proof(w,h,rule["roles"],rule["loads"],fixed,
                               rule["double"],seconds,wall_ports=f["walls"])
    q=dict(版本=1,框=[0,0,w,h],规格=rule["specs"],过界带=[])
    if rule["level"]==3:
        return own(q,seconds,workers=1)
    if f["core"]:
        q["核心"]=f["core"]
    if f["reserve"]:
        q["空地"]=f["reserve"]
    if f["walls"]:
        q["墙口"]=[dict(边=s,起=t,矿=ore,数=1) for s,t,ore,depth in f["walls"]]
    q["过界带"]=[dict(边=s,向=io,货=item,速=rate) for s,io,item,rate,n in rule["face"]
                  for _ in range(n)]
    until=monotonic()+seconds
    b=OpenPower(local(q),False,direct=True)
    return solve(b.m,until,1009,1,True)[1]


def cold_leaves(folder,db,all_rules):
    from collections import defaultdict
    from random import Random
    from audit_unshackled import cold
    from screens_soft import empty
    groups=defaultdict(list)
    canonical=set()
    for k,(r,_,_) in sorted(db.items()):
        signature=min(digest(v) for v in variants(r))
        if signature not in canonical:
            groups[r["level"]].append(k)
            canonical.add(signature)
    rng=Random(317)
    selected=[]
    for level,keys in sorted(groups.items()):
        candidates=[k for k in keys if empty(db[k][0]["fixture"]) and len(list(variants(db[k][0])))==2]
        selected.append(rng.choice(candidates or keys))
    rest=sorted(canonical_key for keys in groups.values() for canonical_key in keys if canonical_key not in selected)
    selected+=rng.sample(rest,min(len(rest),25-len(selected)))
    records=[]
    def prove(r):
        trials=decide(lambda sec:guard_status(r,sec))
        require(trials[-1]["status"]=="INFEASIBLE",("守卫冷证未通过",r,trials))
        return trials
    diagnostics=[]
    for k in selected:
        r,_,src=db[k]
        record=dict(id=k,level=r["level"],source=src["path"],guard=prove(r),
                    outside=decide(lambda sec:cold(src,True,sec)),
                    free=decide(lambda sec:cold(src,False,sec)))
        records.append(record)
        if empty(r["fixture"]) and len(list(variants(r))) > 1:
            diagnostics.append((k,r,"本批抽样"))
        output(folder/"抽样冷核.json",records)
    for level in (3,4):
        if not any(r["level"]==level for _,r,_ in diagnostics):
            opts=[(k,r) for k,r in sorted(all_rules.items()) if r["level"]==level
                  and empty(r["fixture"]) and len(list(variants(r)))==2]
            k,r=rng.choice(opts)
            diagnostics.append((k,r,"额外本批" if k in db else "额外历史"))
    diagonal=[]
    for k,r,kind in diagnostics:
        # Independently reflect the serialized guard and build a new CP model.
        mapped=dict(r,w=r["h"],h=r["w"])
        if "loads" in r:
            mapped["loads"] = [r["loads"][offset+j] for offset in (6,4,2,0) for j in (0,1)]
        if "face" in r:
            sides={"左":"上","上":"左","下":"右","右":"下"}
            mapped["face"]=sorted([[sides[s],*rest] for s,*rest in r["face"]])
        require(mapped in list(variants(r)),"运行时漏装转置")
        diagonal.append(dict(id=k,level=r["level"],source=kind,guard=mapped,tests=prove(mapped)))
    output(folder/"转置冷核.json",diagonal)
    return records,dict(total=len(diagonal),levels=dict(Counter(r["level"] for r in diagonal)),
                        statuses=dict(Counter(r["tests"][-1]["status"] for r in diagonal)))


def macro_cold(folder, case_dbs):
    records=[]
    for case,db in case_dbs.items():
        root=folder/case
        outer={r["turn"]:r for r in entries(root/"外循环.jsonl")}
        for logrow in entries(root/"永久大区割.jsonl"):
            turn,c=logrow["turn"],logrow["cut"]
            idx,q,seg=c["i"],c["q"],c["segments"]
            loc=root/f"轮{turn:04}"
            p=read(loc/"一级.json")
            require(c["engine"]=="CP-SAT" and c["kind"]=="trees" and
                    p["blocks"][idx]==q and p["segments"][idx]==seg,"大区证明源不符")
            require(set(c["evidence"])==independent_domain(q),"大区割漏证拓扑")
            record=dict(case=case,turn=turn,i=idx,tests={})
            for key,e in c["evidence"].items():
                require(key==f'{e["m"]}/{e["method"]}' and e["status"]=="INFEASIBLE"
                        and e["clean"] and e["engine"]=="CP-SAT","拓扑证据不合")
                if "turn" in e:
                    candidates=inner_rows(loc/f"区{idx}")[e["turn"]]["trials"]
                else:
                    candidates=[r for d in outer[turn]["delivery"] if d["i"]==idx for r in d["trials"]]
                require(any((r["m"],r["method"])==(e["m"],e["method"])
                        and r["clean"] and not r["local"] and r["installed"] == e["ids"]
                        and r["status"]=="INFEASIBLE" for r in candidates),"拓扑原问缺失或带临时条件")
                joint=LeafAllocation(q,seg,e["m"],e["method"],[db[j][0] for j in e["ids"]])
                joint.m.clear_objective()
                tests=decide(lambda sec:solve(joint.m,monotonic()+sec,1009,1,True)[1])
                record["tests"][key]=tests
                require(tests[-1]["status"]=="INFEASIBLE",("大区冷证未通过",case,turn,key,tests))
            records.append(record)
    output(folder/"大区冷核.json",records)
    return records


def physics_gate(truth):
    """保留原时限计数，单席延长重建未决正例，严格否决一律计为误杀。"""
    from unittest.mock import patch
    import gate
    from contracts import shape_counts
    from screens_soft import quick,obstacles,free_pack,free_edge_proof,roles,loads,half,fixture
    pending=[]
    def trace(q,level,ablate=False):
        result=quick(q,level,ablate)
        if result[0] in ("UNKNOWN","SKIPPED"):
            pending.append((q,level,result[0]))
        return result
    with patch.object(gate.archive,"quick",trace):
        data=test(truth,[])
    extra=Counter()
    for q,level,initial in pending:
        w,h=q["框"][2:]
        if level==1:
            result=free_pack(w,h,shape_counts(q),obstacles(q),3)
        else:
            result=free_edge_proof(w,h,roles(q),loads(q),obstacles(q),half(q),3,
                                   wall_ports=fixture(q)["walls"])
        extra[f"L{level}-{initial}-{result}"]+=1
        if result=="INFEASIBLE":
            data["failures"].append([digest(q),"延长快筛",level])
    data["retry"]=dict(extra)
    return data


def historical_physics(folder,truth):
    """历史合同冻结后可提前跑物理门禁，新割仍须逐条匹配完整并集。"""
    import ortools
    import gate, pretable, wall, screens_soft
    context=digest([sorted(truth),ortools.__version__,
                    [digest(Path(f).read_text()) for f in
                     (gate.__file__,gate.archive.__file__,pretable.__file__,wall.__file__,screens_soft.__file__,
                      HERE/"split_u.py",Path(__file__))],
                    [digest(read(folder/f)) for f in ("裸机身包络.json","混装包络证明.json")]])
    path=folder/"历史物理门禁.json"
    if path.exists():
        data=read(path)
        if data["context"]==context and not data["gate"]["failures"] and data["gate"]["n"]==len(truth):
            return data
    data=dict(context=context,gate=physics_gate(truth),wall=wall_replay(truth))
    require(not data["gate"]["failures"],"历史物理门禁误杀")
    output(path,data)
    return data


def union_gate(old,new,all_rules,folder):
    from library import profile, matches
    frozen=historical_physics(folder,old)
    recent={k:q for k,q in new.items() if k not in old}
    physics=physics_gate(recent)
    states=Counter(frozen["gate"]["statuses"])+Counter(physics["statuses"])
    failures=list(physics["failures"])
    guards=[v for r in all_rules.values() for v in variants(r)]
    for key,q in (old|new).items():
        p=profile(q)
        if any(matches(v,p) for v in guards):
            failures.append([key,"永久叶割"])
    return (dict(n=len(old|new),guards=len(all_rules),variants=len(guards),statuses=states,failures=failures,
                 retry=Counter(frozen["gate"]["retry"])+Counter(physics["retry"]),
                 walls=frozen["gate"]["walls"]+physics["walls"],
                 covered=frozen["gate"]["covered"]+physics["covered"]),
            Counter(frozen["wall"])+wall_replay(recent))


def audit(batch):
    require(Path(batch).name==batch and batch not in (".","..",""),"非法批次")
    require(len(os.sched_getaffinity(0))==1,"独立冷核需单席")
    folder=RUN/batch
    stats=dict(resources=resources(folder))
    stats["rounds"]=replay_rounds(folder)
    stats["inner"]=inner_limits(folder)
    stats["separation"]={c:replay_separation(folder/c) for c in CASES}
    stats["maps"]=inspect_maps(folder)
    stats["unit_maps"]=[check_map(f)[2] for f in sorted((RUN/"单测实物").rglob("sealed.json"))]
    print("独立零步重验",stats["maps"],flush=True)
    old=historical()
    new=positives(folder)
    extras=positives(RUN/"单测实物")
    union=old | new | extras
    require(set(old)=={digest(q) for q in read(folder/"门槛正例.json")} and len(old)==3672,
            "历史门禁快照不同")
    all_rules=archived_rules()
    history_keys={min(digest(v) for v in variants(r)) for r in all_rules.values()}
    dbs, unique, levels = {}, {}, Counter()
    for case in CASES:
        root=folder/case
        db=dbs[case]=database(root)
        unique.update(db)
        for key,(r,ev,src) in db.items():
            source(root,key,r,ev,src)
            levels[r["level"]]+=1
            all_rules[key]=r
        with sqlite3.connect(f"file:{root/'叶见证.sqlite'}?mode=ro",uri=True) as conn:
            for blob, in conn.execute("SELECT payload FROM witnesses"):
                q=json.loads(zlib.decompress(blob))[0]
                require(digest(q) in new,"缓存实物缺验图")
    stats.update(historical=len(old),batch=len(new),unique=len(union),new=len(set(new)-set(old)),
                 unit_contracts=len(extras),levels=levels,leaf_sources=sum(levels.values()),heuristic_cuts=0,workers=1)
    novel={k:row for k,row in unique.items() if min(digest(v) for v in variants(row[0])) not in history_keys}
    samples,diagonals=cold_leaves(folder,novel,all_rules)
    stats["diagonals"]=diagonals
    stats["novel"]=len(novel)
    statuses=Counter(tests[-1]["status"] for r in samples for tests in (r["guard"],r["outside"],r["free"]))
    stats.update(sample=len(samples),cold=statuses)
    macros=macro_cold(folder,dbs)
    stats.update(macro_sources=len(macros),macro_models=sum(len(m["tests"]) for m in macros))
    gate,stats["wall_replay"]=union_gate(old,new | extras,all_rules,folder)
    points=set()
    for gen in ("匀余两级","松绑两级","消融宽割","预表合拢","双引擎合拢","逐区合拢","按机匀区","全区交付","软均宽割"):
        for f in RUN.with_name("分块迭代-"+gen).rglob("永久叶割.jsonl"):
            points.update(signature(e["rule"]["q"]) for e in entries(f))
    point_hits=points.intersection(signature(q) for q in union.values())
    stats.update(gate=gate,historical_points=len(points),point_hits=sorted(point_hits))
    require(not gate["failures"] and not point_hits,"合同门禁误杀")
    require(len(samples)==25 and statuses=={"INFEASIBLE":75},"单核叶割证明未齐")
    output(folder/"独立复核.json",stats)
    print(json.dumps(stats,ensure_ascii=False),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("batch")
    parser.add_argument("--历史门禁",action="store_true")
    args=parser.parse_args()
    if args.历史门禁:
        require(len(os.sched_getaffinity(0))==1,"历史门禁需单席")
        print(historical_physics(RUN/args.batch,historical()),flush=True)
    else:
        audit(args.batch)
