"""独立复拼采用图，核对搜索闭环及叶表证明。"""

import argparse
from collections import Counter, defaultdict, deque
from hashlib import sha256
import os
from pathlib import Path
import sys
from unittest.mock import patch
from uuid import uuid4

import shared

# 旧独立复拼模块会调整模块查找次序，不能盖过本轮的统一挤压模块。
_search_path = sys.path[:]
try:
    import audit2d as prior
finally:
    sys.path[:] = _search_path

from common import SIM, SIDES, edge, rect_cells, step
from contracts import SIZES, SPECS, cases, normalized
from fit import good_segments
from grouping import NAMES
from leaf import run as cold_leaf, translate
from model import cp
from plans import cuts, owners, segments
from problem import geometry as fixtures
from shared import key, lines, model_key, output, read

need, enclosed = prior.need, prior.enclosed
SEARCH_ADOPTIONS = {"首拼", "更优拼图", "快速挤接受"}
ADOPTIONS = SEARCH_ADOPTIONS | {"终局挤接受", "终图"}
STAGE_FILES = {"分法.json", "叶见证.json", "施工.json", "封口.json", "零步.json"}
EXECUTED_FILES = {
    "driver.py",
    "leaf_table.py",
    "native_leaf.py",
    "shapes.py",
    "press.py",
    "join.py",
    "shared.py",
    "运行",
}
CASES = {"18甲", "24甲", "44甲", "44甲细", "44丁"}


def rectangle_area(frame):
    need(
        len(frame) == 4
        and all(isinstance(i, int) for i in frame)
        and min(frame[2:]) > 0,
        "父框须为整数正矩形",
    )
    return frame[2] * frame[3]


def adopted_folders(case, adopted):
    """独立搜索正式封口的实物目录，再与采用账对账。"""
    found = {
        path.parent.resolve()
        for path in case.rglob("叶见证.json")
        if all((path.parent / name).is_file() for name in STAGE_FILES)
    }
    listed = [enclosed(case, r["目录"]) for r in adopted]
    need(len(set(listed)) == len(listed), "采用账重复登记同一目录")
    for path in found:
        need(path.is_relative_to(case.resolve()), "实物目录超出案例")
    missing = sorted(str(d.relative_to(case)) for d in found - set(listed))
    ghost = sorted(str(d.relative_to(case)) for d in set(listed) - found)
    need(
        not missing and not ghost, f"正式图与采用账不合（漏记 {missing}，缺图 {ghost}）"
    )
    return listed


def upper_bounds(adopted, rounds, stop, best):
    """根据采用顺序重建上界；终图是对最终施工的再次封口。"""
    limit, first_round, order = None, None, -1
    by_round = defaultdict(list)
    terminal = False
    for r in adopted:
        role, area, i = r["阶段"], r["面积"], r["轮"]
        need(
            role in ADOPTIONS and area == rectangle_area(r["父框"]),
            "采用记录的角色或父框面积不合",
        )
        need(
            isinstance(i, int) and order <= i and not terminal,
            "采用轮次颠倒或终图后仍有采用",
        )
        need(r["原上界"] == limit, "采用记录的旧上界与历史不合")
        order = i
        if role == "终图":
            need(area == limit, "终图面积与最终上界不符")
            terminal = True
            continue
        need(limit is None or area < limit, "已验上界必须严格降低")
        if limit is None:
            need(role == "首拼", "首张采用实物未记为首拼")
            first_round = i
        else:
            need(role != "首拼", "出现重复首拼")
        limit = area
        if role in SEARCH_ADOPTIONS:
            by_round[i].append(r)
        else:
            need(i >= len(rounds), "终局挤影响了搜索轮的上界")

    bound = None
    for i, row in enumerate(rounds, 1):
        need(row["轮"] == i, "搜索轮编号未连续递增")
        area = rectangle_area(row["父框"])
        need(row["面积"] == area and row["入轮上界"] == bound, "搜索轮入轮框或上界不合")
        need(bound is None or area < bound, "首图后搜索了不小于真实上界的父框")
        entries = by_round.pop(i, [])
        need((row["状态"] == "整图通过") == bool(entries), "已拼轮和整图采用账不合")
        need(0 <= row["摆出叶数"] <= row["叶数"], "定段首阶段实数不合")
        if entries:
            first = entries[0]
            need(
                first["阶段"] in ("首拼", "更优拼图") and first["父框"] == row["父框"],
                "搜索成功实物与该轮父框不符",
            )
            need(
                all(r["阶段"] == "快速挤接受" for r in entries[1:]),
                "同一轮重复登记搜索成功",
            )
            need(row["摆出叶数"] == row["叶数"], "采用整图前没有取得全部定段叶")
            bound = entries[-1]["面积"]
        need(row["出轮上界"] == bound, "搜索轮出轮上界与正式图不符")
    need(
        not by_round and stop["轮数"] == len(rounds), "采用记录或停止记录有不存在的轮次"
    )
    need(
        stop["搜索后上界"] == bound and stop["最终面积"] == limit,
        "停止账的搜索或最终上界不合",
    )
    if adopted:
        final = adopted[-1]
        need(
            terminal
            and best is not None
            and all(best[k] == final[k] for k in ("目录", "父框", "面积")),
            "最佳.json 没有指向最终已验图",
        )
    else:
        need(best is None or best["面积"] in (0, None), "未拼成却报告了最佳实物")
    return dict(
        首拼轮=first_round,
        搜索轮=len(rounds),
        首拼后继续搜索轮=len(rounds) - first_round if first_round is not None else 0,
        上界轨迹=[r["面积"] for r in adopted if r["阶段"] != "终图"],
        最终面积=limit,
        搜索停止原因=stop["搜索停止原因"],
    )


