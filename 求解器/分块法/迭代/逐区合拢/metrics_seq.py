"""从已完成的冷核账本提取同轮统计和可移植的施工文件。"""
from collections import Counter
from pathlib import Path
from shutil import copyfile
import argparse

from common_u import RUN, HERE, read, output, digest
from report_u import entries, ranking, state_total


def export_map(case, source, target):
    dest = HERE/"真图"/case/target
    dest.mkdir(parents=True,exist_ok=True)
    for name in ("合同.json","施工.json","封口.json","接缝.json","见证.json","零步.json"):
        copyfile(source.with_name(name),dest/name)
    from metrics_plot import draw_map
    upper = source.parents[2]/"一级.json" if source.parent.name=="全厂" else None
    frames = [q["框"] for q in read(upper)["blocks"]] if upper and upper.exists() else []
    draw_map(source.parent,dest/"零步图.png",case,frames)


def collect(batch, diagrams=False):
    base = RUN / batch
    audit = read(base/"独立复核.json")
    if audit["cold"] != audit["sample"] or audit["sample"] < 25 or audit["macro"] != audit["macro_pass"]:
        raise ValueError("本批冷核尚未完整通过")
    maps = {r["path"]: r for r in read(base/"验图.json")}
    result = {}
    for case in ("44-2","44-3","219-6","219-8"):
        folder = base/case
        full = read(folder/"结果.json")
        outer = entries(folder/"外循环.jsonl")
        splits = [r for r in outer if "phase_a" in r]
        width = 70 if case.startswith("219-") else 36
        complete = [r for r in splits if r["width"] == width and all(r["states"])]
        best = max(complete,key=ranking,default=None)
        frozen = [r for r in splits if r["baseline"]]
        repetitions = Counter(r["width"] for r in frozen)
        distinct = {(r["width"],digest(read(folder/f'轮{r["turn"]:04}'/"一级.json"))) for r in frozen}
        checks = [r for f in folder.glob("轮*/区*/内循环.jsonl") for r in entries(f)]
        events = Counter(x["mode"] for r in splits for x in r["reused"])
        counts = Counter()
        for r in checks:
            counts["临时规避来源"] += len(r["added_conditions"])
            counts["保留兄弟叶轮"] += bool(r["retained"])
            counts["严格零底线问"] += r["clean_floor_zero"]
            for c in r.get("checks",[]):
                counts["额外摆通候选"] += sum(max(0,a.get("verified",0)-1) for a in c["asked"])
        inner_joins = [note for r in checks for note in r.get("join") or ()]
        outer_joins = [note for r in splits for block in r.get("final_join",())
                       if isinstance(block,dict) for note in block["notes"]]
        for note in inner_joins + outer_joins:
            if isinstance(note,dict):
                for ask in note["st"]:
                    if ask["mode"] == "摆块":
                        counts["定口快搜"] += 1
                        counts["定口零留桩"] += not ask["required"]
                        counts["定口快搜验通"] += ask["status"] == "验通"
        artifacts = []
        joined = []
        for name,rec in maps.items():
            source = RUN / name
            if not source.is_relative_to(folder):
                continue
            if source.name == "sealed.json":
                counts["叶图"] += 1
            elif source.parent.name == "大区":
                counts["大区图"] += 1
                joined.append(dict(path=name, machines=rec["machines"]))
                if width==70:
                    artifacts.append((source,Path("大区")/source.parent.relative_to(folder)))
        for s in full["successes"]:
            p = RUN/s["path"]/"封口.json"
            if str(p.relative_to(RUN)) not in maps:
                raise ValueError("整图未复验")
            artifacts.append((p,Path(f'{s["width"]}×{s["height"]}')))
        if diagrams:
            for source, target in artifacts:
                export_map(case, source, target)
        result[case] = dict(
            best=dict(turn=best["turn"],macro=best["cross_macro"],**state_total(best)) if best else None,
            baseline_rounds=repetitions, baseline_plans=Counter(w for w,_ in distinct),
            comparable=len(complete), baseline=sum(r["baseline"] for r in complete),
            full_checks=sum(all(s["joined"] or s.get("screened") or s.get("checked")==s["total"]
                                for s in r["states"]) for r in complete),
            peak=max((state_total(r)["covered"] for r in splits if r["width"]==width),default=0),
            turns=len(outer), elapsed=sum(r["seconds"] for r in outer),
            width_seconds={w:round(sum(r["seconds"] for r in outer if r["width"]==w),2)
                           for w in sorted({r["width"] for r in outer},reverse=True)},
            phase_a=max((r["phase_a_seconds"] for r in splits),default=0),
            actions=counts,reused=events,joined=joined,successes=full["successes"],
        )
    output(base/"六代对照数据.json",result)
    if diagrams:
        dest = HERE/"复核"
        dest.mkdir(exist_ok=True)
        for name in ("独立复核.json", "抽样冷核.json", "大区冷核.json", "验图.json", "六代对照数据.json"):
            copyfile(base/name,dest/name)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("batch")
    p.add_argument("--保存真图",action="store_true")
    args=p.parse_args()
    collect(args.batch, args.保存真图)
