"""独立复算已经落盘的分法、逐轮空格和割的局部覆盖量。"""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace
from policy import max_descendant
from contracts import (
    SIDES,
    body_area,
    compatible_ports,
    edge,
    external_work,
    geometry,
    normalized,
    output,
    read,
    rect_cells,
    step,
    validate_contract,
)
from proofs import variants


def audit_plan(p, children, movable):
    frame = rect_cells(p["框"])
    used = set()
    specs = Counter()
    walls = Counter()
    wall_locations = Counter()
    boundary = defaultdict(list)
    fixed = defaultdict(list)
    boxes = []
    root_pins = []
    for i, q in enumerate(children):
        validate_contract(q)
        shape = rect_cells(q["框"])
        if used & shape or shape - frame:
            raise ValueError("覆盖重叠或越界")
        used |= shape
        specs.update(q["规格"])
        inside = set()
        for k, r in geometry(q):
            footprint = rect_cells(r)
            if footprint - shape or inside & footprint:
                raise ValueError("固定设施出界或相交")
            inside |= footprint
            if k != "仓库取货口":
                fixed[k].append(r)
        for wall in q.get("墙口", []):
            side = wall["边"]
            assert wall["数"] == 1
            pt = edge(q["框"], side, wall["起"])
            assert (side == "左" and pt[0] == 0) or (side == "下" and pt[1] == 69)
            walls[wall["矿"]] += 1
            wall_locations[side, pt, wall["矿"] if not movable else "可选"] += 1
        boxes.extend(q.get("成品箱", []))
        seen = defaultdict(list)
        for r in q["过界带"]:
            s = r["边"]
            c = edge(q["框"], s, r["格"])
            n = step(c, SIDES.index(s))
            if (
                c not in shape
                or c in inside
                or any(not compatible_ports(r, prior) for prior in seen[c])
                or n in shape
                or not all(0 <= v < 70 for v in n)
            ):
                raise ValueError("接口格越界、占用或朝基地外")
            seen[c].append(r)
            if n in frame:
                boundary[tuple(sorted((c, n)))].append((i, r))
            else:
                assert c == edge(
                    p["框"], s, c[int(s in "左右")] - p["框"][int(s in "左右")]
                )
                root_pins.append(
                    (
                        s,
                        r["向"],
                        r["货"],
                        r["速"],
                        c[int(s in "左右")] - p["框"][int(s in "左右")],
                    )
                )
        ac = body_area(q)
        assert ac + len(inside) + 9 * len(q.get("成品箱", [])) <= len(shape)
    if len(children) not in range(2, 9) or used != frame or specs != Counter(p["规格"]):
        raise ValueError("未铺满父框或规格数未守恒")
    for pair, ends in boundary.items():
        if len(ends) != 2:
            raise ValueError(f"接缝落单 {pair}")
        (i, r), (j, s) = ends
        assert (
            i != j and r["向"] != s["向"] and (r["货"], r["速"]) == (s["货"], s["速"])
        )
    wanted = Counter((r["边"], r["向"], r["货"], r["速"]) for r in p["过界带"])
    assert Counter(r[:4] for r in root_pins) == wanted
    assert not (
        Counter(
            (r["边"], r["向"], r["货"], r["速"], r["格"])
            for r in p["过界带"]
            if "格" in r
        )
        - Counter(root_pins)
    )
    parent = normalized(p)
    assert Counter(r["矿"] for r in parent.get("墙口", [])) == walls
    expected = Counter(
        (r["边"], edge(p["框"], r["边"], r["起"]), r["矿"] if not movable else "可选")
        for r in parent.get("墙口", [])
    )
    assert expected == wall_locations
    for field, k in (("核心", "协议核心"), ("空地", "禁放区")):
        assert len(fixed[k]) == int(field in p)
        if field in p and not movable:
            assert fixed[k][0][:2] == (
                p[field] if field == "空地" else p[field]["位置"]
            )
        if field == "核心" and field in p:
            child = next(q[field] for q in children if field in q)
            assert {k: v for k, v in child.items() if k != "位置"} == {
                k: v for k, v in p[field].items() if k != "位置"
            }
    box_key = lambda b: json.dumps(b, sort_keys=True, ensure_ascii=False)
    assert Counter(map(box_key, boxes)) == Counter(map(box_key, p.get("成品箱", [])))
    return len(boundary)


