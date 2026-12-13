"""只读逐次多块提案、滑块档位切换、非贯通拓扑与外轮调度记录，独立复核零重撞与防独吞。"""
from collections import Counter
from pathlib import Path
from statistics import median

from common_u import RUN, count, output, read, rect_cells, wall_cells
from contracts import shape_counts
from district import district_hits
from split_u import classify_tiling, through_cuts


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def events(path):
    if path.exists():
        with path.open() as stream:
            import json

            yield from (json.loads(line) for line in stream if line.strip())


def geometry(q):
    return (
        q["框"],
        shape_counts(q),
        wall_cells(q),
        len(q["过界带"]),
        "核心" in q,
        "空地" in q,
        any(q.get(k) for k in ("核心", "空地", "墙口", "成品箱")),
    )


def repeats(old, new):
    (_, _, W, H), sh, wall, port, core, reserve, fixture = old
    (_, _, w, h), s, b, p, c, r, _ = new
    fits = (w <= W and h <= H) or (not fixture and w <= H and h <= W)
    return (
        fits
        and all(a >= z for a, z in zip(s, sh))
        and b >= wall
        and p >= port
        and (not core or c)
        and (not reserve or r)
    )


def check_seamless_tiling(parent_box, child_boxes):
    px, py, pw, ph = parent_box
    p_cells = rect_cells(parent_box)
    seen = set()
    area = 0
    for box in child_boxes:
        cells = rect_cells(box)
        require(not (seen & cells), ("子块重叠", parent_box, child_boxes))
        seen |= cells
        area += box[2] * box[3]
    require(
        area == pw * ph and seen == p_cells,
        ("子块未无缝铺满父框", parent_box, area, pw * ph),
    )


