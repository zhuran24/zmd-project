# Independent relaxation: min X0+Y0 for empty rectangle Q=(a,b,W,H) (cells [a,a+W)x[b,b+H)).
# Bodies: active machines (3x3,5x5 both axes; 6x4 ports top/bottom; 4x6 ports left/right), core 9x9 (pickup
# ports at offsets 1,4,7 on one pair of edges, all 6 must face free cells), free 3x3 / 5x5 (count-limited,
# no port condition), poles 2x2 (capacity deficits). All inside [1,69]^2, disjoint, avoiding Q.
# A port edge of an active machine needs >=1 neighbour cell in [1,69]^2, outside Q, not covered by a chosen body.
# Only bodies covering at least one counted cell are modelled (others removed => still feasible).
import sys, json
from ortools.sat.python import cp_model
SIDE=(13,14,14,17,18,19,22)
def jmax(P): return max(0,min(P,(23*P-217)//10,(54*P-520)//25))
def inQ(Q,x,y):
    a,b,W,H=Q; return a<=x<a+W and b<=y<b+H
def rect_hits_Q(Q,x,y,w,h):
    a,b,W,H=Q; return x<a+W and a<x+w and y<b+H and b<y+h
def counted(Q):
    a,b,W,H=Q; c={}
    def add(x,y):
        if 0<=x<=69 and 0<=y<=69 and not inQ(Q,x,y): c[(x,y)]=c.get((x,y),0)+1
    for y in range(1,70): add(69,y)
    for x in range(1,70): add(x,69)
    for x in range(a,a+W): add(x,b-1); add(x,b+H)
    for y in range(b,b+H): add(a-1,y); add(a+W,y)
    return c
def valid(Q,x,y): return 1<=x<=69 and 1<=y<=69 and not inQ(Q,x,y)
_capmemo={}
def polecap(Q,x,y):
    a,b,W,H=Q
    cells=[(x,y),(x+1,y),(x,y+1),(x+1,y+1)]
    edges=sum([x==1 or x+1==69, y==1 or y+1==69]) if False else 0
    touch=[x==1, x+1==69, y==1, y+1==69]
    nt=sum(touch)
    cap=23
    if nt>=1: cap=13
    if nt>=2: cap=8
    # side supply: coverage x-range [x-5,x+6], y-range [y-5,y+6]
    cx0,cx1,cy0,cy1=x-5,x+6,y-5,y+6
    if a<=cx0 and cx1<=a+W-1:
        for g in (b-(y+2), y-(b+H)):
            if 0<=g<=6: cap=min(cap,SIDE[g])
    if b<=cy0 and cy1<=b+H-1:
        for g in (a-(x+2), x-(a+W)):
            if 0<=g<=6: cap=min(cap,SIDE[g])
    # 3x3 sub-block group count, 9 shifts
    best=99
    blocks=[]
    for i in range(max(1,x-7),min(67,x+6)+1):
        for j in range(max(1,y-7),min(67,y+6)+1):
            if rect_hits_Q(Q,i,j,3,3): continue
            if i<=x+1 and x<=i+2 and j<=y+1 and y<=j+2: continue
            blocks.append((i,j))
    for s in range(3):
        for t in range(3):
            best=min(best,len({((i+s)//3,(j+t)//3) for i,j in blocks}))
    return min(cap,best), nt>0
def build(Q,P,free3,free5,core_ok=True,budget=None):
    cnt=counted(Q); cells=set(cnt)
    J=jmax(P); defbud=23*P-217
    m=cp_model.CpModel()
    pl=[]  # (var, cellset)
    cover={}
    types=[('m',3,3,'hv'),('m',5,5,'hv'),('m',6,4,'v'),('m',4,6,'h'),('c',9,9,'hv')]
    if free3: types.append(('f3',3,3,''))
    if free5: types.append(('f5',5,5,''))
    types.append(('p',2,2,''))
    seen=set(); f3=[];f5=[];cores=[];poles=[];jp=[];defs=[]
    portcons=[]
    for kind,w,h,axes in types:
        for (cx,cy) in cells:
            for x in range(cx-w+1,cx+1):
                for y in range(cy-h+1,cy+1):
                    if x<1 or y<1 or x+w-1>69 or y+h-1>69: continue
                    if rect_hits_Q(Q,x,y,w,h): continue
                    key=(kind,w,h,x,y)
                    if key in seen: continue
                    seen.add(key)
                    body=[(i,j) for i in range(x,x+w) for j in range(y,y+h)]
                    if kind in ('m','c'):
                        for ax in axes:
                            if ax=='h': E=[[(x-1,j) for j in range(y,y+h)],[(x+w,j) for j in range(y,y+h)]]
                            else: E=[[(i,y-1) for i in range(x,x+w)],[(i,y+h) for i in range(x,x+w)]]
                            if kind=='c': E=[[e[1],e[4],e[7]] for e in E]
                            if kind=='m':
                                E=[[c for c in e if valid(Q,*c)] for e in E]
                                if any(len(e)==0 for e in E): continue
                            else:
                                if not all(valid(Q,*c) for e in E for c in e): continue
                            v=m.NewBoolVar('')
                            pl.append((v,body)); portcons.append((kind,v,E))
                            if kind=='c': cores.append(v)
                    elif kind=='p':
                        cap,isj=polecap(Q,x,y)
                        if isj and J==0: continue
                        d=23-cap
                        if d>defbud: continue
                        v=m.NewBoolVar(''); pl.append((v,body)); poles.append(v); defs.append(d*v)
                        if isj: jp.append(v)
                    else:
                        v=m.NewBoolVar(''); pl.append((v,body)); (f3 if kind=='f3' else f5).append(v)
    for v,body in pl:
        for c in body: cover.setdefault(c,[]).append(v)
    for c,vs in cover.items():
        if len(vs)>1: m.AddAtMostOne(vs)
    freev={}
    def free(c):
        if c not in cover: return None  # always free
        if c not in freev:
            fv=m.NewBoolVar(''); m.Add(fv+sum(cover[c])==1); freev[c]=fv
        return freev[c]
    for kind,v,E in portcons:
        for e in E:
            fs=[free(c) for c in e]
            if kind=='m':
                if any(f is None for f in fs): continue
                m.AddBoolOr(fs).OnlyEnforceIf(v)
            else:
                for f in fs:
                    if f is not None: m.AddImplication(v,f)
    if cores: m.Add(sum(cores)<=(1 if core_ok else 0))
    if f3: m.Add(sum(f3)<=free3)
    if f5: m.Add(sum(f5)<=free5)
    if poles: m.Add(sum(poles)<=P); m.Add(sum(defs)<=defbud)
    if jp: m.Add(sum(jp)<=J)
    obj=sum(k*(1-sum(cover[c])) if c in cover else k for c,k in cnt.items())
    if budget is None: m.Minimize(obj)
    else: m.Add(obj<=budget)
    return m
def solve(Q,P,free3,free5,budget,tl=60.0,exact=False):
    m=build(Q,P,free3,free5)
    s=cp_model.CpSolver(); s.parameters.num_workers=1; s.parameters.max_time_in_seconds=tl
    if not exact:
        # only need to know whether min <= budget
        pass
    st=s.Solve(m)
    return s.StatusName(st), s.ObjectiveValue() if st in (cp_model.OPTIMAL,cp_model.FEASIBLE) else None, s.BestObjectiveBound()
if __name__=='__main__':
    a,b,W,H,P,f3,f5=map(int,sys.argv[1:8])
    print(solve((a,b,W,H),P,f3,f5,0,tl=float(sys.argv[8]) if len(sys.argv)>8 else 60))
