from collections import Counter
from 考题 import *

for name in ('电池','胶囊'):
    src=Source(name,read(REVIEW/f'{name}-原线图面.json')['摆件'])
    shapes=[u['矩形'] for u in src.rows if u['矩形'][2]*u['矩形'][3]>1]
    print('找',name,flush=True)
    possible = [(0,y,x2,y2) for x2 in range(5,49) for y in range(70) for y2 in range(y+4,min(y+28,71))]
    possible += [(x,70-h,x+w,70) for x in range(1,65) for w in range(4,min(23,71-x))
                 for h in range(4,27)]
    errors=Counter()
    hits=[]
    for x,y,u,v in sorted(possible,key=lambda r:(r[2]-r[0])*(r[3]-r[1])):
        if any(max(x,a)<min(u,a+w) and max(y,b)<min(v,b+h)
               and not (x<=a and y<=b and a+w<=u and b+h<=v) for a,b,w,h in shapes):
            continue
        try:
            p,d=src.design([x,y,u-x,v-y])
        except ValueError as e:
            errors[str(e)]+=1
            continue
        if p.get('墙口') and d['原机名到规格'] not in [j[1]['原机名到规格'] for j in hits]:
            hits.append((p,d))
            print('命中',p['框'],p['规格'],len(p['过界带']),len(p['墙口']),flush=True)
            if len(hits)==7:
                break
    print(errors.most_common(6),flush=True)
