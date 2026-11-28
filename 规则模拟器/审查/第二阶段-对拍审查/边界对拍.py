"""Save the smallest legal field for each representational boundary and record both outcomes."""
import json
from 独立对拍 import HERE, doc, dump, example, piece, run

def main():
    rows = [[[d,n], int(d=="上" and n==1) * 2**64] for d in "上右下左"
            for n in ([1,4,7] if d in "上下" else range(1,8))]
    cases = {
        "坐标":example([piece(0,2**128,0,"供电桩")]),
        "桩号":example([piece(2**128,0,0,"供电桩")]),
        "单位号":example([piece(2**64,0,0,"物品准入口","上")]),
        "桥末号":example([piece(2**64-3,0,0,"桥接器","上")]),
        "排序号":example([piece(0,0,0,"协议核心","上下")],rows),
    }
    for label, ex in cases.items():
        data = doc("场地",[ex])
        (HERE/"复现"/(label+".json")).write_text(dump(data)+"\n")
        rust,lean = (run(data,side) for side in (False,True))
        assert rust.returncode!=0 and not rust.stdout and lean.returncode==0
        print(label,rust.returncode,rust.stderr.decode().strip(),lean.stdout.decode().strip())

if __name__=="__main__":
    main()