def check_first_stage(row, plan, calls):
    first = {r["叶"]: r["结果"] for r in calls if r.get("用途") == "第一阶段"}
    rest = {f["叶"]: f["状态"] for f in row["失败"]}
    need(
        row["叶数"] == len(plan["叶"])
        and row["摆出叶数"] == sum(state == "摆出" for state in first.values())
        and len(rest) == len(row["失败"])
        and first.keys() | rest.keys() == plan["叶"].keys()
        and all(rest.get(k, "摆出") == first.get(k, "未问") for k in plan["叶"]),
        "第一阶段实际问叶和逐轮回话计数不合",
    )


def audit_samples(case, calls, notes, budget, carried=None):
    """逐笔核对预采样回话、原生时限及真实端口的新颖性。平移保留边内格号。"""
    events = [r for r in calls if r.get("用途") in {"对格采样", "挤压对格采样"}]
    batches = [r for r in notes if r.get("方法") == "紧叶采样"]
    if not batches and not events:
        return
    need(len(batches) == 1, "每次对格的紧叶采样必须单独归账")
    batch, = batches
    rows = batch["采样"]
    limit = batch["预算秒"]
    need(0 <= limit <= min(10, budget * 0.2) + 0.0002
         and sum(r["时限"] for r in rows) <= limit + 1e-7, "采样片超出对格预算")
    need(len(events) == len(rows), "对格采样明细与实问数不合")
    known = defaultdict(set)
    def pins(witness):
        return tuple(sorted(prior.slots(witness["实际格位"]).elements()))
    for k, witness in (carried or {}).items():
        known[k].add(pins(witness))
    for r in calls:
        if r.get("用途") in {"第一阶段", "挤压第一阶段"} and r["结果"] == "摆出":
            known[r["叶"]].add(pins(read(enclosed(case, r["记录"]) / "见证.json")))
    seeds = set()
    for r, event in zip(rows, events, strict=True):
        k, seed = r["叶"], r["种子"]
        folder = enclosed(case, event["记录"])
        origin = read(folder / "结果.json")
        need(k in batch["紧度序"][:4] and (k, seed) not in seeds
             and [k, r["结果"], r["记录"]] == [event["叶"], event["结果"], event["记录"]]
             and r["时限"] == origin["时限"] and seed == origin["种子"]
             and 0 < r["时限"] <= 1, "对格采样的叶、盐值、时限或原始回话不合")
        seeds.add((k, seed))
        need(r["新格组"] == (r["结果"] == "摆出"), "采样新格组与求解状态不合")
        if r["新格组"]:
            digits = pins(read(folder / "见证.json"))
            need(digits not in known[k], "对格采样重复了池中已有的端口格组")
            known[k].add(digits)


