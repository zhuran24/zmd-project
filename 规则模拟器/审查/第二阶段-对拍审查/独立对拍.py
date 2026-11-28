"""Run from anywhere. SIM_BIN can select a clean build of the reviewed simulator."""
import json
import os
import random
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIM = Path(os.environ.get("SIM_ROOT", HERE.parents[1])).resolve()
MODEL = SIM.parent / "规则模型"
BIN = Path(os.environ.get("SIM_BIN", SIM / "target/release/endfield-sim")).resolve()
SEED = 97213781
DIRS = "上右下左"


def dump(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def doc(key, rows):
    return {"版本": 1, key: rows}


def run(data, lean):
    with tempfile.NamedTemporaryFile(suffix=".json") as f:
        f.write(dump(data).encode())
        f.flush()
        cmd = ["lake", "exe", "对拍"] if lean else [BIN]
        return subprocess.run([*cmd, f.name], cwd=MODEL, capture_output=True)


def compare(label, data, key="场地"):
    results = [run(data, side) for side in (False, True)]
    for p in results:
        if p.returncode:
            raise RuntimeError(label, p.returncode, p.stderr.decode())
    a, b = (p.stdout.splitlines(keepends=True) for p in results)
    if a != b:
        (HERE / (label + ".json")).write_text(dump(data))
        raise AssertionError(label)
    if key == "场地":
        assert len(a) == len(data[key])
    return a


def piece(u, i, j, *kind):
    return {"号": u, "位置": [i, j], "种类": kind}


def example(ps, ranks=()):
    return {"摆件": ps, "核心先后": ranks}


def generated(mode, count):
    cmd = [sys.executable, "-B", MODEL / "对拍/生成场地.py", "--模式", mode,
           "--场地数", str(count), "--种子", str(SEED), "--排列数", "4"]
    rows = json.loads(subprocess.check_output(cmd))["场地"]
    assert len(rows) == count * 5
    def batch(offset):
        out = compare(f"{mode}-{offset}", doc("场地", rows[offset:offset+50]))
        for k in range(0, len(out), 5):
            a, b, c, d, e = map(json.loads, out[k:k+5])
            assert e == "拒绝"
            assert all((p["端口"], p["供电"]) == (a["端口"], a["供电"]) for p in [b,c,d])
        return len(out)
    with ThreadPoolExecutor(5) as pool:
        total = sum(pool.map(batch, range(0, len(rows), 50)))
    print(mode, count, "张", total, "行全等", flush=True)


def stress():
    rng = random.Random(SEED)
    # 196 5x5 footprints tile all 4900 cells, including the four corner cells.
    yield "全场", [piece(x*70+y,x,y,"制造","种植机",rng.choice(DIRS))
                    for x in range(0,70,5) for y in range(0,70,5)], []
    path = [(x,y) for y in range(15) for x in (range(70) if y%2 == 0 else reversed(range(70)))]
    def facing(a,b):
        return {(0,1):"下",(0,-1):"上",(1,0):"右",(-1,0):"左"}[(b[0]-a[0],b[1]-a[1])]
    belts = [piece(k,*p,"传送带",facing(p,path[k-1]) if k else "左",
                   facing(p,path[k+1]) if k+1<len(path) else "右") for k,p in enumerate(path)]
    belts[0] = piece(0,*path[0],"物品准入口","右")
    belts[-1] = piece(len(path)-1,*path[-1],"物品准入口","右")
    yield "蛇形", belts, []
    yield "桥阵", [piece(2**64-4*(k+1),k%10,k//10,"桥接器",rng.choice(DIRS))
                  for k in range(100)], []
    edges = [(0,0,"右"),(67,0,"下"),(69,67,"左"),(0,69,"上")]
    yield "四角", [piece(k,*e[:2],"仓库取货口",e[2]) for k,e in enumerate(edges)] + [
        piece(4,1,1,"物品准入口","右"),piece(5,68,1,"物品准入口","下"),
        piece(6,68,68,"物品准入口","左"),piece(7,1,68,"物品准入口","上")], []
    for axis in ("上下","左右"):
        ps = [piece(1,30,30,"协议核心",axis)]
        ranks = []
        for k,d in enumerate(DIRS):
            for off in ([1,4,7] if d in axis else range(1,8)):
                x,y = [(30+off,29),(39,30+off),(30+off,39),(29,30+off)][k]
                ps.append(piece(len(ps)+1,x,y,"物品准入口",d if d in axis else DIRS[(k+2)%4]))
                ranks.append([[d,off],rng.randrange(3)])
        yield "满核"+axis, ps, ranks


def special():
    def check(case):
        label, ps, ranks = case
        r = random.Random(SEED)
        orders = [r.sample(ps,len(ps)) for _ in range(3)]
        if label == "蛇形":
            middle = ps[len(ps)//2]
            orders[-1].remove(middle)
            orders[-1].append(middle)
        if label.startswith("满核"):
            orders[-1] = ps[1:] + ps[:1]
        rows = compare(label,doc("场地",[example(p,ranks) for p in orders]))
        assert all(isinstance(json.loads(row),dict) for row in rows)
        if label == "蛇形":
            assert json.loads(rows[-1])["历史"][-2:] == [
                ["重接",[0,1]], ["重接",[len(ps)-2,len(ps)-1]]]
        if label.startswith("满核"):
            assert all(len(json.loads(row)["端口"])==6 for row in rows)
            assert sum(e[0]=="接通" for e in json.loads(rows[-1])["历史"])==20
        print(label, len(ps), len(rows),"行全等",flush=True)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(check,stress()))


if __name__ == "__main__":
    if "特殊" in sys.argv: special()
    if "随机" in sys.argv:
        generated("密铺",1500)
        generated("模板",240)
