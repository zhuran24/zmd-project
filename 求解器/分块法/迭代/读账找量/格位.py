from collections import Counter, defaultdict, deque
from statistics import mean, median
from math import comb
import sys
from 读账 import ROOT, REPO, BATCH, SIDES, YES, NO, UNKNOWN, edge, rect_cells, tag, read, write, relative_key
from common import cells
from 判别 import rows, HOLD

sys.path.append(str(REPO/'求解器/分块法/迭代'))
from transport import lower_bound

def key(r):
    return (r['边'],r['向'],*tag(r))

def fixed_slots(p):
    keyed=defaultdict(list)
    for r in p['过界带']:
        keyed[key(r)].append(r['格'])
    return {k:sorted(s) for k,s in keyed.items()}

def loc(p,subset=None):
    slots=defaultdict(list)
    w,h=p['框'][2:]
    lengths=dict(zip(SIDES,(w,h,w,h)))
    for r in (p['过界带'] if subset is None else subset):
        s=r['边']
        slots[s].append(r['格'])
    m=sum(map(len,slots.values()))
    adjacent=possible=corner=0
    spans=[]
    all_cells=Counter()
    max_run=0
    for s,vs in slots.items():
        t=sorted(vs)
        gaps=[b-a for a,b in zip(t,t[1:])]
        adjacent+=gaps.count(1)
        possible+=len(gaps)
        corner+=sum(i in (0,lengths[s]-1) for i in t)
        if gaps:
            spans.append((t[-1]-t[0]+1)/lengths[s])
        run=1
        max_run=max(max_run,run)
        for g in gaps:
            run=1 if g!=1 else run+1
            max_run=max(max_run,run)
        all_cells.update(edge(p['框'],s,i) for i in t)
    return dict(pins=m, adjacency=adjacent/max(1,possible), corner=corner/max(1,m), 
                span=mean(spans) if spans else 0, max_run=max_run, shared=sum(a>1 for a in all_cells.values()))

def manhattan(a,b):
    return sum(abs(x-y) for x,y in zip(a,b))

def direct_line_crosses(a,b, blocked):
    # Every shortest Manhattan path meets an obstacle if monotone reachability fails.
    if a in blocked or b in blocked:
        return True
    dx=1 if b[0]>=a[0] else -1
    dy=1 if b[1]>=a[1] else -1
    reached={a}
    for x in range(a[0],b[0]+dx,dx):
        for y in range(a[1],b[1]+dy,dy):
            c=x,y
            if c not in blocked and ((x-dx,y) in reached or (x,y-dy) in reached):
                reached.add(c)
    return b not in reached

def open_path(a,b,inside,blocked):
    if a in blocked or b in blocked:
        return False
    q=deque([a])
    seen={a}
    while q:
        c=q.popleft()
        if c==b:
            return True
        x,y=c
        for d in ((x-1,y),(x+1,y),(x,y-1),(x,y+1)):
            if d in inside and d not in seen and d not in blocked:
                seen.add(d)
                q.append(d)
    return False

def evidence(r):
    d=BATCH/r['batch']
    f=r['free_file']
    if not f:
        f=read(d/'缓存'/r['free_hash']/'结论.json')['文件']
    free_dir=d/f
    exact=read(free_dir/'exact.json')
    path=free_dir/'candidate.json'
    if not path.exists():
        path=free_dir.parent/'candidate.json'
    candidate=read(path)
    return exact,candidate

def witness_compare(r):
    p=r['p']
    original=fixed_slots(p)
    exact,candidate=evidence(r)
    props=defaultdict(list)
    for row in exact['实际格位']:
        props[key(row)].append(row)
    mapping={}
    shift=[]
    for k,rr in props.items():
        for new,old in zip(original[k],sorted(rr,key=lambda s:s['格']),strict=True):
            mapping[old['线']]=edge(p['框'],k[0],new)
            shift.append(abs(new-old['格']))
    bs=candidate['bodies']
    machine_cells={c for b in bs if 'spec' in b for c in cells(b)}
    cells_all={c for b in bs if not b.get('virtual') and b['kind']!='核口' for c in cells(b)}
    inside=rect_cells(p['框'])
    diffs=[]; detour=[]; no_route=[]; length=[]
    nrelay=0
    for i,j,_,_,path in candidate['nets']:
        ids=[k for k in [i,j] if 'pin' in bs[k]]
        if len(ids)==2:
            nrelay+=1
            continue
        if len(ids)!=1: continue
        k=ids[0]
        b=bs[j if k==i else i]
        if 'spec' not in b: continue
        line=path if k==i else path[::-1]
        pin, old, mouth=bs[k]['pin'],tuple(line[1]),tuple(line[-1])
        new=mapping[pin]
        diffs.append(manhattan(new,mouth)-manhattan(old,mouth))
        length.append(manhattan(old,mouth))
        # Hold the witnessed machine orientation and exact mouth. A direct exit
        # on the machine face works if left at its original position.
        if new==mouth and old==mouth:
            detour.append(False)
            no_route.append(False)
        elif new in cells_all or (len(line)==2):
            detour.append(True)
            no_route.append(True)
        else:
            attachment=tuple(line[-2])
            detour.append(direct_line_crosses(new,attachment,cells_all))
            no_route.append(not open_path(new,attachment,inside,cells_all))
    return dict(shift=mean(shift) if shift else 0, exact_slots=not any(shift),
                blocked_machine=sum(c in machine_cells for c in mapping.values()), 
                mouth_count=len(diffs), relay=nrelay, dist_delta=sum(diffs), witness_distance=sum(length), 
                detour=sum(detour), no_route=sum(no_route))

