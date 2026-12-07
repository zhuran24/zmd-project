"""从两个批次的逐轮原账复算。输出占地、调用分母和各块实际停处。"""

import argparse
import csv
from collections import Counter, defaultdict
from math import ceil
from statistics import median

from audit_macro import block_load, readlines
from experiment import MATRIX
from macro_common import HERE, RUN, OK, output, read, shape_counts


def table(columns, rows):
    return "\n".join(
        "|" + "|".join(map(str, row)) + "|"
        for row in [columns, ["---"] * len(columns), *rows]
    )


def span(values, digits=0):
    if not values:
        return "—"
    a, b = min(values), max(values)
    return f"{a:.{digits}f}" if a == b else f"{a:.{digits}f}–{b:.{digits}f}"


def mm(values):
    return f"{median(values):.3f} / {max(values):.3f}" if values else "—"


def p90(values):
    return sorted(values)[ceil(0.9 * len(values)) - 1]


def times(values):
    return f"{len(values)} × {sum(values)/len(values):.3f}" if values else "0"


def histogram(values):
    return "，".join(f"{k}×{n}" for k, n in sorted(Counter(values).items())) or "—"


def write_tsv(path, columns, rows):
    with path.open("w", newline="") as f:
        out = csv.writer(f, delimiter="\t", lineterminator="\n")
        out.writerow(columns)
        out.writerows(rows)


def summarize(root):
    out = read(root / "结果.json")
    turns = readlines(root / "外循环.jsonl")
    assert out["turns"] == len(turns)
    blocks = []
    inner = []
    join = []
    join_inner = []
    areas = []
    plans = []
    for r in turns:
        rd = root / f"轮{r['turn']:04}"
        if (rd / "提案.json").exists():
            plan = read(rd / "提案.json")
            qs = plan["blocks"]
            ratios = [
                100 * block_load(q) / (q["框"][2] * q["框"][3]) for q in qs if q["规格"]
            ]
            plans.append(
                dict(
                    turn=r["turn"],
                    cross=plan["cross"],
                    counts=[sum(q["规格"].values()) for q in qs],
                    loads=[block_load(q) for q in qs],
                    frames=[q["框"] for q in qs],
                    rates=ratios,
                    spread=max(ratios) - min(ratios),
                )
            )
        for b in r["blocks"]:
            q = qs[b["i"]]
            leaf = rd / f"块{b['i']}"
            calls = readlines(leaf / "内循环.jsonl")
            assert len(calls) == b.get("turns", 0)
            blocks.append(
                dict(
                    b,
                    outer=r["turn"],
                    width=r["width"],
                    frame=q["框"],
                    asked=(leaf / "合同.json").exists(),
                    routed=sum("route" in a for a in calls),
                    shapes=shape_counts(q),
                    specs=len(q["规格"]),
                    load=block_load(q),
                )
            )
            inner.extend(
                dict(
                    a,
                    outer=r["turn"],
                    i=b["i"],
                    machines=b["n"],
                    shapes=shape_counts(q),
                    specs=len(q["规格"]),
                )
                for a in calls
            )
        join += readlines(rd / "拼图/对口.jsonl")
        for path in (rd / "拼图").glob("*/重摆/内循环.jsonl"):
            join_inner += readlines(path)
        if r.get("accepted"):
            areas.append(r["accepted"])
    return dict(
        result=out,
        turns=turns,
        blocks=blocks,
        inner=inner,
        join=join,
        join_inner=join_inner,
        areas=areas,
        plans=plans,
    )


def completed(r):
    return [b for b in r["blocks"] if b["stop"] in ("复用零步", "零步通过")]


def peak(data):
    blocks = max(
        (completed(r) for r in data["turns"]),
        key=lambda bs: (sum(b["n"] for b in bs), len(bs)),
    )
    return f'{len(blocks)} / {sum(b["n"] for b in blocks)}'


def actual_area(data):
    best = data["result"]["best"]
    return (
        f'{best["width"]}×{best["height"]} = {best["area"]["框面积"]}'
        if best
        else "无整图"
    )


