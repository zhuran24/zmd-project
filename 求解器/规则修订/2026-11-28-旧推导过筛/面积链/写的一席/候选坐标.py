"""供合边.cpp使用。第一道筛各行列尽上限档待定的坐标。"""
import re
from pathlib import Path
for line in Path(__file__).with_name('边线输出.txt').read_text().splitlines():
    m=re.fullmatch(r'(\w+) (\d+) (\d+)x(\d+) P(\d+) J<=(\d+) budget (\d+) lb (\d+) pass (\d+)/(\d+)(.*)',line)
    name=m[1]
    area,w,h,p,j,budget,lb,passed,total=map(int,m.groups()[1:10])
    if not passed: continue
    if not ((name=='base' and area==1092 and p>10) or
            (name in ('shaper','box') and area==1085) or
            (name=='mix' and area==1078) or
            (name=='special' and (area==1062 or area==1060 and p>10))): continue
    pts=[tuple(map(int,pair.split(','))) for pair in m[11].split()]
    assert len(pts)==passed
    u,v={'base':(0,0),'shaper':(1,0),'box':(1,0),'mix':(2,0),'special':(1,1)}[name]
    for a,b in pts:
        print(name,a,b,w,h,p,j,u,v,budget)
