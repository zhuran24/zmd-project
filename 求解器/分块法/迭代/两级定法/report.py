"""从运行账重建实验报告。"""

from collections import Counter
from itertools import product
import re
from base import HERE, RUN, read
from select_plans import ranking
from contracts import demand_rows
from model import roles


def table(d, cols, rows):
    d.extend(
        ["", "| " + " | ".join(cols) + " |", "|" + "|".join(["---"] * len(cols)) + "|"]
    )
    d.extend("| " + " | ".join(map(str, row)) + " |" for row in rows)
    d.append("")


def counts(c):
    return "、".join(f"{k} {n}" for k, n in sorted(c.items())) or "—"


def single(d):
    d.extend(["", "## 实验一　单级冷启动", ""])
    db = {}
    for group, w in (("单级一核", 1), ("单级", 8)):
        status = Counter()
        for path in (RUN / group).glob("*/结果.json"):
            r = read(path)
            db[w, r["method"], r["k"], r["cap"], r["mode"], r["budget"]] = r
            status[r["status"]] += 1
        d.append(f"\n{w} worker 实测 {status.total()}/32 案。{counts(status)}。")

    def score(r):
        if r is None:
            return "未测"
        first = f'{r["history"][0][0]:.2f}' if r["history"] else "—"
        return f'{r["build"]:.2f} / {first} / {r.get("cross","—")} / {r["status"]}'

    summary, progress = [], []
    for m, k, c, task in product(("A1", "A2"), (38, 40), (6, 8), ("first", "opt")):
        summary.append(
            [
                m,
                k,
                c,
                task,
                *[
                    score(db.get((w, m, k, c, task, t)))
                    for t in (60, 180)
                    for w in (1, 8)
                ],
            ]
        )
        r = db.get((8, m, k, c, task, 180))
        if r:
            log = (RUN / "单级" / f"{m}-{k}-{c}-{task}-180" / "进度.log").read_text()
            start = re.search(r"Starting search at ([0-9.]+)s", log)
            progress.append(
                [
                    m,
                    k,
                    c,
                    task,
                    r["variables"],
                    r["constraints"],
                    start[1] if start else "—",
                    r["branches"],
                    r["conflicts"],
                    f'{r["bound"]:.0f}' if task == "opt" else "—",
                    f'{r["solve"]:.2f}',
                ]
            )
    d.append(
        "\n每格依次为建模秒、首个见证的搜索秒、预算内最少跨带、终态。first 为纯可行，opt 为跨带优化。"
    )
    table(
        d,
        [
            "拓扑",
            "K",
            "cap",
            "任务",
            "1 核 60 s",
            "8 核 60 s",
            "1 核 180 s",
            "8 核 180 s",
        ],
        summary,
    )
    table(
        d,
        [
            "拓扑",
            "K",
            "cap",
            "任务",
            "变量",
            "约束",
            "进入搜索 s",
            "分支",
            "冲突",
            "目标下界",
            "搜索墙钟 s",
        ],
        progress,
    )
    d.append(
        "上表取八核 180 s 的 CP-SAT 响应摘要。每个子求解器的细分进度保存在进度日志。八核单案独占实验锁，一核对照最多同时跑六案，因此墙钟的机器负载也有差别。下界是优化目标的下界，跨带上界只从已解码合同计算。旧单核 30 s 在这八个 K、cap、拓扑组合上均未决。"
    )

    starts = [float(row[6]) for row in progress if row[6] != "—"]
    unsat_budget = sum(
        r["status"] == "UNKNOWN"
        for key, r in db.items()
        if key[0] == 8 and key[-1] == 180
    )
    if starts:
        d.append(
            f"八核 180 s 案有 {len(starts)} 个进入主搜索，进入时间为 {min(starts):.2f}～{max(starts):.2f} s。其中预算结束仍未得见证的案例共 {unsat_budget} 个。切线、26 规格分配和带网同时进入搜索。日志可以定位时间花在建模、预处理还是联合搜索，但无法再把未决归因到某一种约束。"
        )


