from measure import *
from segments import want,actual
from collections import Counter
CASES=['甲4-23x24','甲4-21x21','甲4-20x19','甲4-19x18','甲3-17x17','乙26x36']
NAMES={'四象限':'两行两列，各块一整线。矿向右借道，左侧的钢也向右出，第二行的砂粉从第一行向下通过。','错配余宽':'保留四象限物料流，把左列加宽至 12、上排加高至 13，分别给过矿和过砂的块让地。','整线横排':'每个通栏横条是一条完整钢线，本行直接从左取两路矿，向右出钢。其余各行所需砂粉向下转运。','前后工段':'一行一条钢线。左块炼矿并粉碎，右块研磨并炼钢，蓝铁粉末走水平接缝，砂粉在右列向下。','工序纵列':'按炉、碎、后段三列，从左往右走，列中再分上下两批。大机身所在右列获约一半宽度。','两级错配':'上下分批。前块完成全部矿炉和一半蓝铁粉碎，后块接蓝铁块与蓝铁粉末，完成其余粉碎、研磨和炼钢。','整线邻田':'六条钢线分占六行，每行两座墙口。一圈田供相邻三行，钢向右经田出框。','整线宽田':'把右侧田从 7 格拓宽至 8 格，每条钢线相应缩短 1 格。','两段邻田':'每行将墙侧的炼矿、粉碎与靠田的研磨、炼钢分开。蓝铁粉末过一次水平接缝。','方田错行12':'每 18 行设一块 12×10 田和三块整线。每个左块从三座墙口取矿，余矿汇给右下钢线；短边段给田向左下送砂粉。','方田错行13':'同一组三钢一田，把右列加宽至 13，使右下钢线多 8 格。','研磨贴田':'两座研磨机靠田并列服务两线，第三座和三台炼钢炉同在下方。三块墙侧前段各自处理两路矿，钢从下块直接出右边。'}
SHORT={'摆出':'成','证无解':'否','超时':'限','验收失败':'验收异常'}
def hist(d,k):
 rows=[]
 for st in ['定边','定边加时','定边加提示','定边段']:
  f=d/st/k/'计时.json'
  if f.exists():rows.append((st,read(f)))
 return rows
def summary(row):
 return SHORT[row['结果']]+f"{row['墙秒']:.2f}"
def mdlink(f,label):
 return f'[{label}]({f.relative_to(ROOT)})'
