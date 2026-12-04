from fit import *
from model import Block
import exact
def want(data,k):
 return Counter({(a if b==k else b,v,'进' if b==k else '出'):n for a,b,v,n in data['线路'] if k in (a,b)})
def access(q,owners,c,d,io,item):
 side=SIDES[d];nbr=owners.get(step(tuple(c),d),side);return nbr,item,io
def actual(s,q,owns):
 return Counter(access(q,owns,r['位置'],SIDES.index(r['边']),r['向'],r['货']) for r in s['实际格位'])
def narrowed(p,k):
 data=read(p);qs=data['叶'];q=qs[k];owns={c:key for key,z in qs.items() for c in rect_cells(z['框'])};w=want(data,k)
 class Segmented(Block):
  def __init__(self,*args,**kwargs):
   super().__init__(*args,**kwargs)
   by=defaultdict(list)
   for ids,c,d,io,tag,v in self.pins:
    by[access(q,owns,c,d,io,q['过界带'][ids[0]]['货'])].append(v)
   for sig in by.keys()|w.keys():self.m.add(sum(by[sig])==w[sig])
 loc=p.parent/'定边段'/k
 output(loc/'边段要求.json',[[*sig,n] for sig,n in w.items()])
 exact.Block=Segmented
 try:
  status=runleaf(loc,q,75,2)
 finally:exact.Block=Block
 if status['结果']=='摆出':assert actual(sol(loc),q,owns)==w
 print(p.parent.name,k,status,flush=True)
if __name__=='__main__':
 for p in ROOT.glob('*/*/分法.json'):
  data=read(p);qs=data['叶'];owns={c:k for k,q in qs.items() for c in rect_cells(q['框'])}
  for k,q in qs.items():
   w=want(data,k);loc=p.parent/'定边'/k;st=read(loc/'计时.json')['结果']
   multiple=False
   for r in q['过界带']:
    s=r['边'];d=SIDES.index(s);length=q['框'][3 if s in '左右' else 2]
    dest={access(q,owns,edge(q['框'],s,i),d,r['向'],r['货'])[0] for i in range(length)}
    if len(dest)>1:multiple=True
   if multiple and (st=='超时' or st=='摆出' and actual(sol(loc),q,owns)!=w):narrowed(p,k)
