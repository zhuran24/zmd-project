from fit import *
import concurrent.futures as cf
def main():
 plans=[('前后工段','直线0'),('工序纵列','改下排口01'),('整线横排','整线直通')]
 jobs=[];todo=[]
 for n,t in plans:
  d=ROOT/'甲4-23x24'/n;qs=read(d/t/'定格合同.json');dst=d/'全定格冷验';output(dst/'定格合同.json',qs)
  todo.append((d,qs,dst))
  jobs.extend((dst/k,q,60,2) for k,q in qs.items())
 with cf.ProcessPoolExecutor(1) as pool:
  for f in cf.as_completed([pool.submit(singleton,t) for t in jobs]):print(f.result(),flush=True)
 for d,qs,dst in todo:
  p=read(d/'分法.json')['父'];rows=[];sols={};where={}
  for k,q in qs.items():
   st=read(dst/k/'计时.json');rows.append([k,len(q['过界带']),st])
   if st['结果']=='摆出':sols[k]=sol(dst/k);where[k]=dst.name+'/'+k
  r=dict(拼成=False,逐叶=rows,见证=where)
  if len(qs)==len(sols):
   n=audit_plan(p,list(qs.values()),False);full=join(p,list(qs.values()),list(sols.values()),dst)
   r.update(拼成=True,接缝数=n,占格=area_account(p,full['施工清单']),分块占格={k:area_account(q,sols[k]['施工清单']) for k,q in qs.items()})
  output(dst/'结果.json',r)
if __name__=='__main__':main()
