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
from audit_pretable import database, decide, cold_leaves, require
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
        hashes.add(digest(params["sources"]))
        rows[case] = dict(cpus=sorted(cores), memory=params["memory_max"], seconds=seconds,
                          sources=digest(params["sources"]))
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
    require(all(e.get("mode") not in ("摆块","fixed_poses") for e in ev),"非严格问参与出割")
    if folder.name=="快扫":
        row=read(folder/"快扫.json")[i]
        cuts, screens, asks=row["cuts"],row["screens"],[]
    else:
        row=inner_rows(folder.parent)[int(folder.name[1:])]
        cuts,screens=row["cuts"], row["screens"][i]
        asks=[e for c in row["checks"] if c["i"]==i for e in c["asked"]]
    require(key in cuts,"来源轮未记出割")
    if rule["level"]<=2:
        require(screens[rule["level"]-1]=="INFEASIBLE","首问状态不符")
    else:
        require(all(e in asks for e in ev),"证据链与精解原问不合")


def independent_domain(q):
    # 独立枚举每个非对称节点的两种左右次序，再与在线拓扑逐棵树对账。
    from layout import topology
    from math import ceil
    from common_u import body_area
    base=max(2,ceil(count(q)/6),ceil((body_area(q)+36*("空地" in q))/115))+("核心" in q)
    found=set(topologies(q))
    for m in range(base,base+1+(count(q)>=12)):
        for name in ("A1","A2","A1转","A2转"):
            def visit(t):
                if t is None:
                    return {None}
                axis=t[0]^name.endswith("转")
                return {(axis,a,b) for left in visit(t[1]) for right in visit(t[2])
                        for a,b in ((left,right),(right,left))}
            expected=visit(topology(m,name.removesuffix("转")))
            options=[(n,t) for n,t in found if n==m and t.partition("flip")[0]==name]
            require(len(options)==len(expected) and {tree_for(*c) for c in options}==expected,
                    ("缺镜像",m,name))
    require(all(base<=m<=base+(count(q)>=12) for m,_ in found),"叶数域不合")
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
            for q in p["blocks"]:
                require(100*empty_cells(q)>=(84*empty_cells(p["parent"])//count(p["parent"]))*count(q),
                        "一级均衡余量不符")
            for event in row["delivery"]:
                if not event["passed"]:
                    if len(p["blocks"])>=6:
                        require(event["seconds"]<5,("失败大区快退超时",case,row["turn"],event["i"]))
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


def paired_replay(folder):
    """选择本批首次满足条件的父合同，每对只交换一个约束。"""
    from common_u import body_area, wall_cells
    def thin(child):
        if not (count(child) or "核心" in child):
            return False
        a=child["框"][2]*child["框"][3]
        slack=a-body_area(child)-4*wall_cells(child)-81*("核心" in child)-36*("空地" in child)-len(child["过界带"])
        return 100*slack<a
    out={}
    for case in ("219-8","219-10","219-12"):
        for path in sorted((folder/case).glob("轮*/区*/交付.json")):
            plan=read(path)
            i=int(path.parent.name[1:])
            upper=read(path.parents[1]/"一级.json")
            q,outer=upper["blocks"][i],upper["segments"][i]
            key=None
            if "核心" in q and plan["floor"]==0 and "核心正净余" not in out:
                key="核心正净余"
            elif ("核心" in q and plan["floor"]==0 and any(map(thin,plan["blocks"]))
                  and "核心区含不足百分之一净余的叶" not in out):
                key="核心区含不足百分之一净余的叶"
            elif "空地" in q and any("空地" in c and count(c) for c in plan["blocks"]) and "强制纯空块" not in out:
                key="强制纯空块"
            if not key:
                continue
            m,t=len(plan["blocks"]),plan["topology"]
            states={}
            for variant in ("现行","加回约束"):
                j=LeafAllocation(q,outer,m,t)
                # Use identical cuts, inventories and arcs in both tests. This
                # isolates the restriction on this delivered witness.
                for v,val in zip(j.layout.cuts,plan["knives"],strict=True):
                    j.m.add(v==val)
                for n,assignment in enumerate(plan["raw"]):
                    for v,val in zip(j.leaf_decisions(n),assignment,strict=True):
                        j.m.add(v==val)
                if key=="强制纯空块" and variant=="加回约束":
                    for n in j.rows:
                        j.m.add(sum(j.shape[n])==0).only_enforce_if(j.has_reserve[n])
                elif key.startswith("核心") and variant=="加回约束":
                    for area,slack,_,_,man in j.net_rows:
                        j.m.add(100*slack>=area).only_enforce_if(man)
                begin=monotonic()
                _,st=solve(j.m,begin+3,1009,1,True)
                states[variant]=dict(status=st,seconds=monotonic()-begin)
            out[key]=dict(case=case,source=str(path.relative_to(RUN)),topology=t,m=m,results=states)
            if len(out)==3:
                return out
    return out


def reserve_ablation(root):
    from physical_u import exact
    out={}
    for path in sorted(root.glob("*/复验.json")):
        data=read(path)["空地"]
        failed=next((v for v in data["attempts"] if v.get("exact",{}).get("status")=="INFEASIBLE"),None)
        if not failed:
            continue
        plan=read(RUN/failed["source"])
        i=failed["i"]
        q,seg=plan["blocks"][i],plan["segments"][i]
        without=dict(q)
        del without["空地"]
        states={}
        for variant,p,mode in (("原问",q,"self"),("仅移除空地",without,"self"),("仅赠电",q,"free")):
            _,rec=exact(p,seg,mode,monotonic()+6,1009)
            states[variant]=rec["status"]
        out[path.parent.name]=dict(source=failed["source"],i=i,states=states)
    return out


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
                        and e["clean_floor_zero"] and e["engine"]=="CP-SAT","拓扑证据不合")
                if "turn" in e:
                    candidates=[inner_rows(loc/f"区{idx}")[e["turn"]]]
                else:
                    candidates=[r for d in outer[turn]["delivery"] if d["i"]==idx for r in d["trials"]]
                require(any((r["m"],r["method"])==(e["m"],e["method"])
                        and r["clean_floor_zero"] and not r["local"] and not r["retained"]
                        and r["relaxed"]=="INFEASIBLE" for r in candidates),"拓扑原问缺失或带临时条件")
                joint=LeafAllocation(q,seg,e["m"],e["method"],[db[j][0] for j in e["ids"]])
                require(joint.floor==0,"冷证混入经验底线")
                tests=decide(lambda sec:solve(joint.m,monotonic()+sec,1009,1,True)[1])
                record["tests"][key]=tests
                require(tests[-1]["status"]=="INFEASIBLE",("大区冷证未通过",case,turn,key,tests))
            records.append(record)
    output(folder/"大区冷核.json",records)
    return records


