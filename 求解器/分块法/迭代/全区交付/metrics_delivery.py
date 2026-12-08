"""从冻结的同轮快扫、区内决算与独立复验的清单导出数字和实图。"""
import argparse
from collections import Counter
from pathlib import Path
from shutil import copyfile
from statistics import median
from subprocess import check_output
from tempfile import TemporaryDirectory
import json

from common_u import HERE, RUN, SIM, count, digest, output, read
from experiment import CASES
from report_u import entries


def snapshot(states):
    return dict(machines=sum(s["machines"] for s in states), leaves=sum(s["passed"] for s in states),
                total=sum(s["total"] for s in states), regions=sum(bool(s["joined"]) for s in states),
                cross=sum(s["cross"] for s in states))


def best(rows,field):
    def rank(r):
        a=r[field]
        return a["machines"],a["leaves"],a["regions"],-a["cross"]
    return max(rows,key=rank,default=None)


def case_summary(root,maps):
    case=root.name
    rounds=entries(root/"外循环.jsonl")
    full=[]
    facilities={}
    for label,tag in (("核心","core"),("空地","reserve")):
        trials=[d for r in rounds for d in r["delivery"] if d[tag]]
        times=[d["seconds"] for d in trials if d["passed"]]
        leaf=[v for v in maps if v["kind"]=="叶" and v[tag]]
        facilities[label]=dict(attempts=len(trials), delivered=len(times), within2=sum(t<=2 for t in times),
            times=[min(times),median(times),max(times)] if times else [],
            maps=len(leaf),mixed=sum(v["machines"]>0 for v in leaf),
            unique=len({v["signature"] for v in leaf}), joined=sum(v["kind"]=="大区" and v[tag] for v in maps))
    for row in rounds:
        if row.get("all_delivered"):
            full.append(dict(turn=row["turn"],width=row["width"],macro=row["cross_macro"],
                             fast=snapshot(row["fast"]),final=snapshot(row["states"])))
    columns=[]
    for w in range(36,28,-1) if case=="44-2" else [70]:
        sub=[r for r in rounds if r["width"]==w]
        same=[r for r in full if r["width"]==w]
        images=[r for r in read(root/"结果.json")["successes"] if r["width"]==w]
        columns.append(dict(width=w,turns=len(sub),all=len(same),seconds=round(sum(r["seconds"] for r in sub),2),
                            best=best(same,"final"),image=images[0] if images else None))
    from common_u import walls
    def same_contract(q):
        return digest([q["框"],q["规格"],sorted(walls(q)),q.get("核心"),q.get("空地"),
                       sorted(digest(p) for p in q["过界带"])])
    free_redraw=[]
    proposed=[r for r in rounds if "cross_macro" in r]
    for prev,nxt in zip(proposed,proposed[1:]):
        if prev["width"]!=nxt["width"] or not any(s and s["joined"] for s in prev["states"]):
            continue
        old=read(root/f'轮{prev["turn"]:04}'/"一级.json")
        new=read(root/f'轮{nxt["turn"]:04}'/"一级.json")
        contracts={same_contract(q) for q in new["blocks"]}
        for i,s in enumerate(prev["states"]):
            if s and s["joined"]:
                q=old["blocks"][i]
                free_redraw.append(dict(before=prev["turn"],after=nxt["turn"],i=i,frame=q["框"],
                         n=count(q),changed=same_contract(q) not in contracts))
    deep=Counter()
    for path in root.glob("轮*/区*/区域结果.json"):
        deep["entered"]+=1
        inner=entries(path.with_name("内循环.jsonl"))
        deep["ready"]+=any(r.get("join") is not None for r in inner)
        state=read(path)["best"]
        deep["joined"]+=bool(state and state["joined"])
        for r in inner:
            for check in r.get("checks",[]):
                for ask in check["asked"]:
                    if ask["mode"]=="self":
                        deep[ask["status"]]+=1
    from balance import empty_cells
    first_plan=read(sorted(root.glob("轮*/一级.json"))[0])
    first_slack=[dict(i=i,n=count(q),cells=empty_cells(q),per_unit=empty_cells(q)/max(1,count(q)),
                      core="核心" in q,reserve="空地" in q) for i,q in enumerate(first_plan["blocks"])]
    from audit_pretable import database
    cut_levels=Counter(rule["level"] for rule,_,_ in database(root).values())
    return dict(first_slack=first_slack,cut_levels=cut_levels,deep=deep,free_redraw=free_redraw,rounds=len(rounds),proposals=sum("cross_macro" in r for r in rounds), all=len(full),
                full=full, columns=columns, facilities=facilities, squeeze=entries(root/"缩框.jsonl"),
                zero_splits=sum(t["relaxed"] in ("FEASIBLE","OPTIMAL") for r in rounds for d in r["delivery"]
                                for t in d["trials"]), plans=sum(d["passed"] for r in rounds for d in r["delivery"]),
                fail_seconds=max((d["seconds"] for r in rounds for d in r["delivery"] if not d["passed"]),default=0),
                joins=Counter(r["kind"] for r in maps), result=read(root/"结果.json"))


