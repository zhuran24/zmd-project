"""从一级原始账重放失败区，独立证投影后将有向尺寸与库存割回传。"""

import argparse
from base import RUN, read, write
from hierarchy import run, region, projection
from contracts import shape_counts


def replay(case, index):
    mode, m, cap, workers, reserve = case.split("-")
    m, cap, workers, reserve = map(int, (m, cap, workers, reserve))
    k = [40 // m + int(i < 40 % m) for i in range(m)]
    source = RUN / "无均分起点" / case / "轮1"
    macro = read(source / "大区.json")
    ports = read(source / "外边段.json")
    row = macro["块"][index]
    q = row["合同"]
    plan, test = region((row, ports[index], k[index], cap, mode, 10, 317, reserve, []))
    proof = projection(q, k[index], cap, mode)
    if (
        plan
        or test["joint"]["status"] != "INFEASIBLE"
        or proof["status"] != "INFEASIBLE"
    ):
        raise ValueError("重放未产生可提升的尺寸/规格否证")
    size = q["框"][2:]
    cuts = [
        dict(
            i=i,
            shapes=shape_counts(q),
            size=size,
            oriented=True,
            reason="同拓扑尺寸/机型投影",
        )
        for i, n in enumerate(k)
        if n == k[index]
    ]
    write(
        RUN / "无均分起点" / "复核.json",
        dict(case=case, i=index, size=size, full=test, projection=proof, cuts=cuts),
    )
    run(
        m,
        cap,
        mode,
        workers,
        3,
        RUN / "投影实割" / case,
        12,
        10,
        reserve,
        wide=True,
        initial_cuts=cuts,
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("case")
    ap.add_argument("index", type=int)
    a = ap.parse_args()
    if "/" in a.case:
        ap.error("单案名")
    replay(a.case, a.index)
