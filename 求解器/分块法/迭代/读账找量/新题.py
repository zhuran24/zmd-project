import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import cycle
import random
import subprocess
from 读账 import ROOT, REPO, SIZES, SIDES, GROUPS, SPECS, loads, features, relative_key, read, write
from 判别 import rows

STEEL=list(GROUPS['炼钢'])
PLANT=list(GROUPS['砂叶'])
SOLVER=REPO/'求解器/分块法/精确块/求解'
RUN=ROOT/'新合同'

def ports(specs, rng, cls, regime):
    ins,outs=Counter(),Counter()
    for name,n in specs.items():
        for t in loads(SPECS[name]['进货']): ins[t]+=n
        for t in loads(SPECS[name]['出货']): outs[t]+=n
    internal=ins & outs
    need,give=ins-outs,outs-ins
    if regime not in ('整组','净口'):
        for t,n in internal.items():
            k=rng.randint(0,n)
            need[t]+=k
            give[t]+=k
    if cls=='带路过':
        bypass=[('源矿',20),('荞花种子',20),('蓝铁矿',20)]
        for t in rng.sample(bypass, k=rng.randint(1,3)):
            n=rng.randint(1,3)
            need[t]+=n
            give[t]+=n
    return list(need.elements()),list(give.elements())

def assign(ins,outs,w,h,rng,style):
    capacity=dict(zip(SIDES,(w,h,w,h)))
    rot=rng.randrange(4)
    sd=SIDES[rot:]+SIDES[:rot]
    items=[(d,t) for d,tt in [('进',ins),('出',outs)] for t in tt]
    rng.shuffle(items)
    ps=[]
    for d,(k,v) in items:
        preferred={'对边':sd[:1] if d=='进' else sd[2:3],
                   '相邻':sd[:1] if d=='进' else sd[1:2],
                   '同边':sd[:1], '散开':sd}[style]
        avail=[s for s in preferred if capacity[s]] or [s for s in sd if capacity[s]]
        if not avail:
            return None
        s=rng.choice(avail)
        capacity[s]-=1
        ps.append(dict(边=s,向=d,货=k,速=v))
    return sorted(ps,key=lambda r:(r['边'],r['向'],r['货'],r['速']))

