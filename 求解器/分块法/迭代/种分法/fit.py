from worker import *
from collections import defaultdict
from contracts import SIDES,step,edge,slot_at,rect_cells
from assemble import join
from audit import audit_plan
def fixed(q,s):
 return dict(q,过界带=[{j:r[j] for j in ['边','向','货','速','格']} for r in s['实际格位']])
def project(q,k,owners,s):
 pins=[]
 for r in s['实际格位']:
  c=step(tuple(r['位置']),SIDES.index(r['边']));a=owners.get(c)
  if a!=k:continue
  side=SIDES[(SIDES.index(r['边'])+2)%4]
  pins.append(dict(边=side,向='进' if r['向']=='出' else '出',货=r['货'],速=r['速'],格=slot_at(q['框'],side,c)))
 return pins
def fit(plan,order,sec,tag):
 data=read(plan);qs=data['叶'];p=data['父'];dest=plan.parent/tag;dest.mkdir(exist_ok=True)
 owns={c:k for k,q in qs.items() for c in rect_cells(q['框'])}
 chosen={};where={};rows=[]
 for k in order:
  q=qs[k];pins=sum([project(q,k,owns,s) for s in chosen.values()],[])
  rest=q['过界带'][:]
  for r in pins:
   v={a:b for a,b in r.items() if a!='格'}
   if v not in rest:break
   rest.remove(v)
  else:
   loc=plan.parent/'定边'/k
   for stage in ['定边加时','定边加提示','定边段']:
    extra=plan.parent/stage/k
    if (extra/'计时.json').exists() and read(extra/'计时.json')['结果']=='摆出':loc=extra
   s=sol(loc) if (loc/'计时.json').exists() and read(loc/'计时.json')['结果']=='摆出' else None
   if s is None or any(r not in fixed(q,s)['过界带'] for r in pins):
    loc=dest/k
    state=runleaf(loc,dict(q,过界带=rest+pins),sec,2)
    rows.append([k,len(pins),state])
    if state['结果']!='摆出':break
    s=sol(loc)
   else:rows.append([k,len(pins),'沿用定边见证'])
   chosen[k]=s;where[k]=str(loc.relative_to(plan.parent));continue
  rows.append([k,'先行叶的接口落入错误边段']);break
 result=dict(顺序=order,逐叶=rows,见证=where,拼成=False)
 if len(chosen)==len(qs):
  kids=[fixed(q,chosen[k]) for k,q in qs.items()]
  try:
   seams=audit_plan(p,kids,False)
   expected=Counter({});actual=Counter()
   for a,b,it,n in data['线路']:expected[a,b,it]+=n
   for k,s in chosen.items():
    for r in s['实际格位']:
     v=owns.get(step(tuple(r['位置']),SIDES.index(r['边'])),r['边'])
     if r['向']=='出':actual[k,v,r['货']]+=1
     elif v not in qs:actual[v,k,r['货']]+=1
   assert actual==expected
   full=join(p,kids,[chosen[k] for k in qs],dest,opening={'砂叶整圈种植':['砂叶种子',40]} if '墙口' in p else None)
   result.update(拼成=True,接缝数=seams,占格=area_account(p,full['施工清单']),分块占格={k:area_account(q,chosen[k]['施工清单']) for k,q in qs.items()})
   output(dest/'定格合同.json',dict(zip(qs,kids)))
  except Exception:result['验算异常']=traceback.format_exc()
 output(dest/'结果.json',result)
 return result
if __name__=='__main__':
 import argparse
 ap=argparse.ArgumentParser();ap.add_argument('plan');ap.add_argument('tag');ap.add_argument('seconds',type=int);ap.add_argument('order',nargs='*');a=ap.parse_args()
 f=ROOT/a.plan/'分法.json';print(fit(f,a.order or list(read(f)['叶']),a.seconds,a.tag))