def tally_cuts(rows):
    """同一已出提案只计一次。未来重复命中硬割会暴露约束或记账错误。"""
    from contracts import key, shape_counts
    from proofs import orientations, side_counts

    def pins(q):
        return frozenset(
            tuple(r[k] for k in ("边", "向", "货", "速", "格"))
            for r in q["过界带"]
            if "格" in r
        )

    by_contract = defaultdict(list)
    all_shapes = []
    for r in rows:
        idx = (r["节点"], r["轮"], r["提案秒"])
        for q in r["子题"]:
            by_contract[key(normalized(q, True))].append((idx, pins(q)))
            all_shapes.append((idx, q["框"][2:], shape_counts(q), side_counts(q)))
    counters = Counter()
    for r in rows:
        for cut in r["回话"]:
            if cut["范围"] == "三机身八边计数" and "推广" in cut:
                rule = cut["推广"]
                W, H = rule["宽高"]
                sc = rule["机身"]
                sym = list(orientations(W, H, rule["边线"]))
                hits = {
                    idx
                    for idx, (w, h), counts, edges in all_shapes
                    if all(a >= b for a, b in zip(counts, sc))
                    and any(
                        w <= a and h <= b and all(u >= v for u, v in zip(edges, e))
                        for a, b, e in sym
                    )
                }
            elif "题" in cut:
                q = cut["题"]
                required = pins(q)
                hits = {
                    idx
                    for idx, slots in by_contract[key(normalized(q, True))]
                    if required <= slots
                }
            else:
                hits = {(r["节点"], r["轮"], r["提案秒"])}
            cut["命中已出整张提案"] = len(hits)
            cut["命中本节点已出提案"] = sum(node == r["节点"] for node, _, _ in hits)
            counters["命中原提案之外的回话数"] += int(len(hits) > 1)
            if cut["类别"] == "证明":
                counters["发出后又命中硬割"] = counters.get(
                    "发出后又命中硬割", 0
                ) + sum(t > r["累计秒"] for _, _, t in hits)
            counters["对照回话数"] += 1
    return counters


def packed_starts(parent, children, index, cut):
    """固定本轮各段的带数与次序，只数仍被回话覆盖的紧排起点。"""
    from master import boundary

    rects = [q["框"] for q in children]
    q = children[index]
    rect = q["框"]
    product = 1

    def records(problem):
        frame = problem["框"]
        return [
            (
                r["边"],
                frame[int(r["边"] in "左右")] + r["格"],
                r["向"],
                r["货"],
                r["速"],
            )
            for r in problem["过界带"]
            if "格" in r
        ]

    inherited = set(records(parent))
    actual = records(q)
    required = records(cut)
    for faces, lo, hi in boundary(parent["框"], rects):
        sides = [s for i, s in faces if i == index]
        if not sides:
            continue
        side = sides[0]
        here = sorted(r for r in actual if r[0] == side and lo <= r[1] < hi)
        fixed = (set(here) & inherited) if len(faces) == 1 else set()
        moving = [r for r in here if r not in fixed]
        if not moving:
            continue
        assert moving[-1][1] - moving[0][1] + 1 == len(moving)
        wanted = {r for r in required if r[0] == side and lo <= r[1] < hi}
        blocked = {r[1] for r in fixed}
        for i, s in faces:
            f = rects[i]
            axis = int(s in "左右")
            for _, body in geometry(children[i]):
                for c in rect_cells(body):
                    if lo <= c[axis] < hi and edge(f, s, c[axis] - f[axis]) == c:
                        blocked.add(c[axis])
        options = 0
        for start in range(lo, hi - len(moving) + 1):
            if any(t in blocked for t in range(start, start + len(moving))):
                continue
            shifted = {(side, start + j, *r[2:]) for j, r in enumerate(moving)}
            if wanted <= fixed | shifted:
                options += 1
        assert options > 0
        product *= options
    return product


