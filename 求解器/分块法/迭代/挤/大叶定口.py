"""针对有小叶见证的实际接口，给大叶冷搜指定这些口，再逐段验整图。"""

import argparse
import json
import os
import subprocess
import time
from leaf import HERE, RUN, lean, output, read, record, translate
from contracts import external_work, key
from 联合对照 import final_state
from fit import seal, satisfies, good_segments
from joint_power import physical, solve_joint
from plans import cuts


def work(root, n, sec, budget):
    original, _, base = final_state(root, n)
    source = root / n / "并块回接" / base["目录"]
    dest = root / n / "大叶定口" / base["目录"]
    end = time.monotonic() + budget
    seen = set()
    index = 0
    done = None
    source_rows = (
        [json.loads(z) for z in (source / "尝试.jsonl").read_text().splitlines()]
        if (source / "尝试.jsonl").exists()
        else []
    )
    for row in source_rows:
        q = read(source / row["目录"] / "大叶合同.json")
        p = read((root / row["大叶提示"]).parent / "提案.json")
        k = row["叶"]
        small = next(a for a in p["叶"] if a != k)
        h = key([p, q])
        if h in seen:
            continue
        seen.add(h)
        smallsol = read(root / row["小叶证据"] / "见证.json")
        ref = read(root / row["小叶证据"] / "题目.json")["框"]
        smallsol = translate(smallsol, ref, p["叶"][small]["框"])
        for seed in (17, 53, 89):
            if time.monotonic() >= end:
                break
            index += 1
            d = dest / f"试验-{index:03d}"
            output(d / "题目.json", q)
            env = dict(os.environ, LOWER_RUN_DIR=str(root / "不分块/临时"))
            with (d / "搜索.log").open("w") as f:
                subprocess.run(
                    [
                        HERE.parents[1] / "下层/摆块",
                        d / "题目.json",
                        d / "结果.json",
                        "--seed",
                        str(seed),
                        "--mode",
                        "fixed",
                        "--seconds",
                        str(min(sec, max(1, end - time.monotonic()))),
                    ],
                    env=env,
                    check=True,
                    stdout=f,
                    stderr=subprocess.STDOUT,
                )
            result = read(d / "结果.json")
            valid = (
                result["状态"] == "摆通"
                and satisfies(q, result)
                and good_segments(p, k, result)
            )
            rec = dict(
                类别="指定接口冷搜",
                动作=row["动作"],
                叶=k,
                轮=1,
                宽高=p["父"]["框"][2:],
                目录=d.name,
                种子=seed,
                结果="零步通过" if valid else "指定接口未找到",
                搜索状态=result["状态"],
            )
            if valid:
                ss = {small: smallsol, k: lean(result)}
                acc = seal(d, p, ss)
                physical(d, p, ss, True)
                rec["占格"] = acc["占格"]
                record(dest / "接受.jsonl", rec)
                done = (p, ss)
            record(dest / "尝试.jsonl", rec)
            print(n, rec["宽高"], seed, rec["结果"], flush=True)
            if valid:
                break
        if done or time.monotonic() >= end:
            break
    p = original
    if done:
        p, ss = done
        rnd = 2
        while time.monotonic() < end:
            yes = False
            for label, t in cuts(p):
                if time.monotonic() >= end:
                    break
                index += 1
                d = dest / f"试验-{index:03d}"
                output(d / "提案.json", t)
                new, res = solve_joint(
                    t, d, min(120, max(0.1, end - time.monotonic())), False, previous=ss
                )
                rec = dict(
                    类别="并块后续",
                    动作=label,
                    轮=rnd,
                    宽高=t["父"]["框"][2:],
                    目录=d.name,
                    结果=res["结果"],
                )
                if new:
                    rec["占格"] = res["占格"]
                    record(dest / "接受.jsonl", rec)
                    p, ss = t, new
                    yes = True
                    rnd += 1
                record(dest / "尝试.jsonl", rec)
                if yes:
                    break
            if not yes:
                break
    output(dest / "停止.json", dict(末框=p["父"]["框"], 试验数=index))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=240)
    ap.add_argument("--budget", type=float, default=1800)
    a = ap.parse_args()
    work(a.root, a.name, a.seconds, a.budget)
