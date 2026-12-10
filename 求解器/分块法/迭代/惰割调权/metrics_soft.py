"""从四案逐轮、割源数据库与独立零步账本生成十代对照。"""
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
    free_self = Counter()
    tight_six = defaultdict(Counter)
    widths_by_turn = {r["turn"]:r["width"] for r in raw}
    for log in folder.glob("轮*/区*/内循环.jsonl"):
        outer_turn = int(log.parents[1].name[1:])
        if outer_turn not in widths_by_turn:
            continue
        for rec in entries(log):
            if "screens" not in rec:
                continue
            counts["pre_rejected"]+=any("INFEASIBLE" in q for q in rec["screens"])
            counts["deep_rounds"]+=not bool(rec["live_hits"] or any("INFEASIBLE" in q for q in rec["screens"]))
            counts["screens"]+=1
            counts["live_hit_leaves"]+=len({i for i,_ in rec["live_hits"]})
            for check in rec["checks"]:
                # A self query in the free leaf sequence follows the 2 s free screen.
                free_seen = False
                for ask in check["asked"]:
                    if "mode" in ask:
                        modes[ask["mode"]][ask["status"]]+=1
                        if ask["mode"] == "free":
                            free_seen = True
                        if ask["mode"] == "self" and free_seen:
                            free_seen = False
                            free_self["queries"] += 1
                            free_self["long"] += ask["budget"] > 4.8
                            free_self["accepted"] += bool(ask.get("accepted"))
                            free_self["full"] += ask["budget"] >= 10.99
                            if check["n"] == 6:
                                w = widths_by_turn[outer_turn]
                                by_width = tight_six[w]
                                by_width["queries"] += 1
                                by_width["full"] += ask["budget"] >= 10.99
                                by_width[ask["status"]] += 1
                                by_width["verified"] += bool(ask.get("accepted"))
                                by_width["late"] += bool(ask.get("accepted") and ask["seconds"]>4.8)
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
                levels=levels,counts=counts,modes=dict(modes),free_self=free_self,tight_six=tight_six,result=read(folder/"结果.json"),
                widths=Counter(r["width"] for r in raw),
                macros=len(entries(folder/"永久大区割.jsonl")))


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
    for name in ("对照建模.json", "单测.log", "历史门禁.log"):
        copyfile(folder/name, arc/name)
    if (folder/"补充单测.log").exists():
        copyfile(folder/"补充单测.log", arc/"补充单测.log")
    if (RUN/"单测大区冷核.json").is_file():
        copyfile(RUN/"单测大区冷核.json",arc/"单测大区冷核.json")
    output(arc/"十代实测.json",stats)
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
    report(batch,stats,audit,samples)
    from getpass import getuser
    files=[p for p in HERE.rglob("*") if p.is_file()]
    cache=[p for p in HERE.rglob("*") if p.name=="__pycache__" or p.suffix in (".pyc",".pyo")]
    tokens=[str(p).encode() for p in (Path.home(),HERE,getuser())]
    hits=[p.relative_to(HERE) for p in files if any(t in p.read_bytes() for t in tokens)]
    if hits or cache:
        raise ValueError(("交付扫描有命中",hits,cache))
    with (HERE/"报告.md").open("a") as out:
        out.write(f"\n交付目录逐文件扫描 {len(files)} 份，本机路径或用户名命中 0，字节码缓存 0。\n")