def recuts(root):
    totals = Counter()
    tilings_evaluated = Counter()
    tilings_candidates = Counter()
    tilings_joined = Counter()
    m_evaluated = Counter()
    m_joined = Counter()
    gears_triggered = Counter()
    gear_shifts = Counter()
    top_attempts_per_node = []
    top_attempt_budgets = []

    for f in sorted(root.rglob("结点.json")):
        node = read(f)
        if "leaf_growth" in node:
            require(
                node["leaf_growth"][1] > node["leaf_growth"][0], "满刀复证未见新割"
            )
            totals["limit_checks"] += 1
            totals["limit_proved"] += int(node["reason"] == "满刀新增叶割复证")

        if node["depth"] == 0 and node["trials"]:
            top_attempts_per_node.append(len(node["trials"]))

        earlier = []
        seams = set()
        for turn, event in enumerate(node["trials"]):
            gears_triggered[f'档{event["gear"]}'] += 1
            if "slider_shift" in event:
                gear_shifts[event["slider_shift"]["reason"]] += 1
                totals["slider_shifts"] += 1
            for d in event["directions"]:
                totals["lazy_region_hits"] += sum(
                    len(r.get("region_hits", [])) for r in d.get("rounds", [])
                )
                if d.get("tiling"):
                    tilings_candidates[d["tiling"]] += 1

            if "children" not in event:
                continue
            totals["splits"] += 1
            if node["depth"] == 0 and "attempt_budget" in event:
                top_attempt_budgets.append(event["attempt_budget"])

            plan = read(f.parent / f"刀{turn:02}/分块.json")
            qs = plan["blocks"]
            boxes = [b["框"] for b in qs]
            check_seamless_tiling(node["q"]["框"], boxes)
            actual_tiling = classify_tiling(node["q"]["框"], boxes)
            require(
                actual_tiling == plan["tiling"],
                ("拓扑分类不一致", actual_tiling, plan["tiling"]),
            )
            if actual_tiling == "风车":
                v_c, h_c = through_cuts(node["q"]["框"], boxes)
                # 根风车或局部子风车
                require(
                    (not v_c and not h_c) or len(boxes) > 5,
                    ("5块风车竟含贯通直刀", boxes, v_c, h_c),
                )

            m = len(qs)
            cap = plan["cap"]
            require(
                2 <= m <= 5 and sum(count(c) for c in qs) == count(node["q"]),
                "子块数或总台数不守恒",
            )
            require(
                all(count(c) <= cap for c in qs),
                ("子块台数越过当前滑块天花板", [count(c) for c in qs], cap),
            )
            if count(node["q"]) >= 4:
                require(
                    all(count(c) <= count(node["q"]) - 2 for c in qs),
                    ("出现 N+0 或 (N-1)+1 假切", [count(c) for c in qs]),
                )

            tilings_evaluated[actual_tiling] += 1
            m_evaluated[str(m)] += 1
            if node.get("chosen", "").endswith(f"/刀{turn:02}"):
                tilings_joined[actual_tiling] += 1
                m_joined[str(m)] += 1

            children = list(map(geometry, qs))
            asked = {c["i"] for c in event["children"]}
            for i, child in enumerate(children):
                hits = [g for g in earlier if repeats(g, child)]
                if hits:
                    totals["proposed_again"] += 1
                    totals["asked_again"] += int(i in asked)
                    totals["same_box_asked"] += int(
                        i in asked
                        and any(g[0] == child[0] and g[1] == child[1] for g in hits)
                    )
            seam_point = (
                m,
                tuple(map(tuple, plan["local_boxes"])),
                tuple(map(tuple, plan["raw"])),
            )
            totals["seam_repeat"] += int(seam_point in seams)

            failed = [c for c in event["children"] if c["status"] != "FEASIBLE"]
            if failed:
                earlier.append(children[failed[0]["i"]])
                totals["failed_children"] += 1
            elif "join" in event and not node.get("chosen", "").endswith(
                f"/刀{turn:02}"
            ):
                seams.add(seam_point)
                totals["failed_seams"] += 1

    return dict(
        totals=dict(totals),
        tilings_candidates=dict(tilings_candidates),
        tilings_evaluated=dict(tilings_evaluated),
        tilings_joined=dict(tilings_joined),
        non_through_candidates=tilings_candidates["风车"] + tilings_candidates["错缝"],
        non_through_evaluated=tilings_evaluated["风车"] + tilings_evaluated["错缝"],
        non_through_joined=tilings_joined["风车"] + tilings_joined["错缝"],
        m_evaluated=dict(m_evaluated),
        m_joined=dict(m_joined),
        gears_triggered=dict(gears_triggered),
        gear_shifts=dict(gear_shifts),
        top_attempts_median=round(median(top_attempts_per_node), 2)
        if top_attempts_per_node
        else None,
        top_attempts_max=max(top_attempts_per_node, default=0),
        top_attempt_budget_max=round(max(top_attempt_budgets), 2)
        if top_attempt_budgets
        else None,
    )


