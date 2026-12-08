"""从已结束的整厂档读取原样交付合同，单独复验核心与混装空地。"""
from collections import Counter
from pathlib import Path
from time import monotonic

from common_u import RUN, body_area, count, digest, output, read
from audit_unshackled import check_map
from fast_positive import candidate, search
from physical_u import FAILED, exact, certify_leaf


def replay(batch,case):
    root=RUN/batch/case
    if not (root/"结果.json").exists():
        raise ValueError("回放只读已结束的正式档")
    dest=RUN/"设施合同复验"/batch/case
    dest.mkdir(parents=True,exist_ok=False)
    groups={"核心":{}, "空地":{}}
    for path in sorted(root.glob("轮*/区*/交付.json")):
        plan=read(path)
        for i,(q,seg) in enumerate(zip(plan["blocks"],plan["segments"],strict=True)):
            for name,group in groups.items():
                if name in q and (name=="核心" or count(q)>0):
                    group.setdefault(digest([q,seg]),(q,seg,str(path.relative_to(RUN)),i))
    summary={}
    for name,group in groups.items():
        def order(sample):
            q=sample[0]
            sides=Counter(p["边"] for p in q["过界带"])
            return (len(q["过界带"]),max(sides.values(),default=0),count(q),
                    -(q["框"][2]*q["框"][3]-body_area(q)))
        attempts=[]
        deadline=monotonic()+60
        for j,(q,seg,src,index) in enumerate(sorted(group.values(),key=order)):
            if monotonic()>=deadline-.4:
                break
            records=dict(source=src,i=index,frame=q["框"],n=count(q),ports=len(q["过界带"]))
            attempts.append(records)
            start=monotonic()
            results,_=search(q,seg,[],min(deadline,start+.7),317+j,False)
            trials=[("摆块",candidate(q,w)) for w in results]
            accepted=False
            for engine in ("摆块","CP-SAT"):
                if engine=="CP-SAT":
                    raw,rec=exact(q,seg,"self",min(deadline,monotonic()+3),317+j)
                    records["exact"]=rec
                    trials=[(engine,raw)] if raw else []
                for _,cand in trials:
                    try:
                        certify_leaf(q,seg,cand,[],dest/name)
                    except FAILED as exc:
                        records["封口"]=str(exc) or type(exc).__name__
                    else:
                        records["通过"]=engine
                        records["物证"]=check_map(dest/name/"sealed.json")[2]
                        accepted=True
                        break
                if accepted:
                    break
            records["seconds"]=monotonic()-start
            if accepted:
                break
        summary[name]=dict(available=len(group),attempts=attempts)
        output(dest/"复验.json",summary)
    return summary


if __name__=="__main__":
    import sys
    replay(*sys.argv[1:])