def inspect(work):
    stats = Counter()
    log = []
    with (work / "逐轮.jsonl").open() as stream:
        for line in stream:
            e = json.loads(line)
            if e["事件"] == "上层CP":
                stats["上层CP/" + e["CP"]] += 1
            elif e["事件"] == "运输下界":
                stats["上层运输算术排除"] += 1
            else:
                log.append(e)
    entry = next(e for e in log if e["事件"] == "开始")
    settings = SimpleNamespace(
        **(
            read(work / "参数.json")
            if (work / "参数.json").exists()
            else {"threshold": 8}
        )
    )
    roots = []
    rounds = {}
    marks = {}
    latest = {}
    scopes = Counter()
    stages = Counter()
    free_status = {}
    transitions = Counter()
    root_unknown = Counter()
    families = {}
    decisions = Counter()
    outcomes = Counter()
    calls = []
    quick_calls = []
    checks = 0
    summary = []
    for j, e in enumerate(log):
        typ = e["事件"]
        node = e.get("节点")
        idx = (node, e.get("轮"))
        if typ == "分层选择":
            families[node] = e["内容"]
            decisions[e["内容"] + ("/直解" if e["直解"] else "/再分")] += 1
        elif typ == "分法":
            children = read(work / e["文件"])
            p = read(work / "节点" / str(node) / "父题.json")
            audit_plan(
                p, children, entry.get("根设施可动", entry["整厂"]) and e["层"] == 0
            )
            checks += 1
            marks[idx] = j + 1
            rounds[idx] = dict(
                层=e["层"],
                轮=e["轮"],
                框=p["框"],
                提案秒=e["墙钟秒"],
                子题=children,
                结果=[],
            )
            latest[node] = idx
        elif typ == "精确块":
            calls.append(e)
            if node in families:
                outcomes[families[node] + "/" + e["阶段"] + "/" + e["状态"]] += 1
            if e["阶段"] == "放格":
                free_status[node] = e["状态"]
            else:
                transitions[(free_status.get(node, "未记录") + "→" + e["状态"])] += 1
            stages[e["阶段"] + "/" + e["状态"]] += 1
            stats["缓存" if e["缓存"] else "精确求解"] += 1
        elif typ == "子块结果":
            # The initial version recorded child IDs in DFS order in the event
            # stream, before explicit child_id was added to each result.
            child = e.get("子节点")
            if child is None:
                child = next(
                    (
                        s["节点"]
                        for s in log[marks[idx] : j]
                        if "节点" in s and s["节点"] != node
                    ),
                    None,
                )
            marks[idx] = j + 1
            r = dict(e, 子节点=child)
            from contracts import roles, demand_rows

            q = rounds[idx]["子题"][e["序"]]
            a = r["面积"]
            incoming = sum(l["向"] == "进" for l in q["过界带"])
            sinks = sum(n * len(ins) for _, n, ins, _, _ in roles(q)) + len(
                demand_rows(q.get("核心", {}).get("收货", []))
            )
            machines = sum(q["规格"].values())
            threshold = max_descendant(q, settings)
            poles = 4 * max(
                (machines + threshold - 1) // threshold, int(bool(q.get("成品箱")))
            )
            belts = incoming + (max(0, sinks - incoming) + 1) // 2
            a["桩格下界"] = poles
            a["运输格下界"] = belts
            a["按计数剩余上界"] = (
                a["框面积"] - a["机身"] - a["固定及预留"] - a["成品箱"] - poles - belts
            )
            if a["空格"] is not None:
                assert (
                    a["桩"] >= poles
                    and a["带桥"] >= belts
                    and a["空格"] <= a["按计数剩余上界"]
                )
            rounds[idx]["结果"].append(r)
            stats["子题处理"] += 1
            if e["状态"] == "摆出" and e["范围"] == "拼接":
                stats["子块拼接过零步"] += 1
            if e["层"] == 0 and e["状态"] == "没结论":
                root_unknown[str(e["依据"])] += 1
        elif typ == "轮完":
            rec = rounds[idx]
            rec["回话"] = e["新增回话"]
            rec["本轮秒"] = e["耗秒"]
            rec["累计秒"] = e["墙钟秒"]
            parent = read(work / "节点" / str(node) / "父题.json")
            for cut in e["新增回话"]:
                scopes[cut["类别"] + "/" + cut["范围"]] += 1
                if "题" in cut:
                    cut["局部格位组合上界"] = variants(cut["题"])
                    if getattr(settings, "slots", "packed") == "packed":
                        cut["本轮各段紧排起点组合上界"] = packed_starts(
                            parent, rec["子题"], cut["序"], cut["题"]
                        )
                else:
                    cut["局部格位组合上界"] = 1
            if e["层"] == 0:
                roots.append(rec)
        elif typ == "先摆后连":
            quick_calls.append(e)
            stats["快速证明/" + e["基线结论"]] += 1
        elif typ == "快证缓存":
            stats["快证缓存"] += 1
        elif typ == "快证程序错误":
            stats["快证程序错误"] += 1
        elif typ == "起手提示":
            stats["已采用搜索提示" if e["采用"] else "未采用搜索提示"] += 1
        elif typ in ("拼接拒绝", "拼接错误"):
            stats[typ] += 1
        elif typ == "归档硬证":
            stats["归档硬证复用"] += 1
        elif typ == "中间层缓存":
            stats["中间层缓存"] += 1
        elif typ == "机身检查":
            stats["机身" + e["状态"]] += 1
        elif typ == "撤回":
            stats["撤回次数"] += 1
        elif typ == "试箱补验":
            stats["试箱补验通过" if e["补验通过"] else "试箱补验未过"] += 1

    def measured(rec):
        parts = []
        for row in rec["结果"]:
            if row["状态"] == "摆出":
                parts.append(row["面积"])
            elif row["子节点"] in latest:
                parts.extend(measured(rounds[latest[row["子节点"]]]))
        return parts

    for rec in roots:
        parts = measured(rec)
        area = {
            k: sum(a[k] for a in parts)
            for k in ("框面积", "机身", "带桥", "桩", "空格", "固定及预留", "成品箱")
        }
        counts = Counter(r["状态"] for r in rec["结果"])
        during = [c for c in calls if rec["提案秒"] <= c["墙钟秒"] <= rec["累计秒"]]
        descendant_cuts = Counter(
            c["类别"]
            for v in rounds.values()
            if rec["提案秒"] <= v.get("累计秒", -1) <= rec["累计秒"]
            for c in v["回话"]
        )
        summary.append(
            dict(
                轮=rec["轮"],
                累计秒=rec["累计秒"],
                子块数=len(rec["子题"]),
                结果=counts,
                实测面积=area,
                按计数剩余上界=sum(r["面积"]["按计数剩余上界"] for r in rec["结果"]),
                全父框已实测=area["框面积"] == rec["框"][2] * rec["框"][3],
                根回话=Counter(c["类别"] + "/" + c["范围"] for c in rec["回话"]),
                各层回话=descendant_cuts,
                精确调用=sum(not c["缓存"] for c in during),
                快证调用=sum(
                    rec["提案秒"] <= c["墙钟秒"] <= rec["累计秒"] for c in quick_calls
                ),
                缓存=sum(c["缓存"] for c in during),
            )
        )
    allrows = []
    unfinished = []
    for (parent, num), rec in rounds.items():
        if "回话" in rec:
            allrows.append(dict(节点=parent, **rec))
        else:
            returned = {v["序"] for v in rec["结果"]}
            unfinished.append(
                dict(
                    节点=parent,
                    **rec,
                    未返回序号=[
                        i for i in range(len(rec["子题"])) if i not in returned
                    ],
                )
            )
    stats["快证调用"] = len(quick_calls)
    stats["已验覆盖"] = checks
    stats["根轮"] = len(roots)
    stats["精确合同数"] = len({c["题号"] for c in calls})
    stats["完成分法"] = len(allrows)
    coverage = tally_cuts(allrows)
    return (
        dict(
            批次=work.name,
            汇总=stats,
            精确阶段=stages,
            放格到定格=transitions,
            按内容分层=decisions,
            各类精确结果=outcomes,
            根子块未定原因=root_unknown,
            回话=scopes,
            割的实测覆盖=coverage,
            未完轮=unfinished,
            根轮=summary,
            结论=read(work / "结果.json") if (work / "结果.json").exists() else None,
        ),
        allrows,
    )


