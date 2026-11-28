import sys, json
from multiprocessing import Pool
from 线DP import lb
from 周边 import jmax
def pairs(A): return [(w,A//w) for w in range(6,int(A**.5)+1) if A%w==0 and A//w<=66]
CASES=[('base',0,0,0,[1098,1092]),('shaper',34,1,0,[1089,1088,1085]),('box',36,1,0,[1089,1088,1085]),
       ('mix',70,2,0,[1081,1080,1078]),('special',136,1,1,[1064,1062,1060])]
jobs=[]
for name,D,k3,k5,As in CASES:
    for A in As:
        for (W,H) in pairs(A):
            for P in range(10,15):
                bud=4558-4*A-16*P+2*jmax(P)-D
                if bud<0: continue
                if name=='special' and A==1060 and P==10: continue
                for a in range(4,71-W):
                    for b in range(4,71-H):
                        jobs.append((name,A,W,H,P,bud,a,b,k3,k5))
def run(j):
    name,A,W,H,P,bud,a,b,k3,k5=j
    v,_=lb((a,b,W,H),P,k3,k5)
    return j,v
if __name__=='__main__':
    out=[]
    with Pool(24) as p:
        for j,v in p.imap_unordered(run,jobs,chunksize=8): out.append((j,v))
    json.dump(out,open('筛结果.json','w'))
    from collections import defaultdict
    g=defaultdict(lambda:[0,0,99])
    for j,v in out:
        k=j[:6]; g[k][0]+=1; g[k][2]=min(g[k][2],v)
        if v<=j[5]: g[k][1]+=1
    for k in sorted(g): print(k,'positions',g[k][0],'survive',g[k][1],'minlb',g[k][2])
