from fit import *
import copy
def merge_hint(q,parts):
 blocked=rect_cells(q['框']);rows=[];pins=[]
 for s in parts:
  for r in s['实际格位']:
   c=step(tuple(r['位置']),SIDES.index(r['边']))
   if c not in blocked:
    pins.append(r)
  rows.extend(copy.deepcopy(s['线路']))
 # Stitch two pieces of one crossing route, removing their common edge.
 inner={r['名'] for s in parts for r in s['实际格位'] if r not in pins}
 for r in rows[:]:
  if r['到'] not in inner:continue
  k=next(k for k in rows if k['从'] in inner and k['路径'][:2]==r['路径'][-2:])
  r['到']=k['到'];r['路径']+=k['路径'][2:];rows.remove(k)
 ordered=[]
 for i,r in enumerate(q['过界带']):
  hit=next(a for a in pins if all(a[k]==v for k,v in r.items()))
  ordered.append(dict(hit,格=slot_at(q['框'],hit['边'],hit['位置']),线=i));pins.remove(hit)
 assert not pins
 pieces=sum((s['施工清单']['施工'] for s in parts),[])
 return {'施工清单':{'施工':pieces},'新立桩':[u['位置'] for u in pieces if u['种类'][0]=='供电桩'],'线路':rows,'实际格位':ordered}
def check(q,d,wit,pin):
 d.mkdir(parents=True,exist_ok=True);output(d/'题目.json',q);output(d/'见证提示.json',wit)
 t=time.monotonic()
 s=solve(q,d,45,False,True,witness=d/'见证提示.json',pin=pin,workers=2)
 st=dict(结果=s['状态'],墙秒=round(time.monotonic()-t,3),CP秒=s['求解秒'],时限=45,线程=2)
 output(d/'计时.json',st);return s,st
if __name__=='__main__':
 base=ROOT/'甲4-23x24';src=base/'前后工段/直线0'
 for nm,tag in [('前后工段','全定格复放'),('整线横排','整线定格')]:
  f=base/nm/'分法.json';qs=read(f)['叶'];p=read(f)['父'];dst=f.parent/tag;where={};chosen={};subs={};rows=[]
  for k,q in qs.items():
   j=k[1:];parts=[sol(src/a) for a in ([k] if nm=='前后工段' else ['L'+j,'R'+j])]
   wit=merge_hint(q,parts)
   if nm=='整线横排' and k=='L0':
    free,st=check(q,f.parent/'定边加提示'/k,wit,False)
    assert free['状态']=='摆出'
   sub=fixed(q,wit);s,st=check(sub,dst/k,wit,True)
   assert s['状态']=='摆出',st
   rows.append([k,len(sub['过界带']),st]);chosen[k]=s;subs[k]=sub;where[k]=tag+'/'+k
  n=audit_plan(p,list(subs.values()),False)
  full=join(p,list(subs.values()),list(chosen.values()),dst)
  res=dict(逐叶=rows,见证=where,拼成=True,接缝数=n,占格=area_account(p,full['施工清单']),分块占格={k:area_account(q,chosen[k]['施工清单']) for k,q in qs.items()})
  output(dst/'定格合同.json',subs);output(dst/'结果.json',res)
  print(nm,res['占格'],flush=True)
