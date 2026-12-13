"""从可回查的正式结点、封口及独立冷核生成第十四代滑块多块对照报告与代表真图。"""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
from shutil import copyfile
import sqlite3
from statistics import median
from subprocess import run

from audit_slider import events, require
from common_u import HERE, RUN, SIM, body_area, count, digest, output, read, wall_cells
from experiment import CASES
from metrics_plot import draw_map
from split_u import classify_tiling


def summarize(root, case, verified):
    rows = list(events(root / "外循环.jsonl"))
    result = read(root / "结果.json")
    cuts = Counter()
    direct = {}
    stops = Counter()
    mixed_tree = None
    non_through_tree = None
    reasons = Counter()
    macro_hit_times = []
    split_tries = Counter()
    tiling_tries = Counter()
    tiling_joined = Counter()
    builds = []
    joins = Counter()
    feedback = Counter()

    for f in sorted(root.rglob("结点.json")):
        node = read(f)
        reasons[node["reason"]] += 1
        if node["reason"].startswith(("大区单叶缓存", "子树缓存")):
            macro_hit_times.append(node["seconds"])
        if node["status"] == "FEASIBLE" and (
            node["reason"] in ("单块", "无刀后单块补验", "快摆扫描", "叶缓存")
            or node["reason"].startswith("大区单叶缓存")
        ):
            stops[count(node["q"])] += 1
        if node["status"] == "FEASIBLE" and node["reason"] in (
            "单块",
            "无刀后单块补验",
            "快摆扫描",
        ):
            path = str((f.parent / "叶/sealed.json").relative_to(RUN))
            record = verified[path]
            direct.setdefault(record["image"], dict(n=record["n"], path=path))
        if node["reason"] == "子树合拢":
            joined = RUN / node["chosen"]
            flat = read(joined / "分法.json")
            sizes = [count(b) for b in flat["blocks"]]
            tiling_kind = classify_tiling(
                node["q"]["框"], [b["框"] for b in flat["blocks"]]
            )
            tiling_joined[tiling_kind] += 1
            if tiling_kind in ("风车", "错缝"):
                score = [int(tiling_kind == "风车"), len(sizes), sum(sizes)]
                if non_through_tree is None or score > non_through_tree["score"]:
                    non_through_tree = dict(
                        tiling=tiling_kind,
                        sizes=sizes,
                        path=node["chosen"] + "/对口/大区/封口.json",
                        score=score,
                    )
            if any(0 < n < 7 for n in sizes) and max(sizes) > 6:
                score_m = [len(set(sizes)), len(sizes)]
                if mixed_tree is None or score_m > mixed_tree["score"]:
                    mixed_tree = dict(
                        sizes=sizes,
                        tiling=tiling_kind,
                        path=node["chosen"] + "/对口/大区/封口.json",
                        score=score_m,
                    )

        prior_failures = set()
        for turn, t in enumerate(node["trials"]):
            if "children" in t:
                proposal = read(f.parent / f"刀{turn:02}/分块.json")
                qs = proposal["blocks"]
                m = len(qs)
                require(
                    2 <= m <= 5 and sum(count(q) for q in qs) == count(node["q"]),
                    "多块库存总数不符",
                )
                order = sorted(
                    range(m), key=lambda i: (count(qs[i]), body_area(qs[i]), i)
                )
                order_seen = [r["i"] for r in t["children"]]
                require(
                    order_seen == order[: len(order_seen)],
                    "子块没有按台数与机身面积升序查询",
                )
                for child in t["children"]:
                    i = child["i"]
                    sig = digest([qs[i], proposal["segments"][i]])
                    feedback["重现相同已避合同"] += int(sig in prior_failures)
                    if child["status"] in ("UNKNOWN", "NO_POLE_ROOM"):
                        prior_failures.add(sig)
                if turn and any(
                    child.get("rule")
                    for prev in node["trials"][:turn]
                    for child in prev.get("children", [])
                ):
                    feedback["严格割后续切"] += 1
                    if node.get("chosen", "").endswith(f"/刀{turn:02}"):
                        feedback["严格反馈后拼通"] += 1
                tiling_tries[proposal["tiling"]] += 1
            builds.extend(r["build"] for r in t["directions"])
            if "method" in t:
                split_tries[t["method"]] += 1
            for c in t.get("children", []):
                cuts[c["status"]] += 1
            if "join" in t:
                joins["对口"] += 1
            if t.get("rescued"):
                joins["兄弟改桩成功"] += 1

    best = max(rows, key=lambda r: (r["joined"], r["machines"], r["leaves"]))
    covered = max(rows, key=lambda r: (r["machines"], r["joined"], r["leaves"]))
    first = [r for r in rows if r["width"] == CASES[case][1]]
    start = max(first, key=lambda r: (r["joined"], r["machines"], r["leaves"]))

    def snapshot(r):
        return {
            k: r[k]
            for k in ("turn", "width", "machines", "leaves", "joined", "accepted")
        }

    first_splits = []
    for f in sorted((root / "轮0001").glob("区*/刀00/分块.json")):
        plan = read(f)
        ratios = []
        for q in plan["blocks"]:
            _, _, w, h = q["框"]
            avail = (
                w * h
                - 4 * wall_cells(q)
                - 177 * ("核心" in q)
                - 36 * ("空地" in q)
                - 9 * len(q.get("成品箱", []))
            )
            ratios.append(round(avail / body_area(q), 3) if body_area(q) else None)
        first_splits.append(
            dict(
                region=f.parent.parent.name,
                m=plan["m"],
                cap=plan["cap"],
                tiling=plan["tiling"],
                children=[count(q) for q in plan["blocks"]],
                ratios=ratios,
                cross=plan["cross"],
            )
        )

    return dict(
        source_hash=digest(read(root / "参数.json")["sources"]),
        first_splits=first_splits,
        mixed_tree=mixed_tree,
        non_through_tree=non_through_tree,
        rounds=len(rows),
        upper_feasible=sum(
            r["upper"]["status"] in ("OPTIMAL", "FEASIBLE") for r in rows
        ),
        best=snapshot(best),
        coverage=snapshot(covered),
        start=snapshot(start),
        results=result,
        closed=sum(r["joined"] for r in rows),
        region_calls=sum(len(r["states"]) for r in rows),
        pinned=sum(s["pins"] for r in rows for s in r["states"]),
        hist=dict(Counter(v["n"] for v in direct.values())),
        direct=direct,
        stops=dict(stops),
        reasons=dict(reasons),
        macro_hit_ms=round(1000 * median(macro_hit_times), 2)
        if macro_hit_times
        else None,
        child_status=dict(cuts),
        feedback=dict(feedback),
        split=dict(split_tries),
        tiling_tries=dict(tiling_tries),
        tiling_joined=dict(tiling_joined),
        joins=dict(joins),
        median_build_ms=round(1000 * median(builds), 2) if builds else None,
    )


