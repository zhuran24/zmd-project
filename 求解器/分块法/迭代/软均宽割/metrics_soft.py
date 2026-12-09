"""从四案逐轮、割源数据库与独立零步账本生成九代对照。"""
from collections import Counter, defaultdict
from pathlib import Path
from shutil import copyfile
from subprocess import check_output
from tempfile import TemporaryDirectory
import argparse
import json

from common_u import HERE, RUN, SIM, count, read, output
from experiment import CASES
from report_u import entries
from library_soft import matches, profile, variants
from audit_pretable import database


def snapshot(states):
    return dict(machines=sum(s["machines"] for s in states),
                leaves=sum(s["passed"] for s in states),total=sum(s["total"] for s in states),
                regions=sum(s["joined"] for s in states),cross=sum(s["cross"] for s in states))


def best(rows, stage="deep", reference=False):
    def order(r):
        v=r[stage]
        if reference:
            return v["regions"],v["machines"],v["leaves"],-(v["cross"]+r["macro"])
        return v["machines"],v["leaves"],v["regions"],-v["cross"]
    return max(rows,key=order,default=None)


def summary(folder):
    raw=entries(folder/"外循环.jsonl")
    full=[dict(turn=r["turn"],width=r["width"],macro=r["cross_macro"],
               fast=snapshot(r["fast"]),deep=snapshot(r["states"]))
          for r in raw if r.get("all_delivered")]
    db=database(folder)
    levels=Counter(r["level"] for r,_,_ in db.values())
    counts=Counter()
    modes=defaultdict(Counter)
    for log in folder.glob("轮*/区*/内循环.jsonl"):
        for rec in entries(log):
            if "screens" not in rec:
                continue
            counts["pre_rejected"]+=any("INFEASIBLE" in q for q in rec["screens"])
            counts["deep_rounds"]+=not bool(rec["live_hits"] or any("INFEASIBLE" in q for q in rec["screens"]))
            counts["screens"]+=1
            counts["live_hit_leaves"]+=len({i for i,_ in rec["live_hits"]})
            for check in rec["checks"]:
                for ask in check["asked"]:
                    if "mode" in ask:
                        modes[ask["mode"]][ask["status"]]+=1
                        if ask.get("accepted"):
                            modes[ask["mode"]]["零步"]+=1
            counts["ready"]+=rec.get("join") is not None
    split_time=defaultdict(Counter)
    for r in raw:
        meter=split_time[r["width"]]
        for delivery in r["delivery"]:
            for t in delivery["trials"]:
                meter["trials"]+=1
                meter["build_over"]+=t["build"]>=.85
                meter["max_build"]=max(meter["max_build"],t["build"])
    elapsed=Counter()
    for r in raw:
        elapsed[r["width"]]+=r["seconds"]
    from balance import target_pct
    from common_u import body_area,wall_cells
    first=read(sorted(folder.glob("轮*/一级.json"))[0])
    target=target_pct(first["parent"])
    net=[]
    for q in first["blocks"]:
        body=body_area(q)
        _,_,w,h=q["框"]
        walls=wall_cells(q)
        fixed=4*walls+81*("核心" in q)+36*("空地" in q)+9*len(q.get("成品箱",[]))
        slack=w*h-body-fixed-2*walls-144*("核心" in q)
        missing=target*body+100*len(q["过界带"])-100*slack
        net.append(dict(n=count(q),body=body,slack5=slack,pins=len(q["过界带"]),
                        deficit=max(0,(missing+99)//100)))
    joins=sum(r.get("final_join") is not None for r in raw)
    return dict(split_time=split_time,target=target,first=net,joins=joins,accepted=sum(bool(r["accepted"]) for r in raw),
                elapsed=elapsed,rounds=len(raw),proposals=sum("cross_macro" in r for r in raw),full=full,
                levels=levels,counts=counts,modes=dict(modes),result=read(folder/"结果.json"),
                widths=Counter(r["width"] for r in raw),
                macros=len(entries(folder/"永久大区割.jsonl")))


def frozen_candidates():
    from audit_unshackled import signature
    base=RUN.with_name("分块迭代-松绑两级")/"定法A六台-同口径"
    for case in sorted(base.glob("*/参数.json")):
        seen=set()
        for top in entries(case.with_name("外循环.jsonl")):
            rd=case.parent/f'轮{top["turn"]:04}'
            for region in sorted(rd.glob("区*")):
                for row in entries(region/"内循环.jsonl"):
                    path=region/f'内{row["turn"]:02}'/"分法.json"
                    if not path.exists():
                        continue
                    qs=read(path)["blocks"]
                    for q in qs:
                        yield bool(seen),profile(q)
                    for c in row.get("checks",[]):
                        if any(z.get("mode")=="free" and z["status"]=="INFEASIBLE" for z in c["asked"]):
                            seen.add(signature(qs[c["i"]]))


def screen_hits(root):
    counts=Counter()
    for log in root.glob("轮*/区*/内循环.jsonl"):
        for row in entries(log):
            for statuses in row.get("screens",[]):
                for level,status in enumerate(statuses,1):
                    counts[f"L{level}提问"]+=1
                    counts[f"L{level}-{status}"]+=1
    return counts


def compare_hits(folder):
    old=RUN.with_name("分块迭代-全区交付")/"四档定稿"
    pools={}
    for generation,path in (("八代",old),("九代",folder)):
        source={}
        for case in path.glob("*/永久割.sqlite"):
            source.update(database(case.parent))
        pools[generation]=[v for r,_,_ in source.values() for v in
                           ([r] if generation=="八代" and r["level"]>2 else variants(r))]
        if generation=="九代":
            pools["九代关闭L3/L4转置"]=[v for r,_,_ in source.values() for v in
                                     ([r] if r["level"]>2 else variants(r))]
    stats={kind:defaultdict(Counter) for kind in pools}
    for guarded,p in frozen_candidates():
        for kind,rules in pools.items():
            levels={r["level"] for r in rules if matches(r,p)}
            for label in (("全部","后续") if guarded else ("全部",)):
                c=stats[kind][label]
                c["候选"]+=1
                c["命中"]+=bool(levels)
                for lv in levels:
                    c[f"L{lv}"]+=1
    if stats["九代"]["后续"]["候选"]!=628 or stats["九代"]["全部"]["候选"]!=700:
        raise ValueError("同口径历史候选集不完整")
    return stats


def draw_map_artifact(info,dest,case):
    from metrics_plot import draw_map
    source=RUN/info["path"]
    dest.mkdir(parents=True,exist_ok=True)
    for inp,out in [(source,"封口.json"),(source.with_name("合同.json"),"合同.json")]:
        copyfile(inp,dest/out)
    layers=[]
    if source.parent.name in ("全厂","大区"):
        plan=source.parents[2]/("一级.json" if source.parent.name=="全厂" else "分法.json")
        if plan.exists():
            layers=[q["框"] for q in read(plan)["blocks"]]
    with TemporaryDirectory(dir=RUN/"临时") as tmp:
        root=Path(tmp)
        copyfile(dest/"合同.json",root/"合同.json")
        output(root/"施工.json",read(source.with_name("见证.json"))["施工清单"])
        output(root/"零步.json",json.loads(check_output([SIM,dest/"封口.json","--走","0"])))
        draw_map(root,dest/"零步图.png",case,layers)
    return dict(info,folder=str(dest.relative_to(HERE)))


def cell(row,k,stage="deep"):
    if not row:
        return "无全区交付轮"
    x=row[stage]
    return f'{x["machines"]} · {x["leaves"]}/{x["total"]} · {x["regions"]}/{k}'


def generate(batch):
    folder=RUN/batch
    arc=HERE/"复核"
    arc.mkdir(exist_ok=True)
    for name in ("验图","独立复核","转置冷核","大区冷核","历史物理门禁"):
        copyfile(folder/(name+".json"),arc/(name+".json"))
    sample=read(folder/"抽样冷核.json")
    dbs={case:database(folder/case) for case in CASES}
    for record in sample:
        case=Path(record["source"]).parts[1]
        rule,evidence,source=dbs[case][record["id"]]
        record.update(rule=rule,evidence=evidence,contract=source["q"],segments=source["segments"])
    output(arc/"抽样冷核.json",sample)
    facts=read(folder/"验图.json")
    audit=read(folder/"独立复核.json")
    stats={k:summary(folder/k) for k in CASES}
    old=RUN.with_name("分块迭代-全区交付")/"四档定稿"
    for case,v in stats.items():
        v["在线预筛"]=screen_hits(folder/case)
        if (old/case).exists():
            v["八代在线预筛"]=screen_hits(old/case)
    hit=compare_hits(folder)
    output(arc/"宽割命中.json",hit)
    output(arc/"九代实测.json",stats)
    samples={}
    for case,s in stats.items():
        records=[r for r in facts if Path(r["path"]).parts[1]==case]
        selected={}
        if minimum:=s["result"]["minimum"]:
            selected["最小整图"]=next(r for r in records if r["path"]==minimum["path"]+"/封口.json")
        for name,pool in (("完整大区",[r for r in records if r["kind"]=="大区"]),
                          ("制造叶",[r for r in records if r["kind"]=="叶" and r["machines"]]),
                          ("核心叶",[r for r in records if r["kind"]=="叶" and r["core"]]),
                          ("空地叶",[r for r in records if r["kind"]=="叶" and r["reserve"]])):
            if pool:
                selected[name]=max(pool,key=lambda r:r["machines"])
        posed=[]
        for r in records:
            src=(RUN/r["path"]).with_name("来源.json")
            if r["kind"]=="叶" and src.exists() and read(src).get("mode")=="power_poses":
                posed.append(r)
        if posed:
            selected["定机重连"]=max(posed,key=lambda r:r["machines"])
        samples[case]={n:draw_map_artifact(r,HERE/"真图"/case/n,case) for n,r in selected.items()}
    samples["单测"]={Path(r["path"]).parent.name:draw_map_artifact(r,HERE/"真图"/Path(r["path"]).parent.name,"单测")
                   for r in audit["unit_maps"]}
    output(arc/"代表图.json",samples)
    report(batch,stats,audit,hit,samples)
    from getpass import getuser
    if (RUN/"正式单测.log").exists():
        copyfile(RUN/"正式单测.log",arc/"单测.log")
    files=[p for p in HERE.rglob("*") if p.is_file()]
    cache=[p for p in HERE.rglob("*") if p.name=="__pycache__" or p.suffix in (".pyc",".pyo")]
    tokens=[str(p).encode() for p in (Path.home(),HERE,getuser())]
    hits=[p.relative_to(HERE) for p in files if any(t in p.read_bytes() for t in tokens)]
    if hits or cache:
        raise ValueError(("交付扫描有命中",hits,cache))
    with (HERE/"报告.md").open("a") as out:
        out.write(f"\n交付目录逐文件扫描 {len(files)} 份，本机路径或用户名命中 0，字节码缓存 0。\n")



def report(batch,stats,audit,hits,samples):
    lines=["# 软均宽割四档实测",""]
    res=stats["44-2"]["result"]["minimum"]
    minimum=f'{res["width"]}×{res["height"]}' if res else "无已验整图"
    lines+= [f'44-2 最小已验整图为 **{minimum}**。四案各从空永久割库、空叶见证库和空大区缓存启动。批次为 `{batch}`。',""]
    widths={r["width"] for r in stats["44-2"]["result"]["successes"]}
    if res:
        delta=res["width"]-29
        comparison=f"多 {delta} 列" if delta>0 else f"少 {-delta} 列" if delta<0 else "同宽"
        lines.extend([f'与八代的 29×36 相比，本批最小整图{comparison}。' +
                      "，".join(f'{w}×36 {"取得整图" if w in widths else "预算内未取得整图"}'
                               for w in (29,28,27,26))+"。",""])
    for k,s in stats.items():
        if k.startswith("219"):
            if s["result"]["successes"]:
                loc=RUN/s["result"]["minimum"]["path"]
                lines.append(f'- {k} 整厂零步通过。双品产率与恢复实测见该整图目录的 `满仓恢复.json`。')
            else:
                lines.append(f'- {k} 在 1,800 秒内未合拢整厂。双品产率与满仓恢复无实测值。')
    lines+=["","## 起框同轮覆盖","","格内依次为零步覆盖台数、通过叶/交付叶、已对口大区/K。快扫和深攻分别按覆盖台数、通过叶数、已合拢大区取峰值。每个格只取一轮。达到 K/K 后还要对齐跨大区的格位，整图另按全厂零步验收计数。","",
            "|档位|一级有解/总轮|全区交付轮|快扫最佳轮及覆盖|深攻最佳轮及覆盖|深攻轮跨区带/区内跨叶带|",
            "|---|---:|---:|---|---|---:|"]
    for k,s in stats.items():
        K=CASES[k][3]
        rows=[r for r in s["full"] if r["width"]==CASES[k][1]]
        a,b=best(rows,"fast"),best(rows)
        fmt=lambda r,f: f'轮 {r["turn"]}，{cell(r,K,f)}' if r else "—"
        cross=f'{b["macro"]}/{b["deep"]["cross"]}' if b else "—"
        lines.append(f'|{k}|{s["proposals"]}/{s["rounds"]}|{len(s["full"])}|{fmt(a,"fast")}|{fmt(b,"deep")}|{cross}|')
    lines+=["","44-2 轮数合计十一列，峰值取 36×36。三个 219 档均取 70×70。[逐轮快照](复核/九代实测.json)",
            "","## 九代对照","","本表沿用第八代的排序，先比已合拢大区，再比覆盖台数、通过叶数，最后比总跨带。前八代数据直接取自[全区交付报告](../全区交付/报告.md)。44-2 保持每区 24 台、每列 900 秒。219-8 的每区上限由 30 调至 32，219-12 由 22 调至 24，两个 219 档的预算都由 1,500 秒延至 1,800 秒。K=9 本代首次实测。",""]
    prior=(HERE.parent/"全区交付/报告.md").read_text().split("## 八代起框同口径对照")[1].split("## 含设施大区")[0]
    for row in prior.splitlines():
        if not row.startswith("|"):
            continue
        k=row.split("|")[1]
        if k=="档位":
            lines.append(row+"软均宽割|")
        elif k.startswith("-"):
            lines.append(row+"---|")
        elif k in stats:
            rows=[r for r in stats[k]["full"] if r["width"]==CASES[k][1]]
            lines.append(row+cell(best(rows,reference=True),CASES[k][3])+"|")
        else:
            lines.append(row+"未运行|")
    lines.append("|219-9|"+"无同档|"*8+cell(best(stats["219-9"]["full"],reference=True),9)+"|")
    lines+=["","## 44 台缩框","","|宽×高|外轮|外轮累计秒|同轮深攻峰值|整图|","|---|---:|---:|---|---|"]
    small=stats["44-2"]
    for w in range(36,25,-1):
        images=[v for v in small["result"]["successes"] if v["width"]==w]
        state=("直接缩框" if "缩框" in images[0]["path"] else "两级合拢") if images else "预算内未取得"
        lines.append(f'|{w}×36|{small["widths"][w]}|{small["elapsed"][w]:.1f}|{cell(best([r for r in small["full"] if r["width"]==w]),2)}|{state}|')
    lines+=["","外轮累计秒不含直接缩框耗时。","", "## 永久割与命中","","括号内为各档叶割占比。大区割另计。","",
            "|档位|L1 装箱|L2 匿名落脚|L3 自由接线|L4 整面免费电|永久大区割|预筛直接退回内轮/有分法内轮|","|---|---:|---:|---:|---:|---:|---:|"]
    for k,s in stats.items():
        total=sum(s["levels"].values())
        vals=[f'{s["levels"][i]} ({100*s["levels"][i]/max(1,total):.1f}%)' for i in range(1,5)]
        lines.append("|"+k+"|"+"|".join(vals)+f'|{s["macros"]}|{s["counts"]["pre_rejected"]}/{s["counts"]["screens"]}|')
    final_col=stats["44-2"]["split_time"][26]
    if final_col["build_over"]:
        lines+=["",f'26×36 的 {final_col["trials"]} 次交付拓扑尝试中，{final_col["build_over"]} 次仅建模就用完了 0.85 秒，最长 {final_col["max_build"]:.2f} 秒。此时该拓扑直接记 UNKNOWN；这些未决轮没有产生永久大区割。']
    old={1:19,2:353,3:0,4:160}
    lines+=["",f'八代四档共 532 条，L1 至 L4 分别为 {old[1]}、{old[2]}、{old[3]}、{old[4]} 条。九代同比采用相同的 700 个冻结历史提案叶，另列其中已有割可用的 628 个后续叶次。一叶可被多级同时命中，合计列按叶次去重。结果衡量冻结候选上的覆盖。',"",
            "|守卫库|候选集|候选叶次|L1|L2|L3|L4|至少命中一级|","|---|---|---:|---:|---:|---:|---:|---:|"]
    for name,groups in hits.items():
        for cohort in ("全部","后续"):
            v=groups[cohort]
            cols=[v["候选"],*(v[f"L{i}"] for i in range(1,5)),v["命中"]]
            lines.append("|"+name+"|"+cohort+"|"+"|".join(map(str,cols))+"|")
    lines+=["","内轮在线预筛统计按实际提问计数。快扫和 strict 消融另行计时。各代的候选分法和档位时限也随模型改变，不能将命中率变化单独归因于时间片。","",
            "|档位|代|L1 严格否决/提问|L2 严格否决/提问|L2 未决|","|---|---|---:|---:|---:|"]
    for case,v in stats.items():
        for label,key in (("八","八代在线预筛"),("九","在线预筛")):
            if key in v:
                c=v[key]
                lines.append(f'|{case}|{label}|{c["L1-INFEASIBLE"]}/{c["L1提问"]}|{c["L2-INFEASIBLE"]}/{c["L2提问"]}|{c["L2-UNKNOWN"]}|')
    lines+=["","## 一级首份分法","","余量按目标函数的净余格数计算。缺口还计入进出带需求。合拢栏统计本批所有列中实际进入全厂对口与通过零步的轮数。","",
            "|档位|参考余量/机身|各区净余格数范围|最坏缺口格|全厂对口轮/通过轮|","|---|---:|---:|---:|---:|"]
    for case,v in stats.items():
        space=[s["slack5"] for s in v["first"]]
        lines.append(f'|{case}|{v["target"]}%|{min(space)} 至 {max(space)}|{max(s["deficit"] for s in v["first"])}|{v["joins"]}/{v["accepted"]}|')
    lines+=["","## 下层与冷核","","|档位|FreePower 严格无解/总问|定机重连零步/总问|深攻实解内轮|同步齐叶内轮|","|---|---:|---:|---:|---:|"]
    for k,s in stats.items():
        modes=s["modes"]
        def mode(m):
            v=modes.get(m,{})
            return sum(n for status,n in v.items() if status!="零步")
        lines.append(f'|{k}|{modes.get("free",{}).get("INFEASIBLE",0)}/{mode("free")}|{modes.get("power_poses",{}).get("零步",0)}/{mode("power_poses")}|{s["counts"]["deep_rounds"]}|{s["counts"]["ready"]}|')
    if not audit["macro_sources"]:
        lines+=["","本批未发布永久大区割。另在单测的无解父合同上，单席逐棵求解全部允许树及镜像，并检查少一棵即拒绝发布。"]
    g=audit["gate"]
    retry_ok=sum(n for key,n in g["retry"].items() if key.endswith("-OPTIMAL") or key.endswith("-FEASIBLE"))
    macro_note=(f'全部 {audit["macro_sources"]} 条新大区割的 {audit["macro_models"]} 个拓扑均完成单线程冷证。'
                if audit["macro_sources"] else "")

    lines+=["",f'物理门禁合并八代 {audit["historical"]} 份历史合同、正式四案 {audit["batch"]} 份合同和 {audit["unit_contracts"]} 份单测合同。历史守卫按原规则去重，读取各代归档 SQLite 库和补充 L3 证据。冻结候选命中表单取各代正式四案。正式新增 {audit["new"]} 份，最终并集 {g["n"]} 份。贴墙编译模型重建 {sum(audit["wall_replay"].values())} 份。守卫 {g["guards"]} 条，含转置 {g["variants"]} 个，另有历史单点 {audit["historical_points"]} 个。误杀 {len(g["failures"])+len(audit["point_hits"])} 份。L1 首问可行 {g["statuses"]["L1-OPTIMAL"]} 份。L2 首问可行 {g["statuses"]["L2-OPTIMAL"]} 份，未决 {g["statuses"]["L2-UNKNOWN"]} 份，按生产模型域跳过设施合同 {g["statuses"]["L2-SKIPPED"]} 份。对后两组单独用底层几何模型重问 3 秒，{retry_ok}/{sum(g["retry"].values())} 份可行。',"",
            f'四案发布永久叶割 {audit["leaf_sources"]} 条，全部核对原合同、原问和严格 CP-SAT 证明。摆块出割 {audit["heuristic_cuts"]} 条。随机分层抽取相对历史新增的 {audit["sample"]} 条，冷建守卫、外桩和不限电三问，严格无解 {audit["cold"]["INFEASIBLE"]}/{3*audit["sample"]}。无固定设施 L3/L4 另作转置冷证 {audit["diagonals"]["total"]} 次。本批严格流程在几何预筛之后直接询问 L4，L3 转置另取归档实例。{macro_note}',"",
            f'正式落盘逐图重开模拟器零步通过 {sum(audit["maps"].values())} 张。其中叶 {audit["maps"].get("叶",0)} 张、大区 {audit["maps"].get("大区",0)} 张、缩框 {audit["maps"].get("缩框",0)} 张、整厂 {audit["maps"].get("整图",0)} 张。另验单测图 {len(audit["unit_maps"])} 张。[独立总账](复核/独立复核.json) · [叶割](复核/抽样冷核.json) · [转置](复核/转置冷核.json) · [大区](复核/大区冷核.json) · [逐图](复核/验图.json)',"",
            "四案 CPU 集合两两不交，各案 3 核、6 GiB。各案内核内存高水位分别为 "+ "、".join(f'{k} {r["peak"]/2**30:.2f} GiB' for k,r in audit["resources"].items())+"。各案高水位之和为 "+f'{sum(r["peak"] for r in audit["resources"].values())/2**30:.2f}'+" GiB，是并行内存峰值的上界。","",
            "## 代表性实物",""]
    for k,records in samples.items():
        for n,r in records.items():
            d=r["folder"]
            lines.append(f'- {k} {n}，{r["machines"]} 台。[零步图]({d}/零步图.png) · [封口清单]({d}/封口.json)')
    lines+=["","正式批开始前，诊断运行验证了启动、分配、封口与日志。外桩未决的滚动规避补齐后，四案重新从空库计时。诊断数据未计入以上覆盖与割库。所有未合拢框继续开放。"]
    (HERE/"报告.md").write_text("\n".join(lines)+"\n")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("batch")
    generate(parser.parse_args().batch)
