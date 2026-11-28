"""仅把原 JSON 的矩形和机身坐标当输入。从头划格，不读取其求解状态、X、Y、K 或 h。"""
import json
from collections import Counter
from pathlib import Path
from 联合 import cells,faces,tracks,pole_cap
from 数值 import areas,counts,delta,band_sources
repo=Path(__file__).resolve().parents[5]
source=repo/'求解器/规则修订/2026-11-28-旧推导过筛/后续/面积后果'
# IDs for the surplus machine counts: 0 crusher, 3 shaper, 6 seed, 9 box.
rows=[
 ('49_18_21_52_10_0_base',[]),
 ('44_28_26_42_10_0_base',[]),
 ('42_31_28_39_10_0_base',[]),
 ('39_35_31_35_10_0_shaperleft',[3]),
 ('39_35_31_35_10_0_shaperbottom',[3]),
 ('51_13_19_57_10_0_box',[9]),
 ('51_13_19_57_10_0_box',[0]), # same 3-by-3 block for an extra idle crusher
 ('45_27_25_43_10_0_mix',[9,0]),
 ('50_17_20_53_10_0_special',[0,6])]
src={(1,y) for y in band_sources(6)}|{(x,1) for x in band_sources(0)}
for fname,extras in rows:
    data=json.loads((source/(fname+'.json')).read_text())
    a,b,w,h=data['rect']
    q,X,Y=tracks(a,b,w,h)
    occ=set()
    req=[]
    caps=[]
    types=Counter()
    for typ,x,y,dx,dy,axis in data['placements']:
        body=cells(x,y,dx,dy)
        assert min(x,y)>=1 and max(x+dx,y+dy)<=70
        assert not body&(occ|q|src)
        occ.update(body)
        types[typ]+=1
        if typ=='M':
            assert (dx,dy,axis) in [(k,k,t) for k in (3,5) for t in (0,1)]+[(4,6,0),(6,4,1)]
            req.extend(faces(x,y,dx,dy,axis))
        elif typ=='C':
            assert dx==dy==9 and axis in (0,1)
            for side in faces(x,y,dx,dy,axis):
                req.extend([[side[i]] for i in (1,4,7)])
        elif typ=='P':
            assert dx==dy==2 and x not in (1,68) and y not in (1,68)
            caps.append(pole_cap(x,y,q,a,b,w,h))
        else:
            assert typ in ('3','5') and dx==dy==int(typ)
    assert types['C']<=1 and len(caps)<=10
    assert types['3']<=sum(areas[i]==9 for i in extras)
    assert types['5']<=sum(areas[i]==25 for i in extras)
    assert all(any(1<=x<70 and 1<=y<70 and (x,y) not in occ|q for x,y in side) for side in req)
    loss=sum(23-c for c in caps)
    assert loss<=13
    x0=sum(n for p,n in X.items() if p not in occ)
    y0=sum(n for p,n in Y.items() if p not in occ)
    n=tuple(c+extras.count(i) for i,c in enumerate(counts))
    change=delta(n)
    ef=sum(areas[i] for i in extras)
    # K=h=sigma=0 are allowed by the scalar relaxation at P=10 and this mine pattern.
    budget=4558-4*w*h-160-change
    assert x0+y0<=budget
    print(fname,'增配编号',extras,'A',w*h,'Δ',change,'E',ef,'T+F',1390-w*h-40-ef,
          'X0,Y0',x0,y0,'预算',budget,'已放机/核/桩',types['M'],types['C'],types['P'],
          '各桩容量上界',caps,'总亏',loss)

