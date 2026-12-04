"""对终局直接缩线的证词做放宽复验，记录一格方向上的障碍和反事实，不外推全局最小。"""

import argparse
import itertools
import os
import json
from collections import Counter, defaultdict
from leaf import RUN, key, normalized, output, read, run
from model import cp, loads
from contracts import SPECS, SIZES, geometry, rect_cells, external_work
from joint_power import Borrow


def raw_boxes(q):
    x, y, w, h = q["框"]
    m = cp.CpModel()
    cover = defaultdict(list)
    blocked = set().union(*(rect_cells(r) for _, r in geometry(q)))
    specs = Counter()
    for k, n in q["规格"].items():
        specs[SIZES[SPECS[k]["机型"]]] += n
    for dims, n in specs.items():
        opts = []
        for a, b in sorted({dims, dims[::-1]}):
            for i in range(x, x + w - a + 1):
                for j in range(y, y + h - b + 1):
                    cells = rect_cells([i, j, a, b])
                    if cells & blocked:
                        continue
                    v = m.new_bool_var("")
                    opts.append(v)
                    for c in cells:
                        cover[c].append(v)
        m.add(sum(opts) == n)
    for vs in cover.values():
        m.add_at_most_one(vs)
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = 5
    return s.status_name(s.solve(m))


def deduct(q):
    pins = q["过界带"]
    items = {r["货"] for r in pins}
    factors = []
    through = {}
    for it in sorted(items):
        ind = [
            [i for i, r in enumerate(pins) if r["货"] == it and r["向"] == io]
            for io in ("进", "出")
        ]
        local = [
            sum(n * loads(SPECS[k][io]).count((it, 20)) for k, n in q["规格"].items())
            for io in ("进货", "出货")
        ]
        local[1] += sum(r["数"] for r in q.get("墙口", []) if r["矿"] == it)
        forced = max(0, len(ind[1]) - local[1], len(ind[0]) - local[0])
        if not forced:
            continue
        assert forced <= min(map(len, ind))
        through[it] = forced
        for rows in ind:
            options = {}
            for seq in itertools.combinations(rows, forced):
                sig = tuple(sorted(pins[i]["边"] for i in seq))
                options.setdefault(sig, set(seq))
            factors.append(list(options.values()))
    variants = []
    for parts in itertools.product(*factors):
        removed = set().union(*parts)
        variants.append(
            dict(q, 过界带=[r for i, r in enumerate(pins) if i not in removed])
        )
    return through, variants


def without_power(root, q, sec):
    from leaf import model_key

    sig = key(model_key(q))
    d = root / "免桩诊断" / sig
    if (d / "结果.json").exists():
        last = read(d / "结果.json")
        if last["CP"] != "UNKNOWN" or (
            last["时限"] >= sec
            and (not os.getenv("SQUEEZE_FLOW_FEAS") or last.get("逐货补强"))
        ):
            return last
    output(d / "题目.json", q)
    b = Borrow(q, False, True, False, False)
    for z in b.poles.values():
        b.m.add(z == 0)
    use_flow = os.getenv("SQUEEZE_FLOW_FEAS") == "1"
    if use_flow:
        from strength import strengthen

        strengthen(b)
    s = cp.CpSolver()
    if use_flow:
        s.parameters.linearization_level = 2
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = sec
    st = s.solve(b.m)
    r = dict(
        CP=s.status_name(st),
        时限=sec,
        求解秒=s.wall_time,
        记录=str(d.relative_to(root)),
        逐货补强=use_flow,
    )
    if st in (cp.FEASIBLE, cp.OPTIMAL):
        from exact import decode

        body, nets, _ = decode(b, s)
        output(d / "无桩几何.json", dict(bodies=body, nets=nets))
    output(d / "结果.json", r)
    return r


