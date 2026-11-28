"""另编 0/1 线性模型。无自由机身，问周边缺口可否不超过 24。"""
from collections import Counter,defaultdict
import numpy as np
from scipy.optimize import Bounds,LinearConstraint,milp
from scipy.sparse import coo_array

a,b=39,35
def usable(i,j):return 1<=i<70 and 1<=j<70 and (i<a or j<b)
lines=Counter([(x,69) for x in range(1,a)]+[(69,y) for y in range(1,b)]+
              [(a-1,y) for y in range(b,70)]+[(x,b-1) for x in range(a,70)])
cover=defaultdict(list)
objects=[]
constraints=[]
def row(coeff,lo,hi):constraints.append((dict(coeff),lo,hi))
def rectangle(x,y,w,h):
    return [(i,j) for i in range(x,x+w) for j in range(y,y+h)]
def capacity(x,y):
    # Direct groups in the pole's supply window, without side-specific tabulated improvements.
    pool=[]
    for i in range(x-7,x+7):
        for j in range(y-7,y+7):
            if usable(i,j) and usable(i+2,j+2) and not(i<=x+1 and x<=i+2 and j<=y+1 and y<=j+2):
                pool.append((i,j))
    return min([23]+[len({((i+s)//3,(j+t)//3) for i,j in pool}) for s in range(3) for t in range(3)])
for w,h in [(3,3),(5,5),(4,6),(6,4),(9,9),(2,2)]:
    for x in range(1,71-w):
        for y in range(1,71-h):
            if not usable(x+w-1,y+h-1):continue
            body=rectangle(x,y,w,h)
            if not any(t in lines for t in body):continue
            if w==2 and (x in (1,68) or y in (1,68)):continue
            for axis in ((0,) if w==2 or w==4 else (1,) if w==6 else (0,1)):
                dx,dy=(1,0) if axis==0 else (0,1)
                ends=[[p for p in rectangle(x-dx,y-dy,1 if dx else w,h if dx else 1)],
                      [p for p in rectangle(x+dx*w,y+dy*h,1 if dx else w,h if dx else 1)]]
                req=([] if w==2 else [[side[k]] for side in ends for k in (1,4,7)] if w==9 else ends)
                req=[[p for p in side if usable(*p)] for side in req]
                if any(not side for side in req):continue
                loss=(23-capacity(x,y)) if w==2 else 0
                if loss>13:continue
                idx=len(objects)
                for p in body:cover[p].append(idx)
                objects.append((w,loss,req,body))
# Body overlap. For each chosen port side at least one neighbour must remain uncovered.
for owners in cover.values():
    row(((u,1) for u in owners),0,1)
for u,(w,loss,req,body) in enumerate(objects):
    for side in req:
        co=Counter(v for p in side for v in cover.get(p,[]))
        co[u]+=1
        row(co.items(),0,len(side))
row(((u,1) for u,o in enumerate(objects) if o[0]==9),0,1)
row(((u,1) for u,o in enumerate(objects) if o[0]==2),0,10)
row(((u,o[1]) for u,o in enumerate(objects) if o[1]),0,13)
row(((u,sum(lines[p] for p in o[3])) for u,o in enumerate(objects)),sum(lines.values())-24,np.inf)
rr=[];cc=[];vv=[]
for i,(coeff,lo,hi) in enumerate(constraints):
    for j,val in coeff.items():rr.append(i);cc.append(j);vv.append(val)
n=len(objects)
mat=coo_array((vv,(rr,cc)),shape=(len(constraints),n)).tocsc()
res=milp(np.zeros(n),integrality=np.ones(n),bounds=Bounds(0,1),
         constraints=LinearConstraint(mat,[r[1] for r in constraints],[r[2] for r in constraints]),
         options={'time_limit':180.0,'mip_rel_gap':0})
print('placements',n,'rows',len(constraints),'status',res.status,res.message)

