"""两叶并块终局。先由小叶给格，再用大叶已搜到的机位重选布线。"""

import argparse
import itertools
import time
from leaf import RUN, SIDES, output, read, record, run
from contracts import external_work
from fit import contracts_for, line_counts, seal
from plans import cuts, neighbours
from model import Block, cp
from exact import decode
from joint_power import assembly, physical, solve_joint
from 联合对照 import final_state


def reshape(q, source, seconds, keep):
    b = Block(q, False, True, False, False)
    machine = {
        (
            tuple(obj["位置"]),
            obj["种类"][2],
            obj["名"].split("/")[-1].split("@")[0].split(".")[0],
        )
        for obj in source["施工清单"]["施工"]
        if obj["种类"][0] == "制造"
    }
    selected = [
        z
        for z, u, _, _ in b.places
        if u.get("spec") and ((u["x"], u["y"]), SIDES[u["d"]], u["spec"]) in machine
    ]
    b.m.add(sum(selected) >= max(0, len(machine) - keep))
    for z in selected:
        b.m.add_hint(z, 1)
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = seconds
    st = s.solve(b.m)
    if st not in (cp.OPTIMAL, cp.FEASIBLE):
        return None, s.status_name(st)
    body, nets, _ = decode(b, s)
    return assembly(q, body, nets), s.status_name(st)


def small_contracts(p, k):
    q = p["叶"][k]
    groups = []
    remaining = q["过界带"][:]
    for (a, b, it), n in line_counts(p).items():
        if not (k in (a, b) and a in p["叶"] and b in p["叶"]):
            continue
        other = b if k == a else a
        side, ts = next(
            (s, ts) for (nb, s), ts in neighbours(p, k).items() if nb == other
        )
        r = dict(边=side, 向="出" if k == a else "进", 货=it, 速=20)
        for _ in range(n):
            remaining.remove(r)
        groups.append(
            [[dict(r, 格=t) for t in slots] for slots in itertools.combinations(ts, n)]
        )
    for pins in itertools.product(*groups):
        combined = sum(pins, [])
        if len({(r["边"], r["格"]) for r in combined}) != len(combined):
            continue
        yield dict(q, 过界带=remaining + combined)


def recover(root, name, budget):
    orig, _, stage = final_state(root, name)
    d = root / name / "并块回接" / stage["目录"]
    baseline = root / name / "并块冷搜" / stage["目录"]
    end = time.monotonic() + budget
    count = 0
    accepted = None
    done = set()
    for file in sorted(baseline.glob("试验-*/结果.json")):
        cold = read(file)
        if cold["状态"] != "摆通":
            continue
        p = read(file.parent / "提案.json")
        if len(p["叶"]) != 2:
            continue
        k = next(k for k in p["叶"] if "+" in k)
        small = next(a for a in p["叶"] if a != k)
        for q in small_contracts(p, small):
            if time.monotonic() >= end:
                break
            sr, s = run(root, d / "叶调用.jsonl", small, q, 8)
            if not s:
                continue
            target = contracts_for(p, k, {small: s})
            for relax in (0, 1, 2):
                count += 1
                z = d / f"试验-{count:04d}"
                output(z / "大叶合同.json", target)
                new, code = reshape(
                    target, cold, min(15, max(0.1, end - time.monotonic())), relax
                )
                row = dict(
                    轮=1,
                    动作="并块后缩框、按小叶实口回接",
                    类别="大叶机位提示",
                    叶=k,
                    宽高=p["父"]["框"][2:],
                    目录=z.name,
                    大叶提示=str(file.relative_to(root)),
                    释放台数=relax,
                    CP=code,
                    小叶证据=sr["记录"],
                )
                if new:
                    ss = {k: new, small: s}
                    a = seal(z, p, ss)
                    physical(z, p, ss, True)
                    row.update(结果="零步通过", 占格=a["占格"])
                    record(d / "接受.jsonl", row)
                    accepted = (p, ss)
                else:
                    row["结果"] = (
                        "这组机位或其邻域证无解" if code == "INFEASIBLE" else "没结论"
                    )
                record(d / "尝试.jsonl", row)
                if new:
                    break
            if accepted:
                break
        if accepted or time.monotonic() >= end:
            break
    if accepted:
        p, ss = accepted
        rnd = 2
        while time.monotonic() < end:
            progress = False
            for label, t in cuts(p):
                if time.monotonic() >= end:
                    break
                count += 1
                z = d / f"试验-{count:04d}"
                output(z / "提案.json", t)
                ssnew, res = solve_joint(
                    t, z, min(100, max(0.1, end - time.monotonic())), False, previous=ss
                )
                row = dict(
                    轮=rnd,
                    动作=label,
                    类别="并块续挤",
                    宽高=t["父"]["框"][2:],
                    目录=z.name,
                    结果=res["结果"],
                )
                if ssnew:
                    row["占格"] = res["占格"]
                    record(d / "接受.jsonl", row)
                    p, ss = t, ssnew
                    progress = True
                    rnd += 1
                record(d / "尝试.jsonl", row)
                if progress:
                    break
            if not progress:
                break
    else:
        p = orig
    output(
        d / "停止.json",
        dict(末框=p["父"]["框"], 试验数=count, 原因="实测邻域已试或本批到时"),
    )
    print(name, p["父"]["框"], count, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--budget", type=float, default=1400)
    a = ap.parse_args()
    recover(a.root, a.name, a.budget)
