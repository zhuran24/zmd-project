"""逐轮从上一个已证最优的父图重造下一刀，核查中间等面积动作与不变叶的合同。"""

import argparse
import json
from leaf import RUN, fixed, model_key, normalized, output, read
from contracts import external_work
from fit import line_counts
from plans import border_moves, cuts, flow_moves, machine_moves
from 工段移组 import groups, shared_edges
from squeeze import proposal_order


def same_plan(a, b):
    return (
        a["父"] == b["父"]
        and line_counts(a) == line_counts(b)
        and {k: normalized(q, True) for k, q in a["叶"].items()}
        == {k: normalized(q, True) for k, q in b["叶"].items()}
    )


def verify(root, name):
    src = root / name / "基本"
    d = root / name / "严格重放"
    history = list(map(json.loads, (d / "接受.jsonl").read_text().splitlines()))
    attempts = list(map(json.loads, (src / "尝试.jsonl").read_text().splitlines()))
    checks = []
    for before, after in zip(history, history[1:]):
        last = d / before["目录"]
        this = d / after["目录"]
        old, target = read(last / "分法.json"), read(this / "分法.json")
        ss, ts = read(last / "叶见证.json"), read(this / "叶见证.json")
        original = old
        chosen = next(
            ((label, q) for label, q in cuts(old) if same_plan(q, target)), None
        )
        transition = None
        if not chosen:
            for method in (
                border_moves,
                machine_moves,
                flow_moves,
                groups,
                shared_edges,
            ):
                for label, q in method(old):
                    if not after["动作"].startswith(label + " 后 "):
                        continue
                    chosen = next(
                        ((act, t) for act, t in cuts(q) if same_plan(t, target)), None
                    )
                    if chosen:
                        refs = [
                            r
                            for r in attempts
                            if r["轮"] == after["轮"]
                            and r["类别"] == "等面积调整"
                            and r["结果"] == "零步通过"
                            and r["动作"] == label
                            and same_plan(read(src / r["目录"] / "分法.json"), q)
                        ]
                        assert refs
                        rr = refs[0]
                        transition = dict(
                            动作=label,
                            已过零步的中间图=rr["目录"],
                            面积=before["占格"]["框面积"],
                        )
                        old = q
                        ss = read(src / rr["目录"] / "叶见证.json")
                        break
                if chosen:
                    break
        assert chosen and before["占格"]["框面积"] > after["占格"]["框面积"]
        ranking = [a for a, t in proposal_order(old, ss)]
        previous = read(last / "叶见证.json")
        kept = []
        changed = []
        for k, q in target["叶"].items():
            if k in original["叶"] and model_key(fixed(q, ts[k])) == model_key(
                fixed(original["叶"][k], previous[k])
            ):
                kept.append(k)
            else:
                changed.append(k)
        rec = dict(
            从轮=before["轮"],
            到轮=after["轮"],
            从框=before["父框"],
            到框=after["父框"],
            等面积调整=transition,
            贯穿线=chosen[0],
            按当前空格的候选顺序=ranking,
            同合同可平移=kept,
            变动合同=changed,
            上轮所有叶占格已证最少=all(
                lo == hi for lo, hi in before["附加占格界"].values()
            ),
        )
        assert rec["上轮所有叶占格已证最少"]
        output(this / "上层更新核对.json", rec)
        checks.append(rec)
    output(d / "更新核对.json", checks)
    print(name, len(checks), "次合法逐格收缩")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name", nargs="+")
    ap.add_argument("--root", type=external_work, default=RUN)
    a = ap.parse_args()
    for n in a.name:
        verify(a.root, n)
