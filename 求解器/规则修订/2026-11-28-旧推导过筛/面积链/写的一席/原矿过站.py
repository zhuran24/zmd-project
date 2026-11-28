"""独立复核无箱额外八次访问。只问是否有费用至多7的匹配；不限制在产机器总数。"""
from collections import defaultdict
import sys
from ortools.sat.python import cp_model
from 数值 import band_sources
from 联合 import cells

def test(d,seconds):
    src=sorted({(1,y) for y in band_sources(d)}|{(x,1) for x in band_sources(0)})
    assert len(src)==46
    model=cp_model.CpModel()
    choices=defaultdict(list)
    slack=[]
    for px,py in src:
        options=[]
        for x in range(max(1,px-10),min(67,px+8)+1):
            for y in range(max(1,py-10),min(67,py+8)+1):
                gap=max(x-px,px-(x+2),0)+max(y-py,py-(y+2),0)-1
                if not 0<=gap<=7 or any(x<=i<x+3 and y<=j<y+3 for i,j in src):continue
                z=model.new_bool_var('')
                choices[x,y].append(z)
                options.append(z)
                if gap: slack.append(gap*z)
        model.add_exactly_one(options)
    gr=defaultdict(list)
    for (x,y),vals in choices.items():
        occupied=model.new_bool_var('')
        model.add(sum(vals)==occupied)
        for p in cells(x,y,3,3):gr[p].append(occupied)
    for lits in gr.values():model.add_at_most_one(lits)
    model.add(sum(slack)<=7)
    solver=cp_model.CpSolver()
    solver.parameters.max_time_in_seconds=seconds
    solver.parameters.num_workers=4
    result=solver.solve(model)
    print(d,len(choices),solver.status_name(result),solver.num_branches,round(solver.wall_time,3),flush=True)
    return solver.status_name(result)
if __name__=='__main__':
    for d in map(int,sys.argv[1:]):test(d,60)

