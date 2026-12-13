"""单块冷核的等价加强。只读取源合同，将占用同一锚点格组的摆位显式互斥。"""
from collections import defaultdict
from time import monotonic

from common_u import Block, cp, SIDES, SIZES, SPECS
from audit_unshackled import UnlimitedPower, cold


def anchor_enquiry(source, outside, seconds):
    q=source["q"]
    b=(Block(q,False,direct=True,outside=True) if outside else
       UnlimitedPower(dict(q,允许新桩=False),False,direct=True))
    if outside:
        if not b.outside:
            raise ValueError("冷问外桩模式未启用")
        for r in source["segments"]:
            d=SIDES.index(r["side"])
            slots=set(r["slots"])
            tag=b.tags[r["item"],r["rate"]]
            b.m.add(sum(z for _,pos,side,io,item,z in b.pins
                        if (side,io,item)==(d,r["io"],tag)
                        and pos[d%2]-q["框"][d%2] in slots)==r["n"])
    x,y,_,_=q["框"]
    short={k:min(SIZES[SPECS[k]["机型"]]) for k in q["规格"]}
    for width in sorted(set(short.values())):
        groups=defaultdict(list)
        for placed,u,_,_ in b.places:
            if "spec" in u and short[u["spec"]]>=width:
                key=((u["x"]-x)//width,(u["y"]-y)//width)
                groups[key].append(placed)
        occupied=[]
        for choices in groups.values():
            used=b.m.new_bool_var("")
            b.m.add(sum(choices)==used)
            occupied.append(used)
        # Two top-left anchors in the same square differ by less than width
        # on both axes. Their occupied rectangles therefore intersect.
        b.m.add(sum(occupied)==sum(n for k,n in q["规格"].items() if short[k]>=width))
    s=cp.CpSolver()
    s.parameters.num_workers=1
    s.parameters.random_seed=1009
    s.parameters.max_time_in_seconds=seconds
    return s.status_name(s.solve(b.m))


def diagnose(source,outside,decide):
    trials=decide(lambda seconds:cold(source,outside,seconds))
    if trials[-1]["status"]!="UNKNOWN":
        return trials
    for sec in (20,90,300):
        start=monotonic()
        status=anchor_enquiry(source,outside,sec)
        trials.append(dict(status=status,seconds=monotonic()-start,budget=sec,
                           model="原单块加锚点格组互斥",workers=1))
        if status!="UNKNOWN":
            break
    return trials
