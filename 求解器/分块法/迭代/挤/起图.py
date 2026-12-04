from pathlib import Path
from leaf import lean, read

SEEDS = Path.home() / "zmd-work/runs/分块迭代-种分法"
TAGS = {"整线横排": "整线直通", "前后工段": "直线0", "工序纵列": "改下排口01"}


def original(name, source=SEEDS):
    d = source / "甲4-23x24" / name
    plan = read(d / "分法.json")
    f = d / TAGS[name]
    roots = read(f / "结果.json")["见证"]
    sols = {}
    for k, v in roots.items():
        loc = d / v
        file = loc / "exact.json"
        if not file.exists():
            file = loc / "补验/exact.json"
        sols[k] = lean(read(file))
    return plan, sols
