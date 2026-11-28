"""Derive macro boundaries, deliveries and recurrence directly from Lean's output."""
from pathlib import Path
import json
import os
import subprocess
from collections import Counter

here = Path(__file__).resolve().parent
work = Path(os.environ["AUDIT_WORK"])
model = here.parents[2]/"规则模型"
def warehouse(s):
    return Counter(dict(s.get("仓库", [])))

def check(path):
    name = path.name.split(".")[0]
    data = json.loads(path.read_bytes())["段"]
    meta = json.loads((work/f"{name}.meta.json").read_bytes())
    raw, collect = meta["raw"], meta["outputs"]
    lines = subprocess.check_output(["lake","exe","对拍",path], cwd=model).splitlines()
    expected = json.loads((work/f"{name}.rows.json").read_bytes())
    assert [json.dumps(s,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
            for s in expected] == lines, name
    assert data[0]["操作"]==[["入库","源矿",0]]
    offset=1
    orig = json.loads(lines[0])
    stock = warehouse(orig)
    trajectory=[]
    deliveries=[]
    total_macros=0
    for k,seg in enumerate(data[1:]):
        ops=seg["操作"]
        start=0
        if k==0:
            assert seg["状态"]==orig
            for item in collect:
                if stock[item]:
                    assert ops[start]==["出库",item,stock[item]]
                    start+=1
            trajectory.append(lines[offset+start-1])
            deliveries.append(Counter())
        else:
            if k==1:
                known = set(trajectory)
            assert json.dumps(seg["状态"],ensure_ascii=False,sort_keys=True,
                              separators=(",",":")).encode() in known
        while start<len(ops):
            assert ops[start]==["走",1]
            after=warehouse(json.loads(lines[offset+start]))
            changes=[["入库",x,stock[x]-after[x]] for x in raw if after[x]<stock[x]]
            changes.extend(["出库",y,after[y]] for y in collect if after[y])
            assert ops[start+1:start+1+len(changes)]==changes
            start+=1+len(changes)
            total_macros+=1
            if k==0:
                trajectory.append(lines[offset+start-1])
                deliveries.append(deliveries[-1]+Counter({y:after[y] for y in collect}))
        offset+=len(ops)
    assert offset==len(lines)
    seen={}
    budget=meta["budget"]
    for end,row in enumerate(trajectory):
        if row in seen:
            mu=seen[row]
            period=end-mu
            assert budget>=4*(mu+period)
            volume=deliveries[end]-deliveries[mu]
            oracle=dict(cycle=[mu,period],deliveries=[[x,volume[x]] for x in collect],
                        state=json.loads(row))
            break
        seen[row]=end
    else:
        assert len(trajectory)==budget+1 and len(data)==2
        a,b=[warehouse(json.loads(trajectory[i])) for i in (0,-1)]
        changed={x for x in a.keys()|b.keys() if a[x]!=b[x]}
        item_order = ("源矿 源石粉末 致密源石粉末 蓝铁矿 蓝铁块 蓝铁粉末 致密蓝铁粉末 "
                      "钢块 钢质瓶 钢制零件 荞花种子 荞花 荞花粉末 细磨荞花粉末 "
                      "砂叶种子 砂叶 砂叶粉末 高容谷地电池 精选荞愈胶囊").split()
        changed = sorted(changed,key=item_order.index)
        oracle=dict(steps=budget,state=json.loads(trajectory[-1]),
                    deliveries=[[x,deliveries[-1][x]] for x in collect],
                    drift=[[x,a[x],b[x]] for x in changed])
    assert oracle==meta["report"],(name,oracle,meta["report"])
    print(name,oracle.get("cycle",oracle.get("steps")),oracle["deliveries"],oracle.get("drift",[]),
          "macro",total_macros,"ops",len(lines)-1,"eq(false,true)",meta["eq"],flush=True)
    return total_macros,len(lines)-1,*meta["eq"]
paths=sorted(work.glob("*.v1.json"))
assert len(paths)==16
print("合计 (宏步、指令、不等、相等)",list(map(sum,zip(*(check(p) for p in paths)))))
