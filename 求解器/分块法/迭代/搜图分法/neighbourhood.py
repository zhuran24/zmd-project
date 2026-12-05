"""从末张接受图重新枚举全部等面积动作及其下一刀，核对现场是否真正走到末尾。"""

import json
import fcntl
from types import SimpleNamespace
from collections import defaultdict
from settings import ROOT, read, output
from contracts import key
from plans import cuts
from press import MapExperiment
from verify import accepted


def survey(name):
    history = accepted(name)
    last = history[-1]
    base = ROOT / name / "基本"
    p = read(base / last["目录"] / "分法.json")
    ex = MapExperiment(SimpleNamespace(root=ROOT, name=name, branch="基本", budget=0))
    tried = {}
    follow = defaultdict(set)
    journal = base / "尝试.jsonl"
    if journal.exists():
        for line in journal.read_text().splitlines():
            v = json.loads(line)
            if v["轮"] != last["轮"] + 1 or v["类别"] not in (
                "等面积调整",
                "调整后缩框",
            ):
                continue
            t = read(base / v["目录"] / "提案.json")
            if v["类别"] == "等面积调整":
                tried[key(t)] = v
            else:
                prefix = v["动作"].rsplit(" 后 ", 1)[0]
                follow[prefix].add(key(t))
    moves = {}
    for label, t in ex.adjustments(p):
        moves.setdefault(key(t), (label, t))
    missed = []
    pending = []
    for sig, (label, t) in moves.items():
        if sig not in tried:
            missed.append(label)
        elif tried[sig]["结果"] == "零步通过":
            event = tried[sig]
            untested = [
                lab for lab, q in cuts(t) if key(q) not in follow[event["动作"]]
            ]
            if untested:
                pending.append(dict(等面积动作=label, 未试缩法=untested))
    return dict(
        末框=p["父"]["框"],
        等面积动作总数=len(moves),
        未试动作=missed,
        调整后尚缺的缩法=pending,
    )


if __name__ == "__main__":
    import sys

    names = sys.argv[1:] or sorted(
        d.name for d in (ROOT / "分法").iterdir() if accepted(d.name)
    )
    data = {n: survey(n) for n in names}
    index = ROOT / "复核/末轮动作.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    with index.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prior = read(index) if sys.argv[1:] and index.exists() else {}
        output(index, {**prior, **data})
    print(
        [
            (n, len(v["未试动作"]), len(v["调整后尚缺的缩法"]))
            for n, v in data.items()
            if v["未试动作"] or v["调整后尚缺的缩法"]
        ]
    )