def render():
 ledger=[];desc=['# 分法、机器和边线','',
 '坐标是基地绝对坐标，左上为原点。每条线速度都是 20。叶表中同一规格后的数为台数。边线表中的“左、上、右”单独作端点时指父框外边。未列线的公共边流量为零。每种分法都已复算铺满、规格合计、墙口绝对位置、外口计数和边段长度。','']
 tab=[];scope=[];fees=[];trials=['# 选格逐次记录','','“沿用”指该叶之前的定边实体已经满足此次邻块所钉格位。定格证明只对应当次钉下的格。逐叶含 CP 秒、墙秒及原始见证目录的机器可读表在 总账.json。','']
 for case in CASES:
  ps=sorted((ROOT/case).glob('*/分法.json'))
  for pfile in ps:
   data=read(pfile);d=pfile.parent;name=d.name;qs=data['叶'];geo=read(d/'几何核对.json')
   desc += ['## '+case+' · '+name,'',NAMES[name],'']
   if geo['中间节点']:desc+=['根先按第 18 行切成两个 26×18 的父块，中间无货过缝。两半的设施及下属叶分别见 几何核对.json。','']
   desc+=['| 叶 | 左、上 | 宽×高 | 规格 | 左墙取货口起始行（绝对） |','|---|---|---|---|---|']
   for k,q in qs.items():
    x,y,w,h=q['框'];desc.append(f"| {k} | {x}, {y} | {w}×{h} | "+'、'.join(a+'×'+str(n) for a,n in q['规格'].items())+' | '+('、'.join(str(y+r['起']) for r in q.get('墙口',[])) or '—')+' |')
   desc+=['','| 发送 | 接收 | 货 | 线数 |','|---|---|---|---:|']+[f'| {a} | {b} | {it} | {n} |' for a,b,it,n in data['线路']]+['',mdlink(pfile,'原始分法')+' · '+mdlink(d/'几何核对.json','各邻块边段的起止格和层次'),'']
   note=[];vals={};side={};partial={};owns={c:k for k,q in qs.items() for c in rect_cells(q['框'])}
   for k,q in qs.items():
    rows=hist(d,k);side[k]=dict(rows);stage,st=rows[-1];vals[k]=st['结果'];label='→'.join(summary(r) for _,r in rows)
    if st['结果']=='摆出':
     s=sol(d/stage/k);assert want(data,k)==actual(s,q,owns),(d,k)
     partial[k]=dict(**transit(q,s),面积=area_account(q,s['施工清单']))
    note.append(f'{k} {label}')
   results={f.parent.name:read(f) for f in sorted(d.glob('*/结果.json'))}
   successes={n:r for n,r in results.items() if r['拼成']}
   key=next((n for n in ['直线0','整线直通','改下排口01','逆工序','顺工序','边段均排'] if n in successes),next(iter(successes),None));picks=[];attempts=0
   if results:
    trials+=['## '+case+' · '+name,'','|办法|逐叶情况（数字为本次预钉口数；耗时为墙秒）|整轮|','|---|---|---|']
   for n,r in results.items():
    if n not in ('全定格复放','整线定格','全定格冷验'):attempts+=1
    marks=[];fail=[]
    for a in r['逐叶']:
     if len(a)==2:marks.append(' '.join(a));fail.append(a[0]+' 边段错位');continue
     k,num,st=a
     v='沿用' if isinstance(st,str) else summary(st);marks.append(f'{k}({num}) {v}')
     if isinstance(st,dict) and st['结果']!='摆出':fail.append(k+SHORT[st['结果']])
    picks.append(n+('通过' if r['拼成'] else ' '+('、'.join(fail) or '拼接验算未过')))
    trials.append('| '+mdlink(d/n/'结果.json',n)+' | '+'，'.join(marks)+' | '+('过零步' if r['拼成'] else '未成')+' |')
   if results:trials.append('')
   status='通过' if key else '未成'
   fixedmsg=(str(attempts)+' 次选格。'+'；'.join(picks)) if results else ('0 次，定边已否' if '证无解' in vals.values() else '0 次，定边限时')
   area=''
   if key:
    rr=successes[key];a=rr['占格'];area=f"。{a['机身']}/{a['带桥']}/{a['桩']}/{a['空格']}。各叶空格 "+'、'.join(f"{k}={v['空格']}" for k,v in rr['分块占格'].items())
   tab.append('| '+case+' | '+mdlink(pfile,name)+' | '+'，'.join(note)+' | '+fixedmsg.replace('；','。')+' | '+status+area+' |')
   ns=Counter(vals.values());scope.append((case,name,ns,len(successes)>0))
   sums=Counter()
   for v in partial.values():sums.update({k:n for k,n in v.items() if isinstance(n,int)})
   fees.append(f"| {case} · {name} | {len(partial)}/{len(qs)} | "+(' | '.join(str(sums[k]) for k in ['路过线段','路过实格','与本地线共用','只供路过']) if partial else '— | — | — | —')+' |')
   ledger.append(dict(题=case,分法=name,合同=data,几何=geo,定边=side,定边末次=vals,选格试验次数=attempts,各次选格=results,采用的根图=key,定边有实物部分=partial))
 output(ROOT/'总账.json',ledger);(ROOT/'分法明细.md').write_text('\n'.join(desc)+'\n');(ROOT/'选格记录.md').write_text('\n'.join(trials)+'\n')
 (ROOT/'逐案表.md').write_text('\n'.join(['# 每种分法一行','','成、否、限分别表示过封口零步的摆出、CP 证无解、到时限。数字是墙秒。箭头依次列出初测、加时或提示复测、边段复测。乙的丁字接缝先放开到整条边；整边的否定仍有效，有解见证逐条核对邻块，落错段的按指定边段线数重求。同一块首轮限时仍记在表里。定格失败不反推定边无解。末栏占格以机身／带桥／桩占格／空格排列。','','| 题 | 分法 | 只定边的每叶结果、墙秒 | 选格方法、次数及失败叶 | 拼接和零步 |','|---|---|---|---|---|',*tab,'']) )
 (ROOT/'定边部分用地.md').write_text('\n'.join(['# 定边实物中的过路运输','','每种分法每叶取最终一份定边候选。未摆出叶不计格；各叶重复出现于不同分法时分别记账。尚未凑格的定边见证合计只反映本行已验收的叶。路过段按从框外进、又送往框外的完整货路识别。物理格去重，桥的另一路可能在服务本地机器。零份实物记为缺测。','','| 题与分法 | 已测叶/总叶 | 路过段数 | 路过实格 | 兼供本地线的格 | 只供路过的格 |','|---|---:|---:|---:|---:|---:|',*fees,'']))
 return ledger
if __name__=='__main__':render()
