"""整图退回以后沿实口改配同货，撤掉不接任何设备或父口的闭环，再按新合同独立验叶、合表、拼接。"""

from collections import Counter, defaultdict
from copy import deepcopy
from time import monotonic
from grouping import describe, network, read, output
from common import SIDES, step, InvalidCandidate, FixtureFailure
from contracts import normalized
from compress import body
from leaf import record, lean
from fit import seal, good_segments
from assemble import Rejected
from plans import rebuild
from frontier import add_shape
from certify import certify
from measure import rows, trace_whole
from rejection import recover


def rewired(original, p, ss, trace):
    members = original["成员"]
    abstracts = {}
    walls = {v["起"]: i for i, v in enumerate(p["父"].get("墙口", []))}
    wall_id = {}
    for k, s in ss.items():
        by_spec = defaultdict(list)
        for obj in s["施工清单"]["施工"]:
            typ = obj["种类"][0]
            if typ == "制造":
                spec = obj["名"].rsplit("/", 1)[-1].split("@")[0].split(".")[0]
                by_spec[spec].append(obj["名"])
            elif typ == "仓库取货口":
                abstracts[obj["名"]] = "墙"
                wall_id[obj["名"]] = walls[obj["位置"][1] - p["父"]["框"][1]]
        for spec, names in by_spec.items():
            copies = [u for u in members[k] if u.rsplit("/", 1)[0] == spec]
            abstracts.update(zip(sorted(names), sorted(copies), strict=True))
        for r in s["实际格位"]:
            abstracts[r["名"]] = r["边"]
    slot = defaultdict(list)
    for a, b, it, i, j in original["逐口"]:
        slot[a, it, 0].append(i)
        slot[b, it, 1].append(j)
    for nums in slot.values():
        nums.sort(reverse=True)
    pairs = []
    flows = Counter()
    routes = []
    for line in trace["整段线路"]:
        it = line["货"]
        a, b = abstracts[line["从"]], abstracts[line["到"]]
        if a == "墙":
            src = wall_id[line["从"]]
            slot[a, it, 0].remove(src)
        else:
            src = slot[a, it, 0].pop()
        pairs.append([a, b, it, src, slot[b, it, 1].pop()])
        path = line["叶序"][:]
        if a in SIDES:
            path.insert(0, a)
        if b in SIDES:
            path.append(b)
        for u, v in zip(path, path[1:]):
            flows[u, v, it] += 1
        routes.append([it, path])
    assert not any(slot.values())
    for end in (0, 1):
        sig = lambda v: (v[end], v[3 + end], v[2])
        assert Counter(map(sig, pairs)) == Counter(map(sig, original["逐口"]))
    n = sum(len(g) for g in members.values())
    _, units, _ = network(n)
    g = describe(
        original["父"],
        units,
        pairs,
        list(members.values()),
        "按失败图端到端重配",
        original["叶上限"],
        original["种子"],
    )
    proposal = deepcopy(p)
    proposal["线路"] = [[*k, n] for k, n in sorted(flows.items())]
    return g, rebuild(proposal), routes


def certify_kept(q, s, skip, d):
    from fixture_retry import mixed_fixture

    q = normalized(q)
    doc = s["施工清单"]
    seed = {v[1]: v[-1] for v in doc["开局"] if v[0] == "指向"}
    units = {v["名"]: body(v, seed) for v in doc["施工"] if "名" in v}
    remaining = [r for i, r in enumerate(s["线路"]) if i not in skip]
    ends = {r[field] for r in remaining for field in ("从", "到")}
    pins = [r for r in s["实际格位"] if r["名"] in ends]
    unused = list(range(len(q["过界带"])))
    for r in pins:
        j = next(
            i for i in unused if all(r.get(f) == v for f, v in q["过界带"][i].items())
        )
        unused.remove(j)
        di = SIDES.index(r["边"])
        x, y = step(tuple(r["位置"]), di)
        units[r["名"]] = dict(
            kind="边口", name=f"界{j}", x=x, y=y, d=di, pin=j, active=True, virtual=True
        )
    assert not unused
    ids = {name: i for i, name in enumerate(units)}
    nets = [
        (ids[r["从"]], ids[r["到"]], r["货"], r["速"], list(map(tuple, r["路径"])))
        for r in remaining
    ]
    bodies = list(units.values())
    direct = {bodies[b]["pin"] for a, b, it, rate, path in nets if len(path) == 2}
    output(d / "题目.json", q)
    output(d / "候选.json", dict(bodies=bodies, nets=nets))
    sol = lean(
        certify(
            q,
            False,
            bodies,
            nets,
            d,
            30,
            17,
            make_fixture=lambda p, ps, seed: mixed_fixture(p, ps, direct),
            allow_fixture_corners=True,
        )
    )
    output(d / "见证.json", sol)
    return sol


def merge(tree, tables):
    if isinstance(tree, str):
        return tables[tree]
    axis, a, b = tree
    u = merge(a, tables)
    v = merge(b, tables)
    assert u[1 - axis] == v[1 - axis]
    return add_shape(axis, u, v)


