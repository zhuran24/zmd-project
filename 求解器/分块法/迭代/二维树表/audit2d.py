"""独立复拼所有采用图，对照叶缓存凭证并冷重解表内否证。"""

import argparse
from collections import Counter, defaultdict, deque
from hashlib import sha256
from pathlib import Path
import sys
from time import monotonic

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "树表"))
from grouping import NAMES
from common import SIM, SPECS, SIDES, edge, rect_cells, step
from contracts import cases, external_work, key, normalized, output, read
from fit import seal
from geometry import tree_for
from joint_power import physical
from leaf import model_key, translate
from measure import physical_cuts, rows, trace_whole
from model import Block, cp
from plans import segments
from 终图用地 import transit

from runspace import RUN, batch_path

STATES = {"摆出", "证无解", "没结论"}
LANE = ("边", "向", "货", "速")


def need(expression, message):
    if not expression:
        raise ValueError(message)


def lane(row):
    return tuple(row[k] for k in LANE)


def lanes(entries):
    return Counter(map(lane, entries))


def slots(entries):
    return Counter((*lane(r), r["格"]) for r in entries if "格" in r)


def enclosed(parent, ref):
    path = (parent / ref).resolve()
    need(path.is_relative_to(parent.resolve()), f"证据目录越界 {ref}")
    return path


def case_folder(root, name):
    need(
        name not in ("", ".", "..") and Path(name).name == name,
        f"案例目录名非法 {name}",
    )
    return enclosed(root, name)


def grouping(group, original, name):
    """按标准题规格重新枚举每一台机器的编号，验归档成员及规格清单。"""
    parent = group["父"]
    need(
        normalized(parent) == normalized(dict(original, 框=parent["框"])),
        "分组原题不符",
    )
    limit = 5 if name.startswith("44甲细") else 6
    need(group["叶上限"] == limit, f"{name} 的叶台数上限应为 {limit}")
    members, inventory = group["成员"], group["规格"]
    need(members.keys() == inventory.keys(), "分组的叶名单与规格表不符")
    units = {
        f"{spec}/{i}": spec
        for spec, n in original["规格"].items()
        for i in range(1, n + 1)
    }
    if name == "44甲":
        need(len(members) == 8, "44甲须保留原最少切断分组的八叶")
    if name == "44丁":
        need(len(members) == 10, "44丁须保留成员诊断的十叶")
    enumerated = Counter(u for leaf_members in members.values() for u in leaf_members)
    need(enumerated == Counter(units.keys()), "分组机器编号未恰好覆盖标准题")
    for k, these in members.items():
        need(1 <= len(these) <= limit, f"{k} 组内人数超限或没有成员")
        need(
            Counter(units[u] for u in these) == Counter(inventory[k]),
            f"{k} 成员和归档规格不符",
        )
    return limit, len(units)


