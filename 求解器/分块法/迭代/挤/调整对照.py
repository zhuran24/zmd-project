"""从终局已经过零步的等面积邻域继续试一刀，在两种供电规矩下做配对复验。"""

import argparse
import json
import time
from leaf import RUN, key, output, read, record, translate
from contracts import external_work
from fit import same, proposals
from plans import cuts
from joint_power import solve_joint
from 联合对照 import final_state
from 诊断 import raw_boxes, without_power


def measure(root, name, budget, sec):
    p, _, last = final_state(root, name)
    base = root / name / "基本"
    d = root / name / "跨桩调整" / last["目录"]
    candidates = []
    seen = set()
    for row in map(json.loads, (base / "尝试.jsonl").read_text().splitlines()):
        if (
            row["轮"] != last["轮"] + 1
            or row["类别"] != "等面积调整"
            or row["结果"] != "零步通过"
        ):
            continue
        loc = base / row["目录"]
        trial = read(loc / "分法.json")
        sig = key(trial)
        if sig not in seen:
            candidates.append((row, loc, trial))
            seen.add(sig)
    # First sample distinct adjustments; unchanged impossible leaves reject a trial cheaply.
    candidates.sort(
        key=lambda c: (
            "移" not in c[0]["动作"] and "挪" not in c[0]["动作"],
            c[0]["目录"],
        )
    )
    end = time.monotonic() + budget
    count = 0
    accepted = None
    for row, loc, trial in candidates:
        ss = read(loc / "叶见证.json")
        for label, t in cuts(trial):
            if time.monotonic() >= end:
                break
            count += 1
            out = d / f"试验-{count:04d}"
            output(out / "提案.json", t)
            meta = dict(
                轮=1,
                类别="跨桩调整后缩框",
                动作=row["动作"] + " 后 " + label,
                宽高=t["父"]["框"][2:],
                目录=out.name,
                零步等面积前态=row["目录"],
            )
            for k, q in t["叶"].items():
                if same(trial, t, k):
                    continue
                if raw_boxes(q) == "INFEASIBLE":
                    record(d / "尝试.jsonl", dict(**meta, 结果="裸机身证无解", 挡叶=k))
                    break
                v = without_power(root, q, 3)
                if v["CP"] == "INFEASIBLE":
                    record(
                        d / "尝试.jsonl",
                        dict(**meta, 结果="免桩仍证无解", 挡叶=k, 证据=v["记录"]),
                    )
                    break
            else:
                warm = {
                    k: translate(s, trial["叶"][k]["框"], t["叶"][k]["框"])
                    for k, s in ss.items()
                }
                for fixed in (True, False):
                    if time.monotonic() >= end:
                        break
                    table = proposals(trial, t, ss, "沿旧坐标") if fixed else None
                    part = "沿旧格" if fixed else "自由对格"
                    target = out / part
                    target.mkdir(exist_ok=True)
                    sol, r = solve_joint(
                        t,
                        target,
                        min(15 if fixed else sec, max(0.1, end - time.monotonic())),
                        True,
                        table,
                        warm,
                    )
                    rec = dict(**meta, 结果=r["结果"], 对格=part, CP=r["CP"])
                    record(d / "尝试.jsonl", rec)
                    if sol:
                        rec.update(
                            目录=str(target.relative_to(d)),
                            占格=r["占格"],
                            实际靠外桩的设备=r["实际靠外桩的设备"],
                        )
                        record(d / "接受.jsonl", rec)
                        accepted = t, sol
                        # Exactly the same geometry and material assignment with local power.
                        control = out / "本块供电对照"
                        control.mkdir(exist_ok=True)
                        _, cr = solve_joint(t, control, sec, False, previous=warm)
                        output(
                            out / "配对.json",
                            dict(跨桩=r["结果"], 本块供电=cr["结果"], CP=cr["CP"]),
                        )
                        print(name, rec["动作"], rec["宽高"], cr["结果"], flush=True)
                        break
            if accepted:
                break
        if accepted or time.monotonic() >= end:
            break
    if accepted:
        p, ss = accepted
        rnd = 2
        while time.monotonic() < end:
            got = False
            for label, t in cuts(p):
                if time.monotonic() >= end:
                    break
                count += 1
                out = d / f"试验-{count:04d}"
                output(out / "提案.json", t)
                sol, r = solve_joint(
                    t,
                    out,
                    min(sec, max(0.1, end - time.monotonic())),
                    True,
                    previous=ss,
                )
                rec = dict(
                    轮=rnd,
                    类别="跨桩续挤",
                    动作=label,
                    宽高=t["父"]["框"][2:],
                    目录=out.name,
                    结果=r["结果"],
                )
                if sol:
                    rec.update(占格=r["占格"], 实际靠外桩的设备=r["实际靠外桩的设备"])
                    record(d / "接受.jsonl", rec)
                    p, ss = t, sol
                    rnd += 1
                    got = True
                record(d / "尝试.jsonl", rec)
                if got:
                    break
            if not got:
                break
    output(
        d / "停止.json",
        dict(
            末框=p["父"]["框"],
            试验数=count,
            等面积候选=len(candidates),
            原因="墙钟预算到" if time.monotonic() >= end else "本批邻域已试",
        ),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=50)
    ap.add_argument("--budget", type=float, default=900)
    a = ap.parse_args()
    measure(a.root, a.name, a.budget, a.seconds)
