"""Integer feasibility on real rectangles touching the counted boundary cells."""
from itertools import product
from collections import defaultdict,Counter
from functools import cache
from ortools.sat.python import cp_model as cp
import sys

@cache
def mask(x,y,w,h):
    return sum(((1<<w)-1)<<(72*j+x) for j in range(y,y+h))

def contains(x,y,w,h,u,v):
    return x<=u<x+w and y<=v<y+h

def cap(x,y,a,b,w,h):
    # Enumerate eligible 3x3 lower-left positions for this particular pole.
    block=mask(a,b,w,h)|mask(x,y,2,2)
    starts=[(i,j) for i in range(max(1,x-7),min(67,x+6)+1)
                  for j in range(max(1,y-7),min(67,y+6)+1) if not mask(i,j,3,3)&block]
    edge=int(x in (1,68))+int(y in (1,68))
    limits=[(23,13,8)[edge]]
    for s,t in product(range(3),repeat=2):
        limits.append(len({((i+s)//3,(j+t)//3) for i,j in starts}))
    for px,py,u,v,r,k in ((x,y,a,b,w,h),(y,x,b,a,h,w)):
        g=max(v-py-2,py-v-k)
        if u<=px-5 and px+6<u+r and 0<=g<=6:limits.append((13,14,14,17,18,19,22)[g])
    return min(limits)

def marks(a,b,w,h):
    # A missing neighbour contributes zero on the board edge.
    outer=[(i,69) for i in range(1,70)]+[(69,j) for j in range(1,70)]
    x=Counter(g for g in outer if not contains(a,b,w,h,*g))
    y=Counter()
    for i,j in product(range(a,a+w),range(b,b+h)):
        for dx,dy in ((0,-1),(1,0),(0,1),(-1,0)):
            u,v=i+dx,j+dy
            if 0<=u<70 and 0<=v<70 and not contains(a,b,w,h,u,v):
                y[u,v]+=1
    return x,y

def ports(x,y,w,h,axis,is_core):
    length=w if axis==1 else h
    ids=(1,4,7) if is_core else range(length)
    for side in (0,1):
        cells=[(x+i,y+h if side else y-1) if axis else
               (x+w if side else x-1,y+i) for i in ids]
        if is_core:
            yield from ([p] for p in cells)
        else:yield cells

def decide(case,seconds=120,workers=1,elbows=None):
    a,b,w,h,P,B,free3,free5=case
    jmax=min(P,(23*P-217)//10,(54*P-520)//25)
    model=cp.CpModel()
    xm,ym=marks(a,b,w,h)
    weight=xm+ym
    Q=mask(a,b,w,h)
    markmask=sum(1<<(x+72*y) for x,y in weight)
    objs=defaultdict(list);users=defaultdict(list);needs=[]
    losses=[];edges=[];lostK=[]
    types=[('A',3,3,i) for i in (0,1)]+[('A',5,5,i) for i in (0,1)]
    types += [('A',4,6,0),('A',6,4,1),('C',9,9,0),('C',9,9,1),('P',2,2,0)]
    if free3:types.append(('F3',3,3,0))
    if free5:types.append(('F5',5,5,0))
    for kind,sx,sy,axis in types:
        for x,y in product(range(1,71-sx),range(1,71-sy)):
            body=mask(x,y,sx,sy)
            if not body&markmask or body&Q:continue
            req=[]
            if kind in ('C','A'):
                for side in ports(x,y,sx,sy,axis,kind=='C'):
                    req.append([p for p in side if min(p)>=1 and max(p)<70 and not contains(a,b,w,h,*p)])
                if not all(req):continue
            if kind=='P':
                edge=x in (1,68) or y in (1,68)
                if edge and not jmax:continue
                loss=23-cap(x,y,a,b,w,h)
                if loss>23*P-217:continue
            z=model.new_bool_var('')
            for i,j in product(range(x,x+sx),range(y,y+sy)):users[i,j].append(z)
            objs[kind].append(z)
            needs.extend((z,r) for r in req)
            if kind=='P':
                losses.append(loss*z)
                if edge:
                    edges.append(z)
                    if min(x,y)>1:lostK.append(z)
    isfree={}
    for p,li in users.items():
        e=model.new_bool_var('')
        model.add_exactly_one(li+[e])
        isfree[p]=e
    for z,r in needs:
        if all(p in isfree for p in r):
            model.add_bool_or([~z]+[isfree[p] for p in r])
    if elbows is not None:
        assert a+w==b+h==70
        for p,covered in zip(((a-1,69),(69,b-1)),elbows):
            model.add(isfree.get(p,1)==1-covered)
    for kind,n in [('P',P),('C',1),('F3',free3),('F5',free5)]:model.add(sum(objs[kind])<=n)
    model.add(sum(edges)<=jmax)
    model.add(sum(losses)<=23*P-217)
    cost=sum(v*isfree.get(p,1) for p,v in weight.items())+2*sum(lostK)
    model.add(cost<=B)
    solver=cp.CpSolver()
    solver.parameters.num_workers=workers
    solver.parameters.max_time_in_seconds=seconds
    status=solver.solve(model)
    return solver.status_name(status),sum(map(len,objs.values())),round(solver.wall_time,3)
if __name__=='__main__':
    for n,B in ((1,22),(0,24),(1,24)):
        case=(39,35,31,35,10,B,n,0)
        print(case,decide(case,workers=6),flush=True)
    for elbows in product((0,1),repeat=2):
        case=(39,35,31,35,10,22,1,0)
        print('交点占用',elbows,decide(case,workers=6,elbows=elbows),flush=True)
