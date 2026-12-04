from fit import *
from concurrent.futures import ProcessPoolExecutor,as_completed
def manual(p):
 data=read(p);qs=data['叶'];groups=defaultdict(list);pinned={k:dict(q,过界带=[]) for k,q in qs.items()}
 owns={c:k for k,q in qs.items() for c in rect_cells(q['框'])}
 for a,b,it,n in data['线路']:groups[a,b]+= [it]*n
 for (a,b),items in groups.items():
  k=a if a in qs else b;neigh=b if a in qs else a
  q=qs[k];opts=[]
  for side in SIDES:
   d=SIDES.index(side)
   for j in range(q['框'][3 if side in '左右' else 2]):
    c=edge(q['框'],side,j);adj=step(c,d)
    if owns.get(adj,side)==neigh:opts.append((side,j,c,adj))
  assert len({u[0] for u in opts})==1 and len(opts)>=len(items)
  for i,it in enumerate(items):
   side,j,c,adj=opts[(2*i+1)*len(opts)//(2*len(items))]
   dir1='出' if k==a else '进';pinned[k]['过界带'].append(dict(边=side,向=dir1,货=it,速=20,格=j))
   if neigh in qs:
    sid=SIDES[(SIDES.index(side)+2)%4];pinned[neigh]['过界带'].append(dict(边=sid,向='进' if dir1=='出' else '出',货=it,速=20,格=slot_at(qs[neigh]['框'],sid,adj)))
 audit_plan(data['父'],list(pinned.values()),False)
 return pinned
def main():
 jobs=[];plans=[]
 for c,n in [('甲4-23x24','四象限'),('甲4-23x24','错配余宽'),('甲4-23x24','工序纵列'),('甲4-23x24','两级错配'),('甲4-21x21','两级错配')]:
  p=ROOT/c/n/'分法.json';dst=p.parent/'边段均排';qs=manual(p);output(dst/'定格合同.json',qs);plans.append((p,dst,qs))
  for k,q in qs.items():jobs.append((dst/k,q,45,2))
 with ProcessPoolExecutor(1) as pool:
  for f in as_completed([pool.submit(singleton,t) for t in jobs]):print(f.result(),flush=True)
 for p,dst,qs in plans:
  rows=[];where={};chosen={}
  for k,q in qs.items():
   st=read(dst/k/'计时.json');rows.append([k,len(q['过界带']),st])
   if st['结果']=='摆出':where[k]=dst.name+'/'+k;chosen[k]=sol(dst/k)
  r=dict(拼成=False,逐叶=rows,见证=where)
  if len(chosen)==len(qs):
   parent=read(p)['父'];ns=audit_plan(parent,list(qs.values()),False)
   full=join(parent,list(qs.values()),list(chosen.values()),dst);r.update(拼成=True,接缝数=ns,占格=area_account(parent,full['施工清单']),分块占格={k:area_account(q,chosen[k]['施工清单']) for k,q in qs.items()})
  output(dst/'结果.json',r)
if __name__=='__main__':main()
