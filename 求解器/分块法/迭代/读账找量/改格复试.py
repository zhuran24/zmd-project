from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import random
import subprocess
from 读账 import ROOT, YES, NO, edge, tag, read, write
from 新题 import SOLVER
from 判别 import rows

RUN=ROOT/'等距复试'

def spread(p):
    sides=defaultdict(list)
    for r in p['过界带']:
        sides[r['边']].append(r)
    altered=[]
    physical=defaultdict(list)
    for s,rr in sides.items():
        length=p['框'][3 if s in '左右' else 2]
        n=len(rr)
        for i,row in enumerate(sorted(rr,key=lambda r:r['格'])):
            z=dict(row,格=(2*i+1)*length//(2*n))
            altered.append(z)
            physical[edge(p['框'],s,z['格'])].append(z)
    if any(len(k)>1 and (len(k)!=2 or tag(k[0])!=tag(k[1]) or k[0]['向']==k[1]['向']) for k in physical.values()):
        return None
    return dict(p,过界带=altered) if sorted(r['格'] for r in altered)!=sorted(r['格'] for r in p['过界带']) else None

def main():
    rng=random.Random(2604)
    rs=rows()
    rng.shuffle(rs)
    allocated=Counter()
    chosen=[]
    for r in rs:
        p=r['p']
        k=r['final']
        if r['free']!=YES or not 1<=r['features']['n']<=6 or k not in (YES,NO) or len(p['过界带'])>20:
            continue
        family=r['batch'].split('/')[0]
        if allocated[family,k]>=5 or allocated[k]>=16:
            continue
        q=spread(p)
        if q is None:
            continue
        allocated[family,k]+=1
        allocated[k]+=1
        id=f'{len(chosen)+1:02d}'
        d=RUN/id
        d.mkdir(parents=True,exist_ok=True)
        write(d/'problem.json',q)
        chosen.append(dict(r,id=id,altered=q))
    write(ROOT/'等距复试清单.json',chosen)
    def one(r):
        d=RUN/r['id']
        with (d/'exact.log').open('w') as log:
            c=subprocess.run(['timeout','--kill-after=2','25',SOLVER,d/'problem.json',d,'--direct','--seconds','8','--workers','1'],stdout=log,stderr=subprocess.STDOUT)
        print(r['id'],r['final'],read(d/'exact.json')['状态'] if c.returncode==0 else f'退出{c.returncode}',flush=True)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(one,chosen))

if __name__=='__main__':
    main()
