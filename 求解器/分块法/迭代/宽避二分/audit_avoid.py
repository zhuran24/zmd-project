"""从十二代原始刀位、两侧决策和子问耗时重建三次撞框。"""
import sys
import json
from subprocess import run
from time import monotonic
from common_u import HERE, RUN, OK, output, read, solve, count, body_area, wall_cells
from contracts import shape_counts
from split_u import BinarySplit


def replay():
    node = RUN.with_name("分块迭代-动态二分")/"定稿五档/219-8/轮0001/区0"
    journal = read(node/"结点.json")
    result = []
    failure = None
    for turn in (0,2,3):
        path = node/f"刀{turn:02}"
        plan = read(path/"二分.json")
        q = plan["blocks"][1]
        if q["框"] != [0,21,19,12] or shape_counts(q) != [6,3,1]:
            raise ValueError("归档现场不符")
        if failure is None:
            failure = dict(kind="child",q=q)
        states = []
        for local in ((),[failure]):
            m = BinarySplit(journal["q"],journal["segments"],plan["topology"],local=local)
            for z,v in zip(m.layout.cuts,plan["knives"],strict=True):
                m.m.add(z==v)
            for i in m.rows:
                for z,v in zip(m.leaf_decisions(i),plan["raw"][i],strict=True):
                    m.m.add(z==v)
            m.m.add(m.cross==plan["cross"])
            m.m.clear_objective()
            s,st = solve(m.m,monotonic()+8,1009,1,True)
            if not local and (st not in OK or m.plan(s)["blocks"]!=plan["blocks"]):
                raise ValueError(("原提案未重建",turn,st))
            if local and st!="INFEASIBLE":
                raise ValueError(("机身守卫未排除原提案",turn,st))
            states.append(st)
        child = read(path/"子1/结点.json")
        result.append(dict(knife=turn,box=q["框"],shapes=shape_counts(q),ports=q["过界带"],
                           specs=q["规格"],seconds=child["seconds"],trials=len(child["trials"]),
                           before=states[0],after=states[1],workers=1))
    return result


def balance_replay():
    """同一现场、相同 seed、单核、每方向 0.55 秒，各自导入本代模型。"""
    original = RUN.with_name("分块迭代-动态二分")/"定稿五档/219-6/轮0001/区4"
    node = read(original/"结点.json")
    args = json.dumps([node["q"],node["segments"]],ensure_ascii=False)
    script = """
import json,sys
from time import monotonic
from common_u import count
from split_u import separate,topologies
from library_soft import CutPool
q,seg=json.load(sys.stdin)
plans=[]
directions=[]
for choice in topologies(q):
    p,r=separate(q,seg,CutPool(),(),set(),choice,317+13+97*4,monotonic()+.55,1)
    directions.append([choice[1],r["status"]])
    if p:
        plans.append(p)
print(json.dumps([min(plans,key=lambda p:p["objective"]) if plans else None,directions]))
"""
    def measure(plan):
        ratios=[]
        for q in plan["blocks"]:
            _,_,w,h=q["框"]
            space=w*h-4*wall_cells(q)-177*("核心" in q)-36*("空地" in q)-9*len(q.get("成品箱",[]))
            ratios.append(space/body_area(q) if body_area(q) else None)
        return dict(method=plan["topology"],knife=plan["knives"],machines=list(map(count,plan["blocks"])),
                    ratios=ratios,cross=plan["cross"],target_pct=plan["target_pct"])
    result=dict(archived=measure(read(original/"刀00/二分.json")))
    for name,folder in (("十二代",HERE.parent/"动态二分"),("十三代",HERE)):
        plan,states=json.loads(run([sys.executable,"-B","-c",script],cwd=folder,input=args,
            text=True,capture_output=True,check=True).stdout)
        result[name]=dict(first=measure(plan) if plan else None,directions=states,workers=1)
    return result


def pack_replay():
    """重建带空地的真实提案，用本代快检现场取证，再让空叶库父二分惰性安装。"""
    from unittest.mock import patch
    from district import macro_screen
    from library_soft import CutPool
    from split_u import separate
    node=RUN.with_name("分块迭代-动态二分")/"定稿五档/219-8/轮0002/区4/刀00/子0"
    source=read(node/"结点.json")
    old=read(node/"刀00/二分.json")
    status,cut=macro_screen(old["blocks"][0])
    if status!="INFEASIBLE" or not cut:
        raise ValueError(("空地快检未重现",status))
    def fixed(*args,**kwargs):
        m=BinarySplit(*args,**kwargs)
        for z,v in zip(m.layout.cuts,old["knives"],strict=True):
            m.m.add(z==v)
        for i in m.rows:
            for z,v in zip(m.leaf_decisions(i),old["raw"][i],strict=True):
                m.m.add(z==v)
        m.m.add(m.cross==old["cross"])
        return m
    traces=[]
    with patch("split_u.BinarySplit",side_effect=fixed):
        for ledger in ((),[cut]):
            plan,trial=separate(source["q"],source["segments"],CutPool(),(),set(),
                                (2,old["topology"]),317,monotonic()+5,1,region_rules=ledger)
            if not ledger and (not plan or plan["blocks"]!=old["blocks"]):
                raise ValueError("空地原分配未还原")
            if ledger and (trial["status"]!="INFEASIBLE" or not trial["rounds"][0]["region_hits"]):
                raise ValueError("父二分漏装快检割")
            traces.append(trial)
    return dict(source=str(node.relative_to(RUN.parent)),cut=cut,before=traces[0],after=traces[1])


if __name__=="__main__":
    output(RUN/sys.argv[1]/"退刀现场冷核.json",replay())
    output(RUN/sys.argv[1]/"半区平衡回放.json",balance_replay())
    output(RUN/sys.argv[1]/"快检父二分回放.json",pack_replay())
