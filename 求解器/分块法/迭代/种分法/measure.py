from fit import *
import itertools,subprocess
from common import SIM
def transit(q,s):
 virtual={r['名'] for r in s['实际格位']}
 t=set();other=set();tot=0;n=0
 for net in s['线路']:
  cells=set(map(tuple,net['路径'][1:-1]))
  if net['从'] in virtual and net['到'] in virtual:
   t.update(cells);tot+=len(net['路径'])-2;n+=1
  else:other.update(cells)
 assert len(t|other)==area_account(q,s['施工清单'])['带桥']
 return dict(路过线段=n,逐线格=tot,路过实格=len(t),与本地线共用=len(t&other),只供路过=len(t-other))
def measure(d):
 data=read(d.parent/'分法.json');qs=data['叶'];res=read(d/'结果.json')
 s={k:sol(d.parent/path) for k,path in res['见证'].items()}
 groups={c:k for k,q in qs.items() for c in rect_cells(q['框'])}
 occ={};tally={k:transit(q,s[k]) for k,q in qs.items()}
 net=read(d/'施工.json');sealed=read(d/'封口.json');zero=read(d/'零步.json');seams=read(d/'接缝.json')
 units=zero['摆件'][:len(net['施工'])]
 poles=[];mach=[]
 for u in units:
  x,y,w,h=u['矩形'];kind=u['种类']
  if kind=='供电桩':poles.append((x,y))
  elif kind not in ('桥接器','传送带'):mach.append((x,y,w,h))
  for c in rect_cells(u['矩形']):occ[c]=kind
 rc=[];direct=0
 for row in seams:
  a=tuple(row['发送格']);b=next(tuple(v) for v in row['格'] if tuple(v)!=a)
  assert occ[b] in ('桥接器','传送带');direct+=occ[a] not in ('桥接器','传送带');rc.append(b)
 report=dict(分叶=tally,接货线数=len(rc),接货带桥格=len(set(rc)),机口直发=direct,运输件发送=len(rc)-direct,原桩数=len(poles))
 for local,name in [(True,'仅本块'),(False,'允许跨缝')]:
  sets=[{p for p in poles if x-6<=p[0]<=x+w+4 and y-6<=p[1]<=y+h+4 and (not local or groups[x,y]==groups[p])} for x,y,w,h in mach]
  kept=next(set(sub) for n in range(len(poles)+1) for sub in itertools.combinations(poles,n) if all(z.intersection(sub) for z in sets))
  dd=d/'规矩对照'/name;dd.mkdir(parents=True,exist_ok=True)
  items=[r for r in sealed['施工'] if r['种类'][0]!='供电桩' or tuple(r['位置']) not in poles or tuple(r['位置']) in kept]
  output(dd/'封口.json',dict(sealed,施工=items))
  with (dd/'零步.json').open('w') as o:subprocess.run([SIM,dd/'封口.json','--走','0'],stdout=o,check=True)
  zz=read(dd/'零步.json')['摆件'];allm=[r for r in zz if tuple(r['矩形'][:2]) in groups and r['种类'] in ('精炼炉','粉碎机','研磨机')]
  assert len(allm)==len(mach) and all(r['有电'] for r in allm)
  def channels(us):return {(tuple(v['格']),v['边'],v['出']) for u in us for v in u['端口'] if v['接通']}
  assert channels(zz)==channels(zero['摆件'])
  report[name]=dict(原桩位上最少根数=len(kept),保留位置=sorted(kept),有电机器=len(allm),接通端口相同=True)
 output(d/'接口实测.json',report)
 # crop away the disposable fixture using the official output order
 output(d/'块内图面.json',dict(zero,摆件=units))
 subprocess.run([sys.executable,'-B',str(REPO/'规则模拟器/画图/画图.py'),str(d/'块内图面.json'),'--格宽','52','--输出',str(d/'工厂.png')],check=True)
 return report
if __name__=='__main__':
 for x in sys.argv[1:]:print(measure(ROOT/x))