def scheduler(root, k):
    rows = list(events(root / "外循环.jsonl"))
    ledger = list(events(root / "永久大区割.jsonl"))
    cuts_by_turn = {}
    for line in ledger:
        c = line["cut"]
        rd = Path(c["source"]["path"]).relative_to(root.relative_to(RUN)).parts[0]
        cuts_by_turn.setdefault(int(rd.removeprefix("轮")), []).append(c)
    permanent, avoid = [], []
    stats = Counter()
    durations = []
    last_width = None
    for idx, row in enumerate(rows):
        turn = row["turn"]
        if last_width != row["width"]:
            avoid = []
            last_width = row["width"]
        avoid = [(expiry, q) for expiry, q in avoid if expiry >= turn]
        last = idx == len(rows) - 1 or rows[idx + 1]["width"] != row["width"]
        rd = root / f"轮{turn:04}"
        if k > 1:
            stats["pilot_hits"] += len(row["upper"]["pilot_hits"])
            require(
                row["upper"]["cuts"] == len(permanent)
                and row["upper"]["avoid"] == len(avoid),
                (root.name, turn, "一级守卫或有效期断路"),
            )
        if (rd / "一级.json").is_file():
            qs = read(rd / "一级.json")["blocks"]
            if k > 1:
                require(
                    not list(district_hits(permanent, qs, include_tree=False)),
                    "一级重提已知永久物理守卫",
                )
                for q in qs:
                    w, h = q["框"][2:]
                    for _, old in avoid:
                        W, H = old["框"][2:]
                        require(
                            not (
                                w <= W
                                and h <= H
                                and wall_cells(q) >= wall_cells(old)
                                and all(
                                    a >= b
                                    for a, b in zip(shape_counts(q), shape_counts(old))
                                )
                            ),
                            "一级滚动规避失效",
                        )
            screens = row["screens"]
            require(
                [s["i"] for s in screens] == list(range(len(screens))), "一级快检漏区"
            )
            if "screen_rejected" in row:
                require(
                    screens[-1] == dict(i=row["screen_rejected"], status="INFEASIBLE")
                    and not row["states"]
                    and not row["scan"],
                    "快检证死后继续深攻",
                )
                stats["screen_stops"] += 1
            else:
                require(len(screens) == k or last, "一级快检未跑齐")
                require(
                    all(s["status"] != "INFEASIBLE" for s in screens),
                    "快检证死未反馈",
                )
            scan = row["scan"]
            deep = [s for s in row["states"] if s["phase"] == "深攻"]
            known = {s["i"] for s in scan if s["status"] == "FEASIBLE"}
            good_scan = [s for s in scan if s["i"] in known]
            require(row["states"] == good_scan + deep, "同一轮重复计算扫到的区")
            order = sorted(
                (i for i in range(k) if i not in known), key=lambda i: (count(qs[i]), i)
            )
            require([s["i"] for s in deep] == order[: len(deep)], "深攻顺序错误")
            if k >= 6 and "screen_rejected" not in row:
                require(
                    [s["i"] for s in scan] == list(range(len(scan)))
                    and (len(scan) == k or last and not deep),
                    "快扫未完成就深攻",
                )
                require(
                    all(s["status"] == "FEASIBLE" for s in deep[:-1]),
                    "首败后仍深攻",
                )
                machines = sum(s["machines"] for s in good_scan)
                require(row.get("scan_machines", 0) == machines, "快扫覆盖错账")
                stats["full_scans"] += int(len(scan) == k)
                stats["scan_visits"] += len(scan)
                stats["scan_closed"] += len(known)
                stats["scan_peak"] = max(stats["scan_peak"], machines)
                if len(scan) == k:
                    durations.append(row["scan_seconds"])
            for s in deep:
                if s["status"] != "FEASIBLE" and k > 1:
                    expiry = turn + (6 if k >= 6 else 3)
                    avoid.append((expiry, qs[s["i"]]))
                    if k >= 6:
                        require(
                            row["first_failure"]
                            == dict(i=s["i"], status=s["status"], expiry=expiry),
                            "首败有效期错误",
                        )
                        stats["deep_stops"] += 1
            stats["deep_visits"] += len(deep)
            stats["deep_closed"] += sum(s["status"] == "FEASIBLE" for s in deep)
            require(
                row["machines"]
                == sum(s["machines"] for s in row["states"])
                <= sum(map(count, qs))
                and row["joined"]
                == sum(s["status"] == "FEASIBLE" for s in row["states"]),
                "同轮覆盖错误",
            )
        permanent.extend(cuts_by_turn.get(turn, []))
    return dict(stats, scan_median_s=median(durations) if durations else None)


def audit(folder, cases):
    prev13 = RUN.with_name("分块迭代-宽避二分") / "正式五档"
    old_audit = read(prev13 / "逐刀与外轮复核.json")
    result = {}
    for case, (_, _, _, k, _, _) in cases.items():
        now = recuts(folder / case)
        t = now["totals"]
        require(
            not t.get("proposed_again", 0) and not t.get("seam_repeat", 0),
            (case, "重现已规避决策", t),
        )
        if case.startswith("219") and now["top_attempt_budget_max"] is not None:
            require(
                now["top_attempt_budget_max"] <= 25.0,
                (case, "顶层单次分法子时限超过上限", now["top_attempt_budget_max"]),
            )
        result[case] = dict(
            gen12=old_audit[case]["before"],
            gen13=old_audit[case]["after"],
            gen14=now,
            scheduler=scheduler(folder / case, k),
        )
    output(folder / "逐刀与外轮复核.json", result)
    return result
