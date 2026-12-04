from pathlib import Path
import os,sys,json
from collections import Counter
REPO=Path(__file__).resolve().parents[4]
RUNS=Path.home()/'zmd-work/runs'
ROOT=Path(os.environ.get('SEED_RUN',RUNS/'分块迭代-种分法')).expanduser().resolve()
if ROOT.is_relative_to(REPO):raise ValueError('运行目录必须在仓库外')
sys.path.insert(0,str(REPO/'求解器/分块法/迭代'))
from contracts import read,output,validate_contract,area_account
BASE=Path(os.environ.get('SPLIT_BATCH',RUNS/'分块迭代/跨面修订/批次')).expanduser().resolve()/'按内容复测'
A,B,C,D='炼蓝铁块','碎蓝铁块','研致密蓝铁','炼钢块'
O,P,S,F='蓝铁矿','砂叶粉末','钢块','蓝铁粉末'
group={A:2,B:2,C:1,D:1}
plant={'砂叶整圈种植':2,'砂叶满载采种':1,'砂叶满载粉碎':1}
class Plan:
 def __init__(self,case,name):
  self.case,self.name=case,name
  self.p=read(BASE/case/'输入.json')
  self.x,self.y,self.w,self.h=self.p['框']
  self.q={};self.links=[]
 def tile(self,k,x,y,w,h,s):
  self.q[k]=dict(版本=1,框=[x+self.x,y+self.y,w,h],规格=s,过界带=[])
  walls=[dict(r,起=r['起']-y) for r in self.p.get('墙口',[]) if x==0 and y<=r['起']<y+h]
  if walls:self.q[k]['墙口']=walls
 def flow(self,a,b,item,n=1):
  if n==0:return
  if a in self.q and b in self.q:
   x,y,w,h=self.q[a]['框'];u,v,i,j=self.q[b]['框']
   if x+w==u and min(y+h,v+j)>max(y,v):s='右'
   elif u+i==x and min(y+h,v+j)>max(y,v):s='左'
   elif y+h==v and min(x+w,u+i)>max(x,u):s='下'
   elif v+j==y and min(x+w,u+i)>max(x,u):s='上'
   else:raise ValueError([a,b])
  elif b in self.q:s={'上':'下','左':'右'}[a]
  else:s=b
  opp=dict(上='下',下='上',左='右',右='左')[s]
  for k,side,io in [(a,s,'出'),(b,opp,'进')]:
   if k in self.q:self.q[k]['过界带'] += [dict(边=side,向=io,货=item,速=20) for _ in range(n)]
  self.links.append([a,b,item,n])
 def save(self):
  from contracts import rect_cells
  cells=set()
  for q in self.q.values():
   validate_contract(q)
   c=rect_cells(q['框']);assert not cells&c;cells.update(c)
  assert cells==rect_cells(self.p['框'])
  assert sum((Counter(q['规格']) for q in self.q.values()),Counter())==Counter(self.p['规格'])
  dest=ROOT/self.case/self.name;dest.mkdir(parents=True,exist_ok=True)
  output(dest/'分法.json',dict(父=self.p,叶=self.q,线路=self.links))
def grid(case,nm,split,ycut):
 z=Plan(case,nm);w,h=z.w,z.h
 for i,(x,ww) in enumerate([(0,split),(split,w-split)]):
  for j,(y,hh) in enumerate([(0,ycut),(ycut,h-ycut)]):
   k=f'{i}{j}';z.tile(k,x,y,ww,hh,group)
 for j in range(2):
  l,r='0'+str(j),'1'+str(j)
  z.flow('左',l,O,4);z.flow(l,r,O,2);z.flow(l,r,S);z.flow(r,'右',S,2)
 for i in range(2):
  a,b=str(i)+'0',str(i)+'1';z.flow('上',a,P,2);z.flow(a,b,P)
 z.save()
def strips(case,nm,split=None,stage=False):
 z=Plan(case,nm);w,h=z.w,z.h;N=z.p['规格'][D]
 for j in range(N):
  y=j*h//N;hh=(j+1)*h//N-y;a,b,d=f'L{j}',f'R{j}',f'M{j}'
  if stage:
   cuts=split
   z.tile(a,0,y,cuts[0],hh,{A:2});z.tile(d,cuts[0],y,cuts[1]-cuts[0],hh,{B:2});z.tile(b,cuts[1],y,w-cuts[1],hh,{C:1,D:1})
   z.flow(a,d,'蓝铁块',2);z.flow(d,b,F,2)
  elif split:
   z.tile(a,0,y,split,hh,{A:2,B:2});z.tile(b,split,y,w-split,hh,{C:1,D:1});z.flow(a,b,F,2)
  else:
   b=a;z.tile(a,0,y,w,hh,group)
  z.flow('左',a,O,2);z.flow(b,'右',S)
  z.flow('上' if j==0 else prev,b,P,N-j);prev=b
 z.save()
def stagecols(case,nm):
 z=Plan(case,nm);w,h=z.w,z.h;N=z.p['规格'][D];widths=[w*24//100,w*48//100,w]
 for j in range(2):
  y=0 if j==0 else h*(N//2)//N;hh=h*(N//2)//N if j==0 else h-y
  n=N//2 if j==0 else N-N//2
  for i,s in enumerate([{A:2*n},{B:2*n},{C:n,D:n}]):
   x=widths[i-1] if i else 0;z.tile(f'{i}{j}',x,y,widths[i]-x,hh,s)
  a,b,c=[f'{i}{j}' for i in range(3)]
  z.flow('左',a,O,2*n);z.flow(a,b,'蓝铁块',2*n);z.flow(b,c,F,2*n);z.flow(c,'右',S,n)
 z.flow('上','20',P,N);z.flow('20','21',P,N-N//2);z.save()
def beta(nm,pw,sw,stage=False):
 # two identical 18-row halves. plant column beside right wall, steel exits through it.
 z=Plan('乙26x36',nm)
 for j in range(2):
  t=f'田{j}';z.tile(t,26-pw,18*j,pw,18,plant)
  for i in range(3):
   n=3*j+i;a,b=f'线{n}',f'后{n}'
   if stage:
    z.tile(a,0,n*6,sw,6,{A:2,B:2});z.tile(b,sw,n*6,26-pw-sw,6,{C:1,D:1});z.flow(a,b,F,2)
   else:b=a;z.tile(a,0,6*n,26-pw,6,group)
   z.flow(t,b,P);z.flow(b,t,S)
  z.flow(t,'右',S,3)
 z.save()
if __name__=='__main__':
 for case in ['甲4-23x24','甲4-21x21','甲4-20x19','甲4-19x18','甲3-17x17']:
  z=Plan(case,'');w,h=z.w,z.h
  if w>=21:
   grid(case,'四象限',w//2,h//2);strips(case,'整线横排')
  strips(case,'前后工段',max(8,w*43//100)); stagecols(case,'工序纵列')
  if w==23:grid(case,'错配余宽',12,13)
 beta('整线邻田',7,0);beta('整线宽田',8,0);beta('两段邻田',7,9,True)