def case(root, name, seconds):
    d = root / name / "基本"
    last = json.loads((d / "接受.jsonl").read_text().splitlines()[-1])
    rows = [json.loads(l) for l in (d / "尝试.jsonl").read_text().splitlines()]
    terminal = [r for r in rows if r["轮"] == last["轮"] + 1 and r["类别"] == "缩框"]
    terminal.sort(key=lambda r: 0 if r["结果"] == "公共边格组证无解" else 1)
    out = root / name / "终局诊断" / last["目录"]
    extra = (
        {r["动作"]: r["叶结论"] for r in read(out / "加时定边.json")}
        if (out / "加时定边.json").exists()
        else {}
    )
    answer = []
    for row in terminal:
        action = row["动作"].split("，")[0]
        if any(r["动作"] == action for r in answer):
            continue
        evidence = row.get("证据")
        z = dict(
            动作=action,
            框=row["宽高"],
            试验=row["目录"],
            结果=row["结果"],
            挡叶=row.get("挡叶"),
            证据=evidence,
        )
        if action in extra:
            z["加时定边"] = extra[action]
            negative = next((v for v in extra[action] if v["结果"] == "证无解"), None)
            if negative and not evidence:
                evidence = negative["证据"]
                z.update(证据=evidence, 挡叶=negative["叶"], 结果="加时定边证无解")
        if evidence:
            q = normalized(read(root / evidence / "题目.json"), True)
            physical = raw_boxes(q)
            through, vs = deduct(q)
            z.update(裸机身=physical, 必经=through)
            if physical == "INFEASIBLE":
                z["归因"] = "机身框"
            else:
                power = without_power(root, q, seconds)
                z["免桩"] = power
                comparisons = []
                for i, v in enumerate(vs) if through else ():
                    r, _ = run(root, out / "叶调用.jsonl", z["挡叶"], v, seconds)
                    r2 = without_power(root, v, seconds)
                    comparisons.append(
                        dict(去路过=r["状态"], 证据=r["记录"], 同时免桩=r2)
                    )
                z["去借道"] = comparisons
                belt = any(r["去路过"] == "摆出" for r in comparisons)
                pole = power["CP"] in ("FEASIBLE", "OPTIMAL")
                if belt and pole:
                    z["归因"] = "路过、桩各自均足够"
                elif belt:
                    z["归因"] = "路过"
                elif pole:
                    z["归因"] = "桩"
                elif (
                    not through
                    and power["CP"] == "INFEASIBLE"
                    or comparisons
                    and all(r["同时免桩"]["CP"] == "INFEASIBLE" for r in comparisons)
                ):
                    z["归因"] = "本组机口与框"
                elif any(
                    r["同时免桩"]["CP"] in ("FEASIBLE", "OPTIMAL") for r in comparisons
                ):
                    z["归因"] = (
                        "借道和桩须一起放宽"
                        if power["CP"] == "INFEASIBLE"
                        and all(r["去路过"] == "证无解" for r in comparisons)
                        else "借道与桩联合或未区分"
                    )
                else:
                    z["归因"] = "归因未判"
        else:
            proc = read(d / row["目录"] / "过程.json")
            z["定边状态"] = [v for v in proc["叶步"] if v["阶段"] == "不定格"]
            z["定格证词"] = sorted(
                {
                    a["证据"]
                    for a in row.get("对格", [])
                    if a.get("结果") == "证无解" and a.get("证据")
                }
            )
            if row["结果"] == "公共边格组证无解":
                z["归因"] = "接口整组已证无解"
                z["格组数"] = row["格组数"]
            else:
                z["归因"] = "定格组合" if z["定格证词"] else "没结论"
        answer.append(z)
        output(out / "逐刀.json", answer)
        print(name, action, z["归因"], flush=True)
    return answer


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name", nargs="+")
    ap.add_argument("--seconds", type=float, default=55)
    ap.add_argument("--root", type=external_work, default=RUN)
    a = ap.parse_args()
    for n in a.name:
        case(a.root, n, a.seconds)
