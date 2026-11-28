from fractions import Fraction as Q
from itertools import product
from math import ceil
from collections import Counter
from ortools.sat.python import cp_model as cp

def tilings():
    # Explicitly lay all the mouth cells; reject double coverage of the corner.
    from collections import namedtuple
    for omitted_left, omitted_bottom in product(range(24),repeat=2):
        edges=[]
        for axis,split in enumerate((omitted_left, omitted_bottom)):
            used=set()
            first=[]
            for k in range(23):
                start=3*k+int(k>=split)
                used.update(((0,t) if axis==0 else (t,0)) for t in range(start,start+3))
                first.append((1,start+1) if axis==0 else (start+1,1))
            edges.append((used,first))
        if edges[0][0]&edges[1][0]:continue
        outside={(0,i) for i in range(70)}|{(i,0) for i in range(70)}
        q,=outside-edges[0][0]-edges[1][0]
        sources=set(edges[0][1]+edges[1][1])
        assert len(sources)==46
        yield q,sources

def inner_poles(src):
    m=cp.CpModel()
    occupied={}
    contact=[]
    for i,j in product(range(1,69),repeat=2):
        if min(i,j)>1:continue
        body={(i+u,j+v) for u,v in product(range(2),repeat=2)}
        if body&src:continue
        z=m.new_bool_var('')
        for g in body:occupied.setdefault(g,[]).append(z)
        contact.append(z*sum(min(g)==1 for g in body))
    for v in occupied.values():m.add_at_most_one(v)
    m.maximize(sum(contact))
    solver=cp.CpSolver()
    solver.parameters.num_workers=1
    assert solver.solve(m)==cp.OPTIMAL
    return round(solver.objective_value)

def table(n):
    grinder,shaper,packer,filler=n
    return (max(0,Q(379-8*grinder,2)),max(0,22-2*shaper),
            (24,18,10,6,2)[packer-3] if packer<=7 else 0,
            (14,6,2)[filler-3] if filler<=5 else 0)

def shape_weight(lim):
    # Integral half-item extreme points of a fixed active-port support.
    cost={s:99 for s in range(5)}
    for v in product(range(3),repeat=3):
        s=sum(v)
        if s>4:continue
        pos=[j for j,x in enumerate(v) if x>0]
        weight=sum(v[i]+v[j] for i,j in zip(pos,pos[1:]))
        cost[s]=min(cost[s],weight)
    row={0:0}
    for _ in range(lim):
        row={a:min(row[a-b]+cost[b] for b in cost if a-b in row) for a in range(max(row)+5)}
    return Q(row[22],2)

def shapes(a):
    return [(x,y) for x in range(6,67) for y in range(x,67) if x*y==a]

def main():
    rates=list(map(Q,'68 51 31.5 5.5 6 32 16 .6 .55'.split()))
    ns=[ceil(t*r) for t,r in zip([1]*7+[5,5],rates)]
    sizes=[9,9,24,9,9,25,25,24,24]
    footprint=sum(x*y for x,y in zip(ns,sizes))
    baseline=[ns[i] for i in (2,3,7,8)]
    points=ceil(sum(table(baseline)))
    space=70**2-(footprint+9**2+46*3)
    constant=4*space-273-312-307-points
    print('机器',ns,sum(ns),footprint,'按尺寸',[(k,sum(n for n,t in zip(ns,sizes) if t==k)) for k in (9,25,24)])
    print('剩余',space,'四权',table(baseline),'取整',points,'方向常数',619+273+points,'面积常数',constant)
    for i,size in enumerate(sizes+[9]):
        d=[]
        for k in range(28):
            n=baseline[:]
            if i in (2,3,7,8):n[(2,3,7,8).index(i)]+=k
            d.append(4*k*size+ceil(sum(table(n)))-points)
        inc=[y-x for x,y in zip(d,d[1:])]
        print('增配',i,'首/最低/最终',inc[0],min(inc),inc[-1],'逐台',inc[:17])
    cnt=Counter()
    for q,src in tilings():
        h={0:9,69:9,3:2,66:2}.get(sum(q),0)
        cnt[h,inner_poles(src)]+=1
    low=ceil(Q(1002+min(h-k for h,k in cnt),4))
    print('47种实际桩位最优化',cnt, 'T+F+E',low,'A+4P',space-low)
    jp=lambda p:min(p,(23*p-217)//10,(54*p-520)//25)
    print('边桩',[(p,jp(p),16*p-2*jp(p)) for p in range(10,15)])
    for delta,target in [(0,1092),(34,1083),(36,1083),(70,1075),(72,1075),(136,1060)]:
        top=(constant-160-delta)//4
        for a in range(top,target-1,-1):
            js={p:[j for j in range(jp(p)+1) if 4*a+16*p-2*j+delta<=constant] for p in range(10,(constant-4*a-delta)//14+1)}
            print('面积',a,'Δ',delta,'尺寸/原方向起点数',[(x,y,(67-x)*(67-y)) for x,y in shapes(a)],'边桩',js)
    print('三件/一箱中大',[(constant-160-i)//4 for i in (102,124)])
    print('塑形六、七台进料计权',shape_weight(6),shape_weight(7))
    flow=sum(map(Q,'34 18 34 34 18 31.5 21 21 11 11 11 17 17 9 5.5 6 5.5 .6 .55'.split()))
    for box in (0,1):
        need=flow+8*(1-box)
        a=space-40-9*box-ceil(need)
        print('无桥',box,need,ceil(need),a,shapes(a),a-1,shapes(a-1))
    print('旧1044',shapes(1044))
if __name__=='__main__': main()
