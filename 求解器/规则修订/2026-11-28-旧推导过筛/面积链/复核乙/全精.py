import json
from multiprocessing import Pool
from collections import defaultdict
from 筛 import jobs
from 精 import decide
def run(j):
    name,A,W,H,P,bud,a,b,k3,k5=j
    if name=='base' and A==1092 and P==10: bud=21   # test X0+Y0>=22
    st=decide((a,b,W,H),P,k3,k5,bud,workers=1,tl=300)[0]
    return j,bud,st
if __name__=='__main__':
    out=[]
    with Pool(24) as p:
        for r in p.imap_unordered(run,jobs,chunksize=4): out.append(r)
    json.dump(out,open('全精结果.json','w'))
    g=defaultdict(lambda:[0,defaultdict(int),[]])
    for j,bud,st in out:
        k=j[:5]+(bud,); g[k][0]+=1; g[k][1][st]+=1
        if st!='INFEASIBLE': g[k][2].append((j[6],j[7],st))
    for k in sorted(g): print(k,g[k][0],dict(g[k][1]),g[k][2][:20])