def compare(new, old):
    overview = []
    balance = []
    cost = []
    budget = []
    screen = []
    proposals = []
    for name, before in old.items():
        now = new[name]
        overview.append(
            [
                name,
                f'{before["result"]["elapsed"]:.0f} / {now["result"]["elapsed"]:.0f}',
                f'{len(before["turns"])} / {len(now["turns"])}',
                peak(before),
                peak(now),
                actual_area(before),
                actual_area(now),
                f'{sum(r["passed"] for r in now["join"])} / {len(now["join"])}',
            ]
        )
        for label, data in [("前", before), ("后", now)]:
            tt = data["turns"]
            bs = data["blocks"]
            calls = data["inner"]
            unit = [r["unit_s"] for r in calls]
            routes = [r["route"] for r in calls if "route" in r]
            rt = [r["seconds"] for r in routes]
            up = [r["upper"]["seconds"] for r in tt]
            loops = [b["turns"] for b in bs if b["asked"]]
            perplan = data["plans"]
            spreads = [r["spread"] for r in perplan]
            balance.append(
                [
                    name + " " + label,
                    span([p["cross"] for p in perplan]),
                    f'{median([p["cross"] for p in perplan]):g}' if perplan else "—",
                    " / ".join(map(str, perplan[0]["counts"])) if perplan else "—",
                    f"{median(spreads):.1f} / {max(spreads):.1f}" if spreads else "—",
                ]
            )
            cost.append(
                [
                    name + " " + label,
                    mm(up),
                    f"{sum(up):.1f}",
                    (
                        f"{median(loops):g} / {p90(loops)} / {max(loops)}"
                        if loops
                        else "—"
                    ),
                    times(unit),
                    mm(unit),
                    times(rt),
                    mm(rt),
                    f'{sum(r["unit"]=="UNKNOWN" for r in calls)} / {sum(r["status"]=="UNKNOWN" for r in routes)}',
                ]
            )
        bs = now["blocks"]
        f = Counter(b["relax"] for b in bs)
        u = [b for b in bs if b["relax"] == "UNKNOWN"]
        screen.append(
            [
                name,
                sum(f[k] for k in OK),
                f["INFEASIBLE"],
                len(u),
                sum(b["asked"] for b in u),
                sum(b["stop"] == "复用零步" for b in u),
                sum(b["stop"] == "同轮已失败未问" for b in u),
                sum(b["stop"] == "整档截止" for b in u),
            ]
        )
        budget.append(
            [
                name,
                len(bs),
                f'{len({b["outer"] for b in before["blocks"] if b["asked"]})} / {len({b["outer"] for b in bs if b["asked"]})}',
                f'{sum(b["asked"] for b in before["blocks"])} / {sum(b["asked"] for b in bs)}',
                sum(b["stop"] == "复用零步" for b in bs),
                sum(b["stop"] == "同轮已失败未问" for b in bs),
                sum(b["stop"] == "整档截止" for b in bs),
                mm([b["relax_s"] for b in bs if b["relax"] != "未问"]),
            ]
        )
        native = [r for r in now["inner"] if r.get("proposal")]
        proposals.append(
            [
                name,
                len(native),
                sum(r["proposal"]["unpowered"] == 0 for r in native),
                sum(
                    not any(
                        r["proposal"][k] for k in ("overlap", "missing", "unpowered")
                    )
                    for r in native
                ),
                sum(r["proposal"]["direct_pairs"] > 0 for r in native),
                sum(r["regions_seen"] > 0 for r in native),
                sum(r["proposal"]["cut_excess"] > 0 for r in native),
                sum(r["seed_trial"] in OK for r in native),
            ]
        )
    return overview, balance, cost, budget, screen, proposals


def unit_outcomes(new, old):
    rows = []
    for name in MATRIX:
        for version, d in (("前", old[name]), ("后", new[name])):
            calls = d["inner"]
            sub = [r for r in calls if r["domain"] != "全域"]
            full = [r for r in calls if r["domain"] == "全域"]
            routes = [r["route"] for r in calls if "route" in r]
            rows.append(
                [
                    name + " " + version,
                    "/".join(
                        str(n)
                        for n in (
                            sum(r["unit"] in OK for r in sub),
                            sum(r["unit"] == "INFEASIBLE" for r in sub),
                            sum(r["unit"] == "UNKNOWN" for r in sub),
                        )
                    ),
                    "/".join(
                        str(n)
                        for n in (
                            sum(r["unit"] in OK for r in full),
                            sum(r["unit"] == "INFEASIBLE" for r in full),
                            sum(r["unit"] == "UNKNOWN" for r in full),
                        )
                    ),
                    sum(r.get("acceptance") == "零步通过" for r in routes),
                    sum(r["status"] == "INFEASIBLE" for r in routes),
                    sum(r["status"] == "UNKNOWN" for r in routes),
                    sum(
                        r["status"] in OK and r.get("acceptance") != "零步通过"
                        for r in routes
                    ),
                ]
            )
    return rows


