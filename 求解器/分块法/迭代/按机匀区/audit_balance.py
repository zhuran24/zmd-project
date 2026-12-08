"""独立进程从四档冻结现场重查全部正例、图面、割源和单核冷证。"""

from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from statistics import mean
import argparse
import json
import os

from common_u import HERE, RUN, digest, output, read, count, OK, area_account, body_area, wall_cells, real_neighbours, pole_coords
from audit_pretable import database, cold_leaves, macro_audit, require
from audit_unshackled import check_map, validate_split, signature
from report_u import entries, ranking, state_total
from gate import archived_rules, historical, positives, test
from library import covers, variants, matches, profile
from pretable import table
from screens import free_pack
from split_u import frontier_clauses, leaf_kind, base_count, fixtures, contains, LEAF_BODY_CAP
from balance import empty_cells
from wall import bare_table, hits, strips
from wiring import transit
from contracts import shape_counts


def check_strips():
    from common_u import cp, solve
    from time import monotonic
    checked = Counter()
    # 3*n >= length-1 permits either tiling the side or leaving one unit gap.
    # Enumerate every position of that gap, including the two ends.
    for length in range(3, 71):
        n, spare = divmod(length, 3)
        if spare > 1:
            continue
        for gap in range(n+1 if spare else 1):
            starts = [3*j + (spare if j >= gap else 0) for j in range(n)]
            m = cp.CpModel()
            start = m.new_int_var(0, length - 3, "三格投影起点")
            for t in starts:
                m.add_forbidden_assignments([start], [[a] for a in range(t-1,t+2)
                                                       if 0 <= a <= length-3])
            st = solve(m, monotonic()+1, workers=1, first=True)[1]
            require(st in OK or st == "INFEASIBLE", "边条证否未决")
            for side in ("左", "下"):
                box = [0, 0, 10, length] if side == "左" else [0, 60, length, 10]
                q = dict(框=box, 墙口=[dict(边=side, 起=t, 数=1, 矿="源矿") for t in starts])
                require(any(strips(q)) == (st == "INFEASIBLE"), "墙边缩域与独立格位模型不同")
                checked[st] += 1
    return checked


def check_geometry(folder):
    from numpy import indices, array_equal
    for name in ("裸机身包络.json", "混装包络证明.json"):
        require(read(folder / name) == read(RUN / name), "运行表与快照不同")
    frozen = RUN.with_name("分块迭代-预表合拢") / "四档定稿"
    require(read(folder / "混装包络证明.json") == read(frozen / "混装包络证明.json"),
            "混装表与归档冷核快照不同")
    summary = {"贴墙边条": check_strips()}
    widths, heights = indices((70, 70)) + 1
    for amount, rows in ((1, {s: r["impossible"] for s,r in table().items()}),
                         (2, bare_table())):
        clauses = frontier_clauses((6,6,6), amount)
        cold = {}
        for sh, bounds in rows.items():
            expected = widths < 0
            actual = widths < 0
            for w, h in bounds:
                expected |= (widths <= w) & (heights <= h)
                if amount == 2 and w <= h:
                    for sec in (1, 10, 60):
                        st = free_pack(w, h, sh, seconds=sec)
                        if st != "UNKNOWN":
                            break
                    require(st == "INFEASIBLE", (sh, w, h, st))
                    cold[str((sh,w,h))] = st
            for sub, W, H in clauses:
                if all(n >= a for n, a in zip(sh, sub)):
                    actual |= (widths <= W) & (heights <= H)
            require(array_equal(expected, actual), "二级编译子句与前沿不等价")
        summary[amount] = dict(inventories=len(rows), domain=len(rows)*70*70,
                               clauses=len(clauses), cold=cold)
    output(folder / "包络冷核.json", summary)


