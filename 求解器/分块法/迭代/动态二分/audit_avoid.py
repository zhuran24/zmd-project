"""可选回放上一批的真实相消反例。只在独立复核中读取旧批次。"""
from time import monotonic
import sys
from common_u import RUN, OK, digest, read, output, solve
from split_u import BinarySplit


def fixed_point(q,seg,plan,local=()):
    m=BinarySplit(q,seg,plan["topology"],local=local)
    for expr,v in zip(m.layout.cuts,plan["knives"],strict=True):
        m.m.add(expr==v)
    for i,raw in enumerate(plan["raw"]):
        old=[*m.counts[i].values(),*(owner[i] for owner in m.boxes),
             *(z for a,b,t,z in m.arcs if i in (a,b)),
             *(z for (a,j),z in m.outer_arcs.items() if a==i)]
        for expr,v in zip(old,raw,strict=True):
            m.m.add(expr==v)
    m.m.clear_objective()
    s,st=solve(m.m,monotonic()+10,1009,1,True)
    return m,s,st


def replay(original,destination):
    out=[]
    for path in sorted((original/"44-2").rglob("结点.json")):
        node=read(path)
        q,seg=node["q"],node["segments"]
        prior={}
        for turn,rec in enumerate(node["trials"]):
            if "children" not in rec:
                continue
            plan=read(path.parent/f"刀{turn:02}/二分.json")
            for child in rec["children"]:
                i=child["i"]
                key=digest([plan["blocks"][i],plan["segments"][i]])
                if key in prior:
                    old_turn,old_plan,old_i=prior[key]
                    m,s,st=fixed_point(q,seg,old_plan)
                    if st not in OK:
                        raise ValueError("旧失败点未复现")
                    canonical=[s.value(z) for z in m.leaf_decisions(old_i)]
                    block=dict(i=old_i,method=old_plan["topology"],knife=old_plan["knives"],
                               raw=canonical,q=old_plan["blocks"][old_i])
                    _,_,before=fixed_point(q,seg,plan)
                    _,_,after=fixed_point(q,seg,plan,[block])
                    if before not in OK or after!="INFEASIBLE":
                        raise ValueError(("相消流漏过规避",before,after))
                    out.append(dict(node=str(path.parent.relative_to(original)),first=old_turn,
                                    repeat=turn,child=i,signature=key,before=before,after=after))
                if child["status"] in ("NO_POLE_ROOM","UNKNOWN"):
                    prior[key]=turn,plan,i
    output(destination/"规避反例冷核.json",out)
    print(len(out),"个旧重复点已重建",flush=True)


if __name__=="__main__":
    replay(RUN/sys.argv[1],RUN/sys.argv[2])
