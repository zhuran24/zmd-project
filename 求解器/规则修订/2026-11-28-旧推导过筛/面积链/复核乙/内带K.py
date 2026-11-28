# 47 arrangements of the single free boundary cell q; max pole cells in inner band (col1 U row1, coords>=1)
from ortools.sat.python import cp_model
from collections import Counter
def arrangements():
    res=[]
    # q on left at (0,d) d%3==0 ; corner (0,0) shared
    for side in 'LB':
        for d in range(0,70,3):
            if side=='B' and d==0: continue
            res.append((side,d))
    return res
def fronts(side,d):
    L=[];B=[]
    q=(0,d) if side=='L' else (d,0)
    # left column cells (0,y) y=0..69 ; bottom (x,0) x=0..69. corner (0,0)
    if q==(0,0):
        leftcells=list(range(1,70)); botcells=list(range(1,70))
    elif side=='L':
        leftcells=[y for y in range(70) if y!=d]; botcells=list(range(1,70))
    else:
        botcells=[x for x in range(70) if x!=d]; leftcells=list(range(1,70))
    def mids(cells):
        assert len(cells)==69
        out=[]
        # cells form runs; tile consecutive triples
        i=0
        while i<69:
            a,b,c=cells[i:i+3]; assert c==a+2, (cells[i:i+3]); out.append(b); i+=3
        return out
    F=set((1,y) for y in mids(leftcells))|set((x,1) for x in mids(botcells))
    h=9 if d in (0,69) else 2 if d in (3,66) else 0
    return F,h
res=Counter()
for side,d in arrangements():
    F,h=fronts(side,d)
    m=cp_model.CpModel(); P={}
    for x in range(1,69):
        for y in range(1,69):
            cells={(x,y),(x+1,y),(x,y+1),(x+1,y+1)}
            if cells&F: continue
            if not any(c[0]==1 or c[1]==1 for c in cells): continue
            P[(x,y)]=(m.NewBoolVar(''),cells)
    band=set((1,y) for y in range(1,70))|set((x,1) for x in range(1,70))
    cov={}
    for k,(v,cells) in P.items():
        for c in cells: cov.setdefault(c,[]).append(v)
    for c,vs in cov.items(): m.Add(sum(vs)<=1)
    m.Maximize(sum(sum(vs) for c,vs in cov.items() if c in band))
    s=cp_model.CpSolver(); s.parameters.num_workers=8
    assert s.Solve(m)==cp_model.OPTIMAL
    K=int(s.ObjectiveValue()); res[(h,K)]+=1
print(sorted(res.items()), 'min h-K', min(h-K for (h,K) in res), 'len',sum(res.values()))
