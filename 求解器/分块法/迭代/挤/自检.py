"""在已知正例上钉住原机位、桩与线路，检查补强和重分界没有漏掉正例。"""

import argparse
from leaf import RUN, cost, fixed, output, poses, read
from contracts import external_work
from model import Block, cp
from hint import hint
from strength import strengthen
from 起图 import original
from relax import merges, merge_witness
from territory import territory
from fit import seal
from joint_power import solve_joint, physical


def selfcheck(root):
    d = root / "模型自检"
    results = []
    for n in ("前后工段", "整线横排", "工序纵列", "44台"):
        if n == "44台":
            base = root / n / "基本/接受-00"
            p, ss = read(base / "分法.json"), read(base / "叶见证.json")
        else:
            p, ss = original(n)
        keys = (
            list(p["叶"]) if n != "44台" else ["田0", "收0", "配0", "道0", "前0", "后0"]
        )
        for k in keys:
            s = ss[k]
            q = fixed(p["叶"][k], s)
            b = Block(q, False, True, False, True)
            strengthen(b)
            hint(b, dict(s, 新立桩=poses(s)))
            b.m.add(sum(b.track.values()) + 4 * sum(b.poles.values()) == cost(s))
            solver = cp.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.fix_variables_to_their_hinted_value = True
            solver.parameters.max_time_in_seconds = 15
            st = solver.solve(b.m)
            assert st in (cp.FEASIBLE, cp.OPTIMAL), (n, k, solver.status_name(st))
            results.append(
                dict(
                    检查="补强固定原见证",
                    案例=n,
                    叶=k,
                    附加占格=cost(s),
                    CP=solver.status_name(st),
                )
            )
    p, ss = original("前后工段")
    for cross in (False, True):
        target = d / ("联合跨桩" if cross else "联合本块供电")
        target.mkdir(parents=True, exist_ok=True)
        table = {k: fixed(q, ss[k]) for k, q in p["叶"].items()}
        s, r = solve_joint(p, target, 60, cross, table, ss)
        assert s and r["结果"] == "零步通过"
        results.append(
            dict(检查=target.name, 实际靠外桩=r["实际靠外桩的设备"], CP=r["CP"])
        )
    tag, t = next((tag, t) for tag, t in merges(p) if tag == "并块 L0+R0")
    k = tag.split(" ", 1)[1]
    s = merge_witness(p, t, ss)
    target = d / "原图同图并块"
    target.mkdir(exist_ok=True)
    seal(target, t, s)
    physical(target, t, s, True)
    v, members = territory(p, t, k, 0, 0, 0)
    from 借格 import check

    cross, _ = check(target, p, t, k, v, members, s)
    for kind, settings in [
        ("固定直边", dict(v, 定格=cross)),
        ("可动直边的零活动范围", dict(v, 曲线活动范围=0)),
    ]:
        target = d / kind
        target.mkdir(exist_ok=True)
        out, r = solve_joint(
            t,
            target,
            60,
            False,
            {a: fixed(q, s[a]) for a, q in t["叶"].items()},
            s,
            territories={k: settings},
        )
        assert out and r["结果"] == "零步通过"
        actual = dict(v, 曲线=r.get("曲线", {}).get(k, [v["分割"]] * v["高"]))
        check(target, p, t, k, actual, members, out)
        results.append(dict(检查=kind, CP=r["CP"]))
    output(d / "汇总.json", results)
    print(len(results), "项通过")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=external_work, default=RUN)
    selfcheck(ap.parse_args().root)
