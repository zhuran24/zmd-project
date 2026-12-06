"""由逐轮、割账、采用账独立复算短路、异块实际拦截和同框搜索进度。"""

import argparse
import json
from collections import Counter, defaultdict
from modules import batch, read, output
from recheck import admitted
from master import margin


def rows(path):
    return list(map(json.loads, path.read_text().splitlines())) if path.exists() else []


def measure(case):
    summary = read(case / "汇总.json")
    rounds = rows(case / "逐轮.jsonl")
    cuts = rows(case / "永久割.jsonl")
    accepted = rows(case / "采用.jsonl")
    assert len(rounds) == summary["轮数"]
    upper = Counter()
    leaf = Counter()
    byframe = defaultdict(Counter)
    foreign = set()
    for i, r in enumerate(rounds, 1):
        assert r["轮"] == i
        earlier = [a for a in accepted if a["轮"] < i]
        w, h = r["框"]
        if earlier:
            assert w * h < earlier[-1]["面积"]
            if summary["案"] == 44:
                assert h == 36 and w == earlier[-1]["外框"][0] - 1
        frame = byframe[f"{w}×{h}"]
        frame["轮"] += 1
        upper[r["上层CP"]] += 1
        blocked = r.get("异块实际拦截", [])
        if blocked:
            (candidate,) = [p for label, p in r["上层阶段"] if label == "异块割实拦"]
            for index, k in blocked:
                c = cuts[index]["割"]
                assert (
                    index < r["已装永久割"] and int(k) != c["i"] and admitted(c, candidate["叶"][k])
                )
                foreign.add((i, index, k))
        if "叶问" not in r:
            continue
        frame["合同"] += 1
        plan = read(case / f"轮-{i:04d}" / "提案.json")
        assert sorted(plan["叶"], key=lambda k: (margin(plan["叶"][k]), k)) == r["叶序"]
        visits = r["叶问"]
        assert [v["i"] for v in visits] == r["叶序"][: len(visits)]
        assert all(v["结果"] == "摆出" for v in visits[:-1])
        for v in visits:
            leaf[v["结果"]] += 1
        passed = sum(v["结果"] == "摆出" for v in visits)
        assert r["全叶通过"] == (passed == len(plan["叶"]))
        frame["最多通过叶"] = max(frame["最多通过叶"], passed)
        frame["全叶通过"] += r["全叶通过"]
        if "临时避让" in r:
            assert visits[-1]["结果"] == "没结论"
        if "割" in r:
            assert visits[-1]["CP"] == "INFEASIBLE" and visits[-1]["结果"] == "证无解"
    if "异块实际拦截" in summary:
        assert len(foreign) == summary["异块实际拦截"]
    assert len(cuts) == sum(v for k, v in summary["割数"].items() if k != "临时")
    return dict(
        上层状态=upper,
        自由叶状态=leaf,
        各框=byframe,
        采用=[
            dict(轮=r["轮"], 实宽高=r["外框"], 秒=r["搜索秒"], 面积=r["面积"], 目录=r["目录"])
            for r in accepted
        ],
    )


def paired_replay(base):
    narrow, wide = base / "44-narrow", base / "44-wide"
    if not all((d / "汇总.json").exists() for d in (narrow, wide)):
        return
    cuts = rows(wide / "永久割.jsonl")
    hits = []
    checked = 0
    for row in rows(narrow / "逐轮.jsonl"):
        if "叶问" not in row:
            continue
        checked += 1
        proposal = read(narrow / f"轮-{row['轮']:04d}" / "提案.json")
        for c in cuts:
            rule = c["割"]
            if c["轮"] >= row["轮"] or rule["level"] not in (1, 2, 3):
                continue
            hits.extend(
                dict(
                    窄轮=row["轮"], 宽证轮=c["轮"], 源叶=rule["i"], 目标叶=int(k), 级=rule["level"]
                )
                for k, q in proposal["叶"].items()
                if admitted(rule, q)
            )
    output(
        base / "同候选复放.json",
        dict(
            窄割实投合同=checked,
            命中=hits,
            涉及轮数=len({r["窄轮"] for r in hits}),
            异块对数=sum(h["源叶"] != h["目标叶"] for h in hits),
        ),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("batch")
    args = ap.parse_args()
    base = batch(args.batch)
    out = {d.name: measure(d) for d in sorted(base.glob("*-*")) if (d / "汇总.json").exists()}
    output(base / "逐轮复算.json", out)
    paired_replay(base)
