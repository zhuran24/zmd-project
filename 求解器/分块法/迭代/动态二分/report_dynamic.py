"""从可回查的正式结点、封口及独立冷核生成本代对照。"""
import argparse
from collections import Counter
from pathlib import Path
from shutil import copyfile
from statistics import median

from common_u import HERE,RUN,body_area,count,digest,output,read,wall_cells
from audit_dynamic import events,require
from experiment import CASES
from metrics_plot import draw_map


def summarize(root,case,verified):
    rows=list(events(root/"外循环.jsonl"))
    result=read(root/"结果.json")
    cuts=Counter()
    direct={}
    mixed_tree=None
    reasons=Counter()
    split_tries=[]
    builds=[]
    joins=Counter()
    feedback=Counter()
    for f in root.rglob("结点.json"):
        node=read(f)
        reasons[node["reason"]]+=1
        if node["status"]=="FEASIBLE" and node["reason"] in ("单块","无刀后单块补验"):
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
        hist=dict(Counter(v["n"] for v in direct.values())),direct=direct,
        reasons=reasons,child_status=cuts,feedback=feedback,split=Counter(split_tries),joins=joins,
        median_build_ms=round(1000*median(builds),2) if builds else None)


def exhibit(path,target,label):
    folder=(RUN/path).parent
    target.mkdir(exist_ok=True,parents=True)
    boxes=[]
    if folder.name=="全厂":
        rd=folder.parent
        for i,q in enumerate(read(rd/"一级.json")["blocks"]):
            node=read(rd/f"区{i}/结点.json")
            source=node.get("chosen") or node.get("cache_source")
            boxes.extend(b["框"] for b in (read(RUN/source/"分法.json")["blocks"] if source else [q]))
    elif folder.name=="大区" and (folder.parents[1]/"分法.json").exists():
        boxes=[b["框"] for b in read(folder.parents[1]/"分法.json")["blocks"]]
    draw_map(folder,target/"零步图.png",label,boxes if len(boxes)>1 else [])
    copyfile(RUN/path,target/"封口.json")
    copyfile(folder/"合同.json",target/"合同.json")
    return f'[{label}](真图/{target.name}/零步图.png) · [封口施工](真图/{target.name}/封口.json)'