def inspect_case(batch, name, out):
    case = prior.case_folder(batch, name)
    group = read(case / "分组.json")
    n = sum(group["父"]["规格"].values())
    need(n in NAMES, "只复核本批标准题")
    original = dict(cases())[NAMES[n]]
    cap, units = prior.grouping(group, original, name)
    if name == "44甲细":
        need(len(group["成员"]) == 14, "44甲细归档分组须为十四叶")
    adopted = lines(case / "采用.jsonl")
    sources = adopted_folders(case, adopted)
    best_file = case / "最佳.json"
    rounds = lines(case / "逐轮.jsonl")
    stop = read(case / "停止.json")
    tracking = upper_bounds(
        adopted, rounds, stop, read(best_file) if best_file.exists() else None
    )
    tracking["全叶齐未对格轮"] = sum(
        row["状态"] == "全叶定段摆出，对格未过" for row in rounds
    )
    tracking["最高摆出叶数"] = max((row["摆出叶数"] for row in rounds), default=0)
    tracking["首阶段叶失败"] = dict(
        Counter(f["状态"] for row in rounds for f in row["失败"])
    )
    params = read(case / "参数.json")
    join_failures = Counter()
    for row in rounds:
        d = enclosed(case, row["目录"])
        plan = read(d / "提案.json")
        need(
            read(d / "回话.json") == row and plan["父"]["框"] == row["父框"],
            "逐轮统计与提案或回话不合",
        )
        calls = lines(d / "叶调用.jsonl")
        check_first_stage(row, plan, calls)
        detail = d / "对格.json"
        need(detail.exists() == (row["摆出叶数"] == row["叶数"]), "定段全齐与对格记录不合")
        if detail.exists():
            notes = read(detail)
            audit_samples(case, calls, notes, params["join_seconds"])
            for reply in notes:
                status = reply.get("状态", reply.get("结果"))
                if status and status != "正式零步通过":
                    join_failures[status] += 1
    tracking["对格失败"] = dict(join_failures)
    scans = lines(case / "提案扫描.jsonl")
    for scan in scans:
        done = scan["已完成轮"]
        expect = rounds[done - 1]["出轮上界"] if 0 < done <= len(rounds) else None
        need(
            0 <= done <= len(rounds) and scan["上界"] == expect,
            "扫描页使用的上界与历次采用不合",
        )
    first = tracking["首拼轮"]
    tracking["首拼后扫描页"] = (
        sum(scan["已完成轮"] >= first for scan in scans) if first is not None else 0
    )
    need(
        stop["搜索预算秒"] == params["search_seconds"]
        and stop["终局挤秒"] == params["final_seconds"],
        "案例停止预算与启动参数不合",
    )
    results, built, frames = [], {}, {}
    previous, previous_dir = None, None
    for r, path in zip(adopted, sources, strict=True):
        p = read(path / "分法.json")
        witnesses = read(path / "叶见证.json")
        if r["阶段"].endswith("挤接受"):
            need(
                previous is not None
                and key(p) in {key(t) for _, t in cuts(previous[0])},
                "挤压接受图并非从上一次已验图直接删贯穿行列",
            )
        if r["阶段"] == "终图":
            declared = enclosed(case, read(path / "来源.json")["目录"])
            need(
                declared == previous_dir and previous == (p, witnesses),
                "终图与上一次已验实物不一致",
            )
        dest = out / name / path.relative_to(case)
        checked = prior.verify_stage(
            original, path, dest, cap, r["父框"], group["规格"]
        )
        need(checked["占格"]["框面积"] == r["面积"], "实物框面积与采用记录不符")
        item = dict(r, **checked)
        output(dest / "核对.json", item)
        results.append(item)
        previous, previous_dir = (p, witnesses), path
        built[key(p)] = previous
        frames[tuple(p["父"]["框"])] = p
        print(name, r["阶段"], r["父框"], "正式零步通过", flush=True)
    knives = audit_knives(case, built, frames, stop)
    return (
        dict(
            案例=name,
            分组=dict(台数=units, 叶数=len(group["成员"]), 叶上限=cap),
            图数=len(results),
            逐图=results,
            挤压=knives,
            **tracking,
        ),
        group,
    )


def application(source, target, status, reason):
    """同键、正例实物、松否证包含三种用法的条件分别核算。"""
    source_q, source_condition = source
    target_q, target_condition = target
    old = prior.condition_signature(source_q, source_condition)
    new = prior.condition_signature(target_q, target_condition)
    if reason == "松键否证":
        need(
            status == "证无解" and key(old) != key(new),
            "松键否证须由精确证否推到严格不同的键",
        )
        need(
            key(old) == key(model_key(normalized(target_q, True))),
            "否证只可从同一宽高、边向、墙口和基地边的全松键推向严键",
        )
        return
    if reason == "正例推广":
        need(
            status == "摆出" and key(new) == key(model_key(normalized(source_q, True))),
            "只有实际正例可推广进同一题的全松键",
        )
    prior.compare_contracts(source_q, target_q, old, new, status)


def checked_conditions(row, label):
    q = row[label + "合同"]
    condition = row[label + "条件"]
    need(
        key(prior.condition_signature(q, condition)) == row[label + "键"],
        f"{label}完整合同的规范键有误",
    )
    if label == "目标" and "松键" in row:
        need(row["松键"] == key(model_key(normalized(q, True))), "目标全松键不合")
    return q, condition