def hierarchy(d):
    cases = [read(p) for p in sorted((RUN / "两级").glob("*/结果.json"))]
    succ = 0
    rows = []
    denied = Counter()
    for v in cases:
        rounds = v["rounds"]
        end = rounds[-1]
        succ += int("cross" in end)
        trail = []
        for r in rounds:
            if "regions" not in r:
                trail.append("一级" + r["macro"]["joint"]["status"])
                continue
            bad = r["failed"]
            bits = []
            for i in bad:
                z = r["regions"][i]["joint"]
                denied[z["status"]] += 1
                bits.append(
                    f'{i}{"I" if z["status"]=="INFEASIBLE" else "U"}({z["solve"]:.2f})'
                )
            trail.append(
                f'{len(r["regions"])-len(bad)}/{len(r["regions"])} ' + ",".join(bits)
            )
        mt = sum(end["macro"][s]["solve"] for s in ("fixed", "joint"))
        rows.append(
            [
                v["method"],
                v["m"],
                v["cap"],
                v["workers"],
                v["reserve"],
                len(rounds),
                " → ".join(trail),
                f"{mt:.2f}",
                end.get("macro_cross", "—"),
                end.get("cross", "—"),
                f'{end["end"]:.2f}',
            ]
        )
    d.extend(
        [
            "",
            "## 实验二　大区、子叶与回割",
            "",
            f"正式矩阵落账 {len(cases)}/48 组，{succ} 组取得完整 40 叶合同。一级预算 12 s，二级各区 10 s 并行。累计失败区次为 {counts(denied)}。每轮的 I 和 U 分别表示放开刀位后的 INFEASIBLE 和 UNKNOWN，括号为该阶段搜索秒。区号从零开始。",
            "",
            "一级秒为末轮两个搜索阶段之和，累计秒包含建模、解码、子区、回割与整厂独验。逐区的固定起点、联合求解和建模耗时保存在该组结果账。",
        ]
    )
    table(
        d,
        [
            "拓扑",
            "M",
            "cap",
            "一级线程",
            "最低净余 %",
            "轮数",
            "逐轮切通及失败区",
            "末轮一级 s",
            "跨区",
            "全厂跨叶",
            "累计 s",
        ],
        rows,
    )
    d.append(
        "每个带机子叶需自备桩，大区按台数除以 leaf_cap 向上取整计桩，专用叶另扣台数容量。二级继承逐口矿、核心、空地、半圈拆分以及邻区共享段和协调坐标。大区回割要求增加面积或减少负荷。对 UNKNOWN 的回传是搜索避让。"
    )
    for batch in ("初测", "投影回割", "投影实割"):
        for path in sorted((RUN / batch).glob("*/结果.json")):
            rec = read(path)
            seen = Counter(
                p["status"]
                for r in rec["rounds"]
                for p in r.get("projection", {}).values()
            )
            trail = " → ".join(
                str(rec["m"] - len(r["failed"])) if "failed" in r else "一级未得"
                for r in rec["rounds"]
            )
            d.append(
                f'补充批次 {batch}/{path.parent.name} 的逐轮切通区数为 {trail}（共 {rec["m"]} 区），耗时 {rec["rounds"][-1]["end"]:.1f} s。机型放宽投影 {counts(seen)}。'
            )
    incident = RUN / "无均分起点" / "复核.json"
    if incident.exists():
        proof = read(incident)
        d.append(
            f'在归档的 {proof["size"][0]}×{proof["size"][1]} 大区，均分起点缺失。自由刀位 CP 得到 {proof["full"]["joint"]["status"]}，耗时 {proof["full"]["joint"]["solve"]:.4f} s。去墙、去物流及专用叶的同拓扑投影为 {proof["projection"]["status"]}，耗时 {proof["projection"]["solve"]:.4f} s。将有向尺寸割传回 {len(proof["cuts"])} 个同叶数大区后重求，见投影实割批次。中断样本单列，正式矩阵按完整预算冷重跑该点。'
        )
    return succ