def summarize(rs):
    out=dict(count=len(rs))
    for col in ['pins','adjacency','corner','span','max_run','shared','fixed_floor_delta','fixed_floor_remain','shift','blocked_machine','dist_delta','witness_distance','detour','no_route','relay','ratio']:
        vals=[r[col] for r in rs]
        out[col]=[round(mean(vals),4),round(median(vals),4)] if vals else None
    denom=sum(r['mouth_count'] for r in rs)
    out['per_mouth']={col:[sum(r[col] for r in rs),denom] for col in ('witness_distance','dist_delta','detour','no_route')}
    return out

def main():
    data=[]
    conflict=[]
    for r in rows():
        if r['free']!=YES: continue
        p=r['p']
        assert all('格' in pin for pin in p['过界带'])
        fixed=lower_bound(p)
        loose=lower_bound(p,free=True)
        r2={k:r[k] for k in ['batch','node','parent','round','seq','final','scope','file','free_file','free_hash']}
        r2.update(key=relative_key(p),n=r['features']['n'],ratio=r['features']['ratio'] or 0,
                  fixed_floor_delta=fixed['运输格下界']-loose['运输格下界'],
                  fixed_floor_remain=fixed['可用格上界']-fixed['运输格下界'])
        r2.update(loc(p),**witness_compare(r))
        data.append(r2)
        if r['scope']=='部分格' and r['final']==NO:
            f=BATCH/r['batch']/r['file']/'冲突格.json'
            core=read(f)['过界带']
            subset=[i for i in core if '格' in i]
            c=loc(p,subset)
            # Exact hypergeometric baseline: uniformly sample same number of original pins.
            n=r2['pins']
            k=c['pins']
            rr=dict(r2, core_pin=c['pins'],core_corner=c['corner'], core_adj=c['adjacency'],core_shared=c['shared'])
            # Expected counts of adjacent same-side pairs among sampled pins.
            byside=defaultdict(list)
            for i in p['过界带']: byside[i['边']].append(i['格'])
            adjacent=lambda rows: sum(b-a==1 for vs in rows.values() for a,b in zip(sorted(vs),sorted(vs)[1:]))
            sc=defaultdict(list)
            for i in subset: sc[i['边']].append(i['格'])
            rr['core_adj_pairs']=adjacent(sc)
            rr['null_adj_pairs']=adjacent(byside)*((k*(k-1))/(n*(n-1)) if n>1 else 0)
            conflict.append(rr)
    groups={}
    for subset,rs in [('all',data),('hold',[r for r in data if r['batch'] in HOLD]),('with_machine',[r for r in data if r['n']]),('machine_hold',[r for r in data if r['n'] and r['batch'] in HOLD]),('zero',[r for r in data if not r['n']])]:
        groups[subset]={k:summarize([r for r in rs if r['final']==k]) for k in (YES,NO,UNKNOWN)}
    by_key=defaultdict(list)
    for r in data:
        by_key[r['key']].append(r)
    pairs=[[r for r in v if r['final']==k] for v in by_key.values() if {YES,NO}<={r['final'] for r in v} for k in (YES,NO)]
    groups['paired_keys']=len(pairs)//2
    col=['adjacency','corner','fixed_floor_delta','shift','dist_delta','blocked_machine']
    groups['paired_mean_difference_fail_minus_pass']={k:mean(mean(x[k] for x in no)-mean(x[k] for x in yes) for yes,no in zip(pairs[::2],pairs[1::2])) if pairs else None for k in col}
    groups['conflict']={}
    for subset,rs in [('all',conflict),('machine',[r for r in conflict if r['n']])]:
        groups['conflict'][subset]=dict(n=len(rs),core_pins=[sum(r['core_pin'] for r in rs),sum(r['pins'] for r in rs)],
            core_counts=sorted(Counter(r['core_pin'] for r in rs).items()),
            corners=[round(sum(r['core_corner']*r['core_pin'] for r in rs),4),round(sum(r['corner']*r['core_pin'] for r in rs),4)],
            side_adjacent_pairs=[sum(r['core_adj_pairs'] for r in rs),round(sum(r['null_adj_pairs'] for r in rs),4)])
    write(ROOT/'格位汇总.json',groups)
    write(ROOT/'格位逐题.json',data)
    write(ROOT/'冲突格逐题.json',conflict)

if __name__=='__main__':
    main()
