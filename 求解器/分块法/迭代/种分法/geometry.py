from segments import *
def audit(f):
 data=read(f);qs=data['叶'];w=data['父'];base=rect_cells(w['框']);owners={c:k for k,q in qs.items() for c in rect_cells(q['框'])}
 assert set(owners)==base and sum(len(rect_cells(q['框'])) for q in qs.values())==len(base)
 assert Counter(w['规格'])==sum((Counter(q['规格']) for q in qs.values()),Counter())
 walls=lambda q:Counter((r['边'],edge(q['框'],r['边'],r['起']),r['矿']) for r in q.get('墙口',[]))
 assert walls(w)==sum((walls(q) for q in qs.values()),Counter())
 root=Counter((r['边'],r['向'],r['货'],r['速']) for r in w['过界带']);ext=Counter();segments={}
 for k,q in qs.items():
  validate_contract(q);m=defaultdict(list)
  for side in SIDES:
   d=SIDES.index(side);length=q['框'][3 if d%2 else 2]
   for j in range(length):
    other=owners.get(step(edge(q['框'],side,j),d),side)
    m[other,side].append(j)
  counts=Counter();sumdegree=Counter()
  for (a,it,io),n in want(data,k).items():
   (side,)=[s for other,s in m if other==a]
   sumdegree[a,side]+=n;counts[side,io,it,20]+=n
   if a not in qs:ext[side,io,it,20]+=n
  assert counts==Counter((r['边'],r['向'],r['货'],r['速']) for r in q['过界带'])
  for key,n in sumdegree.items():assert n<=len(m[key])
  segments[k]=[dict(对面=nb,面=s,格范围=[min(sl),max(sl)],接口数=sumdegree[nb,s]) for (nb,s),sl in m.items()]
 assert ext==root
 parents=[]
 if len(qs)>8:
  for i in range(2):
   keys=[k for k,q in qs.items() if (q['框'][1]//18)==i];assert len(keys)<=8
   subs=[qs[k] for k in keys];fr=[0,i*18,26,18];assert set.union(*(rect_cells(q['框']) for q in subs))==rect_cells(fr)
   pins=[]
   for a,b,it,n in data['线路']:
    if a in keys and b in qs:assert b in keys
    if a in qs and b in keys:assert a in keys
    if a in keys and b not in qs:pins.extend([dict(边=b,向='出',货=it,速=20)]*n)
   parent=dict(版本=1,框=fr,规格=dict(sum((Counter(q['规格']) for q in subs),Counter())),过界带=pins,墙口=[dict(r,起=r['起']-fr[1]) for r in w['墙口'] if fr[1]<=r['起']<fr[1]+18])
   validate_contract(parent);parents.append(dict(合同=parent,子叶=keys))
 result=dict(叶数=len(qs),接缝段=segments,中间节点=parents,非空公共边线路总数=sum(n for a,b,_,n in data['线路'] if a in qs and b in qs))
 output(f.parent/'几何核对.json',result)
if __name__=='__main__':
 for f in ROOT.glob('*/*/分法.json'):audit(f)
