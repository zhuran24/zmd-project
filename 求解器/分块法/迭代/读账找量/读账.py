import json
import os
import sys
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import product
from math import ceil
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
RUNS = Path.home() / 'zmd-work/runs'
ROOT = Path(os.environ.get('READ_RUN', RUNS / '分块迭代-读账找量')).expanduser().resolve()
BATCH = Path(os.environ.get('SPLIT_BATCH', RUNS / '分块迭代/跨面修订/批次')).expanduser().resolve()
if ROOT.is_relative_to(REPO):
    raise ValueError('运行目录必须在仓库外')
sys.path.insert(0, str(REPO / '求解器/分块法/精确块'))
from config import problem_cases
from common import SPECS, SIZES, SIDES, edge, rect_cells, demand_rows
from model import roles, loads
from problem import geometry

YES, NO, UNKNOWN = '摆出', '证无解', '没结论'
LOOSE_NO = {'定边', '三机身八边计数'}
SHAPES = ((3, 3), (5, 5), (6, 4))
STEEL = Counter({'炼蓝铁块': 2, '碎蓝铁块': 2, '研致密蓝铁': 1, '炼钢块': 1})
PLANT = Counter({'砂叶满载采种': 1, '砂叶整圈种植': 2, '砂叶满载粉碎': 1})
GROUPS = {'炼钢': STEEL, '砂叶': PLANT, '荞花': Counter({k.replace('砂叶','荞花'): n for k,n in PLANT.items()})}
assert all(set(c) <= SPECS.keys() for c in GROUPS.values())

def read(path):
    return json.loads(path.read_text())

def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')

def tag(r):
    return r['货'], r['速']

