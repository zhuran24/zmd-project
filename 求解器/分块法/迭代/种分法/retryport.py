from segments import *
if __name__=='__main__':
 d=ROOT/'甲4-23x24/工序纵列';data=read(d/'分法.json');p=data['父'];qs=data['叶'];base=read(d/'逆工序/结果.json')
 own={c:k for k,q in qs.items() for c in rect_cells(q['框'])}
 chosen={k:sol(d/base['见证'][k]) for k in ['20','21','10','00']}
 refs={k:base['见证'][k] for k in chosen};bad=[{tuple(r['位置']) for r in sol(d/'逆工序/11')['实际格位'] if r['边']=='左'}]
 for i in range(1,13):
  dst=d/f'改下排口{i:02}';res=dict(拼成=False,逐叶=[],见证=dict(refs))
  for k,neighbor in [('11','21'),('01','11')]:
   q=qs[k];pins=project(q,k,own,chosen[neighbor]);free=q['过界带'][:]
   for r in pins:free.remove({a:b for a,b in r.items() if a!='格'})
   sub=dict(q,过界带=free+pins)
   class Different(Block):
    def __init__(self,*args,**kw):
     super().__init__(*args,**kw)
     for cells in bad:
      vs=[v for _,c,direc,io,tag,v in self.pins if direc==3 and io=='进' and c in cells]
      self.m.add(sum(vs)<len(cells))
   if k=='11':exact.Block=Different
   try:st=runleaf(dst/k,sub,15,2)
   finally:exact.Block=Block
   res['逐叶'].append([k,len(pins),st]);print(i,k,st,flush=True)
   if st['结果']!='摆出':break
   chosen[k]=sol(dst/k);res['见证'][k]=dst.name+'/'+k
   if k=='11':bad.append({tuple(r['位置']) for r in chosen[k]['实际格位'] if r['边']=='左'})
  else:
   subs={k:fixed(q,chosen[k]) for k,q in qs.items()}
   ns=audit_plan(p,list(subs.values()),False);full=join(p,list(subs.values()),[chosen[k] for k in qs],dst)
   output(dst/'定格合同.json',subs);res.update(拼成=True,接缝数=ns,占格=area_account(p,full['施工清单']),分块占格={k:area_account(q,chosen[k]['施工清单']) for k,q in qs.items()})
  output(dst/'已排除的下排来料口.json',[sorted(s) for s in bad]);output(dst/'结果.json',res)
  if res['拼成'] or res['逐叶'][0][2]['结果']!='摆出':break
