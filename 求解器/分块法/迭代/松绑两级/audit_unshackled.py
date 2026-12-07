"""从现场重新读合同与施工，重跑正式模拟器，冷建外桩及自由电力 CP。"""

import argparse
from collections import Counter, defaultdict
import json
from itertools import combinations
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from random import Random
from subprocess import run
from time import monotonic

from common_u import (
    RUN,
    SIM,
    SIDES,
    real_neighbours,
    SIZES3,
    SHAPE,
    geometry,
    Block,
    cp,
    digest,
    bounded,
    mixed_fixture,
    pole_fixture,
    FixtureFailure,
    rect_cells,
    edge,
    step,
    read,
    output,
    validate_contract,
    walls,
    count,
    body_area,
    pole_coords,
)


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def signature(q):
    spec = sorted(q["规格"].items())
    fixed = [q["框"], sorted(walls(q)), q.get("核心"), q.get("空地"), q.get("成品箱", [])]
    face = Counter((p["边"], p["向"], p["货"], p["速"]) for p in q["过界带"])
    return digest([digest(fixed), spec, sorted((*t, n) for t, n in face.items())])


def check_map(path):
    dest = path.parent
    record = read(dest / "合同.json")
    q = record.get("q", record)
    witness = read(dest / "见证.json")
    plan = read(path)
    internal = witness["施工清单"]["施工"]
    check(plan["施工"][: len(internal)] == internal, "封口与采用的实物清单不符")
    check(plan["开局"] == witness["施工清单"]["开局"], "开局不符")
    data = json.loads(
        run([SIM, path, "--走", "0"], capture_output=True, check=True, timeout=12).stdout
    )
    pieces = data["摆件"]
    check(len(pieces) == len(plan["施工"]), "模拟器未落全件")
    frame = rect_cells(q["框"])
    vacant = rect_cells([*q["空地"], 6, 6]) if "空地" in q else set()
    check(all(obj["有电"] is not False for obj in pieces[: len(internal)]), "内部有缺电件")
    machines = Counter()
    cells = set()
    for i, (doc, obj) in enumerate(zip(plan["施工"], pieces, strict=True)):
        body = rect_cells(obj["矩形"])
        if i < len(internal):
            check(body <= frame and not body & (vacant | cells), "实物越界或占用预留地")
            if doc["种类"][0] == "制造":
                check(obj["有电"] is True, "制造机未通电")
                name = doc["名"].rsplit("/", 1)[-1].split("@")[0]
                machines[name.removesuffix("双口")] += 1
        else:
            check(not body & frame, "试箱或外桩入框")
        check(not cells & body, "施工占地重叠")
        cells.update(body)
    check(machines == Counter(q["规格"]), "规格数与合同不符")
    ext = [tuple(p["位置"]) for p in plan["施工"][len(internal) :] if p["种类"] == ["供电桩"]]
    check(sorted(ext) == sorted(map(tuple, witness.get("现有桩", []))), "见证所借桩与封口图不符")
    pins = witness["实际格位"]
    contacts = {
        (tuple(t["格"]), t["边"], t["出"]) for obj in pieces for t in obj["端口"] if t["接通"]
    }
    for p in pins:
        pos = tuple(p["位置"])
        d = SIDES.index(p["边"])
        out = p["向"] == "出"
        check(
            (pos, p["边"], out) in contacts
            and (step(pos, d), SIDES[(d + 2) % 4], not out) in contacts,
            "模拟器边口未双向接通",
        )
    for s in record.get("segments", []):
        qty = sum(
            (p["边"], p["向"], p["货"], p["速"]) == (s["side"], s["io"], s["item"], s["rate"])
            and p["格"] in s["slots"]
            for p in pins
        )
        check(qty == s["n"], "实物格位违背错列实段")
    check(
        Counter((p["边"], p["向"], p["货"], p["速"]) for p in pins)
        == Counter((p["边"], p["向"], p["货"], p["速"]) for p in q["过界带"]),
        "外带数不合",
    )
    raw_result = None
    if (dest / "施工.json").exists():
        raw = read(dest / "施工.json")
        check(raw == witness["施工清单"], "拼成的施工清单不符")
        test = run([SIM, dest / "施工.json", "--走", "0"], capture_output=True, timeout=12)
        raw_result = test.returncode == 0
        if raw_result:
            check(
                all(p["有电"] is not False for p in json.loads(test.stdout)["摆件"]),
                "移除封口后缺电",
            )
        else:
            check(
                bool(pins) and "历史端口数不合或现布局走不通" in test.stderr.decode(),
                "闭合整图或裸施工有其他错误",
            )
        # Open modules have a boundary contract. Independently build its test ends
        # from the naked construction and the measured pins.
        tracks = {tuple(x["位置"]) for x in internal if x["种类"][0] in ("传送带", "桥接器")}
        direct = {r["线"] for r in pins if r["向"] == "出" and tuple(r["位置"]) not in tracks}
        try:
            caps, _ = bounded(mixed_fixture, 3)(q, pins, direct)
        except FixtureFailure:
            caps, _ = bounded(pole_fixture([], direct), 3)(q, pins, 317)
        with TemporaryDirectory(dir=RUN / "临时") as temp:
            rebuilt = Path(temp) / "重封施工.json"
            output(rebuilt, dict(raw, 施工=internal + caps))
            replay = json.loads(
                run([SIM, rebuilt, "--走", "0"], capture_output=True, check=True, timeout=12).stdout
            )
            check(
                all(x["有电"] is not False for x in replay["摆件"][: len(internal)]),
                "独立重封后缺电",
            )
        for seam in read(dest / "接缝.json"):
            c = tuple(seam["发送格"])
            n = next(tuple(v) for v in seam["格"] if tuple(v) != c)
            d = next(d for d in range(4) if step(c, d) == n)
            check(
                (c, SIDES[d], True) in contacts and (n, SIDES[(d + 2) % 4], False) in contacts,
                "拼图接缝未通",
            )
    return (
        q,
        witness,
        dict(
            path=str(path.relative_to(RUN)),
            machines=count(q),
            donated=len(ext),
            poles=len(pole_coords(witness)),
            signature=signature(q),
            bare=(dest / "施工.json").exists(),
            raw_zero=raw_result,
        ),
    )


