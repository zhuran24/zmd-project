from enumerate import cases
from local import decide
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess

def check(case):
    w,h,p,budget,sm,md=case
    stem='line_'+'_'.join(map(str,case))
    ref=Path('tracks')/(stem+'.open')
    want={(b,a,h,w,p,budget,sm,md,k) for a,b,w,h,p,budget,sm,md,k in
          (map(int,s.split()) for s in ref.read_text().splitlines())}
    if w==h:
        print('正方形',case,'全部坐标已扫')
        return
    result=subprocess.run(['./perimeter',*map(str,(h,w,p,budget,sm,md))],capture_output=True,text=True,check=True)
    got={tuple(map(int,s.split())) for s in result.stdout.splitlines()}
    assert got==want
    print(result.stderr.strip(),flush=True)
    for point in sorted(got):
        status=decide(point[:8],30,4)
        print('转置局部',point[:8],status,flush=True)
        assert status[0]=='INFEASIBLE'

if __name__=='__main__':
    with ThreadPoolExecutor(4) as pool:list(pool.map(check,cases()))
