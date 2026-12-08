"""从已完成的冷核账本提取同轮统计和可移植的施工文件。"""
from collections import Counter
from statistics import median
from pathlib import Path
from shutil import copyfile
import argparse

from common_u import RUN, HERE, SIM, read, output, digest, count, body_area
from balance import empty_cells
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


def export_core(case, path):
    import json
    import subprocess
    d = HERE/"真图"/case/"核心混装叶"
    d.mkdir(parents=True, exist_ok=True)
    for name in ("见证.json", "合同.json"):
        copyfile(path.with_name(name),d/name)
    copyfile(path,d/"封口.json")
    output(d/"施工.json",read(d/"见证.json")["施工清单"])
    output(d/"零步.json",json.loads(subprocess.check_output([SIM,path,"--走","0"])))
    from metrics_plot import draw_map
    draw_map(d,d/"零步图.png",case)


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
        if best and not full["successes"] and all(st["joined"] for st in best["states"]):
            for i,st in enumerate(best["states"]):
                source = RUN/st["path"]/"对口/大区/封口.json"
                artifacts.append((source,Path(f'轮{best["turn"]:04}')/f"区{i}"))
        joined = []
        cores = []
        slack = []
        stage_cross = {}
        extra_manufacturing = Counter()
        core_splits = 0
        max_body = 0
        for j in folder.glob("轮*/区*/内循环.jsonl"):
            from split_u import base_count
            u = read(j.parents[1]/"一级.json")
            index = int(j.parent.name[1:])
            for r in entries(j):
                f = j.parent/f'内{r["turn"]:02}'/"分法.json"
                if f.exists():
                    p = read(f)
                    stage = "正净余" if r["positive"] else "健康" if r["quick"] in ("OPTIMAL","FEASIBLE") else "复问"
                    stage_cross.setdefault(stage, []).append(p["cross"])
                    if len(p["blocks"])==base_count(u["blocks"][index])+1 and all(count(q)>0 and "核心" not in q and "空地" not in q for q in p["blocks"]):
                        extra_manufacturing[u["parent"]["框"][2]]+=1
                    core_splits += any("核心" in child for child in p["blocks"])
                    max_body = max(max_body, *(body_area(child) for child in p["blocks"]))
        for r in splits:
            plan = read(folder/f'轮{r["turn"]:04}'/"一级.json")
            slack.extend(empty_cells(q)/count(q) for q in plan["blocks"] if count(q))
        for name,rec in maps.items():
            source = RUN / name
            if not source.is_relative_to(folder):
                continue
            if source.name == "sealed.json":
                counts["叶图"] += 1
                q = read(source.with_name("合同.json"))["q"]
                if "核心" in q and count(q):
                    cores.append((count(q),source))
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
            if cores:
                export_core(case,max(cores)[1])
            for source, target in artifacts:
                export_map(case, source, target)
        result[case] = dict(
            macro_slack_range=[min(slack),max(slack)] if slack else None,
            core_mixed=len(cores), core_splits=core_splits, max_body=max_body,
            extra_manufacturing=extra_manufacturing,
            width_peak={w:max(state_total(r)["covered"] for r in splits if r["width"]==w)
                        for w in {r["width"] for r in splits}},
            cross_by_stage={k:dict(n=len(v),median=median(v),minimum=min(v))
                            for k,v in stage_cross.items()},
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
    output(base/"七代对照数据.json",result)
    if diagrams:
        dest = HERE/"复核"
        dest.mkdir(exist_ok=True)
        for name in ("逐档汇总.json", "归档回归验图.json", "独立复核.json", "抽样冷核.json", "大区冷核.json", "验图.json", "七代对照数据.json"):
            copyfile(base/name,dest/name)
    return result


def report(batch, stats):
    base = RUN / batch
    audit = read(base/"独立复核.json")
    cases = list(stats)
    casebook = read(base/"逐档汇总.json")
    def cell(v, k):
        if not v:
            return "无全区交付轮"
        return f'{v["covered"]} · {v["passed"]}/{v["leaves"]} · {v["joined"]}/{k}'
    def text_table(labels, rows):
        return "\n".join("|"+"|".join(map(str, row))+"|" for row in
                         [labels, ["---"]*len(labels), *rows])
    prior = {"44-2":["无同档","34 · 6/8 · 0/2","39 · 7/9 · 1/2","34 · 6/8 · 0/2","44 · 8/8 · 1/2","44 · 8/8 · 2/2"],
             "44-3":["无同档","30 · 6/9 · 1/3","28 · 6/9 · 1/3","28 · 5/8 · 1/3","38 · 8/9 · 2/3","44 · 8/8 · 2/3"],
             "219-6":["18 · 6/40 · 0/6","21 · 6/44 · 0/6","0 · 0/43 · 0/6","11 · 3/27 · 0/6","0 · 1/41 · 0/6","0 · 1/41 · 0/6"],
             "219-8":["无同档","26 · 7/42 · 0/8","0 · 0/44 · 0/8","14 · 3/39 · 0/8","8 · 3/42 · 0/8","8 · 3/42 · 0/8"]}
    body = ["# 按机匀区四档实测",
            f"基线为归档提交 `855aeeeb`。正式批次为 `{batch}`。每案三席、6 GiB。44 台每列 900 秒，219 台每档 1,200 秒。",
            "## 本批交付",
            text_table(["档位","整厂零步最小框","完整大区图数（含重封）","核心混装叶图数","各轮一级每机净空范围","起框单轮覆盖峰值"],[
                [c, (f'{v["successes"][-1]["width"]}×{v["successes"][-1]["height"]}' if v["successes"] else "未合拢"),
                 len(v["joined"]),v["core_mixed"],
                 "–".join(f"{n:.2f}" for n in v["macro_slack_range"]) if v["macro_slack_range"] else "无分法",v["peak"]]
                for c,v in stats.items()]),
            "## 七代起框同轮对照",
            "每格依次为同一外轮已验叶覆盖台数、已验叶数／该轮叶数、完整大区数／该档区数。仅在起框所有区均交付二级分法的轮次中排名。完整大区仍须实际对口和零步验收。",
            text_table(["档位","匀余两级","松绑两级","消融宽割","预表合拢","双引擎合拢","逐区合拢","按机匀区"],
                       [[c,*prior[c],cell(stats[c]["best"],c.split("-")[1])] for c in cases]),
            "前六代取自[逐区合拢归档](../逐区合拢/报告.md)。部分轮的峰值另列，跨轮的正例图不相加计作覆盖。",
            "## 逐列结果"]
    rows = []
    for c,v in stats.items():
        success = {x["width"]:x for x in v["successes"]}
        for w in sorted(set(success) | set(v["width_seconds"]), reverse=True):
            h = 36 if c.startswith("44") else 70
            link = f"[零步图](真图/{c}/{w}×{h}/零步图.png)" if w in success else "预算内未合拢"
            rows.append([c, f"{w}×{h}",v["width_seconds"].get(w,0),v["extra_manufacturing"].get(w,0),v["width_peak"].get(w,"—"),link])
    body.append(text_table(["档位","外框","外轮累计秒","多一叶且全为制造叶的分法数","外轮覆盖峰值","整图"], rows))
    body.append("缩框直接通过的宽度没有外轮，表中记为零秒。该栏仅累计外轮墙钟。")
    for c,v in stats.items():
        if c.startswith("219") and v["joined"]:
            first = min(v["joined"], key=lambda a:a["path"])
            folder = Path(first["path"]).parent.relative_to(Path(batch)/c)
            target = Path("真图")/c/"大区"/folder
            q = read(HERE/target/"合同.json")
            n = first["machines"]
            shape = "×".join(map(str,q["框"][2:]))
            state = next((st for row in entries(base/c/"外循环.jsonl") for st in row["states"]
                          if st and str(Path(st["path"])/"对口/大区/封口.json")==first["path"]),{})
            provenance = (f'源施工来自{state["source_run"]}的 `{state["translated_from"]}`，'
                          f'本次向东延伸 {state.get("extend_width",0)} 格并逐叶重封。'
                          if state.get("source_run") else "")
            body.append(f"{c} 第一张完整大区图为 {shape}、{n} 台。{provenance}"
                        f"[施工图]({target}/零步图.png) · [封口清单]({target}/封口.json)")
        if c.startswith("219") and v["core_mixed"]:
            body.append(f"{c} 留下 {v['core_mixed']} 张核心混装叶封口图。"
                        f"[示例](真图/{c}/核心混装叶/零步图.png)")
        if not v["successes"] and v["best"] and v["best"]["joined"] == int(c.split("-")[1]):
            turn = v["best"]["turn"]
            body.append(f"{c} 第 {turn} 轮的大区均已通过零步，整厂未合拢。"+" · ".join(
                f"[区{i}](真图/{c}/轮{turn:04}/区{i}/零步图.png)" for i in range(v["best"]["joined"])))
    body.extend(["各次重封、平移和精确缓存命中均保留来源。归档施工的本批重验计入本批覆盖，图数包含不同轮次的重封实物。",
                 "## 搜索和复核"])
    rows=[]
    for c,v in stats.items():
        stage=casebook[c]["stages"]
        fixed = sum(n for key,n in stage.items() if key.startswith("fixed_poses/"))
        accepted=casebook[c]["accepted"].get("fixed_poses",{}).get("n",0)
        rows.append([c, v["turns"],sum(v["baseline_rounds"].values()),sum(v["baseline_plans"].values()),
                     fixed,accepted,v["actions"].get("叶图",0)])
    body.append(text_table(["档位","外轮","覆盖评估次数","被评估的不同分法数","固定机位问数","固定机位验通","叶封口图"],rows))
    body.append("固定机位问数同时包含错段的摆通候选和对口时已有的实物见证。验通数只计通过统一封口的施工。")
    g=audit["positives"]
    body.extend(["## 219 台的收敛位置",
                 "219 台全厂剩余 1,274 格，平均每机 5.82 格。一级最低每机净空以整数系数 488/100 进入模型。下表列出实际交付分法的区内跨带中位数，样本来自各段自行找到的方案。",
                 text_table(["档位","健康段分法数","健康段跨带中位数","正净余段分法数","正净余段跨带中位数","含核心的已交付分法数","交付叶最大机身"],
                            [[c, v["cross_by_stage"].get("健康",{}).get("n",0),
                             v["cross_by_stage"].get("健康",{}).get("median","—"),
                             v["cross_by_stage"].get("正净余",{}).get("n",0),
                             v["cross_by_stage"].get("正净余",{}).get("median","—"),
                             v["core_splits"],v["max_body"]] for c,v in stats.items() if c.startswith("219")])])
    first_slack = []
    for c in ("219-6","219-8"):
        for label,directory in (("逐区合拢",RUN.with_name("分块迭代-逐区合拢")/"正式四档"/c),
                                ("按机匀区",base/c)):
            first=read(sorted(directory.glob("轮*/一级.json"))[0])
            ratios=[empty_cells(q)/count(q) for q in first["blocks"]]
            first_slack.append([c,label," / ".join(f"{v:.2f}" for v in ratios)])
    body.append(text_table(["档位","代次","首份一级分法每机净空（按区号）"],first_slack))
    body.append("选择已有局部施工的一级提案也必须满足全厂的每机硬底线。固定较宽松的大区会使其他区靠近底线，"
                "这一影响可以从首轮逐区明细中核对。")
    body.append("## 独立冷核")
    body.append(f'历史 {g["old"]["n"]} 份、本批 {g["new"]["n"]} 份正例，按完整合同去重共 {g["union"]} 份。'
                f'预表、贴墙门禁、快筛及 {g["new"]["guards"]} 个永久叶割守卫误杀 0 份。108 格仅限制本代二级选案。')
    body.append(f'本批永久叶割 {audit["sources"]["leaf"]} 条，大区割 {audit["macro"]} 条。'
                f'全量溯源至 CP-SAT 严格 INFEASIBLE，摆块出割 0 条。单线程叶割抽样通过 {audit["cold"]}/{audit["sample"]}，'
                f'全部大区割通过 {audit["macro_pass"]}/{audit["macro"]}。拓扑证否仅限当前叶数和切树分法域。')
    body.append(f'逐图重跑 `endfield-sim --走 0`，共 {sum(audit["maps"].values())} 张通过。'
                f'分类计数为 '+ '、'.join(f"{k} {v} 张" for k,v in audit["maps"].items())+'。')
    body.append("[零步重验](复核/验图.json) · [割源与门禁](复核/独立复核.json) · [叶割抽样](复核/抽样冷核.json) · [大区冷证](复核/大区冷核.json) · [完整统计](复核/七代对照数据.json) · [席位、源码指纹与搜索状态](复核/逐档汇总.json)")
    if not any(stats[c]["successes"] for c in cases if c.startswith("219")):
        body.append("219 台预算内未获得整厂施工，双品产率和满仓恢复无实测值。")
    body.extend(["## 调度回归与实测口径",
                 "首批（运行根的 `正式四档`）暴露出主攻临近阶段截止时的空转。固定预留 15 秒使若干外轮没有可用的叶搜索时间。修正时保留该批源码快照与原始现场，停止尚在运行的 44-2，四案从空的新批割库和实物库重跑。七代表仅使用定稿批次。首批 44-3 已拼齐三个区，整厂接缝未通过。首批两档 219 的单轮覆盖峰值分别为 12 和 9 台。",
                 "归档 44-3 第 45 轮使用原定口合同、原邻桩和原相邻叶做了单独回归。新封口器通过了原来卡在试箱枚举的末叶，并将该轮 17 台大区重拼通过。该回归不计入四档正式覆盖。"])
    regression = HERE/"复核"/"归档末叶回归.json"
    if regression.is_file():
        rr=read(regression)
        seams="、".join(f'{v["matched"]}/{v["left"]}' for v in rr["interfaces"])
        body.append(f'独立回放时末叶 CP-SAT 为 {rr["cp"]["status"]}，'
                    f'6 台叶借 1 根真邻桩通过零步。重新拼成的 17 台区与另外两个原归档区摆在一起时，'
                    f'两道外缝的格位、货速及方向实际匹配数分别为 {seams}。'
                    '[大区图](真图/归档回归/44-3-轮45/零步图.png) · [回归账本](复核/归档末叶回归.json)')
    compression = RUN/"归档回归/缩框/回归.json"
    if compression.exists():
        old_compressions=read(compression)
        tested=[(r,a) for r in old_compressions for a in r["attempts"] if a["passed"]]
        copyfile(compression,HERE/"复核/归档缩框回归.json")
        excluded=[r for r in old_compressions if not r["eligible"]]
        if excluded:
            body.append("归档整图的源分叶有超限记录，无法原样用作本代的已验大区。"
                        +"、".join(f'{r["width"]}×36 的最大叶机身为 {r["max_body"]} 格' for r in excluded)+"。")
        if tested:
            r,entry=min(tested,key=lambda pair:pair[1]["width"])
            src=RUN/entry["replay"]["path"]
            target=Path(r["case"])/f'{r["width"]}至{entry["width"]}'
            export_map("归档缩框回归",src,target)
            body.append(f'另对第六代已验整图做了独立缩框回归。保留源分叶机身均不超过 108 格的施工，'
                        f'最小结果为 {entry["width"]}×36，由 {r["width"]} 列整图收缩并重验全部连接得到。'
                        '该图单列为历史回放。'
                        f'[缩框图](真图/归档缩框回归/{target}/零步图.png) · [逐项回归](复核/归档缩框回归.json)')
    stems = HERE/"复核/绕桩同施工对照.json"
    if stems.is_file() and all(v["sources"]["physical_u.py"] == digest((HERE/"复核/定稿源码/physical_u.py").read_text()) for v in casebook.values()):
        body.append("定稿四档使用同一份封口代码。44-3 有四次主问已达 OPTIMAL，"
                    "封口清单仍在叶框外出现重叠，均未计作正例。四案退出后补入了一次有借桩时的外部引线回退。"
                    "回放保留原 CP 候选的全部机位、内线路和邻桩，用互不重叠的路径绕桩再接试箱。同一份五台叶在正式入口通过零步。"
                    "这次补封单列，四档耗时、覆盖与割数取自原快照。"
                    "[定稿封口源码](复核/定稿源码/physical_u.py) · [原施工](复核/借桩原施工.json) · [同施工对照](复核/绕桩同施工对照.json)")
    tested=HERE/"复核/回归测试.log"
    if tested.is_file() and tested.read_text().rstrip().endswith("OK"):
        body.append("[真实合同与封口回归测试记录](复核/回归测试.log)")
    (HERE/"报告.md").write_text("\n\n".join(body)+"\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("batch")
    p.add_argument("--保存真图",action="store_true")
    args=p.parse_args()
    stats = collect(args.batch, args.保存真图)
    if args.保存真图:
        report(args.batch,stats)
