from seeds import *
import time,traceback,os
from exact import solve
from fixture_retry import retry
def runleaf(dir,q,sec=45,n=2):
 dir.mkdir(parents=True,exist_ok=True)
 output(dir/'题目.json',q)
 start=time.monotonic()
 try:
  result=solve(q,dir,sec,False,direct=True,workers=n)
 except Exception:
  err=traceback.format_exc();(dir/'异常.log').write_text(err)
  try:
   if not (dir/'candidate.json').exists():raise RuntimeError(err)
   result=read(retry(dir)/'exact.json')
  except Exception:
   (dir/'补验异常.log').write_text(traceback.format_exc());result={'状态':'验收失败'}
 status=dict(结果=result['状态'],墙秒=round(time.monotonic()-start,3),CP秒=result.get('求解秒'),时限=sec,线程=n)
 output(dir/'计时.json',status)
 return status
def sol(dir):
 f=dir/'exact.json'
 return read(f if f.exists() else dir/'补验/exact.json')
def singleton(t):
 d,q,s,n=t
 return str(d),runleaf(d,q,s,n)
if __name__=='__main__':
 import concurrent.futures as cf
 jobs=[]
 for plan in sorted(ROOT.glob('*/*/分法.json'),key=lambda p:('23x24' not in str(p),p.name)):
  for k,q in read(plan)['叶'].items():
   d=plan.parent/'定边'/k
   if not (d/'计时.json').exists():jobs.append((d,q,int(os.getenv('SEC','35')),2))
 with cf.ProcessPoolExecutor(1) as pool:
  for f in cf.as_completed([pool.submit(singleton,t) for t in jobs]):print(f.result(),flush=True)
