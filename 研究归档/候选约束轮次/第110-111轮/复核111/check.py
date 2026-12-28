"""Run with python3 -B check.py. Read only rules and archived JSON, verify exact static rates."""
from pathlib import Path
from collections import Counter, defaultdict
from fractions import Fraction as F
from math import ceil
import json, re

root = Path('/home/zhuran24/zmd-research-fresh')
data = root/'求解器/分块法/规格清单/对表/数据'
rules = (root/'《明日方舟：终末地》游戏规则.txt').read_text().split('\n配方\n')[1]
cap = {k: n for n, kinds in [(3,'粉碎机 精炼炉 配件机 塑形机 协议储存箱'),
                              (5,'种植机 采种机'),(6,'研磨机 封装机 灌装机')]
       for k in kinds.split()}
def parse(s):
    return {i:int(n) for n,i in (e.split() for e in s.split('＋'))}
recipes = []
for line in rules.splitlines():
    if '→' not in line: break
    kind, body = line.strip().split('：')
    for part in body.split('；'):
        ins, outs, ticks = re.fullmatch(r'(.+) → (.+)，(\d+) tick',part).groups()
        recipes.append((kind,parse(ins),parse(outs),int(ticks)))
assert len(recipes)==18
items=sorted(set().union(*(i.keys() | o.keys() for k,i,o,t in recipes)))
assert len(items)==19
target={'高容谷地电池':F(18,30),'精选荞愈胶囊':F(33,60)}
ores={'蓝铁矿','源矿'}
r=next(j for j,(k,i,o,t) in enumerate(recipes) if k=='精炼炉' and '蓝铁粉末' in i)
# Balance in a target cycle with no nonproduct deliveries. Free parameter = re-refining.
def solve(recycle):
    a=[[F(o.get(x,0)-i.get(x,0)) for k,i,o,t in recipes]+[F(target.get(x,0))]
        for x in items if x not in ores]
    a.append([F(int(j==r)) for j in range(18)]+[F(recycle)])
    for j in range(18):
        p=next(p for p in range(j,18) if a[p][j])
        a[j],a[p]=a[p],a[j]
        a[j]=[v/a[j][j] for v in a[j]]
        for h in range(18):
            if h!=j: a[h]=[v-a[h][j]*w for v,w in zip(a[h],a[j])]
    return [row[-1] for row in a]
rates=solve(0)
dr=[y-x for x,y in zip(rates,solve(1))]
assert all(v>=0 for v in dr) and dr[r]==1 and sum(dr)==2
loads=[x*t for x,(_,_,_,t) in zip(rates,recipes)]
counts=list(map(ceil,loads))
assert sum(counts)==219
print('配方  批/tick (r=0)  对r斜率  台数  空闲台当量')
for (k,i,o,t),x,d,n,l in zip(recipes,rates,dr,counts,loads):
    print(k,'+'.join(i),'→',*o,x,d,n,n-l)
fixed=sum(n for n,l in zip(counts,loads) if n==l)
print('整组满载',fixed,'可变组台数',sum(counts)-fixed,'空闲合计',sum(counts)-sum(loads))
# Flow per item. For each item take the maximum, never add its two endpoint counts.
flow=Counter()
sources=Counter()
sinks=Counter()
for (k,i,o,t),x,n in zip(recipes,rates,counts):
    for item,c in i.items():
        if item in ores: flow[item]+=c*x
        sinks[item]+=n
    for item,c in o.items():
        flow[item]+=c*x
        sources[item]+=n
lb={x:max(ceil(flow[x]),sources[x],sinks[x]) for x in items}
print('物品  流量  向上取整  制造来源数  制造去向数  带数下界')
for x in items: print(x,flow[x],ceil(flow[x]),sources[x],sinks[x],lb[x])
print('总流量',sum(flow.values()),'取整和',sum(map(ceil,flow.values())),'下界',sum(lb.values()))
assert sum(lb.values())==314 and sum(flow[x] for x in ores)==52

def read(name):
    return json.loads((data/name).read_text())
def verify(units,links):
    inc,out=defaultdict(Counter),defaultdict(Counter)
    ni,no=Counter(),Counter()
    by_item=Counter()
    for u,v,x,f in links:
        assert u in units and v in units and 0<f<=1
        inc[v][x]+=f
        out[u][x]+=f
        ni[v]+=1
        no[u]+=1
        by_item[x]+=1
    assigned=Counter()
    made=Counter()
    partial=defaultdict(list)
    for u,k in units.items():
        if k in ('仓库取货口','协议核心','协议储存箱'):
            assert ni[u]<=dict(仓库取货口=0,协议核心=14,协议储存箱=3)[k]
            assert no[u]==dict(仓库取货口=1,协议核心=6,协议储存箱=0)[k]
            assert set(out[u])<=ores and sum(out[u].values())==no[u] and set(inc[u])<=target.keys()
            continue
        assert max(ni[u],no[u])<=cap[k]
        j,=[j for j,(kind,i,o,t) in enumerate(recipes) if k==kind and set(i)==set(inc[u]) and set(o)==set(out[u])]
        _,i,o,t=recipes[j]
        f,={inc[u][x]/c for x,c in i.items()}|{out[u][x]/c for x,c in o.items()}
        assert 0<f*t<=1
        if f*t<1: partial[next(iter(o))].append(str(f*t))
        assigned[j]+=1
        made[j]+=f
    assert all(assigned[j]==counts[j] and made[j]==rates[j] for j in range(18))
    assert all(by_item[x]>=lb[x] for x in items)
    print('带数',len(links),'速率分布',dict(Counter(str(z[3]) for z in links)),
          '超出',dict(by_item-Counter(lb)),'未满载',dict(partial))
    return partial

for mode in ('储存箱','核心直入'):
    net=read(mode+'-去分流逻辑网.json')
    result=read(mode+'-去分流验收.json')
    rec=result['稳态逐带计数']
    assert net['rate_unit']==rec['速率单位']==20 and rec['首尾同态'] and result['通过']
    assert rec['整周期步数']==result['首测']['步数']==20*result['每tick步数']
    assert result['首测']['交付']==[12,11] and result['成品顺序']==list(target)
    assert Counter(map(tuple,net['links']))==Counter((u,v,x,f) for u,v,x,f,g,ok in rec['明细'] if ok and f==g)
    links=[(u,v,x,F(n,20)) for u,v,x,n in net['links']]
    assert len(links)==314==len(rec['明细'])
    print(mode,'验收逐带计数与接线一致')
    verify(net['units'],links)

# Static perturbation only. Replace a full and a half sand crusher by 2/3 and 5/6.
A,B='砂叶满载粉碎#1','砂叶半载粉碎#1'
P='砂叶整圈种植#2'
R='研致密源石#3'
remove=[(P,A,'砂叶',F(1)),(A,R,'砂叶粉末',F(1))]
add=[(P,A,'砂叶',F(2,3)),(P,B,'砂叶',F(1,3)),(B,R,'砂叶粉末',F(1))]
for l in remove: links.remove(l)
links.extend(add)
print('核心直入局部改线（仅静态，下列台名沿用原编号）', '删',remove,'加',add)
assert sorted(verify(net['units'],links)['砂叶粉末'])==['2/3','5/6'] and len(links)==315
