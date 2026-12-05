"""在最后一个未判直接刀上单独给放格叶较长时间。只有原合同的否证才能封住该刀。"""

import argparse
import os
from time import monotonic
from grouping import output, read
from contracts import external_work
from leaf import record, run
from measure import rows
from plans import cuts


def prove(root, name, seconds):
    base = root / name / "基本"
    state = read(base / "停止.json")
    last = rows(base / "接受.jsonl")[-1]
    p = read(base / last["目录"] / "分法.json")
    assert state["末框"] == p["父"]["框"]
    fresh = dict(cuts(p))
    end = monotonic() + seconds
    for entry in state.get("逐刀", []):
        if entry["结果"] != "没结论" or monotonic() >= end:
            continue
        label = entry["动作"]
        t = fresh[label]
        no = 1 + max(
            (int(v.name.split("-")[1]) for v in base.glob("试验-*")), default=0
        )
        d = base / f"试验-{no:05d}"
        output(d / "提案.json", t)
        ks = sorted(
            (k for k, q in t["叶"].items() if q["框"][2:] != p["叶"][k]["框"][2:]),
            key=lambda k: -len(t["叶"][k]["过界带"]),
        )
        reply = None
        steps = []
        for k in ks:
            if monotonic() >= end:
                break
            r, _ = run(
                root,
                d / "叶调用.jsonl",
                k,
                t["叶"][k],
                max(0.01, end - monotonic()),
                seed=101,
            )
            steps.append(dict(叶=k, 状态=r["状态"], 证据=r["记录"]))
            if r["状态"] == "证无解":
                reply = steps[-1]
                break
        row = dict(
            轮=len(rows(base / "接受.jsonl")),
            动作=label + "，末叶长时",
            类别="缩框",
            宽高=t["父"]["框"][2:],
            目录=d.name,
            结果="定边证无解" if reply else "自由合同未证否",
        )
        if reply:
            row.update(挡叶=reply["叶"], 证据=reply["证据"])
            entry.update(结果=row["结果"], 旧试验=d.name)
        record(base / "尝试.jsonl", row)
        output(d / "过程.json", dict(**row, 叶步=steps))
        print(row, steps, flush=True)
        state["试验数"] = no
    if state.get("终轮是否查完") and all("证无解" in v["结果"] for v in state["逐刀"]):
        state["原因"] = "末轮直接刀全有证明"
    output(base / "停止.json", state)
    output(base.parent / "末端/末刀.json", state)


if __name__ == "__main__":
    from fixture_budget import install

    install()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=external_work)
    ap.add_argument("case")
    ap.add_argument("--seconds", type=float, default=900)
    a = ap.parse_args()
    os.environ.update(SQUEEZE_FLOW_FEAS="1", SQUEEZE_LP="1")
    prove(a.root, a.case, a.seconds)
