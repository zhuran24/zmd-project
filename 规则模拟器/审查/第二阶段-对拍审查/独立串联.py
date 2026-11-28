"""Independent geometry, cargo and action generation. Optionally verify LegalBase in a scratch copy."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import random
import shutil
import subprocess
import tempfile

from 独立对拍 import HERE, SIM, MODEL, doc, dump, example, piece, run

SEED = 0xC30A17
N = 128


def layout(i):
    r = random.Random(SEED+i)
    x, y, length = r.randint(5,55), 69, r.randint(2,12)
    # A bottom-edge pickup feeds a gate and machine, with a powered or unpowered sink.
    kinds = [(x-1,y,"仓库取货口","上"),(x,y-1,"物品准入口","上")]
    kinds += [(x,y-k,"传送带","下","上") for k in range(2,length+2)]
    machine_y = y-length-4
    kinds.extend([(x-1,machine_y,"制造","精炼炉","上"),(x,machine_y-1,"传送带","下","上"),
                  (x-1,machine_y-4,"协议储存箱","上"),
                  (x+2+r.randrange(8),machine_y,"供电桩")])
    if i%4 == 0:
        kinds += [(0,0,"传送带","下","右"),(1,0,"传送带","左","下"),
                  (1,1,"传送带","上","左"),(0,1,"传送带","右","上")]
    elif i%4 == 1:
        kinds += [(0,0,"分流器","左"),(1,0,"传送带","左","下")]
    ids = r.sample(range(10_000_000,20_000_000),len(kinds))
    ps = [piece(u,*k) for u,k in zip(ids,kinds)]
    orders = [r.sample(ps,len(ps)) for _ in range(3)]
    return doc("场地",[example(o) for o in orders]), (ids[0],ids[1],ids[2],ids[length+2],ids[length+4])


def segment(i, columns, ids):
    r = random.Random(SEED-i)
    a,b,c = columns
    assert len({dump(s["历史"]) for s in columns}) == 3
    assert all((s["端口"],s["供电"])==(a["端口"],a["供电"]) for s in (b,c))
    outlet,gate,belt,machine,box = ids
    assert a["端口"] == [[[outlet,gate],0]]
    item = r.choice(["源矿","蓝铁矿"])
    policy = {"输入判定都没货时":"每步判两次","传输排在几组之后":[[box,r.randrange(4)]]}
    for k in ["改设定后的计数","离线后的计数"]:
        policy[k] = r.choices(["保留","清空"],k=2)
    state = {"货":[[[belt,["格",0]],[[item,1]]]],"已停":[[[belt,["格",0]],r.randrange(9)]],
             "仓库":[[item,r.randrange(100,200)]]}
    n,m = r.randint(1,35), r.randint(36,75)
    ops = [["设取货指向",outlet,0,item],["设准入口",gate,item,r.randint(1,30),r.randrange(6)],
           ["走",n],["拨开关",[machine],False],["离线",b["历史"]],["走",m-n],
           ["设储存箱模式",box,True],["放货",box,item,r.randint(1,49)],["收货",[box,["格",0]]],
           ["拨开关",[machine],True],["离线",c["历史"]],["走",100-m]]
    return doc("段",[dict(a,状态=state,未定=policy,操作=ops)])


def check(i,output):
    field,ids = layout(i)
    fields,steps = [],[]
    for lean in [False,True]:
        f = run(field,lean)
        assert f.returncode == 0, f.stderr
        fields.append(f.stdout)
        columns = list(map(json.loads,f.stdout.splitlines()))
        d = segment(i,columns,ids)
        trace = run(d,lean)
        if trace.returncode:
            raise RuntimeError(i,trace.stderr.decode())
        steps.append(trace.stdout)
        if not lean:
            (output / f"{i:03}-rust.json").write_text(dump(d))
    assert fields[0] == fields[1] and steps[0] == steps[1], i
    rows = steps[0].count(b"\n")
    assert rows == 109
    (output / f"{i:03}.jsonl").write_bytes(steps[1])
    return [c["历史"] for c in columns], rows


def main():
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)/"sim"
        root.mkdir()
        for name in ["Cargo.toml","Cargo.lock"]:
            shutil.copy(SIM/name,root/name)
        for name in ["src","验收","tests"]:
            shutil.copytree(SIM/name,root/name,ignore=shutil.ignore_patterns("随机输入","__pycache__"))
        out = root/"验收/随机输入/场地/串联"
        out.mkdir(parents=True)
        with ThreadPoolExecutor(5) as pool:
            results = list(pool.map(lambda i:check(i,out),range(N)))
        path = out/"历史.json"
        path.write_text(dump([h for histories,_ in results for h in histories]))
        lines = subprocess.check_output(["lake","env","lean","--run",SIM/"验收/site_legal.lean",path],cwd=MODEL)
        flags = list(map(json.loads,lines.splitlines()))
        assert len(flags)==3*N and flags[::3]==flags[1::3]==flags[2::3]
        (out/"合法.json").write_text(dump(flags[::3]))
        subprocess.run(["cargo","test","--release","--lib","oracle::legal_replay::legal_chain","--",
                        "--exact","--ignored","--nocapture"],cwd=root,check=True)
        print(N,"张，每张 3 个排列、100 步、9 项操作，全等",sum(n for _,n in results),"行。合法",sum(flags[::3]),"张")


if __name__=="__main__":
    main()
