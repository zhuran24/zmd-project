from collections import Counter, defaultdict
from statistics import median
from bisect import bisect_right
from 读账 import ROOT, YES, NO, UNKNOWN, features, read, write, relative_key
from 判别 import HOLD, metric, label, rows

RULES={
    'H1':lambda f:f['excess']<0,
    'H2':lambda f:f['packing']>0,
    'H1或H2':lambda f:f['excess']<0 or f['packing']>0,
    'E1':lambda f:5*f['excess']<2*f['body'],
    'E2':lambda f:5*(f['w']*f['h']-f['fixed'])<8*f['body'],
}

def fresh(dirname,manifest):
    rr=[]
    for r in read(ROOT/manifest):
        folder=ROOT/dirname/r['id']
        retries=sorted(folder.glob('加时*/exact.json'),key=lambda f:float(f.parent.name[2:]),reverse=True)
        choices=[folder/'补验'/'exact.json',*retries,folder/'exact.json']
        f=next((f for f in choices if f.exists()),None)
        ex=read(f) if f else {}
        state=ex.get('状态',UNKNOWN)
        if state in {YES,NO}:
            assert ex['CP'] in {'OPTIMAL','FEASIBLE'} if state==YES else ex['CP']=='INFEASIBLE'
            if state==YES:
                assert ex['静态检查']['通过'] and ex['静态检查']['模拟步数']==0
        rr.append(dict(r,features=features(r['p']),answer=state if state in (YES,NO) else UNKNOWN,
                       raw_answer=state,evidence=str(f.relative_to(ROOT)) if f else None))
    return rr

def bins(r):
    return bisect_right([1.5,1.8,2.3,3],r['features']['ratio'])

def phase_groups(rows):
    d=defaultdict(list)
    for r in rows:
        d[r['features']['group']].append(r)
    return d

def main():
    old=[r for r in rows() if r['features']['n'] and r['scope']!='拼接']
    train_keys={relative_key(r['p']) for r in old if r['batch'] not in HOLD}
    by_age={
        '全旧叶':old,
        '仅有精确调用':[r for r in old if r['free']!='—'],
        '拟合':[r for r in old if r['batch'] not in HOLD],
        '整批留出':[r for r in old if r['batch'] in HOLD],
        '整批留出且训练未见':[r for r in old if r['batch'] in HOLD and relative_key(r['p']) not in train_keys],
    }
    fresh234=fresh('新合同','新题清单.json')
    controls=fresh('整组复测','整组复测清单.json')
    assert len({relative_key(r['p']) for r in fresh234})==len(fresh234)
    known={relative_key(r['p']) for r in rows()}
    assert not any(relative_key(r['p']) in known for r in fresh234)
    assert all(all('格' not in x for x in r['p']['过界带']) for r in fresh234)
    empirical={}
    for name,cond in RULES.items():
        empirical[name]={k:metric(v,cond,label) for k,v in by_age.items()}
        empirical[name]['新全部']=metric(fresh234,cond,lambda r:r['answer'])
        for cls in sorted({r['cls'] for r in fresh234}):
            empirical[name][cls]=metric([r for r in fresh234 if r['cls']==cls],cond,lambda r:r['answer'])
        empirical[name]['新整组对照']=metric(controls,cond,lambda r:r['answer'])
        empirical[name]['新贴边层']=metric([r for r in fresh234 if r['stratum'].startswith(name+'-')],cond,lambda r:r['answer'])
    contrast = defaultdict(Counter)
    for r in old:
        if r['final'] not in (YES,NO): continue
        f=r['features']
        contrast['旧约面积'][bins(r),r['final']]+=1
        contrast['旧约每台口数'][bisect_right([1.25,2,3],f['ports']/f['n']),r['final']]+=1
        if f['ports']/f['n']<=1 and f['ratio']>=2.3:
            contrast['旧约交叉']['每台≤1且面积≥2.3',r['final']]+=1
        if f['ports']/f['n']>=3 and f['ratio']<2.3:
            contrast['旧约交叉']['每台≥3且面积<2.3',r['final']]+=1
    grp=phase_groups(old)
    grouped={}
    for group,rr in grp.items():
        grouped[group]={'n':len(rr),'unique':len({relative_key(r['p']) for r in rr}),
                        'by_area':[[i,*(sum(bins(r)==i and label(r)==v for r in rr) for v in (YES,NO,UNKNOWN)),
                                         *(sum(bins(r)==i and r['final']==v for r in rr) for v in (YES,NO,UNKNOWN))]
                                    for i in range(5)],
                        'cases':[{k:r[k] for k in ('batch','node','parent','round','seq','p','free','final','scope','free_file','file')} for r in rr] if group!='拆散' else None}
    props=[]
    for r in fresh234:
        if r['answer']==YES and any(RULES[k](r['features']) for k in ('E1','E2')):
            props.append({k:r[k] for k in ('id','p','cls','features','stratum','evidence')})
    for phase in (YES,NO,UNKNOWN):
        rs=[r for r in old if label(r)==phase]
        for nm,fn in [('面积比',lambda f:f['net_ratio']),('短边',lambda f:f['short']),('长宽比',lambda f:f['aspect']),
                      ('最大边密度',lambda f:f['maxdensity']),('每台口数',lambda f:f['ports']/f['n']),
                      ('每台强制借道',lambda f:f['relay_min']/f['n']),('每台内部可配',lambda f:f['internal_possible']/f['n']),
                      ('每机身下界外余格',lambda f:f['excess']/f['body'])]:
            contrast['定边指标中位'][nm,phase]=median(fn(r['features']) for r in rs)
    slot=read(ROOT/'格位逐题.json')
    s=Counter()
    for r in slot:
        if r['final'] not in (YES,NO) or not r['n']: continue
        upper=5 if r['ratio']>=5 else bisect_right([2,3,4],r['ratio'])
        s[upper,r['final']]+=1
    ret={'rules':empirical,'historical_groups':grouped,'new_groups':[[k,dict(Counter(r['answer'] for r in v))] for k,v in phase_groups(fresh234).items()],
         'new_strata':[[*k,v] for k,v in sorted(Counter((r['cls'],r['stratum'],r['answer']) for r in fresh234).items())],
         'controls':controls,'counterexamples':props,'historical_bins':{k:[[x,y,v] for (x,y),v in sorted(c.items())] for k,c in contrast.items()}}
    write(ROOT/'统计结果.json',ret)
    for filename, results in (
        ('新题结论.json', fresh234),
        ('整组复测结论.json', controls),
    ):
        write(ROOT/filename, [
            {key:r[key] for key in ('id','answer','raw_answer','evidence')}
            for r in results
        ])

if __name__=='__main__':
    main()