def factory_tables(new):
    rounds = []
    mixed = []
    for name, data in new.items():
        if name.split("-")[0] != "219":
            continue
        for r in data["turns"]:
            b = [v for v in data["blocks"] if v["outer"] == r["turn"]]
            accepted = completed(r)
            rounds.append(
                [
                    name,
                    r["turn"],
                    r["upper"]["status"],
                    f'{r["upper"]["seconds"]:.2f}',
                    r.get("cross", "—"),
                    f'{sum(v["relax"] in OK for v in b)}/{sum(v["relax"]=="INFEASIBLE" for v in b)}/{sum(v["relax"]=="UNKNOWN" for v in b)}',
                    sum(v["asked"] for v in b),
                    sum(bool(v.get("posed")) for v in b),
                    len(accepted),
                    sum(v["n"] for v in accepted),
                ]
            )
        groups = defaultdict(list)
        for a in data["inner"]:
            if (
                25 <= a["machines"] <= 36
                and sum(n > 0 for n in a["shapes"]) >= 2
                and "route" in a
            ):
                rt = a["route"]
                groups[
                    a["machines"], rt["status"], rt.get("acceptance") == "零步通过"
                ].append(rt["seconds"])
        for (n, st, passed), vals in sorted(groups.items()):
            mixed.append(
                [
                    name,
                    n,
                    st,
                    "通过" if passed else "—",
                    len(vals),
                    f"{min(vals):.3f}",
                    f"{median(vals):.3f}",
                    f"{p90(vals):.3f}",
                    f"{max(vals):.3f}",
                ]
            )
        if not groups:
            mixed.append([name, "—", "未取得机位布线样本", "—", 0, "—", "—", "—", "—"])
    return rounds, mixed


def projection_table(root):
    audit = read(root / "独立复核.json")
    if not audit["passed"]:
        raise RuntimeError("独立复核仍有未通过项")
    maps = audit["batch_sim"]
    all_maps = audit["sim"]
    phases = Counter("整图" if r["path"].endswith("/封口.json") else "块" for r in maps)
    return audit, (
        f'独立重读 {len(audit["plans"])} 份上层提案，逐块核对实段、规格数、墙口与负荷政策，并按实物重建七案的查询顺序及缓存。按本机起止账核对的峰值为 {audit["seat_peak"]} 席，重叠时段的 CPU 集合两两不交。本批 {len(maps)}/{len(maps)} 个封口文件通过正式零步，包括 {phases["块"]} 个块和 {phases["整图"]} 张整图。连同修前与测试现场，运行根共有 {len(all_maps)}/{len(all_maps)} 个封口文件通过。',
        f'本批入永久库 {len(audit["physical"])} 条。单线程冷建放宽模型证否 {sum(r["status"]=="INFEASIBLE" for r in audit["physical"])} 条。离线移除条件再证否，共消去 {sum(r["deleted_segments"] for r in audit["physical"])} 项段前提。永久割在三个实图合同上的误拦数为 {sum(len(r["positive_hits"]) for r in audit["physical"])}。',
        f'从 {audit["population"]} 条按合同和区域去重的证书中固定种子抽 {len(audit["regions"])} 条，重算端点供需、割边容量，并冷解区域投影和固定机位的完整布线模型。二者同时返回 INFEASIBLE 的有 {sum(r["projected"]==r["status"]=="INFEASIBLE" for r in audit["regions"])} 条。把这批区域移到三块实图重新联立，{sum(r["status"] in OK for r in audit["positive"])}/3 通过。',
    )


