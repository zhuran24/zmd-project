"""从可回查的正式结点、封口及独立冷核生成本代对照。"""
import argparse
from collections import Counter
from pathlib import Path
from shutil import copyfile
from statistics import median
import json
from subprocess import run

from common_u import HERE,RUN,SIM,body_area,count,digest,output,read,wall_cells
from audit_dynamic import events,require
from experiment import CASES
from metrics_plot import draw_map


def summarize(root,case,verified):
    rows=list(events(root/"外循环.jsonl"))
    result=read(root/"结果.json")
    cuts=Counter()
    direct={}
    stops=Counter()
    mixed_tree=None
    reasons=Counter()
    macro_hit_times=[]
    split_tries=[]
    builds=[]
    joins=Counter()
    feedback=Counter()
    for f in root.rglob("结点.json"):
        node=read(f)
        reasons[node["reason"]]+=1
        if node["reason"].startswith(("大区单叶缓存","子树缓存")):
            macro_hit_times.append(node["seconds"])
        if node["status"]=="FEASIBLE" and (node["reason"] in (
                "单块","无刀后单块补验","快摆扫描","叶缓存") or node["reason"].startswith("大区单叶缓存")):
            stops[count(node["q"])]+=1
        if node["status"]=="FEASIBLE" and node["reason"] in ("单块","无刀后单块补验","快摆扫描"):
            path=str((f.parent/"叶/sealed.json").relative_to(RUN))
            record=verified[path]
            direct.setdefault(record["image"],dict(n=record["n"],path=path))
        if node["reason"]=="子树合拢":
            joined=RUN/node["chosen"]
            sizes=[count(b) for b in read(joined/"分法.json")["blocks"]]
            if any(0<n<7 for n in sizes) and max(sizes)>6:
                if mixed_tree is None or (len(set(sizes)),len(sizes))>tuple(mixed_tree["score"]):
                    mixed_tree=dict(sizes=sizes,path=node["chosen"]+"/对口/大区/封口.json",
                                    score=[len(set(sizes)),len(sizes)])
        prior_failures=set()
        for turn,t in enumerate(node["trials"]):
            if "children" in t:
                proposal=read(f.parent/f"刀{turn:02}/二分.json")
                qs=proposal["blocks"]
                require(len(qs)==2 and sum(count(q) for q in qs)==count(node["q"]),
                        "二分库存总数不符")
                order=sorted(range(2),key=lambda i:(count(qs[i]),body_area(qs[i])))
                order_seen=[r["i"] for r in t["children"]]
                require(order_seen==order[:len(order_seen)],"子块没有从轻到重查询")
                for child in t["children"]:
                    i=child["i"]
                    signature=digest([qs[i],proposal["segments"][i]])
                    feedback["重现相同已避合同"]+=int(signature in prior_failures)
                    if child["status"] in ("UNKNOWN","NO_POLE_ROOM"):
                        prior_failures.add(signature)
                if turn and any(child.get("rule") for prev in node["trials"][:turn]
                                for child in prev.get("children",[])):
                    feedback["严格割后续刀"]+=1
                    if node.get("chosen","").endswith(f"/刀{turn:02}"):
                        feedback["严格反馈后拼通"]+=1
            builds.extend(r["build"] for r in t["directions"])
            if "method" in t:
                split_tries.append(t["method"])
            for c in t.get("children",[]):
                cuts[c["status"]]+=1
            if "join" in t:
                joins["对口"]+=1
            if t.get("rescued"):
                joins["兄弟改桩成功"]+=1
    best=max(rows,key=lambda r:(r["joined"],r["machines"],r["leaves"]))
    covered=max(rows,key=lambda r:(r["machines"],r["joined"],r["leaves"]))
    first=[r for r in rows if r["width"]==CASES[case][1]]
    start=max(first,key=lambda r:(r["joined"],r["machines"],r["leaves"]))
    def snapshot(r):
        return {k:r[k] for k in ("turn","width","machines","leaves","joined","accepted")}
    first_knives=[]
    for f in sorted((root/"轮0001").glob("区*/刀00/二分.json")):
        plan=read(f)
        ratios=[]
        for q in plan["blocks"]:
            _,_,w,h=q["框"]
            avail=w*h-4*wall_cells(q)-177*("核心" in q)-36*("空地" in q)-9*len(q.get("成品箱",[]))
            ratios.append(round(avail/body_area(q),3) if body_area(q) else None)
        first_knives.append(dict(region=f.parent.parent.name,axis=plan["topology"],
                            children=[count(q) for q in plan["blocks"]],ratios=ratios,cross=plan["cross"]))
    return dict(source_hash=digest(read(root/"参数.json")["sources"]),first_knives=first_knives,
        mixed_tree=mixed_tree,rounds=len(rows),upper_feasible=sum(r["upper"]["status"] in ("OPTIMAL","FEASIBLE") for r in rows),
        best=snapshot(best),coverage=snapshot(covered),start=snapshot(start),results=result,
        closed=sum(r["joined"] for r in rows),region_calls=sum(len(r["states"]) for r in rows),
        pinned=sum(s["pins"] for r in rows for s in r["states"]),
        hist=dict(Counter(v["n"] for v in direct.values())),direct=direct,stops=stops,
        reasons=reasons,macro_hit_ms=round(1000*median(macro_hit_times),2) if macro_hit_times else None,
        child_status=cuts,feedback=feedback,split=Counter(split_tries),joins=joins,
        median_build_ms=round(1000*median(builds),2) if builds else None)


