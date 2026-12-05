"""原框纯运输圈在定格下仍断不开时，记录一次加地并重新协商邻口。"""

import argparse
import time
from settings import ROOT, output, read
from repack import stretch
from rescue import solve_geometry


def run(args):
    name = args.name
    base = ROOT / "补接" / name
    prior = read(base / "结论.json")
    if prior["结果"] != "父图纯运输圈未解":
        return
    site = ROOT / "变框改接" / name
    if (site / "结论.json").exists():
        return
    src = base / prior["目录"]
    p = read(src / "提案.json")
    ss = read(src / "待验见证.json")
    output(site / "邻口基准.json", dict(分法=p, 叶见证=ss, 错位端数=0))
    orig = read(ROOT / "分法" / name / "分法.json")
    meta = read(ROOT / "分法" / name / "读图.json")
    source = read(ROOT / "原图" / meta["来源"] / "结果.json")
    changes = list(prior["增加"])
    end = time.monotonic() + args.budget
    for i in range(1, 4):
        nxt, chg = stretch(p, prior["挡叶"][:2])
        if not nxt:
            break
        changes.append(dict(chg, 原因=prior["结果"]))
        p = nxt
        d = site / f"轮-{i:02d}"
        output(d / "提案.json", p)
        s, prior = solve_geometry(
            d,
            p,
            orig,
            meta,
            source,
            changes,
            args,
            min(end, time.monotonic() + 300),
        )
        output(d / "过程.json", prior)
        output(
            site / "结论.json",
            dict(目录=d.name, 框=p["父"]["框"], 增加=changes, **prior),
        )
        if s or time.monotonic() >= end:
            break


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--budget", type=float, default=700)
    ap.set_defaults(rounds=24)
    run(ap.parse_args())
