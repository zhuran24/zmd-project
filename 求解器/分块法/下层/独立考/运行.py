"""串行或最多三路独立冷启动，保留 stdout、stderr 和结果字段。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import subprocess
from time import monotonic
from 考题 import ROOT, WORK, QUEST, RESULT, read, save, question_path

COPY = WORK/'受测副本'


def run(spec):
    t,stage,mode,seconds,seed = spec
    tag = f'{t}.{stage}.{seed}'
    p = RESULT/f'{tag}.json'
    start = monotonic()
    try:
        proc = subprocess.run([COPY/'摆块',question_path(t),p,'--mode',mode,
                               '--seconds',str(seconds),'--seed',str(seed)],
                              capture_output=True,text=True,timeout=seconds+20)
        r = read(p) if proc.returncode==0 and p.exists() else {}
        log = {'命令参数':spec,'墙钟秒':round(monotonic()-start,6),'退出码':proc.returncode,
               '输出':proc.stdout,'错误':proc.stderr,'状态':r.get('状态'),'判定':r.get('判定'),
               '阶段':r.get('阶段')}
    except subprocess.TimeoutExpired:
        log = {'命令参数':spec,'墙钟秒':round(monotonic()-start,6),'退出码':None,'状态':'外层超时'}
    save(RESULT/f'{tag}.日志.json',log)
    print(tag,log['状态'],log.get('判定'),log['墙钟秒'],
          [(s['阶段'],s['成功'],s['秒'],s.get('封口困难')) for s in log.get('阶段') or []],flush=True)
    return log


def simple_case(spec,x,y,w,h):
    return {'版本':1,'框':[x,y,w,h],'规格':{spec:1},'过界带':[]}


def prepare_controls():
    p = simple_case('炼蓝铁块',15,32,2,3)
    p['过界带'] = [dict(边='上',格=0,向='进',货='蓝铁矿',速=20),
                    dict(边='下',格=0,向='出',货='蓝铁块',速=20)]
    save(QUEST/'反01-面积.json',p)
    r = simple_case('碎源矿',15,32,4,20)
    r['过界带'] = [dict(边='上',格=k,向=v,货='源矿',速=20)
                    for k,v in enumerate(['进','进','进','出','出'])]
    r['过界带'] += [dict(边='下',格=1,向='出',货='源石粉末',速=20)]
    save(QUEST/'反02-边长.json',r)
    q = deepcopy(r)
    for k,row in enumerate(q['过界带']):
        row.update(边='左' if row['向']=='进' else '右',格=2+2*k)
    save(QUEST/'对照-换向换边.json',q)
    p = simple_case('炼蓝铁块',17,17,17,16)
    p.update(空地=[21,17],过界带=[
        dict(边='上',格=4,向='进',货='蓝铁矿',速=20),
        dict(边='下',格=10,向='出',货='蓝铁块',速=20)])
    save(QUEST/'反03-堵格.json',p)
    f = deepcopy(p)
    f['过界带'][0]['格']=11
    save(QUEST/'对照-通格.json',f)

    g = {'版本':1,'框':[20,20,16,13],'规格':{'炼蓝铁块':1},
         '核心':{'位置':[23,20],'出矿轴':'上下','出矿':[{'边':'上','矿':'蓝铁矿','数':1}],'收货':[]},
         '过界带':[{'边':'右','格':11,'向':'出','货':'蓝铁块','速':20}]}
    save(QUEST/'反04-核心.json',g)
    p = simple_case('炼蓝铁块',0,21,14,12)
    p['过界带'] = [dict(边='左',格=3,向='进',货='蓝铁矿',速=20),
                  dict(边='右',格=8,向='出',货='蓝铁块',速=20)]
    save(QUEST/'反05-贴边.json',p)
    p['框'][0]=19
    save(QUEST/'对照-内移.json',p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('phase', choices=['首轮','复测','控制','规格'])
    ap.add_argument('--cases',nargs='*')
    ap.add_argument('--jobs',type=int,choices=[1,2,3],default=3)
    args=ap.parse_args()
    cases=args.cases or [r[0] for r in read(ROOT/'选题.json')]
    if args.phase=='首轮':
        jobs=[(t,stage,mode,12,17) for t in cases for stage,mode in [('自动','auto'),('放口','free')]]
    elif args.phase=='复测':
        jobs=[]
        for t in cases:
            for stage,mode in [('自动','auto'),('放口','free')]:
                p=RESULT/f'{t}.{stage}.17.json'
                if not p.is_file() or read(p)['状态']!='宽割':
                    continue
                jobs.extend((t,'复测'+stage,mode,42,seed) for seed in (17,43,89))
    elif args.phase=='控制':
        prepare_controls()
        jobs=[(t,'控制','auto',8,17) for t in ['反01-面积','反02-边长','反03-堵格','对照-通格',
                                            '反04-核心','对照-换向换边','反05-贴边','对照-内移']]
    else:
        from 规格检查 import prepare
        jobs=prepare()
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(run,jobs))


if __name__=='__main__':
    main()
