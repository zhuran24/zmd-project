from concurrent.futures import ThreadPoolExecutor
import subprocess
from pathlib import Path
from arithmetic import shapes
from itertools import product
import sys

def cases():
    # All tests needed for the formal conclusions. The two 1085 active-machine
    # branches already reduce to ordinary-small and no-free shapes on every origin.
    for a,delta,free3,free5 in [(1098,0,0,0),(1092,0,0,0),(1089,34,1,0),(1088,34,1,0),
            (1085,34,0,0),(1085,36,1,0),(1081,70,2,0),(1080,70,2,0),(1078,70,2,0),
            (1064,136,1,1),(1062,136,1,1),(1060,136,1,1)]:
        for w,h in shapes(a):
            for p in range(10,(4558-4*a-delta)//14+1):
                j=min(p,(23*p-217)//10,(54*p-520)//25)
                budget=4558-4*a-16*p+2*j-delta
                if budget<0 or (a==1060 and p==10):continue
                if a==1092 and p==10:budget=min(budget,21)
                yield w,h,p,budget,free3,free5

def run(case):
    name='line_'+'_'.join(map(str,case))
    with open('tracks/'+name+'.open','w') as f:
        p=subprocess.run(['./perimeter',*map(str,case)],stdout=f,stderr=subprocess.PIPE,text=True,check=True)
    print(p.stderr.strip(),flush=True)
if __name__=='__main__':
    Path('tracks').mkdir(exist_ok=True)
    with ThreadPoolExecutor(8) as pool:list(pool.map(run,cases()))
