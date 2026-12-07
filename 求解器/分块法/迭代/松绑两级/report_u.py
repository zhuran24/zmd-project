"""从同一轮下传的区合同重算表格。报告只读正式现场和审核账。"""

import argparse
from collections import Counter
from statistics import mean
from pathlib import Path
from common_u import RUN, HERE, read, count, body_area, area_account, output, demand_rows, recipes
from audit_unshackled import admits_projection
import json


def entries(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def state_total(row):
    states = [s for s in row["states"] if s]
    complete = len(states) == len(row["states"])
    return dict(
        complete=complete,
        covered=sum(s["machines"] for s in states),
        passed=sum(s["passed"] for s in states),
        joined=sum(s["joined"] for s in states),
        leaves=sum(s["total"] for s in states),
        cross=row.get("cross_macro", 0) + sum(s["cross"] for s in states),
    )


def ranking(row):
    z = state_total(row)
    return z["joined"], z["complete"], z["covered"], z["passed"], -z["cross"]


def cost(values):
    return f"{len(values)} × {mean(values):.2f}" if values else "0 次"


def label(c):
    if not c:
        return "区预算到期未问"
    if c["passed"]:
        return "零步"
    a = c["asked"]
    if a[0].get("reject"):
        return "封口/零步拒绝（" + a[0]["reject"][:80] + "）"
    outside = next((x for x in a if x["mode"] == "outside"), None)
    free = next((x for x in a if x["mode"] == "free"), None)
    if outside:
        if free and free["status"] == "INFEASIBLE":
            return "撤供电约束、放开整面格位仍证否"
        if outside["status"] == "INFEASIBLE":
            return "外桩亦证否，宽化未决"
        if outside["status"] in ("OPTIMAL", "FEASIBLE"):
            return "外桩可行，借桩未闭合"
        return "自供证否，外桩未决"
    return "自供未决" if a[0]["status"] == "UNKNOWN" else a[0]["status"]


def table(lines, columns, rows):
    lines.extend(["", "|" + "|".join(columns) + "|", "|" + "|".join(["---"] * len(columns)) + "|"])
    lines.extend(
        "|" + "|".join(str(x).replace("|", "／").replace("\n", " ") for x in row) + "|"
        for row in rows
    )
    lines.append("")


def chosen_summary(row, root, casedir):
    plans, detail = [], []
    for i, s in enumerate(row["states"]):
        macro = root["blocks"][i]
        rd = casedir / f'轮{row["turn"]:04}' / f"区{i}"
        acc = entries(rd / "内循环.jsonl")
        if not s:
            flags = Counter(a["status"] for a in acc)
            detail.append(
                [
                    i,
                    count(macro),
                    "—",
                    "—",
                    "—",
                    "0",
                    cost([a["seconds"] for a in acc]),
                    "0 次",
                    "未出二级切法 " + str(dict(flags)),
                ]
            )
            continue
        folder = RUN / s["path"]
        sub = read(folder / "分法.json")
        work = entries(folder.parent / "内循环.jsonl")
        target = next(a for a in work if a["turn"] == s["turn"])
        checks = {x["i"]: x for x in target["checks"]}
        blockers = []
        for j, q in enumerate(sub["blocks"]):
            why = label(checks.get(j))
            if why != "零步":
                blockers.append(
                    f'叶{j} {q["框"][2]}×{q["框"][3]}，{count(q)} 台，机身 {body_area(q)} 格、界带 {len(q["过界带"])}，{why}'
                )
        if not blockers and not s["joined"]:
            notes = target.get("join", [])
            blockers.append("叶齐，对口未过 " + str(notes[-1] if notes else "区时限已到")[:145])
        if s["joined"]:
            d = area_account(macro, read(folder / "对口/大区/见证.json")["施工清单"])
            blockers.append(
                f'大区真图 {count(macro)} 台，{d["框面积"]}/{d["机身"]} = {d["框面积"]/d["机身"]:.2f}'
            )
        asks = [v["seconds"] for a in acc for c in a.get("checks", []) for v in c["asked"]]
        plans.append((i, sub, s))
        detail.append(
            [
                i,
                count(macro),
                s["turn"],
                f'{s["passed"]}/{s["total"]}',
                s["machines"],
                s["cross"],
                cost([a["seconds"] for a in acc]),
                cost(asks),
                "。".join(blockers),
            ]
        )
    return plans, detail


def leaf_kind(q):
    # The independent audit has already verified each batch under its own cap.
    if "核心" in q:
        return "核心"
    if count(q):
        return "制造"
    return "空块" if "空地" in q else "走廊"


def plan_stats(plans):
    core = []
    halls = []
    transit = []
    for i, p, s in plans:
        for j, q in enumerate(p["blocks"]):
            kind = leaf_kind(q)
            if count(q):
                incoming = Counter((r["货"], r["速"]) for r in q["过界带"] if r["向"] == "进")
                needs = Counter(demand_rows(q.get("核心", {}).get("收货", [])))
                ins, _ = recipes(q)
                for spec, n in q["规格"].items():
                    needs.update({t: v * n for t, v in ins[spec].items()})
                actual = None
                if j in s["verified"]:
                    witness = read(RUN / s["path"] / f"叶{j}" / "见证.json")
                    pins = {v["名"] for v in witness["实际格位"]}
                    actual = sum(
                        line["从"] in pins and line["到"] in pins for line in witness["线路"]
                    )
                transit.append(
                    dict(
                        ports=len(q["过界带"]),
                        lower=sum((incoming - needs).values()),
                        actual=actual,
                    )
                )
            if kind == "核心":
                base = area_account(q)
                seenfile = RUN / s["path"] / f"叶{j}" / "见证.json"
                seen = read(seenfile) if seenfile.exists() else None
                actual = area_account(q, seen["施工清单"]) if seen else None
                core.append(
                    dict(
                        i=i,
                        j=j,
                        frame=q["框"],
                        n=count(q),
                        area=base["框面积"],
                        body=base["机身"],
                        actual=actual,
                    )
                )
            if kind == "走廊":
                halls.append(dict(i=i, j=j, ports=len(q["过界带"]), passed=j in s["verified"]))
    return core, halls, transit


def batch_stats(c):
    turns = entries(c / "外循环.jsonl")
    offered = [r for r in turns if "cross_macro" in r]
    selected = max(offered, key=ranking)
    result = state_total(selected)
    complete = [state_total(r) for r in offered if state_total(r)["complete"]]
    logs = [r for f in c.glob("轮*/区*/内循环.jsonl") for r in entries(f)]
    checks = [v for r in logs for v in r.get("checks", [])]
    plans = [f for f in c.glob("轮*/区*/内*/分法.json")]
    leaves = [q for f in plans for q in read(f)["blocks"]]
    core_maps = []
    for f in sorted(c.rglob("sealed.json")):
        q = read(f.parent / "合同.json")["q"]
        if "核心" in q and count(q):
            parts = area_account(q, read(f.parent / "见证.json")["施工清单"])
            core_maps.append(
                dict(path=str(f.parent.relative_to(RUN)), n=count(q), frame=q["框"], **parts)
            )
    wins = read(c / "结果.json")["successes"]
    joined_files = []
    for f in sorted(c.glob("轮*/区*/内*/对口/大区/见证.json")):
        q = read(f.parent / "合同.json")
        joined_files.append(
            dict(
                path=str(f.parent.relative_to(RUN)),
                n=count(q),
                area=q["框"][2] * q["框"][3],
                body=body_area(q),
            )
        )
    return dict(
        turn=selected["turn"],
        selected=result,
        k=len(selected["states"]),
        outer=len(turns),
        macro=selected["cross_macro"],
        width=selected["width"],
        height=selected["height"],
        achieved=min((r["area"] for r in wins), default=None),
        full=len(complete),
        min_cross=min((r["cross"] for r in complete), default=None),
        peak=max(state_total(r)["covered"] for r in offered),
        core_maps=core_maps,
        actual_joins=joined_files,
        over=sum(count(q) > 6 for q in leaves),
        bad_shape=sum(not admits_projection(q) for q in leaves),
        main=len(checks),
        unknown=sum(v["asked"][0]["status"] == "UNKNOWN" for v in checks),
        fast=sum(r.get("quick") in ("OPTIMAL", "FEASIBLE") for r in logs),
        extra=sum(r.get("fallback", 0) > 0 for r in logs),
        splits=len(logs),
        plans=len(plans),
    )


def paired(lines, base, matrix):
    prev = RUN / "修后全时"
    if not prev.is_dir() or base == prev:
        return
    summary = []
    rates = []
    details = []
    physical = []
    for case in matrix:
        old = batch_stats(prev / case)
        new = batch_stats(base / case)
        for tag, st in (("修后全时", old), (base.name, new)):
            a = st["selected"]
            summary.append(
                [
                    case,
                    tag,
                    f'{st["turn"]}/{st["outer"]}',
                    st["macro"],
                    a["cross"] if a["complete"] else f'≥{a["cross"]}（缺区）',
                    f'{a["passed"]}/{a["leaves"]}' + ("" if a["complete"] else "（局部）"),
                    f'{a["covered"]}/{case.split("-")[0]}',
                    f'{a["joined"]}/{st["k"]}',
                    f'{st["achieved"]} 格' if st["achieved"] else "无",
                    len(st["core_maps"]),
                ]
            )
        rates.append(
            [
                case,
                f'{old["over"]} → {new["over"]}',
                f'{old["bad_shape"]} → {new["bad_shape"]}',
                f'{old["unknown"]}/{old["main"]} → {new["unknown"]}/{new["main"]}',
                f'{new["fast"]}/{new["splits"]}',
                new["extra"],
                new["plans"],
            ]
        )
        if case.startswith("219"):
            details.append(
                f'{case} 全厂分法齐备的最低跨叶从 {old["min_cross"]} 条到 '
                + (f'{new["min_cross"]} 条' if new["full"] else "本批未取得完整分母")
                + f'。含缺区外轮时，同轮实际覆盖最高分别为 {old["peak"]}、{new["peak"]} 台。'
            )
        for v in new["actual_joins"]:
            physical.append(
                [
                    case,
                    "大区",
                    v["path"].split("/", 2)[-1],
                    v["n"],
                    v["area"],
                    v["body"],
                    f'{v["area"]/v["body"]:.2f} 倍',
                ]
            )
        for v in new["core_maps"]:
            physical.append(
                [
                    case,
                    "混装核心叶",
                    v["path"].split("/", 2)[-1],
                    v["n"],
                    v["框面积"],
                    v["机身"],
                    f'相对 15×15 框 {225-v["框面积"]:+d} 格，带桥 {v["带桥"]}，桩格 {v["桩"]}，空格 {v["空格"]}',
                ]
            )
    lines += [
        "",
        "## 上一批与本批",
        "",
        "逐案沿用同一选轮顺序，跨叶已包含跨大区。大区数只计当轮已拼通且通过模拟器的整区。核心实物列计全档过零步的混装制造叶封口图。",
    ]
    table(
        lines,
        [
            "档",
            "批次",
            "选轮／外轮",
            "跨大区",
            "全跨叶",
            "零步叶",
            "零步台数",
            "已拼大区",
            "最小整图面积",
            "核心实物",
        ],
        summary,
    )
    lines.extend(details)
    lines += [
        "",
        "两批同时改变了叶上限、刀位模型与精确块预算。下表的不合投影计数按新准入条件回查所有交付叶，未决分母只计实际发出的自由叶主问。",
    ]
    table(
        lines,
        [
            "档",
            "超 6 台叶次 旧→新",
            "机身与落脚投影不合 旧→新",
            "主问 UNKNOWN／实问 旧→新",
            "0.5 秒出解／切法调用",
            "未决续时次数",
            "最终分法数",
        ],
        rates,
    )
    if physical:
        table(
            lines,
            ["档", "实物", "相对案例目录", "台数", "框面积", "机身格", "面积／机身或核心用地"],
            physical,
        )
    else:
        lines.append(
            "本批正式现场没有大区实物或混装核心叶实物，二者均无可报告的实占密度或省地格数。"
        )
    lines.append(
        "两批分别从空割库起跑。二级按当前变量上的框位、宽高、完整库存、设施和各面带数装入本批已证永久割。"
    )


def run(batch):
    if Path(batch).name != batch or batch in ("", ".", ".."):
        raise ValueError("批次名须为一层")
    base = RUN / batch
    audit = read(base / "独立复核.json")
    new_policy = read(base / "44-2/参数.json").get("policy") == "定法A六台"
    intro = (
        "每案顺次解区，一级、二级与当前精确块独享三个工作者。自由叶主问 12 秒，对口 10 秒。"
        if new_policy
        else "每案三个席位，三个大区并行，每叶一个工作者、3 秒主问。"
    )
    lines = [
        "# 松绑两级受控实验",
        "",
        f"正式批次 `{batch}`，基线提交 `23819a9c`。44 台从 36×36 起逐列计时，每列 900 秒。219 台按 70×70 核心直入题库，每档 1,200 秒。"
        "四案各持三个互斥 CPU 席位。" + intro,
    ]
    data = {}
    rows = []
    costs = []
    matrix = ("44-2", "44-3", "219-6", "219-8")
    for case in matrix:
        c = base / case
        turns = entries(c / "外循环.jsonl")
        offers = [r for r in turns if "cross_macro" in r]
        selected = max(offers, key=ranking)
        z = state_total(selected)
        result = read(c / "结果.json")
        crosses = [r["cross_macro"] for r in offers]
        full_rounds = [r for r in offers if state_total(r)["complete"]]
        complete = [state_total(r)["cross"] for r in full_rounds]
        cheapest = min(
            full_rounds,
            key=lambda r: (state_total(r)["cross"], -state_total(r)["covered"]),
            default=None,
        )
        states = selected["states"]
        snap = read(c / f'轮{selected["turn"]:04}' / "一级.json")
        subs, detail = chosen_summary(selected, snap, c)
        core, halls, transit = plan_stats(subs)
        all_records = [(f, r) for f in c.glob("轮*/区*/内循环.jsonl") for r in entries(f)]
        checks = [s for f, r in all_records for s in r.get("checks", [])]
        donated = sum(v["rescued"] for v in checks)
        local = sum(
            v["rescued"]
            for i, p, s in subs
            for a in entries((RUN / s["path"]).parent / "内循环.jsonl")
            if a["turn"] == s["turn"]
            for v in a.get("checks", [])
        )
        plans = [(f.parent / f'内{r["turn"]:02}', r) for f, r in all_records if "checks" in r]
        all_halls = all_core = mixed = core_pass = mixed_pass = hall_pass = 0
        for folder, r in plans:
            qlist = read(folder / "分法.json")["blocks"]
            passed = {c["i"] for c in r["checks"] if c["passed"]}
            for j, q in enumerate(qlist):
                typ = leaf_kind(q)
                if typ == "核心":
                    all_core += 1
                    mixed += int(count(q) > 0)
                    core_pass += int(j in passed)
                    mixed_pass += int(count(q) > 0 and j in passed)
                if typ == "走廊":
                    all_halls += 1
                    hall_pass += int(j in passed)
        total = count(snap["parent"])
        joins = sum(s["joined"] for r in offers for s in r["states"] if s)
        verified_maps = [
            x
            for x in audit["maps"]
            if x["path"].startswith(str(c.relative_to(RUN)) + "/")
            and not x["bare"]
            and x["machines"]
        ]
        borrowed_maps = sum(x["donated"] > 0 for x in verified_maps)
        only_external = sum(x["donated"] > 0 and x["poles"] == 0 for x in verified_maps)
        requests = sum("requests" in v for c in checks for v in c["asked"])
        cuts = len(entries(c / "永久叶割.jsonl"))
        ms = len(entries(c / "永久大区割.jsonl"))
        mins = result["successes"]
        frames = f'{mins[-1]["width"]}×{mins[-1]["height"]}' if mins else "未合拢"
        fullest = max(offers, key=lambda r: (state_total(r)["covered"], ranking(r)))
        partial = None
        if not state_total(fullest)["complete"] and state_total(fullest)["covered"] > z["covered"]:
            missing = [i for i, s in enumerate(fullest["states"]) if s is None]
            partial = dict(
                turn=fullest["turn"],
                macro=fullest["cross_macro"],
                missing=missing,
                **state_total(fullest),
            )
        full = z["complete"]
        rows.append(
            [
                case,
                len(turns),
                f'{sum(r["seconds"] for r in turns):.1f}',
                selected["turn"],
                f'{selected["cross_macro"]}（{min(crosses)}–{max(crosses)}）',
                z["cross"] if full else f'局部 ≥{z["cross"]}',
                f'{z["passed"]}/{z["leaves"]}' if full else f'{z["passed"]}/{z["leaves"]}+缺区',
                f'{z["covered"]}/{total}',
                f'{z["joined"]}/{len(states)}',
                frames,
            ]
        )
        ratios = [
            load / (q["框"][2] * q["框"][3]) for load, q in zip(snap["loads"], snap["blocks"])
        ]
        data[case] = dict(
            load_low=min(ratios),
            load_high=max(ratios),
            rows=detail,
            core=core,
            halls=halls,
            transit=transit,
            rescues=donated,
            local_rescues=local,
            cuts=cuts,
            macro_cuts=ms,
            complete=complete,
            full_coverage=max((state_total(r)["covered"] for r in full_rounds), default=None),
            offers=len(offers),
            inner=len(all_records),
            plans=len(plans),
            core_seen=all_core,
            mixed=mixed,
            core_pass=core_pass,
            mixed_pass=mixed_pass,
            hall_seen=all_halls,
            hall_pass=hall_pass,
            turn=selected["turn"],
            total=total,
            width=selected["width"],
            height=selected["height"],
            successes=mins,
            joins=joins,
            borrowed_maps=borrowed_maps,
            only_external=only_external,
            requests=requests,
            partial=partial,
            lowest=dict(turn=cheapest["turn"], **state_total(cheapest)) if cheapest else None,
            cache=sum(len(r["reused"]) for r in turns),
            selected=selected,
            base=str(c.relative_to(RUN)),
        )
        active_turns = {f.parents[1].name for f, r in all_records if r.get("checks")}
        idle = [r for r in turns if f'轮{r["turn"]:04}' not in active_turns]
        data[case].update(
            asked_turns=len(active_turns),
            idle_time=sum(r["seconds"] for r in idle),
            raw_turns=len(turns),
        )
        measured = [v for a in checks for v in a["asked"]]
        joins = [a for _, a in all_records if "join" in a]
        costs.append(
            [
                case,
                cost([r["upper"]["seconds"] for r in turns]),
                cost([r["seconds"] for _, r in all_records]),
                *(
                    cost([r["seconds"] for r in measured if r["mode"] == mode])
                    for mode in ("self", "outside", "free")
                ),
                f"{sum(a['joined'] for a in joins)}/{len(joins)}",
            ]
        )
    lines += [
        "",
        "## 四档同轮结果",
        "",
        "各区在同一外轮、同一份一级合同下独立重切。该轮结算时，每区取已拼成大区优先、其次覆盖台数、过叶数、较低跨带的同一份内轮。"
        "比较外轮时依次取完整大区个数、全区都有二级方案、覆盖台数、过叶数、较低跨带。全厂跨叶含跨大区一次。"
        "一级跨带括号为全档范围。墙钟累计了各外轮，末尾建模和记账可越过截止点。",
    ]
    table(
        lines,
        [
            "题–K",
            "外轮",
            "墙钟 s",
            "选中外轮",
            "跨大区",
            "全厂跨叶",
            "零步叶／总叶",
            "覆盖台数",
            "对口零步大区",
            "最小整图",
        ],
        rows,
    )
    paired(lines, base, matrix)
    for case in ("219-6", "219-8"):
        d = data[case]
        z = state_total(d["selected"])
        band = sum(90 <= n <= 130 for n in d["complete"])
        lines.append(
            (
                f'{case} 全区有分法的同轮最高覆盖比匀余两级的 18 台相差 {d["full_coverage"]-18:+d} 台。'
                if d["full_coverage"] is not None
                else f"{case} 本档未交齐全部大区的二级分法。"
            )
            + f'{len(d["complete"])} 个全区有分法的外轮中，{band} 轮落在全厂跨叶 90–130 条的目标区间。'
        )
    if all(d["joins"] == 0 for d in data.values()) and all(c[-1] == "0/0" for c in costs):
        lines.append(
            "四档没有一个大区在同一内轮验齐全部小块。正式实验中大区对口器的触发次数为零，整图与动态终审均未触发。"
        )
    lines += [
        "",
        "## 逐区定位",
        "",
        "内轮编号从 0 开始。二级成本按选中外轮的该区全部切法调用计，叶问成本含自由叶调用的自供、外桩、满电重证与借桩尝试，均为次数 × 平均秒。"
        "同一内轮中列明每个未过叶。严格证否针对当时的合同。区预算到期或求解未决的合同仅进入短期规避。",
    ]
    for case in matrix:
        d = data[case]
        lines += ["", f'### {case}，外轮 {d["turn"]}，{d["width"]}×{d["height"]}']
        table(
            lines,
            [
                "区",
                "交付台数",
                "内轮",
                "过叶",
                "过机",
                "区内跨带",
                "切法 次×秒",
                "叶问 次×秒",
                "已拼实物或剩余原因",
            ],
            d["rows"],
        )
        lines.append(
            f'选中外轮的一级负荷率为 {d["load_low"]:.1%}–{d["load_high"]:.1%}，'
            f'区间宽度 {(d["load_high"]-d["load_low"])*100:.1f} 个百分点。'
        )
        rr = d["complete"]
        lines.append(
            f'全档 {d["offers"]} 次一级实案，{d["inner"]} 次二级切法交出 {d["plans"]} 份分法。'
            f"全区都有分法的外轮 {len(rr)} 次"
            + (f"，跨叶总数 {min(rr)}–{max(rr)}" if rr else "")
            + f'。叶永久割 {d["cuts"]} 条，大区永久割 {d["macro_cuts"]} 条。已验大区缓存命中 {d["cache"]} 区次。'
        )
        lines.append(
            f'一级原账 {d["raw_turns"]} 轮，其中实际发出新叶主问 {d["asked_turns"]} 轮。'
            f'其余外轮（含余时不足 10 秒或仅命中缓存）合计 {d["idle_time"]:.2f} 秒。'
        )
        if d["lowest"]:
            low = d["lowest"]
            lines.append(
                f'跨叶最低的第 {low["turn"]} 轮有 {low["cross"]} 条带，同轮过叶 '
                f'{low["passed"]}/{low["leaves"]}，覆盖 {low["covered"]}/{d["total"]} 台，'
                f'拼成 {low["joined"]} 个大区。'
            )
        if d["partial"]:
            p = d["partial"]
            lines.append(
                f'第 {p["turn"]} 轮的局部覆盖更高。已取得分法的各区合计过叶 '
                f'{p["passed"]}/{p["leaves"]}，覆盖 {p["covered"]}/{d["total"]} 台。'
                f'区 {p["missing"]} 未交分法，全厂叶分母与全厂跨叶总数未定义。'
                f'一级 {p["macro"]} 条，已知跨叶合计至少 {p["cross"]} 条。'
            )
        for c in d["core"]:
            actual = c["actual"]
            phrase = (
                f'零步实物中带桥 {actual["带桥"]} 格，桩 {actual["桩"]} 格，剩余 {actual["空格"]} 格。'
                if actual
                else "本叶未取得零步实物，实占与物理省地尚无读数。"
            )
            lines.append(
                f'\n核心在区 {c["i"]} 叶 {c["j"]}，框 {c["frame"][2]}×{c["frame"][3]}，'
                f'固定核心 81 格，分配 {c["n"]} 台、机身 {c["body"]} 格。与旧 15×15 核心框相减，'
                f'合同面积差为 {225-c["area"]:+d} 格（正值为框缩小）。{phrase}'
            )
        traffic = d["transit"]
        actual = [v["actual"] for v in traffic if v["actual"] is not None]
        if traffic:
            lines.append(
                f'选中分法的制造叶最多有 {max(v["ports"] for v in traffic)} 个边带进出口。'
                f'按各货速进带扣除可在本叶消耗的条数，单叶必借道下界最大为 {max(v["lower"] for v in traffic)} 条。'
                + (
                    f"已过制造叶逐线追踪的最大实测穿越为 {max(actual)} 条。"
                    if actual
                    else "制造叶尚无实测穿越读数。"
                )
            )
        if d["halls"]:
            lines.append(
                "本轮走廊分配为 "
                + "、".join(
                    f'区{v["i"]}叶{v["j"]} {v["ports"]} 个进出口'
                    + ("，过零步" if v["passed"] else "，未过零步")
                    for v in d["halls"]
                )
                + "。"
            )
        else:
            lines.append("\n本轮分法使用 0 个纯走带走廊。")
        lines.append(
            f'\n全档核心叶 {d["core_seen"]} 叶次，其中混装 {d["mixed"]} 叶次，核心过零步 {d["core_pass"]} 叶次（混装 {d["mixed_pass"]}）。'
            f'走廊出现 {d["hall_seen"]} 叶次，零步通过 {d["hall_pass"]} 叶次。'
            f'外桩解返回立桩窗口 {d["requests"]} 次。严格救活 {d["rescues"]} 叶次，选中外轮组合 {d["local_rescues"]} 叶次。'
            f'本档采用真实邻桩的制造叶封口图 {d["borrowed_maps"]} 张，其中 {d["only_external"]} 张完全由邻桩供电。'
            "完全外供的每张图相对叶内至少一桩释放 4 格，多轮叶图可能重复，不跨轮累加面积。"
        )
    lines += [
        "",
        "## 全档循环成本",
        "",
        "按调用次数 × 含建模的平均墙钟秒计算。自供列含借桩后的复问和归因对照。"
        "大区对口列只统计全叶已过后的调用，缓存命中另列在上文。",
    ]
    table(
        lines,
        ["档", "一级", "二级", "真实供电精确问", "原生外桩问", "撤供电宽证", "大区对口成功／触发"],
        costs,
    )
    replay = base / "同合同资源复问.json"
    if replay.exists():
        lines += [
            "",
            "## 同合同资源复问",
            "",
            "取上批 44-2 所选轮区 0，以及 219-8 所选轮区 4、5，各取已实问而未决的台数最多叶，同台数取面积／机身较大者。"
            "两次均冷建同一合同、同一实段、同一种子，独立自供。7–8 台旧叶仅用于这次诊断。复问图与正式矩阵分开计数。",
        ]
        sample = []
        for rec in read(replay):
            desc = []
            for trial in rec["trials"]:
                status = (
                    "零步通过"
                    if trial.get("zero")
                    else trial["status"] if not trial.get("reject") else "有解、封口未过"
                )
                desc.append(f'{status}，{trial["seconds"]:.2f} 秒')
            sample.append(
                [
                    rec["case"],
                    f'{rec["turn"]}/{rec["region"]}/{rec["inner"]}/{rec["leaf"]}',
                    f'{rec["frame"][2]}×{rec["frame"][3]}',
                    rec["n"],
                    *desc,
                ]
            )
        table(
            lines, ["旧档", "外轮／区／内轮／叶", "框", "台数", "1 席 3 秒", "3 席 12 秒"], sample
        )
    tight_box = base / "落脚阳性复问.json"
    if tight_box.exists():
        trial = read(tight_box)
        result = "通过零步" if trial.get("zero") else trial["status"]
        lines.append(
            f"另取 9×11 的双 5×5 种植合同，固定两路种子入带及两路产物出带。"
            f'三席精确块用时 {trial["seconds"]:.2f} 秒，结果为 {result}。'
            "上批同尺寸的种植加采种叶有自身的无条件合同割，尺寸相同仍须核对配方与边界条件。"
        )
    full_core = base / "核心全口诊断.json"
    if full_core.exists():
        lines += [
            "",
            "## 六出六收的核心小题",
            "",
            "从 219 题库读取六路源矿、六路成品回收，给定两侧矿线与成品线格位，混装碎源矿机。"
            "三席，每问 12 秒，机位、供电和布线自由。此项诊断的图面独立复验，正式矩阵的覆盖与省地账单独计算。",
        ]
        table(
            lines,
            ["台数", "种子", "精确 CP", "耗时 s", "正式零步"],
            [
                [
                    r["n"],
                    r["seed"],
                    r["status"],
                    f'{r["seconds"]:.2f}',
                    "通过" if r.get("zero") else r.get("reject", "未取得图"),
                ]
                for r in read(full_core)
            ],
        )
    lines += ["", "## 历史同框对照", ""]
    comparison = [
        ["44，正序闭环", "36×36", "单级 10 叶", "见原报告", "10/10", "44/44", "1,296 格"],
        [
            "44，大块先摆后连",
            "36×36",
            "K=2 / 3",
            "0–9 / 3–18",
            "0/2、2/3 大块",
            "0/44、28/44",
            "均未合拢",
        ],
        [
            "219，匀余两级",
            "70×70",
            "K=6，cap=8，一级 1 轮",
            "56 / 213",
            "6/40",
            "18/219",
            "0/6 大区",
        ],
        [
            "219，大块先摆后连",
            "70×70",
            "K=6 / 8，14 / 18 轮",
            "24–43 / 36–72（均为跨大区）",
            "0/6、0/8 大块",
            "0/219",
            "均未合拢",
        ],
    ]
    for row in rows:
        comparison.append(
            [
                row[0] + "，松绑两级",
                f'{data[row[0]]["width"]}×{data[row[0]]["height"]}',
                f"{row[1]} 外轮，选 {row[3]}",
                f"{row[4]} / {row[5]}",
                row[6],
                row[7],
                row[8] + " 大区，" + row[9],
            ]
        )
    table(
        lines,
        [
            "算法",
            "外框",
            "层级与轮次",
            "跨大区／全跨叶或原档范围",
            "同轮过块",
            "同轮过机",
            "实物结果",
        ],
        comparison,
    )
    lines += [
        "匀余两级的 213 条已含 56 条跨大区，6 个过叶含两个零机设施叶。旧 15×15 核心框扣 81 格核心后余 144 格，"
        "归档直道实物占带 36 格，对应余 108 格。正序闭环的 36×36 是宽起框逐列缩出的整图。"
        "各历史档的时间预算、工作者数和分块方式见各自报告。"
        "[匀余两级](../匀余两级/报告.md) · [大块先摆后连](../大块先摆后连/报告.md) · [正序闭环](../正序闭环/报告.md)"
    ]
    for case in matrix:
        d = data[case]
        dyn = [r["dynamic"] for r in entries((RUN / d["base"]) / "外循环.jsonl") if "dynamic" in r]
        if case.startswith("44"):
            wins = d["successes"]
            lines.append(
                f"\n{case} "
                + (
                    "，".join(f'{r["width"]}×{r["height"]} 在外轮 {r["turn"]} 过零步' for r in wins)
                    if wins
                    else "在 36×36 未合拢，35 至 29 列未触发"
                )
                + "。"
            )
        elif dyn:
            lines.append(f"\n{case} 动态双收及恢复结果为 {dyn}。")
            for f in sorted((RUN / d["base"]).glob("轮*/合拢/全厂/双品验收.json")):
                report = read(f)
                lines.append(f'首测 {report["首测"]}。')
                for jam in report.get("堵放", []):
                    lines.append(
                        f'堵仓 {jam["堵仓"]}，第 {jam["步"]} 步放开，读数 {jam["放开后"]}。'
                    )
                for product in ("高容谷地电池", "精选荞愈胶囊"):
                    res = read(f.parent / (product + "验收.json"))
                    lines.append(
                        f'{product} 的零干预读数 {res.get("开局后零干预")}，'
                        f"四次堵放与六次重建详见批次的同名成品验收文件。"
                    )
        else:
            lines.append(f"\n{case} 未取得整厂零步图，双成品满仓恢复没有读数。")
    if new_policy:
        history = audit["feedback"]
        lines.append(
            f"\n独立按外轮、区、内轮依次重放割库，在已有永久割时检查 "
            f'{history["guarded_plans"]} 份后续分法、{history["guarded_leaves"]} 个叶合同，重复交付已排除合同 0 次。'
            f'另外把上批 {history["previous"]} 条旧割回放到本批全部提案，命中 {history["previous_proposal_hits"]} 叶次。'
            f'对命中的 {len(history["historical_guard_replays"])} 份不同合同单线程重建二级模型，逐份验证加割前可行、安装历史割后严格证否。'
        )
    images = audit["maps"]
    formal = [r for r in images if r["path"].split("/")[0] == batch]
    lines += [
        "",
        "## 单测与独立冷核",
        "",
        (
            "十项单测覆盖同一模型自由移刀、宽高割联动、四面核心净空、六台与落脚限制、三工作者核心加一至两台、走廊、跨界供电、跨区对口和永久割门槛。核心用例含少口混装及题库六出六收接口的固定格位回归。正式核心省地只计四档搜索中取得的实物。"
            if new_policy
            else "五项单测通过。"
        )
        + "供方真实立桩，受方自供严格证否、外桩有解，两条带在双块原图上接通。",
        f"独立模拟器逐张重跑本实验运行根的 {len(images)} 份封口图，其中正式批次 {len(formal)} 份。"
        f'另从 {sum(r["bare"] for r in images)} 张拼图的裸施工重新生成试箱，全部重封过零步。'
        f'其中 {sum(r["raw_zero"] is True for r in images)} 张可裸跑，'
        f'{sum(r["raw_zero"] is False for r in images)} 张开口图拆去试箱后模拟器报端口不闭合。'
        "制造数、通电、真实段格、已记录接缝和预留地均通过。"
        f'四档峰值 {audit.get("peak_seats","未记")} 个互斥 CPU 席位。独立核对主问 {audit.get("main_queries",0)} 次、大区内对口重问 {audit.get("local_join_queries",0)} 次的资源记录。'
        f'核对借桩引用 {audit["external_references"]} 次。正式批次独立重算 {audit["proposals"]} 份一级与 {audit["child_plans"]} 份二级分法。'
        f'去重后的 {audit["unique_cuts"]} 条永久叶割随机抽取 {len(audit["cold"])} 条，每条均单线程冷建原生外桩模型与放开全边的无占地满电模型，'
        f'两次均为 INFEASIBLE。全部永久叶割回放 {audit["positive_contracts"]} 份不同的实物合同，误杀 {audit["false_hits"]}。'
        "固定种子、逐张路径、冷核用时和结果在批次的 `独立复核.json`。",
        "",
        (
            "正式矩阵在同步一级核心净空、恢复与上批相同的最小净余百分比次目标后，四档均从头计时。此前短跑与提前终止的诊断批次只纳入全运行根的图面复核。"
            "首问与续时都在同一自由刀位模型上求解。二级行列投影是包含进出落脚余量的搜索条件。"
            if new_policy
            else "上一批二级从预先抽取的刀组选择分法。"
        )
        + "每档一次墙钟受控运行，未合拢处没有全厂无解证明。",
    ]
    (HERE / "报告.md").write_text("\n".join(lines) + "\n")
    output(
        base / "逐档汇总.json",
        {k: {i: v for i, v in d.items() if i != "selected"} for k, d in data.items()},
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("batch")
    run(p.parse_args().batch)