def readable(work, stats, rows):
    summary = {r["轮"]: r for r in stats["根轮"]}
    with (work / "根层逐轮.md").open("w") as f:
        f.write(
            "# 根层逐轮账\n\n尺寸和坐标以格计。各边依次写进线数/出线数。空格只计取得完整见证的区域。\n"
        )
        for row in (r for r in rows if r["层"] == 0):
            n = row["轮"]
            s = summary[n]
            area = s["实测面积"]
            f.write(
                f'\n## 第 {n} 轮\n\n本轮 {row["本轮秒"]:.1f} 秒，精确调用 {s["精确调用"]} 次，缓存 {s["缓存"]} 次。'
            )
            if area["框面积"]:
                f.write(
                    f'已验 {area["框面积"]} 格中，机身 {area["机身"]}，带桥 {area["带桥"]}，桩 {area["桩"]}，固定、成品箱和预留 {area["固定及预留"]+area["成品箱"]}，空格 {area["空格"]}。\n'
                )
            else:
                f.write("本轮没有可计量的已验区域。\n")
            f.write(
                "\n| 子块 | x,y | 宽×高 | 台 | 上 | 右 | 下 | 左 | 结果 | 秒 | 机身 | 带桥 | 桩 | 空 |\n"
                "|---:|---|---|---:|---|---|---|---|---|---:|---:|---:|---:|---:|\n"
            )
            for i, (q, v) in enumerate(zip(row["子题"], row["结果"])):
                x, y, w, h = q["框"]
                c = Counter((r["边"], r["向"]) for r in q["过界带"])
                sides = "|".join(f'{c[s,"进"]}/{c[s,"出"]}' for s in SIDES)
                cells = "|".join(
                    str(v["面积"][k]) if v["面积"][k] is not None else "—"
                    for k in ("机身", "带桥", "桩", "空格")
                )
                f.write(
                    f'|{i}|{x},{y}|{w}×{h}|{sum(q["规格"].values())}|{sides}|{v["状态"]}（{v["范围"]}）|{v["耗秒"]:.2f}|{cells}|\n'
                )
            for c in row["回话"]:
                packed = (
                    f'，固定本轮分段带数后有至多 {c["本轮各段紧排起点组合上界"]} 组紧排起点'
                    if "本轮各段紧排起点组合上界" in c
                    else ""
                )
                f.write(
                    f'\n- 子块 {c.get("序","全体")}，{c["类别"]}，{c["范围"]}。该合同的局部格位组合上界 {c["局部格位组合上界"]}{packed}，整批已出提案中命中 {c["命中已出整张提案"]} 张。'
                )
            f.write("\n")