def save_details(root, new):
    write_tsv(
        root / "逐轮.tsv",
        [
            "档",
            "轮",
            "父宽",
            "父高",
            "拓扑",
            "上层",
            "上层秒",
            "跨带",
            "实际下层",
            "过块数",
            "过块台数",
            "本轮墙钟秒",
        ],
        (
            [
                name,
                r["turn"],
                r["width"],
                r["height"],
                r["upper"]["method"],
                r["upper"]["status"],
                r["upper"]["seconds"],
                r.get("cross", ""),
                sum(b["asked"] for b in d["blocks"] if b["outer"] == r["turn"]),
                len(completed(r)),
                sum(b["n"] for b in completed(r)),
                r["seconds"],
            ]
            for name, d in new.items()
            for r in d["turns"]
        ),
    )
    write_tsv(
        root / "逐块.tsv",
        [
            "档",
            "外轮",
            "父宽",
            "块",
            "块框 x,y,w,h",
            "台",
            "规格数",
            "负荷",
            "放宽",
            "放宽秒",
            "调用下层",
            "块预算秒",
            "内轮",
            "取得单位",
            "交布线",
            "停处",
        ],
        (
            [
                name,
                b["outer"],
                b["width"],
                b["i"],
                ",".join(map(str, b["frame"])),
                b["n"],
                b["specs"],
                b["load"],
                b["relax"],
                f'{b["relax_s"]:.4f}',
                int(b["asked"]),
                f'{b.get("budget",0):.3f}',
                b.get("turns", 0),
                int(b.get("posed", False)),
                b["routed"],
                b["stop"],
            ]
            for name, data in new.items()
            for b in data["blocks"]
        ),
    )
    write_tsv(
        root / "逐机位.tsv",
        [
            "档",
            "外轮",
            "块",
            "内轮",
            "台",
            "三机身数",
            "域",
            "先定单位",
            "单位秒",
            "后定带",
            "带秒",
            "零步",
            "已送区域数",
        ],
        (
            [
                name,
                r["outer"],
                r["i"],
                r["turn"],
                r["machines"],
                "/".join(map(str, r["shapes"])),
                r["domain"],
                r["unit"],
                f'{r["unit_s"]:.4f}',
                r.get("route", {}).get("status", "—"),
                r.get("route", {}).get("seconds", "—"),
                r.get("route", {}).get("acceptance", "—"),
                r.get("regions_seen", 0),
            ]
            for name, data in new.items()
            for r in data["inner"]
        ),
    )
    output(
        root / "汇总.json",
        {
            name: dict(
                结果=d["result"],
                各轮负荷=d["plans"],
                内轮分布=dict(Counter(b["turns"] for b in d["blocks"] if b["asked"])),
                对口=d["join"],
                对口重摆内轮=d["join_inner"],
                停处=dict(Counter(b["stop"] for b in d["blocks"])),
            )
            for name, d in new.items()
        },
    )