def draw(source, target, case):
    from metrics_plot import draw_map
    layers=[]
    if source.parent.name in ("全厂","大区"):
        plan=source.parents[2]/("一级.json" if source.parent.name=="全厂" else "分法.json")
        if plan.exists():
            layers=[q["框"] for q in read(plan)["blocks"]]
    target.mkdir(parents=True,exist_ok=True)
    copyfile(source,target/"封口.json")
    copyfile(source.parent/"合同.json",target/"合同.json")
    with TemporaryDirectory(dir=RUN/"临时") as tmp:
        work=Path(tmp)
        copyfile(target/"合同.json",work/"合同.json")
        output(work/"施工.json",read(source.parent/"见证.json")["施工清单"])
        output(work/"零步.json",json.loads(check_output([SIM,source,"--走","0"])))
        draw_map(work,target/"零步图.png",case,layers)
    return str((target/"零步图.png").relative_to(HERE))


def main(batch):
    folder=RUN/batch
    audit=read(folder/"独立复核.json")
    maps=read(folder/"验图.json")
    summary={}
    samples={}
    for case in CASES:
        facts=[v for v in maps if Path(v["path"]).parts[:2]==(batch,case)]
        data=summary[case]=case_summary(folder/case,facts)
        selected={}
        if data["result"]["minimum"]:
            path=data["result"]["minimum"]["path"]+"/封口.json"
            selected["最小整图"]=next(v for v in facts if v["path"]==path)
            frame=data["result"]["minimum"]
            if "turn" in frame:
                row=next(r for r in entries(folder/case/"外循环.jsonl") if r["turn"]==frame["turn"])
                region_path=row["states"][-1]["path"]+"/对口/大区/封口.json"
                selected["定稿大区"]=next(v for v in facts if v["path"]==region_path)
        for name,subset in (("完整大区",[v for v in facts if v["kind"]=="大区"]),
                            ("核心叶",[v for v in facts if v["kind"]=="叶" and v["core"]]),
                            ("空地叶",[v for v in facts if v["kind"]=="叶" and v["reserve"]])):
            if subset and case!="44-2":
                selected[name]=max(subset,key=lambda v:v["machines"])
        if not selected and facts:
            selected["制造叶"]=max(facts,key=lambda v:v["machines"])
        samples[case]={name:dict(record=v,image=draw(RUN/v["path"],HERE/"真图"/case/name,case))
                       for name,v in selected.items()}
    for v in audit.get("replay_maps",[]):
        path=Path(v["path"])
        name=path.parent.name
        case=path.parent.parent.name
        group=samples.setdefault("正式合同独立复验",{})
        label=f"{case}-{name}"
        group[label]=dict(record=v,image=draw(RUN/path,HERE/"真图/正式合同复验"/label,label))
    for name in ("全端口","摆块","精确块","借桩"):
        v=next((v for v in audit.get("unit_maps",[]) if Path(v["path"]).parent.name==name),None)
        if v:
            group=samples.setdefault("独立单测",{})
            group[name]=dict(record=v,image=draw(RUN/v["path"],HERE/"真图/独立单测"/name,"单测 "+name))
    archive=HERE/"复核"
    archive.mkdir(exist_ok=True)
    for name in ("独立复核","抽样冷核","大区冷核","验图"):
        copyfile(folder/(name+".json"),archive/(name+".json"))
    output(archive/"八代实测.json",summary)
    output(archive/"代表图.json",samples)
    report(batch,summary,audit,samples)
    from getpass import getuser
    tokens=[str(Path.home()).encode(),str(HERE).encode(),getuser().encode()]
    files=[f for f in HERE.rglob("*") if f.is_file()]
    hits=0
    for item in files:
        content=item.read_bytes()
        hits+=any(token in content for token in tokens)
    cached=sum(f.suffix in (".pyc",".pyo") or "__pycache__" in f.parts for f in files)
    with (HERE/"报告.md").open("a") as f:
        f.write(f"\n交付目录共扫描 {len(files)} 个文件，本机绝对路径或用户名命中 {hits} 个文件，Python 字节码缓存 {cached} 个。\n")


