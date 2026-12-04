"""相邻合同回退。每次下层仍只收到单个叶题，排除的是已经试过的格位组合。"""

import time
from leaf import key, output, read, record, translate
from fit import Fit, contracts_for, good_segments, pin_rows, satisfies, seal, same
from plans import neighbours, segments
from squeeze import Experiment, cli, proposal_order


def negotiate(exp, old, p, oldsol, d, seconds, cap, end):
    fit = Fit(exp.root, d, seconds, min_seconds=exp.args.min_seconds)
    qs = p["叶"]
    touched = {k for k in qs if not same(old, p, k)}
    free = {}
    for k in sorted(touched):
        r, s = fit.ask(p, k, qs[k], "不定格", seconds=seconds)
        if r["状态"] == "证无解":
            return None, dict(结果="定边证无解", 挡叶=k, 证据=r["记录"]), fit
        if s and good_segments(p, k, s):
            free[k] = s
    # Neighbor contracts on the faces of changed rectangles may now choose a new digit.
    active = touched | {j for k in touched for j, _ in neighbours(p, k) if j in qs}
    pool = {
        k: translate(s, old["叶"][k]["框"], qs[k]["框"])
        for k, s in oldsol.items()
        if same(old, p, k)
    }
    keep = {k: s for k, s in pool.items() if k not in active}
    attempts = []
    nodes = 0
    seen = set()

    def search(chosen, last):
        nonlocal nodes
        if len(chosen) == len(qs):
            seal(d, p, chosen)
            return chosen
        if nodes >= cap or time.monotonic() >= end:
            return None
        remain = set(qs) - set(chosen)

        def rank(k):
            pins = contracts_for(p, k, chosen)["过界带"]
            adjacent = last is not None and any(j == last for j, _ in neighbours(p, k))
            return (
                int(adjacent),
                sum("格" in r for r in pins),
                k in touched,
                len(pins),
                k,
            )

        k = max(remain, key=rank)
        q = contracts_for(p, k, chosen)
        blocked = []

        def boundary(s):
            return tuple(
                sorted(
                    (r["边"], r["向"], r["货"], r["速"], r["格"])
                    for nb, r in pin_rows(p, k, s)
                    if nb in remain
                )
            )

        init = [
            s
            for s in (pool.get(k), free.get(k))
            if s and satisfies(q, s) and good_segments(p, k, s)
        ]
        while nodes < cap and time.monotonic() < end:
            if init:
                s = init.pop(0)
                if boundary(s) in blocked:
                    continue
                note = "沿用已验布局"
                ref = None
            else:
                r, s = fit.ask(
                    p,
                    k,
                    q,
                    "逐邻回退",
                    segments=segments(p, k),
                    forbidden=blocked,
                    seed=17 + len(blocked),
                )
                note, ref = r["状态"], r["记录"]
            nodes += 1
            attempts.append(
                dict(
                    方法="逐邻回退",
                    深度=len(chosen),
                    挡叶=k,
                    结果=note,
                    排除格组=len(blocked),
                    证据=ref,
                )
            )
            if not s:
                break
            sig = boundary(s)
            chosen2 = dict(chosen)
            chosen2[k] = s
            fingerprint = key(
                {
                    a: [(r["位置"], r["向"], r["货"], r["边"]) for r in u["实际格位"]]
                    for a, u in chosen2.items()
                }
            )
            if fingerprint not in seen:
                seen.add(fingerprint)
                done = search(chosen2, k)
                if done:
                    return done
            if not sig:
                break
            blocked.append(sig)
        return None

    result = search(keep, None)
    return (
        result,
        dict(
            结果="零步通过" if result else "对格未成",
            对格=attempts,
            重定合同=sorted(active),
            回退节点=nodes,
        ),
        fit,
    )


def run(a):
    ex = Experiment(a)
    if not (ex.base / "停止.json").exists():
        raise ValueError("先完成本轮基本挤压")
    ex.setup()
    start_step = ex.step
    while time.monotonic() < ex.end:
        p, sol = ex.p, ex.ss
        ok = False
        for label, t in proposal_order(p, sol):
            if time.monotonic() >= ex.end:
                break
            ex.count += 1
            d = ex.base / f"试验-{ex.count:05d}"
            output(d / "提案.json", t)
            found, r, fit = negotiate(
                ex, p, t, sol, d, a.seconds, 80, min(ex.end, time.monotonic() + 360)
            )
            row = dict(
                轮=ex.step,
                动作=label + "，逐邻回退",
                类别="缩框",
                目录=d.name,
                宽高=t["父"]["框"][2:],
                **r,
            )
            output(d / "过程.json", dict(**row, 叶步=fit.steps))
            record(ex.journal, row)
            print(ex.count, ex.step, label, r["结果"], r.get("回退节点"), flush=True)
            if found:
                ex.accept(t, found, row["动作"])
                ok = True
                break
        if not ok:
            break
    if ex.step > start_step:
        # The new shape gets its own ordinary line/adjustment sweep.
        ex.main()
    else:
        state = read(ex.base / "停止.json")
        state.update(逐邻回退已试=True, 试验数=ex.count)
        output(ex.base / "停止.json", state)


if __name__ == "__main__":
    run(cli())
