from fit import *
f=ROOT/'甲4-23x24/整线横排/分法.json';qs=read(f)['叶'];p=read(f)['父'];dst=f.parent/'整线直通';rows=[];chosen={};subs={};where={}
for k,q in qs.items():
 j=int(k[-1]);cs=Counter();pins=[]
 for r in q['过界带']:
  if r['货']==P:
   side=r['边'];m=j+int(side=='下')+cs[side];r=dict(r,格=14-m);cs[side]+=1
  pins.append(r)
 loc=dst/k;st=runleaf(loc,dict(q,过界带=pins),90,2);rows.append([k,sum('格' in r for r in pins),st]);print(rows[-1],flush=True)
 if st['结果']!='摆出':break
 s=sol(loc);subs[k]=fixed(q,s);chosen[k]=s;where[k]='整线直通/'+k
res=dict(逐叶=rows,见证=where,拼成=False)
if len(chosen)==len(qs):
 n=audit_plan(p,list(subs.values()),False);w=join(p,list(subs.values()),list(chosen.values()),dst)
 res.update(拼成=True,接缝数=n,占格=area_account(p,w['施工清单']),分块占格={k:area_account(q,chosen[k]['施工清单']) for k,q in qs.items()})
 output(dst/'定格合同.json',subs)
output(dst/'结果.json',res)