def group_kind(p, ins, outs, bi, bo):
    c = Counter({k:n for k,n in p['规格'].items() if n})
    result = []
    for name, recipe in GROUPS.items():
        n = min(c[k] // v for k,v in recipe.items())
        if n:
            c.subtract({k:n*v for k,v in recipe.items()})
            result.append((name,n))
    if +c or not result:
        return '拆散'
    name='+'.join(f'{k}{n}' for k,n in result)
    sources=Counter()
    sinks=Counter()
    for r in p.get('墙口',[]) + p.get('核心',{}).get('出矿',[]):
        sources[r['矿'],20] += r['数']
    for r in p.get('成品箱',[]) + [p.get('核心',{})]:
        sinks.update(demand_rows(r.get('收货',[])))
    if bi+sources != ins-outs or bo+sinks != outs-ins:
        return '整机数但有非净过界'
    return name + ('（含固定货端）' if sources or sinks else '')

@lru_cache(None)
def pack(w,h,n3,n5,n64,poles,boxes):
    n3 += boxes
    worst = (0, 1, 1)
    for q,r in product(range(1,7), repeat=2):
        cap = (w//q)*(h//r)
        req = n3*(3//q)*(3//r)+n5*(5//q)*(5//r)
        req += n64*min((6//q)*(4//r),(4//q)*(6//r))
        req += poles*(2//q)*(2//r)
        if req-cap > worst[0]:
            worst = (req-cap,q,r)
    return worst

def features(p):
    x,y,w,h = p['框']
    c = Counter({k:n for k,n in p['规格'].items() if n})
    n = sum(c.values())
    shape = Counter()
    for k,num in c.items():
        shape[SIZES[SPECS[k]['机型']]] += num
    body = sum(a*b*v for (a,b),v in shape.items())
    boxes = len(p.get('成品箱',[]))
    fixed_cells = set().union(*(rect_cells(rect) for _,rect in geometry(p)))
    fixed = len(fixed_cells) + 9*boxes
    remain = w*h-body-fixed
    inp,out = Counter(),Counter()
    io = {'进':Counter(),'出':Counter()}
    for row in p['过界带']:
        io[row['向']][tag(row)] += 1
    bi,bo = io['进'],io['出']
    for name,num,i,o,fields in roles(p):
        if 'spec' in fields:
            for t in i: inp[t] += num
            for t in o: out[t] += num
    supply = out.copy()
    demand = inp.copy()
    for r in p.get('墙口',[]) + p.get('核心',{}).get('出矿',[]):
        supply[r['矿'],20] += r['数']
    for r in p.get('成品箱',[]) + [p.get('核心',{})]:
        demand.update(demand_rows(r.get('收货',[])))
    assert supply+bi == demand+bo
    internal_possible = sum((inp & out).values())
    machine_in = [sum((bi - ((demand-inp)+bo)).values()),sum((bi & inp).values())]
    machine_out = [sum((bo - ((supply-out)+bi)).values()),sum((bo & out).values())]
    relay_min = sum((bi-demand).values())
    relay_max = sum((bi & bo).values())
    internal_min = sum((demand-bi).values())
    side = Counter((r['边'],r['向'],*tag(r)) for r in p['过界带'])
    sides = Counter(r['边'] for r in p['过界带'])
    lengths = dict(zip(SIDES,(w,h,w,h)))
    overlap = 0
    if w>=2 and h>=2:
        for sa,sb in zip(SIDES, SIDES[1:]+SIDES[:1]):
            if any(side[sa,'进',*t] and side[sb,'出',*t] or
                   side[sb,'进',*t] and side[sa,'出',*t] for t in bi.keys() & bo.keys()):
                overlap += 1
    else:
        overlap = min(sum(bi.values()),sum(bo.values()))
    mandatory_out = sum((bo-out).values())
    inlet = sum(bi.values())
    boundary_min = inlet + max(0,mandatory_out-overlap)
    hard_area = 4*bool(n or boxes)+boundary_min+(internal_min+1)//2
    excess = remain-hard_area
    packing,q,r = pack(w,h,*(shape[s] for s in SHAPES),int(bool(n or boxes)),boxes)
    length = sum(sides.values())
    return dict(n=n, w=w,h=h,body=body,fixed=fixed, remain=remain,
        ratio=w*h/body if body else None, net_ratio=(w*h-fixed)/body if body else None,
        short=min(w,h), aspect=max(w,h)/min(w,h),
        shapes=[shape[s] for s in SHAPES], in_ports=sum(inp.values()), out_ports=sum(out.values()),
        internal_possible=internal_possible, internal_min=internal_min,
        relay_min=relay_min, relay_max=relay_max,
        own_ports_min=length-2*relay_max, own_ports_max=length-2*relay_min,
        machine_boundary_in_range=machine_in, machine_boundary_out_range=machine_out,
        ports=length, inlet=inlet, outlet=sum(bo.values()), mandatory_out=mandatory_out, overlap_upper=overlap,
        side=dict(sides), side_counts=[[s,d,k,v,num] for (s,d,k,v),num in sorted(side.items())],
        density={s:sides[s]/lengths[s] for s in SIDES}, maxdensity=max(sides[s]/lengths[s] for s in SIDES),
        excess=excess, floor=hard_area, packing=packing, packing_qr=[q,r],
        group=group_kind(p,inp,out,bi,bo))

def relative_key(p):
    x,y,w,h = p['框']
    extras = {k:p[k] for k in ('墙口','核心','空地','成品箱') if k in p}
    if '核心' in extras:
        core = extras['核心']
        a,b = core['位置']
        extras['核心'] = dict(core,位置=[a-x,b-y])
    if '空地' in extras:
        a,b = extras['空地']
        extras['空地'] = [a-x,b-y]
    return json.dumps([[w,h], p['规格'], sorted((r['边'],r['向'],*tag(r)) for r in p['过界带']),extras],sort_keys=True,ensure_ascii=False)

def logs():
    rows=[]
    stat = defaultdict(Counter)
    cross=Counter()
    declines=Counter()
    seen=Counter()
    batch_paths=sorted(BATCH.rglob('逐轮明细.jsonl'))
    for f in batch_paths:
        batch=str(f.parent.relative_to(BATCH))
        events=defaultdict(dict)
        final={}
        for line in (f.parent/'逐轮.jsonl').open():
            e=json.loads(line)
            if e.get('事件')=='精确块':
                stat['calls'][e['阶段'],e['状态'],bool(e.get('缓存'))] += 1
                assert e['阶段'] not in events[e['节点']]
                events[e['节点']][e['阶段']]=e
            elif e.get('事件')=='子块结果':
                final[e['子节点']]=e
        for line in f.open():
            r=json.loads(line)
            stat['rounds'][r['层']==0] += 1
            for reply in r['回话']:
                stat['replies'][reply['范围'],reply['命中已出整张提案']>1] += 1
            for out in r['结果']:
                p=r['子题'][out['序']]
                node=out['子节点']
                phase=events.get(node,{})
                n=sum(p['规格'].values())
                free=phase.get('放格',{}).get('状态','—')
                fixed=phase.get('定格',{}).get('状态','—')
                end,scope=out['状态'],out['范围']
                stat['returns'][end,scope,bool(n)] += 1
                if phase:
                    assert final[node]['状态']==end
                    seen[batch,node]+=1
                    cross[bool(n),free,fixed,end,scope]+=1
                if (phase or end in (YES,NO)) and scope!='递归':
                    try:
                        ft=features(p)
                    except ValueError:
                        assert end not in (YES,NO)
                        declines[batch]+=1
                        continue
                    rows.append(dict(batch=batch,node=node,parent=r['节点'],round=r['轮'],seq=out['序'],
                        p=p,final=end,scope=scope,free=free,fixed=fixed,file=out.get('文件'),
                        free_file=phase.get('放格',{}).get('文件'), free_hash=phase.get('放格',{}).get('题号'),features=ft))
        for node in events:
            assert seen[batch,node]==1, (batch,node,seen[batch,node])
    summary={k:[[str(t),v] for t,v in sorted(c.items(),key=lambda x:str(x[0]))] for k,c in stat.items()}
    summary['phases']=[[*k,v] for k,v in sorted(cross.items())]
    summary['batches']=len(batch_paths)
    summary['invalid']=dict(declines)
    write(ROOT/'重数.json',summary)
    with (ROOT/'旧合同.jsonl').open('w') as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False)+'\n')
    return rows

if __name__=='__main__':
    ROOT.mkdir(parents=True, exist_ok=True)
    logs()