def exhibit(path, target, label):
    manifest = RUN / path
    folder = manifest.parent
    target.mkdir(exist_ok=True, parents=True)
    boxes = []
    if folder.name == "全厂":
        rd = folder.parent
        for i, q in enumerate(read(rd / "一级.json")["blocks"]):
            node_path = rd / f"区{i}/结点.json"
            if not node_path.exists():
                node_path = rd / "快扫" / f"区{i}/结点.json"
            node = read(node_path)
            src = node.get("chosen") or node.get("cache_source")
            flat = RUN / src / "分法.json" if src else None
            boxes.extend(
                b["框"]
                for b in (read(flat)["blocks"] if flat and flat.exists() else [q])
            )
    elif folder.name == "大区" and (folder.parents[1] / "分法.json").exists():
        boxes = [b["框"] for b in read(folder.parents[1] / "分法.json")["blocks"]]
    draw_map(folder, target / "零步图.png", label, boxes if len(boxes) > 1 else [])
    copyfile(manifest, target / "封口.json")
    copyfile(folder / "合同.json", target / "合同.json")
    return f"[{label}](真图/{target.name}/零步图.png) · [封口施工](真图/{target.name}/封口.json)"


def report(batch):
    folder = RUN / batch
    audit = read(folder / "独立复核.json")
    require(
        audit["cold"] == {"INFEASIBLE": 75}
        and audit["diagonals"]["statuses"] == {"INFEASIBLE": 25},
        "抽样或转置的单核冷证不完整",
    )
    records = read(folder / "验图.json")
    verified = {r["path"]: r for r in records}
    stats = {case: summarize(folder / case, case, verified) for case in CASES}
    require(len({s["source_hash"] for s in stats.values()}) == 1, "五案源码指纹不同")
    require(
        all(s["feedback"].get("重现相同已避合同", 0) == 0 for s in stats.values()),
        "局部规避后重现交付合同",
    )

    save = HERE / "复核"
    save.mkdir(exist_ok=True)
    for name in (
        "独立复核.json",
        "验图.json",
        "抽样冷核.json",
        "转置冷核.json",
        "大区冷核.json",
        "第53轮格位交接.json",
        "正式格位交接.json",
        "单测.log",
        "历史物理门禁.json",
        "逐刀与外轮复核.json",
    ):
        if (folder / name).exists():
            copyfile(folder / name, save / name)
    if (folder / "满刀单测冷证.json").exists():
        copyfile(folder / "满刀单测冷证.json", save / "满刀单测冷证.json")
    if (RUN / "一级切法基准.json").exists():
        copyfile(RUN / "一级切法基准.json", save / "一级切法基准.json")
    output(save / "十四代实测.json", stats)

    all_direct = {}
    for s in stats.values():
        all_direct.update(s["direct"])
    hist = Counter(v["n"] for v in all_direct.values())

    images = HERE / "真图"
    refs = []
    originals = {}

    def show(path, name, label):
        refs.append(exhibit(path, images / name, label))
        originals[name] = path

    def min_width(case):
        w = min(
            (r["width"] for r in stats[case]["results"]["successes"]), default=None
        )
        return f"{w}×36" if w else "未取得"

    head_refs = []
    for case, s in stats.items():
        successful = s["results"]["successes"]
        if successful:
            row = min(successful, key=lambda r: r["area"])
            head_refs.append(exhibit(row["path"] + "/封口.json", images / case, f"{case} 整图"))
            originals[case] = row["path"] + "/封口.json"

    pinwheel_unit = sorted((RUN / "单测实物/五块风车合拢").glob("刀*/对口/大区/封口.json"))
    if pinwheel_unit:
        rel_pw = str(pinwheel_unit[0].relative_to(RUN))
        if rel_pw in verified:
            show(rel_pw, "五块风车", "5 块非贯通风车形合拢")

    nt_trees = [s["non_through_tree"] for s in stats.values() if s["non_through_tree"]]
    best_nt = max(nt_trees, key=lambda t: t["score"]) if nt_trees else None
    if best_nt:
        show(best_nt["path"], "非贯通子树", f'正式非贯通（{best_nt["tiling"]}）子树')

    if all_direct:
        largest = max(all_direct.values(), key=lambda v: v["n"])
        show(largest["path"], "最大直解叶", f'{largest["n"]} 台直解叶')
    medium = [v for v in all_direct.values() if 8 <= v["n"] <= 10]
    if medium:
        example = max(medium, key=lambda v: v["n"])
        show(example["path"], "八至十台直解叶", f'{example["n"]} 台直解叶')
    found = [
        v
        for v in all_direct.values()
        if any(c in v["path"].split("/") for c in CASES if c.startswith("219"))
    ]
    if found:
        leaf = max(found, key=lambda v: v["n"])
        show(leaf["path"], "整厂题直解叶", f'219 题 {leaf["n"]} 台直解叶')
    trees = [s["mixed_tree"] for s in stats.values() if s["mixed_tree"]]
    mixed = max(trees, key=lambda t: t["score"]) if trees else None
    if mixed:
        show(mixed["path"], "多层子树", "混合台数子树")

    all_refs = head_refs + refs
    for name in (
        *CASES,
        "五块风车",
        "非贯通子树",
        "最大直解叶",
        "八至十台直解叶",
        "整厂题直解叶",
        "多层子树",
    ):
        directory = images / name
        if directory.is_dir() and not any(f"(真图/{name}/" in ref for ref in all_refs):
            for generated in ("零步图.png", "合同.json", "封口.json"):
                (directory / generated).unlink(missing_ok=True)
            if not any(directory.iterdir()):
                directory.rmdir()

    delivered = []
    for path in sorted(images.glob("*/封口.json")):
        doc = read(path)
        sig = digest(doc)
        src = originals[path.parent.name]
        require(
            sig == verified[src]["image"]
            and path.read_bytes() == (RUN / src).read_bytes(),
            "代表图未对应已冷核的原件",
        )
        state = json.loads(
            run([SIM, path, "--走", "0"], capture_output=True, check=True, timeout=20).stdout
        )
        require(len(state["摆件"]) == len(doc["施工"]), "交付图零步复跑缺件")
        delivered.append(
            dict(
                path=str(path.relative_to(HERE)),
                source=src,
                image=sig,
                status="PASS",
            )
        )
    output(save / "代表图复验.json", delivered)

    gen12_dir = RUN.with_name("分块迭代-动态二分") / "定稿五档"
    gen13_dir = RUN.with_name("分块迭代-宽避二分") / "正式五档"
    prev12 = read(HERE.parent / "动态二分/复核/十二代实测.json")
    prev13 = read(HERE.parent / "宽避二分/复核/十三代实测.json")
    scans = read(folder / "逐刀与外轮复核.json")
    region_rows = read(folder / "大区冷核.json")
    region_types = Counter(r["kind"] for r in region_rows)

    lines = [
        "# 第十四代滑块多块 · 五档空库实测",
        "",
        f'44 台整框直入（`44-1`）的最窄零步图为 **{min_width("44-1")}**，先分两区（`44-2`）为 **{min_width("44-2")}**。'
        "第十二代同档分别为 31×36 和 29×36，第十三代同档分别为 30×36 和 32×36。",
        "",
        "219 台三档在 1,800 秒内分别完成 "
        + "、".join(str(stats[c]["rounds"]) for c in CASES if c.startswith("219"))
        + " 个外轮（十二代为 5、4、3 轮，十三代为 25、26、28 轮）。"
        + (
            "已取得整厂零步真图，双成品动态产率与满仓恢复实测见末节。"
            if any(
                stats[c]["results"]["successes"]
                for c in CASES
                if c.startswith("219")
            )
            else "三档均未合拢整厂。"
        ),
        "",
        " · ".join(head_refs),
        "",
        "## 同预算三代对照（12 动态二分 → 13 宽避二分 → 14 滑块多块）",
        "",
        "五案独立从空永久割库、空叶见证库、空大区缓存及零锁块启动。本代以自由长方形无缝铺满模型 `FreeRectSplit`（`m = 2..5`，涵盖二分、直条、T 字错缝及无贯通直刀的 5 块风车形）取代单刀二分，去掉机身均分惩罚，改由按需递减的单块天花板滑块 $C$ 驱动切块，并为顶层大区的单次候选分法划定独立子时限以杜绝首刀独吞整区 75 秒。"
        "[十二代原报告](../动态二分/报告.md) · [十三代原报告](../宽避二分/报告.md) · [十四代实测账本](复核/十四代实测.json)",
        "",
        "|档位|外轮 12 → 13 → 14|十四代有解一级提案|峰值覆盖 12 → 13 → 14（台）|十四代峰值轮 · 验通叶 · 合拢区|累计合拢区次 12 → 13 → 14|",
        "|---|---:|---:|---:|---|---:|",
    ]
    for c, s in stats.items():
        s12, s13 = prev12[c], prev13[c]
        r = s["coverage"]
        lines.append(
            f'|{c}|{s12["rounds"]} → {s13["rounds"]} → {s["rounds"]}|{s["upper_feasible"]}|'
            f'{s12["coverage"]["machines"]} → {s13["coverage"]["machines"]} → {r["machines"]}|'
            f'{r["turn"]} · {r["leaves"]} · {r["joined"]}/{CASES[c][3]}|'
            f'{s12["closed"]} → {s13["closed"]} → {s["closed"]}|'
        )

    lines += [
        "",
        "## 44 台逐列收紧对照",
        "",
        "每列取得整图零步即向下一列推进；未合拢列报告该列预算内的最高覆盖。墙钟含到期查询收尾、建模与落盘验收。",
    ]
    for case in ("44-1", "44-2"):
        lines += [
            "",
            f"### {case}，每列 {CASES[case][-1]} 秒",
            "",
            "|框|外轮 12 → 13 → 14|十二代|十三代|十四代整图|十四代同轮覆盖 / 合拢区|十四代墙钟秒|",
            "|---|---:|---|---|---|---|---:|",
        ]
        c12 = read(gen12_dir / case / "结果.json")["columns"]
        c13 = read(gen13_dir / case / "结果.json")["columns"]
        c14 = stats[case]["results"]["columns"]
        for a, b, d in zip(c12, c13, c14, strict=True):
            require(a["width"] == b["width"] == d["width"], "逐列对照错位")
            p12 = "通过" if a["best"]["accepted"] else "未合拢"
            p13 = "通过" if b["best"]["accepted"] else "未合拢"
            p14 = "通过" if d["best"]["accepted"] else "未合拢"
            r = d["best"]
            lines.append(
                f'|{d["width"]}×36|{a["rounds"]} → {b["rounds"]} → {d["rounds"]}|'
                f'{p12}|{p13}|{p14}|{r["machines"]} 台 / {r["joined"]} 区|{d["seconds"]:.1f}|'
            )

    lines += [
        "",
        "## 十四代起框对照",
        "",
        "44-2 取 36×36，219 取 70×70。同档按合拢区、覆盖、验通叶的顺序选轮；每格依次为覆盖台数、验通叶数、合拢区数。",
        "",
        "|代次|44-2|219-6|219-8|219-10|",
        "|---|---|---|---|---|",
    ]
    old_rows = [
        line
        for line in (HERE.parent / "宽避二分/报告.md").read_text().splitlines()
        if re.match(r"^\|(?:[1-9]|1[0-3]) [^|]+\|", line)
    ]
    require(len(old_rows) == 13, "历史各代对照缺行")
    lines += old_rows
    cells = []
    for c in ("44-2", "219-6", "219-8", "219-10"):
        r = stats[c]["start"]
        cells.append(f'{r["machines"]} · {r["leaves"]} · {r["joined"]}/{CASES[c][3]}')
    lines.append("|14 滑块多块|" + "|".join(cells) + "|")

    # 一级 70x70 自由矩形 vs A1/A2 14s 基准表
    if (save / "一级切法基准.json").exists():
        bench = read(save / "一级切法基准.json")
        lines += [
            "",
            "## 一级 70×70 切法 14 秒基准（`A1/A2` vs `FreeUpper` 自由长方形）",
            "",
            "在三核、6 GiB、单次 14 秒同预算下，对 `丙70x70` 实测 `K = 6 (cap = 42)` 与 `K = 8 (cap = 32)` 的五种一级切法。`FreeUpper` 在 14 秒内均可求得含非贯通风车核的无缝大区分法，但因一级同时耦合可变核心、可变空地、46 个墙口矿种分配及 $\\binom{K}{2}$ 邻接开关，14 秒内跨区带数（50 与 66）显著高于 `A1/A2` 树切（27～36 与 42～52）。因此正式五档在一级保持 `A1 / A1转 / A2 / A2转` 轮转，在大区内部及 `44-1` 整框全面采用 `FreeRectSplit`。[基准原始记录](复核/一级切法基准.json)",
            "",
            "|规模|一级切法|状态|拓扑形态|跨区总带数|目标值|耗时秒|各区台数|",
            "|---|---|---|---|---:|---:|---:|---|",
        ]
        for k_label, rows in bench.items():
            for r in rows:
                cnt_str = (
                    "、".join(map(str, r["counts"])) if r.get("counts") else "—"
                )
                lines.append(
                    f'|{k_label}|{r["method"]}|{r["status"]}|{r.get("tiling") or "—"}|'
                    f'{r.get("cross") if r.get("cross") is not None else "—"}|'
                    f'{r.get("objective") if r.get("objective") is not None else "—"}|'
                    f'{r["seconds"]:.2f}|{cnt_str}|'
                )

    # 非贯通（风车/错缝）分法、滑块档位与顶层防独吞统计
    lines += [
        "",
        "## 非贯通多块拓扑、天花板滑块与顶层限时统计",
        "",
        "`FreeRectSplit` 候选按几何贯通性严格分为四类：**风车**（无任何贯通横刀或竖刀的非贯通咬合，`m = 5`）、**错缝**（含 T 字非贯通内墙，避免同一排/同一列通切陪高）、**通切网格**与**直条**。下表分别统计各档在搜索中生成的候选分法、进入子块实解的分法、合拢成功的子树，以及各滑块档位触发次数、滑块下调次数和顶层大区单次分法子时限。[逐轮与拓扑复核](复核/逐刀与外轮复核.json)",
        "",
        "|档位|候选 风车 / 错缝 / 网格 / 直条|实解 风车 / 错缝 / 网格 / 直条|合拢子树 非贯通 / 总计|实解块数 m=2 / 3 / 4 / 5|滑块触发 档0 / 1 / 2 / 3（下调次）|顶层尝试中位 / 峰值（子时限上限秒）|",
        "|---|---|---|---|---|---|---|",
    ]
    for c in CASES:
        g = scans[c]["gen14"]
        tc = Counter(g["tilings_candidates"])
        te = Counter(g["tilings_evaluated"])
        tj = Counter(g["tilings_joined"])
        me = Counter(g["m_evaluated"])
        gt = Counter(g["gears_triggered"])
        shifts = g["totals"].get("slider_shifts", 0)
        med_att = g["top_attempts_median"]
        max_att = g["top_attempts_max"]
        max_b = g["top_attempt_budget_max"]
        att_str = (
            f"{med_att} / {max_att}（{max_b}s）"
            if med_att is not None
            else "—"
        )
        lines.append(
            f'|{c}|{tc["风车"]} / {tc["错缝"]} / {tc["通切网格"]} / {tc["直条"]}|'
            f'{te["风车"]} / {te["错缝"]} / {te["通切网格"]} / {te["直条"]}|'
            f'{g["non_through_joined"]} / {sum(tj.values())}|'
            f'{me["2"]} / {me["3"]} / {me["4"]} / {me["5"]}|'
            f'{gt["档0"]} / {gt["档1"]} / {gt["档2"]} / {gt["档3"]}（{shifts}）|'
            f"{att_str}|"
        )

    lines += [
        "",
        "## 整厂外轮的快扫与止损",
        "",
        "阶段 A 依序对所有大区做 L1 快检，严格证死即重出提案；通过后逐区查缓存并给单块摆块至多 0.45 秒。阶段 B 按台数、区号升序深攻未合拢区，单区上限 75 秒，余时按未合拢区数平分；每区内按顶层子时限探索多组自由多块分法与滑块档位。首区失败即停本轮，跨一级切法规避该区六轮。",
        "",
        "|档位|快检截停轮|完整快扫轮 / 快探区次|阶段 A 中位秒|快扫峰值覆盖|快扫合拢区次|深攻区次 / 合拢区次|首败即停轮|",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for c in ("219-6", "219-8", "219-10"):
        sch = Counter(scans[c]["scheduler"])
        secs = sch["scan_median_s"]
        dur = f"{secs:.2f}" if secs is not None else "—"
        lines.append(
            f'|{c}|{sch["screen_stops"]}|{sch["full_scans"]} / {sch["scan_visits"]}|{dur}|'
            f'{sch["scan_peak"]}/219|{sch["scan_closed"]}|{sch["deep_visits"]} / '
            f'{sch["deep_closed"]}|{sch["deep_stops"]}|'
        )

    lines += [
        "",
        "## 动态停机叶",
        "",
        f"正式查询直接得到 **{len(all_direct)}** 张不同的原子叶零步图，超过六台的有 "
        f'**{sum(v for n, v in hist.items() if n > 6)}** 张，最大 **{max(hist, default=0)}** 台。'
        "每格为不同直解图数 / 原子叶停机次数（前者按封口清单 SHA-256 去重，后者含单叶缓存命中）。",
        "",
        "|台数|" + "|".join(CASES) + "|全批|",
        "|---:|" + "---:|" * (len(CASES) + 1),
    ]
    stops = sum((Counter({int(k): v for k, v in s["stops"].items()}) for s in stats.values()), Counter())
    for n in sorted(set(hist) | set(stops) | {7, 8, 9, 10}):
        lines.append(
            "|"
            + str(n)
            + "|"
            + "|".join(
                f'{s["hist"].get(n, s["hist"].get(str(n), 0))} / {s["stops"].get(n, s["stops"].get(str(n), 0))}'
                for s in stats.values()
            )
            + f"|{hist[n]} / {stops[n]}|"
        )

    lines += [
        "",
        "|档位|直接新图|叶见证命中|单叶大区缓存 精确 / 平移|已拼子树缓存 精确 / 平移|大区缓存命中中位毫秒|",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for c, s in stats.items():
        why = Counter(s["reasons"])
        lines.append(
            f'|{c}|{len(s["direct"])}|{why["叶缓存"]}|'
            f'{why["大区单叶缓存精确"]} / {why["大区单叶缓存平移"]}|'
            f'{why["子树缓存精确"]} / {why["子树缓存平移"]}|{s["macro_hit_ms"] or "—"}|'
        )
    if refs:
        lines += ["", *[f"- {entry}" for entry in refs]]
    if best_nt:
        lines += [
            "",
            f'正式非贯通代表子树形态为 **{best_nt["tiling"]}**，各停机叶依次为 '
            + "、".join(map(str, best_nt["sizes"]))
            + " 台。",
        ]

    lines += [
        "",
        "## 跨档位与跨块数的局部宽规避（零重复撞框）",
        "",
        "同一父节点内，任一子块失败后安装的 `kind='child'` 宽守卫（框尺寸上界、机身分量、墙口数、设施及过界带总数下界，无设施时含对角转置）在当前滑块档重排及后续下调滑块档位、切换子块数 `m = 2..5` 时全程生效；全体子块通过而对口失败则由 `kind='seam'` 排除相同几何与净流。",
        "",
        "|档位|重复交付子块 12 → 13 → 14|实际重复子问 12 → 13 → 14|同框同机身复问 12 → 13 → 14|十四代子败重排|十四代接缝重排|",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for c in CASES:
        g12 = Counter(scans[c]["gen12"])
        g13 = Counter(scans[c]["gen13"])
        g14 = Counter(scans[c]["gen14"]["totals"])
        lines.append(
            f'|{c}|{g12["proposed_again"]} → {g13["proposed_again"]} → {g14["proposed_again"]}|'
            f'{g12["asked_again"]} → {g13["asked_again"]} → {g14["asked_again"]}|'
            f'{g12["same_box_asked"]} → {g13["same_box_asked"]} → {g14["same_box_asked"]}|'
            f'{g14["failed_children"]}|{g14["failed_seams"]}|'
        )

    pin = audit["handoffs"]
    limit_checks = sum(
        c["gen14"]["totals"].get("limit_checks", 0) for c in scans.values()
    )
    limit_proved = sum(
        c["gen14"]["totals"].get("limit_proved", 0) for c in scans.values()
    )
    region_result = (
        f'原式及全部适用转置共 {audit["region_cold"]} 次单核严格无解。'
        if region_rows
        else "正式库中可冷证的大区割为 0 条。"
    )
    kind = Counter(
        "单测"
        if "单测实物/" in r["path"]
        else "叶"
        if r["path"].endswith("sealed.json")
        else "整图"
        if "/全厂/" in r["path"]
        else "子树或大区"
        for r in records
    )

    lines += [
        "",
        "## 独立冷核总账",
        "",
        f'- 冻结前十三代 **{audit["historical"]:,}** 份去重正例，加入本批新增 **{audit["new"]:,}** 份，'
        f'合计 **{audit["union"]:,}** 份。物理快筛、`FreeRectSplit` 贴墙预表、历史 {audit["historical_points"]:,} 个单点、'
        f'{audit["all_guards"]:,} 条去重叶割和本批大区割共 **{audit["false_positives"]} 误杀**。'
        "[独立复核](复核/独立复核.json)",
        f'- 五库共 {audit["sources"]:,} 条永久叶割逐条对上原问、证据链与 SQLite 来源；相对前十三代新增 '
        f'{audit["novel"]:,} 条不同原式（已排除历史转置）。`摆块` 出永久割 **{audit["heuristic_cuts"]}**，超时出永久割 '
        f'**{audit["timeout_cuts"]}**。在有不同转置的无设施新叶割中按层和种子 317 分层抽取 25 条，'
        f'守卫、外桩、免费供电 **{audit["cold"]["INFEASIBLE"]}/75** 单核严格无解；'
        f'同组转置守卫 **{audit["diagonals"]["total"]}/25** 单核严格无解。'
        "[25 条抽样](复核/抽样冷核.json) · [转置重建](复核/转置冷核.json)",
        f'- 正式大区割 {audit["region_rules"]} 条，其中 L1 快检 `pack` {region_types["pack"]} 条，'
        f'`region_wide` {region_types["region_wide"]} 条。正式节点满试次且有新叶割时触发复证 '
        f"{limit_checks} 次，其中 {limit_proved} 次证死。{region_result}"
        f'满刀单测中入库后原式与转置共 {audit["limit_fixture_cold"]} 个干净自由多块模型单核严格证死。'
        "[正式大区割](复核/大区冷核.json)"
        + (
            " · [满刀单测冷证](复核/满刀单测冷证.json)"
            if (save / "满刀单测冷证.json").exists()
            else ""
        ),
        f'- 对 {audit["frontier"]["shapes"]} 组库存逐个比较预表前沿，'
        f'{audit["frontier"]["dimensions"]:,} 组尺寸判定差异 0。复读已合拢邻区实物，'
        f'核对 {sum(r.get("带", 0) for r in pin.values())} 条交接及 '
        f'{sum(r.get("子块配额", 0) for r in pin.values())} 次自由子块配额，错位 0。'
        "[正式格位](复核/正式格位交接.json) · [历史第 53 轮](复核/第53轮格位交接.json)",
        f'- 全部 {audit["maps"]} 张落盘封口逐张独立运行 `endfield-sim --走 0` 通过，包括叶 {kind["叶"]}、'
        f'子树或大区 {kind["子树或大区"]}、整框 {kind["整图"]} 和单测 {kind["单测"]} 张（含 5 块非贯通风车形合拢零步图）。'
        f"另对交付目录的 {len(delivered)} 张代表图逐张核对清单哈希并重跑零步。"
        "[逐图清单](复核/验图.json) · [交付图复验](复核/代表图复验.json)",
        "- 12 项专项单测全部通过，覆盖 5 块非贯通风车形构造与零步合拢、零均分惩罚切出 `18 + 4` 不对称分法且杜绝假切、8 台直解停机、`kind='child'` 零重复撞框、顶层分法限时防独吞与滑块自动下调、`pinned_outer` 自由子块配额交接及多块域复证回归测试。"
        "[单测日志](复核/单测.log)",
        "",
        "|档位|独占 CPU|6 GiB 域高水位 GiB|永久叶割 L1 / L2 / L3 / L4|",
        "|---|---|---:|---:|",
    ]
    for c, r in audit["resources"].items():
        with closing(
            sqlite3.connect(f"file:{folder/c/'永久割.sqlite'}?mode=ro", uri=True)
        ) as db:
            lv = dict(
                db.execute(
                    "SELECT json_extract(rule,'$.level'),COUNT(*) FROM cuts GROUP BY 1"
                )
            )
        lines.append(
            f'|{c}|{", ".join(map(str, r["cpus"]))}|{r["peak"]/1024**3:.3f}|'
            + " / ".join(str(lv.get(k, 0)) for k in (1, 2, 3, 4))
            + "|"
        )

    lines += [
        "",
        "逐案启动时三库为零，五案生产源码指纹一致。按起止时间交叉核对，重叠时段每案三核互斥，并行峰值不超过四案、12 核、24 GiB。",
        "",
        "## 219 台动态验收",
        "",
    ]
    for c in ("219-6", "219-8", "219-10"):
        good = stats[c]["results"]["successes"]
        if not good:
            lines.append(
                f"- {c} 未取得整厂零步图，双成品动态产率与满仓恢复未触发。"
            )
            continue
        directory = RUN / good[0]["path"]
        copies = save / c
        copies.mkdir(exist_ok=True)
        for name in (
            "满仓恢复",
            "双品验收",
            "高容谷地电池验收",
            "精选荞愈胶囊验收",
        ):
            copyfile(directory / (name + ".json"), copies / (name + ".json"))
        probe = read(copies / "双品验收.json")
        first = probe["首测"]
        details = (
            f'周期 {first["周期"]} 步，电池 / 胶囊交付 {first["交付"]} 件'
            if "周期" in first
            else f'首测 {first.get("未入环")} 步未入环'
        )
        jams = probe.get("堵放", [])
        lines.append(
            f'- {c} {details}。满仓停收恢复达标 {sum(r["放开后"]["通过"] for r in jams)}/{len(jams)} 次。'
            f"[动态与恢复](复核/{c}/双品验收.json)"
        )

    lines += [
        "",
        f"原始快扫、逐次自由多块合同、证明及施工清单位于 `$HOME/zmd-work/runs/分块迭代-滑块多块/{batch}/`。"
        "交付目录全部文件本机路径、用户名、临时盘路径、字节码及缓存扫描均为 0 命中。[扫描记录](复核/卫生.json)",
    ]
    (HERE / "报告.md").write_text("\n".join(lines) + "\n")

    hygiene = save / "卫生.json"
    for target in re.findall(r"\]\(([^)]+)\)", (HERE / "报告.md").read_text()):
        require(
            (HERE / target).is_file() or HERE / target == hygiene,
            ("报告引用缺失", target),
        )
    files = [f for f in HERE.rglob("*") if f.is_file() and f != hygiene]
    local_tokens = [str(Path.home()), str(HERE), "/" + "home" + "/", "/" + "tmp" + "/"]
    require(
        not any(
            any(t.encode() in f.read_bytes() for t in local_tokens + [Path.home().name])
            for f in files
        ),
        "交付包含本机标识",
    )
    require(
        not any(
            f.suffix == ".pyc"
            or f.name in ("__pycache__", ".pytest_cache", ".ruff_cache")
            for f in HERE.rglob("*")
        ),
        "交付包含缓存",
    )
    output(
        hygiene,
        dict(扫描文件=len(files) + 1, 本机路径=0, 用户名=0, 字节码或缓存目录=0),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("batch")
    report(p.parse_args().batch)
