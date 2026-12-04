"""固定分地和流量，仅让上层求公共边的格位。叶的 INFEASIBLE 经假定核缩小后回给上层。"""

import time
from collections import Counter, defaultdict
from leaf import SIDES, output, record, translate
from fit import Fit, good_segments, line_counts, proposals, same, satisfies, seal
from plans import neighbours, segments
from squeeze import Experiment, cli, proposal_order
from model import Block, cp


class Slots:
    def __init__(self, p, preferred):
        self.m = m = cp.CpModel()
        self.qs = p["叶"]
        self.terms = defaultdict(dict)
        occupied = defaultdict(list)
        penalty = []
        for (a, b, it), n in sorted(line_counts(p).items()):
            if a not in self.qs or b not in self.qs:
                continue
            f, g = self.qs[a]["框"], self.qs[b]["框"]
            side, ts = next(
                (s, ts) for (nb, s), ts in neighbours(p, a).items() if nb == b
            )
            axis = int(side in "左右")
            opp = SIDES[(SIDES.index(side) + 2) % 4]
            want = {
                r["格"]
                for r in preferred.get(a, {}).get("过界带", [])
                if r["货"] == it and r["边"] == side and r["向"] == "出" and "格" in r
            }
            opts = []
            for t in ts:
                v = m.new_bool_var("")
                opts.append(v)
                occupied[tuple(sorted((a, b))), axis, t + f[axis]].append(v)
                self.terms[a][side, "出", it, 20, t] = v
                self.terms[b][opp, "进", it, 20, t + f[axis] - g[axis]] = v
                if t not in want:
                    penalty.append(v)
            m.add(sum(opts) == n)
        for vs in occupied.values():
            m.add_at_most_one(vs)
        m.minimize(sum(penalty))

    def ask(self):
        solver = cp.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_time_in_seconds = 1
        st = solver.solve(self.m)
        if st not in (cp.OPTIMAL, cp.FEASIBLE):
            return solver.status_name(st), {}
        return solver.status_name(st), {
            k: [sig for sig, v in vs.items() if solver.value(v)]
            for k, vs in self.terms.items()
        }

    def contract(self, q, wanted):
        loose = q["过界带"][:]
        pins = []
        for s, io, it, rate, t in wanted:
            r = dict(边=s, 向=io, 货=it, 速=rate)
            loose.remove(r)
            pins.append(dict(r, 格=t))
        return dict(q, 过界带=pins + loose)

    def cut(self, k, rows):
        self.m.add(sum(self.terms[k][tuple(sig)] for sig in rows) < len(rows))


def core(p, k, choices, b):
    """固定当前内部口的一组肯定假定；只返回真的得到 INFEASIBLE 的子集。"""
    flags = {}
    for ids, c, di, io, tag, z in b.pins:
        row = b.p["过界带"][ids[0]]
        axis = int(di % 2 == 1)
        flags[SIDES[di], io, row["货"], row["速"], c[axis] - b.p["框"][axis]] = z
    for s, io, it, lo, hi, n in segments(p, k):
        vals = [
            z
            for sig, z in flags.items()
            if sig[:3] == (s, io, it) and lo <= sig[-1] <= hi
        ]
        # Repeated equal constraints on reused model are avoided by the caller.
        if not getattr(b, "has_segments", False):
            b.m.add(sum(vals) == n)
    b.has_segments = True
    wanted = [tuple(a) for a in choices]
    if any(sig not in flags for sig in wanted):
        return wanted
    b.m.clear_assumptions()
    b.m.add_assumptions([flags[r] for r in wanted])
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = 2
    st = s.solve(b.m)
    if st != cp.INFEASIBLE:
        return wanted
    byid = {flags[r].index: r for r in wanted}
    return [byid[i] for i in s.sufficient_assumptions_for_infeasibility()]


