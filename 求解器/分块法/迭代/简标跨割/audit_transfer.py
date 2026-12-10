"""在不同一级切树请求一份能实际命中正式割的移动提案，单核与在线命中分账。"""
from time import monotonic
from common_u import OK, SIDES, RUN, digest, output, read, solve
from district import guard_matches, orientations
from geometry import fixture_capacity
from library_soft import literal
from report_u import entries
from upper_u import Upper, fixture_terms, install_macro_guards, project_core
from experiment import CASES


def replay(parent, k, cap, cut):
    src=cut["source"]
    r=cut["rule"]
    sizes=src["q"]["框"][2:]
    methods=("横带","竖带") if k==2 else ("A1","A1转","A2","A2转")
    trials=[]
    for method in methods:
        if method==src["method"]:
            continue
        a=Upper(parent,k,cap,method)
        project_core(a)
        for i,j,axis in a.layout.seams:
            if a.objectlist:
                capacity=fixture_capacity(a, a.g.get(("segment",i,j,axis)),axis,a.objectlist,
                                          a.g.get(("seam",i,j,axis)))
                a.m.add(sum(z for u,v,_,z in a.arcs if {u,v}=={i,j})<=capacity)
        a.m.clear_objective()
        a.literals={}
        candidates={}
        for i,(x,y,u,v) in enumerate(a.g.bounds):
            if i==src["i"]:
                continue
            for vi,variant in enumerate(orientations(cut["kind"],r)):
                # Request the measured source dimensions or their reflection. All
                # other rectangles and all sibling knives remain solver decisions.
                w,h=sizes if vi==0 else reversed(sizes)
                terms=[(u-x,"eq",w),(v-y,"eq",h),*fixture_terms(a,i,variant["fixture"])]
                terms.extend((z,"eq",src["q"]["规格"].get(t,0)) for t,z in a.counts[i].items())
                if cut["kind"]=="region_wide":
                    terms.extend((sum(a.ports[i].get(((t,b),SIDES.index(s),io),())),"eq",n)
                                 for s,io,t,b,n in variant["face"])
                    terms.append((sum(sum(vs) for vs in a.ports[i].values()),"eq",
                                  sum(p[-1] for p in variant["face"])))
                    terms.extend((owner[i],"eq",int(box in variant["boxes"]))
                                 for box,owner in zip(a.p.get("成品箱",[]),a.boxes))
                flags=[literal(a,*term) for term in terms]
                if any(isinstance(f,int) and not f for f in flags):
                    continue
                on=a.flag()
                candidates[i,vi]=on
                a.m.add_bool_and(flags).only_enforce_if(on)
                same=[literal(a,at,"eq",old) for at,old in zip((x,y),src["q"]["框"][:2])]
                a.m.add_bool_or([1-z if isinstance(z,int) else ~z for z in same]).only_enforce_if(on)
        a.m.add(sum(candidates.values())==1)
        s,st=solve(a.m,monotonic()+3,1709,1,True)
        trials.append(dict(method=method,status=st,seconds_limit=3))
        if st not in OK:
            continue
        (i,vi),= [key for key,on in candidates.items() if s.value(on)]
        q=a.plan(s)["blocks"][i]
        assert guard_matches(cut["kind"],list(orientations(cut["kind"],r))[vi],q)
        assert q["框"][:2]!=src["q"]["框"][:2] and i!=src["i"]
        # Hold this new proposal fixed and add the production guard. Rebuild the
        # solver to distinguish eliminating it from an uncompleted search.
        for index,value in enumerate(s.response_proto.solution):
            a.m.add(a.m.get_int_var_from_proto_index(index)==value)
        install_macro_guards(a,[cut],[])
        _,after=solve(a.m,monotonic()+5,1009,1,True)
        assert after=="INFEASIBLE"
        trials[-1].update(i=i,variant=vi,q=q,after=after)
        break
    return trials


def check(batch,cases):
    root=RUN/batch
    for case in cases:
        import ortools
        from pathlib import Path
        events=entries(root/case/"永久大区割.jsonl")
        output_path=root/case/"跨位置复验.json"
        context=digest([events,read(root/case/"参数.json")["sources"],ortools.__version__,
                        Path(__file__).read_text()])
        if output_path.exists():
            previous=read(output_path)
            if isinstance(previous,dict) and previous.get("context")==context:
                continue
        rows=[]
        for e in events:
            c=e["cut"]
            src=c["source"]
            q=src["q"]
            rd=root/case/f'轮{src["turn"]:04}'
            parent=read(rd/"一级.json")["parent"]
            tests=replay(parent,*CASES[case][3:5],c)
            rows.append(dict(id=digest(c["rule"]),kind=c["kind"],source_i=src["i"],
                             source_method=src["method"],source_box=q["框"],tests=tests))
        output(output_path,dict(context=context,workers=1,rows=rows))


if __name__=="__main__":
    import argparse
    import os
    p=argparse.ArgumentParser()
    p.add_argument("batch")
    p.add_argument("cases",nargs="+",choices=CASES)
    args=p.parse_args()
    assert len(os.sched_getaffinity(0))==1
    check(args.batch,args.cases)
