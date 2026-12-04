from worker import *
import concurrent.futures as cf
tasks=[]
for p in sorted(ROOT.glob('*/*/分法.json')):
 qs=read(p)['叶']
 if p.parent.name=='研磨贴田':
  tasks+= [(p.parent/'定边'/k,q,75,2) for k,q in qs.items()]
  continue
 if p.parent.name=='整线横排':continue
 ss={k:read(p.parent/'定边'/k/'计时.json')['结果'] for k in qs}
 if '证无解' in ss.values() or '超时' not in ss.values():continue
 tasks +=[(p.parent/'定边加时'/k,qs[k],100,2) for k in qs if ss[k]=='超时']
if __name__=='__main__':
 with cf.ProcessPoolExecutor(1) as pool:
  for f in cf.as_completed([pool.submit(singleton,t) for t in tasks]):print(f.result(),flush=True)
