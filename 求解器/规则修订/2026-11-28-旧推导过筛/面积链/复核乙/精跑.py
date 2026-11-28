import json, time
from multiprocessing import Pool
from collections import defaultdict
from 精 import decide
def run(arg):
    tag,j=arg
    name,A,W,H,P,bud,a,b,k3,k5=j
    if name=='base' and A==1092 and P==10: bud=21
    r=decide((a,b,W,H),P,k3,k5,bud,workers=8,tl=600)
    return tag,j,bud,r[0],r[3]
if __name__=='__main__':
    d=json.load(open('待精.json'))
    args=[('need',j) for j in d['need']]+[('sample',j) for j in d['sample']]
    out=[]
    with Pool(3) as p:
        for r in p.imap_unordered(run,args): out.append(r); print(*r,flush=True)
    json.dump(out,open('精跑结果.json','w'))
