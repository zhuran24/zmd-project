"""正序：联合主问题 → 分段自由叶 → 实物对口 → 快挤 → 严格更小父框。"""

import argparse
from collections import Counter
from time import monotonic
from unittest.mock import patch

from modules import (
    CASES,
    audit2d,
    batch,
    join,
    leaf,
    leaf_table,
    output,
    parent,
    press,
    read,
    record,
    shared,
    solve,
    key,
)
from master import Master, bands, margin
from cuts import apply, covers
from proofs_closed import generalize
from lower import Table
from primal import search


def frames(p):
    _, _, w, h = p["框"]
    if p.get("墙口"):
        return [(w - 1, h)] if w > 1 else []
    # 两条单步缩边和等面积邻域的长宽交换；每一项都严格改进。
    return list(
        dict.fromkeys(
            (a, b)
            for a, b in ((w - 1, h), (w, h - 1), (h - 1, w), (h, w - 1))
            if min(a, b) > 0 and a * b < w * h
        )
    )


def run(n, mode, folder, budget, seed):
    _, W, H, k, _ = CASES[n]
    table = Table(folder)
    started = monotonic()
    end = started + budget
    ledger = folder / "逐轮.jsonl"
    hard, known, models = [], set(), {}
    targets = [(W, H)]
    first = None
    best = None
    exhausted = set()
    no_preference = set()
    times = Counter()
    counts = Counter()
    hits = 0
    intercepted = 0
    rounds = 0
    # 横向整条是合法的 A 条带拓扑，供小 K 与两种交错拓扑共同比较。
    methods = ("横带", "A1", "A2") if k <= 4 else ("A1", "A2")
    output(
        folder / "参数.json",
        dict(
            n=n,
            mode=mode,
            budget=budget,
            seed=seed,
            拓扑=methods,
            初框=[W, H],
            K=k,
            cap=6,
            上层秒=5,
            自由叶秒=5,
            工作线程=1,
        ),
    )

    def accept(dest, p, witnesses):
        nonlocal first, best
        started_check = monotonic()
        audit = audit2d.verify_stage(parent(n, *p["父"]["框"][2:]), dest, dest / "独立复拼", 6)
        times["复验"] += monotonic() - started_check
        w, h = p["父"]["框"][2:]
        if best and w * h >= best["面积"]:
            raise ValueError("缩框没有严格改善")
        elapsed = monotonic() - started
        best = dict(
            轮=rounds,
            目录=str(dest.relative_to(folder)),
            面积=w * h,
            外框=[w, h],
            搜索秒=elapsed,
            复核=audit,
        )
        if first is None:
            first = elapsed
        record(folder / "采用.jsonl", best)
        output(folder / "最佳.json", best)

    while monotonic() < end:
        options = [(w, h, m) for w, h in targets for m in methods if (w, h, m) not in exhausted]
        if not options:
            break
        w, h, method = options[rounds % len(options)]
        rounds += 1
        dest = folder / f"轮-{rounds:04d}"
        token = (w, h, method)
        t = monotonic()
        if token not in models:
            models[token] = (Master(parent(n, w, h), k, method), 0)
        a, loaded = models[token]
        for cut in hard[loaded:]:
            apply(a, cut)
        models[token] = (a, len(hard))
        rr = dict(轮=rounds, 框=[w, h], 拓扑=method, 已装永久割=len(hard))
        prefer = token not in no_preference and ((rounds - 1) // len(options)) % 4 != 2
        rr["几何偏好"] = prefer
        a.m.clear_assumptions()
        if prefer:
            a.m.add_assumption(a.prefer)
        s, st, phases, blocked = search(a, min(5, end - monotonic()), seed + rounds, hard)
        rr.update(上层阶段=phases, 异块实际拦截=blocked)
        intercepted += len(blocked)
        rr["上层CP"] = st
        rr["上层秒"] = monotonic() - t
        times["上层"] += rr["上层秒"]
        if st not in ("OPTIMAL", "FEASIBLE"):
            if st == "INFEASIBLE" and not prefer:
                exhausted.add(token)
            if st == "INFEASIBLE" and prefer:
                no_preference.add(token)
            record(ledger, rr)
            continue
        plan, raw = a.plan(s)
        output(dest / "上层.json", raw)
        output(dest / "提案.json", plan)
        rr["跨块带"] = sum(row[-1] for row in raw["线路"])
        order = sorted(plan["叶"], key=lambda name: (margin(plan["叶"][name]), name))
        rr.update(叶序=order, 叶问=[])
        free = {}
        for name in order:
            if monotonic() >= end:
                break
            q = plan["叶"][name]
            seg = bands(plan, name)
            t = monotonic()
            reply, seen = table.ask(
                dest, name, q, seg, seed + rounds, min(5, end - t), purpose="最紧自由叶"
            )
            dt = monotonic() - t
            times["下层"] += dt
            rr["叶问"].append(
                dict(
                    i=name,
                    结果=reply["状态"],
                    CP=reply["CP"],
                    秒=dt,
                    记录=reply["记录"],
                    分段=seg,
                    净余=margin(q),
                )
            )
            if seen:
                free[name] = seen
                continue
            i = int(name)
            source = a.exact_context(i, s)
            if reply["CP"] == "INFEASIBLE" and reply["状态"] == "证无解":
                t = monotonic()
                tests = []
                cut = generalize(q, source, mode, max(0.001, end - t), tests)
                times["提割"] += monotonic() - t
                lv = cut["level"]
                semantic = (
                    {k: cut[k] for k in ("level", "shapes", "size")}
                    if lv == 1
                    else (
                        {k: cut[k] for k in ("level", "specs", "size")}
                        if lv == 2
                        else {k: v for k, v in cut.items() if k != "i"} if lv in (2, 3) else cut
                    )
                )
                digest = key(semantic)
                if digest not in known:
                    known.add(digest)
                    hard.append(cut)
                    counts[str(lv)] += 1
                    blocked = [
                        j
                        for j, other in plan["叶"].items()
                        if j != name and covers(cut, other, int(j))
                    ]
                    hits += len(blocked)
                    record(
                        folder / "永久割.jsonl",
                        dict(
                            割=cut,
                            合同=q,
                            实证=reply["记录"],
                            轮=rounds,
                            提升=tests,
                            同轮异块命中=blocked,
                        ),
                    )
                rr.update(割=lv, 提升=tests)
            else:
                cut = dict(level="temporary", size=q["框"][2:], specs=q["规格"], i=i, source=source)
                apply(a, cut)
                rr["临时避让"] = source
                counts["临时"] += 1
            break
        rr["全叶通过"] = len(free) == k
        if len(free) == k and monotonic() < end:
            t = monotonic()
            stop = min(end, t + 55)
            fetch = join.JoinFetch(table, dest, stop, 10, "对口")
            with patch.object(join, "segments", bands), patch.object(shared, "segments", bands):
                chosen, notes = join.join_candidate(plan, dest, fetch, free, stop)
                times["对口"] += monotonic() - t
                output(dest / "对口.json", notes)
                if chosen:
                    accept(dest, plan, chosen)
                    t = monotonic()
                    plan, _, _ = press.compress(
                        plan, chosen, dest / "快速挤", table, min(end, t + 45), accept
                    )
                    times["快挤含复验"] += monotonic() - t
                    targets = frames(plan["父"])
                    models.clear()
                    exhausted.clear()
                else:
                    # 一组未对齐的见证并未否定任一叶。只避开本模型的整份提案。
                    vs = [
                        *a.layout.cuts,
                        *(v for row in a.counts for v in row.values()),
                        *(v for *_, v in a.arcs),
                        *a.boundary.values(),
                    ]
                    a.m.add_forbidden_assignments(vs, [[s.value(v) for v in vs]])
                    rr["临时跳过整案"] = True
        record(ledger, rr)
    summary = dict(
        案=n,
        模式=mode,
        预算=budget,
        墙钟=monotonic() - started,
        轮数=rounds,
        分项秒=times,
        割数=counts,
        同轮异块命中=hits,
        异块实际拦截=intercepted,
        首图秒=first,
        最佳=best,
        停止="到时" if monotonic() >= end else "当前外框及临时禁令下拓扑已尽",
    )
    output(folder / "汇总.json", summary)
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("n", type=int, choices=CASES)
    ap.add_argument("mode", choices=["narrow", "wide"])
    ap.add_argument("--batch", default="主试")
    ap.add_argument("--budget", type=int)
    ap.add_argument("--seed", type=int, default=317)
    args = ap.parse_args()
    budget = CASES[args.n][-1] if args.budget is None else args.budget
    if budget <= 0:
        ap.error("预算必须为正")
    folder = batch(args.batch) / f"{args.n}-{args.mode}"
    folder.mkdir(parents=True, exist_ok=False)
    r = run(args.n, args.mode, folder, budget, args.seed)
    print(args.n, args.mode, r["轮数"], r["首图秒"], flush=True)


if __name__ == "__main__":
    main()