def check_sources(folder, db):
    @lru_cache(None)
    def attempts(region):
        return {r["turn"]: r for r in entries(region / "内循环.jsonl")}

    levels = Counter()
    for key, (rule, ev, src) in db.items():
        loc = RUN / src["path"]
        i = src["i"]
        row = attempts(loc.parent)[int(loc.name[1:])]
        plan = read(loc / "分法.json")
        level = rule["level"]
        require(all(e.get("mode") not in ("摆块","fixed_poses") for e in ev), "受限机位或启发式问进入永久割")
        require(src["engine"] == "CP-SAT" and key == digest(rule)
                and src["q"] == plan["blocks"][i] and src["segments"] == plan["segments"][i]
                and key in row["cuts"] and covers(rule, src["q"]), "叶割源合同不符")
        if level <= 2:
            require(row["screens"][i][level-1] == "INFEASIBLE", "原快筛缺严格证否")
            size = [rule["w"] or 70, rule["h"] or 70]
            require(any(e.get("size") == size and e["status"] == "INFEASIBLE"
                        and (level == 1 or e["loads"] == rule["loads"]) for e in ev),
                    "实际发布尺寸或负荷缺证据")
        else:
            asked = next(c["asked"] for c in row["checks"] if c["i"] == i)
            for mode in ("self", "outside", f"L{level}"):
                require(any(e in asked and e.get("mode") == mode and e["status"] == "INFEASIBLE"
                            for e in ev), f"割源缺少 {mode} 严格证否")
            require(not any(e.get("mode") == "摆块" for e in ev), "割证据混入快搜")
        levels[level] += 1
    nmacro = 0
    for f in folder.glob("*/永久大区割.jsonl"):
        for row in entries(f):
            nmacro += 1
            c = row["cut"]
            require(c["engine"] == "CP-SAT", "大区割来源不符")
            if c["kind"] == "pack":
                rule = c["rule"]
                require(any(e.get("size") == [rule["w"] or 70, rule["h"] or 70]
                            and e["status"] == "INFEASIBLE" for e in c["evidence"]), "裸装证据缺失")
                continue
            for e in c["evidence"].values():
                region = f.parent / f'轮{row["turn"]:04}' / f'区{c["i"]}'
                if e.get("phase") == "A":
                    outer = next(r for r in entries(f.parent/"外循环.jsonl") if r["turn"] == row["turn"])
                    require(e == outer["phase_a"][c["i"]]["proof"][f'{e["m"]}/{e["method"]}']
                            and e["status"] == "INFEASIBLE" and e["engine"] == "CP-SAT",
                            "快检拓扑割缺无条件证否")
                    continue
                r = attempts(region)[e["turn"]]
                require(e["engine"] == "CP-SAT" and r["positive"] == e["positive"] == "INFEASIBLE"
                        and r["relaxed"] == e["status"] == "INFEASIBLE" and r["clean_floor_zero"] and e["ids"] == r["installed"]
                        and e["method"] == r["method"] and e["m"] == r["m"], "大区割引用了条件证明")
    return dict(leaf=len(db), levels=levels, macro=nmacro, heuristic=0)