def match(ex, old, p, oldss, d, seconds, end, cap):
    fit = Fit(ex.root, d, seconds, min_seconds=ex.args.min_seconds)
    for k, q in p["叶"].items():
        if not same(old, p, k):
            r, s = fit.ask(p, k, q, "不定格", seconds=seconds)
            if r["状态"] == "证无解":
                return None, dict(结果="定边证无解", 证据=r["记录"], 挡叶=k), fit
    master = Slots(p, proposals(old, p, oldss, "沿旧坐标"))
    blocks = {}
    oldposes = {
        k: translate(oldss[k], old["叶"][k]["框"], q["框"])
        for k, q in p["叶"].items()
        if same(old, p, k)
    }
    allproof = True
    hist = []
    ncuts = 0
    # Retry hard blocks early, so a wrong set of digits costs just one short rejection.
    failcount = Counter()
    for it in range(cap):
        if time.monotonic() >= end:
            break
        code, assigned = master.ask()
        if code == "INFEASIBLE":
            return (
                None,
                dict(
                    结果="公共边格组证无解" if allproof else "对格未成",
                    格组数=it,
                    对格=hist,
                    全部割有证明=allproof,
                    割数=ncuts,
                ),
                fit,
            )
        if not assigned:
            break
        chosen = {}
        tainted = False
        for k in sorted(p["叶"], key=lambda k: (-failcount[k], k)):
            q = master.contract(p["叶"][k], assigned.get(k, []))
            s = oldposes.get(k)
            if s and good_segments(p, k, s) and satisfies(q, s):
                chosen[k] = s
                continue
            r, s = fit.ask(p, k, q, "上层格组", segments=segments(p, k))
            if s:
                chosen[k] = s
                continue
            sig = assigned.get(k, [])
            if r["状态"] == "证无解":
                if k not in blocks:
                    blocks[k] = Block(p["叶"][k], False, True, False, False)
                clause = core(p, k, sig, blocks[k])
                master.cut(k, clause)
                ncuts += 1
            else:
                # This temporary skip is never promoted to a proof.
                clause = sig
                master.cut(k, clause)
                allproof = False
            failcount[k] += 1
            hist.append(
                dict(
                    方法=f"格组{it+1}",
                    挡叶=k,
                    结果=r["状态"],
                    证据=r["记录"],
                    原格=sig,
                    回话=clause,
                )
            )
            tainted = True
            break
        if not tainted:
            seal(d, p, chosen)
            hist.append(dict(方法=f"格组{it+1}", 结果="零步通过"))
            return (
                chosen,
                dict(结果="零步通过", 格组数=it + 1, 对格=hist, 割数=ncuts),
                fit,
            )
    return (
        None,
        dict(
            结果="对格未成",
            格组数=len(hist),
            对格=hist,
            割数=ncuts,
            全部割有证明=allproof,
        ),
        fit,
    )


def measure(a):
    ex = Experiment(a)
    ex.setup()
    while time.monotonic() < ex.end:
        ok = False
        for label, t in proposal_order(ex.p, ex.ss):
            if time.monotonic() >= ex.end:
                break
            ex.count += 1
            d = ex.base / f"试验-{ex.count:05d}"
            output(d / "提案.json", t)
            ss, r, fit = match(
                ex,
                ex.p,
                t,
                ex.ss,
                d,
                a.seconds,
                min(ex.end, time.monotonic() + 450),
                300,
            )
            row = dict(
                轮=ex.step,
                动作=label + "，上层格组",
                类别="缩框",
                宽高=t["父"]["框"][2:],
                目录=d.name,
                **r,
            )
            record(ex.journal, row)
            output(d / "过程.json", dict(**row, 叶步=fit.steps))
            print(ex.count, label, r["结果"], r.get("格组数"), flush=True)
            if ss:
                ex.accept(t, ss, row["动作"])
                ok = True
                break
        if not ok:
            break
    output(
        ex.base / "格组停止.json",
        dict(末框=ex.p["父"]["框"], 轮=ex.step, 试验数=ex.count),
    )


if __name__ == "__main__":
    measure(cli())