def origin_from_row(case, row, status, seen):
    reference = row["记录"]
    need(
        not Path(reference).is_absolute() and not row.get("来源根"),
        "叶证据必须相对案例目录",
    )
    path, source, condition, result = prior.result_file(case, reference, status, seen)
    need(result.get("记录") == reference, "源证据自身没有登记对应的证据目录")
    if status == "摆出":
        need((path / "sealed.json").is_file(), "源正例没有验收过的封口施工")
    q, source_condition = checked_conditions(row, "来源")
    need(
        q["框"] == source["框"]
        and normalized(q) == normalized(source)
        and key(source_condition) == key(condition),
        "流水账来源与原始模型或坐标不合",
    )
    return path, (source, condition), result


def forced_slots(q, band):
    """从可用格和必要条数独立推出一个满段内每个必占格。"""
    frame = q["框"]
    blocked = {c for _, bound in fixtures(q) for c in rect_cells(bound)}
    blocked.update(map(tuple, q.get("禁用格", ())))
    pins = prior.slots(q["过界带"])
    free_lanes = prior.lanes(r for r in q["过界带"] if "格" not in r)
    while True:
        filled = False
        for side, io, item, lo, hi, needed in sorted(set(map(tuple, band))):
            tag = side, io, item
            digits = {t for s, *_, t in pins if s == side}
            inside = sum(
                n
                for (*p, t), n in pins.items()
                if tuple(p[:3]) == tag and lo <= t <= hi
            )
            free_digits = {
                t
                for t in range(lo, hi + 1)
                if t not in digits
                and edge(frame, side, t) not in blocked
                and all(
                    0 <= z < 70 for z in step(edge(frame, side, t), SIDES.index(side))
                )
            }
            rates = [
                (r, n)
                for (s, a, it, r), n in free_lanes.items()
                if (s, a, it) == tag and n > 0
            ]
            remaining = needed - inside
            if len(rates) == 1 and 0 < remaining == len(free_digits) <= rates[0][1]:
                rate = rates[0][0]
                pins.update((*tag, rate, t) for t in free_digits)
                free_lanes[(*tag, rate)] -= remaining
                filled = True
        if not filled:
            return pins


def target_matches_plan(plan, row, *, first=False):
    base = plan["叶"][row["叶"]]
    q, condition = checked_conditions(row, "目标")
    need(
        q["框"] == base["框"] and prior.same_walls_and_load(q, base),
        "叶调用目标与实际分法不合",
    )
    actual = Counter(map(tuple, condition["分段"]))
    need(actual == Counter(segments(plan, row["叶"])), "叶调用没有传完整真实共边段")
    if first:
        need(
            prior.slots(q["过界带"]) == forced_slots(base, condition["分段"]),
            "首阶段没有恰好钉住所求实框的必占格",
        )
    return q, condition


def check_capacity(p, claim):
    k, other = claim["挡叶"], claim["对侧"]
    needed = sum(n for a, b, _, n in p["线路"] if (a, b) in ((k, other), (other, k)))
    plot = owners(p)
    frame = p["叶"][k]["框"]
    spans = []
    for d, side in enumerate(SIDES):
        cells = [
            t
            for t in range(frame[3 if side in "左右" else 2])
            if plot.get(step(edge(frame, side, t), d), side) == other
        ]
        if cells:
            spans.append([side, cells])
    need(
        needed == claim["需过线"]
        and spans == claim["格段"]
        and needed > sum(len(cells) for _, cells in spans),
        "共边容量证堵所依据的真实格段不合",
    )