def geometry(plan, original, limit):
    """由整数矩形重新生成归属、分段容量和合同，不依赖出题器的邻接图。"""
    parent, children = plan["父"], plan["叶"]
    need(
        normalized(parent) == normalized(dict(original, 框=parent["框"])),
        "父题合同与原题不符",
    )
    frame = parent["框"]
    plot = rect_cells(frame)
    need(min(frame[2:]) > 0 and plot <= rect_cells([0, 0, 70, 70]), "父框超出基地")
    wall = bool(original.get("墙口"))
    if wall:
        need(frame[:2] == [0, 0] and frame[3] == 36, "左墙题父框未对齐或高度改变")

    owner = {}
    specs = Counter()
    for k, q in children.items():
        x, y, w, h = q["框"]
        cells = rect_cells(q["框"])
        need(
            w > 0 and h > 0 and cells <= plot and cells.isdisjoint(owner),
            f"{k} 矩形重叠、出界或为空框",
        )
        owner.update(dict.fromkeys(cells, k))
        need(sum(q["规格"].values()) <= limit, f"{k} 超过 {limit} 台上限")
        specs.update(q["规格"])
        expected = []
        if wall and x == 0:
            need(y % 3 == h % 3 == 0, f"{k} 未按左墙取货口对齐")
            expected = [
                dict(r, 起=r["起"] - y)
                for r in original["墙口"]
                if y <= r["起"] < y + h
            ]
            need(len(expected) == h // 3, f"{k} 取货口数量不合")
        need(normalized(q).get("墙口", []) == expected, f"{k} 相对墙口与实框不符")
    need(
        set(owner) == plot and specs == Counter(original["规格"]), "父框覆盖或规格不合"
    )
    tree = tree_for(children)
    need(tree is not None, "叶矩形无法组成整线二叉直切树")
    if "树" in plan:
        need(tree_rectangle(plan["树"], children) == frame, "指定直切树与实框不符")

    borders = defaultdict(Counter)
    for c, k in owner.items():
        for d, side in enumerate(SIDES):
            neighbour = owner.get(step(c, d), side)
            if neighbour != k:
                borders[k, neighbour][side] += 1
    demand, contract = Counter(), defaultdict(Counter)
    external = Counter()
    for a, b, item, count in plan["线路"]:
        need(count > 0 and a != b and (a in children or b in children), "非法路由项")
        for k, other, io in ((a, b, "出"), (b, a, "进")):
            if k in children:
                sides = borders[k, other]
                need(len(sides) == 1, f"{a} 与 {b} 缺乏真实共边")
                side = next(iter(sides))
                contract[k][side, io, item, 20] += count
                if other not in children:
                    external[side, io, item, 20] += count
        if a in children and b in children:
            demand[tuple(sorted((a, b)))] += count
    for (a, b), cap in demand.items():
        need(cap <= sum(borders[a, b].values()), f"{a} 与 {b} 过线超真实共边容量")
    for (k, other), sides in borders.items():
        if other not in children:
            side, length = next(iter(sides.items()))
            # An outside side can only be assigned within the leaf's real outside segment.
            requested = sum(n for (s, _, _, _), n in contract[k].items() if s == side)
            if length == (
                children[k]["框"][3] if side in "左右" else children[k]["框"][2]
            ):
                need(requested <= length, f"{k} 父边 {side} 过线超容量")
    for k, q in children.items():
        need(lanes(q["过界带"]) == contract[k], f"{k} 叶合同与真实共边路由不合")
    need(external == lanes(original["过界带"]), "外边路由与原题不合")
    return owner, tree


def tree_rectangle(tree, leaves):
    if isinstance(tree, str):
        return leaves[tree]["框"]
    axis, low, high = tree
    need(axis in (0, 1), "直切轴非法")
    a, b = tree_rectangle(low, leaves), tree_rectangle(high, leaves)
    cross = 1 - axis
    need(
        a[axis] + a[axis + 2] == b[axis]
        and (a[cross], a[cross + 2]) == (b[cross], b[cross + 2]),
        "两子框不是整线直切",
    )
    result = list(a)
    result[axis + 2] += b[axis + 2]
    return result


def pin_check(q, witness):
    actual = witness["实际格位"]
    wanted = q["过界带"]
    need(
        lanes(actual) == lanes(wanted) and not (slots(wanted) - slots(actual)),
        "实口与合同不符",
    )
    pins = {r["名"]: r for r in actual}
    unique = {(tuple(r["位置"]), r["边"]) for r in actual}
    need(len(pins) == len(unique) == len(actual), "实口名称或格面重复")
    for r in actual:
        cell = tuple(r["位置"])
        need(
            cell in rect_cells(q["框"]) and cell == edge(q["框"], r["边"], r["格"]),
            "实口没有落在约定边的格位",
        )
    hits = Counter()
    plot = rect_cells(q["框"])
    for r in witness["线路"]:
        pts = list(map(tuple, r["路径"]))
        need(
            len(pts) >= 2 and all(c in plot for c in pts[1:-1]), "叶线路为空或中途越界"
        )
        for field, io, i, j in (("从", "进", 0, 1), ("到", "出", -1, -2)):
            name = r[field]
            if name in pins:
                pin = pins[name]
                side = SIDES.index(pin["边"])
                need(
                    (pin["向"], pin["货"], pin["速"]) == (io, r["货"], r["速"])
                    and tuple(pin["位置"]) == pts[j]
                    and step(pts[j], side) == pts[i],
                    "实口与逐线端点的格位、货速或方向不合",
                )
                hits[name] += 1
            else:
                need(pts[i] in plot, "叶内线路在非接口处出框")
    need(hits == Counter(pins.keys()), "实口未逐一被线路使用")
    return actual


def spec_name(name):
    return name.rsplit("/", 1)[-1].split("@", 1)[0].split(".", 1)[0]


def published_geometry(dest, plan, witnesses, owner, original):
    """按正式图面的实际摆件矩形而非下层账本核对实占、墙口、接货格。"""
    doc = read(dest / "施工.json")
    items = read(dest / "零步.json")["摆件"][: len(doc["施工"])]
    expected = {
        "制造": "机身",
        "仓库取货口": "固定及预留",
        "供电桩": "桩",
        "桥接器": "带桥",
        "传送带": "带桥",
    }
    covered, occupied, kinds = set(), Counter(), {}
    walls, stock, quantity = Counter(), Counter(), defaultdict(Counter)
    owned = iter(items)
    for k, witness in witnesses.items():
        for piece in witness["施工清单"]["施工"]:
            row = next(owned)
            kind = piece["种类"][0]
            cells = rect_cells(row["矩形"])
            need(
                kind in expected
                and cells.isdisjoint(covered)
                and all(owner.get(c) == k for c in cells),
                f"{k} 实物骑线、重叠或类型不合",
            )
            need(
                row["矩形"][:2] == piece["位置"]
                and row["有电"] is not False
                and row["种类"] == (piece["种类"][1] if kind == "制造" else kind),
                "实物坐标、类型或供电与施工不符",
            )
            covered.update(cells)
            kinds.update(dict.fromkeys(cells, kind))
            occupied[expected[kind]] += len(cells)
            if kind == "制造":
                spec = spec_name(piece["名"])
                need(
                    row["种类"] == piece["种类"][1] == SPECS[spec]["机型"]
                    and row["名"] == piece["名"]
                    and row["有电"] is True,
                    "实物机型、名称或供电不符",
                )
                quantity[k][spec] += 1
                if spec == "砂叶整圈种植":
                    stock[piece["名"], "砂叶种子", 40] += 1
            elif kind == "仓库取货口":
                x, y, w, h = row["矩形"]
                need((x, w, h, row["朝向"]) == (0, 1, 3, "右"), "墙口未按原向贴左墙")
                walls[y, piece["名"]] += 1
        need(quantity[k] == Counter(plan["叶"][k]["规格"]), f"{k} 实物规格与叶合同不符")
    need(len(covered) <= len(owner), "实物超出父框")
    occupied["空格"] = len(owner) - len(covered)
    need(
        Counter(y for y, _ in walls.elements())
        == Counter(r["起"] for r in original.get("墙口", [])),
        "实物取货口位置不符",
    )
    commands = Counter(tuple(r[1:]) for r in doc["开局"] if r[0] == "指向")
    need(
        commands == Counter((n, 1, "蓝铁矿") for _, n in walls.elements()),
        "墙口货种或激活不符",
    )
    placements = Counter(tuple(r[1:]) for r in doc["开局"] if r[0] == "放货")
    need(placements == stock, "种植机开局投种明细不符")
    for witness in witnesses.values():
        for r in witness["实际格位"]:
            kind = kinds[tuple(r["位置"])]
            need(
                kind in {"传送带", "桥接器"} or (r["向"] == "出" and kind == "制造"),
                "收货侧未落带或出货侧端点非法",
            )
    return occupied, {n for _, n in walls}


def verify_stage(original, stage, dest, limit, expected_frame=None, group_specs=None):
    plan = read(stage / "分法.json")
    witnesses = read(stage / "叶见证.json")
    frame = plan["父"]["框"]
    if expected_frame is not None:
        need(frame == expected_frame, "接受账引用的父框与施工分法不符")
    if group_specs is not None:
        need(
            {k: v["规格"] for k, v in plan["叶"].items()} == group_specs,
            "实际分组与归档初始成员不符",
        )
    need(witnesses.keys() == plan["叶"].keys(), "见证叶与分法叶不符")
    owner, tree = geometry(plan, original, limit)
    chosen = stage / "选树.json"
    if chosen.exists():
        recorded = read(chosen)["树"]
        need(tree_rectangle(recorded, plan["叶"]) == frame, "选树记录与实际分地不符")
        tree = recorded
    external = []
    by_seam = defaultdict(list)
    for k in plan["叶"]:
        for r in pin_check(plan["叶"][k], witnesses[k]):
            cell = tuple(r["位置"])
            other = step(cell, SIDES.index(r["边"]))
            if other in owner:
                need(owner[other] != k, "实口朝本叶")
                by_seam[tuple(sorted((cell, other)))].append((k, r, cell, other))
            else:
                axis = int(r["边"] in "左右")
                position = cell[axis] - frame[axis]
                need(cell == edge(frame, r["边"], position), "外口在父框外侧的格位不合")
                external.append(dict(r, 格=position))
    want_seams = Counter()
    for a, b, item, n in plan["线路"]:
        if a in witnesses and b in witnesses:
            want_seams[a, b, item, 20] += n
    have_seams = Counter()
    for ends in by_seam.values():
        need(len(ends) == 2, "公共边格位落单")
        (a, r, c, d), (b, s, e, f) = sorted(ends, key=lambda v: v[1]["向"] != "出")
        need(
            c == f
            and d == e
            and (r["向"], s["向"]) == ("出", "进")
            and (r["货"], r["速"]) == (s["货"], s["速"]),
            "公共边没有同格、同料、同速双端接通",
        )
        have_seams[a, b, r["货"], r["速"]] += 1
    need(have_seams == want_seams, "实物过缝与分法路由不符")
    need(
        lanes(external) == lanes(original["过界带"])
        and not (slots(original["过界带"]) - slots(external)),
        "实际父框外边货种、速率或格位不合",
    )

    witnesses = {k: witnesses[k] for k in plan["叶"]}
    account = seal(dest, plan, witnesses)
    need(
        read(dest / "施工.json") == read(stage / "施工.json"),
        "独立复拼与原始净施工不合",
    )
    if (stage / "用地.json").exists():
        need(account["占格"] == read(stage / "用地.json")["占格"], "原用地账与复拼不合")
    measured, wall_names = published_geometry(dest, plan, witnesses, owner, original)
    need(
        all(
            account["占格"][k] == measured[k]
            for k in ("机身", "固定及预留", "带桥", "桩", "空格")
        ),
        "正式图面与用地账不符",
    )
    phys = physical(dest, plan, witnesses, local=True)
    traced = trace_whole(plan, witnesses)
    need(not traced["孤立运输环"], "存在跨叶纯运输孤环")
    trace_ore = Counter(
        (r["从"], r["货"], r["速"]) for r in traced["整段线路"] if r["从"] in wall_names
    )
    need(
        trace_ore == Counter((n, "蓝铁矿", 20) for n in wall_names)
        and all(r["到"] not in wall_names for r in traced["整段线路"]),
        "实际墙口未各送一条足速蓝铁矿",
    )
    output(dest / "全图逐线.json", traced)
    only_transit = transit(witnesses)
    return dict(
        框=frame,
        叶数=len(witnesses),
        叶上限=limit,
        最多机数=max(sum(q["规格"].values()) for q in plan["叶"].values()),
        实物规格=original["规格"],
        树=tree,
        占格=account["占格"],
        机间切断=physical_cuts(witnesses, traced),
        内缝过线=len(by_seam),
        外边=dict(明细=external, 线数=len(external)),
        墙口数=len(original.get("墙口", [])),
        投种台数=original["规格"].get("砂叶整圈种植", 0),
        只供路过格=sum(r["只供路过"] for r in only_transit.values()),
        路过段=sum(r["边到边线数"] for r in only_transit.values()),
        封口SHA256=sha256((dest / "封口.json").read_bytes()).hexdigest(),
        **phys,
    )


def condition_signature(q, conditions):
    """验证落盘完整条件与题目一致，不用表内摘要替代真实尺寸或贴墙信息。"""
    x, y = q["框"][:2]
    absolute = lambda ps: [(x + dx, y + dy) for dx, dy in ps]
    domain = model_key(
        q,
        conditions.get("分段", ()),
        absolute(conditions.get("外电", ())),
        absolute(conditions.get("本块固定桩", ())),
    )
    for field in ("已试格组", "分区"):
        if field in conditions:
            domain[field] = conditions[field]
    need(key(domain) == key(conditions), "完整题目与模型条件不合")
    return domain


def same_walls_and_load(src, dst):
    return list(src["框"][2:]) == list(dst["框"][2:]) and key(
        model_key(normalized(src, True))
    ) == key(model_key(normalized(dst, True)))


def result_file(folder, reference, status, origins):
    original = enclosed(folder, reference)
    if original not in origins:
        q = read(original / "题目.json")
        result = read(original / "结果.json")
        conditions = (
            read(original / "条件.json") if (original / "条件.json").exists() else None
        )
        if conditions is not None:
            condition_signature(q, conditions)
            if original.parent.parent.name in ("叶缓存", "构造表"):
                need(
                    original.parent.name == key(conditions),
                    f"原题号与模型条件不合 {reference}",
                )
        origins[original] = q, conditions, result
    q, conditions, result = origins[original]
    need(result["状态"] == status and status in STATES, f"实际状态与表不符 {reference}")
    if status == "证无解":
        need(
            result.get("CP") == "INFEASIBLE"
            and result.get("工作线程") == 1
            and conditions,
            f"否证无精确单线程来源 {reference}",
        )
        need("验图异常" not in result, f"验图异常混入否证 {reference}")
    if status == "摆出":
        need((original / "见证.json").exists(), f"正例缺实际见证 {reference}")
    return original, q, conditions, result


def compare_contracts(source_q, target_q, source_conditions, target_conditions, status):
    need(
        same_walls_and_load(source_q, target_q),
        "同合同复用的规格、边向货速、精确宽高、基地边或相对墙口变化",
    )
    if source_conditions is None:
        # A constructive output must still be read and confirmed against the target.
        need(status == "摆出", "复用缺少原模型条件")
        source_conditions = model_key(source_q)
    source = condition_signature(source_q, source_conditions)
    target = condition_signature(target_q, target_conditions)
    if key(source) == key(target):
        return False
    # A positive witness can prove either a looser contract or a narrower one
    # when we directly check all its target slots and segments.
    need(status == "摆出", "否证或未判跨不同约束复用")
    excluded = {"题", "分段", "已试格组"}
    need(
        key({k: v for k, v in source.items() if k not in excluded})
        == key({k: v for k, v in target.items() if k not in excluded}),
        "复用改变外电、固定桩或其他模型条件",
    )
    return (
        "见证满足新格段"
        if (slots(target_q["过界带"]) - slots(source_q["过界带"]))
        or (Counter(map(tuple, target["分段"])) - Counter(map(tuple, source["分段"])))
        or (
            "已试格组" in target
            and key(target["已试格组"]) != key(source.get("已试格组"))
        )
        else "较严正例放宽"
    )


def reuse_witness(path, source_q, target_q, target_conditions):
    source = read(path / "见证.json")
    copied = translate(source, source_q["框"], target_q["框"])
    pins = pin_check(target_q, copied)
    for side, io, item, lo, hi, number in target_conditions["分段"]:
        have = sum(
            r["边"] == side
            and r["向"] == io
            and r["货"] == item
            and lo <= r["格"] <= hi
            for r in pins
        )
        need(have == number, "复用的实物不满足目标合同的真实边段")
    actual = slots(pins)
    for forbidden in target_conditions.get("已试格组", ()):
        need(Counter(map(tuple, forbidden)) - actual, "复用实物包含已禁格组")


def check_target(plan, row):
    k, reference = row["叶"], row["记录"]
    target, condition = row["目标合同"], row["目标条件"]
    expected = plan["叶"][k]
    need(
        target["框"] == expected["框"] and same_walls_and_load(target, expected),
        f"复用目标与该轮叶合同不合 {reference}",
    )
    if condition["分段"]:
        need(
            Counter(map(tuple, condition["分段"])) == Counter(segments(plan, k)),
            f"复用定段与实框不合 {reference}",
        )


def audit_reconstructed_reuse(root, base, origins):
    """复核旧日志未落盘的同刀命中。保存确认次数及无法定位的边沿回放。"""
    path = root / "补核" / "内存复用" / (base.name + ".json")
    if not path.exists():
        return {}
    data = read(path)
    need(data["案例"] == base.name, "补核记录所属案例不符")
    plans = {}
    for report in ("补核确认", "边沿未能确定"):
        for r in data[report]:
            proposal = enclosed(root, r["提案"])
            need(proposal.is_relative_to(base.resolve()), "补核提案越过案例目录")
            if proposal not in plans:
                plans[proposal] = read(proposal)
            check_target(plans[proposal], r)
            target, target_condition = r["目标合同"], r["目标条件"]
            initial, initial_condition = r["首问合同"], r["首问条件"]
            need(
                key(condition_signature(target, target_condition))
                == key(condition_signature(initial, initial_condition))
                == r["目标键"]
                == r["首问键"],
                "补核的刀内复用没有命中完全相同的模型",
            )
            proof, source, condition, _ = result_file(
                root, r["记录"], r["状态"], origins
            )
            need(
                normalized(r["原题合同"]) == normalized(source)
                and key(r["原题条件"]) == key(condition),
                "补核来源与原记录不合",
            )
            compare_contracts(source, target, condition, target_condition, r["状态"])
            if r["状态"] == "摆出":
                reuse_witness(proof, source, target, target_condition)
    return dict(
        补核确认本刀内复用=len(data["补核确认"]),
        边沿未定本刀内复用=len(data["边沿未能确定"]),
    )


def audit_tables(root, base):
    origins, proofs = {}, []
    counts = Counter(表项=0, 复用=0, 较严正例放宽=0, 见证满足新格段=0)
    for r in rows(base / "宽高表.jsonl"):
        counts["表项"] += 1
        status = r["状态"]
        path, source, condition, result = result_file(root, r["记录"], status, origins)
        target = r["合同"]
        target_condition = model_key(target)
        if r.get("见证原框"):
            need(r["见证原框"] == source["框"], "宽高表见证原框与原题不合")
        need(not slots(target["过界带"]), "自由宽高表包含定格条件")
        change = compare_contracts(source, target, condition, target_condition, status)
        if r.get("CP") is not None:
            need(
                r["CP"] == result.get("CP")
                or (
                    change == "较严正例放宽"
                    and r["CP"] == "FEASIBLE"
                    and result.get("CP") == "OPTIMAL"
                ),
                "宽高表 CP 状态与原结果不合",
            )
        if status == "证无解":
            proofs.append((base.name, r["记录"], source, condition, result))
        elif status == "摆出":
            reuse_witness(path, source, target, target_condition)
        counts[f"表项{status}"] += 1
    logfiles = sorted(base.rglob("叶调用.jsonl"))
    for log in logfiles:
        plan = next(
            (
                read(log.parent / f)
                for f in ("提案.json", "分法.json")
                if (log.parent / f).exists()
            ),
            None,
        )
        for r in rows(log):
            if not r["复用"]:
                continue
            reference = r["记录"]
            status = r["结果"]
            path, source, condition, _ = result_file(root, reference, status, origins)
            target, target_condition = r["目标合同"], r["目标条件"]
            if plan is not None:
                check_target(plan, r)
            if "框" in r:
                need(r["框"] == target["框"], f"复用日志目标框不合 {reference}")
            if "题号" in r:
                need(
                    r["题号"] == key(target_condition),
                    f"复用日志目标题号不合 {reference}",
                )
            change = compare_contracts(
                source, target, condition, target_condition, status
            )
            if status == "摆出":
                reuse_witness(path, source, target, target_condition)
            counts["复用"] += 1
            if change:
                counts[change] += 1
    counts.update(audit_reconstructed_reuse(root, base, origins))
    return dict(counts), proofs


def reprove(entries, count, seconds):
    """按案例轮转，优先复跑同案原用时较短的不同放格模型。"""
    proofs = defaultdict(deque)
    for entry in sorted(entries, key=lambda e: (e[4]["求解秒"], e[1])):
        proofs[entry[0]].append(entry)
    seen, replayed = set(), []
    while proofs and sum(r["重解状态"] == "INFEASIBLE" for r in replayed) < count:
        for name, queue in list(proofs.items()):
            if not queue:
                del proofs[name]
                continue
            _, ref, q, condition, prior = queue.popleft()
            token = key(condition)
            if token in seen:
                continue
            seen.add(token)
            need(
                key(condition) == key(model_key(q)),
                "表内否证含定格、定段或额外模型条件",
            )
            begin = monotonic()
            block = Block(normalized(q), False, True, False, False)
            if prior.get("逐货补强"):
                from strength import strengthen

                strengthen(block)
            solver = cp.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.max_time_in_seconds = seconds
            solver.parameters.random_seed = prior["种子"]
            status = solver.status_name(solver.solve(block.m))
            replayed.append(
                dict(
                    题=name,
                    证据=ref,
                    完整模型摘要=token,
                    合同=q,
                    原状态="INFEASIBLE",
                    重解状态=status,
                    线程=1,
                    重解秒=round(monotonic() - begin, 3),
                )
            )
            print(name, q["框"][2:], "冷重解", status, flush=True)
            need(
                status in ("UNKNOWN", "INFEASIBLE"), f"重解与原否证冲突 {ref} {status}"
            )
            if sum(r["重解状态"] == "INFEASIBLE" for r in replayed) >= count:
                break
    return replayed


def audit_case(root, name, out):
    base = case_folder(root, name)
    group = read(base / "分组.json")
    n = sum(group["父"]["规格"].values())
    need(n in NAMES, "复核只接收本步的18、24、44台原题")
    original = dict(cases())[NAMES[n]]
    limit, units = grouping(group, original, name)
    initial = base / "首次.json"
    accepted = rows(base / "基本/接受.jsonl")
    stages = []
    if initial.exists():
        first = read(initial)
        stages.append(("首拼", enclosed(base, first["目录"]), first.get("父框"), None))
    need(not accepted or stages, "接受账有图但缺首次账")
    for row in accepted:
        stages.append(
            ("接受", enclosed(base / "基本", row["目录"]), row["父框"], row["占格"])
        )
    terminal = base / "终图/取自.json"
    if terminal.exists():
        source = read(terminal)
        need(
            accepted and source["接受目录"] == accepted[-1]["目录"],
            "末图来源与最后接受不合",
        )
        stages.append(("末图", terminal.parent, accepted[-1]["父框"], None))
    elif stages:
        role, path, rect, area = stages[-1]
        stages[-1] = (f"{role}、末图", path, rect, area)
    verified = []
    for role, path, rect, area in stages:
        dest = out / name / path.relative_to(base)
        summary = verify_stage(
            original,
            path,
            dest,
            limit,
            rect,
            group["规格"],
        )
        if area is not None:
            need(summary["占格"] == area, "接受账的占格与正式复算不符")
        verified.append(dict(阶段=role, 目录=str(path.relative_to(base)), **summary))
        output(dest / "核对.json", verified[-1])
        print(name, role, summary["框"], "正式零步通过", flush=True)
    counts, proofs = audit_tables(root, base)
    return (
        dict(
            题=name,
            状态="正式零步通过" if verified else "没有落盘采用图",
            分组核对=dict(覆盖机器编号=units, 叶数=len(group["成员"]), 叶上限=limit),
            图=verified,
            缓存核对=counts,
        ),
        proofs,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=batch_path, default=RUN / "主试", nargs="?")
    parser.add_argument("case", nargs="*")
    parser.add_argument("--proof-count", type=int, default=15)
    parser.add_argument("--proof-seconds", type=float, default=30)
    parser.add_argument("--skip-proofs", action="store_true")
    args = parser.parse_args()
    if args.proof_count < 15 or args.proof_seconds <= 0:
        parser.error("证明抽样至少 15 条，单条限时须为正")
    root = args.root
    names = args.case or sorted(d.parent.name for d in root.glob("*/分组.json"))
    if not names and (root / "分组.json").exists():
        names, root = [root.name], root.parent
    if not names:
        parser.error("未找到案例分组账")
    out = root / "独立复核"
    from fixture_budget import install

    install()
    checks, proofs = [], []
    for name in names:
        check, entries = audit_case(root, name, out)
        checks.append(check)
        proofs.extend(entries)
    replayed = (
        []
        if args.skip_proofs
        else reprove(proofs, args.proof_count, args.proof_seconds)
    )
    proven = sum(r["重解状态"] == "INFEASIBLE" for r in replayed)
    result = dict(
        模拟器SHA256=sha256(SIM.read_bytes()).hexdigest(),
        案例=checks,
        图数=sum(len(c["图"]) for c in checks),
        冷重解=replayed,
        冷重解否证数=proven,
        取样规则="案例轮转，同案优先原求解用时较短的不同放格模型",
    )
    output(
        out / ("图与表核对.json" if args.skip_proofs else "图与表及否证核对.json"),
        result,
    )
    print("复拼通过", result["图数"], "冷重解证无解", proven, flush=True)
    if not args.skip_proofs and proven < args.proof_count:
        raise SystemExit(
            f"只有 {proven} 条不同放格否证完成冷重解，未达到 {args.proof_count} 条"
        )


if __name__ == "__main__":
    main()
