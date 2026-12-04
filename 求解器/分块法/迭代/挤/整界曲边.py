"""让同一条长公界的多个矩形对一起折弯。每段两端固定，各叶的归属和邻接合同可独立核对。"""

import argparse
import time
from collections import defaultdict
from leaf import RUN, output, read, record
from contracts import external_work
from fit import same
from plans import cuts
from relax import merges, merge_witness
from territory import regions, territory
from 联合对照 import final_state
from joint_power import solve_joint
from 借格 import check


def groups(p):
    by = defaultdict(list)
    for tag, t in merges(p):
        k = tag.split(" ", 1)[1]
        v, members = territory(p, t, k, 0, 0, 0)
        axis = v["轴"]
        coord = t["叶"][k]["框"][axis] + v["分割"]
        by[axis, coord].append((tag, members))
    return [
        tuple(tag for tag, mm in sorted(ls))
        for ls in by.values()
        if len(ls) > 1 and len({k for tag, mm in ls for k in mm}) == 2 * len(ls)
    ]


def grouped(p, tags, ss=None):
    for tag in tags:
        t = dict(merges(p))[tag]
        if ss is not None:
            ss = merge_witness(p, t, ss)
        p = t
    return p, ss


def measure(root, name, sec, budget, prep):
    p, ss, last = final_state(root, name)
    dest = root / name / "整界曲边" / last["目录"] / (prep or "原态")
    if prep:
        d = root / name / "基本" / prep
        row = read(d / "过程.json")
        assert (
            row["类别"] == "等面积调整"
            and row["结果"] == "零步通过"
            and row["轮"] == last["轮"] + 1
        )
        p, ss = read(d / "分法.json"), read(d / "叶见证.json")
    parent = p
    locked = None
    roundno = 1
    idx = 0
    end = time.monotonic() + budget
    while time.monotonic() < end:
        moved = False
        for label, new in cuts(p):
            if time.monotonic() >= end:
                break
            single = dict(merges(new))
            for tags in ([locked] if locked else groups(new)):
                if time.monotonic() >= end:
                    break
                if not all(tag in single for tag in tags):
                    continue
                idx += 1
                out = dest / f"试验-{idx:04d}"
                t, _ = grouped(new, tags)
                output(out / "提案.json", t)
                output(out / "原叶.json", new)
                meta = dict(
                    轮=roundno,
                    类别="整界曲边",
                    动作=label,
                    宽高=t["父"]["框"][2:],
                    目录=out.name,
                    矩形对=tags,
                    前置调整=prep,
                )
                fail = None
                for k, q in t["叶"].items():
                    if "+" in k or same(p, t, k):
                        continue
                    from leaf import run

                    r, _ = run(root, out / "叶调用.jsonl", k, q, 4)
                    if r["状态"] == "证无解":
                        fail = dict(挡叶=k, 证据=r["记录"])
                        break
                if fail:
                    record(
                        dest / "尝试.jsonl", dict(**meta, 结果="另叶定边证无解", **fail)
                    )
                    continue
                conditions = {}
                members = {}
                for tag in tags:
                    k = tag.split(" ", 1)[1]
                    v, mm = territory(new, single[tag], k, 0, 0, 0)
                    members[k] = mm
                    conditions[k] = dict(
                        v, 曲线活动范围=t["叶"][k]["框"][2 + v["轴"]], 固定两端=True
                    )
                previous = ss if locked else grouped(p, tags, ss)[1]
                output(out / "多段合同.json", conditions)
                sol, res = solve_joint(
                    t,
                    out,
                    min(sec, max(0.1, end - time.monotonic())),
                    False,
                    previous=previous,
                    territories=conditions,
                )
                meta["结果"] = res["结果"]
                record(dest / "尝试.jsonl", meta)
                print(name, prep, label, tags, res["结果"], flush=True)
                if not sol:
                    continue
                assigned = {}
                actual = {}
                for k, v in conditions.items():
                    f = t["叶"][k]["框"]
                    geo = dict(v, 曲线=res["曲线"][k])
                    actual[k] = geo
                    assigned.update(
                        {c: members[k][j] for c, j in regions(*f[:2], geo).items()}
                    )
                pins = {}
                for k, v in actual.items():
                    pins[k], bins = check(out, new, t, k, v, members[k], sol, assigned)
                output(out / "多段实界.json", dict(分区=actual, 内部定口=pins))
                record(
                    dest / "接受.jsonl", dict(**meta, 占格=res["占格"], 原分叶用地=bins)
                )
                p, ss = new, sol
                locked = tags
                roundno += 1
                moved = True
                break
            if moved:
                break
        if not moved:
            break
    output(
        dest / "停止.json",
        dict(
            末框=p["父"]["框"],
            试验数=idx,
            接受数=roundno - 1,
            原因="预算到" if time.monotonic() >= end else "同线配对均已试",
        ),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--prep")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=110)
    ap.add_argument("--budget", type=float, default=900)
    a = ap.parse_args()
    measure(a.root, a.name, a.seconds, a.budget, a.prep)