def report(batch,stats,audit,samples):
    def cell(row,field,k):
        if not row:
            return "无全区交付轮"
        v=row[field]
        return f'{v["machines"]} · {v["leaves"]}/{v["total"]} · {v["regions"]}/{k}'
    lines=["# 全区交付四档空库实测","",f'正式计数取自 `{batch}`。每案从独立的新割库、新叶见证库和空的大区缓存启动。复用的物理预表来自前代，2,085 份历史合同只用于否决误杀正例的割。每案 3 个互斥 CPU、6 GiB，全批占 12 核。',"",
           "## 同轮全厂覆盖","","以下用「零步覆盖台数 · 已验叶/交付叶 · 已对口且零步通过的大区/K」记账。一级分法、快扫和深攻均保留轮号。跨叶带数为该轮各区内部接缝带数之和，跨大区带单列，每条只计一次。","",
           "|档位|一级有解轮/外轮|全区交付轮|快扫最佳轮与覆盖|深攻后最佳轮与覆盖|该深攻轮跨大区带 / 区内跨叶带|",
           "|---|---:|---:|---|---|---:|"]
    minimum=stats["44-2"]["result"]["minimum"]
    if minimum:
        counts="、".join(str(stats[c]["all"]) for c in ("219-8","219-10","219-12"))
        ready=sum(v["deep"].get("ready",0) for c,v in stats.items() if c.startswith("219"))
        lines[4:4]=[f'44-2 的最小已验整图为 **{minimum["width"]}×36**。219-8、219-10、219-12 分别有 **{counts}** 个全区交付轮。三个整厂档的深攻中，在同一分法上验通区内全部叶的区次为 {ready}。',""]
    for case,stat in stats.items():
        k=CASES[case][3]
        start=CASES[case][1]
        full=[r for r in stat["full"] if r["width"]==start]
        a,b=best(full,"fast"),best(full,"final")
        lab=lambda r,f: f'轮 {r["turn"]}，{cell(r,f,k)}' if r else "无"
        lines.append(f'|{case}|{stat["proposals"]}/{stat["rounds"]}|{stat["all"]}|{lab(a,"fast")}|{lab(b,"final")}|{str(b["macro"])+" / "+str(b["final"]["cross"]) if b else "—"}|')
    lines.extend(["","44-2 的轮数合计八列，覆盖比较取 36×36 起框。219 三档全部取 70×70。快扫与深攻两栏各自选同一轮内的最高覆盖，无法跨轮相加。每轮两份覆盖和带数见[逐轮记录](复核/八代实测.json)。","",
                  "## 八代起框同口径对照","","前七列沿用[按机匀区报告](../按机匀区/报告.md)的起框数据。全区交付轮按已合拢区数、覆盖台数、通过叶数递减，再按总跨带递增排序。历代时限、区域容量和正例初始化方式有差异。第七代 219-8 的区上限为 32、时限 1,200 秒，本代为 30、1,500 秒。","","|档位|匀余两级|松绑两级|消融宽割|预表合拢|双引擎合拢|逐区合拢|按机匀区|全区交付|","|---|---|---|---|---|---|---|---|---|"])
    def reference(case):
        candidates=[r for r in stats[case]["full"] if r["width"]==CASES[case][1]]
        def rank(r):
            s=r["final"]
            return s["regions"],s["machines"],s["leaves"],-(r["macro"]+s["cross"])
        return cell(max(candidates,key=rank,default=None),"final",CASES[case][3])
    prior=(HERE.parent/"按机匀区/报告.md").read_text().split("## 七代起框同轮对照")[1].split("## 逐列结果")[0]
    for row in prior.splitlines():
        if row.startswith(("|44-","|219-")):
            case=row.split("|")[1]
            value=reference(case) if case in stats else "未运行"
            lines.append(row+value+"|")
    for case in ("219-10","219-12"):
        lines.append("|"+case+"|"+"无同档|"*7+reference(case)+"|")
    lines.extend(["","## 含设施大区","","交付耗时包括建模、换拓扑和提取。叶图数包含同一合同的重封，混装只计带制造机的实物。","","|档位 / 设施|交付/求分|其中 ≤2 秒|成功耗时最小 / 中位 / 最大（秒）|零步叶图 / 其中混装|含该设施的完整大区图|","|---|---:|---:|---|---:|---:|"])
    for case,stat in stats.items():
        if case=="44-2": continue
        for name,r in stat["facilities"].items():
            v=" / ".join(f"{t:.2f}" for t in r["times"]) or "—"
            lines.append(f'|{case} {name}|{r["delivered"]}/{r["attempts"]}|{r["within2"]}|{v}|{r["maps"]} / {r["mixed"]}|{r["joined"]}|')
    lines.extend(["","|档位|二级交付数|其中零底线交付|未交付区最长返回秒|本批完整大区图数|","|---|---:|---:|---:|---:|"])
    for case,s in stats.items():
        lines.append(f'|{case}|{s["plans"]}|{s["zero_splits"]}|{s["fail_seconds"]:.2f}|{s["joins"].get("大区",0)}|')
    lines.extend(["","## 深攻在哪一步停下","","“齐叶”指某一次内轮已经持有该区全部叶的实物，随后有实际对口调用。主问状态只数普通自由精解，单叶未决与永久割分开记账。","","|档位|进入深攻的区次|其中曾齐叶|成功合拢|主问有解 / 严格无解 / 未决|","|---|---:|---:|---:|---:|"])
    for case,s in stats.items():
        d=s["deep"]
        lines.append(f'|{case}|{d.get("entered",0)}|{d.get("ready",0)}|{d.get("joined",0)}|{d.get("OPTIMAL",0)+d.get("FEASIBLE",0)} / {d.get("INFEASIBLE",0)} / {d.get("UNKNOWN",0)}|')
    lines.extend(["","## 44-2 逐列合拢","","|外框|外轮|全区交付轮|外轮累计秒|同轮峰值（台 · 叶 · 大区）|整图来源|","|---|---:|---:|---:|---:|---|"])
    for row in stats["44-2"]["columns"]:
        frame=row["image"]
        how=("逐列缩框" if "缩框" in frame["path"] else "分区重搜") if frame else "预算内未合拢"
        lines.append(f'|{row["width"]}×36|{row["turns"]}|{row["all"]}|{row["seconds"]}|{cell(row["best"],"final",2) if row["best"] else "—"}|{how}|')
    minimum=stats["44-2"]["result"]["minimum"]
    if minimum:
        p=read(RUN/minimum["path"]/"合同.json")
        lines.append(f'\n44 台最小已验框为 **{minimum["width"]}×{minimum["height"]}**（{minimum["area"]} 格）。乙题有 {len(p["过界带"])} 条外带。独立复核对原封口清单和按实际端口重建的试箱各跑一次零步。')
        if "turn" in minimum:
            case_dir=RUN/batch/"44-2"
            rd=case_dir/f'轮{minimum["turn"]:04}'
            row=next(r for r in entries(case_dir/"外循环.jsonl") if r["turn"]==minimum["turn"])
            upper=read(rd/"一级.json")
            desc="、".join(f'{q["框"][2]}×{q["框"][3]}（{count(q)} 台）' for q in upper["blocks"])
            lines.append(f'第 {row["turn"]} 轮自由提案的各区为 {desc}，跨大区 {upper["cross"]} 带。')
            for i,s in enumerate(row["states"]):
                loc=RUN/s["path"]
                if loc.name.startswith("内"):
                    sub=next(r for r in entries(loc.parent/"内循环.jsonl") if r["turn"]==s["turn"])
                    translated=sum(any(a["mode"]=="cache" and a["status"]=="relative" for a in c["asked"])
                                   for c in sub["checks"])
                    if translated:
                        lines.append(f'区 {i} 的定稿内轮有 {translated}/{s["total"]} 叶命中本批平移见证，随后对口并重验大区。')
    squeezed=stats["44-2"]["squeeze"]
    widths=[e["width"] for e in squeezed if e["passed"]]
    detail=f'最小直接缩框为 {min(widths)}×36。' if widths else ''
    lines.append(f'\n`squeeze_verified` 尝试 {len(squeezed)} 次，通过 {len(widths)} 次。{detail}')
    lines.extend(["","外轮累计时间不含直接缩框的运行时间。最小框按实际通过的整图统计，时限内未解的列仍然开放。","",
                  "## 独立冷核","",
        f'历史 {audit["historical"]:,} 份，本批 {audit["batch"]} 份，新增 {audit["new"]} 份，按完整合同去重共 {audit["unique"]:,} 份。混装预表、贴墙门禁、两级快筛、{audit["gate"]["guards"]} 个永久叶割守卫及 {audit["historical_points"]} 个历史单点守卫，误杀 {len(audit["gate"]["failures"])+len(audit["point_hits"])} 份。',
        "",f'四案共发布 {audit["leaf_sources"]} 条永久叶割，严格 CP-SAT 来源逐条核对。摆块出割 {audit["heuristic_cuts"]} 条。固定随机种子按割级分层，从相对历史新增的守卫抽取 {audit["sample"]} 条重建原守卫、外桩和免费供电三问，单线程严格无解 {audit["cold"].get("INFEASIBLE",0)}/75。永久大区割 {audit["macro_sources"]} 条，对应独立枚举树及镜像的单线程冷证 {audit["macro_models"]} 个。',
        "",f'独立逐图重跑 `endfield-sim --走 0`，共 {sum(audit["maps"].values())} 张通过。'+ "，".join(f'{kind} {audit["maps"].get(kind,0)} 张' for kind in ("叶","大区","缩框","整图"))+"。","",
        "[割源、资源与门禁](复核/独立复核.json) · [75 次叶割冷证](复核/抽样冷核.json) · [全部大区割冷证](复核/大区冷核.json) · [逐图零步](复核/验图.json)","","## 代表性实物",""])
    extras={}
    for path in sorted((RUN/"设施合同复验"/batch).glob("*/复验.json")):
        extras[path.parent.name]=read(path)
    output(HERE/"复核/设施合同复验.json",extras)
    at=lines.index("## 代表性实物")
    table=["|档位|叶 L1 装箱|叶 L2 落脚|叶 L3|叶 L4|永久大区割|","|---|---:|---:|---:|---:|---:|"]
    macros=Counter(r["case"] for r in read(HERE/"复核/大区冷核.json"))
    for case,s in stats.items():
        levels=s["cut_levels"]
        table.append("|"+case+"|"+"|".join(str(levels.get(i,0)) for i in range(1,5))+f"|{macros[case]}|")
    lines[at:at]=table+[""]
    pos=lines.index("## 代表性实物")
    replay_lines=["## 原样设施合同独立复验","",
                  "从正式交付的二级合同中选取样本，保留原框、机种、核心朝向、空地、配额和边段，分别从无预存实物、无外借桩开始单席重问。每类按带数、最挤面的带数、台数、可用面积排序，最多 60 秒，遇第一份零步通过即停。回放在正式档位结束后独立进行，覆盖表只使用预算内快照。","",
                  "|档位 / 设施|可选不同合同|实际重问|首份零步实物|","|---|---:|---:|---|"]
    for case,rows in extras.items():
        for name,r in rows.items():
            hit=next((v for v in r["attempts"] if "通过" in v),None)
            desc=f'{hit["n"]} 台、{hit["ports"]} 带、{hit["通过"]}' if hit else "时限内未验通"
            replay_lines.append(f'|{case} {name}|{r["available"]}|{len(r["attempts"])}|{desc}|')
    lines[pos:pos]=replay_lines+["","[逐问结果与原合同位置](复核/设施合同复验.json)",""]
    pos=lines.index("## 代表性实物")
    statuses="，".join(f"{k} {n}" for k,n in audit["gate"]["statuses"].items())
    pos=lines.index("## 原样设施合同独立复验")
    lines[pos:pos]=[f'快筛原问计数为 {statuses}。贴墙约束另对去重正例逐份固定尺寸与库存重建，{sum(audit["wall_replay"].values())} 份可行。',""]
    lines.append("独立单测图使用测试合同与归档借桩回放，单列于正式四档之外。")
    lines.append("")
    testlog=RUN/"定稿单测.log"
    if testlog.exists() and testlog.read_text().strip().endswith("OK"):
        copyfile(testlog,HERE/"复核/单测.log")
        lines.append("[单测运行记录](复核/单测.log)")
        lines.append("")
    for case,group in samples.items():
        for name,r in group.items():
            png=Path(r["image"])
            lines.append(f'- {case} {name}，{r["record"]["machines"]} 台。[零步图]({png}) · [封口清单]({png.parent}/封口.json)')
    lines.extend(["","## 固定分法的单项消融","","两问固定同一父合同、拓扑、刀位、库存和带流，只切换表中一项约束。结论限于这份分法。","","|样本|现行模型|加回约束|","|---|---|---|"])
    for name,record in audit["ablation"].items():
        rr=record["results"]
        lines.append(f'|{record["source"]}，{name}|{rr["现行"]["status"]}|{rr["加回约束"]["status"]}|')
    lines.extend(["","另取每档设施复验中首个严格无解的空地制造叶，保留合同与分段配额，独立冷问 6 秒。","",
                  "|档位|原问|仅移除 6×6 禁放区|仅赠电|","|---|---|---|---|"])
    for case,r in audit["reserve_ablation"].items():
        v=r["states"]
        lines.append(f'|{case}|{v["原问"]}|{v["仅移除空地"]}|{v["仅赠电"]}|')
    missed=audit["rounds"]["预算截止前未启动摆块"]
    if missed:
        lines.append(f"\n列末或档末有 {missed} 叶在预算截止前未启动摆块。这些叶的快扫未决，覆盖台数只计已经零步通过的叶。")
    lines.extend(["","## 双成品验收",""])
    for case,s in stats.items():
        if not case.startswith("219"):continue
        frame=s["result"]["minimum"]
        if frame:
            folder=RUN/frame["path"]
            lines.append(f'- {case} 的双品和停收恢复实测见 `{frame["path"]}`。')
            data=read(folder/"双品验收.json")
            def rates(v):
                if not v.get("周期"):
                    return f'观测 {v.get("未入环","未知")} 步尚未入环，累计 {v.get("累计")}'
                a,b=v["交付"]
                return f'周期 {v["周期"]} 步，电池 {a/v["周期"]:.5f}、胶囊 {b/v["周期"]:.5f} 件/步'
            lines.append("  首测"+rates(data["首测"])+"。")
            for r in data.get("堵放",[]):
                lines.append(f'  堵仓 {r["堵仓"]}、{r["步"]} 步，放开后'+rates(r["放开后"])+"。")
            lines.append("  双品及公共驱动各项验收结果为 "+json.dumps(read(folder/"满仓恢复.json"),ensure_ascii=False)+"。")
        else:
            lines.append(f'- {case} 在 1,500 秒内未取得整厂零步图，电池、胶囊产率和满仓恢复均无实测值。')
    lines.extend(["","## 本代求分与回退","",
        "219 台一级的每机经验预算以 1,226 格净空均衡，含核心区同时从自身额度扣掉 48 格环边。核心端口包络距左墙至少 8 格、下缘至多到 62，空地左上角满足 x≥3、y≤61。二级只用四侧是否留足 3 格约束两台邻机的必要边距，实际机位交给精确块和零步验收。",
        "", "空地可独占叶，也可同 1–5 台制造机混装。基础叶数同时看台数与每 115 格机身及空地的面积份额，含核心另加一叶。健康与正净余段以常数比例约束面积、上限 132 格机身。零底线使用进带落脚的物理必要式，带当前割和短期排除时求出的可行分法也能交付。",
        "", "每轮先交付全厂分法并扫完所有叶，再按剩余未验通叶数、每机净空由小到大攻区。失败区进入滚动规避，兄弟区施工只供自由提案命中查表。永久大区割须覆盖整个允许切树域。单个拓扑超时只留下本轮调度记录。"])
    lines.extend(["","|首份一级分法|最紧 / 最松（格/台）|核心区（格/台）|空地区（格/台）|","|---|---:|---:|---:|"])
    for case,s in stats.items():
        if not case.startswith("219"):
            continue
        rows=s["first_slack"]
        values=[r["per_unit"] for r in rows]
        core=next(r["per_unit"] for r in rows if r["core"])
        reserve=next(r["per_unit"] for r in rows if r["reserve"])
        lines.append(f'|{case}|{min(values):.2f} / {max(values):.2f}|{core:.2f}|{reserve:.2f}|')
    redraw=[r for v in stats.values() for r in v["free_redraw"]]
    if redraw:
        lines.extend(["",f'同一宽度下，上一轮已合拢且随后又发出一级提案的大区共 {len(redraw)} 区次，其中 {sum(r["changed"] for r in redraw)} 区次的原合同在下一份一级分法里消失。比较项含框、设施、库存和四面货速配额。'])
    memory=RUN/batch/"内存读取.json"
    if memory.exists():
        rss=read(memory)
        output(HERE/"复核/内存读取.json",rss)
        lines.extend(["","## 资源实测","",
                      f'四案 2 秒采样的合计峰值为 {rss["sampled_concurrent_max"]/1024**3:.2f} GiB。各 scope 的内核高水位之和为 {sum(rss["per_case_peak"].values())/1024**3:.2f} GiB，各案峰值可能出现在不同时间。见[内存读取](复核/内存读取.json)。'])
    lines.extend(["","## 批次口径","",
                  "首次启动在历史正例门禁文件定位时退出，尚未出一级分法。随后的计时诊断批在割库增长后测得一次失败区耗时 5.19 秒。定稿改为同拓扑复用模型、失败区使用独立计时进程，并在列末预留全厂快扫时间。前两批的施工和证明均未导入定稿四案。"])
    (HERE/"报告.md").write_text("\n".join(lines)+"\n")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("batch")
    main(p.parse_args().batch)
