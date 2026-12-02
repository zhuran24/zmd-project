"""读交付 JSON，经正式零步组装后独立复核口位、线路和设施。"""
from collections import Counter, defaultdict, deque
from pathlib import Path
import re
import sys
from 考题 import (ROOT, RESULT, REVIEW, SPECS, question_path, VECTORS, TRANSPORT, boundary, cells, formal,
                  neighbor, power_covers, read, save)

KINDS = {r['机型'] for r in SPECS.values()}


def check(ok, msg):
    if not ok:
        raise ValueError(str(msg))


def group(rows):
    return Counter({(i,q):n for (i,q),n in Counter(
        (r['货'],r['速']) for r in rows for _ in range(r['数'])).items()})


def verify(p, witness, allow_move, tag):
    doc = witness['施工清单']
    extra = witness['静态检查']['临时施工']
    dest = REVIEW/f'{tag}-独立封口.json'
    save(dest,{**doc,'施工':doc['施工']+extra})
    data = formal(dest)
    rows = data['摆件']
    real = rows[:len(doc['施工'])]
    frame = cells(p['框'])
    reserved = cells([*p['空地'],6,6]) if '空地' in p else set()
    at = {}
    for k,(r,c) in enumerate(zip(rows,doc['施工']+extra,strict=True)):
        occ = cells(r['矩形'])
        check(r['矩形'][:2]==c['位置'] and r['名']==c.get('名'),('正式图面与施工清单次序/位置',k))
        check(not occ & at.keys(),('重叠',r['矩形']))
        if k<len(real):
            check(occ<=frame and not occ&reserved,('块件越界或侵入保留区',r['矩形']))
        else:
            check(not occ&frame,('夹具进入块内',r['矩形']))
        at.update({a:r for a in occ})
    poles = [r['矩形'] for r in real if r['种类']=='供电桩']
    count = Counter()
    plants = Counter()
    for r in real:
        kind = r['种类']
        if kind in KINDS or kind=='协议储存箱':
            check(r['有电'] is True and any(power_covers(r['矩形'],q) for q in poles),
                  ('块内缺电',r['名']))
        if kind in KINDS:
            lab = re.fullmatch(r'(.+)/(.+)\.(\d+)',r['名'] or '')
            check(lab and lab[2] in SPECS and SPECS[lab[2]]['机型']==kind,('规格标识',r['名']))
            count[lab[2]]+=1
            if '投种' in SPECS[lab[2]]:
                plants[(r['名'],*SPECS[lab[2]]['投种'])]+=1
    check(count==Counter(p['规格']),('台数',count,p['规格']))
    actions = doc['开局']
    check(Counter(tuple(a[1:]) for a in actions if a[0]=='放货')==plants,'投种不符')
    x,y,w,h = p['框']
    expect_wall = Counter((tuple(boundary(p['框'],r['边'],r['起']+3*j)),r['矿'],
                           {'左':'右','下':'上'}[r['边']])
                          for r in p.get('墙口',[]) for j in range(r['数']))
    config = {(a[1],a[2]):a[3] for a in actions if a[0]=='指向'}
    walls = [r for r in real if r['种类']=='仓库取货口']
    check(Counter((tuple(r['矩形'][:2]),config.get((r['名'],1)),r['朝向'])
                  for r in walls)==expect_wall,'墙口位置、矿种或朝向不符')
    cores = [r for r in real if r['种类']=='协议核心']
    check(len(cores)==int('核心' in p),'核心数目')
    boxes = [r for r in real if r['种类']=='协议储存箱']
    check(len(boxes)==len(p.get('成品箱',[])),'成品箱数目')
    if cores:
        c = p['核心']
        check(cores[0]['矩形'][:2]==c['位置'] and
              cores[0]['朝向']==c.get('出矿轴',cores[0]['朝向']),'核心位置或轴')
    pins = witness['实际格位']
    check(len(pins)==len(p['过界带']),'口数')
    outer = {}
    for j,r in enumerate(pins):
        t = p['过界带'][j]
        check(r['线']==j and all(r[k]==t[k] for k in ('边','向','货','速')),('接口元组',j))
        check(allow_move or r['格']==t.get('格',r['格']),('原定口偏移',j))
        pos = tuple(r['位置'])
        hi = h if r['边'] in '左右' else w
        check(0<=r['格']<hi and pos==boundary(p['框'],r['边'],r['格']) and pos not in outer,
              ('边界几何',j))
        outer[pos]=r
    ports = {}
    by_name = {r['名']:r for r in real if r['名'] is not None}
    for row in rows:
        for q in row['端口']:
            pos = tuple(q['格'])
            peer = neighbor(pos,q['边'])
            if q['接通']:
                ports[pos,peer,q['出']]=q['单位号']
    expected = set()
    crossed = Counter()
    flows = defaultdict(Counter)
    used_ids = set()
    touched_tracks = set()
    core_exports = Counter()
    for line in witness['线路']:
        a,b,i,q = (line[k] for k in ('从','到','货','速'))
        path = list(map(tuple,line['路径']))
        check(len(path)>=2 and 1<=q<=20,('线路长度或速率',line))
        for u,v in zip(path,path[1:]):
            check((u,v,True) in ports and (v,u,False) in ports,('路段未接通',u,v,line))
            check(u in frame or v in frame,('线含外部路段',line))
            check((u,v) not in expected,('路段重复',u,v))
            expected.add((u,v))
            used_ids.update((ports[u,v,True],ports[v,u,False]))
            if (u in frame)!=(v in frame):
                point,peer = (u,v) if u in frame else (v,u)
                r = outer.get(point)
                check(r and neighbor(point,r['边'])==peer and
                      (r['向'],r['货'],r['速'])==('出' if u in frame else '进',i,q),
                      ('跨界带的格位、方向或货速不符',u,v))
                crossed[r['线']]+=1
        for u,v,r in zip(path,path[1:],path[2:]):
            check(v in frame and at[v]['种类'] in {'传送带','桥接器','物品准入口'} and
                  ports[v,u,False]==ports[v,r,True],('线内跳过设备或窜桥道',u,v,r))
            touched_tracks.add(v)
        for n,k,pos,adj in [(a,'出货',path[0],path[1]),(b,'进货',path[-1],path[-2])]:
            if pos in frame:
                check(n in by_name and at[pos]['名']==n,('线端机器名',n,pos))
                flows[n,k][i,q]+=1
                if cores and k=='出货' and n==cores[0]['名']:
                    side = next(s for s in VECTORS if neighbor(pos,s)==adj)
                    t = (pos[1]-c['位置'][1]) if side in '左右' else (pos[0]-c['位置'][0])
                    check(t in [1,4,7] and config.get((n,f'{side} {[1,4,7].index(t)+1}'))==i
                          and q==20,('核心实际取矿设置',n,pos,i,q))
                    core_exports[side,i]+=1
            else:
                check(outer[adj]['名']==n,('虚拟口标识',n))
    check(crossed==Counter(range(len(pins))),'过界带缺失或重复')
    if cores:
        check(Counter({i:sum(cn for (s,m),cn in core_exports.items() if i==m)
                       for i in {r['矿'] for r in c['出矿']}})==
              Counter(r['矿'] for r in c['出矿'] for _ in range(r['数'])),'核心按矿分配')
        for s in VECTORS:
            for i in {r['矿'] for r in c['出矿']}:
                check(core_exports[s,i]>=sum(r['数'] for r in c['出矿'] if r.get('边')==s and r['矿']==i),
                      '核心按边分配')
        check(flows[cores[0]['名'],'进货']==group(c['收货']),'核心收货')
    shape = lambda f: sorted(f.items())
    check(sorted(shape(flows[r['名'],'进货']) for r in boxes)==
          sorted(shape(group(b['收货'])) for b in p.get('成品箱',[])),'成品箱逐口收货')
    for r in real:
        n,k = r['名'],r['种类']
        if k in KINDS:
            lab = n.rsplit('/',1)[1].rsplit('.',1)[0]
            for term in ('进货','出货'):
                desired = Counter((i,q) for i,_,qs in SPECS[lab][term] for q in qs)
                if '半圈种植' in lab and term=='出货':
                    alt = Counter({(SPECS[lab]['配方'],10):2})
                else:
                    alt = desired
                check(flows[n,term] in (desired,alt),('规格逐口流量',n,term,flows[n,term]))
        elif k=='仓库取货口':
            check(flows[n,'出货']==Counter({(config[n,1],20):1}),('墙矿实际线路',n))
        elif k in ('汇流器','分流器'):
            totals = [Counter({i:sum(q*m for (j,q),m in flows[n,term].items() if i==j)
                               for i in {j for j,q in flows[n,term]}})
                      for term in ('进货','出货')]
            check(totals[0] and totals[0]==totals[1],('分汇同货守恒',n))
        elif k in ('传送带','桥接器','物品准入口'):
            check(tuple(r['矩形'][:2]) in touched_tracks,('无声明路线的带格',r['矩形']))
    for (u,v,out),uid in ports.items():
        if out and (u in frame or v in frame) and (u,v) not in expected:
            check(at[u]['种类']=='桥接器' and uid not in used_ids,('实际有额外主动输出',u,v))
    # Starting at the exterior contact, follow actual same-channel paths
    # until a real test box. Reversing traversal for inbound interfaces uses
    # the exact dual of that rule, including optional external splitters.
    forward = defaultdict(list)
    for u,v,out in ports:
        forward[u,out].append(v)
    for pos,pin in outer.items():
        adj = neighbor(pos,pin['边'])
        out = pin['向']=='出'
        queue = deque([(pos,adj)])
        visited=set()
        done=False
        while queue:
            prev,cur=queue.popleft()
            if (prev,cur) in visited:
                continue
            visited.add((prev,cur))
            if cur in frame:
                continue
            if at[cur]['种类']=='协议储存箱':
                done=True
                break
            uid=ports[cur,prev,not out]
            queue.extend((cur,n) for n in forward[cur,out] if ports[cur,n,out]==uid)
        check(done,('夹具没有连续的同向路线到试箱',pin['线']))
    return {'通过':True,'正式图面版本':data['版本'],'正式摆件':len(rows),'块内摆件':len(real),
            '块内占格':sum(pos in frame for pos in at),'台数':sum(count.values()),
            '桩数':len(poles),'过界带':len(pins),'线路':len(witness['线路'])}


