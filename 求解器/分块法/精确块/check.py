"""Check an isolated transport cycle sharing two real bridge crossings."""

import sys

sys.dont_write_bytecode = True
from config import RUN, read, output, validate, LOWER
from model import Block, cp
from exact import decode, solve
from certify import certify
from common import direction
from time import monotonic


def shared_cycle():
    p = {
        "版本": 1,
        "框": [22, 22, 5, 5],
        "规格": {},
        "过界带": [
            {"边": side, "向": io, "货": "钢块", "格": 2, "速": 20}
            for side, io in [("左", "进"), ("右", "出")]
        ],
    }
    validate(p)
    for order in [False, True]:
        folder = RUN / ("强制环次序" if order else "强制环删圈")
        folder.mkdir(parents=True, exist_ok=True)
        output(folder / "problem.json", p)
        t = monotonic()
        b = Block(p, order)
        ring = [(1, 1), (2, 1), (3, 1), (3, 2), (3, 3), (2, 3), (1, 3), (1, 2), (1, 1)]
        main = [(i, 2) for i in range(5)]
        for path in (ring, main):
            for a, c in zip(path, path[1:]):
                b.m.add(b.arc[(a[0] + 22, a[1] + 22), direction(a, c)] == 1)
        s = cp.CpSolver()
        s.parameters.num_workers = 8
        s.parameters.max_time_in_seconds = 600
        build = monotonic() - t
        t = monotonic()
        status = s.solve(b.m)
        row = dict(
            CP=s.status_name(status),
            求解秒=monotonic() - t,
            建模秒=build,
            变量数=len(b.m.proto.variables),
            约束数=len(b.m.proto.constraints),
        )
        if order:
            assert status == cp.INFEASIBLE
        else:
            assert status == cp.OPTIMAL
            bodies, nets, removed = decode(b, s)
            assert removed >= 8 and len(nets) == 1
            row.update(certify(p, False, bodies, nets, folder, 60, 17))
            row["删除运输轴数"] = removed
            assert row["静态检查"]["桥接器数"] == 0
        output(folder / "check.json", row)
        print(folder.name, row["CP"])


def fixtures():
    facilities = {
        "版本": 1,
        "框": [0, 20, 18, 18],
        "规格": {},
        "核心": {
            "位置": [3, 23],
            "出矿": [{"矿": "源矿", "数": 1}],
            "收货": [{"货": "高容谷地电池", "速": 4, "数": 1}],
        },
        "墙口": [{"起": 2, "边": "左", "数": 1, "矿": "蓝铁矿"}],
        "成品箱": [{"收货": [{"货": "精选荞愈胶囊", "数": 1, "速": 3}]}],
        "过界带": [
            {"边": "上", "向": "出", "货": "蓝铁矿", "速": 20},
            {"边": "右", "向": "出", "货": "源矿", "速": 20},
            {"边": "下", "向": "进", "货": "精选荞愈胶囊", "速": 3},
            {"边": "上", "格": 7, "向": "进", "货": "高容谷地电池", "速": 4},
        ],
        "空地": [12, 30],
    }
    output(RUN / "设施验证/problem.json", facilities)
    for f, name in [
        (RUN / "设施验证/problem.json", "设施验证"),
        (LOWER / "测试/半圈砂叶.json", "半圈验证"),
    ]:
        folder = RUN / name
        folder.mkdir(parents=True, exist_ok=True)
        output(folder / "problem.json", read(f))
        result = solve(read(f), folder, 600, False)
        assert result["状态"] == "摆出" and result["静态检查"]["通过"]
        print(name, result["状态"])


if __name__ == "__main__":
    shared_cycle()
    fixtures()