def audit_knives(case, built, frames, stop):
    studied, reused, hard = 0, 0, Counter()
    terminal_count = 0
    terminal = None
    for summary_path in sorted(case.rglob("末刀.json")):
        folder = summary_path.parent
        data = read(summary_path)
        source = frames[tuple(data["末框"])]
        source_key = key(source)
        terminal_candidates = {key(p) for _, p in cuts(source)}
        attempted = {}
        for row in lines(folder / "尝试.jsonl"):
            directory = enclosed(folder, row["目录"])
            p = read(directory / "提案.json")
            old, old_witnesses = built[row["前图键"]]
            need(
                row == read(directory / "过程.json")
                and key(p) == row["提案键"]
                and p["父"]["框"] == row["父框"],
                "挤压逐刀账与实际提案不合",
            )
            need(
                key(p) in {key(t) for _, t in cuts(old)}, "试刀并非从已验父方案直接缩框"
            )
            carried = {}
            for k in row.get("沿用平移", ()):
                a, b = old["叶"][k], p["叶"][k]
                need(
                    prior.same_walls_and_load(a, b)
                    and Counter(segments(old, k)) == Counter(segments(p, k)),
                    "挤压平移改变了原合同或真实段",
                )
                seen = translate(old_witnesses[k], a["框"], b["框"])
                prior.pin_check(b, seen)
                need(good_segments(p, k, seen), "挤压平移的实际接点没有对准真实邻居")
                carried[k] = seen
                reused += 1
            if row.get("对格"):
                audit_samples(case, lines(directory / "叶调用.jsonl"), row["对格"], row["预算秒"], carried)
            status = row["结果"]
            if status == "共边容量证堵":
                check_capacity(p, row)
                hard[status] += 1
            elif status == "定段合同证无解":
                ref, leaf = row["证据"], row["挡叶"]
                events = [
                    event
                    for event in lines(directory / "叶调用.jsonl")
                    if event["叶"] == leaf
                    and event["记录"] == ref
                    and event["结果"] == "证无解"
                ]
                need(len(events) == 1, "挤压证堵缺实际单叶否证")
                target_matches_plan(p, events[0], first=True)
                hard[status] += 1
            if row["前图键"] == source_key and row["提案键"] in terminal_candidates:
                attempted[row["提案键"]] = row
            studied += 1
        rows = [r["记录"] for r in data["逐刀"] if r["记录"] is not None]
        blocked = {"共边容量证堵", "定段合同证无解"}
        need(
            data["总数"] == len(data["逐刀"]) == len(terminal_candidates)
            and data["已试"] == len(rows) == len(attempted)
            and data["证堵"] == sum(r["结果"] in blocked for r in rows)
            and len({r["提案键"] for r in rows}) == len(rows)
            and all(attempted.get(r["提案键"]) == r for r in rows),
            "末刀统计与实际直接缩法不合",
        )
        if data["终局"]:
            need(stop["末刀"] == data, "停止账未使用终局末刀实数")
            terminal_count += 1
            terminal = {f: data[f] for f in ("证堵", "已试", "总数")}
    need(terminal_count == int(stop["最终面积"] is not None), "缺正式终局挤压末刀账")
    return dict(已核逐刀=studied, 平移沿用=reused, 证堵=dict(hard), 终局末刀=terminal)


def request_purpose(log, case, first):
    parts = log.relative_to(case).parts
    if parts[0] == "终局挤":
        return "终局挤"
    need(parts[0].startswith("轮-"), "叶调用落在未知阶段")
    if len(parts) >= 3:
        need(parts[1] == "快速挤", "轮内叶调用落在未知阶段")
        return "快速挤"
    round_no = int(parts[0].split("-", 1)[1])
    return "首拼前及首拼轮" if first is None or round_no <= first else "首拼后续搜"


