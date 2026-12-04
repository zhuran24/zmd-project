"""核对 H1、过线数、可撤回门槛，以及自由见证投到邻格后的正式拼图。"""

import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from align import Align, pin, with_pins
from assemble import join
from audit import audit_plan
from contracts import cases, external_work, normalized, output, read
from guide import features, Guide, THRESHOLDS
from master import Master, cp
from run import GuidedLoop
from types import SimpleNamespace


def model_check(p, plan, h2):
    """钉住各子合同，求仓内主模型；H1 最好档由合同的独立计数给出。"""
    rects = [tuple(q["框"]) for q in plan]
    m = Master(p, rects, False, 10, slot_policy="packed")
    obj = Guide(m, "U3", h2)
    for i, q in enumerate(plan):
        m.m.add(m.match(i, q, False) == 1)
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = 10
    s = solver.solve(m.m)
    fs = [features(q) for q in plan]

    def count(q):
        return sum(r["向"] == "进" for r in q["过界带"])

    seams = sum(map(count, plan)) - count(p)
    if h2:
        from contracts import shape_counts

        def allowed(q):
            w, h = q["框"][2:]
            for a in range(1, 7):
                for b in range(1, 7):
                    n3, n5, n64 = shape_counts(q)
                    req = (n3 + len(q.get("成品箱", []))) * (3 // a) * (3 // b) + n5 * (
                        5 // a
                    ) * (5 // b)
                    req += n64 * min((6 // a) * (4 // b), (4 // a) * (6 // b))
                    req += bool(q["规格"] or q.get("成品箱")) * (2 // a) * (2 // b)
                    if req > (w // a) * (h // b):
                        return False
            return True

        if not all(map(allowed, plan)):
            assert s == cp.INFEASIBLE
            return {"H2": "排除"}
    assert s == cp.OPTIMAL, solver.status_name(s)
    expected = [
        int(all(100 * slack >= t * body for body, slack, _ in fs if body))
        for t in THRESHOLDS
    ]
    assert [solver.value(v) for v in obj.rungs] == expected
    assert solver.value(obj.seams) == seams
    return dict(档数=sum(expected), 条数=seams, 子块=len(plan))


def corridor(dest):
    # 一条转向带跨两个接缝。错开的自由口要由对侧照着重摆。
    label = dict(货="蓝铁矿", 速=20)
    p = dict(
        版本=1,
        框=[25, 25, 6, 3],
        规格={},
        过界带=[
            dict(label, 边="左", 向="进", 格=1),
            dict(label, 边="右", 向="出", 格=2),
        ],
    )
    plan = [
        dict(
            p,
            框=[25 + 2 * i, 25, 2, 3],
            过界带=[
                dict(label, 边="左", 向="进", 格=(1, 0, 0)[i]),
                dict(label, 边="右", 向="出", 格=(0, 0, 2)[i]),
            ],
        )
        for i in range(3)
    ]
    audit_plan(p, plan, False)
    a = SimpleNamespace(
        policy="measured",
        seconds=45,
        phase_cap=8,
        workers=1,
        budget=40,
        slots="packed",
        proof_seconds=0,
        fast_seconds=0,
        seed=1,
    )
    opt = SimpleNamespace(guide="U0", coord="C1", h2=False, align_tries=4)
    e = GuidedLoop(a, dest, opt)
    align = Align(e, p, plan, 0, 0, 1, 45)
    res = align.run()
    assert all(r["状态"] == "摆出" for r in res)
    assert audit_plan(p, plan, False) == 2
    s = join(p, plan, [r["解"] for r in res], dest)
    output(dest / "协商定格.json", plan)
    return dict(过零步=True, 公共边=2, 外口=[pin(r) for r in s["实际格位"]])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    ap.add_argument("old", type=Path, help="旧按内容复测的目录")
    a = ap.parse_args()
    d = external_work(a.work)
    d.mkdir(parents=True, exist_ok=False)
    checks = []
    for name in ("甲4-23x24", "乙26x36", "甲3-17x17"):
        for fn in sorted((a.old / name / "节点" / "1").glob("*/分法.json"))[:3]:
            parent, plan = read(fn.parent.parent / "父题.json"), read(fn)
            for h2 in (False, True):
                checks.append(
                    dict(
                        题=name,
                        轮=fn.parent.name,
                        H2=h2,
                        结果=model_check(parent, plan, h2),
                    )
                )
    historical = []
    for case, turn in (
        ("按内容复测/甲4-19x18", 11),
        ("甲16方快证闭环", 10),
        ("第一批/甲3-16x16", 2),
    ):
        folder = a.old.parent / case / "节点/1"
        p = read(folder / "父题.json")
        plan = read(folder / str(turn) / "分法.json")
        off, on = model_check(p, plan, False), model_check(p, plan, True)
        assert on == {"H2": "排除"}
        historical.append(dict(批=case, 轮=turn, 关=off, 开=on))
    output(
        d / "核对.json",
        dict(逐合同=checks, 旧H2反例=historical, 逐邻=corridor(d / "走廊")),
    )


if __name__ == "__main__":
    main()
