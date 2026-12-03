import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOWER = HERE.parent / "下层"
RUN = Path(os.environ.get("EXACT_RUN", Path.home() / "zmd-work/runs/精确块")).resolve()
sys.dont_write_bytecode = True
sys.path.insert(0, str(LOWER / "src"))
from problem import validate
from common import SPECS, SIZES, output, read


def external_work(path):
    path = Path(path).resolve()
    if path.is_relative_to(HERE.parents[2]):
        raise ValueError("运行目录必须在仓库外")
    return path


external_work(RUN)


def problem_cases():
    for family, count in [
        ("植物", 1),
        ("植物", 2),
        *(("炼钢", k) for k in range(1, 5)),
    ]:
        if family == "植物":
            specs = {"砂叶满载采种": 1, "砂叶整圈种植": 2, "砂叶满载粉碎": 1}
            lanes = [("右", "砂叶粉末", "出")] * 3
        else:
            specs = {"炼蓝铁块": 2, "碎蓝铁块": 2, "研致密蓝铁": 1, "炼钢块": 1}
            lanes = [("左", "蓝铁矿", "进")] * 2 + [
                ("上", "砂叶粉末", "进"),
                ("右", "钢块", "出"),
            ]
        specs = {k: v * count for k, v in specs.items()}
        area = 0
        for k, v in specs.items():
            w, h = SIZES[SPECS[k]["机型"]]
            area += v * w * h
        for ratio in (2.0, 1.6, 1.4, 1.25, 1.1):
            w = round((area * ratio) ** 0.5)
            h = round(area * ratio / w)
            p = {
                "版本": 1,
                "框": [(70 - w) // 2, (70 - h) // 2, w, h],
                "规格": specs,
                "过界带": [
                    {"边": s, "货": i, "向": d, "速": 20} for s, i, d in lanes * count
                ],
            }
            validate(p)
            yield f"{family}{count}-{ratio}", p