def lower(d):
    d.extend(["", "## 实验三　全厂逐叶实测", ""])
    best = {}
    for r in ranking():
        best.setdefault((r[2], r[3]), r)
    summaries, details = [], []
    for (cap, g), (cross, rel, _, _) in sorted(best.items()):
        path = RUN / rel
        flat = read(path.with_name("全厂.json") if g == "两级" else path)
        loc = path.parent / "普查"
        rates = Counter()
        for a, b, it, rate, n in flat["线路"]:
            rates[rate] += n
        measured = (loc / "汇总.json").exists()
        s = read(loc / "汇总.json") if measured else {}
        summaries.append(
            [
                g,
                cap,
                rel.rsplit("/", 1)[0],
                cross,
                counts(rates),
                len(flat["块"]),
                *[
                    s["status"].get(k, 0) if measured else "未测"
                    for k in ("零步通过", "INFEASIBLE", "UNKNOWN", "验收未过")
                ],
            ]
        )
        if measured:
            details.append((g, cap, cross, flat, loc, s))
    table(
        d,
        [
            "组",
            "cap",
            "入选目录",
            "跨叶",
            "按速率计带",
            "叶",
            "零步通过",
            "精确证否",
            "UNKNOWN",
            "验收未过",
        ],
        summaries,
    )
    d.append(
        "取同 cap 同方法中已核验的最低跨带。每叶先试原生构造，再冷建真实单线程精确块，CP 时限 22 s。两项任一取得实物并经正式模拟器零步验过，即计一叶通过。"
    )
    for g, cap, cross, flat, loc, s in details:
        rs = s["leaves"]
        ok = [r for r in rs if "area" in r]
        machines = sum(r["machines"] for r in ok)
        nr = (
            len(read(loc / "逐叶复核.json")["verified"])
            if (loc / "逐叶复核.json").exists()
            else "待核"
        )
        d.extend(
            [
                "",
                f"### {g} cap {cap}，跨叶 {cross} 条",
                "",
                f'零步通过 {len(ok)}/{len(rs)}（{100*len(ok)/len(rs):.1f}%）。含制造机的通过叶有 {sum(bool(r["machines"]) for r in ok)} 个，覆盖 {machines}/219 台。重新封口的独立复验数为 {nr}。',
            ]
        )
        half = Counter()
        for leaf in flat["块"]:
            half.update(leaf["半圈拆分"])
        d.append(
            f"两种半圈实际拆分台数为 {counts(half)}。跨带计数包括 10/20 速材料与 3/4 速核心成品。"
        )
        a = s["area"]
        ks = [
            "框面积",
            "机身",
            "墙口",
            "核心",
            "空地",
            "带",
            "桥",
            "分汇",
            "桩",
            "碎空",
            "只供路过",
        ]
        table(d, ["已验叶"] + ks, [[len(ok)] + [a.get(k, 0) for k in ks]])
        tracks = poles = 0
        for row in flat["块"]:
            q = row["合同"]
            incoming = sum(t["向"] == "进" for t in q["过界带"])
            sinks = sum(n * len(ins) for _, n, ins, _, _ in roles(q))
            sinks += len(demand_rows(q.get("核心", {}).get("收货", [])))
            front = sum(r["数"] for r in q.get("墙口", []))
            tracks += max(front, incoming + (max(0, sinks - incoming) + 1) // 2)
            poles += 4 * row["电桩"]
        d.append(
            f"按全厂各合同的必需入带、内部收货轴、墙口出带与自备桩计，下界为运输 {tracks} 格、桩 {poles} 格，合计 {tracks+poles}/1,320。这项下界可以计到全部叶，但没有计全转弯和跨块借道距离。"
        )
        extra = sum(a.get(k, 0) for k in ("带", "桥", "分汇", "桩"))
        if machines:
            proj = 3325 * extra / a["机身"]
            d.append(
                f"已验叶的运输、分汇与供电共 {extra} 格。按同样的附加占格／机身比率外推，整厂约需 {proj:,.0f} 格附加占地，对应总量 {3580+proj:,.0f}/4,900。这个外推仅来自已通过的 {machines} 台，有幸存者偏差。"
            )
            occupied = [r["area"] for r in ok if r["machines"]]
            cost = sum(z[key] for z in occupied for key in ("带", "桥", "分汇", "桩"))
            manufacturing = 3325 * cost / a["机身"]
            d.append(
                f"单取含机器的通过叶，其运输及桩为 {cost} 格，按相同机身比率折算为 {manufacturing:,.0f} 格。此口径尚需另计设施专用叶和纯借道叶。"
            )
        else:
            d.append(
                f"已验叶的运输与供电合计 {extra} 格。制造机样本数为零，按机身密度外推整厂用地的比率无定义。"
            )
        d.append(
            "只供路过是带桥的子集，碎空包括框中未施工的散格。单凭成功叶无法判定整厂的 1,320 格预算够用。"
        )
        diag = (
            {r["i"]: r["cause"] for r in read(loc / "分因.json")}
            if (loc / "分因.json").exists()
            else {}
        )
        d.append("\n诊断计数为 " + counts(Counter(diag.values())) + "。")
        if (loc / "分因.json").is_file():
            diagnostics = read(loc / "分因.json")
            long = [r for r in diagnostics if "extended" in r]
            split = [
                r for r in diagnostics if "splitter_trial" in r or "splitter_area" in r
            ]
            d.append(
                f'首轮 UNKNOWN 的 60 秒同种子复测为 {counts(Counter(r["extended"]["status"] for r in long))}。两种半圈机所在的 {len(split)} 叶另作原生独立分流构造补测，{sum("splitter_area" in r for r in split)} 叶取得零步见证。补测保留独立记录。'
            )
        rows = []
        for r, l in zip(rs, flat["块"], strict=True):
            x, y, w, h = r["frame"]
            q = l["合同"]
            fs = r["facilities"] + ([f'{len(q["墙口"])}墙口'] if q.get("墙口") else [])
            rows.append(
                [
                    r["i"],
                    f"{x},{y} {w}×{h}",
                    "/".join(map(str, r["shapes"])),
                    "/".join(fs) or "—",
                    r["ports"],
                    r["transit"],
                    r["net_space"],
                    r["exact"]["status"],
                    f'{r["exact"]["solve"]:.2f}',
                    r["result"],
                    diag.get(r["i"], "—"),
                ]
            )
        table(
            d,
            [
                "叶",
                "原点 宽×高",
                "3×3/5×5/6×4",
                "固定件",
                "界带",
                "必借道",
                "净余格",
                "精确 CP",
                "CP 秒",
                "实测",
                "诊断",
            ],
            rows,
        )
    primary = {loc for _, _, _, _, loc, _ in details}
    pilots = []
    for f in sorted((RUN / "两级").glob("*/轮*/普查/汇总.json")):
        if f.parent in primary:
            continue
        info = read(f)
        cp = info["status"]
        case = read(f.parents[2] / "结果.json")
        flat = read(f.parents[1] / "全厂.json")
        pilots.append(
            [
                str(f.parents[1].relative_to(RUN)),
                case["cap"],
                sum(row[-1] for row in flat["线路"]),
                cp.get("零步通过", 0),
                cp.get("INFEASIBLE", 0),
                cp.get("UNKNOWN", 0),
                sum(r["machines"] for r in info["leaves"] if "witness" in r),
            ]
        )
    if pilots:
        d.append("另列矩阵进行中先行冷测的完整分解，方便核对首轮观测。")
        table(
            d,
            ["先行普查", "cap", "跨叶", "通过叶", "证否", "超时", "实测覆盖台数"],
            pilots,
        )
    return details


def credited(batch, turn):
    p = RUN / batch / f"轮{turn}" / "普查" / "汇总.json"
    if not p.exists():
        return "—"
    return sum(r["machines"] for r in read(p)["leaves"] if "area" in r)


def main():
    d = [
        "# 219 台整厂在 70×70 的受控分块实验",
        "",
        "26 种制造规格的机身合计 3,325 格。46 个墙口占 138 格，核心占 81 格，预留空地占 36 格。4,900 − 3,325 − 138 − 81 − 36 = **1,320 格**，用于带、桥、桩、分汇器和碎空。46 个墙口出带格在上层预留，实物计入带桥一次。核心出 6 路源矿，直收 6 股成品，分别按 3/4 速守恒。",
        "",
    ]
    if (RUN / "环境.json").is_file():
        env = read(RUN / "环境.json")
        d.append(
            f'同机运行于 {env["cpu"]}，Python {env["python"]}，OR-Tools {env["ortools"]}，每个计算范围上限 {env["memory"]}。'
        )
    single(d)
    succ = hierarchy(d)
    details = lower(d)
    d.extend(["", "## 物理割小迭代", ""])
    fpath = RUN / "物理回传" / "结果.json"
    if fpath.exists():
        f = read(fpath)
        d.append(
            f'起点为 {f["source"]}，首轮通过 {f["initial_pass"]}/40 叶。在 {f["elapsed"]:.1f} s、{len(f["rounds"])} 轮中，最高达到 {f["best"]}/40。每个新完整方案均冷测全部叶。'
        )
        table(
            d,
            [
                "轮",
                "需改区数",
                "尺寸机型割数",
                "未切通区",
                "跨叶",
                "通过叶数",
                "实测台数",
                "累计 s",
            ],
            [
                [
                    r["turn"],
                    len(r["changed_regions"]),
                    len(r["physical"]) + len(r.get("mouth_cuts", [])),
                    str(r["failed"]),
                    r.get("cross", "—"),
                    r.get("passed", "无新完整合同"),
                    credited("物理回传", r["turn"]),
                    f'{r["end"]:.1f}',
                ]
                for r in f["rounds"]
            ],
        )
    else:
        d.append("本批尚无物理回传账。")
    pilot = RUN / "先行回传-cap8" / "结果.json"
    if pilot.is_file():
        r = read(pilot)
        d.append(
            f'cap=8 先行回传从 {r["initial_pass"]}/40 开始，{len(r["rounds"])} 轮用时 {r["elapsed"]:.1f} s，最高 {r["best"]}/40。'
        )
        table(
            d,
            ["先行轮次", "未切通区", "已核全厂通过叶", "实测台数", "累计 s"],
            [
                [
                    t["turn"],
                    str(t["failed"]),
                    t.get("passed", "无新完整合同"),
                    credited("先行回传-cap8", t["turn"]),
                    f'{t["end"]:.1f}',
                ]
                for t in r["rounds"]
            ],
        )
    repeated = []
    area_keys = [
        "框面积",
        "机身",
        "墙口",
        "核心",
        "空地",
        "带",
        "桥",
        "分汇",
        "桩",
        "碎空",
        "只供路过",
    ]
    for batch in ("物理回传", "先行回传-cap8"):
        for f in sorted((RUN / batch).glob("轮*/普查/汇总.json")):
            sample = read(f)
            repeated.append(
                [
                    batch,
                    f.parents[1].name,
                    sample["status"].get("零步通过", 0),
                    *[sample["area"].get(k, 0) for k in area_keys],
                ]
            )
    if repeated:
        d.append(
            "各轮零步通过叶的实物分项如下。每行对应单独的整厂分解，替代方案之间无需累加。"
        )
        table(d, ["批次", "轮", "通过叶", *area_keys], repeated)
    d.extend(
        [
            "",
            "## 核验与适用范围",
            "",
            "独验逐格重建覆盖、扣除两侧固定件后的共边容量与各货速的两端合同。还原层级时检查逐口矿种和绝对坐标、唯一核心与空地、半圈拆分、机器总数、专用叶、跨区线路及叶的协调段。上层核验器另外给出裸机身和含桩装箱快检，这些诊断和实物结果分别留账。",
            "",
            "精确否证适用于当前叶的框、设施、货速、真实分段、制造机顶线与自供电约定。原精确块按机器双口处理半圈拆分，原生还可尝试实体分汇器。一次叶否证无法推广为整厂无解。各放宽模型的超时保留为未决。",
            "",
            "单级沿用原 A 模型，两级额外选取专用叶、设施锚点、逐口矿、区域协调坐标和净余下限。两组有模型差异。参数、原始合同、全部分项计时和复验命令见[用法.md](用法.md)。",
        ]
    )
    if (RUN / "逐方案核验.json").exists():
        d.append(
            f'对全部 {len(read(RUN/"逐方案核验.json"))} 份候选从持久文件重做整厂核验，并重算了用于排序的跨带总数。'
        )
    if details:
        brief = "。".join(
            f'{g} cap {c} 方案跨叶 {x} 条，{s["status"].get("零步通过",0)}/{len(s["leaves"])} 叶零步通过'
            for g, c, x, _, _, s in details
        )
        d.insert(2, f"**{succ} 组两级参数切通整厂。{brief}。**\n")
    (HERE / "报告.md").write_text("\n".join(d) + "\n")


if __name__ == "__main__":
    main()
