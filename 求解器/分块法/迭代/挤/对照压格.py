"""把终局放宽对照中更小的见证也按固定接口压占格。跨桩时最小化父框内全部实际桩格。"""

import argparse
from leaf import RUN, cost, output, read
from contracts import external_work
from fit import Fit, seal
from joint_power import physical, solve_joint
from 账表 import controls, strict_states
from 借格 import check


def measure(root, n, seconds):
    row = strict_states(root, n)[-1]
    for mode, c in controls(root, n, row).items():
        if not c["最好图"]:
            continue
        d = root / c["最好图"]
        dest = d / "压占格复验"
        if (dest / "用地.json").exists():
            continue
        dest.mkdir(exist_ok=True)
        p, ss = read(d / "分法.json"), read(d / "叶见证.json")
        if mode == "跨块供电":
            table = read(d / "定格合同.json")
            # Match the hint's per-pin ordering to the model's full fixed contract.
            ssnew, r = solve_joint(p, dest, seconds, True, table, ss, minimize=True)
            if r["CP"] == "INFEASIBLE":
                raise AssertionError("原图给出该固定合同的可行上界")
            if ssnew:
                ss = ssnew
            acc = seal(dest, p, ss)
            acc["附加占格总界"] = [
                r.get("附加占格下界", 0),
                sum(cost(s) for s in ss.values()),
            ]
        else:
            fit = Fit(root, dest, 30, min_seconds=seconds)
            curve = d / "实际分区.json"
            if curve.exists():
                k = c["末次"]["对叶"]
                v = dict(read(curve), 定格=c["末次"]["内部定口"])
                fit.electric[k] = dict(territory=v)
            multi = d / "多段实界.json"
            if multi.exists():
                info = read(multi)
                for name, geo in info["分区"].items():
                    fit.electric[name] = dict(
                        territory=dict(geo, 定格=info["内部定口"][name])
                    )
            acc = fit.minimize(p, ss)
            if multi.exists():
                from territory import regions

                original = read(d / "原叶.json")
                own = {}
                members = {}
                for name, geo in info["分区"].items():
                    a, b = name.split("+")
                    i = geo["轴"]
                    members[name] = sorted(
                        (a, b), key=lambda k: original["叶"][k]["框"][i]
                    )
                    start = p["叶"][name]["框"][:2]
                    own.update(
                        {
                            c: members[name][side]
                            for c, side in regions(*start, geo).items()
                        }
                    )
                for name, geo in info["分区"].items():
                    _, local = check(
                        dest, original, p, name, geo, members[name], ss, own
                    )
                acc["曲边分叶用地"] = local
            if curve.exists():
                original = read(d / "原叶.json")
                a, b = k.split("+")
                f = original["叶"][a]["框"]
                g = original["叶"][b]["框"]
                members = [a, b] if f[v["轴"]] < g[v["轴"]] else [b, a]
                _, local = check(dest, original, p, k, v, members, ss)
                acc["曲边分叶用地"] = local
        acc.update(physical(dest, p, ss, mode != "跨块供电"))
        output(dest / "用地.json", acc)
        print(n, mode, acc["占格"], flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name", nargs="+")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=300)
    a = ap.parse_args()
    for n in a.name:
        measure(a.root, n, a.seconds)
