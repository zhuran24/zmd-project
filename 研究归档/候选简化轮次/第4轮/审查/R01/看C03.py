
import sys, json; sys.path.insert(0,"~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/审查/R01"); import importlib.util
spec=importlib.util.spec_from_file_location("x","~/zmd-work/runs/规则推导与四端排雷-20270101/01-规则推导流水线/审查/R01/撞C03.py"); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
NAME={"分流器":"分","汇流器":"汇","桥接器":"＋","物品准入口":"准","供电桩":"桩","仓库取货口":"取","协议核心":"核","协议储存箱":"箱"}
def glyph(k): return dict(zip("上右下左","↑→↓←"))[k[2]] if k[0]=="传送带" else NAME.get(k[0]) or k[1][0]
def pic(rows,dead):
    n=m.网(rows); xs=[c[0] for c in n.at]; ys=[c[1] for c in n.at]; X0,X1,Y0,Y1=min(xs),max(xs),min(ys),max(ys); far=[c for c in n.at if c[1]>=Y0+30]
    for y in range(Y0,min(Y1,Y0+30)+1):
        s=""
        for x in range(X0,min(X1,X0+28)+1):
            i=n.at.get((x,y)); c="·" if i is None else glyph(rows[i]["种类"]); c=c if ord(c)>0x2e80 else c+" "; s+=(" "+c) if i not in dead else "*"+c
        print("%3d"%y,s)
    return n
def show(seed,steps=2000):
    rows,dead,gate,start,info=m.make(seed); print("种子",seed,info[0]); n=pic(rows,dead)
    for i in sorted(dead): print("  删",rows[i]["种类"],rows[i]["位置"], "来自",[ (rows[a[0]]["种类"],rows[a[0]]["位置"]) for a,b in n.ch if b[0]==i],"去往",[(rows[b[0]]["种类"],rows[b[0]]["位置"]) for a,b in n.ch if a[0]==i])
    print("  判",m.judge(n,dead,lambda i:i in gate)); r=m.one((seed,steps)); o=r[1]; print("  ",{k:v for k,v in o.items() if k!="动作"}); print("   动作",[x[:2]+([] if x[1]=="离线" else x[2:]) for x in o.get("动作",[])])
if __name__=="__main__": [show(int(s)) for s in sys.argv[1:]]
