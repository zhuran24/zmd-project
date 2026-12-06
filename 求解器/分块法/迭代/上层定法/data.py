"""沿用标准规格与子合同格式。运行数据与源码分离。"""

import sys
from pathlib import Path
from collections import Counter

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from contracts import cases, SPECS, SHAPE, SIZES3, SIDES, loads, demand_rows, validate_contract
from geometry_master import pack

RUN = Path.home() / "zmd-work/runs/分块迭代-上层定法"


def problem(width):
    p = dict(cases())["丙70x70" if width == 70 else "乙26x36"].copy()
    p["框"] = [0, 0, width, p["框"][3]]
    return p


def walls(p):
    for row in p.get("墙口", []):
        for j in range(row["数"]):
            yield row["边"], row["起"] + 3 * j, row["矿"]


def recipes(p):
    ins, outs = {}, {}
    for name in p["规格"]:
        ins[name] = Counter(loads(SPECS[name]["进货"]))
        outs[name] = Counter(loads(SPECS[name]["出货"]))
    return ins, outs