def run(args, trial_type):

    source = args.cycle_retry
    name = f"{args.n}{args.mode}"
    if not source.is_dir() or source.name != name:
        raise ValueError("须提供该题自动搜索的轮账目录")
    original = read(source / "分组.json")
    trial = trial_type(args.root, name, original, args)
    base = trial.base
    if (base / "首次.json").exists():
        d = base / read(base / "首次.json")["目录"]
        if args.squeeze_budget:
            trial.squeeze(read(d / "分法.json"), read(d / "叶见证.json"))
        return
    if (base / "逐轮.jsonl").exists():
        raise ValueError("单批消环用独立目录")
    journal = rows(source / "逐轮.jsonl")
    if not journal:
        raise ValueError("来源还没有完成的上层回话")
    output(base / "分组.json", original)
    output(base / "切割树目录.json", read(source / "切割树目录.json"))
    output(
        base / "取题.json",
        dict(来源批=source.parent.name, 来源题=name, 截至轮=journal[-1]["轮"]),
    )
    root_table = []
    end = monotonic() + args.budget
    for previous in journal:
        if monotonic() >= end:
            break
        ix = previous["轮"]
        if previous["结果"] == "正式零步通过" or not any(
            f["状态"] == "拼验未过" for f in previous["失败"]
        ):
            continue
        if not (source / f"轮-{ix:05d}" / "施工.json").exists():
            continue
        old, ss, refs = recover(source.parent, name, ix)
        if len(ss) != len(old["叶"]):
            continue
        trace = trace_whole(old, ss)
        if not trace["孤立运输环"]:
            continue
        g, p, paths = rewired(original, old, ss, trace)
        removed = defaultdict(set)
        for z in trace["孤立运输环"]:
            for k, i in z["逐叶线号"]:
                removed[k].add(i)
        trial.round += 1
        d = base / f"轮-{trial.round:05d}"
        output(d / "提案.json", p)
        output(d / "端到端与环.json", trace)
        output(d / "路由.json", paths)
        output(base / "分组.json", g)
        output(d / "分组.json", g)
        chosen = {}
        updates = []
        fail = []
        tables = {}
        for k, q in p["叶"].items():
            dest = d / "叶" / k
            ref = str(dest.relative_to(args.root))
            try:
                sol = certify_kept(q, ss[k], removed[k], dest)
            except (
                InvalidCandidate,
                FixtureFailure,
                ValueError,
                AssertionError,
            ) as exc:
                status = "没结论"
                fail.append(dict(叶=k, 状态=status, 原因=repr(exc), 记录=ref))
            else:
                assert good_segments(p, k, sol)
                status = "摆出"
                chosen[k] = sol
                tables[k] = tuple(q["框"][2:])
            output(
                dest / "结果.json",
                dict(状态=status, 来源叶=refs[k], 删去本块线号=sorted(removed[k])),
            )
            record(
                d / "叶调用.jsonl",
                dict(叶=k, 阶段="按新合同重造实物", 结果=status, 复用=False, 记录=ref),
            )
            record(
                base / "宽高表.jsonl",
                dict(合同=q, 状态=status, 档=0, 见证原框=q["框"], 记录=ref),
            )
            updates.append(
                dict(
                    叶=k,
                    宽高=q["框"][2:],
                    范围="自由合同",
                    原="由先前实物重定",
                    新=status,
                    记录=ref,
                )
            )
        if len(chosen) == len(p["叶"]):
            shape = merge(previous["树"], tables)
            assert list(shape) == p["父"]["框"][2:]
            root_table.append(
                dict(
                    树号=previous["树号"],
                    树=previous["树"],
                    宽=shape[0],
                    高=shape[1],
                    来源轮=ix,
                )
            )
            try:
                seal(d, p, chosen)
            except (
                InvalidCandidate,
                FixtureFailure,
                Rejected,
                ValueError,
                AssertionError,
            ) as exc:
                fail.append(dict(状态="拼验未过", 原因=repr(exc)))
        crossing = sum(c for a, b, it, c in p["线路"] if a in p["叶"] and b in p["叶"])
        passthrough = sum(
            len([v for v in path[1:-1] if v in p["叶"]]) for it, path in paths
        )
        row = dict(
            轮=trial.round,
            档=0,
            树号=previous["树号"],
            跨度=previous["跨度"],
            带厚=previous["带厚"],
            父框=p["父"]["框"][2:],
            树=previous["树"],
            分组数=len(p["叶"]),
            切断=g["组间切断"],
            过缝=crossing,
            路过=passthrough,
            分法变动={k: q["框"] for k, q in p["叶"].items()},
            线路变化=p["线路"],
            改表=updates,
            失败=fail,
            来源轮=ix,
            消去环数=len(trace["孤立运输环"]),
            结果="未拼成" if fail else "正式零步通过",
        )
        output(d / "回话.json", row)
        record(base / "逐轮.jsonl", row)
        output(base / "回话根表.json", root_table)
        print(
            trial.round,
            "来源",
            ix,
            "消环",
            row["消去环数"],
            p["父"]["框"][2:],
            row["结果"],
            flush=True,
        )
        if not fail:
            output(
                base / "首次.json",
                dict(轮=trial.round, 来源轮=ix, 目录=d.name, 父框=p["父"]["框"]),
            )
            if args.squeeze_budget > 0:
                trial.squeeze(p, chosen)
            return
    output(
        base / "搜索停止.json",
        dict(轮数=trial.round, 状态="没结论", 原因="未从可还原的退回实物获得合格父图"),
    )
