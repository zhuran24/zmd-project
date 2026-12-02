"""从原清单和稳态读数独立求切口，保留原摆法索引作对照。"""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent
LOWER = ROOT.parent
WORK = Path(os.environ.get('LOWER_EXAM_RUN_DIR', Path.home()/'zmd-work/runs/下层独立考')).resolve()
QUEST = WORK/'题目'
RESULT = WORK/'结果'
REVIEW = WORK/'复核'
REFERENCE = Path(os.environ.get('LOWER_REFERENCE_DIR', ROOT.parents[1]/'参照图'))
SOURCE = {}
for name, line, previous in (('电池', '电池线', '最佳方案'), ('胶囊', '胶囊线', '最佳')):
    directory = REFERENCE/line
    SOURCE[name] = directory if (directory/'清单.json').is_file() else directory/previous
SIM = Path(os.environ.get('ENDFIELD_SIM', ROOT.parents[3]/'规则模拟器/target/release/endfield-sim'))
CAT = json.loads(Path(os.environ.get('LOWER_CATALOG', ROOT.parents[1]/'规格清单/规格表.json')).read_text())
SPECS = {r['编号']: r for r in CAT['制造规格']}
PRODUCTS = CAT['目标']
VECTORS = dict(上=(0,-1), 右=(1,0), 下=(0,1), 左=(-1,0))
TRANSPORT = {'传送带','桥接器','汇流器','分流器','物品准入口'}


def read(p):
    return json.loads(Path(p).read_text())


def save(p, data):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n')


def question_path(name):
    path = QUEST/f'{name}.json'
    return path if path.is_file() else ROOT/'题目'/path.name


def cells(rect):
    x,y,w,h = rect
    return {(a,b) for a in range(x,x+w) for b in range(y,y+h)}


def neighbor(pt, side):
    a,b = VECTORS[side]
    return (pt[0]+a,pt[1]+b)


def side_to(a,b):
    return next(s for s in VECTORS if neighbor(a,s)==b)


def slot(rect, pos, side):
    return pos[1]-rect[1] if side in '左右' else pos[0]-rect[0]


def boundary(rect, side, k):
    x,y,w,h = rect
    return {'上':(x+k,y),'下':(x+k,y+h-1),'左':(x,y+k),'右':(x+w-1,y+k)}[side]


def power_covers(rect, pole):
    return bool(cells(rect) & cells([pole[0]-5,pole[1]-5,12,12]))


def formal(doc_path, steps=True):
    p = subprocess.run([SIM, doc_path, *(['--走','0'] if steps else [])],
                       capture_output=True, text=True)
    if p.returncode:
        raise ValueError(p.stderr.strip())
    d = json.loads(p.stdout)
    assert d['版本']==1 and len(d['摆件'])==len(read(doc_path)['施工'])
    if steps:
        assert all('状态' in u for u in d['摆件'])
    return d


def spec_ports(spec, term):
    return Counter((i,q) for i,_,qs in spec[term] for q in qs)


