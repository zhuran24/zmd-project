"""逐规格展开每条额定带，逐条检查现行半速线路在块边的表达。"""
from collections import Counter
from 考题 import LOWER, QUEST, REVIEW, CAT, SPECS, read, save

SCHEMA=read(LOWER/'题目.schema.json')
PIN=SCHEMA['properties']['过界带']['items']


def can_write(item,q):
    return item in PIN['properties']['货']['enum'] and any(
        r['if']['properties']['货']['const']==item and q in r['then']['properties']['速']['enum']
        for r in PIN['allOf']
    )


def single(spec):
    p={'版本':1,'框':[19,20,20,20],'规格':{spec['编号']:1},'过界带':[]}
    for term,side,io in [('进货','左','进'),('出货','右','出')]:
        k=2
        for cargo,total,rates in spec[term]:
            assert sum(rates)==total
            for q in rates:
                assert can_write(cargo,q),(spec['编号'],cargo,q)
                p['过界带'].append({'格':k,'边':side,'向':io,'货':cargo,'速':q})
                k+=2
    return p


def prepare():
    jobs=[]
    trials=[]
    for j,(name,s) in enumerate(SPECS.items(),1):
        p=single(s)
        assert name in SCHEMA['properties']['规格']['propertyNames']['enum']
        tag=f'规格{j:02d}-{name}'
        save(QUEST/f'{tag}.json',p)
        jobs.append((tag,'格式','auto',4,17))
        trials.append({'编号':name,'题号':tag,'进货':s['进货'],'出货':s['出货'],'机型':s['机型']})
    half=[]
    for i,q,a,b in CAT['指定线路']:
        if q!=10:
            continue
        assert can_write(i,q)
        assert any(i==r[0] and q in r[2] for r in SPECS[b]['进货'])
        source = SPECS.get(a) or next(r for r in CAT['分流器'] if r['编号']==a)
        assert any(i==r[0] and q in r[2] for r in source['出货'])
        half.append({'货':i,'速':q,'从':a,'到':b,'可写进出':True})
    assert len(half)==7 and len(trials)==26 and sum(s['台数'] for s in SPECS.values())==219
    stock=Counter(s['配方'] for s in SPECS.values() if '半圈种植' in s['编号'])
    assert list(stock.values())==[1,1]
    for crop in stock:
        p=single(SPECS[crop+'半圈种植'])
        pin=p['过界带'].pop()
        p['过界带'].extend([{**pin,'速':10},{**pin,'格':8,'速':10}])
        tag=f'拓扑-{crop}半圈'
        save(QUEST/f'{tag}.json',p)
        jobs.extend((tag,'半圈','auto',7,seed) for seed in (18,19))
    save(REVIEW/'接口逐项.json',{'制造规格':trials,'低速中间带':half})
    return jobs
