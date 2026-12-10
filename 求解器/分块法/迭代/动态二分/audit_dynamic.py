"""正式记录的只读冷核。在独立单核进程中重建物理模型并重跑模拟器。"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import zlib
from subprocess import run
from time import monotonic

from common_u import (HERE, RUN, SIDES, SIM, OK, count, digest, output, read,
                      rect_cells, solve, step)
from experiment import CASES
from gate import archived_rules, historical, positives, test
from library_soft import CutPool, assert_proof, covers, profile, variants
from split_u import BinarySplit
from audit_unshackled import signature


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def events(path):
    if path.exists():
        with path.open() as stream:
            yield from (json.loads(line) for line in stream if line.strip())


def decide(ask):
    trials=[]
    for sec in (5,20,90):
        started=monotonic()
        st=ask(sec)
        trials.append(dict(status=st,seconds=monotonic()-started,budget=sec))
        if st!="UNKNOWN":
            break
    return trials


def check_map(path):
    folder=path.parent
    doc=read(path)
    rec=read(folder/"合同.json")
    q=rec.get("q",rec)
    witness=read(folder/"见证.json")
    inside=witness["施工清单"]["施工"]
    require(doc["施工"][:len(inside)]==inside and doc["开局"]==witness["施工清单"]["开局"],
            "实物与见证不一致")
    data=json.loads(run([SIM,path,"--走","0"],capture_output=True,timeout=20,check=True).stdout)
    rows=data["摆件"]
    require(len(rows)==len(doc["施工"]),"施工件数")
    frame=rect_cells(q["框"])
    vacant=rect_cells([*q["空地"],6,6]) if "空地" in q else set()
    used=set()
    specs=Counter()
    ext=[]
    for i,(piece,state) in enumerate(zip(doc["施工"],rows,strict=True)):
        body=rect_cells(state["矩形"])
        require(not used & body,"占地重叠")
        used.update(body)
        if i<len(inside):
            require(body<=frame and not body & vacant and state["有电"] is not False,"占地或电力")
            if piece["种类"][0]=="制造":
                require(state["有电"] is True,"制造机无电")
                specs[piece["名"].split("/")[-1].split("@")[0].removesuffix("双口")]+=1
        else:
            require(not body & frame,"封口入框")
            if piece["种类"]==["供电桩"]:
                ext.append(piece["位置"])
    require(specs==Counter(q["规格"]),"库存")
    require(sorted(ext)==sorted(witness.get("现有桩",[])),"实借桩")
    contacts={(tuple(p["格"]),p["边"],p["出"]) for row in rows for p in row["端口"] if p["接通"]}
    def connected(c,d,out):
        c=tuple(c)
        require((c,SIDES[d],out) in contacts and (step(c,d),SIDES[(d+2)%4],not out) in contacts,
                "接点未在模拟器中双向接通")
    pins=witness["实际格位"]
    tag=lambda r: (r["边"],r["向"],r["货"],r["速"])
    require(Counter(map(tag,pins))==Counter(map(tag,q["过界带"])),"端口货速")
    for p in pins:
        connected(p["位置"],SIDES.index(p["边"]),p["向"]=="出")
    for r in rec.get("segments",[]):
        require(sum(tag(p)==(r["side"],r["io"],r["item"],r["rate"]) and p["格"] in r["slots"]
                    for p in pins)==r["n"],"分段配额")
    if (folder/"接缝.json").exists():
        for seam in read(folder/"接缝.json"):
            c=tuple(seam["发送格"])
            n=next(tuple(t) for t in seam["格"] if tuple(t)!=c)
            connected(c,next(d for d in range(4) if step(c,d)==n),True)
    return dict(path=str(path.relative_to(RUN)),n=count(q),signature=digest(q),
                image=digest(doc),donated=len(ext),status="PASS")


def resources(folder):
    rows={}
    for case,(_,w,h,k,cap,budget) in CASES.items():
        d=folder/case
        p=read(d/"参数.json")
        r=read(d/"资源.json")
        require(read(d/"空库.json")==dict(永久割=0,叶见证=0,大区=0),"非空启动")
        require(p["seconds"]==budget and p["k"]==k and p["cap"]==cap,"实验参数")
        require(len(set(p["cpus"]))==3 and p["cpus"]==r["cpus"],"CPU 席位")
        require(0<r["peak"]<=p["memory_max"]==6*1024**3,"内存边界")
        require(all(digest((HERE/f).read_text())==v for f,v in p["sources"].items()),"运行源码指纹改变")
        rows[case]=dict(start=p["start"],end=r["end"],cpus=r["cpus"],peak=r["peak"],budget=budget)
        cols=read(d/"结果.json")["columns"]
        require([x["width"] for x in cols]==(list(range(36,27,-1)) if k<3 else [70]),"列未跑齐")
    for t in (r["start"] for r in rows.values()):
        active=[r for r in rows.values() if r["start"]<=t<r["end"]]
        ids=[cpu for r in active for cpu in r["cpus"]]
        require(len(ids)==len(set(ids))<=12 and len(active)<=4,"同时段超出资源")
    return rows


def wall_replay(truth):
    from types import SimpleNamespace
    from common_u import cp,walls
    from contracts import shape_counts
    result=Counter()
    for key,q in truth.items():
        x,y,w,h=q["框"]
        j=object.__new__(BinarySplit)
        j.proof_mode=False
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
            return free_pack(w,h,rule["shapes"],fixed,seconds,wall_ports=f["walls"])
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
    from audit_exact import diagnose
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
                    outside=diagnose(src,True,decide),
                    free=diagnose(src,False,decide))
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



def physical_gate(truth):
    """预表遍历所有受当前库存支配的小库存；每个有效快筛另跑一次 CP。"""
    import gate
    from unittest.mock import patch
    from screens_soft import quick
    from screens_soft import free_pack,free_edge_proof,obstacles,fixture,roles,loads,half
    from contracts import shape_counts
    pending=[]
    def collect(q,level,ablate=False):
        result=quick(q,level,ablate)
        if result[0]=="UNKNOWN":
            pending.append((q,level))
        return result
    with patch.object(gate.archive,"quick",collect):
        data=test(truth)
    retry=Counter()
    for q,level in pending:
        w,h=q["框"][2:]
        for seconds in (3,10):
            if level==1:
                st=free_pack(w,h,shape_counts(q),obstacles(q),seconds,wall_ports=fixture(q)["walls"])
            else:
                st=free_edge_proof(w,h,roles(q),loads(q),obstacles(q),half(q),seconds,
                                   wall_ports=fixture(q)["walls"])
            if st!="UNKNOWN":
                break
        retry[f"L{level}-{st}"]+=1
        if st=="INFEASIBLE":
            data["failures"].append([digest(q),"延长快筛",level])
    data["retry"]=dict(retry)
    require(not data["failures"],("物理门禁",data["failures"][:3]))
    return dict(gate=data,wall=wall_replay(truth))


def historical_gate(folder,truth):
    import ortools
    from gate import archive
    import pretable,wall,screens_soft
    key=digest([sorted(truth),ortools.__version__,[digest(Path(p).read_text()) for p in
               (Path(__file__),HERE/"split_u.py",archive.__file__,pretable.__file__,
                wall.__file__,screens_soft.__file__)],
                [digest(read(folder/name)) for name in ("混装包络证明.json","裸机身包络.json")]])
    path=folder/"历史物理门禁.json"
    if path.exists() and read(path)["key"]==key:
        return read(path)
    result=dict(key=key,**physical_gate(truth))
    output(path,result)
    return result


def source(root,key,rule,ev,src):
    origin=RUN/src["path"]
    require(origin.is_relative_to(root) and src["engine"]=="CP-SAT","来源")
    require(digest(rule)==key and covers(rule,src["q"]),"割未覆盖原问")
    require(read(origin/"证明.json")==dict(id=key,q=src["q"],segments=src["segments"],
                rule=rule,evidence=ev),"发布记录不同")
    node=read(origin/"结点.json")
    require(node["status"]=="INFEASIBLE" and node["q"]==src["q"] and node["segments"]==src["segments"],"结点原问不合")
    assert_proof(rule,ev)
    require(all(r.get("mode") in (None,"self","free","outside","L1","L2","L3","L4") for r in ev),
            "非法出割引擎")
    p=profile(src["q"])
    require(p["fixture"]==rule["fixture"] and all(rule[k] in (None,p[k]) for k in ("w","h")),"地界不符")
    lv=rule["level"]
    if lv in (1,2):
        require(any(r.get("size")==[p["w"],p["h"]] and r["status"]=="INFEASIBLE"
                    and r["loads"]==p["loads"] for r in ev),"缺原尺寸严格证明")
        require(any(r["status"]=="INFEASIBLE" and r["mode"] in (f"快筛{lv}",f"L{lv}") for r in
                    node["asked"] if "mode" in r and "status" in r),"快筛调用无严格证据")
        if lv==1:
            require(p["shapes"]==rule["shapes"],"裸机身不符")
        else:
            require(p["roles"]==rule["roles"] and p["double"]==rule["double"]
                    and rule["loads"] in (p["loads"],[0]*8),"匿名端口不符")
    else:
        require(p["specs"]==rule["specs"] and (lv==3 or p["face"]==rule["face"]),"规格或整面配额")
        for r in ev:
            if r["status"]=="INFEASIBLE":
                require(r in node["asked"],"精解调用未登记")


def district_cold(folder,dbs,truth):
    from district import guard_matches,orientations,proof_contract
    from common_u import sections
    all_rows=[]
    for case in CASES:
        for row in events(folder/case/"永久大区割.jsonl"):
            c=row["cut"]
            src=c["source"]
            origin=read(RUN/src["path"]/"结点.json")
            require(c["engine"]=="CP-SAT" and c["kind"]=="region_wide" and src["q"]==origin["q"]
                    and src["segments"]==origin["segments"],"大区来源")
            require(origin["trials"] and origin["trials"][-1]["avoid"]==0
                    and all(t["status"]=="INFEASIBLE" for t in origin["trials"][-1]["directions"]),
                    "现场非干净双向证死")
            tests=[]
            for r,proof in zip(orientations(c["kind"],c["rule"]),c["evidence"],strict=True):
                require(set(proof)=={"2/竖带","2/横带"},"二分树域不全")
                q=proof_contract(r)
                for key,e in proof.items():
                    require(e["clean"] and not e["local"] and e["status"]=="INFEASIBLE","局部规避污染证明")
                    m=BinarySplit(q,sections(q),key.split("/")[1],
                                  [dbs[case][k][0] for k in e["installed"]],proof_mode=True)
                    m.m.clear_objective()
                    trace=decide(lambda sec:solve(m.m,monotonic()+sec,1009,1,True)[1])
                    require(trace[-1]["status"]=="INFEASIBLE","二分域冷核未证死")
                    tests.append(dict(orientation=r,choice=key,trace=trace))
                require(not any(guard_matches("region_wide",r,p) for p in truth.values()),"大区割命中正例")
            all_rows.append(dict(case=case,rule=c["rule"],source=src["path"],tests=tests))
    output(folder/"大区冷核.json",all_rows)
    return len(all_rows),sum(len(r["tests"]) for r in all_rows)


def frontier_check(truth):
    """逐宽比较可排除的最大高度，相当于对整个矩形格点域逐点比较。"""
    from contracts import shape_counts
    from split_u import frontier_clauses
    from pretable import table
    from wall import bare_table
    shapes={tuple(shape_counts(q)) for q in truth.values()}|set(table())
    shapes.update(((8,0,0),(0,11,0),(0,0,14),(12,11,7),(30,0,0),(30,8,6)))
    for amount,raw in ((1,{s:r["impossible"] for s,r in table().items()}),(2,bare_table())):
        compiled=frontier_clauses(tuple(map(max,zip(*shapes))),amount)
        for inv in shapes:
            all_bounds=[(w,h) for s,bounds in raw.items() if all(a<=b for a,b in zip(s,inv))
                        for w,h in bounds]
            front=[(w,h) for s,w,h in compiled if all(a<=b for a,b in zip(s,inv))]
            def envelope(bounds):
                high=[-1]*71
                for w,h in bounds:
                    high[w]=max(high[w],h)
                for w in range(69,-1,-1):
                    high[w]=max(high[w],high[w+1])
                return high
            require(envelope(all_bounds)==envelope(front),(amount,inv,"包含子库存的前沿不等价"))
    return dict(shapes=len(shapes),over_six=sum(sum(s)>6 for s in shapes),
                largest=max(map(sum,shapes)),dimensions=2*len(shapes)*71*71,differences=0)


def audit(folder):
    stats=dict(resources=resources(folder))
    maps=[]
    roots=[folder,RUN/"单测实物"]
    for root in roots:
        paths=sorted([*root.rglob("sealed.json"),*root.rglob("封口.json")])
        require({p.parent for p in paths}=={p.parent for p in root.rglob("见证.json")},"落盘图与见证不对应")
        for path in paths:
            try:
                maps.append(check_map(path))
            except Exception as exc:
                raise ValueError(("零步复验失败",str(path.relative_to(RUN)))) from exc
    output(folder/"验图.json",maps)
    by_path={r["path"]:r for r in maps}
    from audit_handoff import replay,real_handoffs
    replay(folder)
    stats["handoffs"]=real_handoffs(folder,CASES)
    old=historical()
    new=positives(folder)|positives(RUN/"单测实物")
    truth=old|new
    require(len(old)==5868 and set(old)=={digest(q) for q in read(folder/"门槛正例.json")},"冻结快照")
    all_rules=archived_rules()
    old_keys={min(digest(v) for v in variants(r)) for r in all_rules.values()}
    unique,levels,dbs={},Counter(),{}
    for case in CASES:
        root=folder/case
        with closing(sqlite3.connect(f"file:{root/'永久割.sqlite'}?mode=ro",uri=True)) as db:
            dbs[case]={k:tuple(json.loads(s) for s in (r,e,src)) for k,r,e,src in db.execute(
                "SELECT id,rule,evidence,source FROM cuts ORDER BY id")}
        for k,(r,ev,src) in dbs[case].items():
            source(root,k,r,ev,src)
            unique[k]=(r,ev,src)
            levels[r["level"]]+=1
            all_rules[k]=r
        physical={(r["signature"],r["image"]) for r in maps if
                  r["path"].startswith(str(root.relative_to(RUN))+"/") and r["path"].endswith("sealed.json")}
        with closing(sqlite3.connect(f"file:{root/'叶见证.sqlite'}?mode=ro",uri=True)) as db:
            for blob, in db.execute("SELECT payload FROM witnesses"):
                q,_,_,doc=json.loads(zlib.decompress(blob))
                require((digest(q),digest(doc)) in physical,"叶库实物缺独立零步")
        for row in read(root/"结果.json")["successes"]:
            f=RUN/row["path"]
            require(row["path"]+"/封口.json" in by_path and read(f/"合同.json")["规格"]==
                    read(root/"参数.json")["题目"]["规格"],"整图无完整物证")
            if case.startswith("219"):
                require(all((f/(name+".json")).exists() for name in
                        ("满仓恢复","双品验收","高容谷地电池验收","精选荞愈胶囊验收")),"缺产率实测")
    novel={k:t for k,t in unique.items() if min(digest(v) for v in variants(t[0])) not in old_keys}
    require(len(novel)>=25,("相对历史新增叶割不足 25 条",len(novel)))
    samples,diagonals=cold_leaves(folder,novel,all_rules)
    statuses=Counter(t[-1]["status"] for r in samples for t in (r["guard"],r["outside"],r["free"]))
    require(len(samples)==25 and statuses=={"INFEASIBLE":75},("抽样冷证",statuses))
    pool=CutPool(all_rules.items())
    for k,q in truth.items():
        require(not pool.violations([q]),("永久叶割误杀",k))
    stats["anchor_queries"]=sum(any(t.get("model") for t in r[mode]) for r in samples for mode in ("outside","free"))
    stats["frontier"]=frontier_check(truth)
    stats["region_rules"],stats["region_cold"]=district_cold(folder,dbs,truth)
    oldgate=historical_gate(folder,old)
    freshgate=physical_gate({k:q for k,q in new.items() if k not in old})
    historical_points=set()
    for gen in ("匀余两级","松绑两级","消融宽割","预表合拢","双引擎合拢","逐区合拢","按机匀区",
                "全区交付","软均宽割","惰割调权","简标跨割"):
        for path in RUN.with_name("分块迭代-"+gen).rglob("永久叶割.jsonl"):
            historical_points.update(signature(e["rule"]["q"]) for e in events(path))
    require(not historical_points.intersection(signature(q) for q in truth.values()),"历史单点误杀")
    stats.update(historical=len(old),new=len(set(new)-set(old)),union=len(truth),maps=len(maps),
                 historical_points=len(historical_points),all_guards=len(all_rules),sources=sum(levels.values()),
                 levels=levels,novel=len(novel),cold=statuses,diagonals=diagonals,heuristic_cuts=0,
                 timeout_cuts=0,false_positives=0,gate_status=Counter(oldgate["gate"]["statuses"])+
                 Counter(freshgate["gate"]["statuses"]),retry=Counter(oldgate["gate"]["retry"])+
                 Counter(freshgate["gate"]["retry"]),wall=Counter(oldgate["wall"])+Counter(freshgate["wall"]))
    output(folder/"独立复核.json",stats)
    print(json.dumps(stats,ensure_ascii=False),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("batch")
    p.add_argument("--历史门禁",action="store_true")
    a=p.parse_args()
    require(len(os.sched_getaffinity(0))==1,"冷核须单核")
    if a.历史门禁:
        historical_gate(RUN/a.batch,historical())
    else:
        audit(RUN/a.batch)
