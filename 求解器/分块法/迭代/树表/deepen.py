"""只对末图未判的一刀加时放格。记住否证，再让原基本挤压穷举等面积调整或到时。"""

from time import monotonic
from types import SimpleNamespace
from grouping import read, output
from leaf import key, record, run, model_key
from contracts import body_area, normalized
from plans import cuts
from press import Experiment
import fastproof


def deepen(args):
    folder = args.root / args.case
    base = folder / "基本"
    prior = read(base / "停止.json")
    old = read(folder / "实测总账.json")
    dest = folder / "末刀加时"
    output(dest / "原总账.json", old)
    output(dest / "原停止.json", prior)
    if (
        prior.get("原因") == "末轮直接刀全有证明"
        and old.get("占格界")
        and all(lo == hi for lo, hi in old["占格界"].values())
        and read(folder / "末端/基本停止.json")["原因"] == "枚举的等面积调整已试完"
    ):
        return
    ex = Experiment(
        SimpleNamespace(
            root=args.root,
            name=args.case,
            branch="基本",
            allow_interval=True,
            min_seconds=15,
            seconds=14,
            budget=args.deep_free,
            adjust=None,
        )
    )
    ex.setup()
    p = ex.p
    statuses = {v["动作"]: v["结果"] for v in prior.get("逐刀", [])}
    for label, t in cuts(p):
        if monotonic() >= ex.end:
            break
        if "证无解" in statuses.get(label, ""):
            continue
        ex.count += 1
        d = base / f"试验-{ex.count:05d}"
        output(d / "提案.json", t)
        steps = []
        proof = None
        changed = [k for k, q in t["叶"].items() if q["框"][2:] != p["叶"][k]["框"][2:]]
        for k in sorted(changed, key=lambda s: -len(t["叶"][s]["过界带"])):
            q = t["叶"][k]
            left = ex.end - monotonic()
            if left <= 0:
                break
            idx = args.root / "叶缓存" / key(model_key(normalized(q)))
            relaxed = fastproof.padded(q) if not (idx / "结论.json").exists() else None
            if relaxed and 3 * relaxed[0]["框"][2] * relaxed[0]["框"][
                3
            ] <= 5 * body_area(q):
                where = d / "补边证否" / k
                known = fastproof.prove(
                    q, where, fastproof.binary(args.root), min(12, left)
                )
                st = "证无解" if known and known["可作原题硬割"] else "没结论"
                ref = str(where.relative_to(args.root))
                record(
                    d / "叶调用.jsonl",
                    dict(叶=k, 阶段="补边快证", 结果=st, 记录=ref, 复用=False),
                )
                if st == "证无解":
                    proof = (k, ref)
                    break
            left = ex.end - monotonic()
            if left <= 0:
                break
            r, _ = run(args.root, d / "叶调用.jsonl", k, q, min(95, left), seed=53)
            steps.append(dict(叶=k, 状态=r["状态"], 记录=r["记录"]))
            if r["状态"] == "证无解":
                proof = (k, r["记录"])
                break
        row = dict(
            轮=ex.step,
            动作=label + "，放格加时",
            类别="缩框",
            目录=d.name,
            宽高=t["父"]["框"][2:],
            结果="定边证无解" if proof else "自由合同未证否",
        )
        if proof:
            row.update(挡叶=proof[0], 证据=proof[1])
        record(ex.journal, row)
        output(d / "过程.json", dict(**row, 叶步=steps))
        print(row["动作"], row["结果"], flush=True)
    ex.args.budget = args.deep_adjust
    ex.end = monotonic() + args.deep_adjust
    ex.main()