class Source:
    def __init__(self, name, rows):
        self.rows = rows
        origin = SOURCE[name]
        self.file = origin/'清单.json'
        doc = read(self.file)
        self.maps = {u['名']:u for u in rows if u['名'] is not None}
        self.points = {p:u for u in rows for p in cells(u['矩形'])}
        self.addresses = {u['号']:u for u in rows}
        self.actions = defaultdict(list)
        for a in doc['开局']:
            self.actions[a[1]].append(a)
        self.routes = []
        if name=='电池':
            for item, group in read(origin/'逐线.json').items():
                for r in group:
                    path = [r['起机格'], *r['路径'], r['终机格']]
                    self.routes.append((r['从'],r['到'],item,list(map(tuple,path))))
            self.rates = [Fraction(4 if i in PRODUCTS else 20) for _,_,i,_ in self.routes]
        else:
            for r in read(origin/'流路核账.json')['网络']:
                a,b,i = r['源'],r['终'],r['货']
                path = list(map(tuple,r['带格']))
                def port(n, wire, out):
                    pts = [tuple(p['格']) for p in self.maps[n]['端口']
                           if p['出']==out and p['接通'] and neighbor(p['格'],p['边'])==wire]
                    assert len(pts)==1,(n,wire,out)
                    return pts[0]
                self.routes.append((a,b,i,[port(a,path[0],True),*path,port(b,path[-1],False)]))
            stats = read(origin/'逐机开工.json')
            assert stats['周期']
            self.rates = self.infer(stats)
        self.physical = {
            (tuple(p['格']),neighbor(p['格'],p['边']),p['出'])
            for u in rows for p in u['端口'] if p['接通']
        }
        for a,b,i,path in self.routes:
            assert self.points[path[0]]['名']==a and self.points[path[-1]]['名']==b
            assert all((p,q,True) in self.physical and (q,p,False) in self.physical
                       for p,q in zip(path,path[1:])),(a,b,i)
        self.flows = defaultdict(Counter)
        self.contacts = defaultdict(Counter)
        self.unknown_contacts = set()
        self.unknown_names = set()
        for j,((a,b,i,path),q) in enumerate(zip(self.routes,self.rates)):
            if j in getattr(self,"ambiguous",set()):
                self.unknown_names.update((a,b))
                self.unknown_contacts.update(zip(path,path[1:]))
            self.flows[a,'出货'][path[0],path[1],i] += q
            self.flows[b,'进货'][path[-2],path[-1],i] += q
            for f,t in zip(path,path[1:]):
                self.contacts[f,t][i] += q
        self.label = {}
        for u in rows:
            t,n = u['种类'],u['名']
            if t not in {s['机型'] for s in SPECS.values()}:
                continue
            ports = {k:Counter((i,q) for (_,_,i),q in self.flows[n,k].items())
                     for k in ('进货','出货')}
            valid = []
            for label,s in SPECS.items():
                if s['机型']!=t or ports['进货']!=spec_ports(s,'进货'):
                    continue
                out = spec_ports(s,'出货')
                if '半圈' in label:
                    out = Counter({(s['配方'],10):2})
                if ports['出货']==out:
                    valid.append(label)
            self.label[n] = valid[0] if len(valid)==1 and n not in self.unknown_names else None

    def infer(self, stats):
        groups = defaultdict(list)
        for j,(a,b,i,_) in enumerate(self.routes):
            groups[a,'出货',i].append(j)
            groups[b,'进货',i].append(j)
        eq = []
        for rec in stats['开工']:
            s = next(s for s in SPECS.values() if s['负荷']==20 and s['配方']==rec['物品'])
            q = Fraction(rec['批']*(40 if rec['物品'] in PRODUCTS else 8),stats['周期步'])
            n = self.addresses[rec['号']]['名']
            for k in ('进货','出货'):
                eq.extend((groups[n,k,i], total*q) for i,total,_ in s[k])
        lo = [Fraction(0)]*len(self.routes)
        hi = [Fraction(20)]*len(self.routes)
        while True:
            prev = lo[:],hi[:]
            for js,total in eq:
                a,b = sum(lo[j] for j in js),sum(hi[j] for j in js)
                assert a<=total<=b,(js,total,a,b)
                updates = [(j,max(lo[j],total-b+hi[j]),min(hi[j],total-a+lo[j])) for j in js]
                for j,l,h in updates:
                    lo[j],hi[j]=l,h
            if prev==(lo,hi):
                break
        for j,(a,b) in enumerate(zip(lo,hi)):
            if a!=b or a<=0:
                print("待定",j,self.routes[j][:3],a,b,flush=True)
        self.ambiguous = {j for j,(a,b) in enumerate(zip(lo,hi)) if a!=b or a<=0}
        return lo

    def design(self, rect, reserve=None, added_pole=None):
        x,y,w,h = rect
        frame = cells(rect)
        rows = {k for k,u in enumerate(self.rows) if tuple(u['矩形'][:2]) in frame}
        if {p for k in rows for p in cells(self.rows[k]['矩形'])} != self.points.keys() & frame:
            raise ValueError('切断设施')
        labels = {self.rows[k]['名']:self.label[self.rows[k]['名']] for k in rows
                  if self.rows[k]['名'] in self.label}
        if not labels or None in labels.values():
            raise ValueError('块内包含无法匹配现行规格的设备，或无制造机')
        poles = [self.rows[k]['矩形'] for k in rows if self.rows[k]['种类']=='供电桩']
        if added_pole:
            footprint = cells([*added_pole,2,2])
            assert footprint<=frame and footprint.isdisjoint(self.points)
            poles.append([*added_pole,2,2])
        if any(not any(power_covers(self.rows[k]['矩形'],p) for p in poles)
               for k in rows if self.rows[k]['有电'] is not None):
            raise ValueError('原布局依赖块外供电')
        p = {'版本':1,'框':rect,'规格':dict(sorted(Counter(labels.values()).items())),'过界带':[]}
        if reserve:
            r = cells([*reserve,6,6])
            if not r<=frame or r & self.points.keys():
                raise ValueError('原图无该空地')
            p['空地'] = reserve

        def receipts(n):
            return [{'货':i,'速':int(q),'数':c} for (i,q),c in
                    sorted(Counter((i,q) for (_,_,i),q in self.flows[n,'进货'].items()).items())]

        pins = {}
        evidence = {}
        for (a,b),items in self.contacts.items():
            if (a in frame)==(b in frame):
                continue
            inner,outer = (a,b) if a in frame else (b,a)
            if (a,b) in self.unknown_contacts:
                raise ValueError("跨界带速无法唯一求出")
            s = side_to(inner,outer)
            if len(items)!=1 or inner in pins:
                raise ValueError('公共边无法按独占的一格一带表达')
            i,q = next(iter(items.items()))
            if q not in (set(range(1,21)) if i in PRODUCTS else {10,20}):
                raise ValueError(f'边速超出现行规格 {i} {q}')
            pins[inner] = {'边':s,'格':slot(rect,inner,s),'向':'出' if a in frame else '进',
                           '货':i,'速':int(q)}
            evidence[inner]={'从格':a,'到格':b,'从件':self.points[a]['种类'],
                             '到件':self.points[b]['种类'],'端口成对接通':True}
        p['过界带'] = sorted(pins.values(),key=lambda v: (v['边'],v['格']))
        for k in sorted(rows):
            u = self.rows[k]
            n,t = u['名'],u['种类']
            at = u['矩形'][:2]
            if t=='仓库取货口':
                s = {'右':'左','上':'下'}[u['朝向']]
                [[_,_,_,i]] = self.actions[n]
                p.setdefault('墙口',[]).append({'边':s,'起':slot(rect,at,s),'数':1,'矿':i})
            elif t=='协议核心':
                counts = Counter((a[2][0],a[3]) for a in self.actions[n] if a[0]=='指向')
                p['核心'] = {'位置':at,'出矿轴':u['朝向'],'出矿':[
                    {'边':s,'矿':i,'数':c} for (s,i),c in sorted(counts.items())],'收货':receipts(n)}
            elif t=='协议储存箱':
                p.setdefault('成品箱',[]).append({'收货':receipts(n)})
        # Prove every crossing from actual paired ports, including accidental neighbors.
        observed = {(a,b) for a,b,out in self.physical if out and (a in frame)!=(b in frame)}
        if not all(pair in self.contacts for pair in observed):
            # A bridge can expose its dormant reverse channel on a used crossing.
            for a,b in observed-self.contacts.keys():
                if self.points[a]['种类']!='桥接器' or (b,a) not in self.contacts:
                    raise ValueError('原图还有未记账的跨界接触')
        details = {'施工序号':sorted(rows),'原机名到规格':labels,
                   '原带格数':sum(self.rows[k]['种类'] in TRANSPORT for k in rows),
                   '原桩数':len(poles)-int(bool(added_pole)),
                   '补桩位置':added_pole,
                   '跨界块内件': [self.points[boundary(rect,r['边'],r['格'])]['种类'] for r in p['过界带']],
                   '跨界证据': [evidence[boundary(rect,r['边'],r['格'])] for r in p['过界带']]}
        return p,details