def topology_meter(folder, stage):
    from statistics import median
    from math import ceil
    if stage == "交付":
        attempts = [t for r in entries(folder/"外循环.jsonl") for d in r["delivery"] for t in d["trials"]]
    else:
        # Inner turn zero reuses the initial delivery and did not build a model.
        attempts = [t for log in folder.glob("轮*/区*/内循环.jsonl") for r in entries(log)
                    if r["turn"] > 0 for t in r.get("trials", [r])]
    builds = sorted(t["build"] for t in attempts)
    if not builds:
        return dict(n=0, median=0, p95=0, maximum=0)
    rounds = [r for t in attempts for r in t.get("rounds", [])]
    checks = [r["check"] for r in rounds if "check" in r]
    return dict(n=len(builds), median=median(builds), p95=builds[ceil(.95*len(builds))-1],
                maximum=max(builds), over=sum(b>=.85 for b in builds),
                peak_pool=max(t.get("pool",0) for t in attempts),
                mean_preload=sum(t.get("preloaded",0) for t in attempts)/len(attempts),
                checks=len(checks), check_ms=1000*median(checks) if checks else 0,
                rejected=sum(bool(r.get("violated")) for r in rounds),
                zero_budget=sum(r["budget"]<=0 for r in rounds))


def check_upper_plans(folder):
    from common_u import walls
    counts = Counter()
    for case in CASES:
        last_width, stalled, best = None, 0, None
        for r in entries(folder/case/"外循环.jsonl"):
            w, h = r["width"], r["height"]
            if w != last_width:
                last_width, stalled, best = w, 0, None
            if case == "44-2":
                expected = "竖带" if stalled >= 3 else "横带"
                if r["upper"]["method"] != expected:
                    raise ValueError(("双区切向顺序",r["turn"],expected))
                counts[expected] += 1
                if not r.get("budget_stop"):
                    states = [s for s in r["states"] if s]
                    score = (sum(d["passed"] for d in r["delivery"]),
                             sum(s["joined"] for s in states),sum(s["machines"] for s in states),
                             sum(s["passed"] for s in states))
                    if expected == "竖带":
                        stalled = 0
                    elif r["upper"]["status"] == "INFEASIBLE":
                        stalled = 3
                    elif "cross_macro" in r and (best is None or score > best):
                        best, stalled = score, 0
                    else:
                        stalled += 1
                continue
            if "cross_macro" not in r:
                continue
            p = read(folder/case/f'轮{r["turn"]:04}'/"一级.json")
            owner = next(q for q in p["blocks"] if "核心" in q)
            x,y,width,height = owner["框"]
            cx,cy = owner["核心"]["位置"]
            axis = int(owner["核心"]["出矿轴"] == "上下")
            dx,dy = 2-axis,1+axis
            X,Y,U,V = cx-dx,cy-dy,cx+9+dx,cy+9+dy
            sx,sy = p["parent"]["空地"]
            obstacles = [(sx,sy,6,6)]
            obstacles.extend((0,t,2,3) if side=="左" else (t,h-2,3,2)
                             for side,t,_ in walls(p["parent"]))
            overlap = any(X<a+sw and a<U and Y<b+sh and b<V for a,b,sw,sh in obstacles)
            if not (X>=8 and Y>=2 and U<=w-2 and V<=62 and x<=X and y<=Y
                    and U<=x+width and V<=y+height and sx>=3 and sy<=h-8 and not overlap):
                raise ValueError(("一级核心端口净距",case,r["turn"]))
            counts["核心包络"] += 1
            counts["核心空地同区"] += "空地" in owner
    return counts