def generate():
    all_rows=rows()
    old={relative_key(r['p']) for r in all_rows}
    rng=random.Random(764321)
    pool=defaultdict(list)
    classes=['纯炼钢','纯植物','混合','带路过']
    styles=['相邻','对边','同边','散开']
    for cls in classes:
        for i in range(3600):
            if i<240 and cls in ('纯炼钢','纯植物','混合'):
                if cls=='纯炼钢':
                    s=GROUPS['炼钢'].copy()
                elif cls=='纯植物':
                    s=GROUPS[rng.choice(['砂叶','荞花'])].copy()
                    if i<35: s.update(s.copy())
                else:
                    s=GROUPS['炼钢']+GROUPS['砂叶']
                    if i>=20:
                        s=Counter(rng.choices(STEEL+PLANT,k=3))
                        s.update([rng.choice(STEEL),rng.choice(PLANT)])
                regime='整组'
            else:
                n=rng.choices([1,2,3,4,5,6],weights=[1,4,5,4,3,2])[0]
                if cls=='混合':
                    n=max(2,n)
                    names=[rng.choice(STEEL),rng.choice(PLANT)]+rng.choices(STEEL+PLANT,k=n-2)
                else:
                    species=PLANT+[k.replace('砂叶','荞花') for k in PLANT]
                    names=rng.choices({'纯炼钢':STEEL,'纯植物':species,'带路过':STEEL+species}[cls],k=n)
                s=Counter(names)
                regime=rng.choice(['净口','拆线','拆线'])
            ins,outs=ports(s,rng,cls,regime)
            a=sum(n*SIZES[SPECS[k]['机型']][0]*SIZES[SPECS[k]['机型']][1] for k,n in s.items())
            tgt=rng.uniform(1.00,1.90)
            w=rng.randint(3, max(5,round((tgt*a)**.5)+3))
            h=max(3,round(tgt*a/w))
            if rng.random()<.5: w,h=h,w
            style=rng.choice(styles)
            ps=assign(ins,outs,w,h,rng,style)
            if ps is None: continue
            p=dict(版本=1,框=[(70-w)//2,(70-h)//2,w,h],规格=dict(s),过界带=ps)
            key=relative_key(p)
            if key in old: continue
            old.add(key)
            f=features(p)
            pool[cls].append(dict(p=p,features=f,cls=cls,style=style))
    chosen=[]
    for cls in classes:
        data=pool[cls]
        tests=[
            ('H1-内',9,lambda f:-3<=f['excess']<0, lambda f:abs(f['excess']+1)),
            ('H1-外',9,lambda f:0<=f['excess']<=3 and f['packing']==0,lambda f:f['excess']),
            ('H2-内',9,lambda f:0<f['packing']<=3 and f['excess']>=0,lambda f:f['packing']),
            ('H2-外',7,lambda f:f['packing']==0 and 0<=f['net_ratio']-1<=.4,lambda f:0),
            ('E1-内',7,lambda f:.28<=f['excess']/f['body']<.4,lambda f:abs(f['excess']/f['body']-.4)),
            ('E1-外',7,lambda f:.4<=f['excess']/f['body']<=.52,lambda f:abs(f['excess']/f['body']-.4)),
            ('E2-内',7,lambda f:1.49<=f['net_ratio']<1.6,lambda f:abs(f['net_ratio']-1.6)),
            ('E2-外',7,lambda f:1.60<=f['net_ratio']<=1.71,lambda f:abs(f['net_ratio']-1.6)),
        ]
        taken=set()
        composition=Counter()
        for bucket, num, allow, dist in tests:
            for idx in range(num):
                style=styles[idx%4]
                ok=[(i,r) for i,r in enumerate(data) if i not in taken and allow(r['features'])]
                if not ok: raise ValueError((cls,bucket,idx))
                def score(pair):
                    _,r=pair
                    f=r['features']
                    key=tuple(sorted(r['p']['规格'].items()))
                    target=1+idx%5
                    return composition[key]*.22+abs(f['n']-target)*.13+dist(f)*.3+(r['style']!=style)*.65
                i,row=min(ok,key=score)
                taken.add(i)
                composition[tuple(sorted(row['p']['规格'].items()))]+=1
                chosen.append(dict(row,stratum=bucket))
    rng.shuffle(chosen)
    for i,row in enumerate(chosen,1):
        row['id']=f'{i:03d}'
        d=RUN/row['id']
        d.mkdir(parents=True,exist_ok=True)
        path=d/'problem.json'
        if path.exists():
            assert read(path)==row['p'], path
        else:
            write(path,row['p'])
    write(ROOT/'新题清单.json',chosen)
    print(len(chosen),Counter((r['cls'],r['stratum']) for r in chosen),flush=True)

def solve(seconds, jobs, retry=False):
    cases=read(ROOT/'新题清单.json')
    def job(r):
        d=RUN/r['id']
        if retry:
            prev=d/'exact.json'
            if not prev.exists() or read(prev)['状态']!='超时': return
            if any(read(f)['状态']!='超时' for f in d.glob('加时*/exact.json')): return
            d=d/f'加时{seconds:g}'
            d.mkdir(exist_ok=True)
        if (d/'exact.json').exists(): return
        with (d/'exact.log').open('w') as log:
            s=subprocess.run(['timeout','--kill-after=3',str(seconds+35),SOLVER,RUN/r['id']/'problem.json',d,'--direct',
                '--seconds',str(seconds),'--workers','1'],stdout=log,stderr=subprocess.STDOUT)
        state=read(d/'exact.json')['状态'] if s.returncode==0 else f'错误{s.returncode}'
        print(r['id'],r['cls'],r['stratum'],state,flush=True)
    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(job,cases))

if __name__=='__main__':
    a=argparse.ArgumentParser()
    a.add_argument('--generate',action='store_true')
    a.add_argument('--seconds',type=float,default=5)
    a.add_argument('--jobs',type=int,default=2,choices=(1,2))
    a.add_argument('--retry',action='store_true')
    p=a.parse_args()
    if p.generate: generate()
    solve(p.seconds,p.jobs,p.retry)
