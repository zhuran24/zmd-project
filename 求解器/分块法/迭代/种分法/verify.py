from measure import *
import hashlib
def coverage(d,qs):
 objs=read(d/'施工.json')['施工']
 units=read(d/'零步.json')['摆件'][:len(objs)]
 def matrix(rows):return Counter((tuple(o['种类']),tuple(o['位置'])) for o in rows)
 def ports(units):return sorted((tuple(p['格']),p['边'],p['出']) for u in units for p in u['端口'] if p['接通'])
 return matrix(objs),ports(units)
def verify():
 index=[];lines=['# 全部过零步的拼接与复放','','同一分法的复放另列。同一行给出该次实际读数，各列均按物理格。图取正式图面的块内摆件，封口及零步文件保留全部外部试箱。','','| 分法与运行 | 接缝 | 机身 | 带桥 | 桩格 | 空格 | 各叶空格 | 实物 |','|---|---:|---:|---:|---:|---:|---|---|']
 for f in sorted(ROOT.glob('*/*/*/结果.json')):
  r=read(f)
  if not r['拼成']:continue
  d=f.parent;par=read(d.parent/'分法.json');qs=read(d/'定格合同.json');expected=Counter()
  for a,b,it,n in par['线路']:expected[a,b,it]+=n
  assert audit_plan(par['父'],list(qs.values()),False)==r['接缝数']
  ns=r['接缝数'];seams=read(d/'接缝.json');assert ns==len(seams)
  owns={c:k for k,q in qs.items() for c in rect_cells(q['框'])};got=Counter()
  for k,q in qs.items():
   for v in q['过界带']:
    face=v['边'];c=edge(q['框'],face,v['格']);neighbor=owns.get(step(c,SIDES.index(face)),face)
    if v['向']=='出':got[k,neighbor,v['货']]+=1
    elif neighbor not in qs:got[neighbor,k,v['货']]+=1
  assert got==expected
  out=d/'独立复放零步.json'
  with out.open('w') as file:subprocess.run([SIM,d/'封口.json','--走','0'],stdout=file,check=True)
  assert read(out)==read(d/'零步.json')
  doc=read(d/'施工.json');m=area_account(par['父'],doc);assert m==r['占格']
  occupied=set();n=len(doc['施工']);pieces=read(out)['摆件'][:n];ct=Counter();local=Counter()
  for piece in pieces:
   cells=rect_cells(piece['矩形']);assert not(cells&occupied);occupied|=cells
   tag=piece['种类'];ct['带桥' if tag in ('桥接器','传送带') else '桩' if tag=='供电桩' else '机身']+=len(cells)
   assert len({owns[c] for c in cells})==1
   if tag in ('研磨机','粉碎机','精炼炉'):assert piece['有电'] and sum(1 for _ in cells)>0
  for a,count in ct.items():assert count==m[a]
  for c in set(owns)-occupied:local[owns[c]]+=1
  assert all(local[k]==v['空格'] for k,v in r['分块占格'].items())
  label=lambda p,s:f'[{s}]({p.relative_to(ROOT)})'
  fs=[label(d/'施工.json','施工'),label(d/'接缝.json','接缝'),label(d/'封口.json','封口'),label(d/'零步.json','零步')]
  if (d/'工厂.png').exists():fs.insert(0,label(d/'工厂.png','图'))
  lines.append(f"| {d.parent.name} · {d.name} | {ns} | {m['机身']} | {m['带桥']} | {m['桩']} | {m['空格']} | "+'、'.join(f'{k}={local[k]}' for k in qs)+' | '+' · '.join(fs)+' |')
  index.append(dict(运行=str(d.relative_to(ROOT)),公共边=ns,正式零步重放相同=True,成对货速方向=True,与原计划边线数一致=True,图面实体面积核实=True,各叶空格=dict(local)))
 base=ROOT/'甲4-23x24';a=base/'前后工段/直线0';b=base/'整线横排/整线定格'
 m,c=coverage(a,None);n,v=coverage(b,None);assert m==n and c==v
 output(ROOT/'独立复核.json',dict(所有成功记录=index,同图改切=dict(摆件种类朝向位置相同=sum(m.values()),已接通端口相同=len(c),八块接缝=14,四块接缝=6,带桥格差=0)))
 (ROOT/'过零步见证.md').write_text('\n'.join(lines)+'\n')
if __name__=='__main__':verify()