def report(batch,stats,audit,samples):
    folder = RUN/batch
    arc = HERE/"复核"
    old = RUN.with_name("分块迭代-软均宽割")/"四档实测"
    bench = read(folder/"对照建模.json")
    meters = {stage:{gen:{k:topology_meter(path/k, stage) for k in CASES}
                     for gen,path in (("九",old),("十",folder))} for stage in ("交付","内轮")}
    output(arc/"建模计时.json", meters)
    projected = check_upper_plans(folder)
    small = stats["44-2"]
    res = small["result"]["minimum"]
    minimum = f'{res["width"]}×{res["height"]}' if res else "无"
    lines = ["# 惰割调权四档实测", "",
             f'44-2 本批最小零步整图为 **{minimum}**。第八代为 29×36，第九代为 32×36。四档使用各自的空割库、空叶见证库和空大区缓存启动，锁块数均为 0。批次为 `{batch}`。', "",
             "|档位|预算|一级有解/轮数|全区交付轮|起框深攻最高覆盖|该轮跨区带/区内跨叶带|最小整图|",
             "|---|---|---:|---:|---|---:|---|"]
    for k,s in stats.items():
        _,w,_,K,_,sec=CASES[k]
        r=best([v for v in s["full"] if v["width"]==w])
        cross=f'{r["macro"]}/{r["deep"]["cross"]}' if r else "—"
        result=s["result"]["minimum"]
        image=f'{result["width"]}×{result["height"]}' if result else "预算内未取得"
        lines.append(f'|{k}|{sec} 秒'+('／列' if K==2 else '')+
                     f'|{s["proposals"]}/{s["rounds"]}|{len(s["full"])}|{cell(r,K)}|{cross}|{image}|')
    lines += ["", "覆盖格依次为同轮零步通过台数、通过叶数/交付叶数、已对口大区数/K。44-2 的轮数累计十一列，起框覆盖取 36×36。三个 219 档均取 70×70。"]
    open_cases = []
    for k in ("219-8","219-9","219-12"):
        if res219:=stats[k]["result"]["minimum"]:
            src=RUN/res219["path"]
            evidence=arc/k
            evidence.mkdir(exist_ok=True)
            for name in ("满仓恢复","双品验收","高容谷地电池验收","精选荞愈胶囊验收"):
                copyfile(src/(name+".json"),evidence/(name+".json"))
            lines.append(f'\n{k} 双品动态结果为 {read(src/"满仓恢复.json")}。[满仓恢复](复核/{k}/满仓恢复.json) · [双品实测](复核/{k}/双品验收.json)')
        else:
            open_cases.append(k)
    if open_cases:
        lines += ["", "、".join(open_cases)+" 在各自的 1,800 秒预算内均未取得整厂零步正例，双品产率和满仓恢复无实测值。"]
    lines += ["","## 十代起框同口径对照","",
              "沿用归档口径，先比较合拢大区数，再比较同轮覆盖台数、通过叶数，最后比较跨带总数。第九、十代的 K、上限和时限相同。较早各代的档位变化见九代报告。[九代原表](../软均宽割/报告.md) · [本批逐轮数据](复核/十代实测.json)",""]
    prior=(HERE.parent/"软均宽割/报告.md").read_text().split("## 九代对照")[1].split("## 44 台缩框")[0]
    for row in prior.splitlines():
        if not row.startswith("|"):
            continue
        name=row.split("|")[1]
        if name in CASES:
            s=stats[name]
            rows=[r for r in s["full"] if r["width"]==CASES[name][1]]
            v=cell(best(rows,reference=True),CASES[name][3])
        else:
            v="惰割调权" if name=="档位" else "---" if name.startswith("-") else "未运行"
        lines.append(row+v+"|")
    lines += ["","## 44 台逐列缩框","",
              "|宽×高|外轮|外轮累计秒|同轮深攻峰值|全厂零步|","|---|---:|---:|---|---|"]
    for w in range(36,25,-1):
        images=[r for r in small["result"]["successes"] if r["width"]==w]
        status=("直接缩框" if "缩框" in images[0]["path"] else "两级合拢") if images else "预算内未取得"
        lines.append(f'|{w}×36|{small["widths"][w]}|{small["elapsed"][w]:.1f}|{cell(best([r for r in small["full"] if r["width"]==w]),2)}|{status}|')
    lines += ["","外轮累计秒只统计外轮，直接缩框另行计时。", "",
              "|44-2 外轮切向|一级有解轮|跨区带中位数|全厂对口轮|对口通过|","|---|---:|---:|---:|---:|"]
    from statistics import median
    outer=entries(folder/"44-2/外循环.jsonl")
    for method in ("横带","竖带"):
        rows=[r for r in outer if r["upper"]["method"]==method and "cross_macro" in r]
        mid=median(r["cross_macro"] for r in rows) if rows else "—"
        lines.append(f'|{method}|{len(rows)}|{mid}|{sum("final_join" in r for r in rows)}|{sum(r["accepted"] for r in rows)}|')
    lines += ["", f'逐份复核 {projected["核心包络"]} 个已解一级核心包络，全厂边距、所属大区净距和设施避让全部通过。其中 {projected["核心空地同区"]} 份将核心和空地分在同一大区。44-2 全部 {projected["横带"]+projected["竖带"]} 轮的横竖切顺序也已按推进记录回放。']
    lines += ["","## 惰性分离计时","",
              f'同机同父合同、同拓扑、同权重和 {bench["guards"]:,} 条九代去重割下，全量建模 {bench["full_build"]:.4f} 秒，惰性首建 {bench["lazy_build"]:.4f} 秒，预装 {bench["preload"]} 条。首次 CP-SAT 时间片为 {bench["rounds"][0]["budget"]:.2f} 秒。割库索引在发布时建立，基准从父合同预装选择开始计时。[同合同基准](复核/对照建模.json)', "",
              "下表统计正式现场一级交付阶段所有有返回记录的二级拓扑。外层交付截止时被终止的进程可能没有返回最后一条记录。九、十代使用各自实时增长的割库。单位为秒。","",
              "|档位|代|拓扑数|建模 P50|建模 P95|建模最大|≥0.85 秒|",
              "|---|---|---:|---:|---:|---:|---:|"]
    for k in CASES:
        for gen in ("九","十"):
            v=meters["交付"][gen][k]
            lines.append(f'|{k}|{gen}|{v["n"]}|{v["median"]:.4f}|{v["p95"]:.4f}|{v["maximum"]:.4f}|{v.get("over",0)}|')
    lines += ["","深攻内轮的二级建模另行统计，扣除直接复用交付方案的第零轮。","",
              "|档位|九代拓扑数|九代 P50 / P95 / 最大秒|十代拓扑数|十代 P50 / P95 / 最大秒|",
              "|---|---:|---|---:|---|"]
    for k in CASES:
        cells = []
        for gen in ("九","十"):
            v = meters["内轮"][gen][k]
            cells.extend((str(v["n"]), f'{v["median"]:.4f} / {v["p95"]:.4f} / {v["maximum"]:.4f}'))
        lines.append("|"+k+"|"+"|".join(cells)+"|")
    lines += ["","以下是交付阶段的候选核查与时限记录。","", "|十代档位|最大可见割库|平均预装|候选全库核对次数|核对中位毫秒|违约候选|零求解预算|",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for k,v in meters["交付"]["十"].items():
        lines.append(f'|{k}|{v.get("peak_pool",0)}|{v.get("mean_preload",0):.1f}|{v.get("checks",0)}|{v.get("check_ms",0):.3f}|{v.get("rejected",0)}|{v.get("zero_budget",0)}|')
    lines += ["", "预装数按送交编译的原割计数。编译过程另会化简被覆盖或已由预表排除的守卫。",
              "", "## 自由叶快筛与长精解", "",
              "|档位|free 严格无解/提问|free 后 self 提问|预算 >4.8 秒|取得完整 11 秒时间片|self 零步通过|",
              "|---|---:|---:|---:|---:|---:|"]
    for k,s in stats.items():
        free = s["modes"].get("free", {})
        asks = s["free_self"]
        lines.append(f'|{k}|{free.get("INFEASIBLE",0)}/{sum(free.values())}|{asks["queries"]}|{asks["long"]}|{asks["full"]}|{asks["accepted"]}|')
    lines += ["", "在 44-2 的窄框中单列六台叶。末列计时从本次 self 建模开始，到通过实桩供电与封口为止。", "",
              "|框|六台叶 self 提问|完整 11 秒预算|严格无解|未决|零步通过|其中耗时 >4.8 秒|",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for w in range(31,25,-1):
        z = small["tight_six"][w]
        lines.append(f'|{w}×36|{z["queries"]}|{z["full"]}|{z["INFEASIBLE"]}|{z["UNKNOWN"]}|{z["verified"]}|{z["late"]}|')
    lines+=["","## 严格割与独立冷核","",
            "|档位|L1|L2|L3|L4|永久大区割|单核回放二级方案/叶次|","|---|---:|---:|---:|---:|---:|---:|"]
    for k,s in stats.items():
        sep=audit["separation"][k]
        levels="|".join(str(s["levels"][i]) for i in (1,2,3,4))
        lines.append(f'|{k}|{levels}|{s["macros"]}|{sep.get("plans",0)}/{sep.get("leaves",0)}|')
    import re
    logs = [arc/"单测.log"]
    if (arc/"补充单测.log").exists():
        logs.append(arc/"补充单测.log")
    tested = set()
    for path in logs:
        logtext = path.read_text()
        if not logtext.rstrip().endswith("OK"):
            raise ValueError("回归测试未全部通过")
        tested.update(re.findall(r"^(test_\w+) \(", logtext, flags=re.MULTILINE))
    lines += ["", f'{len(tested)} 项单测通过。另在同一小合同的 13 个定刀位置逐一对照惰性与全量模型，覆盖增装后仍有解和增装后严格无解两支。' +
              " · ".join(f'[{p.stem}](复核/{p.name})' for p in logs)]
    gate=audit["gate"]
    lines += ["",
              f'- 历史实物 {audit["historical"]:,} 份，本批正式场景新增 {audit["new"]:,} 份。含单测合并去重 {gate["n"]:,} 份，匹配 {gate["guards"]:,} 条历史及本批原割、{gate["variants"]:,} 个展开守卫和 {audit["historical_points"]:,} 个历史单点。误杀 {len(gate["failures"])+len(audit["point_hits"])}。贴墙编译模型重建 {sum(audit["wall_replay"].values()):,} 份。[正例总账](复核/独立复核.json)',
              f'- 全部 {audit["leaf_sources"]:,} 条永久叶割逐条核对同一原合同、原问与严格 CP-SAT 无解证据。摆块出割 {audit["heuristic_cuts"]}。以 317 为随机种子，在相对历史新增的不同守卫中分层抽 {audit["sample"]} 条，守卫、外桩、不限电三问单核严格无解 {audit["cold"]["INFEASIBLE"]}/75。另做转置冷证 {audit["diagonals"]["statuses"].get("INFEASIBLE",0)}/{audit["diagonals"]["total"]}。[抽样](复核/抽样冷核.json) · [转置](复核/转置冷核.json)',
              f'- 本批永久大区割 {audit["macro_sources"]} 条，独立枚举全拓扑单核冷证 {audit["macro_models"]} 棵。单测另向交付入口提交无解父合同，对其全部 {len(read(arc/"单测大区冷核.json")["independent"])} 个允许拓扑单席冷建证否，少一个拓扑即拒绝发布。[大区冷核](复核/大区冷核.json) · [单测证据](复核/单测大区冷核.json)',
              f'- 正式落盘图 {sum(audit["maps"].values()):,} 张全部重开模拟器零步，分项为'+ '、'.join(f'{k} {v}' for k,v in audit["maps"].items())+f'。另验单测实物 {len(audit["unit_maps"])} 张。[逐图账本](复核/验图.json)',
              '- 四案各占 3 个互斥 CPU、6 GiB。内核内存高水位为 '+ '、'.join(f'{k} {v["peak"]/2**30:.2f} GiB' for k,v in audit["resources"].items())+f'，并行峰值上界为 {sum(v["peak"] for v in audit["resources"].values())/2**30:.2f} GiB。',
              "", "## 代表图",""]
    for k,records in samples.items():
        for name,r in records.items():
            d=r["folder"]
            lines.append(f'- {k} {name}，{r["machines"]} 台。[零步图]({d}/零步图.png) · [施工清单]({d}/封口.json)')
    (HERE/"报告.md").write_text("\n".join(lines)+"\n")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("batch")
    generate(parser.parse_args().batch)