def replay_knives(parent, plan):
    """从树、预序刀位与父框重画全部矩形，不使用生产切块器。"""
    children = plan["blocks"]
    n = len(children)
    expected = max(2, ceil(2 * count(parent) / 11))
    if "核心" in parent:
        expected = max(expected, 1 + ceil((count(parent) - 3) / 6))
    check(n == expected and len(plan["knives"]) == n - 1, "自适应叶数或刀数不符")
    method = plan["topology"]
    check(method in ("A1", "A2", "A1转", "A2转"), "拓扑名不合")

    def tree(nodes, axis):
        if len(nodes) == 1:
            return nodes[0]
        half = len(nodes) // 2
        return axis, tree(nodes[:half], axis), tree(nodes[half:], axis)

    def alternate(k, axis):
        return (
            None if k == 1 else (axis, alternate(k // 2, 1 - axis), alternate(k - k // 2, 1 - axis))
        )

    if method.startswith("A1"):
        cols = round(n**0.5)
        t = tree([tree([None] * (n // cols + (j >= cols - n % cols)), 1) for j in range(cols)], 0)
    else:
        t = alternate(n, 0)
    root = parent["框"]
    cuts = iter(plan["knives"])
    frames = []

    def walk(t, f):
        if t is None:
            frames.append(f)
            return
        ax = t[0] ^ int(method.endswith("转"))
        v = next(cuts) + root[ax]
        check(f[ax] < v < f[ax] + f[ax + 2], "刀位越出当前子框")
        left, right = f.copy(), f.copy()
        left[ax + 2] = v - f[ax]
        right[ax + 2] -= left[ax + 2]
        right[ax] = v
        walk(t[1], left)
        walk(t[2], right)

    walk(t, root)
    check(frames == [q["框"] for q in children], "刀位重放与交付叶矩形不符")


def admits_projection(q):
    w, h = q["框"][2:]
    shapes = Counter()
    for spec, n in q["规格"].items():
        shapes[SHAPE[spec]] += n
    for t, n in shapes.items():
        a, b = SIZES3[t]
        # Count capacity after retaining two landing cells along a possible port axis.
        if (
            max(
                max(0, W - 2) // A * (H // B)
                for W, H in ((w, h), (h, w))
                for A, B in ((a, b), (b, a))
            )
            < n
        ):
            return False
    for W, H in ((w, h), (h, w)):
        projected = 0
        for t, n in shapes.items():
            a, b = SIZES3[t]
            choices = [(a, b), (b, a)]
            possible = [v for v in choices if v[0] <= W]
            if not possible:
                return False
            if all(2 * u > W for u, v in possible):
                projected += n * min(v for u, v in possible)
        if projected > H:
            return False
    return True


def check_core_room(q):
    x, y, w, h = q["框"]
    cx, cy = q["核心"]["位置"]
    ring = rect_cells([cx - 1, cy - 1, 11, 11])
    check(ring <= rect_cells(q["框"]), "核心四面净空越界")
    forbidden = ring | set().union(*(rect_cells(f) for _, f in geometry(q)))
    for side, t, _ in walls(q):
        front = edge(q["框"], side, t + 1)
        forbidden.add(step(front, (SIDES.index(side) + 2) % 4))
    spots = []
    for a in range(x, x + w - 2):
        for b in range(y, y + h - 2):
            body = rect_cells([a, b, 3, 3])
            if not body & forbidden:
                spots.append(body)
    needed = count(q)
    check(
        any(len(set.union(*bodies)) == 9 * needed for bodies in combinations(spots, needed)),
        "核心四侧净空与分配小机占地不相容",
    )


def validate_split(parent, outer, plan, max_leaf=None):
    qs = plan["blocks"]
    if max_leaf == 6:
        replay_knives(parent, plan)
    set_parent = rect_cells(parent["框"])
    parts = [rect_cells(q["框"]) for q in qs]
    obstacles = [set().union(*(rect_cells(box) for _, box in geometry(q))) for q in qs]
    check(
        sum(map(len, parts)) == len(set.union(*parts))
        and set.union(*parts) == rect_cells(parent["框"]),
        "矩形铺地不合",
    )
    check(
        sum((Counter(q["规格"]) for q in qs), Counter()) == Counter(parent["规格"]), "父子库存不同"
    )
    fixed = {name: [q[name] for q in qs if name in q] for name in ("核心", "空地")}
    for k, values in fixed.items():
        check(values == ([parent[k]] if k in parent else []), "固定设施归属、方向或位置不符")

    def wall_positions(q):
        return Counter((side, t + q["框"][int(side == "左")], ore) for side, t, ore in walls(q))

    actual = sum((wall_positions(q) for q in qs), Counter())
    if max_leaf:
        check(actual == wall_positions(parent), "墙口错位或换矿")
    else:
        check(
            Counter((s, t) for s, t, m in actual.elements())
            == Counter((s, t) for s, t, m in wall_positions(parent).elements()),
            "一级墙位不合",
        )
        check(
            Counter(m for s, t, m in actual.elements())
            == Counter(m for s, t, m in wall_positions(parent).elements()),
            "一级矿种数不合",
        )
    sends, receives, exposed = Counter(), Counter(), Counter()
    corridors = 0
    for i, (q, seg) in enumerate(zip(qs, plan["segments"], strict=True)):
        validate_contract(q)
        n = count(q)
        if max_leaf:
            if max_leaf == 6:
                check(admits_projection(q), "机身边长或进出落脚投影不合")
                check(n <= 6, "六台上限不合")
                if n:
                    area = q["框"][2] * q["框"][3]
                    fixed = sum(box[2] * box[3] for _, box in geometry(q))
                    free = (
                        area
                        - body_area(q)
                        - fixed
                        - sum(r["数"] for r in q.get("墙口", []))
                        - len(q["过界带"])
                    )
                    check(
                        0 <= plan["floor"] <= 100 and 100 * free >= max(5, plan["floor"]) * area,
                        "制造叶净余百分比与一级以下目标不合",
                    )
            if "核心" in q:
                if max_leaf == 6:
                    check(
                        1 <= n <= 3 and all(SHAPE[k] == 0 for k in q["规格"]),
                        "核心混装规格或台数不符",
                    )
                    check_core_room(q)
                else:
                    check(0 <= n <= 4, "核心叶台数")
            elif "空地" in q and q["框"][2:] == [6, 6]:
                check(n == 0 and not seg, "空块非空")
            elif n == 0:
                check(not ("空地" in q or "墙口" in q) and len(q["过界带"]) >= 4, "空废条")
                corridors += 1
            else:
                check(2 <= n <= max_leaf, "普通叶台数")
        counts = Counter()
        for s in seg:
            side, io, it, rate = s["side"], s["io"], s["item"], s["rate"]
            counts[side, io, it, rate] += s["n"]
            d = SIDES.index(side)
            j = s["peer"]
            for t in s["slots"]:
                c = edge(q["框"], side, t)
                nxt = step(c, d)
                if max_leaf == 6:
                    check(
                        c not in obstacles[i] and (j is None or nxt not in obstacles[j]),
                        "真实边段被固定设施截断",
                    )
                check(
                    c in parts[i] and (nxt in parts[j] if j is not None else nxt not in set_parent),
                    "合同段落在错误邻居",
                )
            if j is not None:
                a, b = (i, j) if io == "出" else (j, i)
                common = tuple(t + q["框"][d % 2] for t in s["slots"])
                counter = sends if io == "出" else receives
                counter[a, b, it, rate, common] += s["n"]
            else:
                if max_leaf:
                    r = outer[s["outer"]]
                    check(
                        (r["side"], r["io"], r["item"], r["rate"]) == (side, io, it, rate),
                        "继承错货速",
                    )
                    bound = set(r["slots"])
                    check(
                        all(t + q["框"][d % 2] - parent["框"][d % 2] in bound for t in s["slots"]),
                        "子段越过父段",
                    )
                    exposed[s["outer"]] += s["n"]
                else:
                    exposed[side, io, it, rate] += s["n"]
        check(
            counts == Counter((p["边"], p["向"], p["货"], p["速"]) for p in q["过界带"]),
            "段配额与合同不合",
        )
    check(sends == receives and plan["cross"] == sum(sends.values()), "局部跨带重复或漏计")
    check(corridors <= 2, "走廊块超过两个")
    target = (
        {j: r["n"] for j, r in enumerate(outer)}
        if max_leaf
        else Counter((p["边"], p["向"], p["货"], p["速"]) for p in parent["过界带"])
    )
    check(exposed == target, "父段与所有子段的汇总不符")


class UnlimitedPower(Block):
    def machines(self):
        # Deliberately supply every cell only for the machine coverage predicate.
        self.existing = list(self.grid)
        super().machines()
        self.existing = []


def cold(rule, external, seconds):
    q = rule["q"]
    b = (
        Block(q, False, direct=True, outside=True)
        if external
        else UnlimitedPower(dict(q, 允许新桩=False), False, direct=True)
    )
    if external:
        check(b.outside, "原生外桩未启用")
        for row in rule["segments"]:
            d = SIDES.index(row["side"])
            tag = b.tags[row["item"], row["rate"]]
            z = [
                v
                for _, c, face, io, item, v in b.pins
                if (face, io, item) == (d, row["io"], tag)
                and c[d % 2] - q["框"][d % 2] in row["slots"]
            ]
            b.m.add(sum(z) == row["n"])
    # Unlimited power uses only the per-face counts in the original contract.
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.random_seed = 1009
    s.parameters.max_time_in_seconds = seconds
    return s.status_name(s.solve(b.m))


def replay_historical_guard(parent, outer, plan, i, rule):
    # Exercise actual cut installation on the delivered fixed point. Other
    # child inventories and all unrelated interface decisions remain free.
    from split_u import LeafAllocation
    from common_u import solve

    joint = LeafAllocation(parent, outer, len(plan["blocks"]), plan["topology"])
    q = plan["blocks"][i]
    for z, v in zip(joint.layout.cuts, plan["knives"]):
        joint.m.add(z == v)
    for k, z in joint.counts[i].items():
        joint.m.add(z == q["规格"].get(k, 0))
    for face, io, it, rate, qty in rule["face"]:
        joint.m.add(sum(joint.ports[i][(it, rate), SIDES.index(face), io]) == qty)
    joint.m.add(sum(sum(vs) for vs in joint.ports[i].values()) == len(q["过界带"]))
    _, before = solve(joint.m, monotonic() + 15, 317, 1, first=True)
    check(before in ("FEASIBLE", "OPTIMAL"), "原提案在未加旧割时未复现")
    joint.install_rules([rule])
    _, after = solve(joint.m, monotonic() + 15, 317, 1, first=True)
    check(after == "INFEASIBLE", "旧永久割未阻断同一合同")
    return dict(before=before, after=after, frame=q["框"])


def replay_learned(batchdir):
    previous = {}
    retested = {}
    previous_dir = RUN / "修后全时"
    if previous_dir != batchdir:
        for path in previous_dir.glob("*/永久叶割.jsonl"):
            for row in map(json.loads, path.read_text().splitlines()):
                rule = row["rule"]
                previous[signature(rule["q"])] = rule
    prior_overlap = asks_with_cuts = guard_checks = 0
    for casefile in batchdir.glob("*/参数.json"):
        if read(casefile).get("policy") != "定法A六台":
            continue
        library = set()
        width = None
        case = casefile.parent
        for outer in map(json.loads, (case / "外循环.jsonl").read_text().splitlines()):
            if width != outer["width"]:
                library.clear()
                width = outer["width"]
            folder = case / f'轮{outer["turn"]:04}'
            for region in sorted(folder.glob("区*"), key=lambda f: int(f.name[1:])):
                journal = region / "内循环.jsonl"
                if not journal.exists():
                    continue
                fresh = set()
                for attempt in map(json.loads, journal.read_text().splitlines()):
                    if "checks" not in attempt:
                        continue
                    plan = read(region / f'内{attempt["turn"]:02}' / "分法.json")
                    keys = [signature(q) for q in plan["blocks"]]
                    if library | fresh:
                        asks_with_cuts += 1
                        guard_checks += len(keys)
                    check(not ((library | fresh) & set(keys)), "分法仍含此前已生效的永久叶割")
                    prior_overlap += sum(k in previous for k in keys)
                    for i, k in enumerate(keys):
                        if k in previous and k not in retested:
                            top = read(folder / "一级.json")
                            j = int(region.name[1:])
                            retested[k] = replay_historical_guard(
                                top["blocks"][j], top["segments"][j], plan, i, previous[k]
                            )
                    for c in attempt["checks"]:
                        if any(
                            z["mode"] == "free" and z["status"] == "INFEASIBLE" for z in c["asked"]
                        ):
                            fresh.add(keys[c["i"]])
                stored = {signature(r["q"]) for r in read(region / "区域结果.json")["cuts"]}
                check(stored == fresh, "区内回写割与严格证否记录不合")
                library.update(fresh)
    return dict(
        previous=len(previous),
        previous_proposal_hits=prior_overlap,
        historical_guard_replays=retested,
        guarded_plans=asks_with_cuts,
        guarded_leaves=guard_checks,
    )


def audit(batch):
    if Path(batch).name != batch or batch in ("", ".", ".."):
        raise ValueError("批次名须为一层")
    batchdir = RUN / batch
    results = []
    truths = set()
    adopted = set()
    mapped_dirs = set()
    sources = defaultdict(set)
    uses = []
    for name in ("sealed.json", "封口.json"):
        for f in sorted(RUN.rglob(name)):
            q, seen, line = check_map(f)
            results.append(line)
            mapped_dirs.add(f.parent)
            adopted.add(digest(seen))
            truths.add(signature(q))
            group = next(
                (p for p in f.parents if p.name.startswith("内") and p.name[1:].isdigit()),
                f.parent.parent,
            )
            for pos in pole_coords(seen):
                sources[group, pos].add(tuple(q["框"]))
            for pos in seen.get("现有桩", []):
                uses.append((group, tuple(pos), q["框"]))
    for f in RUN.rglob("见证.json"):
        check(f.parent in mapped_dirs, "见证无相应模拟器复跑")
    for f in RUN.rglob("定稿叶.json"):
        check(all(digest(s) in adopted for s in read(f)), "对口采用了未经零步复查的叶")
    for f in RUN.rglob("施工.json"):
        check(f.parent in mapped_dirs, "裸施工未纳入独立复核")
    for group, pos, box in uses:
        check(
            any(real_neighbours(box, other) for other in sources[group, pos]),
            "借桩缺同场供方实物 " + str(pos),
        )
    proposals = child_plans = 0
    for rootfile in sorted(batchdir.glob("*/轮*/一级.json")):
        root = read(rootfile)
        validate_split(root["parent"], [], root)
        proposals += 1
        params = read(rootfile.parents[1] / "参数.json")
        cap = 6 if params.get("policy") == "定法A六台" else 8
        if cap == 6:
            for q in root["blocks"]:
                if "核心" not in q:
                    continue
                x, y = q["核心"]["位置"]
                ring = rect_cells([x - 1, y - 1, 11, 11])
                check(
                    ring <= rect_cells(q["框"]) and any(SHAPE[k] == 0 for k in q["规格"]),
                    "一级未传递核心净空及小机库存",
                )
                for name, box in geometry(q):
                    if name != "协议核心":
                        check(not ring & rect_cells(box), "一级固定件侵入核心净空")
        for subfile in rootfile.parent.glob("区*/内*/分法.json"):
            i = int(subfile.parents[1].name[1:])
            validate_split(root["blocks"][i], root["segments"][i], read(subfile), cap)
            child_plans += 1
    main_calls = join_calls = 0
    intervals = []
    for paramsfile in batchdir.glob("*/参数.json"):
        params = read(paramsfile)
        ended = (paramsfile.parent / "结果.json").stat().st_mtime_ns
        intervals.append((paramsfile.stat().st_mtime_ns, ended, set(params["cpus"])))
    peak = 0
    for t, _, _ in intervals:
        active = [cpus for a, b, cpus in intervals if a <= t <= b]
        occupied = set().union(*active)
        check(
            len(occupied) == sum(map(len, active)) and len(occupied) <= 12, "活跃案例席位重叠或超限"
        )
        peak = max(peak, len(occupied))
    for paramsfile in batchdir.glob("*/参数.json"):
        params = read(paramsfile)
        if params.get("policy") != "定法A六台":
            continue
        workers = params["workers"]
        check(workers == 3 and len(set(params["cpus"])) == 3, "正式案例席位不合")
        for logpath in paramsfile.parent.glob("轮*/区*/内循环.jsonl"):
            for record in map(json.loads, logpath.read_text().splitlines()):
                check(
                    record["workers"] == workers and record["cut_variables"] == record["m"] - 1,
                    "联合模型的线程或刀位变量数不合",
                )
                for probe in record.get("checks", []):
                    query = probe["asked"][0]
                    check(
                        query["request_limit"] == params["main_seconds"] == 12
                        and 9.9 <= query["budget"] <= 12.01,
                        "自由叶主问时限不合",
                    )
                    check(
                        all(z["workers"] == workers for z in probe["asked"]), "区内调用未独享三席"
                    )
                    main_calls += 1
                for note in record.get("join", []):
                    if isinstance(note, dict):
                        for query in note.get("st", []):
                            check(
                                query["request_limit"] == params["join_seconds"] == 10
                                and 7.9 <= query["budget"] <= 10.01
                                and query["workers"] == workers,
                                "对口重解资源不合",
                            )
                            join_calls += 1
    combinations = 0
    for f in batchdir.glob("*/外循环.jsonl"):
        measured = []
        from experiment import CASES

        expected_width = CASES[read(f.parent / "参数.json")["case"]][1]
        for r in map(json.loads, f.read_text().splitlines()):
            joined_full = (f.parent / f'轮{r["turn"]:04}' / "合拢/全厂/封口.json").is_file()
            check(
                r["width"] == expected_width and r["accepted"] == joined_full, "缩列或整图登记不合"
            )
            if joined_full:
                measured.append(
                    dict(
                        turn=r["turn"],
                        width=r["width"],
                        height=r["height"],
                        area=r["width"] * r["height"],
                    )
                )
                expected_width -= 1
            if "cross_macro" not in r:
                continue
            level = read(f.parent / f'轮{r["turn"]:04}' / "一级.json")
            check(level["cross"] == r["cross_macro"], "一级跨带账不符")
            for i, best in enumerate(r["states"]):
                if best is None:
                    continue
                folder = RUN / best["path"]
                sub = read(folder / "分法.json")
                owner = folder.parents[1] / "一级.json"
                if owner == f.parent / f'轮{r["turn"]:04}' / "一级.json":
                    check(folder.parent.name == f"区{i}", "区域身份不符")
                else:
                    before = read(owner)
                    j = int(folder.parent.name[1:])
                    check(
                        (before["blocks"][j], before["segments"][j])
                        == (level["blocks"][i], level["segments"][i]),
                        "大区缓存合同改变",
                    )
                qs = sub["blocks"]
                good = sorted(
                    j for j in range(len(qs)) if (folder / f"叶{j}" / "见证.json").exists()
                )
                check(
                    good == best["verified"]
                    and len(good) == best["passed"]
                    and len(qs) == best["total"]
                    and sum(count(qs[j]) for j in good) == best["machines"]
                    and sub["cross"] == best["cross"],
                    "同轮叶覆盖与落盘实物不符",
                )
                check(best["joined"] == (folder / "对口/大区/封口.json").exists(), "拼区计数不符")
                combinations += 1
        check(measured == read(f.parent / "结果.json")["successes"], "最小已验整图面积登记不符")
    macro_cold = []
    for f in sorted(batchdir.glob("*/永久大区割.jsonl")):
        for r in map(json.loads, f.read_text().splitlines()):
            cut = r["rule"]
            m = cp.CpModel()
            w, h = cut["size"]
            xs, ys = [], []
            for n, (aw, ah) in zip(cut["shape"], SIZES3):
                for _ in range(n):
                    rot = m.new_bool_var("rotate")
                    for a, b, limit, intervals in [(aw, ah, w, xs), (ah, aw, h, ys)]:
                        start = m.new_int_var(0, limit, "")
                        end = m.new_int_var(0, limit, "")
                        intervals.append(m.new_interval_var(start, a + (b - a) * rot, end, ""))
            m.add_no_overlap_2d(xs, ys)
            solver = cp.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.max_time_in_seconds = 60
            st = solver.status_name(solver.solve(m))
            check(st == "INFEASIBLE", "大区裸装割冷核未证否")
            macro_cold.append(cut)
    rules = {}
    origin = {}
    for f in sorted(batchdir.glob("*/永久叶割.jsonl")):
        for line in f.read_text().splitlines():
            event = json.loads(line)
            rule = event["rule"]
            ident = signature(rule["q"])
            expected = digest([rule["fixed"], sorted(rule["spec"].items()), sorted(rule["face"])])
            check(ident == expected, "割的守卫与重建题不符")
            rules[ident] = rule
            origin[ident] = [f.parent.name, event["turn"], event["i"]]
    check(not (set(rules) & truths), "真图命中永久割")
    check(len(rules) >= 25, "正式永久割不足 25 条")
    sample = Random(317).sample(sorted(rules), 25)
    tests = []
    for ident in sample:
        begin = monotonic()
        res = []
        for external in (True, False):
            for limit in (5, 20, 90):
                status = cold(rules[ident], external, limit)
                if status != "UNKNOWN":
                    break
            check(status == "INFEASIBLE", "冷解未重现严格证否 " + ident + " " + status)
            res.append(status)
        tests.append(
            dict(
                id=ident,
                origin=origin[ident],
                outside=res[0],
                free=res[1],
                seconds=monotonic() - begin,
            )
        )
    audit = dict(
        feedback=replay_learned(batchdir),
        maps=results,
        positive_contracts=len(truths),
        false_hits=0,
        external_references=len(uses),
        proposals=proposals,
        child_plans=child_plans,
        region_snapshots=combinations,
        peak_seats=peak,
        main_queries=main_calls,
        local_join_queries=join_calls,
        macro_cold=macro_cold,
        unique_cuts=len(rules),
        cold=tests,
    )
    output(batchdir / "独立复核.json", audit)
    print(
        json.dumps(
            dict(
                maps=len(results),
                joined_raw=sum(r["bare"] for r in results),
                cuts=len(rules),
                sample=len(tests),
                false_hits=0,
            ),
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("batch")
    audit(p.parse_args().batch)
