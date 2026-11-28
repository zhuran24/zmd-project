"""角贴矩形的周边联合松弛，所有数据从规则的尺寸现场生成。"""
import argparse
from collections import Counter, defaultdict
from functools import cache
from ortools.sat.python import cp_model

@cache
def cells(x,y,w,h):
    return frozenset((i,j) for i in range(x,x+w) for j in range(y,y+h))

def tracks(a,b,w,h):
    q=cells(a,b,w,h)
    outer=Counter((t,69) for t in range(1,70))
    outer.update((69,t) for t in range(1,70))
    for p in q: outer.pop(p,None)
    rim=Counter((x,y) for x in range(a,a+w) for y in (b-1,b+h) if y<70)
    rim.update((x,y) for y in range(b,b+h) for x in (a-1,a+w) if x<70)
    return q,outer,rim

def faces(x,y,w,h,axis):
    if axis==0:
        return [[(p,t) for t in range(y,y+h)] for p in (x-1,x+w)]
    return [[(t,p) for t in range(x,x+w)] for p in (y-1,y+h)]

def pole_cap(x,y,q,a,b,w,h):
    body=cells(x,y,2,2)
    starts=[(i,j) for i in range(max(1,x-7),min(67,x+6)+1)
                  for j in range(max(1,y-7),min(67,y+6)+1)
                  if not cells(i,j,3,3)&(q|body)]
    cap=min([23]+[len({((i+s)//3,(j+t)//3) for i,j in starts})
                      for s in range(3) for t in range(3)])
    edge=(x in (1,68))+(y in (1,68))
    if edge: cap=min(cap,13 if edge==1 else 8)
    for i,j,l,k,n,m in [(x,y,a,b,w,h),(y,x,b,a,h,w)]:
        if l<=i-5 and i+6<l+n:
            gap=max(k-(j+2),j-(k+m))
            if 0<=gap<=6: cap=min(cap,(13,14,14,17,18,19,22)[gap])
    return cap

def run(args):
    a,b,w,h=args.rect
    q,outer,rim=tracks(a,b,w,h)
    marks=outer+rim
    valid=lambda p: 1<=p[0]<70 and 1<=p[1]<70 and p not in q
    model=cp_model.CpModel()
    through=defaultdict(list)
    select=defaultdict(list)
    guards=[]
    losses=[]
    edge_poles=[]
    outer_only=[]
    patterns={}
    # Give every surviving mine pattern its own indicator if explicitly requested.
    if args.patterns:
        from 数值 import band_sources
        for u in range(0,70,3):
            for v in range(0,70,3):
                if u and v: continue
                src={(1,y) for y in band_sources(u)}|{(x,1) for x in band_sources(v)}
                d=max(u,v)
                fee=9 if d in (0,69) else 2 if d in (3,66) else 0
                patterns[u,v]=(src,fee,model.new_bool_var(''))
        model.add_exactly_one([r[2] for r in patterns.values()])
    records=[]
    for typ,dx,dy,axis in [('M',k,k,t) for k in (3,5) for t in (0,1)]+[
            ('M',4,6,0),('M',6,4,1),('C',9,9,0),('C',9,9,1),
            ('P',2,2,-1)]+[('U',3,3,-1)]*bool(args.small)+[('V',5,5,-1)]*bool(args.medium):
        starts={(u-i,v-j) for u,v in marks for i in range(dx) for j in range(dy)}
        for x,y in sorted(starts):
            if min(x,y)<1 or x+dx>70 or y+dy>70: continue
            body=cells(x,y,dx,dy)
            if body&q: continue
            req=[]
            if typ in ('C','M'):
                ends=faces(x,y,dx,dy,axis)
                req=[(side[t],) for side in ends for t in (1,4,7)] if typ=='C' else ends
                req=[[p for p in side if valid(p)] for side in req]
                if any(not side for side in req): continue
            if typ=='P':
                edge=x in (1,68) or y in (1,68)
                if edge and not args.J: continue
                loss=23-pole_cap(x,y,q,a,b,w,h)
                if loss>23*args.P-217: continue
            z=model.new_bool_var('')
            records.append(((typ,x,y,dx,dy,axis),z))
            for p in body: through[p].append(z)
            select[typ].append(z)
            if typ=='P':
                losses.append(loss*z)
                if edge: edge_poles.append(z)
                if edge and min(x,y)>1: outer_only.append(z)
            if min(x,y)==1:
                for src,fee,flag in patterns.values():
                    if body&src: model.add_bool_or([~flag,~z])
            for side in req: guards.append((z,side))
    empty={}
    for p,literals in through.items():
        emp=model.new_bool_var('')
        model.add_exactly_one(literals+[emp])
        empty[p]=emp
    for z,side in guards:
        if all(p in empty for p in side):
            model.add_bool_or([~z]+[empty[p] for p in side])
    model.add(sum(select['C'])<=1)
    model.add(sum(select['U'])<=args.small)
    model.add(sum(select['V'])<=args.medium)
    model.add(sum(select['P'])<=args.P)
    model.add(sum(edge_poles)<=args.J)
    model.add(sum(losses)<=23*args.P-217)
    fine=sum(fee*flag for src,fee,flag in patterns.values())
    model.add(sum(m*empty.get(p,1) for p,m in marks.items())+2*sum(outer_only)+fine<=args.budget)
    # At P=10 the two intersections may only be vacant or covered by a free body.
    for tag,pt in [('上',(a-1,69)),('右',(69,b-1))]:
        if args.elbow!='任意':
            model.add(empty[pt]==int(args.elbow!=tag))
    solver=cp_model.CpSolver()
    solver.parameters.num_workers=args.jobs
    solver.parameters.max_time_in_seconds=args.seconds
    status=solver.solve(model)
    print(args.rect,args.budget,args.elbow,'placements',len(records),
          solver.status_name(status),'branches',solver.num_branches,
          'wall',round(solver.wall_time,3),flush=True)
    if status in (cp_model.OPTIMAL,cp_model.FEASIBLE):
        print([item for item,z in records if solver.value(z)],flush=True)
    cells.cache_clear()
    return solver.status_name(status)

if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--rect',type=int,nargs=4,default=(39,35,31,35))
    ap.add_argument('--budget',type=int,default=22)
    ap.add_argument('--elbow',choices=['上','右','空','任意'],default='任意')
    ap.add_argument('--P',type=int,default=10)
    ap.add_argument('--J',type=int,default=0)
    ap.add_argument('--small',type=int,default=1)
    ap.add_argument('--medium',type=int,default=0)
    ap.add_argument('--patterns',action='store_true')
    ap.add_argument('--jobs',type=int,default=4)
    ap.add_argument('--seconds',type=int,default=240)
    run(ap.parse_args())
