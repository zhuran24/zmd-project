"""直接缩线仍有未判时，把上轮各叶实口作为下一轮相邻协商的起点。"""

from types import SimpleNamespace
from settings import output
from common import SIDES, step
from fit import pin_rows
from warm import warm_solution
from rescue import solve_geometry


def align_after_cut(d, old, ss, p, seconds, end):
    pieces, routes = [], []
    hints = {"原位建议": {}, "机器归属": {}, "逐线": []}
    for k, witness in ss.items():
        hints["原位建议"][k] = witness["实际格位"]
        init = warm_solution(p["叶"][k], old["叶"][k], witness)
        assert init is not None
        pieces.extend(init["施工清单"]["施工"])
        routes.extend(init["线路"])
        for u in init["施工清单"]["施工"]:
            if u["种类"][0] == "制造":
                hints["机器归属"][u["名"]] = k
        for nb, r in pin_rows(old, k, witness):
            if r["向"] == "出" and nb in ss:
                c = r["位置"]
                n = step(c, SIDES.index(r["边"]))
                hints["逐线"].append(dict(货=r["货"], 接口=[[k, nb, c, n]]))
    src = dict(施工清单=dict(施工=pieces), 线路=routes)
    output(d.parent / "邻口基准.json", dict(分法=old, 叶见证=ss, 错位端数=0))
    output(d / "提案.json", p)
    return solve_geometry(
        d,
        p,
        old,
        hints,
        src,
        [],
        SimpleNamespace(seconds=seconds, rounds=12),
        end,
    )
