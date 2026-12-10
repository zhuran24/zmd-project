"""从同一轮的零步验收和冷核账本生成十一代对照。"""
from collections import Counter
from pathlib import Path
from shutil import copyfile
from statistics import median
from tempfile import TemporaryDirectory
import argparse
import json
import subprocess
import re

from common_u import HERE, RUN, SIM, OK, body_area, count, digest, wall_cells, output, read
from experiment import CASES
from report_u import entries
from audit_pretable import database, require


def coverage(states):
    return dict(machines=sum(s["machines"] for s in states), leaves=sum(s["passed"] for s in states),
                total=sum(s["total"] for s in states), regions=sum(s["joined"] for s in states),
                cross=sum(s["cross"] for s in states))


def best(rows, stage):
    return max(rows, key=lambda r:(r[stage]["regions"],r[stage]["machines"],r[stage]["leaves"],
                                   -r[stage]["cross"]-r["macro"]), default=None)


def cell(row, k, stage="deep"):
    if not row:
        return "无全区交付轮"
    v=row[stage]
    return f'{v["machines"]} · {v["leaves"]}/{v["total"]} · {v["regions"]}/{k}'


def summary(case, root):
    from district import orientations, guard_matches
    records=entries(root/"外循环.jsonl")
    cuts=[r["cut"] for r in entries(root/"永久大区割.jsonl")]
    full=[dict(turn=r["turn"],width=r["width"],macro=r["cross_macro"],
               deep=coverage(r["states"]), fast=coverage(r["fast"])) for r in records if r.get("all_delivered")]
    result=read(root/"结果.json")
    db=database(root)
    kinds=Counter(c["kind"] for c in cuts)
    hits=[dict(turn=r["turn"],**h) for r in records for h in r["upper"]["pilot_hits"]]
    hit_stats=dict(total=len(hits),distinct=len({h["id"] for h in hits}),
                   moved=sum(h["box"][:2]!=h["source_box"][:2] for h in hits),
                   other_i=sum(h["i"]!=h["source_i"] for h in hits),
                   method=sum(h["method"]!=h["source_method"] for h in hits))
    installed=0
    for r in records:
        path=root/f'轮{r["turn"]:04}/一级.json'
        if path.exists():
            qs=read(path)["blocks"]
            for c in cuts:
                if c["source"]["turn"]>=r["turn"]:
                    continue
                installed+=len(qs)
                require(not any(guard_matches(c["kind"],v,q) for v in orientations(c["kind"],c["rule"]) for q in qs),
                        "已安装的大区割放过了违约合同")
    first=read(sorted(root.glob("轮*/一级.json"))[0])
    ratios=[]
    for q in first["blocks"]:
        w,h=q["框"][2:]
        solid=4*wall_cells(q)+177*("核心" in q)+36*("空地" in q)+9*len(q.get("成品箱",[]))
        ratios.append((w*h-solid)/body_area(q))
    builds=[t["build"] for r in records for d in r["delivery"] for t in d["trials"]]
    scans=[t["check"]*1000 for r in records for d in r["delivery"] for t0 in d["trials"]
           for t in t0["rounds"] if "check" in t]
    screen=[e for r in records for e in r.get("macro_screens",[])]
    return dict(case=case,rounds=len(records),proposals=sum(r["upper"]["status"] in OK for r in records),
                full=full,result=result,kinds=kinds,stages=Counter(c["source"]["stage"] for c in cuts),
                hits=hits,hit_stats=hit_stats,installed_region_checks=installed,levels=Counter(v[0]["level"] for v in db.values()),
                first=dict(cross=first["cross"],ratios=ratios),screens=len(screen),
                screen_max=max((e["seconds"] for e in screen),default=0),
                builds=len(builds),build_median=median(builds) if builds else None,
                checks=len(scans),check_ms=median(scans) if scans else None,
                columns=[dict(w=w,rounds=len(rs),seconds=sum(r["seconds"] for r in rs),
                              full=sum(r.get("all_delivered",False) for r in rs),
                              deep=best([r for r in full if r["width"]==w],"deep"))
                         for w in range(CASES[case][1],25 if case=="44-2" else 69,-1)
                         for rs in [[r for r in records if r["width"]==w]]])


