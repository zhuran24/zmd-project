"""为跨桩联合占格加时。先在免供电但实桩占位的各叶求条件运输下界。"""

import argparse
import math
from leaf import RUN, cost, fixed, output, read
from contracts import external_work
from model import cp
from joint_power import Borrow, solve_joint, physical
from strength import strengthen
from fit import seal
from 账表 import controls, strict_states


def measure(root, name, seconds, workers):
    ref = controls(root, name, strict_states(root, name)[-1])["跨块供电"]
    d = root / ref["最好图"]
    prior = d / "压占格复验"
    dest = d / "压占格复验-2"
    dest.mkdir(exist_ok=True)
    p, ss = read(prior / "分法.json"), read(prior / "叶见证.json")
    old = read(prior / "用地.json")["附加占格总界"]
    if old[0] == old[1]:
        return
    qs = {k: fixed(q, ss[k]) for k, q in p["叶"].items()}
    out = {}
    for k, q in qs.items():
        floors = []
        for count in range(3):
            b = Borrow(q, False, True, False, False)
            b.m.add(sum(b.poles.values()) == count)
            strengthen(b)
            b.m.minimize(sum(b.track.values()))
            s = cp.CpSolver()
            s.parameters.num_workers = 1
            s.parameters.linearization_level = 2
            s.parameters.max_time_in_seconds = 12
            st = s.solve(b.m)
            floors.append(
                dict(
                    至少内桩=count,
                    CP=s.status_name(st),
                    带桥下界=math.ceil(s.best_objective_bound),
                )
            )
            if st == cp.INFEASIBLE:
                break
        out[k] = floors
        output(dest / "条件带桥下界.json", out)
    new, r = solve_joint(
        p, dest, seconds, True, qs, ss, workers=workers, minimize=True, lower_floors=out
    )
    assert r["CP"] != "INFEASIBLE"
    if new:
        ss = new
    acc = seal(dest, p, ss)
    acc.update(physical(dest, p, ss))
    acc["附加占格总界"] = [
        max(old[0], r.get("附加占格下界", 0)),
        sum(cost(s0) for s0 in ss.values()),
    ]
    assert acc["附加占格总界"][0] <= acc["附加占格总界"][1] <= old[1]
    output(dest / "用地.json", acc)
    print(name, acc["附加占格总界"], acc["占格"], flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=500)
    ap.add_argument("--workers", type=int, default=3)
    a = ap.parse_args()
    if not 1 <= a.workers <= 12:
        ap.error("工作线程需在 1 到 12 之间")
    measure(a.root, a.name, a.seconds, a.workers)