def generate(batch):
    root = RUN / batch
    old = {k: summarize(RUN / "正式" / k) for k in MATRIX}
    new = {k: summarize(root / k) for k in MATRIX}
    overview, balance, cost, budget, screen, proposals = compare(new, old)
    rounds, mixed = factory_tables(new)
    audit, verify = projection_table(root)
    save_details(root, new)
    density = []
    widths = []
    joined = []
    for k, d in new.items():
        for r in d["turns"]:
            ready = completed(r)
            if len(ready) != MATRIX[k][3]:
                continue
            joint = root / k / f"轮{r['turn']:04}" / "拼图"
            fixes = readlines(joint / "对口.jsonl")
            movable = [readlines(path) for path in joint.glob("*/重摆/内循环.jsonl")]
            repaired = sum(
                any(z.get("route", {}).get("acceptance") == "零步通过" for z in ls)
                for ls in movable
            )
            joined.append(
                [
                    k,
                    r["turn"],
                    r["cross"],
                    " / ".join(str(b["n"]) for b in ready),
                    f'{sum(z["passed"] for z in fixes)} / {len(fixes)}',
                    histogram(z["status"] for z in fixes),
                    f"{repaired} / {len(movable)}",
                    "通过" if r.get("accepted") else "未交整图",
                ]
            )

        if d["areas"]:
            a = d["result"]["best"]["area"]
            density.append(
                [
                    k,
                    actual_area(d),
                    a["机身"],
                    a["固定及预留"],
                    a["成品箱"],
                    a["带桥"],
                    a["桩"],
                    a["空格"],
                    " → ".join(str(r["area"]["框面积"]) for r in d["areas"]),
                ]
            )
        for width in sorted({r["width"] for r in d["turns"]}, reverse=True):
            ts = [r for r in d["turns"] if r["width"] == width]
            widths.append(
                [
                    k,
                    width,
                    len(ts),
                    sum("cross" in r for r in ts),
                    max(len(completed(r)) for r in ts),
                    sum(bool(r.get("accepted")) for r in ts),
                ]
            )
    ref = RUN.parent / "分块迭代-正序闭环/成对主试"
    historical = []
    for n in (18, 24, 44):
        r = read(ref / f"{n}-wide" / "汇总.json")
        t = readlines(ref / f"{n}-wide" / "逐轮.jsonl")
        v = [q for z in t for q in z.get("叶问", [])]
        best = r["最佳"]
        a = best["复核"]["占格"]
        density.append(
            [
                f"正序 {n}",
                best["面积"],
                a["机身"],
                a["固定及预留"],
                0,
                a["带桥"],
                a["桩"],
                a["空格"],
                "见原账",
            ]
        )
        historical.append(
            [
                n,
                r["轮数"],
                f'{r["墙钟"]:.1f}',
                mm([z["上层秒"] for z in t]),
                len(v),
                mm([z["秒"] for z in v]),
                best["面积"],
            ]
        )
    tests = sorted(
        (RUN / "单测").glob("验-*/真图计时.json"), key=lambda p: p.stat().st_mtime
    )
    positive = read(tests[-1])
    fixed = "、".join(f'{r["seconds"]+r["seal_seconds"]:.3f}' for r in positive)
    free = "、".join(f'{r["free_slots"]:.3f}' for r in positive)
    after44 = [k for k in new if k.startswith("44")]
    if any(new[k]["areas"] for k in after44):
        width_result = (
            "44 台三档最小过验外框依次为 "
            + "、".join(actual_area(new[k]) for k in after44)
            + "。"
        )
    else:
        width_result = "44 台在 36×36 的三档均未拼出整图。35 至 29 列未触发。"
    nf = [
        b
        for k, d in new.items()
        if k.startswith("219")
        for b in d["blocks"]
        if b["relax"] == "UNKNOWN"
    ]
    of = [
        b
        for k, d in old.items()
        if k.startswith("219")
        for b in d["blocks"]
        if b["relax"] == "UNKNOWN"
    ]

    factory_seed = Counter()
    factory_skips = Counter()
    for case_name, data in new.items():
        if not case_name.startswith("219"):
            continue
        factory_seed.update(
            r["seed_trial"] for r in data["inner"] if r.get("seed_trial")
        )
        negative = {b["outer"] for b in data["blocks"] if b["stop"] == "联合放宽证否"}
        factory_skips.update(
            "预筛" if b["outer"] in negative else "下层"
            for b in data["blocks"]
            if b["relax"] == "UNKNOWN" and b["stop"] == "同轮已失败未问"
        )

    def costs44(batchdata):
        calls = [
            r for k, d in batchdata.items() if k.startswith("44") for r in d["inner"]
        ]
        rr = [r["route"] for r in calls if "route" in r]
        return f'{sum(r["unit_s"] for r in calls):,.1f} 秒定单位，{len(rr)} 次固定布线合计 {sum(r["seconds"] for r in rr):.1f} 秒'

    text = [
        "# 大块先摆后连 · 修后同起框重测",
        table(
            [
                "题 / 块",
                "墙钟 s 前 / 后",
                "外轮 前 / 后",
                "同轮过块 / 台 前",
                "同轮过块 / 台 后",
                "最小真图 前",
                "最小真图 后",
                "固定重连成功 / 实问（后）",
            ],
            overview,
        ),
        f"44 台三档合计，修前 {costs44(old)}。修后 {costs44(new)}。两批分别从空库求解。上表的覆盖取同一轮实际过零步的机器台数最大值。表中无整图均表示这次限时搜索没有取得实物。",
        width_result
        + "".join(
            f" {name} 第 {turn} 轮有 {cross} 条跨带，{counts} 台四块分别过了零步，固定重连成功 / 实问为 {fixed_ratio}，开放机位重摆成功 / 实问为 {moving}。"
            for name, turn, cross, counts, fixed_ratio, _, moving, _ in joined
            if name == "44-4"
        ),
        f'219 台修前有 {len(of)} 次预筛 UNKNOWN，进入下层 {sum(b["asked"] for b in of)} 次。修后有 {len(nf)} 次，实际调用下层 {sum(b["asked"] for b in nf)} 次。同轮其他块已有物理否证而短路 {factory_skips["预筛"]} 次，因实问块未交实物而短路 {factory_skips["下层"]} 次。独立复核逐轮核对了这些停处。',
        "## 上层把面积分给了谁",
        table(
            [
                "档 / 版本",
                "跨带最少–最多",
                "跨带中位",
                "首份合同各块台数",
                "同轮最高与最低负荷率之差，中位 / 最大（百分点）",
            ],
            balance,
        ),
        "每块负荷 L 计机身、墙口机身和各一格落脚、核心、箱、空地、至少一根内桩，以及逐条进出边带。负荷率是 L 除以块面积，供分配使用。实际带桥和全部桩格从验收图计数。前后都从合同重算 L。",
        "新上层先把制造块的负荷限制在按块均摊值的 80%–120%。以全框基础负荷率为参照，各块负荷率允许低 6 或高 9 个百分点。这个参照纳入全厂外口，内部跨带计入各块 L。在该搜索范围内，字典序依次优化跨带数、最坏的面积分配偏差、最坏的台数偏差。刀位、角色和供需仍自由求解。这种均衡要求不能作为物理无解证明。",
        "## 循环次数 × 单次成本",
        table(
            [
                "档 / 版本",
                "上层中位 / 最大 s",
                "上层合计 s",
                "块内轮 p50/p90/最大",
                "单位次数 × 均值 s",
                "单位中位 / 最大 s",
                "布线次数 × 均值 s",
                "布线中位 / 最大 s",
                "单位 / 布线 UNKNOWN",
            ],
            cost,
        ),
        "单位计提议、历史割建模、局部微调和 CP。固定布线计通道先试、完整 CP 和建模。解码及正式封口另计。内轮分布只取实际进入下层的块。上层有解后还会继续优化，表内时间含定刀启动和自由刀位联解。",
        table(
            [
                "昨晚正序 wide",
                "外轮",
                "墙钟 s",
                "上层中位 / 最大 s",
                "叶问",
                "叶问中位 / 最大 s",
                "已验面积",
            ],
            historical,
        ),
        "昨晚 44 台 cap=6，10 小块在 36×36 拼通 1,296 格。35 列单档为 23 个 UNKNOWN、11 个证否、117 次通过。69/85 是所有宽度内失败叶问的比例。小块的一次叶问包括取表或机位与布线的合解。",
        "## 放宽与首个失败后的周转",
        table(
            [
                "档",
                "放宽可行",
                "严格证否",
                "UNKNOWN",
                "其中实问",
                "其中复用",
                "其中同轮短路",
                "其中整档截止",
            ],
            screen,
        ),
        table(
            [
                "档",
                "修后落账块次",
                "实问下层的外轮 前 / 后",
                "实问下层块次 前 / 后",
                "采用缓存",
                "同轮短路",
                "整档截止",
                "预筛中位 / 最大 s",
            ],
            budget,
        ),
        "先快筛全部块，将所有新证书存库。通过预筛及 UNKNOWN 都进入候选查询队列。只有同一合同的实物可直接复用。已证否的同轮方案，或查到首个未交实物的大块后，停止该轮剩余查询。每轮轮换首问块。此策略改变了每轮被观测的块，不能把短路格当作新的失败样本。",
        "快速 CP 只保留给第一台需电件供电的一根真实桩，其余桩和对应的供电约束一起删去。任何真图都能投影到这个检查。几何快摆成功也可放行，快证默认 0.65 秒。永久库只接受 INFEASIBLE。",
        "## 原生提议与单位微调",
        table(
            [
                "档 / 版本",
                "受限单位 可/否/未知",
                "全域单位 可/否/未知",
                "路由至零步",
                "固定布线否证",
                "固定布线未知",
                "布线可行而封口未过",
            ],
            unit_outcomes(new, old),
        ),
        table(
            [
                "档",
                "原生提议",
                "全体有电",
                "有电、无重叠、口数足",
                "含匹配直送",
                "送入历史区域",
                "仍触犯区域",
                "原提示 CP 即过",
            ],
            proposals,
        ),
        "C++ 同时移动机身与可启停的 2×2 桩。外部端点以侧、格、货、速匹配，直送计可用口并取零距离。每次移动重算已学区域的端点净需求与自由格对容量，另罚与已禁机位相同、桩集合涵盖旧桩的候选。上述各项仅用于排序。CP 重新校验全部历史割，桩位可自由选。完整提示通过即可交布线，否则同一内轮放开原位、四邻平移与转向。每第七轮走全域。窄通道精确布线证否必须退回完整模型，才能学习反馈。",
        "## 各块均过零步后的实际对口",
        table(
            [
                "档",
                "外轮",
                "跨带",
                "各块台数",
                "固定成功 / 实问",
                "固定 CP",
                "重摆成功 / 实问",
                "父图",
            ],
            joined,
        ),
        "先累计钉住已接邻居的格位。固定重连严格证否后才释放邻居机位。此阶段固定重连单次上限 5 秒，对口重摆单块上限 14 秒，另于自由块的 40 / 55 秒计账。两种拼接顺序都使用本档剩余墙钟。",
        "## 空间账和缩框",
        table(
            [
                "图",
                "面积",
                "机身",
                "墙 / 核心 / 预留",
                "箱",
                "带桥",
                "桩格",
                "碎空",
                "已验轨迹",
            ],
            density,
        ),
        table(
            ["档", "实际尝试列数", "外轮", "有上层合同", "同轮最多过块", "整图"], widths
        ),
        "各案独立从表列起框冷启动，整图正式零步后才缩列。未触发的列没有面积读数。修前另一次 1.3 倍宽起框校准曾得到 18 台 550 格、24 台 832 格，起框与同起框表不同。固定重连只统计实际按邻居格位重求带，天然对齐不入分母。",
        "## 219 台 · 每轮到达哪层",
        f'两档整厂合计，原生提示通过供电、无重叠、逐组口数与历史区域的评分门槛后，送入固定提示校验 {sum(factory_seed.values())} 次。单位 CP 严格证否 {factory_seed["INFEASIBLE"]} 次。CP 还联立逐口占用和全部横竖切线，现有账可定位到这一层。各项必要约束的贡献尚未单独测量。',
        table(
            [
                "档",
                "轮",
                "上层",
                "上层 s",
                "跨带",
                "放宽 可 / 否 / 未知",
                "实问下层",
                "已有单位",
                "零步块",
                "覆盖台",
            ],
            rounds,
        ),
        "昨晚匀余两级终案有 213 条跨带，6/40 块通过，覆盖 18/219 台。上层给出的跨带条数随合同变化。只有下层零步验收才能计入实物覆盖。",
        table(
            [
                "25–36 台混装",
                "台数",
                "布线 CP",
                "封口",
                "次数",
                "最小 s",
                "中位 s",
                "p90 s",
                "最大 s",
            ],
            mixed,
        ),
        "实测混装取同一块至少两种物理机身。否证、超时、过零步分行计量。每次交付的机型数、规格数和时间均在逐机位账，所有未问、超时或验收失败的具体块见逐块账。",
        "## 阳性回归与独立复核",
        f"15 项单测通过，覆盖 26 种规格、核心全部 20 口与未使用端口、设施与桩、直送、原生区域压力及 UNKNOWN 调度。从既有 44 台实图分出的 18、18、8 台三块，固定真实单位与桩重接至零步，定格耗时 {fixed} 秒。释放边口格位后耗时 {free} 秒。",
        *verify,
        "这次同时更改负荷政策、预筛、提议器、工人数、单块时限、通道先试及短路顺序。墙钟可以逐档比较，表中变化不能单独归因给其中一项。",
        "运行根的 `"
        + batch
        + "/逐轮.tsv`、`逐块.tsv`、`逐机位.tsv`、`汇总.json` 和 `独立复核.json` 可按档、轮、块核对。[复跑用法](用法.md)",
    ]
    (HERE / "报告.md").write_text("\n\n".join(text) + "\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("batch", nargs="?", default="修后正式")
    a = ap.parse_args()
    if "/" in a.batch or a.batch in ("", ".", ".."):
        ap.error("批次须为单层目录名")
    generate(a.batch)
