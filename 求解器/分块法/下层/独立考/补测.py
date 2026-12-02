"""隔离限时、固定模式与块外直条封口三个因素。"""
from copy import deepcopy
from 考题 import QUEST, RESULT, REVIEW, read, save, question_path
from 运行 import run
from 复核 import verify


def main():
    quests=QUEST
    save(quests/'对照-短限.json',read(question_path('实05-封装链')))
    for sec,stage,seeds in [(0.12,'原时限',[17]),(0.42,'长时限',[17,43,89])]:
        for seed in seeds:
            run(('对照-短限',stage,'auto',sec,seed))
    run(('反03-堵格','固定选项','fixed',8,17))
    p=read(question_path('对照-内移'))
    p['框'][0]=1
    save(quests/'对照-窄夹具.json',p)
    doc=deepcopy(read(RESULT/'对照-内移.控制.17.json'))
    for row in doc['施工清单']['施工']:
        row['位置'][0]-=18
    for pin in doc['实际格位']:
        pin['位置'][0]-=18
    for line in doc['线路']:
        for pt in line['路径']:
            pt[0]-=18
    extra=doc['静态检查']['临时施工']
    right=[r for r in extra if '右' in r['名']]
    for r in right:
        r['位置'][0]-=18
    extra[:]=right+[
        {'种类':['协议储存箱','下'],'位置':[0,14],'名':'绕过条带的试箱'},
        *[{'种类':['传送带','上','下'],'位置':[0,y]} for y in range(17,24)],
        {'种类':['传送带','上','右'],'位置':[0,24]},
    ]
    result=verify(p,doc,False,'对照-窄夹具手工见证')
    save(REVIEW/'对照-窄夹具手工见证.json',result)
    original=run(('对照-窄夹具','原时限','auto',1,17))
    if original['状态']=='宽割':
        for seed in (17,43,89):
            run(('对照-窄夹具','长时限','auto',3.5,seed))


if __name__=='__main__':
    main()
