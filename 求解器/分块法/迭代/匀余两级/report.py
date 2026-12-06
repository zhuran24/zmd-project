"""只用落盘的独验结果生成报告和机器可读密度账。"""

from statistics import median
from shared import RUN, HERE, read, write
from density import density, alternative_sample, EXTRA, composition
from compare import stats
from routes import account
from contracts import shape_counts
from allocation_a import TOTAL
from collections import Counter
from pathlib import Path


def table(head, rows):
    def line(r):
        return "| " + " | ".join(map(str, r)) + " |"

    return "\n".join([line(head), line(["---"] * len(head)), *(line(r) for r in rows)])


def render():
    root = RUN / "正式"
    cold = root / "最终冷核"
    final = read(cold / "普查.json")
    dec = read(cold / "选择.json")["source"]
    cap = read(cold / "层级.json")["cap"]
    den = density(cold)
    alternatives = alternative_sample()
    mix = composition(cold)
    write(
        cold / "密度.json", dict(den, alternative_groups=alternatives, composition=mix)
    )
    d = [
        "# 丙70x70 匀余两级受控实验",
        f"三档各冷测 40 叶。最终选择 cap={cap} 的 `{dec}`。重新冷建全部 40 叶后，正式零步通过 **{final['passed']}/40**，覆盖 **{final['machines']}/219 台制造机**。",
    ]
    first = read(root / f"cap{cap}" / "首轮" / "普查.json")
    physical = sum("witness" in r and r["n"] > 0 for r in final["leaves"])
    tight = stats(read(cold / "层级.json"))
    d.append(
        f"该档首轮通过 {first['passed']}/40、覆盖 {first['machines']} 台。最终冷核通过的叶中有 {physical} 个制造叶，制造叶净余格最小 / 中位 / 最大为 {tight['minimum']} / {tight['median']:g} / {tight['maximum']}。全部跨叶带 {tight['cross']} 条，其中 {tight['macro_cross']} 条跨大区。普通空条已消除。其余叶中，完整精确模型否证 {final['status'].get('INFEASIBLE',0)} 叶，另有 {final['status'].get('UNKNOWN',0)} 叶在 25 秒内未决。"
    )
    if final["passed"] < 40:
        d.append("全厂对口拼图的触发条件为所有叶均有零步见证，本次未触发。")
    else:
        d.append(f"全厂对口结果为 `{final['join']}`。")
    d += [
        "## 先核原题与核心门验",
        "原题有 26 规格、219 台。核心向外送 6 路源矿，接收 3 条四速电池、2 条四速胶囊和 1 条三速胶囊，共收 6 条成品带。任务描述中的 13 路收口与题库不符，所有实验使用原题的 12 条核心进出带。",
    ]
    d.append(
        "上一版二级调用把 reserve 减 10，联合目标为 1001 × cross − floor，普通叶没有非空下限。核心位置由一级固定在大区左上内缩两格。方机准入只检查裸矩形整除。这三项与其逐叶失败表相符。[旧版区域模型](../两级定法/regions.py) · [旧版两级入口](../两级定法/hierarchy.py) · [旧版普查](../两级定法/报告.md)"
    )
    d.append(
        table(
            ["改动", "本次实际约束", "如何复核"],
            [
                [
                    "专用叶",
                    "空地 36～48 格且零界带。核心居中，出矿与收货分面，禁止无关借道",
                    "实际邻段匹配直道，真实精确块解码再验正式零步",
                ],
                [
                    "余量分配",
                    "普通叶 3～cap 台。硬占地扣机身、墙口和桩，负荷含机器接口、边带及必借道。大区扣整片专用叶",
                    "逐叶重算净余及 8 × 净余 − 负荷，按制造叶报分布",
                ],
                [
                    "走廊与反馈",
                    "5×5 和 6×4 的排容量预留通道，快筛保留最少一桩、墙口出带格和机器双面接触格",
                    "只将取得否证的必要条件作为物理割，局部连退三次回传一级",
                ],
            ],
        )
    )
    core = read(RUN / "核心单测/总账.json")
    d.append(
        table(
            ["框", "出矿轴", "精确 CP", "精确块到正式复验 s", "运输格"],
            [
                (
                    f"{r['w']}×{r['h']}",
                    r["axis"],
                    r["exact"]["status"],
                    f"{r['seconds']:.3f}",
                    r["area"]["带"] + r["area"]["桥"],
                )
                for r in core
            ],
        )
    )
    d.append(
        "每个用例把各邻段的货速匹配到对应核心面的直道，再用真实精确块检查整条通路。整厂候选同样按自己的真实邻段单独复验。此处的 100% 对应表中用例与实际收录的核心叶。"
    )
    d += [
        "## 首轮、逐区反馈与独立冷核",
        "每个通过叶至少有一件原生或精确解码的施工实物，已经独立重新封口，且正式模拟器零步通过。叶级 UNKNOWN 保留为时限未决。",
    ]
    summary = []
    iteration = []
    measure = []
    for c in (6, 7, 8):
        src = root / f"cap{c}"
        book = read(src / "反馈.json")
        best = RUN / book["best"]
        plans = [("首轮", src / "首轮"), ("末轮保留", best)]
        if cap == c:
            plans.append(("最终冷核", cold))
        for label, p in plans:
            r = read(p / "普查.json")
            flat = read(p / "全厂.json")
            b = read(p / "层级.json")
            a = stats(b)
            coreq = next(z["合同"] for z in flat["块"] if "核心" in z["合同"])
            space = next(z["合同"]["框"] for z in flat["块"] if "空地" in z["合同"])
            summary.append(
                [
                    c,
                    label,
                    len(b["budgets"]),
                    a["macro_cross"],
                    a["cross"],
                    f"{a['minimum']} / {a['median']:g} / {a['maximum']}",
                    f"{r['passed']}/40",
                    f"{r['machines']}/219",
                    r["status"].get("INFEASIBLE", 0),
                    r["status"].get("UNKNOWN", 0),
                ]
            )
            if label == "首轮":
                measure.append(
                    [
                        c,
                        f"{space[2]}×{space[3]}",
                        "/".join(
                            str(sum(v["边"] == side for v in coreq["过界带"]))
                            for side in "上右下左"
                        ),
                        sum(r["n"] == 0 for r in r["leaves"]),
                        f'{r["seconds"]:.1f}',
                    ]
                )
        for z in book["rounds"]:
            probes = sum(1 for t in z.get("trials", []) if t.get("trial"))
            retests = len(z.get("retested", [])) + len(
                z.get("merge", {}).get("retested", [])
            )
            iteration.append(
                [
                    c,
                    z["turn"],
                    ",".join(map(str, z["chosen"])),
                    retests,
                    probes,
                    z.get("passed", "—"),
                    f"{z['best'][0]} / {z['best'][1]}",
                    f"{z['seconds']:.1f}",
                ]
            )
    d.append(
        table(
            [
                "cap",
                "方案",
                "大区",
                "跨大区",
                "跨叶总带",
                "制造叶净余 最小 / 中位 / 最大",
                "通过叶",
                "覆盖制造机",
                "精确否证¹",
                "未决¹",
            ],
            summary,
        )
    )
    d.append(
        "¹ 两列按整叶验收后的最终状态计数。原生和精确块的各自状态、CP 秒数、失败原因另存逐叶账。上一版 cap=6 为 1/40、覆盖 0 台，cap=8 为 9/40、覆盖 6 台，其中 7 个通过叶是无机器的普通空条。上一版的 [3, 99] 包含专用叶。按同口径只取制造叶，上一版 cap=6 的最小 / 中位 / 最大为 3 / 20 / 71，cap=8 为 6 / 23 / 82。本表均按面积减机身、墙口实体和预留电桩计算。"
    )
    d.append(
        "上一版 cap=6 的空地框是 15×9，cap=8 的空地框是 12×9，兼带 4 个墙口。cap=8 的另七片普通空条合占 132 格。修复后普通叶一律至少三台。扩大核心框也要占用余量。相对于旧 cap=6 的 12×14 和旧 cap=8 的 13×12，15×15 核心叶分别多用 57 格和 69 格。"
    )
    d.append(
        table(
            [
                "cap",
                "空地专用框",
                "核心上/右/下/左条数",
                "0 台专用叶",
                "完整首轮墙钟 s",
            ],
            measure,
        )
    )
    d.append(
        table(
            [
                "cap",
                "轮",
                "尝试大区",
                "增量复测叶次²",
                "额外焦点实测",
                "候选通过叶",
                "保留通过叶 / 台",
                "墙钟 s",
            ],
            iteration,
        )
    )
    d.append(
        "² 计入择区合并时确实需要重测的邻叶。刀位改变后，即使对侧台数相同，只要邻段可用格、邻号或货速变化，也要重测。候选缺失的轮次保留上轮完整方案。各替代方案的制造机覆盖不能相加。"
    )
    extended = []
    for f in sorted(root.glob("cap*/延时/延时.json")):
        ext = read(f)
        extended.append(
            [
                f.parent.parent.name,
                len(ext["trials"]),
                dict(Counter(x["result"] for x in ext["trials"])),
                ext["updated"]["passed"],
                ext["updated"]["machines"],
            ]
        )
    start = min(p.stat().st_mtime for p in root.glob("cap*/首轮/普查/叶*/题目.json"))
    span = (cold / "普查.json").stat().st_mtime - start
    write(
        cold / "计时.json",
        dict(
            from_event="三档首轮第一叶题目落盘",
            to_event="最终全厂冷普查完毕",
            wall_seconds=span,
        ),
    )
    d.append(
        f"从三档首轮第一叶题目落盘到最终 40 叶冷普查完成，实测墙钟窗口 {span/60:.1f} 分钟，包含中间上层重切、复验与调度时间。"
    )
    d.append(
        table(
            ["档", "新种子 60 s 叶数", "复测结果", "含复测通过叶", "含复测制造机"],
            extended,
        )
    )
    d += [
        "## 1,320 格密度账",
        "4,900 格扣除机身 3,325 格、46 个墙口 138 格、核心 81 格、预留空地 36 格，余 1,320 格。40 叶方案有 38 个制造叶，至少要在框内留 152 格给桩。墙口前出带、机器收发接触格及纯借道均可能使用运输格，实物不重复计格。",
    ]
    headers = [
        "叶内机身组合",
        "全厂叶 / 台",
        "已验叶 / 台",
        "机身",
        "墙口",
        "核心",
        "空地",
        "带",
        "桥",
        "分汇",
        "桩格",
        "碎空",
        "纯借道格",
        "同层条件外推",
    ]
    rows = []
    for z in den["strata"]:
        a = z["target"]
        v = z["measured"]
        rows.append(
            [
                z["group"],
                f"{a['leaves']} / {a['n']}",
                f"{v.get('leaves',0)} / {v.get('n',0)}",
                *[
                    v.get(k, 0)
                    for k in (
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
                    )
                ],
                "无样本" if z["projection"] is None else f"{z['projection']:.1f}",
            ]
        )
    d.append(table(headers, rows))
    d.append(
        f"两片专用叶锁定 {den['dedicated_budget']} 格原始余量，其中零步实物的碎空为 {den['dedicated_spare']} 格。制造叶可用于运输、桩和碎空的总额为 {den['manufacturing_budget']} 格，扣最少电桩后为 {den['manufacturing_budget']-152} 格。"
    )
    d.append(
        f"最终冷核实测到的运输、分汇与桩合计 **{den['observed']} 格**。按每个实际合同的必需入带、机器收口、墙口出带和最少电桩，全部 40 叶的必要下界为 **{den['full_floor']}/1,320**。若保留所有通过叶当前的实物，对余叶仍只计下界，合计至少 **{den['conditional_floor']} 格**。这两个下界都没有覆盖所有转弯或真实走带距离。"
    )
    d.append(
        f"分层按叶内出现的三种机身组合。有样本的层按实测附加占格与机身面积比乘该层整厂机身面积。另加已验专用叶实物。已覆盖层的条件估值合计 {den['supported_projection']:.1f} 格，缺样本层包含 {den['unsupported_machines']}/219 台。已验制造规格为 {len(+Counter(den['observed_specs']))}/26。"
    )
    d.append(
        "跨正式替代方案以完整叶合同及其实边去重后的制造叶样本如下。此处“台次”允许同一整厂库存参与不同分解，仅用于描述观察范围。"
    )
    d.append(
        table(
            [
                "机身组合",
                "不同实物合同",
                "台次",
                "机身面积",
                "带",
                "桥",
                "分汇",
                "桩格",
                "碎空",
            ],
            [
                [
                    k,
                    v["leaf"],
                    v["n"],
                    *[v[z] for z in ("机身", "带", "桥", "分汇", "桩", "碎空")],
                ]
                for k, v in sorted(alternatives.items())
            ]
            or [["无", 0, 0, 0, 0, 0, 0, 0, 0]],
        )
    )
    d.append(
        f"把相同矩形与相同库存的路由变体合并为一组（组内取中位数），得到 {mix['groups']} 组、{mix['machine_observations']} 台次、{len(mix['specs'])}/26 规格。三种身形的样本台次为 {mix.get('observed',[0,0,0])}，全厂台数为 {mix['target']}。这些替代设计间可能重复使用同一台机器。"
    )
    if "estimate" in mix:
        coeff = " / ".join(f"{v:.1f}" for v in mix["beta"])
        d.append(
            f"探索性的按身形估算用非负最小二乘拟合每叶运输和超出基本一桩的占格。3×3、5×5、6×4 每台系数依次为 {coeff} 格，加上制造叶基本桩及已验专用叶实体 {mix['baseline']} 格，对应整厂 **{mix['estimate']:,.0f} 格**附加占地。计入 255 格墙口、核心和预留区，对应非机身面积 {mix['estimate']+255:,.0f} 格。拟合的叶级均方根残差为 {mix['residual']:.1f} 格。"
        )
        if "sensitivity" in mix:
            lo, hi = mix["sensitivity"]
            d.append(
                f"逐组留一后，{mix['estimable_loo']}/{mix['groups']} 次保留三形满秩，对应外推为 {lo:,.0f}～{hi:,.0f} 格。这是对样本选择的敏感性范围，不能当成随机抽样置信区间。"
            )
    if "calibrated" in mix:
        lo, hi = mix["calibrated"]
        d.append(
            f"再要求成功样本的非负权重精确匹配 38 个制造叶和三形总台数，所有可行重加权给出 {lo:,.0f}～{hi:,.0f} 格。未匹配各规格的物流和借道，因此仍属条件估计。"
        )
    else:
        d.append("成功样本无法通过非负重加权同时再现 38 个制造叶和全厂三形总台数。")
    d.append(
        "成功叶由求解和验收筛选，机器复杂度、边段和借道分布均有偏差。未覆盖的制造叶没有实物密度观测。无法据此判定整厂真实需求高于或低于 1,320 格。"
    )
    d += [
        "## 受控矩阵与上层口径",
        "下表的跨带总数含跨大区带。墙钟包括该点实际执行的起点生成、快筛、联合搜索与独验。之前已落盘的自动起点只计读取。同一格点的首次状态保存在 first_trial。并叶补测从较多叶的已验合同枚举同区矩形相邻且总数未超 cap 的两个制造叶，经真实两级 A 再切和快筛后才计准入。重分大区起点沿现有叶的贯通边线分区，子叶数可为 3～7，然后重新联合求解。直接复核既有同档合同的点在表内注明。",
    ]
    mat = []

    def supplemental_seconds(rec):
        if not rec:
            return 0
        return (
            rec.get("merge_seconds", 0)
            + rec.get("macro_seconds", 0)
            + supplemental_seconds(rec.get("first_trial"))
        )

    matrix_count = 0
    for p in sorted((root / "矩阵").glob("*/结果.json")):
        r = read(p)
        matrix_count += int(r["status"] == "准入")
        mat.append(
            [
                r["k"],
                r["m"],
                r["cap"],
                (
                    r["status"]
                    + (
                        "（既有合同复核）"
                        if r.get("existing_admission")
                        else (
                            "（重分大区再切）"
                            if r.get("macro_trials") and r.get("first_trial")
                            else "（并叶再切）" if r.get("first_trial") else ""
                        )
                    )
                ),
                f"{r['seconds']+supplemental_seconds(r):.1f}",
                r.get("macro_cross", "—"),
                r.get("cross", "—"),
                (
                    f"{r['minimum']} / {r['median']:g} / {r['maximum']}"
                    if "minimum" in r
                    else "—"
                ),
            ]
        )
    d.append(
        table(
            [
                "叶数",
                "大区",
                "cap",
                "状态",
                "墙钟 s",
                "跨大区",
                "跨叶总带",
                "制造叶净余 最小 / 中位 / 最大",
            ],
            mat,
        )
    )
    d.append(
        f"共测 {len(mat)} 个参数点，{matrix_count} 点取得通过完整合同独验与快筛的候选。38 叶、cap=6 的容量上界是 (38−2)×6=216 台。其他未切通状态均限于相应的拓扑、邻域与时间预算。各档首轮在 40 叶合格候选中选取，后续以零步通过数为先，平手以制造机覆盖数选择。"
    )
    d += [
        "## 最佳方案逐叶冷复核",
        "净余格为模板中预留一桩后的余额，碎空来自实物。实物表只给已经零步验收的叶。",
    ]
    flat = read(cold / "全厂.json")
    details = []
    areas = []
    for r, z in zip(final["leaves"], flat["块"]):
        q = z["合同"]
        x, y, w, h = q["框"]
        details.append(
            [
                r["i"],
                f"{x},{y} {w}×{h}",
                "/".join(map(str, shape_counts(q))),
                r["wall"],
                r["ports"],
                r["transit"],
                r["avail"],
                r["exact"]["status"],
                f"{r['exact']['solve']:.2f}",
                r["result"],
            ]
        )
        if "area" in r:
            areas.append(
                [
                    r["i"],
                    r["n"],
                    *[
                        r["area"][k]
                        for k in (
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
                        )
                    ],
                ]
            )
    d.append(
        table(
            [
                "叶",
                "原点与框",
                "3×3/5×5/6×4",
                "墙口",
                "界带",
                "必借道",
                "净余",
                "精确块",
                "CP s",
                "零步",
            ],
            details,
        )
    )
    d.append(
        table(
            [
                "叶",
                "台数",
                "框面积",
                "机身",
                "墙口",
                "核心",
                "空地",
                "带",
                "桥",
                "分汇",
                "桩格",
                "碎空",
                "纯借道",
            ],
            areas,
        )
    )
    events = []

    def walk(v):
        if isinstance(v, dict):
            if "corridor" in v and "seconds" in v and "status" in v:
                events.append(v)
            for t in v.values():
                walk(t)
        elif isinstance(v, list):
            for t in v:
                walk(t)

    for pattern in ("cap*/候选*/筛查.json", "cap*/反馈.json", "矩阵/*/结果.json"):
        for f in root.glob(pattern):
            walk(read(f))
    times = [v["seconds"] for v in events if v["status"] != "专用叶"]
    counts = Counter(v["status"] for v in events)
    d.append(
        f"正式候选、反馈与矩阵共记录 {len(times)} 次制造叶接触格快筛，{counts['INFEASIBLE']} 次取得必要条件否证，{counts['UNKNOWN']} 次未决。墙钟中位 {median(times):.3f} s，最大 {max(times):.3f} s，达到 0.5 s 的记录 {sum(t>=.5 for t in times)} 次。这是筛查调用次数，包含不同轮次再访的叶。"
    )
    audit = read(root / "核验总账.json")
    d.append(
        f"独立复验覆盖 {len(audit['surveys'])} 份完整普查，按实际见证来源去重共 {audit['unique']} 个正式正例。六个核心单测的封口图另行重跑零步。"
    )
    d += [
        "## 复验范围",
        "候选合同由自动几何和库存起点启动，再由带整数刀位、机器计数和逐货速网络的两级联合模型求解。两级通过跨区整数库存和流投影协调。核心和空地各为独立专用叶。大机走廊容量属于保守准入域。接触格投影的否证才作为物理证据，UNKNOWN 仅作搜索避让。",
        "开发对照目录中的早期 HiGHS 接口曾用负下标读取变量上界，随后改为显式索引并增加回归单测。独验另退回一份方机容量不合的矩阵候选，已对一级刀位移动时受影响的固定库存大区同步施加容量约束并复测。另补齐了大区分规格总量显式等式。早期开发批次只提供通过全量校验的自动起点，正式矩阵、通过率和密度读自正式运行目录。首轮与较早局部反馈以完整起点的跨带总数限制增幅，后续局部轮将不变区的跨带从基数扣除，再对活动部分设上限。第六轮固定制造正例的邻带重新协调细网。各档使用同一原题、下层与验收口径，轮间搜索策略有调整，因此不能把增益单独归因于某一项修复。",
        "复验命令和运行账索引见[用法.md](用法.md)。",
    ]
    (HERE / "报告.md").write_text("\n\n".join(d) + "\n")


if __name__ == "__main__":
    render()
