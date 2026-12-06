"""为分级抽检增加冷出的 A 合同。给上层较紧外框，仍由它决定全部切线、台数和物流。"""

import argparse
from time import monotonic
from modules import CASES, batch, output, parent, solve
from master import Master


def collect(n, root, budget, seed, dense=False):
    _, w, h, k, _ = CASES[n]
    dest = root / f"{n}-wide"
    dest.mkdir(parents=True, exist_ok=False)
    end = monotonic() + budget
    index = 0
    while monotonic() < end:
        method = ("A1", "A2")[index % 2]
        width = w - 1 - (index // 2) % max(2, w // 4)
        index += 1
        a = Master(parent(n, width, h), k, method)
        if dense:
            # 按几何密度、借道分层抽合同，成员和每种台数仍由 A 决定。
            i = (index // 2) % k
            a.m.add(sum(a.shape[i]) >= 2)
            a.m.add(5 * a.g.get(("area", i)) <= 6 * a.body[i] + 5 * a.fixed[i] + 25)
            witnesses = []
            for tag in a.tags:
                incoming = sum(
                    sum(vs) for (t, d, io), vs in a.ports[i].items() if t == tag and io == "进"
                )
                z = a.flag()
                a.m.add(incoming > sum(a.demand[i][tag])).only_enforce_if(z)
                witnesses.append(z)
            a.m.add_bool_or(witnesses)
        s, st = solve(a.m, min(1.8, end - monotonic()), seed + index)
        if st in ("OPTIMAL", "FEASIBLE"):
            p, raw = a.plan(s)
            output(dest / f"轮-{index:04d}" / "提案.json", p)
        if index > 1000:
            break


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("n", type=int, choices=CASES)
    ap.add_argument("--budget", type=float, default=90)
    ap.add_argument("--batch", default="紧框抽检题源")
    ap.add_argument("--seed", type=int, default=413)
    ap.add_argument("--dense", action="store_true")
    args = ap.parse_args()
    collect(args.n, batch(args.batch), args.budget, args.seed, args.dense)
