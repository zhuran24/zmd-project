from collections import defaultdict
from itertools import product
from ortools.sat.python import cp_model as cp
from concurrent.futures import ThreadPoolExecutor
from local import ports

def threshold(case):
    mode,g,what,maximum=case
    # Coverage window 0..11. At the boundary a reflected axis ends at 6.
    pole={(5,5),(5,6),(6,5),(6,6)}
    def valid(x,y):
        if mode in ('wall','corner') and x>6:return False
        if mode=='corner' and y>6:return False
        if mode=='side' and 0<=x<12 and 7+g<=y<13+g:return False
        return (x,y) not in pole
    model=cp.CpModel()
    candidates=defaultdict(list)
    output=[]
    req=[]
    for w,h,axis in [(3,3,0),(3,3,1),(5,5,0),(5,5,1),(4,6,0),(6,4,1)]:
        for x,y in product(range(1-w,12),range(1-h,12)):
            cells=list(product(range(x,x+w),range(y,y+h)))
            if not all(valid(*p) for p in cells):continue
            faces=[[p for p in side if valid(*p)] for side in ports(x,y,w,h,axis,False)]
            if not all(faces):continue
            bit=model.new_bool_var('')
            for p in cells:candidates[p].append(bit)
            for f in faces:req.append((bit,f))
            output.append(bit*(1 if what=='count' else 2 if w==3 else 3))
    free={}
    for p,cover in candidates.items():
        free[p]=model.new_bool_var('')
        model.add_exactly_one([free[p]]+cover)
    for bit,f in req:
        if all(p in free for p in f):model.add_bool_or([~bit]+[free[p] for p in f])
    model.add(sum(output)>maximum)
    solver=cp.CpSolver()
    solver.parameters.num_workers=4
    solver.parameters.max_time_in_seconds=80
    sts=solver.solve(model)
    print(case,solver.status_name(sts),round(solver.wall_time,3),flush=True)

if __name__=='__main__':
    cases=[('general',0,'count',23),('general',0,'weight',54),('wall',0,'count',13),('wall',0,'weight',29),('corner',0,'count',8)]
    cases.extend(('side',g,'count',cap) for g,cap in enumerate((13,14,14,17,18,19,22)))
    with ThreadPoolExecutor(3) as pool:list(pool.map(threshold,cases))