def historical_physics(folder,truth):
    """历史合同冻结后可提前跑物理门禁，新割仍须逐条匹配完整并集。"""
    import ortools
    import gate, pretable, wall, screens
    context=digest([sorted(truth),ortools.__version__,
                    [digest(Path(f).read_text()) for f in
                     (gate.__file__,gate.archive.__file__,pretable.__file__,wall.__file__,screens.__file__,
                      HERE/"split_u.py",Path(__file__))],
                    [digest(read(folder/f)) for f in ("裸机身包络.json","混装包络证明.json")]])
    path=folder/"历史物理门禁.json"
    if path.exists():
        data=read(path)
        if data["context"]==context and not data["gate"]["failures"] and data["gate"]["n"]==len(truth):
            return data
    data=dict(context=context,gate=test(truth,[]),wall=wall_replay(truth))
    require(not data["gate"]["failures"],"历史物理门禁误杀")
    output(path,data)
    return data


def union_gate(old,new,all_rules,folder):
    from library import profile, matches
    frozen=historical_physics(folder,old)
    recent={k:q for k,q in new.items() if k not in old}
    physics=test(recent,[])
    states=Counter(frozen["gate"]["statuses"])+Counter(physics["statuses"])
    failures=list(physics["failures"])
    guards=[v for r in all_rules.values() for v in variants(r)]
    for key,q in (old|new).items():
        p=profile(q)
        if any(matches(v,p) for v in guards):
            failures.append([key,"永久叶割"])
    return (dict(n=len(old|new),guards=len(all_rules),statuses=states,failures=failures,
                 walls=frozen["gate"]["walls"]+physics["walls"],
                 covered=frozen["gate"]["covered"]+physics["covered"]),
            Counter(frozen["wall"])+wall_replay(recent))


def audit(batch):
    require(Path(batch).name==batch and batch not in (".","..",""),"非法批次")
    require(len(os.sched_getaffinity(0))==1,"独立冷核需单席")
    folder=RUN/batch
    stats=dict(resources=resources(folder))
    stats["rounds"]=replay_rounds(folder)
    stats["ablation"]=paired_replay(folder)
    stats["maps"]=inspect_maps(folder)
    stats["unit_maps"]=[check_map(f)[2] for f in sorted((RUN/"单测实物").rglob("sealed.json"))]
    print("独立零步重验",stats["maps"],flush=True)
    old=historical()
    new=positives(folder)
    union=old | new
    require(set(old)=={digest(q) for q in read(folder/"门槛正例.json")} and len(old)==2085,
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
                 levels=levels,leaf_sources=sum(levels.values()),heuristic_cuts=0,workers=1)
    novel={k:row for k,row in unique.items() if min(digest(v) for v in variants(row[0])) not in history_keys}
    samples=cold_leaves(folder,novel)
    statuses=Counter(tests[-1]["status"] for r in samples for tests in (r["guard"],r["outside"],r["free"]))
    stats.update(sample=len(samples),cold=statuses)
    macros=macro_cold(folder,dbs)
    stats.update(macro_sources=len(macros),macro_models=sum(len(m["tests"]) for m in macros))
    from audit_facilities import replay
    replay_root=RUN/"设施合同复验"/batch
    for case in CASES:
        if case.startswith("219") and not (replay_root/case/"复验.json").exists():
            replay(batch,case)
    stats["reserve_ablation"]=reserve_ablation(replay_root)
    stats["replay_maps"]=[check_map(f)[2] for f in sorted(replay_root.rglob("sealed.json"))]
    extras=positives(replay_root) | positives(RUN/"单测实物")
    stats["replay_gate"]=test(extras,all_rules.values())
    require(not stats["replay_gate"]["failures"],"回放正例误杀")
    gate,stats["wall_replay"]=union_gate(old,new,all_rules,folder)
    points=set()
    for gen in ("松绑两级","消融宽割","预表合拢","双引擎合拢","逐区合拢","按机匀区"):
        for f in RUN.with_name("分块迭代-"+gen).rglob("永久叶割.jsonl"):
            points.update(signature(e["rule"]["q"]) for e in entries(f))
    point_hits=points.intersection(signature(q) for q in union.values())
    stats.update(gate=gate,historical_points=len(points),point_hits=sorted(point_hits))
    output(folder/"独立复核.json",stats)
    require(not gate["failures"] and not point_hits,"合同门禁误杀")
    require(len(samples)==25 and statuses=={"INFEASIBLE":75},"单核叶割证明未齐")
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