def audit_reuse(case, first_round=None):
    seen, proofs, counts = {}, {}, Counter(表项=0, 实问=0, 复用=0, 松键否证=0)
    indexed = {}
    sample_entries, sample_calls = Counter(), Counter()
    profiles = set()
    phases = {
        step: Counter(实问=0, 取表=0)
        for step in ("首拼前及首拼轮", "首拼后续搜", "快速挤", "终局挤")
    }

    def check(r, status):
        path, source, original = origin_from_row(case, r, status, seen)
        target = checked_conditions(r, "目标")
        application(source, target, status, r["依据"])
        if status == "摆出":
            prior.reuse_witness(path, source[0], target[0], target[1])
        if status == "证无解":
            k = key(source[1])
            proofs[k] = case.name, path, source[0], source[1], original
        return path, source

    for r in lines(case / "表项.jsonl"):
        status, ident = r["状态"], r["目标键"]
        check(r, status)
        if r["依据"] == "原生采样":
            sample_entries[r["记录"], ident, status] += 1
        need(r["依据"] != "松键否证", "推得的否证混入精确表项")
        need(
            not ({indexed.get(ident), status} == {"证无解", "摆出"}),
            "同一合同正反凭证矛盾",
        )
        if r.get("CP") and status == "证无解":
            need(r["CP"] == "INFEASIBLE", "表内否证没有精确CP状态")
        if status != "没结论":
            indexed[ident] = status
        counts["表项"] += 1
        counts["表项" + status] += 1
    for log in sorted(case.rglob("叶调用.jsonl")):
        proposal = log.parent / "提案.json"
        plan = read(proposal) if proposal.exists() else None
        phase = phases[request_purpose(log, case, first_round)]
        for r in lines(log):
            counts["复用" if r["复用"] else "实问"] += 1
            phase["取表" if r["复用"] else "实问"] += 1
            purpose = r.get("用途")
            first_stage = purpose in {"第一阶段", "挤压第一阶段"}
            if purpose in {"第一阶段", "对格", "挤压第一阶段", "挤压对格"}:
                need(plan is not None, "动态合表叶调用缺实际提案")
                x, _, w, h = r["目标合同"]["框"]
                wall = bool(plan["父"].get("墙口")) and x == 0
                profiles.add((r["叶"], w, h, wall, r["结果"]))
            sampled = purpose in {"对格采样", "挤压对格采样"}
            if sampled:
                need(plan is not None and r["阶段"] == "搜图" and not r["复用"]
                     and r["结果"] in {"没结论", "摆出"} and r.get("记录"),
                     "紧叶采样必须逐次原生实问")
                sample_calls[r["记录"], r["目标键"], r["结果"]] += 1
            if plan is not None:
                target_matches_plan(plan, r, first=first_stage or sampled)
            else:
                need(not first_stage, "首阶段叶调用缺实际提案")
            if not r.get("记录"):
                need(not r["复用"] and r["结果"] == "没结论", "缺源的调用不能成为凭证")
                continue
            path, source = check(r, r["结果"])
            if sampled:
                need(0 < read(path / "结果.json")["时限"] <= 1, "紧叶原生采样超出一秒片")
            if (first_stage or sampled) and r["结果"] == "摆出":
                copied = translate(
                    read(path / "见证.json"), source[0]["框"], r["目标合同"]["框"]
                )
                need(
                    good_segments(plan, r["叶"], copied), "首阶段正例不能原样进入对格池"
                )
                counts[purpose + "真实边段正例"] += 1
            if r["依据"] == "松键否证":
                need(r["复用"], "借用已有精确否证误记为实问")
                counts["松键否证"] += 1
    need(sample_entries == sample_calls and all(n == 1 for n in sample_calls.values()),
         "对格采样的叶调用与原生表项未逐笔对应")
    counts["采样实问"] = sum(sample_calls.values())
    filtered = set()
    for row in lines(case / "根过滤.jsonl"):
        need(
            row["状态"] == "证无解"
            and row["用途"] == "根候选预筛"
            and row["计入叶调用"] is False
            and row["目标键"] not in filtered,
            "根候选预筛的否证状态、计数或目标重复",
        )
        check(row, "证无解")
        filtered.add(row["目标键"])
    counts["根候选已核否证键"] = len(filtered)
    for row in lines(case / "形状回话.jsonl"):
        k, (w, h), wall, status = row["叶"], row["宽高"], row["左墙"], row["状态"]
        need((k, w, h, wall, status) in profiles, "动态合表反馈与实际问叶状态不合")
        if "无带否证" in row:
            proof = row["无带否证"]
            path, q, condition, original = prior.result_file(
                case, proof["记录"], "证无解", seen
            )
            target = proof["合同"]
            need(
                status == "证无解"
                and proof["CP"] == "INFEASIBLE"
                and not q["过界带"]
                and not target["过界带"]
                and target["框"][2:] == [w, h]
                and key(condition) == key(model_key(target)) == proof["键"],
                "几何永久剔除依据须为同一形状的完整无带精确否证",
            )
            proofs[proof["键"]] = case.name, path, q, condition, original
            counts["无带永久否证"] += 1
        counts["已核形状反馈"] += 1
    return dict(counts, 分阶段={k: dict(v) for k, v in phases.items()}), proofs


def native_start(path, trial):
    """核对交给原生程序的虚拟端口类型、方向、固定宽度和坐标。"""
    entries = [list(map(int, row.split())) for row in path.read_text().splitlines()]
    w, offset, h, units, links = entries[0]
    need(
        [w, h] == trial["框"][2:] and offset == 0 and len(entries) == 1 + units + links,
        "原生输入的父框或记录数不合",
    )
    ports = [p for p in entries[1 : units + 1] if p[0] in (10, 11)]
    need(len(ports) == len(trial["过界带"]), "原生输入丢失过界带")
    for row, port in zip(trial["过界带"], ports, strict=True):
        typ, x, y, a, b, d = port
        side, incoming = SIDES.index(row["边"]), row["向"] == "进"
        need(
            typ == (10 if incoming else 11) and d == (side + 2 * incoming) % 4,
            "原生虚拟口方向或运输单位类型不合",
        )
        if "格" in row:
            need(
                (a, b) == (1, 1) and (x, y) == edge([0, 0, w, h], row["边"], row["格"]),
                "原生输入没有使用临时题给定段内格",
            )


def native_trial(q, trial, band):
    need(
        q["框"] == trial["框"] and normalized(q, True) == normalized(trial, True),
        "原生临时题改变基础合同",
    )
    given = prior.slots(q["过界带"])
    got = prior.slots(trial["过界带"])
    need(not (given - got), "原生临时题改动已经钉死的接口")
    additions = [
        edge(q["框"], side, i) for side, _, _, _, i in (got - given).elements()
    ]
    originals = {edge(q["框"], side, i) for side, _, _, _, i in given}
    need(
        len(set(additions)) == len(additions) and not (originals & set(additions)),
        "原生新增的临时口落到其他接口已用格",
    )
    sizes = {"上": q["框"][2], "下": q["框"][2], "左": q["框"][3], "右": q["框"][3]}
    chars = {(side, io, item) for side, io, item, _, _, _ in band}
    need(
        all("格" in r for r in trial["过界带"] if (r["边"], r["向"], r["货"]) in chars),
        "原生分段货存在未定临时格",
    )
    need(
        len({(s, i) for s, _, _, _, i in got}) == sum(got.values())
        and all(0 <= i < sizes[s] for s, _, _, _, i in got),
        "原生临时格越界或共用格面",
    )
    for s, io, cargo, lo, hi, needed in band:
        count = sum(
            n
            for (a, b, c, _, t), n in got.items()
            if (a, b, c) == (s, io, cargo) and lo <= t <= hi
        )
        need(count == needed, "原生实际提交的临时口未满足真实边段配额")


