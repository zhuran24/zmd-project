from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from itertools import product
from pathlib import Path
import subprocess
from 读账 import ROOT, STEEL, PLANT, GROUPS, problem_cases, relative_key, features, read, write
from 新题 import SOLVER

RUN=ROOT/'整组复测'

SHAPES={
    '炼钢1': [(9,11),(10,10),(12,8),(17,6),(9,12)],
    '植物1': [(10,11),(12,10),(10,12),(11,11),(9,14)],
    '植物2': [(19,11),(19,12),(10,23),(11,21),(12,20)],
}
SIDE_MAP={'上':'上','右':'上','下':'左','左':'左'}

def main():
    by_name={name.split('-')[0]:p for name,p in problem_cases() if name.endswith('-2.0') and name.split('-')[0] in SHAPES}
    rs=[]
    for family,seed in by_name.items():
        for (w,h),same in product(SHAPES[family],(True,False)):
            p=dict(seed,框=[(70-w)//2,(70-h)//2,w,h])
            if not same:
                p['过界带']=[dict(r,边=SIDE_MAP[r['边']]) for r in p['过界带']]
            id=f'{len(rs)+1:02d}'
            d=RUN/id
            d.mkdir(parents=True,exist_ok=True)
            write(d/'problem.json',p)
            rs.append(dict(id=id,family=family,edge='旧边向' if same else '换边向',p=p,features=features(p)))
    write(ROOT/'整组复测清单.json',rs)
    def one(r):
        d=RUN/r['id']
        with (d/'exact.log').open('w') as log:
            c=subprocess.run(['timeout','--kill-after=2','37',SOLVER,d/'problem.json',d,'--direct','--seconds','12','--workers','1'],stdout=log,stderr=subprocess.STDOUT)
        print(r['id'],r['family'],r['edge'],read(d/'exact.json')['状态'] if c.returncode==0 else f'退出{c.returncode}',flush=True)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(one,rs))

if __name__=='__main__':
    main()