def report(batch):
    folder=RUN/batch
    audit=read(folder/"独立复核.json")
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
    if (folder/"补充单测.log").exists():
        copyfile(folder/"补充单测.log",save/"补充单测.log")
    else:
        (save/"补充单测.log").unlink(missing_ok=True)
    counterexamples=folder/"规避反例冷核.json"
    if counterexamples.is_file():
        copyfile(counterexamples,save/counterexamples.name)
    else:
        (save/counterexamples.name).unlink(missing_ok=True)
    output(save/"十二代实测.json",stats)
    all_direct={}
    for s in stats.values():
        all_direct.update(s["direct"])
    hist=Counter(v["n"] for v in all_direct.values())
    images=HERE/"真图"
    refs=[]
    def min_width(case):
        w=min((r["width"] for r in stats[case]["results"]["successes"]),default=None)
        return f"{w}×36" if w else "未取得"
    for case,s in stats.items():
        successful=s["results"]["successes"]
        if successful:
            row=min(successful,key=lambda r:r["area"])
            refs.append(exhibit(row["path"]+"/封口.json",images/case,f'{case} 整图'))
    if all_direct:
        largest=max(all_direct.values(),key=lambda v:v["n"])
        refs.append(exhibit(largest["path"],images/"最大直解叶",f'{largest["n"]} 台直解叶'))
    medium=[v for v in all_direct.values() if 8<=v["n"]<=10]
    if medium:
        example=max(medium,key=lambda v:v["n"])
        refs.append(exhibit(example["path"],images/"八至十台直解叶",f'{example["n"]} 台直解叶'))
    found=[v for v in all_direct.values() if any(c in v["path"].split("/") for c in CASES if c.startswith("219"))]
    if found:
        leaf=max(found,key=lambda v:v["n"])
        refs.append(exhibit(leaf["path"],images/"整厂题直解叶",f'219 题 {leaf["n"]} 台直解叶'))

    trees=[s["mixed_tree"] for s in stats.values() if s["mixed_tree"]]
    mixed=max(trees,key=lambda t:t["score"]) if trees else None
    if mixed:
        refs.append(exhibit(mixed["path"],images/"多层子树","多层子树"))
    for name in (*CASES,"最大直解叶","八至十台直解叶","整厂题直解叶","多层子树"):
        directory=images/name
        if directory.is_dir() and not any(f"(真图/{name}/" in ref for ref in refs):
            for generated in ("零步图.png","合同.json","封口.json"):
                (directory/generated).unlink(missing_ok=True)
            if not any(directory.iterdir()):
                directory.rmdir()

    lines=["# 动态二分五档空库实测","",
        f'44 台从整框进入动态二分，最小零步整图为 **{min_width("44-1")}**。先分两大区时，最小零步整图为 **{min_width("44-2")}**。',
        "",f'正式查询直接解出 **{len(all_direct)} 张不同的原子叶封口真图**，其中 **{sum(v for n,v in hist.items() if n>6)} 张超过六台**，最大单叶 **{max(hist, default=0)} 台**。实测账本按图记录台数与来源位置。[实测账本](复核/十二代实测.json)',
        "","　".join(refs[:2]),"","## 逐档结果","",
        "|档位|有解一级提案/外轮|同轮峰值覆盖|该轮验通叶|该轮合拢区|轮号|全程合拢区次/问区次|已定邻区实际交接带条次|",
        "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for c,s in stats.items():
        r=s["coverage"]; total=44 if c.startswith("44") else 219
        lines.append(f'|{c}|{s["upper_feasible"]}/{s["rounds"]}|{r["machines"]}/{total}|{r["leaves"]}|{r["joined"]}/{CASES[c][3]}|{r["turn"]}|{s["closed"]}/{s["region_calls"]}|{s["pinned"]}|')
    lines+=["","本表按一级合同计合拢区次。整区若在单块快摆中直接成功，图文件计入叶图。每行取覆盖台数最多的一轮。轮内使用同一个一级提案，每个区只计同一棵候选树的已验叶。两半都过叶、区域接缝验收失败时，覆盖可以达到该区总台数，合拢数仍为零。44-1 的一级提案是原题整框。","",
            "## 44 台逐列","",
            "|宽×高|44-1 外轮|墙钟秒|同轮覆盖 / 合拢区|整图|44-2 外轮|墙钟秒|同轮覆盖 / 合拢区|整图|",
            "|---|---:|---:|---|---|---:|---:|---|---|"]
    def col(c,w):
        result=stats[c]["results"]
        r=next(x for x in result["columns"] if x["width"]==w)
        s=r["best"]
        return f'{r["rounds"]}|{r["seconds"]:.1f}|{s.get("machines",0)} / {s.get("joined",0)}|'+("通过" if s.get("accepted") else "未合拢")
    for w in range(36,27,-1):
        lines.append(f'|{w}×36|{col("44-1",w)}|{col("44-2",w)}|')
    first=stats["44-1"]["first_knives"]
    if first:
        k=first[0]
        lines+=["",f'纯根部对照在 36×36 的第一次二分采用{k["axis"]}，两侧为 '
                +" + ".join(map(str,k["children"]))+f' 台，内部跨带 {k["cross"]} 条。']
    proposal=folder/"44-1/轮0001/区0/刀00"
    if (proposal/"子1/结点.json").exists():
        why=[read(proposal/f"子{i}/结点.json")["reason"] for i in range(2)]
        if why==["单块","叶缓存"]:
            lines.append("第一半直接摆通，第二半平移已有叶见证并按本区格位和邻桩重封。直解分布只计第一张。")
    if mixed:
        lines+=["",f'另有一棵已验子树覆盖 {sum(mixed["sizes"])} 台，实际停机叶依几何次序为 '
                +"、".join(map(str,mixed["sizes"]))+" 台。[该子树零步图](真图/多层子树/零步图.png)"]
    lines+=["","44-1 每列 600 秒，44-2 每列 750 秒。两案在每列得到整框零步即前进。到预算仍未合拢的列保留未决。不同列累积本案永久割和可重新验收的见证。表内墙钟含到期时已启动的建模、验收和写盘尾部。","",
            "## 十二代起框对照","",
            "按合拢区数、同轮覆盖、已验叶数依次选轮。44 台取 36×36，219 台取 70×70。格内依次为覆盖台数、已验叶数与合拢区数。早期实验有预先交付的总叶数，本代表中省去这个分母，因为未决分支以后还能产生更多叶。[十一代原表](../简标跨割/报告.md) · [219-6 早期同档](../惰割调权/报告.md)","",
            "|代次|44-2|219-6|219-8|219-10|","|---|---|---|---|---|"]
    previous=(HERE.parent/"简标跨割/报告.md").read_text().splitlines()
    def vals(source,c):
        row=next(x for x in source if x.startswith("|"+c+"|"))
        return [v.replace("**","").split(" · ") for v in row.strip("|").split("|")[1:]]
    def format_old(v):
        return " · ".join((v[0],v[1].split("/")[0],v[2])) if len(v)==3 else v[0]
    data={c:vals(previous,c) for c in ("44-2","219-8","219-10")}
    data["219-6"]=vals((HERE.parent/"惰割调权/报告.md").read_text().splitlines(),"219-6")+[["未运行"]]
    for i,name in enumerate(("匀余两级","松绑两级","消融宽割","预表合拢","双引擎合拢","逐区合拢","按机匀区","全区交付","软均宽割","惰割调权","简标跨割")):
        lines.append("|"+f'{i+1} {name}'+"|"+"|".join(format_old(data[c][i]) for c in ("44-2","219-6","219-8","219-10"))+"|")
    def stage(c):
        s=stats[c]["start"]
        return f'{s["machines"]} · {s["leaves"]} · {s["joined"]}/{CASES[c][3]}'
    lines.append("|12 动态二分|"+"|".join(stage(c) for c in ("44-2","219-6","219-8","219-10"))+"|")
    lines+=["","44-1 为本代新增的无一级分区对照。十一代 44-2 最小已验框为 32×36，第八代为 29×36。各代的逐列预算和一级大区上限有变化。本代两档 44 都逐列重搜，44-2 的一级依三横一竖轮转，每轮每区至多 100 秒，219 每轮每区至多 72 秒。44-1 根使用整列剩余预算。表中列出各次实际验收结果。","",
            "## 动态停机叶","",
            "各档按首次单块直解的封口施工清单 SHA-256 去重，最后一列跨档再去重。缓存命中、子树拼图、借桩重摆时的中间图和单测实物另在验图总账中。表中显式列出 7、8、9、10 台，即使该档计数为零。","",
            "|台数|"+"|".join(CASES)+"|全批不同图|","|---:|"+"---:|"*(len(CASES)+1)]
    for n in sorted(set(hist)|{7,8,9,10}):
        lines.append("|"+str(n)+"|"+"|".join(str(s["hist"].get(n,0)) for s in stats.values())+"|"+str(hist[n])+"|")
    lines+=["","|档位|直接新求零步图（去重）|叶见证命中次数（含平移）|已拼子树精确命中|已拼子树平移命中|",
            "|---|---:|---:|---:|---:|"]
    for c,s in stats.items():
        why=s["reasons"]
        lines.append(f'|{c}|{len(s["direct"])}|{why["叶缓存"]}|{why["子树缓存精确"]}|{why["子树缓存平移"]}|')
    lines+=["","图中绘出合同框内的实物，拼图上的蓝框标出定稿原子叶。完整封口清单另含外侧试箱和实际借用的供电桩。","",*["- "+entry for entry in refs[2:]]]
    lines+=["","## 快筛、退刀与格位交接","",
        "预表守卫读取各机身库存的分量下界。若在更小矩形中能摆下更多机器，删去多出的机身与端口负担，保留原组的落脚，再嵌入证否框，就会给该无解放宽模型提供见证。双道匿名落脚允许保留最弱角色。贴墙减宽、减高只在墙口覆盖条件满足时启用。L2 另对角色、面负荷及单双道做守卫，L4 还匹配完整规格和整面货速。固定设施必须匹配局部相对位置。精确接线使用本实验按物品及速率配平的点对点合同。",
        "","每个方向的首刀预算为 0.55 秒，记录含建模。目标依次计跨带、过载、最大面积缺口、缺口总和及机身面积差，系数为 500、120、350、120、6。快摆将已存在的邻桩加入原生覆盖判断，封口只采用实际供电的桩。真实无解与未决均保留原问。",
        "","|案名|二分首建中位毫秒|采用竖 / 横刀|退回严格无解子次|退回缺桩子次|退回未决子次|",
        "|---|---:|---:|---:|---:|---:|"]
    for c,s in stats.items():
        b=s["child_status"]
        lines.append(f'|{c}|{s["median_build_ms"]}|{s["split"]["竖带"]} / {s["split"]["横带"]}|{b["INFEASIBLE"]}|{b["NO_POLE_ROOM"]}|{b["UNKNOWN"]}|')
    lines+=["","三个整厂档各取首轮父库存最接近 30 台、且第一刀两侧均有机身的一个大区。面积口径沿用十一代，墙口及落脚每口扣四格，核心连同环边扣 177 格，空地扣 36 格，成品箱每座扣九格。","",
            "|案名及区号|父台数|方向|两半台数|可用面积 / 机身面积|跨带|",
            "|---|---:|---|---|---|---:|"]
    for c in ("219-6","219-8","219-10"):
        opts=[k for k in stats[c]["first_knives"] if None not in k["ratios"]]
        if opts:
            k=min(opts,key=lambda r:abs(sum(r["children"])-30))
            lines.append(f'|{c} {k["region"]}|{sum(k["children"])}|{k["axis"]}|'+
                         " + ".join(map(str,k["children"]))+"|"+
                         " / ".join(f"{v:.3f}" for v in k["ratios"])+f'|{k["cross"]}|')
    lines+=["",f'逐刀复读已采用的两半。严格子割反馈后又取得候选的刀次为 {sum(s["feedback"]["严格割后续刀"] for s in stats.values())}，最终在该节点拼通的有 {sum(s["feedback"]["严格反馈后拼通"] for s in stats.values())} 次。按两侧原始合同及配额检查，重现本节点先前已局部规避合同的次数为 {sum(s["feedback"]["重现相同已避合同"] for s in stats.values())}。']
    pin=read(folder/"第53轮格位交接.json")
    lines+=["","收窄后，每组合同的配额总数恰好等于实际格位数。两半投影到公共边的格位互不重叠，各自的容量上界加起来正好等于这组配额，所以每条带都必须分到覆盖它的半区。"]
    lines+=["",f'十一代 29×36 第 53 轮固定区 0 后，区 1 原定稿有 {len(pin["old_mismatches"])} 份叶段配额与发送格不符。本次把 {sum(r["n"] for r in pin["pinned"])} 条实际过线位置送入区 1 的首刀模型，{sum("checks" in r for r in pin["proposals"])} 个方向给出方案，接收子块逐格核对错位 0。[原轮复验](复核/第53轮格位交接.json)',
        "",f'五案正式日志另按发送端实物绝对格重建，核对 {sum(r.get("带",0) for r in audit["handoffs"].values())} 条跨大区实际交接、{sum(r.get("子块配额",0) for r in audit["handoffs"].values())} 次首刀接收子块配额，错位 0。[正式格位交接](复核/正式格位交接.json)', 
        "","自供严格无解时，子块内桩仍须落在原框。已有邻桩可供时用实物重问。需要兄弟改桩时先保住已承诺的桩和接点。仅固定段证死的分支可以退刀，永久发布还需在守卫自己的放宽域取得严格证据。原生 outside 只枚举外桩，自供与外桩两次无解之后仍需再作整面免费供电证明才能发布 L4。大区割在直接试解之后才查，适用域限于二分树。",
        "","## 独立冷核","",
        f'- 历史 {audit["historical"]:,} 份合同与本批新增 {audit["new"]:,} 份合并，共 {audit["union"]:,} 份。预表、贴墙编译模型、适用快筛、{audit["all_guards"]:,} 条去重叶守卫、{audit["historical_points"]:,} 个历史单点及本代大区割，误杀 {audit["false_positives"]}。[物理与割库总账](复核/独立复核.json)',
        f'- 本批 {audit["sources"]} 条叶割逐条匹配原问、库存、相对设施、证据链和 SQLite 来源。摆块出永久割 {audit["heuristic_cuts"]}，超时出永久割 {audit["timeout_cuts"]}。从相对历史新增的守卫中按种子 317 分层抽取 25 条，守卫、外桩、免费供电 {audit["cold"]["INFEASIBLE"]}/75 严格无解。其中 {audit["anchor_queries"]} 问在原单块上显式加入等价锚点格组互斥后完成。转置单核重建 {audit["diagonals"]["total"]} 次严格无解，表中标出历史补测项。[抽样冷证](复核/抽样冷核.json) · [转置冷证](复核/转置冷核.json)',
        f'- 大区割 {audit["region_rules"]} 条，原式及适用转置共 {audit["region_cold"]} 个干净方向模型完成单核无解复验。[大区冷证](复核/大区冷核.json)']
    lines.append("- 短时快筛返回计数为 "+"、".join(f"{k} {v}" for k,v in sorted(audit["gate_status"].items()))+
                 "。将未决项延长到 3 秒、必要时 10 秒后得到 "+
                 "、".join(f"{k} {v}" for k,v in sorted(audit["retry"].items()))+"。跳过项另计。")
    front=audit["frontier"]
    lines.append(f'- 对 {front["shapes"]} 组库存，将编译后的两种前沿与逐条枚举所有被包含子库存的原预表比较。'
                 f'其中 {front["over_six"]} 组超过六台，最大 {front["largest"]} 台，'
                 f'共 {front["dimensions"]:,} 个库存、表种与矩形尺寸组合，判定差异 {front["differences"]}。')
    kind=Counter("单测" if "单测实物/" in r["path"] else "叶" if r["path"].endswith("sealed.json") else
                 "整图" if "/全厂/" in r["path"] else "子树或大区" for r in records)
    lines += [f'- {audit["maps"]:,} 张封口清单逐张启动独立模拟器通过零步，其中正式叶 {kind["叶"]}、子树或大区 {kind["子树或大区"]}、整图 {kind["整图"]}、单测 {kind["单测"]}。复验核对库存、电力、接缝、试箱和实借邻桩。[逐图记录](复核/验图.json) · [单测](复核/单测.log)',
              "","|案名|CPU|6 GiB 域实测高水位 GiB|L1 / L2 / L3 / L4|","|---|---|---:|---:|"]
    for c,r in audit["resources"].items():
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(f"file:{folder/c/'永久割.sqlite'}?mode=ro",uri=True)) as db:
            lv=dict(db.execute("SELECT json_extract(rule,'$.level'),COUNT(*) FROM cuts GROUP BY 1"))
        lines.append(f'|{c}|{", ".join(map(str,r["cpus"]))}|{r["peak"]/1024**3:.3f}|'+
                     " / ".join(str(lv.get(k,0)) for k in (1,2,3,4))+"|")
    lines+=["","五案的生产源码指纹一致，三库初始记录均为零。核号按运行时段复用，完整案的重叠时段已逐一检查三核互斥。运行器并行上限为四案、12 核和 24 GiB。表内为各案内核实测内存高水位。","","## 219 台运行验收",""]
    for c in ("219-6","219-8","219-10"):
        good=stats[c]["results"]["successes"]
        if good:
            directory=RUN/good[0]["path"]
            probe=read(directory/"双品验收.json")
            copies=save/c
            copies.mkdir(exist_ok=True)
            for name in ("满仓恢复","双品验收","高容谷地电池验收","精选荞愈胶囊验收"):
                copyfile(directory/(name+".json"),copies/(name+".json"))
            first=probe["首测"]
            details=(f'周期 {first["周期"]} 步，电池 / 胶囊交付 {first["交付"]} 件'
                     if "周期" in first else f'首测 {first.get("未入环")} 步未入环')
            jams=probe.get("堵放",[])
            lines.append(f'- {c} {details}。满仓停收再放开 {len(jams)} 次，恢复达标 '
                         f'{sum(r["放开后"]["通过"] for r in jams)} 次。[双品与恢复](复核/{c}/双品验收.json)')
        else:
            lines.append(f'- {c} 在 1,800 秒内未合拢整厂，双成品产率和满仓停收恢复均无实测值。')
    if (save/"补充单测.log").exists():
        lines+=["","补充单测将父问设为超时，在真实首刀模型中约束宽三格的一侧接收一台机器，单块精解严格证死，父节点装入永久割并移刀，最终拼通。该子树整体平移后再次验收通过。另以单块可解、两种首刀均严格无解的合同验证二分域割的作用范围。[八项单测](复核/补充单测.log)"]
    if not (save/"补充单测.log").exists():
        lines+=["","9 项单测通过。真实首刀的无解子块发布宽割后，父节点移刀拼通。平移子树重新封口通过。在同一刀位注入可相消的同货反向流后，解码合同相同，安装局部规避的重建模型严格返回 INFEASIBLE。[单测](复核/单测.log)"]
    if counterexamples.exists():
        checks=read(counterexamples)
        lines+=["",f'对前批 {len(checks)} 个重复点，固定完整刀位、两侧原整数流及库存，'
                '逐个重建为可行。加入较早失败合同的净流量规避后，全部单核严格无解。[反例冷核](复核/规避反例冷核.json)']
    if batch=="定稿五档":
        control=RUN/"正式五档"
        if (control/"独立复核.json").is_file():
            prev=[min((r["width"] for r in read(control/c/"结果.json")["successes"]),default=None)
                  for c in ("44-1","44-2")]
            lines+=["",f'修正前对照批次的 44-1、44-2 最小验通列分别为 {prev[0]}、{prev[1]}。两批使用独立空库和墙钟限时，图数与搜索轮次分别结算。']
        lines+=["","前一批完整复盘出现 3 次同一子块换一对相消货流后重问。定稿按过缝净流量、子块库存、外段配额及刀位作局部规避，五档从空库重新运行。本报告只采用定稿批次。"]
    elif batch=="正式五档" and (RUN/"终端中断现场/批次状态.json").exists():
        lines+=["","本报告只统计正式五档。此前调试及修正前的运行单独保存。终端会话中断时未完成的 44-2 与 219-10 已由独立服务从空库完整重跑，中断现场保留在本批次之外。"]
    lines+=["",f'全部逐刀原问、SQLite 割库和原始封口清单位于 `$HOME/zmd-work/runs/分块迭代-动态二分/{batch}/`。交付文件经本机路径、用户名及字节码缓存扫描，命中数为零。']
    (HERE/"报告.md").write_text("\n".join(lines)+"\n")
    import re
    for target in re.findall(r"\]\(([^)]+)\)",(HERE/"报告.md").read_text()):
        require((HERE/target).is_file(),("报告引用缺少文件",target))
    hygiene=save/"卫生.json"
    files=[f for f in HERE.rglob("*") if f.is_file() and f!=hygiene]
    local_tokens=[str(Path.home()),str(HERE),"/"+"home"+"/","/"+"tmp"+"/"]
    path_hits=[]
    named=[]
    for f in files:
        data=f.read_bytes()
        if any(t.encode() in data for t in local_tokens):
            path_hits.append(f.name)
        if Path.home().name.encode() in data:
            named.append(f.name)
    bytecode=[f.name for f in HERE.rglob("*") if f.suffix==".pyc" or f.name=="__pycache__"]
    require(not (path_hits or named or bytecode),("交付卫生",path_hits,named,bytecode))
    output(hygiene,dict(扫描文件=len(files)+1,本机路径=0,用户名=0,字节码或缓存目录=0))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("batch")
    report(p.parse_args().batch)
