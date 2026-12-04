"""在唯一的放宽项下显式核对所有实桩或一次并块；相同几何另可做独立供电对照。"""

import argparse
import json
import time
from leaf import RUN, output, read, record, translate
from contracts import external_work
from fit import proposals, same
from plans import cuts
from relax import merges, merge_witness
from joint_power import solve_joint
from 诊断 import raw_boxes, without_power


def final_state(root, n):
    b = root / n / "基本"
    row = json.loads((b / "接受.jsonl").read_text().splitlines()[-1])
    f = b / row["目录"]
    return read(f / "分法.json"), read(f / "叶见证.json"), row


def trials(p, ss, mode):
    if mode == "并块" and not any("+" in k for k in p["叶"]):
        for label, t in cuts(p):
            for tag, q in merges(t):
                old = dict(merges(p)).get(tag)
                if old:
                    k = tag.split(" ", 1)[1]
                    if any(not same(p, t, a) for a in set(t["叶"]) - set(q["叶"])):
                        yield tag + " 后 " + label, q, old, merge_witness(p, old, ss)
    else:
        for label, t in cuts(p):
            yield label, t, p, ss


def measure(root, name, mode, seconds, budget):
    p, ss, row = final_state(root, name)
    cross = mode == "跨桩"
    d = root / name / (mode + "联合") / row["目录"]
    d.mkdir(parents=True, exist_ok=True)
    output(
        d / "起图.json", dict(引用基本=row["目录"], 框=p["父"]["框"], 占格=row["占格"])
    )
    # Complete an interrupted batch from the last accepted state; failed probes
    # remain in their own directories and keep their individual domains.
    history = d / "接受.jsonl"
    rnd = 1
    if history.exists():
        last = json.loads(history.read_text().splitlines()[-1])
        where = d / last["目录"]
        p, ss = read(where / "分法.json"), read(where / "叶见证.json")
        rnd = last["轮"] + 1
    end = time.monotonic() + budget
    count = len(list(d.glob("试验-*")))
    while time.monotonic() < end:
        found = False
        for label, t, old, oldss in trials(p, ss, mode):
            if time.monotonic() >= end:
                break
            count += 1
            a = d / f"试验-{count:04d}"
            output(a / "提案.json", t)
            log = dict(
                轮=rnd,
                动作=label,
                宽高=t["父"]["框"][2:],
                目录=a.name,
                类别=mode + "联合",
            )
            skipped = None
            for k, q in t["叶"].items():
                if k in old["叶"] and same(old, t, k):
                    continue
                if raw_boxes(q) == "INFEASIBLE":
                    skipped = dict(结果="裸机身证无解", 挡叶=k)
                    break
                if cross:
                    neg = without_power(root, q, 3)
                    if neg["CP"] == "INFEASIBLE":
                        skipped = dict(
                            结果="即使免桩也证无解", 挡叶=k, 证据=neg["记录"]
                        )
                        break
                else:
                    from leaf import run

                    r, _ = run(root, a / "叶调用.jsonl", k, q, min(3, seconds))
                    if r["状态"] == "证无解":
                        skipped = dict(结果="定边证无解", 挡叶=k, 证据=r["记录"])
                        break
            if skipped:
                record(d / "尝试.jsonl", dict(**log, **skipped))
                continue
            warm = {
                k: translate(s, old["叶"][k]["框"], t["叶"][k]["框"])
                for k, s in oldss.items()
                if k in t["叶"]
            }
            tries = [
                ("原接口内移", proposals(old, t, oldss, "沿旧坐标"), min(35, seconds)),
                ("联合选格", None, seconds),
            ]
            for label2, table, secs in tries:
                if time.monotonic() >= end:
                    break
                out = a / label2
                out.mkdir(exist_ok=True)
                output(out / "提案.json", t)
                if table:
                    output(out / "指定格.json", table)
                candidate, res = solve_joint(
                    t,
                    out,
                    max(0.1, min(secs, end - time.monotonic())),
                    cross,
                    table,
                    warm,
                )
                info = dict(
                    **log,
                    对格=label2,
                    结果=res["结果"],
                    CP=res["CP"],
                    证据=str((out / "联合结果.json").relative_to(root)),
                )
                record(d / "尝试.jsonl", info)
                print(name, mode, rnd, label, label2, res["结果"], flush=True)
                if candidate:
                    dest = str(out.relative_to(d))
                    info.update(
                        目录=dest,
                        占格=res["占格"],
                        实际靠外桩的设备=res["实际靠外桩的设备"],
                    )
                    record(history, info)
                    p, ss = t, candidate
                    rnd += 1
                    found = True
                    break
            if found:
                break
        if not found:
            break
    output(
        d / "停止.json",
        dict(
            末框=p["父"]["框"],
            试验数=count,
            接受数=rnd - 1,
            原因="墙钟预算到" if time.monotonic() >= end else "本次每种几何已试",
        ),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("mode", choices=("跨桩", "并块", "直边"))
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=90)
    ap.add_argument("--budget", type=float, default=1500)
    a = ap.parse_args()
    measure(a.root, a.name, a.mode, a.seconds, a.budget)