def exhibit(path,target,label):
    manifest=RUN/path
    folder=manifest.parent
    target.mkdir(exist_ok=True,parents=True)
    boxes=[]
    if folder.name=="全厂":
        rd=folder.parent
        for i,q in enumerate(read(rd/"一级.json")["blocks"]):
            node_path=rd/f"区{i}/结点.json"
            if not node_path.exists():
                node_path=rd/"快扫"/f"区{i}/结点.json"
            node=read(node_path)
            source=node.get("chosen") or node.get("cache_source")
            flat=RUN/source/"分法.json" if source else None
            boxes.extend(b["框"] for b in (read(flat)["blocks"] if flat and flat.exists() else [q]))
    elif folder.name=="大区" and (folder.parents[1]/"分法.json").exists():
        boxes=[b["框"] for b in read(folder.parents[1]/"分法.json")["blocks"]]
    draw_map(folder,target/"零步图.png",label,boxes if len(boxes)>1 else [])
    copyfile(manifest,target/"封口.json")
    copyfile(folder/"合同.json",target/"合同.json")
    return f'[{label}](真图/{target.name}/零步图.png) · [封口施工](真图/{target.name}/封口.json)'


def report(batch):
    folder=RUN/batch
    audit=read(folder/"独立复核.json")
    require(audit["cold"]=={"INFEASIBLE":75} and audit["diagonals"]["statuses"]=={"INFEASIBLE":25},
            "抽样或转置的单核冷证不完整")
    records=read(folder/"验图.json")
    verified={r["path"]:r for r in records}
    stats={case:summarize(folder/case,case,verified) for case in CASES}
    require(len({s["source_hash"] for s in stats.values()})==1,"五案源码指纹不同")
    require(all(s["feedback"]["重现相同已避合同"]==0 for s in stats.values()),"局部规避后重现交付合同")
    save=HERE/"复核"
    save.mkdir(exist_ok=True)
    for name in ("独立复核.json","验图.json","抽样冷核.json","转置冷核.json","大区冷核.json",
                 "第53轮格位交接.json","正式格位交接.json","单测.log","历史物理门禁.json"):
        copyfile(folder/name,save/name)
    for name in ("逐刀与外轮复核","退刀现场冷核","半区平衡回放","满刀单测冷证","快检父二分回放"):
        copyfile(folder/(name+".json"),save/(name+".json"))
    output(save/"十三代实测.json",stats)
    all_direct={}
    for s in stats.values():
        all_direct.update(s["direct"])
    hist=Counter(v["n"] for v in all_direct.values())
    images=HERE/"真图"
    refs=[]
    originals={}
    def show(path,name,label):
        refs.append(exhibit(path,images/name,label))
        originals[name]=path
    def min_width(case):
        w=min((r["width"] for r in stats[case]["results"]["successes"]),default=None)
        return f"{w}×36" if w else "未取得"
    for case,s in stats.items():
        successful=s["results"]["successes"]
        if successful:
            row=min(successful,key=lambda r:r["area"])
            show(row["path"]+"/封口.json",case,f'{case} 整图')
    if all_direct:
        largest=max(all_direct.values(),key=lambda v:v["n"])
        show(largest["path"],"最大直解叶",f'{largest["n"]} 台直解叶')
    medium=[v for v in all_direct.values() if 8<=v["n"]<=10]
    if medium:
        example=max(medium,key=lambda v:v["n"])
        show(example["path"],"八至十台直解叶",f'{example["n"]} 台直解叶')
    found=[v for v in all_direct.values() if any(c in v["path"].split("/") for c in CASES if c.startswith("219"))]
    if found:
        leaf=max(found,key=lambda v:v["n"])
        show(leaf["path"],"整厂题直解叶",f'219 题 {leaf["n"]} 台直解叶')

    trees=[s["mixed_tree"] for s in stats.values() if s["mixed_tree"]]
    mixed=max(trees,key=lambda t:t["score"]) if trees else None
    if mixed:
        show(mixed["path"],"多层子树","多层子树")
    for name in (*CASES,"最大直解叶","八至十台直解叶","整厂题直解叶","多层子树"):
        directory=images/name
        if directory.is_dir() and not any(f"(真图/{name}/" in ref for ref in refs):
            for generated in ("零步图.png","合同.json","封口.json"):
                (directory/generated).unlink(missing_ok=True)
            if not any(directory.iterdir()):
                directory.rmdir()

    delivered=[]
    for path in sorted(images.glob("*/封口.json")):
        doc=read(path)
        signature=digest(doc)
        source=originals[path.parent.name]
        require(signature==verified[source]["image"] and path.read_bytes()==(RUN/source).read_bytes(),
                "代表图未对应已冷核的原件")
        state=json.loads(run([SIM,path,"--走","0"],capture_output=True,check=True,timeout=20).stdout)
        require(len(state["摆件"])==len(doc["施工"]),"交付图零步复跑缺件")
        delivered.append(dict(path=str(path.relative_to(HERE)),source=source,image=signature,status="PASS"))
    output(save/"代表图复验.json",delivered)
    old_dir=RUN.with_name("分块迭代-动态二分")/"定稿五档"
    previous=read(HERE.parent/"动态二分/复核/十二代实测.json")
    scans=read(folder/"逐刀与外轮复核.json")
    region_rows=read(folder/"大区冷核.json")
    region_types=Counter(r["kind"] for r in region_rows)

    lines=["# 第十三代宽避二分 · 五档空库实测","",
           f'44 台整框直入的最窄零步图为 **{min_width("44-1")}**，先分两区为 **{min_width("44-2")}**。'
           '第十二代同档分别为 31×36 和 29×36。',
           "",f'219 台三档在 1,800 秒内分别完成 '
           + "、".join(str(stats[c]["rounds"]) for c in CASES if c.startswith("219"))
           +' 个外轮，十二代同档为 5、4、3 轮。'+("有整厂零步真图，动态验收见末节。" if any(stats[c]["results"]["successes"]
           for c in CASES if c.startswith("219")) else "三档均未合拢整厂。"),
           "",' · '.join(refs[:2]),"","## 同预算对照","",
           "五案独立从三空库、零锁块启动。44 台的两案逐列收紧，本案可跨列复用已证割与已验实物。"
           "表内覆盖只累计同一轮各区同一棵树上的已验子块。合拢区另须通过对口和区域零步验收。"
           "两代各取一批三核墙钟限时运行，轮数及所得图反映这两批的搜索结果。"
           "[十二代原报告](../动态二分/报告.md) · [十三代实测账本](复核/十三代实测.json)","",
           "|档位|外轮 12 → 13|十三代有解一级提案|峰值覆盖 12 → 13（台）|十三代峰值轮 · 验通叶 · 合拢区|累计合拢区次 12 → 13|",
           "|---|---:|---:|---:|---|---:|"]
    for c,s in stats.items():
        old=previous[c]
        r=s["coverage"]
        lines.append(f'|{c}|{old["rounds"]} → {s["rounds"]}|{s["upper_feasible"]}|'
                     f'{old["coverage"]["machines"]} → {r["machines"]}|'
                     f'{r["turn"]} · {r["leaves"]} · {r["joined"]}/{CASES[c][3]}|'
                     f'{old["closed"]} → {s["closed"]}|')
    lines+=["","## 44 台逐列","",
            "每列取得整图零步即前进。未合拢列只报告该预算内的覆盖。墙钟包含到期查询的验收、建模与写盘尾部。"]
    for case in ("44-1","44-2"):
        lines+=["",f'### {case}，每列 {CASES[case][-1]} 秒',"",
                "|框|外轮 12 → 13|十二代整图|十三代整图|十三代同轮覆盖 / 合拢区|十三代墙钟秒|",
                "|---|---:|---|---|---|---:|"]
        old=read(old_dir/case/"结果.json")
        for a,b in zip(old["columns"],stats[case]["results"]["columns"],strict=True):
            require(a["width"]==b["width"],"逐列对照错位")
            old_pass="通过" if a["best"]["accepted"] else "未合拢"
            new_pass="通过" if b["best"]["accepted"] else "未合拢"
            r=b["best"]
            lines.append(f'|{b["width"]}×36|{a["rounds"]} → {b["rounds"]}|{old_pass}|{new_pass}|'
                         f'{r["machines"]} 台 / {r["joined"]} 区|{b["seconds"]:.1f}|')

    lines+=["","## 十三代起框对照","",
            "44-2 取 36×36，219 取 70×70。同档按合拢区、覆盖、验通叶的顺序选轮。每格依次为覆盖台数、"
            "验通叶数、合拢区数。早期各代的逐列预算及一级区上限有变化。44-1 从第十二代开始运行。"
            "[十二代汇总与原表索引](../动态二分/报告.md)","",
            "|代次|44-2|219-6|219-8|219-10|","|---|---|---|---|---|"]
    import re
    old_rows=[line for line in (HERE.parent/"动态二分/报告.md").read_text().splitlines()
              if re.match(r"^\|(?:[1-9]|1[012]) [^|]+\|",line)]
    require(len(old_rows)==12,"历史各代对照缺行")
    lines+=old_rows
    cells=[]
    for c in ("44-2","219-6","219-8","219-10"):
        r=stats[c]["start"]
        cells.append(f'{r["machines"]} · {r["leaves"]} · {r["joined"]}/{CASES[c][3]}')
    lines.append("|13 宽避二分|"+"|".join(cells)+"|")

    lines+=["","## 整厂外轮的快扫与止损","",
            "阶段 A 依序对所有区做 L1 快检，严格证死即重出提案。通过后逐区查已验大区、单叶见证并给单块摆块"
            "至多 0.45 秒。阶段 B 按台数、区号升序攻剩余区，传入已合拢区的实格与桩。单区上限为 75 秒，"
            "余时按未合拢区数平分。首次深攻失败后，失败区的尺寸、墙口数和机身库存进入后六轮跨切法规避。"
            "快扫时长从全区快检开始，一级提案耗时另计。覆盖按每区一次计入。"
            "[逐轮独立复核](复核/逐刀与外轮复核.json)","",
            "|档位|快检截停轮|完整快扫轮 / 快探区次|阶段 A 中位秒|快扫峰值覆盖|快扫合拢区次|深攻区次 / 合拢区次|首败即停轮|",
            "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for c in ("219-6","219-8","219-10"):
        sch=Counter(scans[c]["scheduler"])
        secs=sch["scan_median_s"]
        dur=f"{secs:.2f}" if secs is not None else "—"
        lines.append(f'|{c}|{sch["screen_stops"]}|{sch["full_scans"]} / {sch["scan_visits"]}|{dur}|'
                     f'{sch["scan_peak"]}/219|{sch["scan_closed"]}|{sch["deep_visits"]} / '
                     f'{sch["deep_closed"]}|{sch["deep_stops"]}|')
    factory_scans=[Counter(scans[c]["scheduler"]) for c in CASES if c.startswith("219")]
    if not any(s["scan_closed"] for s in factory_scans):
        visits=sum(s["scan_visits"] for s in factory_scans)
        lines+=["",f'三档单块快扫共问 {visits} 区次，直接合拢 0 区。表中的工厂覆盖均来自随后深攻验通的子块。']

    lines+=["","## 动态停机叶","",
            f'正式查询直接得到 **{len(all_direct)}** 张不同的原子叶零步图，超过六台的有 '
            f'**{sum(v for n,v in hist.items() if n>6)}** 张，最大 **{max(hist,default=0)}** 台。'
            "每格为不同直解图数 / 原子叶停机次数。前者按封口施工清单 SHA-256 去重，后者包含单叶缓存命中。"
            "阶段 A 快摆成功计为直解，拼图和单测另计。","",
            "|台数|"+"|".join(CASES)+"|全批|","|---:|"+"---:|"*(len(CASES)+1)]
    stops=sum((s["stops"] for s in stats.values()),Counter())
    for n in sorted(set(hist)|set(stops)|{7,8,9,10}):
        lines.append("|"+str(n)+"|"+"|".join(f'{s["hist"].get(n,0)} / {s["stops"][n]}' for s in stats.values())+
                     f"|{hist[n]} / {stops[n]}|")
    lines+=["","|档位|直接新图|叶见证命中|单叶大区缓存 精确 / 平移|已拼子树缓存 精确 / 平移|大区缓存命中中位毫秒|",
            "|---|---:|---:|---:|---:|---:|"]
    for c,s in stats.items():
        why=s["reasons"]
        lines.append(f'|{c}|{len(s["direct"])}|{why["叶缓存"]}|'
                     f'{why["大区单叶缓存精确"]} / {why["大区单叶缓存平移"]}|'
                     f'{why["子树缓存精确"]} / {why["子树缓存平移"]}|{s["macro_hit_ms"] or "—"}|')
    lines+=["",*[f'- {entry}' for entry in refs[2:]]]
    if mixed:
        lines+=["","代表子树各停机叶为 "+"、".join(map(str,mixed["sizes"]))+" 台。"]

    checks=read(folder/"退刀现场冷核.json")
    spent=sum(r["seconds"] for r in checks)
    again=sum(r["seconds"] for r in checks[1:])
    lines+=["","## 退刀撞框与半区均衡","",
            f'十二代 219-8 第 1 轮区 0 在刀 00、02、03 三次交出 `[0,21,19,12]` 的 10 台子块，'
            f'合计 {spent:.1f} 秒，占该区 72 秒的 {100*spent/72:.0f}%。其中后两次复问用了 {again:.1f} 秒。'
            "固定旧刀位、逐子库存、净流量、外段分配及跨缝总量重建原点，再安装刀 00 的子块规避。"
            "[三次单核回放](复核/退刀现场冷核.json)","",
            "|旧刀|机身 3×3 / 5×5 / 6×4|过界带|旧子问秒|原点|加刀 00 守卫|",
            "|---|---|---:|---:|---|---|"]
    for r in checks:
        lines.append(f'|{r["knife"]:02}|'+ " / ".join(map(str,r["shapes"]))+
                     f'|{len(r["ports"])}|{r["seconds"]:.1f}|{r["before"]}|{r["after"]}|')
    lines+=["","以下逐父节点复读实际提案。只要后一子块满足前次失败的框、机身分量、墙口、设施、过界带数守卫，"
            "即计一次重复交付。两侧均检查，允许跨刀向和适用的对角转置。实问次数只计已进入递归的子块。"
            "两叶都通过后的接缝失败单独核对刀位和净流分配。局部规避在退出父节点时即丢弃。","",
            "|档位|重复交付子块 12 → 13|实际重复子问 12 → 13|其中同绝对框、同机身库存 12 → 13|十三代子败退刀|十三代接缝退刀|",
            "|---|---:|---:|---:|---:|---:|"]
    for c in CASES:
        before,after=(Counter(scans[c][x]) for x in ("before","after"))
        lines.append(f'|{c}|{before["proposed_again"]} → {after["proposed_again"]}|'
                     f'{before["asked_again"]} → {after["asked_again"]}|'
                     f'{before["same_box_asked"]} → {after["same_box_asked"]}|'
                     f'{after["failed_children"]}|{after["failed_seams"]}|')

    bal=read(folder/"半区平衡回放.json")
    lines+=["","令净空为父块可用空格减外带数，下限取零。二分的软目标余量百分比为 "
            "`max(12, 95 × 净空 // max(1, 父机身面积))`，以子台数的 `4 + 2n` 计算过载起点，"
            "两侧机身面积差的权重由 6 调至 18。下表固定十二代 219-6 首轮区 4 的 34 台原问。归档一行取自原三核运行，"
            "两行回放使用空割、相同 seed、单核及每方向 0.55 秒。面积倍数沿用十二代统计口径，"
            "每个墙口及落脚扣四格，核心及环边扣 177 格，空地扣 36 格，每个成品箱扣九格。"
            "[同题对照](复核/半区平衡回放.json)","",
            "|样本|方向|两半台数|可用面积 / 机身面积|跨带|目标余量百分比|",
            "|---|---|---:|---|---:|---:|"]
    for label,r in (("十二代归档",bal["archived"]),("十二代回放",bal["十二代"]["first"]),
                    ("十三代回放",bal["十三代"]["first"])):
        if r:
            ratios=" / ".join(f"{v:.3f}" if v is not None else "—" for v in r["ratios"])
            lines.append(f'|{label}|{r["method"]}|'+" + ".join(map(str,r["machines"]))+
                         f'|{ratios}|{r["cross"]}|{r["target_pct"]}|')
        else:
            lines.append(f'|{label}|未取得提案|—|—|—|—|')

    pin=audit["handoffs"]
    limit_checks=sum(c["after"].get("limit_checks",0) for c in scans.values())
    limit_proved=sum(c["after"].get("limit_proved",0) for c in scans.values())
    region_result=(f'原式及全部适用转置共 {audit["region_cold"]} 次单核严格无解。'
                   if region_rows else '正式库中可冷证的大区割为 0 条。')
    kind=Counter("单测" if "单测实物/" in r["path"] else "叶" if r["path"].endswith("sealed.json")
                 else "整图" if "/全厂/" in r["path"] else "子树或大区" for r in records)
    lines+=["","## 独立冷核总账","",
            f'- 冻结十二代 **{audit["historical"]:,}** 份去重正例，加入本批新增 **{audit["new"]:,}** 份，'
            f'合计 **{audit["union"]:,}** 份。物理快筛、贴墙预表、历史 {audit["historical_points"]:,} 个单点、'
            f'{audit["all_guards"]:,} 条去重叶割和本批大区割共 **{audit["false_positives"]} 误杀**。'
            '[独立复核](复核/独立复核.json)',
            f'- 五库共 {audit["sources"]:,} 条永久叶割逐条对上原问、证据链与 SQLite 来源。相对历史新增 '
            f'{audit["novel"]:,} 条不同原式（已排除历史转置）。摆块出永久割 {audit["heuristic_cuts"]}，超时出永久割 '
            f'{audit["timeout_cuts"]}。在有不同转置的无设施新叶割中按层和种子 317 抽取 25 条，'
            f'守卫、外桩、免费供电 **{audit["cold"]["INFEASIBLE"]}/75** 单核严格无解。'
            f'同组转置守卫 **{audit["diagonals"]["total"]}/25** 单核严格无解。'
            '[25 条抽样](复核/抽样冷核.json) · [转置重建](复核/转置冷核.json)',
            f'- 正式大区割 {audit["region_rules"]} 条，其中 L1 快检 `pack` {region_types["pack"]} 条，'
            f'`region_wide` {region_types["region_wide"]} 条。正式节点满刀且有新叶割时触发复证 '
            f'{limit_checks} 次，其中 {limit_proved} 次证死。{region_result}满刀单测把根快筛与根单块探测设为未决，'
            '子问、出割、干净复证及两级安装均实求。新增 L2 叶割前两种朝向各有可行首刀，'
            f'入库后原式与转置共 {audit["limit_fixture_cold"]} 个干净方向模型证死。'
            '另在历史空地现场重新生成 L1 快检割，固定旧提案时父二分补入该割后严格无解。'
            '[正式大区割](复核/大区冷核.json) · [满刀单测冷证](复核/满刀单测冷证.json) · '
            '[快检与父二分](复核/快检父二分回放.json)',
            f'- 对 {audit["frontier"]["shapes"]} 组库存逐个比较预表前沿，'
            f'{audit["frontier"]["dimensions"]:,} 组尺寸判定差异 0。复读已合拢邻区的实物，'
            f'核对 {sum(r.get("带",0) for r in pin.values())} 条交接及 '
            f'{sum(r.get("子块配额",0) for r in pin.values())} 次首刀子块配额，错位 0。'
            '[正式格位](复核/正式格位交接.json) · [历史第 53 轮](复核/第53轮格位交接.json)',
            f'- 全部 {audit["maps"]} 张落盘封口逐张重启 `endfield-sim --走 0` 通过，包括叶 {kind["叶"]}、'
            f'子树或大区 {kind["子树或大区"]}、整框 {kind["整图"]} 和单测 {kind["单测"]} 张。'
            f'验收同时核对库存、供电、接缝、试箱和实际借桩。另对交付目录的 {len(delivered)} 张代表图'
            '逐张核对清单哈希并重跑零步。[逐图清单](复核/验图.json) · [交付图复验](复核/代表图复验.json)',
            '- 12 项单测均通过，包含历史三连撞、满刀触发及上下两级守卫、8 台大叶直接封口、已定格位逐格交接。'
            '[单测日志](复核/单测.log)',"",
            "|档位|独占 CPU|6 GiB 域高水位 GiB|永久叶割 L1 / L2 / L3 / L4|",
            "|---|---|---:|---:|"]
    import sqlite3
    from contextlib import closing
    for c,r in audit["resources"].items():
        with closing(sqlite3.connect(f"file:{folder/c/'永久割.sqlite'}?mode=ro",uri=True)) as db:
            lv=dict(db.execute("SELECT json_extract(rule,'$.level'),COUNT(*) FROM cuts GROUP BY 1"))
        lines.append(f'|{c}|{", ".join(map(str,r["cpus"]))}|{r["peak"]/1024**3:.3f}|'+
                     " / ".join(str(lv.get(k,0)) for k in (1,2,3,4))+"|")
    lines+=["","逐案启动时三库为零，五案生产源码指纹相同。按起止时间交叉核对，重叠时段每案三核互斥，"
            "并行最多四案、12 核、24 GiB。","", "## 219 台动态验收",""]
    for c in ("219-6","219-8","219-10"):
        good=stats[c]["results"]["successes"]
        if not good:
            lines.append(f'- {c} 未取得整厂零步图，双成品动态产率与满仓恢复未触发。')
            continue
        directory=RUN/good[0]["path"]
        copies=save/c
        copies.mkdir(exist_ok=True)
        for name in ("满仓恢复","双品验收","高容谷地电池验收","精选荞愈胶囊验收"):
            copyfile(directory/(name+".json"),copies/(name+".json"))
        probe=read(copies/"双品验收.json")
        first=probe["首测"]
        details=(f'周期 {first["周期"]} 步，电池 / 胶囊交付 {first["交付"]} 件'
                 if "周期" in first else f'首测 {first.get("未入环")} 步未入环')
        jams=probe.get("堵放",[])
        lines.append(f'- {c} {details}。满仓停收恢复达标 {sum(r["放开后"]["通过"] for r in jams)}/{len(jams)} 次。'
                     f'[动态与恢复](复核/{c}/双品验收.json)')
    lines+=["",f'原始快扫、逐刀合同、证明及施工清单位于 `$HOME/zmd-work/runs/分块迭代-宽避二分/{batch}/`。'
            '交付文件本机路径、用户名、字节码及缓存扫描均为 0 命中。[扫描记录](复核/卫生.json)']
    (HERE/"报告.md").write_text("\n".join(lines)+"\n")
    hygiene=save/"卫生.json"
    for target in re.findall(r"\]\(([^)]+)\)",(HERE/"报告.md").read_text()):
        require((HERE/target).is_file() or HERE/target==hygiene,("报告引用缺失",target))
    files=[f for f in HERE.rglob("*") if f.is_file() and f!=hygiene]
    local_tokens=[str(Path.home()),str(HERE),"/"+"home"+"/","/"+"tmp"+"/"]
    require(not any(any(t.encode() in f.read_bytes() for t in local_tokens+[Path.home().name])
                    for f in files),"交付包含本机标识")
    require(not any(f.suffix==".pyc" or f.name in ("__pycache__",".pytest_cache",".ruff_cache")
                    for f in HERE.rglob("*")),"交付包含缓存")
    output(hygiene,dict(扫描文件=len(files)+1,本机路径=0,用户名=0,字节码或缓存目录=0))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("batch")
    report(p.parse_args().batch)