def audit_native(case):
    counts = Counter(尝试=0, 具象临时题=0, 原生已提交=0, 有真实段的原生提交=0)
    for origin in sorted(case.glob("构造表/*/*/结果.json")):
        directory = origin.parent
        q, condition = read(directory / "题目.json"), read(directory / "条件.json")
        band = condition["分段"]
        attempts = sorted(directory.glob("尝试-*"))
        need(len(attempts) == read(origin)["尝试"], "原生实际尝试数与落盘不同")
        for attempt in attempts:
            counts["尝试"] += 1
            reply = read(attempt / "回话.json")
            transient = attempt / "临时定格题目.json"
            start = attempt / "start"
            if not transient.exists():
                need(
                    not start.exists() and reply["状态"] == "没结论",
                    "已提交原生任务没有临时题",
                )
                continue
            trial = read(transient)
            native_trial(q, trial, band)
            counts["具象临时题"] += 1
            if start.exists():
                native_start(start, trial)
                if reply.get("末因") != "原生搜图剩余时间不足":
                    counts["原生已提交"] += 1
                    counts["有真实段的原生提交"] += bool(band)
            else:
                need(reply["状态"] == "没结论", "原生正例缺提交输入")
    return dict(counts)


def bare_replay(bodies, w, h, wall, seconds=0.5):
    """独立建模。满列固定墙口等价于机器和桩的横坐标至少为一。"""
    model = cp.CpModel()
    xs, ys = [], []
    for a, b, count in (*bodies, (2, 2, 1)):
        for _ in range(count):
            rotation = model.new_bool_var("转") if a != b else 0
            x = model.new_int_var(int(wall), w, "横向")
            y = model.new_int_var(0, h, "纵向")
            right = model.new_int_var(0, w, "右")
            bottom = model.new_int_var(0, h, "下")
            xs.append(model.new_interval_var(x, a + (b - a) * rotation, right, "横幅"))
            ys.append(model.new_interval_var(y, b - (b - a) * rotation, bottom, "纵幅"))
    model.add_no_overlap_2d(xs, ys)
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    return solver.status_name(solver.solve(model))


def bare_cases(case, group):
    sizes = set()
    for specs in group["规格"].values():
        counts = Counter()
        for spec, n in specs.items():
            counts[tuple(sorted(SIZES[SPECS[spec]["机型"]]))] += n
        sizes.add(tuple(sorted((*d, n) for d, n in counts.items())))
    checked, replayed = {}, 0
    for row in lines(case / "裸装表.jsonl"):
        w, h = row["宽高"]
        bodies = tuple(tuple(e) for e in row["机身"])
        wall, status = row["左墙"], row["CP"]
        need(
            bodies in sizes
            and 1 <= w <= 70
            and 1 <= h <= 70
            and isinstance(wall, bool)
            and row["工作线程"] == 1
            and row["秒"] == 0.05,
            "裸装证据的机身、框、左墙或预算不合",
        )
        need(
            not wall or (bool(group["父"].get("墙口")) and h % 3 == 0),
            "裸装合同的满列左墙条件不合",
        )
        need(
            status in {"OPTIMAL", "FEASIBLE", "UNKNOWN", "INFEASIBLE"},
            "裸装求解状态无效",
        )
        token = (bodies, w, h, wall)
        last = checked.get(token)
        need(
            not (last == "INFEASIBLE" and status in {"FEASIBLE", "OPTIMAL"})
            and not (status == "INFEASIBLE" and last in {"FEASIBLE", "OPTIMAL"}),
            "裸装同键矛盾",
        )
        if status == "INFEASIBLE" and last != status:
            again = bare_replay(bodies, w, h, wall)
            if again == "UNKNOWN":
                again = bare_replay(bodies, w, h, wall, seconds=2)
            need(again == status, "裸装必要条件的冷复跑未证无解")
            replayed += 1
        if last is None or status != "UNKNOWN":
            checked[token] = status
    return dict(不同裸装合同=len(checked), 裸装否证冷复跑=replayed)


