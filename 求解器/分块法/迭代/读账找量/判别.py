import json
from collections import Counter
from pathlib import Path
from 读账 import ROOT, YES, NO, UNKNOWN, LOOSE_NO, read, write, relative_key

HOLD = {
    '丙扩域', '乙首试', '按内容复测/乙26x36', '甲松框外口间距',
    '按内容复测/甲4-20x19', '按内容复测/甲3-17x17', '第一批/甲4-23x24',
    '第一批/甲4-19x18', '统一复测/甲4-21x21', '甲16方快证闭环',
}

def rows():
    return [json.loads(l) for l in (ROOT/'旧合同.jsonl').open()]

def label(r):
    if r['free']==YES or r['final']==YES:
        return YES
    if r['free']==NO or (r['scope'] in LOOSE_NO and r['final']==NO):
        return NO
    return UNKNOWN

def metric(data, cond, label):
    c=Counter((label(r), bool(cond(r['features']))) for r in data)
    return [c[NO,True],c[NO,False],c[YES,True],c[YES,False],c[UNKNOWN,True],c[UNKNOWN,False]]

def candidates():
    return {
        '面积比': ('net_ratio', lambda f:f['net_ratio']),
        '每台过界': ('edge_per_unit', lambda f:f['ports']/f['n']),
        '每台强制借道': ('relay_min_per_unit', lambda f:f['relay_min']/f['n']),
        '每台内部可配': ('internal_possible_per_unit',lambda f:f['internal_possible']/f['n']),
        '最大边密度': ('maxdensity',lambda f:f['maxdensity']),
        '每台下界外余格': ('excess_per_unit', lambda f:f['excess']/f['n']),
        '每接口下界外余格': ('excess_per_port', lambda f:f['excess']/max(f['ports'],1)),
        '每机身下界外余格': ('excess_per_body',lambda f:f['excess']/f['body']),
        '长宽比': ('aspect',lambda f:f['aspect']),
        '短边': ('short',lambda f:f['short']),
    }

def main():
    data=[r for r in rows() if r['features']['n'] and r['scope']!='拼接']
    train=[r for r in data if r['batch'] not in HOLD]
    train_keys={relative_key(r['p']) for r in train}
    hold=[r for r in data if r['batch'] in HOLD]
    clean=[r for r in hold if relative_key(r['p']) not in train_keys]
    result = {'batch_hold':sorted(HOLD),'cohorts':{k:dict(Counter(label(r) for r in d)) for k,d in [('train',train),('hold',hold),('hold_novel',clean),('all',data)]},'scan':{}}
    for name, (_, fn) in candidates().items():
        vals=sorted({round(fn(r['features']),2) for r in train if label(r)!=UNKNOWN})
        result['scan'][name]={}
        for cap in (.05,.10):
            best=None
            for j in (1,-1):
                for v in vals:
                    cond=lambda f: j*fn(f)<j*v
                    train_m=metric(train,cond,label)
                    score=train_m[0],-train_m[2]
                    if train_m[2] <= cap * (train_m[2]+train_m[3]) and (best is None or score>best[0]):
                        best=(score,j,v,train_m)
            _,j,v,train_m=best
            cond=lambda f: j*fn(f)<j*v
            result['scan'][name][str(cap)]=[j,v,train_m,metric(hold,cond,label),metric(clean,cond,label),metric(data,cond,label)]
    hard1=lambda f:f['excess']<0
    hard2=lambda f:f['packing']>0
    result['hard']={k:[metric(d,c,label) for d in (train,hold,clean,data)] for k,c in [('H1',hard1),('H2',hard2),('任一', lambda f:hard1(f) or hard2(f))]}
    write(ROOT/'初筛.json',result)
    print(json.dumps(result,ensure_ascii=False,indent=None))

if __name__=='__main__':
    main()