def main():
    reports={}
    for path in sorted(RESULT.glob('*.json')):
        if path.name.endswith('.日志.json'):
            continue
        r=read(path)
        if r['状态'] not in ('摆通','口位割'):
            continue
        quest,_,_ = path.stem.rsplit('.',2)
        p=read(question_path(quest))
        log=read(path.with_name(f'{path.stem}.日志.json'))
        move=r['状态']=='口位割' or log['命令参数'][2]=='free'
        candidate=r.get('放口见证',r)
        try:
            if r['状态']=='口位割':
                check(r['割']['精确题目']==p,'口位割未完整保留题目')
                check(r['实际格位']==candidate['实际格位'],'口位割顶层与见证的接口不一致')
                check(any(t.get('格',a['格'])!=a['格'] for t,a in zip(p['过界带'],r['实际格位'],strict=True)),
                      '放口见证没有变更定口')
            reports[path.stem]=verify(p,candidate,move,path.stem)
        except (AssertionError,KeyError,ValueError) as e:
            reports[path.stem]={'通过':False,'原因':str(e)}
        print(path.stem,reports[path.stem],flush=True)
    save(REVIEW/'汇总.json',reports)
    return all(r['通过'] for r in reports.values())


if __name__=='__main__':
    sys.exit(not main())
