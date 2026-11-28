from fractions import Fraction as Q
from math import ceil
from itertools import product
from collections import Counter
from arithmetic import tilings

battery,pill=Q(18,30),Q(33,60)
parts,orepow=10*battery,15*battery
bottles,flowerpow=10*pill,10*pill
steel=parts+2*bottles
grind=steel+orepow+flowerpow
sand=2*grind/3
flower=2*flowerpow
ore,iron=2*orepow,2*steel
press=ore+iron+sand/2+flower/2
refine=iron+steel
rates=[press,refine,grind,bottles,parts,sand+flower,(sand+flower)/2,battery,pill]
active=[ceil(r*t) for r,t in zip(rates,[1]*7+[5,5])]
incoming=[press,refine,3*grind,2*bottles,parts,sand+flower,(sand+flower)/2,25*battery,20*pill]
outgoing=[ore+iron+grind+2*flowerpow,refine,grind,bottles,parts,sand+flower,sand+flower,battery,pill]
receive=[max(n,ceil(t)) for n,t in zip(active,incoming)]
send=[max(n,ceil(t)) for n,t in zip(active,outgoing)]
print('基准各类批率',rates,'最低在产',active,'十九项总量',sum(outgoing)+iron+ore)
print('逐类接入下限',receive,sum(receive),'输出下限',send,sum(send))
print('边带、核心、成品入库',46,6,ceil(battery+pill),'S,R',sum(send)+52,sum(receive)+ceil(battery+pill))
assert sum(send)==260 and sum(receive)==305

hist=Counter()
I={(1,t) for t in range(1,70)}|{(t,1) for t in range(1,70)}
for q,sources in tilings():
    gaps=(q[1],q[0])
    B=set()
    for x,y in product(range(1,68),repeat=2):
        if min(x,y)!=1:continue
        body=set(product(range(x,x+3),range(y,y+3)))
        if not body&sources:B|=body&I
    t=g=0
    for axis,gap in enumerate(gaps):
        filled=[i for i in range(70) if i!=gap]
        s=set(filled[1::3])
        for center in s:
            g+=(center-3 in s and center+3 in s)
            for off in (-1,1):
                p=(1,center+off) if axis==0 else (center+off,1)
                t+=p in B
    subtotal=92-t+len(I-sources)-len(B)+2*g+3
    h={0:9,69:9,66:2,3:2}.get(sum(q),0)
    hist[h,t,len(B),g,subtotal]+=1
    assert subtotal+8+4==273+h
print('h/t/可占格/普通源/边带小计',sorted(hist.items()))

# Direct outer-edge count for every origin of the only 1098 rectangle.
checks={}
for w,h in ((18,61),(61,18)):
    for a,b in product(range(4,71-w),range(4,71-h)):
        intervals=0
        unfilled=0
        for start,length,level,span in ((a,w,b,h),(b,h,a,w)):
            line=[not (level+span==70 and start<=u<start+length) for u in range(1,70)]
            unfilled+=sum(line)
            intervals+=sum(z and (k==0 or not line[k-1]) for k,z in enumerate(line))
        sides=int(a+w==70)+int(b+h==70)
        lower=max(0,ceil(Q(unfilled-5*intervals-4,6)))
        checks.setdefault(sides,[]).append((unfilled,intervals,lower))
print('1098 按贴边数/最短待填/最多段/最小外边缺口',[(key,min(x for x,y,z in vals),max(y for x,y,z in vals),min(z for x,y,z in vals)) for key,vals in sorted(checks.items())])
