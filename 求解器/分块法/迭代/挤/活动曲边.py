"""一次只放开两叶的矩形约束，保留逐叶供电、流量、邻居和接收落带规则。"""

import argparse
import time
from leaf import RUN, output, record, translate
from contracts import external_work
from plans import cuts
from fit import same
from relax import merges, merge_witness
from territory import territory
from 借格 import check
from joint_power import solve_joint
from 联合对照 import final_state
from 诊断 import raw_boxes


def measure(root, name, seconds, budget):
    p, ss, row = final_state(root, name)
    dest = root / name / "曲边联合" / row["目录"]
    dest.mkdir(parents=True, exist_ok=True)
    output(dest / "起图.json", dict(基本末图=row["目录"], 占格=row["占格"]))
    locked = None
    count = 0
    rnd = 1
    end = time.monotonic() + budget
    while time.monotonic() < end:
        ok = False
        jobs = []
        for label, new in cuts(p):
            for tag, t in merges(new):
                k = tag.split(" ", 1)[1]
                if locked and k != locked:
                    continue
                if not locked and not any(
                    not same(p, new, a) for a in set(new["叶"]) - set(t["叶"])
                ):
                    continue
                old = dict(merges(p)).get(tag)
                if old:
                    jobs.append((label, new, k, t, old))
        # Try first the pairs that are known to assemble after the partition is removed.
        order = set()
        h = root / name / "并块联合" / row["目录"] / "接受.jsonl"
        if h.exists():
            import json

            for l in h.read_text().splitlines():
                order.add(json.loads(l)["动作"])
        jobs.sort(key=lambda z: ("并块 " + z[2] + " 后 " + z[0]) not in order)
        for label, new, k, t, old in jobs:
            if time.monotonic() >= end:
                break
            count += 1
            d = dest / f"试验-{count:04d}"
            output(d / "原叶.json", new)
            output(d / "提案.json", t)
            meta = dict(
                轮=rnd,
                动作=label,
                对叶=k,
                宽高=t["父"]["框"][2:],
                目录=d.name,
                类别="活动曲边",
            )
            blocked = None
            for a, q in t["叶"].items():
                if a == k or same(old, t, a):
                    continue
                from leaf import run

                r, _ = run(root, d / "叶调用.jsonl", a, q, 3)
                if r["状态"] == "证无解":
                    blocked = dict(结果="另叶定边证无解", 挡叶=a, 证据=r["记录"])
                    break
            if blocked:
                record(dest / "尝试.jsonl", dict(**meta, **blocked))
                continue
            if raw_boxes(t["叶"][k]) == "INFEASIBLE":
                record(dest / "尝试.jsonl", dict(**meta, 结果="合并范围裸机身证无解"))
                continue
            v, members = territory(new, t, k, 0, 0, 0)
            q = t["叶"][k]
            radius = q["框"][2 + v["轴"]]
            vv = dict(v, 曲线活动范围=radius)
            output(d / "分区合同.json", vv)
            prior = ss if locked else merge_witness(p, old, ss)
            warm = {
                a: translate(s, old["叶"][a]["框"], t["叶"][a]["框"])
                for a, s in prior.items()
            }
            sol, res = solve_joint(
                t,
                d,
                min(seconds, max(0.1, end - time.monotonic())),
                False,
                previous=warm,
                territories={k: vv},
            )
            record(dest / "尝试.jsonl", dict(**meta, 结果=res["结果"], CP=res["CP"]))
            print(name, rnd, label, k, res["结果"], flush=True)
            if not sol:
                continue
            geometry = dict(v, 曲线=res["曲线"][k])
            output(d / "实际分区.json", geometry)
            pins, bins = check(d, new, t, k, geometry, members, sol)
            record(
                dest / "接受.jsonl",
                dict(
                    **meta,
                    占格=res["占格"],
                    分叶=bins,
                    内部定口=pins,
                    曲线=geometry["曲线"],
                ),
            )
            p, ss = new, sol
            locked = k
            rnd += 1
            ok = True
            break
        if not ok:
            break
    output(
        dest / "停止.json",
        dict(
            末框=p["父"]["框"],
            试验数=count,
            接受数=rnd - 1,
            原因="墙钟预算到" if time.monotonic() >= end else "各相邻矩形对已试",
        ),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=80)
    ap.add_argument("--budget", type=float, default=1800)
    a = ap.parse_args()
    measure(a.root, a.name, a.seconds, a.budget)