def reprove(proofs, out, count, seconds):
    """每案从原求解较快的不同原始 CP 合同开始冷跑。"""
    candidates = defaultdict(deque)
    for row in sorted(proofs.values(), key=lambda r: (r[-1]["求解秒"], str(r[1]))):
        candidates[row[0]].append(row)
    results, confirmed = [], 0
    root = out / "冷重解" / uuid4().hex[:12]
    while candidates and confirmed < count:
        for case, pending in list(candidates.items()):
            if not pending:
                del candidates[case]
                continue
            _, path, q, condition, original = pending.popleft()
            x, y = q["框"][:2]
            absolute = lambda field: [(x + a, y + b) for a, b in condition[field]]
            with patch.dict(
                os.environ,
                {
                    "SQUEEZE_WORKERS": "1",
                    "SQUEEZE_FLOW_FEAS": "1" if original.get("逐货补强") else "0",
                },
            ):
                result, _ = cold_leaf(
                    root,
                    root / "冷解调用.jsonl",
                    "重解",
                    q,
                    seconds,
                    segments=[tuple(s) for s in condition["分段"]],
                    donors=absolute("外电"),
                    anchors=absolute("本块固定桩"),
                    territory=condition.get("分区"),
                    forbidden=condition.get("已试格组", ()),
                    seed=original["种子"],
                )
            status = result["CP"]
            output_record = dict(
                案例=case,
                原记录=str(path.relative_to(out.parent)),
                键=key(condition),
                合同=q,
                条件=condition,
                重解状态=status,
                重解秒=result["总秒"],
                重解记录=str((root / result["记录"]).relative_to(out)),
            )
            results.append(output_record)
            print(case, q["框"][2:], "冷重解", status, flush=True)
            need(status in {"UNKNOWN", "INFEASIBLE"}, f"原精确否证与冷重解冲突 {path}")
            confirmed += status == "INFEASIBLE"
            if confirmed == count:
                break
    return results, confirmed


def batch_provenance(batch, names):
    parameters, fingerprints = None, None
    for name in names:
        cur = prior.case_folder(batch, name)
        param, source = read(cur / "参数.json"), read(cur / "运行源码指纹.json")
        need(
            set(source) == EXECUTED_FILES
            and all(
                len(h) == 64 and all(c in "0123456789abcdef" for c in h)
                for h in source.values()
            ),
            "案例启动时的源码指纹不完整",
        )
        if parameters is None:
            parameters, fingerprints = param, source
        else:
            need(
                parameters == param and fingerprints == source,
                "案例的启动参数或执行源码不同",
            )
    current = {
        name: sha256((shared.HERE / name).read_bytes()).hexdigest()
        for name in EXECUTED_FILES
    }
    return dict(
        批参数=parameters,
        批源码指纹=fingerprints,
        现存源码同运行指纹=current == fingerprints,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", default="主试三")
    parser.add_argument("case", nargs="*")
    parser.add_argument("--proof-count", type=int, default=15)
    parser.add_argument("--proof-seconds", type=float, default=30)
    parser.add_argument(
        "--skip-proofs", action="store_true", help="开发时只复核实物与证明条件"
    )
    args = parser.parse_args()
    if args.proof_count < 15 or args.proof_seconds <= 0:
        parser.error("至少重解15条不同合同，时限须为正")
    batch = shared.batch_path(args.batch)
    names = args.case or sorted(d.parent.name for d in batch.glob("*/分组.json"))
    if not names or len(set(names)) != len(names):
        parser.error("需要非空且不重复的案例")
    if not args.case:
        need(set(names) == CASES, "整批核验须包含规定的五个案例")
    out = batch / "独立复核"
    shared.limit_fixture()
    provenance = batch_provenance(batch, names)
    results, proofs = [], {}
    for name in names:
        summary, group = inspect_case(batch, name, out)
        case = prior.case_folder(batch, name)
        summary["叶表"], found = audit_reuse(case, summary["首拼轮"])
        summary["裸装"] = bare_cases(case, group)
        summary["原生临时格复核"] = audit_native(case)
        proofs.update(found)
        results.append(summary)
    checked, count = (
        ([], 0)
        if args.skip_proofs
        else reprove(proofs, out, args.proof_count, args.proof_seconds)
    )
    summary = dict(
        案例=results,
        图数=sum(r["图数"] for r in results),
        冷重解=checked,
        冷重解否证数=count,
        模拟器SHA256=sha256(SIM.read_bytes()).hexdigest(),
        **provenance,
    )
    output(out / "汇总.json", summary)
    print("复拼通过", summary["图数"], "冷重解否证", count, flush=True)
    if not args.skip_proofs and count < args.proof_count:
        raise SystemExit(f"只冷重解验证 {count} 条不同精确否证")


if __name__ == "__main__":
    main()
