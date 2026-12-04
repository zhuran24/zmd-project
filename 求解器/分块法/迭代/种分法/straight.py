from fit import *
def tryit(i,xs,ys,case='甲4-23x24'):
 f=ROOT/case/'前后工段/分法.json';data=read(f);qs=data['叶'];dest=f.parent/f'直线{i}';dest.mkdir(exist_ok=True)
 where={};rows=[];subs={};chosen={}
 for k,q in qs.items():
  j=int(k[1:]); counts=Counter();new=[]
  for v in q['过界带']:
   sig=v['边'],v['货'];idx=counts[sig];counts[sig]+=1
   if v['货']==P:v=dict(v,格=xs[j+int(v['边']=='下')+idx])
   if v['货']==F:v=dict(v,格=ys[idx])
   new.append(v)
  loc=dest/k;status=runleaf(loc,dict(q,过界带=new),18,2);rows.append([k,len([v for v in new if '格' in v]),status])
  if status['结果']!='摆出':break
  s=sol(loc);subs[k]=fixed(q,s);chosen[k]=s;where[k]=str(loc.relative_to(f.parent))
 res=dict(拼成=False,逐叶=rows,见证=where,粉末列=xs,蓝粉行=ys)
 if len(qs)==len(chosen):
  try:
   seams=audit_plan(data['父'],list(subs.values()),False)
   joined=join(data['父'],list(subs.values()),list(chosen.values()),dest)
   res.update(拼成=True,接缝数=seams,占格=area_account(data['父'],joined['施工清单']),分块占格={k:area_account(q,chosen[k]['施工清单']) for k,q in qs.items()})
   output(dest/'定格合同.json',subs)
  except Exception:res['验算异常']=traceback.format_exc()
 output(dest/'结果.json',res)
 return res
if __name__=='__main__':
 for i,(xs,ys) in enumerate([([5,4,3,2],[1,4]),([6,5,4,3],[1,4]),([4,3,2,1],[0,4]),([6,5,4,3],[0,4]),([3,2,1,0],[0,4]),([3,6,9,12],[1,4]),([8,5,3,1],[1,4]),([10,8,6,4],[1,4])]):
  r=tryit(i,xs,ys);print(i,r['逐叶'][-1],r.get('验算异常',''),flush=True)
  if r['拼成']:break
