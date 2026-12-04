"""大叶另调用会搜的摆块程序，实物通过后由相邻块按它的格位重接。"""

import argparse
import os
import subprocess
import time
from leaf import HERE, RUN, lean, output, read, record, translate
from contracts import external_work
from fit import Fit, contracts_for, good_segments, same, satisfies, seal
from plans import cuts, segments
from relax import merges
from 联合对照 import final_state
from joint_power import physical


def run(root, name, seconds, budget):
    p, ss, stage = final_state(root, name)
    d = root / name / "并块冷搜" / stage["目录"]
    d.mkdir(parents=True, exist_ok=True)
    end = time.monotonic() + budget
    count = 0
    for label, new in cuts(p):
        for tag, t in merges(new):
            if time.monotonic() >= end:
                break
            k = tag.split(" ", 1)[1]
            if sum(t["叶"][k]["规格"].values()) < 8:
                continue
            if not any(not same(p, new, a) for a in set(new["叶"]) - set(t["叶"])):
                continue
            if tag not in dict(merges(p)):
                continue
            # Avoid spending a long search on a different unchanged interface group that is already impossible.
            other = True
            for nb, q in t["叶"].items():
                if nb == k or same(p, t, nb):
                    continue
                from leaf import run as exact_leaf

                r, _ = exact_leaf(root, d / "叶调用.jsonl", nb, q, 5)
                if r["状态"] == "证无解":
                    other = False
                    break
            if not other:
                continue
            for seed in (17, 53):
                if time.monotonic() >= end:
                    break
                count += 1
                a = d / f"试验-{count:04d}"
                q = t["叶"][k]
                output(a / "提案.json", t)
                output(a / "合并叶.json", q)
                env = dict(os.environ, LOWER_RUN_DIR=str(root / "不分块/临时"))
                with (a / "搜索.log").open("w") as f:
                    subprocess.run(
                        [
                            HERE.parents[1] / "下层/摆块",
                            a / "合并叶.json",
                            a / "结果.json",
                            "--seconds",
                            str(max(1, min(seconds, end - time.monotonic()))),
                            "--seed",
                            str(seed),
                            "--mode",
                            "free",
                        ],
                        env=env,
                        stdout=f,
                        stderr=subprocess.STDOUT,
                        check=True,
                    )
                r = read(a / "结果.json")
                row = dict(
                    轮=1,
                    动作=tag + " 后 " + label,
                    类别="合并大叶冷搜",
                    种子=seed,
                    宽高=t["父"]["框"][2:],
                    目录=a.name,
                    叶=k,
                )
                if r["状态"] == "摆通" and good_segments(t, k, r):
                    chosen = {k: lean(r)}
                    fit = Fit(root, a, 35)
                    for nb, v in t["叶"].items():
                        if nb == k:
                            continue
                        contract = contracts_for(t, nb, chosen)
                        if same(p, t, nb):
                            s = translate(ss[nb], p["叶"][nb]["框"], v["框"])
                            if satisfies(contract, s) and good_segments(t, nb, s):
                                chosen[nb] = s
                                continue
                        rr, s = fit.ask(
                            t, nb, contract, "按大块实口接", segments=segments(t, nb)
                        )
                        if not s:
                            break
                        chosen[nb] = s
                    if len(chosen) == len(t["叶"]):
                        acc = seal(a, t, chosen)
                        physical(a, t, chosen, True)
                        row.update(结果="零步通过", 占格=acc["占格"])
                        record(d / "接受.jsonl", row)
                        record(d / "尝试.jsonl", row)
                        output(
                            d / "停止.json",
                            dict(末框=t["父"]["框"], 原因="取得并块缩框见证"),
                        )
                        print(name, row["动作"], row["结果"], flush=True)
                        return
                    row["结果"] = "邻块接口未配成"
                else:
                    row["结果"] = "大叶搜索没结论"
                record(d / "尝试.jsonl", row)
                print(name, row["动作"], seed, row["结果"], flush=True)
    output(
        d / "停止.json",
        dict(末框=p["父"]["框"], 试验数=count, 原因="达到大叶搜索试验范围或墙钟预算"),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=200)
    ap.add_argument("--budget", type=float, default=1500)
    a = ap.parse_args()
    run(a.root, a.name, a.seconds, a.budget)
