"""从独立核对通过的图册与原始调用日志生成五格对照。"""
import argparse
from collections import Counter
from pathlib import Path
from driver import RUN, lines, output, read
from geometry import route
from plans import rebuild
from press2d import capacity_obstruction

NAMES = ("18甲", "24甲", "44甲", "44甲细", "44丁")
BATCHES = ("主试", "配平补试", "独立配平", "反馈补试", "形状补试")


def requests(paths):
    count = Counter()
    for path in paths:
        for row in lines(path):
            if "复用" in row:
                count["取表" if row["复用"] else "实问"] += 1
    return [count["实问"], count["取表"]]


def legacy_routes(case, first, group):
    """同一真实分地上重算旧选路，检查两向合计后的实际共边容量。"""
    plan = read(case / first["目录"] / "分法.json")
    x, y = plan["父"]["框"][:2]
    frames = {k: [q["框"][0] - x, q["框"][1] - y, *q["框"][2:]]
              for k, q in plan["叶"].items()}
    old, _, _ = route(group, frames)
    new = plan["线路"]
    seam = lambda rows: sum(n for a, b, _, n in rows if a in frames and b in frames)
    return dict(旧路过缝=seam(old), 新路过缝=seam(new),
                旧路首个超容=capacity_obstruction(rebuild(dict(plan, 线路=old))))


def collect(root, batches):
    results = []
    for batch_name in batches:
        batch = root / batch_name
        steel = requests(sorted(batch.glob("钢叶/冷问/*/调用.jsonl")))
        books = sorted((batch / "独立复核").glob("图与表*核对.json"),
                       key=lambda path: path.stat().st_mtime_ns)
        if not books:
            if any(batch.glob("*/首次.json")):
                raise ValueError(f"{batch_name} 缺整批独立核对")
            continue
        index = {c["题"]: c for book in books for c in read(book)["案例"]}
        for case in sorted(p.parent for p in batch.glob("*/分组.json")):
            history = lines(case / "逐轮.jsonl")
            name = case.name.removesuffix("加时")
            if name not in NAMES:
                continue
            ask = requests(sorted(case.glob("轮-*/叶调用.jsonl")) + sorted(case.glob("定段复试-*/叶调用.jsonl")))
            rec = dict(批=batch_name, 目录=case.name, 题=name, 完整轮=len(history), 首问=ask,
                       全叶放格轮=sum(r["自由通过"] == r["叶数"] for r in history))
            if name in ("18甲", "24甲"):
                rec.update(根提案问答=ask, 同批钢叶共享预问=steel,
                           首问=[a + b for a, b in zip(ask, steel)])
            results.append(rec)
            if not (case / "首次.json").exists():
                continue
            first = read(case / "首次.json")
            group = read(case / "分组.json")
            sq = read(case / "挤汇总.json")
            accepted = lines(case / "基本/接受.jsonl")
            audit = index[case.name]
            first_audit, last = audit["图"][0], audit["图"][-1]
            if (last["目录"] != "终图" or last["框"] != accepted[-1]["父框"]
                    or last["框"] != sq["末次"]["框"]):
                raise ValueError(f"{batch_name}/{case.name} 最终审计未同步")
            if (last["占格"] != sq["末次"]["占格"] or last["占格"] != accepted[-1]["占格"]
                    or len(audit["图"]) != len(accepted) + 2):
                raise ValueError(f"{batch_name}/{case.name} 逐张复验与接受账有出入")
            if name == "44甲":
                rec["同框旧路"] = legacy_routes(case, first, group)
            tally = sq["挤问答"]
            checks = audit["缓存核对"]
            known = tally["取表"] + checks.get("补核确认本刀内复用", 0)
            rec["挤取表含补核区间"] = [known, known + checks.get("边沿未定本刀内复用", 0)]
            cuts = sq["末刀"]
            rec.update(块=len(group["成员"]), 分组切断=group["组间切断"], 首图=first_audit, 末图=last,
                       实物图数=len(audit["图"]), 首轮=first["轮"],
                       挤问=[tally["实际"], tally["取表"]], 末刀=[cuts["证堵"],cuts["已试"],cuts["不同直接缩法"]])
    return results


def table(rows):
    for name in NAMES:
        good = [r for r in rows if r["题"] == name and "末图" in r]
        if not good:
            raise ValueError(f"{name} 尚缺终图")
        row = min(good, key=lambda r: r["末图"]["占格"]["框面积"])
        a, b = row["首图"], row["末图"]
        account = b["占格"]
        print(name, row["批"], row["块"], row["分组切断"],
              [a[k] for k in ("机间切断","内缝过线","路过段")], row["首问"], row["挤问"],
              row["首轮"], a["框"][2:], b["框"][2:],
              [account[k] for k in ("框面积","机身","带桥","桩","空格")],
              b["只供路过格"], row["末刀"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batches", nargs="+", default=list(BATCHES))
    a = parser.parse_args()
    if any(Path(b).name != b or b in (".", "..") for b in a.batches):
        parser.error("批名必须是运行根的直接子目录")
    rows = collect(RUN, a.batches)
    table(rows)
    output(RUN / "五格总账.json", rows)