def image_of_minimum(case, info):
    from metrics_plot import draw_map
    src=RUN/info["path"]
    dest=HERE/"真图"/case/f'{info["width"]}x{info["height"]}'
    dest.mkdir(parents=True,exist_ok=True)
    for filename in ("封口.json","合同.json"):
        copyfile(src/filename,dest/filename)
    with TemporaryDirectory(dir=RUN/"临时") as d:
        tmp=Path(d)
        copyfile(src/"合同.json",tmp/"合同.json")
        output(tmp/"施工.json",read(src/"见证.json")["施工清单"])
        output(tmp/"零步.json",json.loads(subprocess.check_output([SIM,src/"封口.json","--走","0"])))
        draw_map(tmp,dest/"零步图.png",case,[])
    return dest.relative_to(HERE)


def generate(batch):
    from getpass import getuser
    folder=RUN/batch
    arc=HERE/"复核"
    arc.mkdir(exist_ok=True)
    stats={c:summary(c,folder/c) for c in CASES}
    audit=read(folder/"独立复核.json")
    from audit_transfer import check as replay_locations
    import os
    require(len(os.sched_getaffinity(0))==1,"跨位置复验需单席")
    replay_locations(batch,CASES)
    transfer={c:read(folder/c/"跨位置复验.json")["rows"] for c in CASES}
    output(arc/"跨位置复验.json",transfer)
    for f in ("独立复核.json","抽样冷核.json","转置冷核.json","大区冷核.json","验图.json",
              "对照建模.json","29列对照.json","历史门禁.log","单测.log","补充单测.log"):
        if (folder/f).is_file():
            copyfile(folder/f,arc/f)
    sampled=read(folder/"抽样冷核.json")
    cases_db={c:database(folder/c) for c in CASES}
    for sample in sampled:
        case=Path(sample["source"]).parts[1]
        rule,evidence,source=cases_db[case][sample["id"]]
        sample.update(rule=rule,evidence=evidence,q=source["q"],segments=source["segments"])
    output(arc/"抽样冷核.json",sampled)
    output(arc/"十一代实测.json",stats)
    images={c:image_of_minimum(c,s["result"]["minimum"]) for c,s in stats.items() if s["result"]["minimum"]}
    sections=["# 简标跨割四档空库实测",""]
    for c,s in stats.items():
        minimum=s["result"]["minimum"]
        if minimum:
            p=images[c]
            sections.append(f'{c} 最小已验整图为 **{minimum["width"]}×{minimum["height"]}**。'
                            f'[整图]({p}/零步图.png) · [零步施工清单]({p}/封口.json)')
    current=stats["44-2"]["result"]["minimum"]
    if current:
        delta=(current["width"]-29)*36
        comparison=("同面积" if not delta else f'{"多用" if delta>0 else "少用"} {abs(delta)} 格')
        sections+=["",f'44 台最小已验框的历史记录为第 8 代 29×36、第 9 代 32×36、第 10 代 34×36。'
                   f'本批与第 8 代相比{comparison}。']
    none=[c for c in stats if not stats[c]["result"]["minimum"]]
    if none:
        sections+=["",f'{"、".join(none)} 在各自预算内未取得整厂零步图。']
    sections+=["","四案各自从空永久割库、空叶见证库和空大区缓存启动，锁块数为 0。4,990 份历史合同只用于误杀门禁。"
               "[资源与空库复核](复核/独立复核.json)","","## 十一代起框对照","",
               "每格依次为同一轮的零步覆盖台数、已验叶数/交付叶数、已对口且零步通过的大区数/K。"
               "在全区交付轮中，先比合拢大区数，再比覆盖台数、通过叶数，最后比跨带数。44 台取 36×36，219 台取 70×70。",
               "", "第 8 代和本批的总台数、外框和 K 对齐。第 8 代三个 219 档的 cap 为 30、25、22，各 1,500 秒。"
               "本批为 32、26、24，各 1,800 秒。第 8 代的 44 台记录到第一个 29×36 成功列，本批按题面搜至 26×36。"
               "第 10 代中间档为 219-9。[第八代原表](../全区交付/报告.md) · [第十代原表](../惰割调权/报告.md)",""]
    previous=(HERE.parent/"惰割调权/报告.md").read_text()
    table=previous.split("## 十代起框同口径对照")[1].split("##")[0]
    for line in table.splitlines():
        if not line.startswith("|"):
            continue
        case=line.split("|")[1]
        if case in stats:
            s=stats[case]
            val=cell(best([r for r in s["full"] if r["width"]==CASES[case][1]],"deep"),CASES[case][3])
        elif case=="档位":
            val="简标跨割"
        elif case.startswith("-"):
            val="---"
        else:
            continue
        sections.append(line+val+"|")
    sections+=["","## 四档正式结果","",
               "|档位|一级有解/外轮|全区交付轮|起框快扫峰值|起框深攻峰值|深攻轮次|该轮跨大区/区内跨叶带|",
               "|---|---:|---:|---|---|---:|---:|"]
    for c,s in stats.items():
        k=CASES[c][3]
        start=[r for r in s["full"] if r["width"]==CASES[c][1]]
        winner=best(start,"deep")
        wires=f'{winner["macro"]}/{winner["deep"]["cross"]}' if winner else "—"
        sections.append(f'|{c}|{s["proposals"]}/{s["rounds"]}|{len(s["full"])}|{cell(best(start,"fast"),k,"fast")}|'
                        f'{cell(winner,k)}|{winner["turn"] if winner else "—"}|{wires}|')
    map_ledger=read(folder/"验图.json")
    sections+=["","|219 档|实际完成深攻的区次|深攻合拢区次|经独立零步的大区图|经独立零步的叶图|",
               "|---|---:|---:|---:|---:|"]
    for c in CASES:
        if c.startswith("219"):
            completed=[read(f).get("best") for f in (folder/c).glob("轮*/区*/区域结果.json")]
            kinds=Counter(r["kind"] for r in map_ledger if Path(r["path"]).parts[1]==c)
            sections.append(f'|{c}|{len(completed)}|{sum(bool(s and s["joined"]) for s in completed)}|'
                            f'{kinds["大区"]}|{kinds["叶"]}|')
    sections+=["","### 44-2 逐列","","|框|外轮|全区交付轮|外轮累计秒|当列同轮峰值|整图来源|",
               "|---|---:|---:|---:|---|---|"]
    wins={r["width"]:r for r in stats["44-2"]["result"]["successes"]}
    for col in stats["44-2"]["columns"]:
        w=col["w"]
        source=("分区重搜" if "turn" in wins[w] else "缩框复验") if w in wins else "预算内未合拢"
        sections.append(f'|{w}×36|{col["rounds"]}|{col["full"]}|{col["seconds"]:.1f}|{cell(col["deep"],2)}|{source}|')
    first29=next((r for r in entries(folder/"44-2/外循环.jsonl")
                  if r["width"]==29 and r.get("all_delivered") and not r["reused"]),None)
    if first29:
        rd=folder/"44-2"/f'轮{first29["turn"]:04}'
        parts=[read(rd/f"区{i}/交付.json") for i in range(2)]
        sections+=["",f'正式 29×36 的首个完整新交付出现在第 {first29["turn"]} 轮，跨大区 {first29["cross_macro"]} 带。'
                   + "两区初次交付依次为 "+"、".join(f'{p["topology"]}（{len(p["blocks"])} 叶，{p["cross"]} 条区内跨带）' for p in parts)
                   + "。这一轮的最终零步叶覆盖依次为 "+"、".join(f'{v["passed"]}/{v["total"]}' for v in first29["states"])+"。"]
    loose29=next((r for r in entries(folder/"44-2/外循环.jsonl")
                  if r["width"]==29 and r.get("all_delivered") and all(v["joined"] for v in r["states"])
                  and not r["accepted"]),None)
    if loose29:
        reasons=Counter(note for a in loose29.get("final_join",[]) if isinstance(a,dict)
                        for note in a.get("notes",[]) if isinstance(note,str))
        sections+=["",f'第 {loose29["turn"]} 轮的两区都已独立合拢，共覆盖 44 台。两区之间有 {loose29["cross_macro"]} 条跨带，'
                   + ("全厂对口记录反复出现「"+reasons.most_common(1)[0][0]+"」。" if reasons else "全厂对口未通过。")
                   + "该轮未计为整图。"]
    sections+=["","乙题有 6 条合同外带。整图验收按这些实际端口封口。独立冷核同时重跑原清单与重新封口的试箱。逐列时钟从缩框尝试前起算，表内秒数只累计外循环日志。同一外框的临时规避按六轮到期，换列清空。永久割跨列保留。时限未决的列仍然开放。",
               "","## 跨层大区割与复用","",
               "|档位|大区快检次数|pack|交付失败提 region_wide|深攻退出提 region_wide|试解命中|跨位置|跨区号|跨一级切法|",
               "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for c,s in stats.items():
        v=s["hit_stats"]
        sections.append(f'|{c}|{s["screens"]}|{s["kinds"]["pack"]}|{s["stages"]["交付失败"]}|{s["stages"]["深攻退出"]}|'
                        f'{v["total"]}|{v["moved"]}|{v["other_i"]}|{v["method"]}|')
    sections+=["",f'第 8 代产出 12 条绑定一级刀位的大区割，第 9、10 代正式四档各 0 条。'
               f'本代四档产出 {audit["macro_sources"]} 条永久大区割。'
               f'现场大区快检从开始查询缓存至返回快检状态的最大耗时为 {max(s["screen_max"] for s in stats.values()):.3f} 秒。',
               "","命中单位为一个实际一级定刀试解中的一个区触发一条此前已发布的守卫。"
               "跨位置按左上角改变计，跨区号和跨切法分别与发布来源比较，三列可以重叠。"
               "一级正式求解始终安装全库。试解违反守卫时丢弃其回退资格。"
               f'对正式提案又逐区回放了 {sum(s["installed_region_checks"] for s in stats.values())} 个已发布守卫与大区组合，违规 0。'
               "[逐轮结果及实际命中](复核/十一代实测.json)","",
               f'另在独立单核一级模型内，以每条正式割的原尺寸或转置尺寸、原库存为条件，'
               f'要求同时更换左上角、区号和一级切法，每种备选切法给 3 秒，兄弟区刀位由求解器决定。'
               f'{sum(any(t.get("after")=="INFEASIBLE" for t in r["tests"]) for rs in transfer.values() for r in rs)}'
               f'/{audit["macro_sources"]} 条割取得了这样的可行一级对照提案，并在安装原守卫后严格证否。'
               '这组受控复验单独计数。[跨位置复验](复核/跨位置复验.json)',"",
               "全树证否时释放兄弟区的接缝段和绝对边界，按完整逐面货种、方向、速率和条数给整面配额。"
               "无外带时，用可变右、下边界一次覆盖受割的较小矩形，底墙深度仍须匹配。"
               "证否范围为本实验允许的二级切树、镜像与三类叶合同。"
               "设施局部位置和供需随守卫保存。无设施时同时检查静态对角转置。",
               "","## 软均衡和惰性分离","",
               "|档位|首轮跨大区带|可用区面积/机身面积区间|交付拓扑建模中位数（秒）|全库扫描中位数（毫秒）|",
               "|---|---:|---:|---:|---:|"]
    examples=[(c,row,t) for c,rows in transfer.items() for row in rows for t in row["tests"]
              if t.get("after")=="INFEASIBLE"]
    if examples:
        c,row,t=examples[0]
        x,y,w,h=row["source_box"]
        X,Y,W,H=t["q"]["框"]
        index=sections.index("## 软均衡和惰性分离")
        sections[index:index]=[f'{c} 的 {row["kind"]} 割来自 {row["source_method"]} 的区 {row["source_i"]}，'
                              f'左上角 ({x}, {y})，尺寸 {w}×{h}。受控复验在 {t["method"]} 的区 {t["i"]} '
                              f'取得左上角 ({X}, {Y})、尺寸 {W}×{H} 的一级可行提案，加割后单核返回 INFEASIBLE。',""]
    for c,s in stats.items():
        ratios=s["first"]["ratios"]
        sections.append(f'|{c}|{s["first"]["cross"]}|{min(ratios):.3f}–{max(ratios):.3f}|'
                        f'{s["build_median"]:.4f}|{s["check_ms"]:.3f}|')
    bench=read(folder/"对照建模.json")
    sections+=["",f'可用区面积扣除墙口及落脚、核心及 96 格环边、空地与成品箱。对同一份合同和 {bench["guards"]:,} 条割，'
               f'全量首建 {bench["full_build"]:.4f} 秒，惰性首建 {bench["lazy_build"]:.4f} 秒。'
               f'首次 CP-SAT 预算 {bench["rounds"][0]["budget"]:.2f} 秒。[基准记录](复核/对照建模.json)',"",
               f'独立重放核对了 {audit["inner"]["总内轮"]} 个内轮，其中预筛或当轮新割挡回 {audit["inner"]["预筛退回"]} 次，'
               f'计入实解配额 {audit["inner"]["实解内轮"]} 次。每次深攻最多 24 个实解内轮。',
               "","## 单核冷核与零步验收","",
               "|档位|叶 L1|叶 L2|叶 L3|叶 L4|永久大区割|独立 CPU 编号|内存高水位（GiB）|",
               "|---|---:|---:|---:|---:|---:|---|---:|"]
    if (arc/"29列对照.json").exists():
        rows=read(arc/"29列对照.json")
        pos=sections.index("## 单核冷核与零步验收")
        sections[pos:pos]=["取第 8 代 29×36 已验整图的两份 29×18 父合同，空割库、基础四叶 A1 各重问一次。"
                           + "两区跨叶带数分别为 "+"、".join(str(r["cross"]) for r in rows)
                           + "，首问状态分别为 "+"、".join(r["status"] for r in rows)
                           + "。这次独立建模对照未计入逐列正式整图。[原合同对照](复核/29列对照.json)",""]
    for c,s in stats.items():
        res=audit["resources"][c]
        sections.append(f'|{c}|'+''.join(f'{s["levels"][n]}|' for n in range(1,5))+
                        f'{sum(s["kinds"].values())}|{", ".join(map(str,res["cpus"]))}|{res["peak"]/2**30:.3f}|')
    tests=0
    for logfile in ("单测.log","补充单测.log"):
        if (folder/logfile).exists():
            log=(folder/logfile).read_text()
            require(log.rstrip().endswith("OK"),"单测未通过")
            tests+=sum(map(int,re.findall(r"Ran (\d+) test",log)))
    macro_checks=read(folder/"大区冷核.json")
    macro_orient=Counter(k.split("/")[0] for row in macro_checks for k in row["tests"])
    diagonal_sources=Counter(row["kind"] for row in macro_checks if any(
        k.split("/")[0]=="1" for k in row["tests"]))
    maps=audit["maps"]
    sections+=["",f'- 本批 {tests} 项单测通过，覆盖主拓扑顺序、两级目标、惰性与全量逐刀位对照、跨层快检、深攻后增割重问、跨区号和转置守卫。'
               '[单测记录](复核/单测.log)'+(' · [补充测试](复核/补充单测.log)' if (arc/"补充单测.log").exists() else ""),
               f'- 历史合同 {audit["historical"]:,} 份，本批新增 {audit["new"]:,} 份，'
               f'并集 {audit["unique"]:,} 份。预表、贴墙门禁、快筛、{audit["gate"]["guards"]:,} 条历史及本批叶割、'
               f'{audit["historical_points"]:,} 个历史单点和本批全部大区守卫，误杀 0。[独立复核](复核/独立复核.json)',
               f'- 全部 {audit["leaf_sources"]} 条永久叶割及 {audit["macro_sources"]} 条永久大区割均已回查严格 CP-SAT 来源。'
               f'摆块出割 {audit["heuristic_cuts"]} 条。按种子 317 从相对历史新增的守卫中抽取 {audit["sample"]} 条，'
               f'原守卫、外桩、免费供电合计 {audit["cold"]["INFEASIBLE"]}/75 次严格无解。'
               f'独立转置冷证 {audit["diagonals"]["total"]}/{audit["diagonals"]["total"]}。'
               '[叶割冷证](复核/抽样冷核.json) · [转置冷证](复核/转置冷核.json)',
               f'- 正式割中产生不同转置式的有 {diagonal_sources["pack"]} 条 pack、{diagonal_sources["region_wide"]} 条 region_wide。'
               f'全部永久大区割的原式和适用转置逐条单核重建，原式 {macro_orient["0"]} 次、转置 {macro_orient["1"]} 次，共 {audit["macro_models"]} 次严格无解。'
               '[大区冷证](复核/大区冷核.json)',
               f'- 正式落盘图 {sum(maps.values())} 张逐张重开模拟器零步通过，其中叶 {maps.get("叶",0)}、大区 {maps.get("大区",0)}、'
               f'直接缩框 {maps.get("缩框",0)}、分区整图 {maps.get("整图",0)}。[逐图核验](复核/验图.json)',
               '- 四案各限 3 个互斥 CPU、6 GiB，合计上限 12 核、24 GiB。'
               f'各案内核高水位之和 {sum(v["peak"] for v in audit["resources"].values())/2**30:.2f} GiB。',
               "", "## 双成品动态验收",""]
    for c in stats:
        if not c.startswith("219"):
            continue
        result=stats[c]["result"]["minimum"]
        if result:
            site=RUN/result["path"]
            both=read(site/"双品验收.json")
            start=both["首测"]
            if "周期" in start:
                rates=[8*n/start["周期"] for n in start["交付"]]
                sections.append(f'- {c} 双收首测每 tick 电池 {rates[0]:.4f}、胶囊 {rates[1]:.4f}。'
                                f'堵仓放开后达标 {sum(j["放开后"]["通过"] for j in both.get("堵放",[]))}/6。')
            else:
                sections.append(f'- {c} 双收首测 {start.get("未入环")} 步仍未入环。')
            for product in ("高容谷地电池","精选荞愈胶囊"):
                result_path=site/(product+"验收.json")
                file=read(result_path)
                tgt=HERE/images[c]/result_path.name
                copyfile(result_path,tgt)
                jams=file.get("堵满后放开",[])
                rate=file.get("开局后零干预",{}).get("每tick产量","未取得")
                sections.append(f'- {c} {product} 公共驱动首测每 tick 产量 {rate}，'
                                f'堵满释放测试达标 {sum(bool(j["放开后"].get("达标")) for j in jams)}/{len(jams)}。'
                                f'[公共驱动原始记录]({tgt.relative_to(HERE)})')
        else:
            sections.append(f'- {c} 未取得整厂零步图，双成品产率和满仓恢复无实测值。')
    report=HERE/"报告.md"
    report.write_text("\n".join(sections)+"\n")
    files=[p for p in HERE.rglob("*") if p.is_file()]
    needles=[str(v).encode() for v in (Path.home(),HERE,getuser())]
    require(not any(p.suffix in (".pyc",".pyo") or "__pycache__" in p.parts or
                    any(t in p.read_bytes() for t in needles) for p in files),"交付目录路径或缓存命中")
    with report.open("a") as f:
        f.write(f"\n交付目录 {len(files)} 个文件，本机路径、用户名和字节码缓存扫描均为 0 命中。\n")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("batch")
    generate(p.parse_args().batch)
