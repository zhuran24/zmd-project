"""在 36 行左墙上从窄到宽给出手工分法，先决定生产块，再接两块纯布线区。"""

from leaf import output, record
from fit import Fit, contracts_for, seal
from plans import garden_corridors, segments
from squeeze import Experiment, cli


def seed_beta(exp):
    layouts = [
        (8, 1, 8, 1, 8),
        (10, 3, 10, 4, 9),
        (10, 6, 10, 6, 10),
        (10, 8, 10, 8, 10),
        (10, 10, 10, 10, 10),
    ]
    for sizes in layouts:
        p = garden_corridors(*sizes)
        w = p["父"]["框"][2]
        exp.count += 1
        d = exp.base / f"试验-{exp.count:05d}"
        output(d / "提案.json", p)
        fit = Fit(exp.root, d, 20, min_seconds=exp.args.min_seconds)
        trial = dict(
            轮=0,
            动作=f"放宽试起点 {w}×36 五列 {sizes}",
            类别="起点",
            宽高=[w, 36],
            目录=d.name,
        )
        ss = {}
        failures = []
        for key in sorted(p["叶"], key=lambda k: "前后田道收配".index(k[0])):
            q = p["叶"][key]
            free, s = fit.ask(p, key, q, "不定格", seconds=12)
            if free["状态"] == "证无解":
                failures.append(
                    dict(叶=key, 阶段="不定格", 结果=free["状态"], 证据=free["记录"])
                )
                break
            pins = contracts_for(p, key, ss)
            from fit import satisfies, good_segments

            if s and satisfies(pins, s) and good_segments(p, key, s):
                ss[key] = s
                continue
            rr, s = fit.ask(
                p, key, pins, "相邻实口", seconds=70, segments=segments(p, key)
            )
            if not s:
                failures.append(
                    dict(叶=key, 阶段="相邻实口", 结果=rr["状态"], 证据=rr["记录"])
                )
                break
            ss[key] = s
        if len(ss) == len(p["叶"]):
            seal(d, p, ss)
            trial["结果"] = "零步通过"
        else:
            trial["结果"] = (
                "定边证无解" if failures[-1]["阶段"] == "不定格" else "对格未成"
            )
        trial["叶回话"] = failures
        record(exp.journal, trial)
        output(d / "过程.json", dict(**trial, 叶步=fit.steps))
        print(trial, flush=True)
        if trial["结果"] == "零步通过":
            exp.accept(p, ss, "首次拼成 " + str(sizes))
            return True
    return False


if __name__ == "__main__":
    a = cli()
    exp = Experiment(a)
    if not (exp.base / "接受.jsonl").exists():
        if not seed_beta(exp):
            raise SystemExit("本组分法未拼成")
    exp.main()