def scan(src, filters, target, limit=5):
    px,py,w,h = target
    from itertools import product
    grid = (r for r in product(range(max(0,px-10),min(px+11,70)),
                               range(max(0,py-10),min(py+11,70)),
                               range(max(3,w-10),w+13),range(max(3,h-10),h+13))
            if r[0]+r[2]<=70 and r[1]+r[3]<=70
            and (px!=0 or r[0]==0) and (py+h!=70 or r[1]+r[3]==70))
    body = [(x,y,x+w,y+h,u['名'],u['有电'])
            for u in src.rows for x,y,w,h in [u['矩形']] if w*h>1]
    ordered = sorted(grid,key=lambda r:sum(abs(a-b) for a,b in zip(r,target)))
    n=0
    for x,y,w,h in ordered:
        b = x+w
        c = y+h
        members = [(a,d,e,f,k,pow) for a,d,e,f,k,pow in body if max(a,x)<min(b,e) and max(d,y)<min(c,f)]
        if not members or any(not(x<=a and y<=d and e<=b and f<=c)
                              or (k in src.label and not src.label[k]) for a,d,e,f,k,_ in members):
            continue
        try:
            p,_ = src.design([x,y,w,h])
        except ValueError:
            continue
        if filters(p):
            print(p['框'],sum(p['规格'].values()),len(p['过界带']),p['规格'],
                  '边',dict(Counter((r['边'],r['向']) for r in p['过界带'])),
                  '墙/核/箱',len(p.get('墙口',[])),'核心' in p,len(p.get('成品箱',[])),
                  '半',[(r['边'],r['格']) for r in p['过界带'] if r['速']==10],flush=True)
            n+=1
            if n>=limit:
                break


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--找',action='store_true')
    args=ap.parse_args()
    srcs={}
    for n,base in SOURCE.items():
        formal_data=formal(base/'清单.json')
        save(REVIEW/f'{n}-原线图面.json',formal_data)
        srcs[n]=Source(n,formal_data['摆件'])
        print(n,len(srcs[n].rows),len(srcs[n].routes),
              '现行规格不匹配',sum(s is None for s in srcs[n].label.values()),flush=True)
    if args.找:
        def n(p):
            return sum(p['规格'].values())
        for name,target,f in [
            ('电池',[0,0,8,6],lambda p: 1<=n(p)<=4 and p.get('墙口') and len(p['过界带'])<=5),
            ('电池',[28,0,21,17],lambda p: 2<=n(p)<=6 and 2<=len(p['过界带'])<=7),
            ('电池',[22,25,18,18],lambda p: n(p)>=3 and p.get('成品箱')),
            ('电池',[0,51,29,19],lambda p: 8<=n(p)<=30 and p.get('墙口')),
            ('胶囊',[54,15,9,8],lambda p: '钢瓶半载' in p['规格'] and any(r['速']==10 for r in p['过界带'])),
            ('胶囊',[25,19,28,20],lambda p: p.get('核心') and n(p)>=1),
            ('胶囊',[33,55,28,15],lambda p: n(p)>=5 and p.get('墙口')),
            ('电池',[24,40,21,15],lambda p: 4<=n(p)<=18 and '墙口' not in p),
            ('胶囊',[0,0,24,22],lambda p: 3<=n(p)<=12 and len(p['过界带'])<=16),
            ('电池',[7,17,19,14],lambda p: 2<=n(p)<=10 and len(p['过界带'])<=12 and '墙口' not in p),
        ]:
            print('搜索',name,target,flush=True)
            scan(srcs[name],f,target)
        return
    for case,name,rect,reserve,*pole in read(ROOT/'选题.json'):
        p,origin=srcs[name].design(rect,reserve,*pole)
        if pole:
            augmented = read(srcs[name].file)
            augmented['施工'].append({'种类':['供电桩'],'位置':pole[0],'名':'独考半载补桩'})
            path = REVIEW/f'{case}-原线补桩.json'
            save(path,augmented)
            data = formal(path)
            assert any(u['名']=='独考半载补桩' for u in data['摆件'])
            assert all(u['有电'] is True for u in data['摆件'] if u['名'] in origin['原机名到规格'])
        save(QUEST/f'{case}.json',p)
        save(REVIEW/f'{case}-原图索引.json',{'来源':name,**origin})


if __name__=='__main__':
    main()