def audit_case(case):
    settings = read(case / "参数.json")
    require(settings["workers"] == len(settings["cpus"]) == 3
            and settings["memory_max"] == 6 * 1024**3, "资源分配异常")
    frozen = []
    for name, checksum in settings["sources"].items():
        archived = HERE/"复核"/"定稿源码"/name
        if name == "physical_u.py" and archived.is_file() and digest(archived.read_text()) == checksum:
            frozen.append(name)
        else:
            require(digest((HERE/name).read_text()) == checksum, ("求解源码指纹不合",name))
    outer = entries(case / "外循环.jsonl")
    plans = [r for r in outer if "cross_macro" in r and not r.get("repeated")]
    start_width = 70 if "核心" in settings["题目"] else 36
    full = [r for r in plans if r["width"] == start_width and all(r["states"])]
    best = max(full, key=ranking, default=None)
    evaluated = set()
    for r in plans:
        if r["baseline"]:
            plan = read(case / f'轮{r["turn"]:04}' / "一级.json")
            signature = digest([plan["blocks"], plan["segments"]])
            require(signature not in evaluated, "同一一级分法重复覆盖")
            evaluated.add(signature)
        require(r["phase_a_seconds"] < 4 and r["avoid_size"] <= 6,
                ("快检或一级轮换超限", case.name, r["turn"]))
        require(r["upper"].get("retry",0) <= 2, "超出两次重试")
        if not r["baseline"] and r.get("failed") and not r.get("final_join"):
            idx = r["failed"][0]
            require(all(r["states"][i] is None for i in r["order"][r["order"].index(idx)+1:]),
                    "攻坚失败后仍运行后续大区")
    metrics = Counter()
    stages = Counter()
    adopted = defaultdict(list)
    split_times = []

    def requests(asks):
        for a in asks:
            mode, st = a["mode"], a["status"]
            stages[f"{mode}/{st}"] += 1
            if mode == "self" and a.get("initial"):
                metrics["暖启动/" + a["initial"]] += 1
            if (mode,st) == ("摆块","验通") or a.get("accepted"):
                adopted[mode].append(a["seconds"])

    for top in case.glob("轮*/一级.json"):
        parent = read(top)
        root = parent["parent"]
        validate_split(root, [], parent)
        for q in parent["blocks"]:
            require(100*empty_cells(q) >= (84*empty_cells(root)//count(root))*count(q),
                    "一级每机净空不足")
            require(all(contains(q["框"], hull) for _,_,hull in fixtures(q)), "固定设施保护包络越区")
        for j in top.parent.glob("区*/内循环.jsonl"):
            i = int(j.parent.name[1:])
            history = []
            inner = entries(j)
            require(len(inner) <= 24, "单区内轮超限")
            for row in inner:
                split_times.append(row["seconds"])
                metrics["二级"] += 1
                metrics["二级未决"] += row["status"] == "UNKNOWN"
                require(row["local_rules"] == history[-8:] and row["conditional"] == len(history[-8:]),
                        "临时规避滚动窗口不同")
                require(not row["retained"] or row["local_rules"], "保留叶缺规避")
                history.extend(row["added_conditions"])
                retry = row["quick"] in ("INFEASIBLE", "UNKNOWN")
                require(retry == (row["positive"] is not None), "正净余回退不合")
                require((row["relaxed"] is not None) ==
                        (row["positive"] == "INFEASIBLE" and not row["conditional"] and not row["retained"]), "零底线回退不合")
                if retry:
                    metrics["正净余补问"] += 1
                    metrics["未决转正净余可行"] += row["quick"] == "UNKNOWN" and row["positive"] in OK
                metrics["零底线问"] += row["relaxed"] is not None
                if "checks" not in row:
                    continue
                plan = read(j.parent / f'内{row["turn"]:02}' / "分法.json")
                for rule in row["added_conditions"]:
                    idx = rule["i"]
                    check = next(c for c in row["checks"] if c["i"] == idx)
                    require(not check["passed"] and rule["turn"] == row["turn"]
                            and rule["mode"] == "self" and rule["status"] == "UNKNOWN"
                            and any(a["mode"] == "self" and a["status"] == "UNKNOWN"
                                    for a in check["asked"])
                            and plan["blocks"][idx] == rule["q"]
                            and plan["segments"][idx] == rule["segments"]
                            and plan["raw"][idx] == rule["raw"]
                            and plan["topology"] == rule["topology"]
                            and plan["knives"] == rule["knives"], "临时记录缺原 CP 问")
                validate_split(parent["blocks"][i], parent["segments"][i], plan, 7)
                metrics["分法"] += 1
                qparent = parent["blocks"][i]
                m = row["m"]
                require(base_count(qparent) <= m <= base_count(qparent) + (count(qparent)>=12), "叶数越域")
                require(m == len(plan["blocks"]) == len(plan["knives"]) + 1, "叶数或刀数不符")
                for q in plan["blocks"]:
                    kind = leaf_kind(q)
                    require(body_area(q) <= LEAF_BODY_CAP, "选案叶机身超限")
                    require(all(contains(q["框"], hull) for _,_,hull in fixtures(q)), "叶设施包络越界")
                    if row["quick"] in OK:
                        per_machine = 84*empty_cells(qparent)//(100*count(qparent))
                        require(empty_cells(q) - sum(r["向"]=="进" for r in q["过界带"])
                                >= per_machine*count(q), "二级健康段每机净余不足")
                    if kind in ("核心", "制造"):
                        w, h = q["框"][2:]
                        slack = (w*h - body_area(q) - area_account(q)["固定及预留"]
                                 - wall_cells(q) - len(q["过界带"]))
                        require(slack >= 1 and 100*slack >= plan["floor"]*w*h, "交付制造叶净余不符")
                    require(hits(q) is None, "交付叶违反有效宽高")
                if any("INFEASIBLE" in v for v in row["screens"]) or row["live_hits"]:
                    require(not row["checks"], "证否快筛后仍有叶调用")
                for c in row["checks"]:
                    asks = c["asked"]
                    requests(asks)
                    modes = [a["mode"] for a in asks]
                    if "L3" in modes or "L4" in modes:
                        require(not plan["blocks"][c["i"]]["过界带"] or "L3" in modes,
                                "漏问 L3")
                    if "L3" in modes and transit(plan["blocks"][c["i"]]) == 0:
                        metrics["无中转L3问"] += 1
                if row["join"] is not None:
                    metrics["对口"] += 1
                    for note in row["join"]:
                        if isinstance(note, dict):
                            requests(note["st"])
    for row in outer:
        for note in row.get("final_join", []):
            if isinstance(note, dict):
                for item in note["notes"]:
                    if isinstance(item, dict):
                        requests(item["st"])
    return dict(frozen_sources=frozen, full_turns=len(full), max_phase_a=max((r["phase_a_seconds"] for r in plans),default=0),
                selected=dict(turn=best["turn"], **state_total(best)) if best else None,
                turns=len(outer), elapsed=sum(r["seconds"] for r in outer),
                columns=read(case / "结果.json"),
                split_mean=mean(split_times) if split_times else None, counts=metrics,
                stages=stages, sources=settings["sources"], cpus=settings["cpus"],
                accepted={m:dict(n=len(v), seconds=sum(v), mean=mean(v)) for m,v in adopted.items()})


def audit_maps(folder):
    proofs = []
    supply, loans = defaultdict(list), []
    engine_contracts = defaultdict(set)
    for name in ("sealed.json", "封口.json"):
        for path in sorted(folder.rglob(name)):
            q, seen, info = check_map(path)
            proofs.append(info)
            if name == "sealed.json":
                source = path.with_name("来源.json")
                if source.exists():
                    rec = read(source)
                    engine_contracts[rec["mode"]].add(digest(q))
                for p in pole_coords(seen):
                    supply[p].append((path, q["框"]))
                for p in seen.get("现有桩", []):
                    loans.append((path, q["框"], tuple(p)))
    for path, box, p in loans:
        region_turn = next((d for d in path.parents if d.name.startswith("内")
                            and d.name[1:].isdigit()), None)
        if region_turn:
            roots = [region_turn]
        else:
            rd = next(d for d in path.parents if d.name.startswith("轮") and d.name[1:].isdigit())
            outer = next(r for r in entries(rd.parent / "外循环.jsonl") if r["turn"] == int(rd.name[1:]))
            roots = [rd / "合拢", *(RUN / v["path"] for v in outer["states"] if v)]
        require(any(any(owner.is_relative_to(r) for r in roots) and real_neighbours(box, frame)
                    for owner, frame in supply[p]), "借桩缺同轮相邻实物供方")
    paths = {(RUN / p["path"]).parent for p in proofs}
    require(paths == {f.parent for f in folder.rglob("见证.json")}, "有图漏验或缺见证")
    for f in folder.glob("*/轮*/区*/平移/分法.json"):
        parent = read(f.parents[2]/"一级.json")
        i = int(f.parents[1].name[1:])
        plan = read(f)
        validate_split(parent["blocks"][i], parent["segments"][i], plan, 7)
        for child in plan["blocks"]:
            leaf_kind(child)
            require(body_area(child) <= LEAF_BODY_CAP and
                    all(contains(child["框"],hull) for _,_,hull in fixtures(child)), "复用大区的制造叶或设施超限")
        seen = read(f.parent/"定稿叶.json")
        require(len(seen) == len(plan["blocks"]) and all(v == read(f.parent/f"叶{j}"/"见证.json")
                for j,v in enumerate(seen)), "平移定稿叶与重封图不合")
    output(folder / "验图.json", proofs)
    output(folder / "引擎正例合同.json", {m:sorted(v) for m,v in engine_contracts.items()})
    kinds = Counter()
    for row in proofs:
        p = Path(row["path"])
        kind = ("叶" if p.name == "sealed.json" else "缩框" if "缩框" in p.parts
                else "整图" if "全厂" in p.parts else "大区")
        kinds[kind] += 1
    for f in folder.glob("*/结果.json"):
        result = read(f)
        require(result["minimum"] == min(result["successes"], key=lambda p:p["area"], default=None),
                "最小整图记账不合")
        for entry in result["successes"]:
            d = RUN / entry["path"]
            q = read(d / "合同.json")
            require(d in paths and q["规格"] == read(f.with_name("参数.json"))["题目"]["规格"]
                    and q["框"][2:] == [entry["width"],entry["height"]], "整图缺证")
            if "核心" in q:
                require((d / "满仓恢复.json").is_file(), "整厂缺动态终审")
            elif entry["width"] > 29:
                require(any(r["width"] == entry["width"]-1 for r in entries(f.with_name("缩框.jsonl"))),
                        "下一列缺挤框记录")
    return kinds


def cached_contracts(folder):
    import sqlite3
    import zlib
    rows = {}
    with sqlite3.connect(f"file:{folder/'叶见证.sqlite'}?mode=ro", uri=True) as conn:
        for (blob,) in conn.execute("SELECT payload FROM witnesses"):
            q, _, _, _ = json.loads(zlib.decompress(blob))
            rows[digest(q)] = q
    return rows


def wall_model_replay(truth):
    from types import SimpleNamespace
    from time import monotonic
    from common_u import cp, solve, walls
    from split_u import LeafAllocation
    statuses = Counter()
    for key, q in truth.items():
        x, y, w, h = q["框"]
        a = object.__new__(LeafAllocation)
        a.p, a.ox, a.oy = q, x, y
        a.m = cp.CpModel()
        a.layout = SimpleNamespace(w=w, h=h)
        a.g = SimpleNamespace(bounds=[(0,0,w,h)])
        a.width, a.height = [a.var(w,w)], [a.var(h,h)]
        a.shape = [[a.var(n,n) for n in shape_counts(q)]]
        a.thresholds = {}
        a.wallcounts = [[1 for _ in walls(q)]]
        a.fit_walls()
        _, st = solve(a.m, monotonic()+3, workers=1, first=True)
        require(st in OK, ("正例二级墙边子模型未通过", key, st))
        statuses[st] += 1
    return statuses


def historical_cut_hits(truth):
    # Include the point cuts of the earlier generation and all historical macro guards.
    signatures = {signature(q) for q in truth.values()}
    points = set()
    macros = {}
    for gen in ("松绑两级", "消融宽割", "预表合拢", "双引擎合拢", "逐区合拢"):
        root = RUN.with_name("分块迭代-" + gen)
        for f in root.rglob("永久叶割.jsonl"):
            for e in entries(f):
                points.add(signature(e["rule"]["q"]))
        for f in root.rglob("永久大区割.jsonl"):
            for e in entries(f):
                c = e["cut"]
                macros[digest(c)] = c
    require(not signatures.intersection(points), "正例命中归档单点叶割")
    profiles = [profile(q) for q in truth.values()]
    for c in macros.values():
        if c["kind"] != "pack":
            require(signature(c["q"]) not in signatures, "归档大区合同命中正例")
        else:
            rule = c["rule"]
            for p in profiles:
                attrs = p if any(rule["fixture"].values()) else dict(p, fixture=rule["fixture"])
                require(not any(matches(r, attrs) for r in variants(rule)), "归档大区装箱割命中正例")
    return dict(point=len(points), macro=len(macros))


def audit(batch):
    if Path(batch).name != batch or batch in ("", ".", ".."):
        raise ValueError("批次名须为一层")
    folder = RUN / batch
    require(len(os.sched_getaffinity(0)) == 1, "冷核须在一席运行")
    cases = {k:audit_case(folder/k) for k in ("44-2", "44-3", "219-6", "219-8")}
    require(len({digest(v["sources"]) for v in cases.values()}) == 1, "四案策略指纹不一致")
    require(len(set.union(*(set(v["cpus"]) for v in cases.values()))) == 12, "四案席位交叠")
    require(len({read(folder/k/"参数.json")["cgroup"] for k in cases}) == 4,
            "四案未各自进入独立资源域")
    output(folder / "逐档汇总.json", cases)
    db = database(folder)
    sources = check_sources(folder, db)
    maps = audit_maps(folder)
    print("全部封口与拼图通过", maps, flush=True)
    old, new = historical(), positives(folder)
    frozen_truth = {digest(q) for q in read(RUN / "门槛正例.json")}
    require(len(old) == 1728 and frozen_truth == set(old) and read(folder / "快筛门槛.json")["n"] == len(old),
            "历史合同与入场门禁不同")
    cached = cached_contracts(folder)
    require(set(cached) <= set(new), "新正例缓存有未落盘复验的合同")
    for gen in ("松绑两级", "消融宽割", "预表合拢", "双引擎合拢", "逐区合拢"):
        for path in RUN.with_name("分块迭代-" + gen).glob("四档定稿/叶见证.sqlite" if gen == "双引擎合拢" else "正式四档/叶见证.sqlite" if gen == "逐区合拢" else "*/叶见证.sqlite"):
            require(set(cached_contracts(path.parent)) <= set(old), "归档正例缓存有未入门禁合同")
    all_rules = archived_rules()
    all_rules.update((k,v[0]) for k,v in db.items())
    extra = positives(RUN/"归档回归")
    extra_maps = [check_map(f)[2] for name in ("sealed.json","封口.json")
                  for f in sorted((RUN/"归档回归").rglob(name))]
    output(folder/"归档回归验图.json",extra_maps)
    gate = dict(old=test(old, all_rules.values()), new=test(new, all_rules.values()),
                regression=test(extra,all_rules.values()),
                union=len(old | new), including_regressions=len(old | new | extra), archive=historical_cut_hits(old | new | extra),
                wall_model=wall_model_replay(old | new | extra))
    output(folder / "正例复核.json", gate)
    require(not gate["old"]["failures"] and not gate["new"]["failures"] and not gate["regression"]["failures"], "正例误杀")
    check_geometry(folder)
    from pretable import blocked
    diagnostic = Counter()
    for rule, evidence, src in database(RUN.with_name("分块迭代-消融宽割") / "四档同口径").values():
        q = src["q"]
        if rule["level"] == 1 or rule["level"] == 2 and not any(rule["loads"]):
            if not blocked(shape_counts(q), *q["框"][2:]):
                diagnostic["旧表余项"] += 1
                if q.get("墙口"):
                    diagnostic["含墙口"] += 1
                    reason = hits(q)
                    if reason:
                        diagnostic["缩墙命中"] += 1
    output(folder / "旧死框回放.json", diagnostic)
    # A guard already published by a predecessor, including a rotated
    # equivalent, does not count towards the 25 newly discovered guards.
    archived = {min(digest(v) for v in variants(r)) for r in archived_rules().values()}
    novel = {key: row for key, row in db.items()
             if min(digest(v) for v in variants(row[0])) not in archived}
    samples = cold_leaves(folder, novel)
    # The online stage explicitly fixes floor == 0 as well as giving floor
    # the singleton domain [0,0]. Reproduce that row in the cold model.
    import audit_pretable
    from split_u import LeafAllocation
    from unittest.mock import patch
    def cold_allocation(*args):
        model = LeafAllocation(*args)
        model.m.add(model.floor == 0)
        return model
    with patch.object(audit_pretable, "LeafAllocation", cold_allocation):
        macro = macro_audit(folder, db, old | new | extra)
    ok_sample = sum(all(r[t][-1]["status"] == "INFEASIBLE" for t in ("guard","outside","free"))
                    for r in samples)
    ok_macro = sum(not r["positive_hits"] and all(v[-1]["status"] == "INFEASIBLE"
                   for v in r["tests"].values()) for r in macro)
    result = dict(maps=maps, sources=sources, novel=len(novel), sample=len(samples), cold=ok_sample,
                  macro=len(macro), macro_pass=ok_macro, positives=gate,
                  workers=1, seats=12)
    output(folder / "独立复核.json", result)
    require(ok_sample == len(samples) >= 25, "叶割冷证数量或结果不合")
    require(ok_macro == len(macro) == sources["macro"], "大区冷证数量或结果不合")
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("batch")
    audit(parser.parse_args().batch)