def save_audit(work):
    stats, rows = inspect(work)
    output(work / "核账.json", stats)
    readable(work, stats, rows)
    with (work / "逐轮明细.jsonl").open("w") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    return stats


def batch(root):
    totals = Counter()
    cuts = Counter()
    entries = []
    running = []
    for p in sorted(root.rglob("参数.json")):
        work = p.parent
        if not (work / "逐轮.jsonl").exists():
            continue
        label = str(work.relative_to(root))
        if not (work / "结果.json").exists():
            running.append(label)
            continue
        stats = save_audit(work)
        count = stats["汇总"]
        cuts.update(stats["回话"])
        for field in (
            "根轮",
            "已验覆盖",
            "完成分法",
            "快证调用",
            "快证缓存",
            "子题处理",
            "精确求解",
            "缓存",
            "中间层缓存",
            "撤回次数",
        ):
            totals[field] += count.get(field, 0)
        r = stats["结论"]
        entries.append(
            dict(
                批次=label,
                根轮=count["根轮"],
                子题处理=count.get("子题处理", 0),
                精确求解=count.get("精确求解", 0),
                缓存=count.get("缓存", 0) + count.get("中间层缓存", 0),
                状态=r["状态"],
                依据=r["依据"],
                未完轮数=len(stats["未完轮"]),
                墙钟秒=r["墙钟秒"],
            )
        )
    result = dict(小计=totals, 回话=cuts, 已结束批次=entries, 未结束=running)
    output(root / "实验总账.json", result)
    with (root / "实验总账.md").open("w") as f:
        f.write(
            "# 实验总账\n\n每一行链接到该批根层逐子块账。原始证据和各递归层明细同目录保存。\n\n"
            "| 批次 | 完成根轮 | 子块返回 | 精确调用 | 缓存 | 墙钟秒 | 根结果 |\n"
            "|---|---:|---:|---:|---:|---:|---|\n"
        )
        for r in entries:
            name = r["批次"]
            f.write(
                f'|[{name}](<{name}/根层逐轮.md>)|{r["根轮"]}|{r["子题处理"]}|{r["精确求解"]}|{r["缓存"]}|{r["墙钟秒"]:.1f}|{r["状态"]}|\n'
            )
        if running:
            f.write("\n仍在运行的批次有 " + "、".join(running) + "。\n")
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    ap.add_argument(
        "--batch", action="store_true", help="核对运行根下所有已结束的真实批次"
    )
    a = ap.parse_args()
    work = external_work(a.work)
    stats = batch(work) if a.batch else save_audit(work)
    print(json.dumps(stats, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
