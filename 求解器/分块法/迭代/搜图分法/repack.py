"""沿图读出的四面合同，由独立精确叶重摆。记放格证否、局部定格证否、未知及每次加地。"""

import argparse
import time
from collections import Counter, defaultdict
from copy import deepcopy
from itertools import groupby
from settings import ROOT, output, read
from common import SIDES, edge
from contracts import rect_cells
from leaf import record
from fit import Fit, contracts_for, good_segments, neighbours, satisfies, seal
from plans import rebuild, segments


def raw_hint(q, pins, src):
    """原图的落位和局部连续路径只作 CP 初值。接收方原为机器口也由精确模型重判。"""
    frame = q["框"]
    cells = rect_cells(frame)
    pieces = [u for u in src["施工清单"]["施工"] if tuple(u["位置"]) in cells]
    routes = []
    for line in src["线路"]:
        path = line["路径"]
        for inside, indexes in groupby(
            range(len(path)), key=lambda i: tuple(path[i]) in cells
        ):
            ids = list(indexes)
            if inside:
                pts = path[max(0, ids[0] - 1) : min(len(path), ids[-1] + 2)]
                if len(pts) >= 2:
                    routes.append(dict(line, 路径=pts))
    return dict(
        施工清单=dict(施工=pieces, 开局=[]),
        实际格位=[dict(r, 位置=list(edge(frame, r["边"], r["格"]))) for r in pins],
        线路=routes,
    )


def stretch(p, blocked):
    """在挡叶内插入贯穿一行/列，同一组受影响叶只计一次。乙保留36行全墙口。"""
    opts = []
    for a in (0, 1):
        if a == 1 and p["父"].get("墙口"):
            continue
        x, y, w, h = p["父"]["框"]
        if p["父"]["框"][a] + p["父"]["框"][a + 2] >= 69:
            continue
        seen = set()
        for t in range(p["父"]["框"][a], p["父"]["框"][a] + p["父"]["框"][a + 2]):
            keys = tuple(
                k
                for k, q in p["叶"].items()
                if q["框"][a] <= t < q["框"][a] + q["框"][a + 2]
            )
            if keys in seen:
                continue
            seen.add(keys)
            hit = set(keys) & set(blocked)
            if not hit:
                continue
            score = sum(
                1 + min(3, p["叶"][k]["框"][3 - a] / p["叶"][k]["框"][2 + a])
                for k in hit
            )
            opts.append((-score, len(keys) - len(hit), a, t, keys))
    if not opts:
        return None, None
    _, _, a, t, keys = min(opts)
    nxt = deepcopy(p)
    nxt["父"]["框"][a + 2] += 1
    for k, q in nxt["叶"].items():
        if k in keys:
            q["框"][a + 2] += 1
        elif q["框"][a] > t:
            q["框"][a] += 1
    return rebuild(nxt), dict(轴="列行"[a], 原坐标=t, 受影响=keys, 挡叶=blocked)


def source_slots(original, p, metadata):
    """逐段投影原图的缝口，两端共用同一坐标。仅作一个协商起点。"""
    qs = p["叶"]
    result = {k: [] for k in qs}
    seams = defaultdict(list)
    for trace in metadata["逐线"]:
        for a, b, u, v in trace["接口"]:
            if a in qs and b in qs:
                ka, kb = sorted((a, b))
                seams[ka, kb].append((a, b, trace["货"], u if a == ka else v))
    for (a, b), entries in seams.items():

        def segment(plan):
            return next(
                (s, ts) for (nb, s), ts in neighbours(plan, a).items() if nb == b
            )

        side, old = segment(original)
        _, new = segment(p)
        axis = int(side in "左右")
        if len(entries) > len(new):
            return {}
        avail = set(new)
        for src, dst, it, pos in sorted(entries, key=lambda e: e[3][axis]):
            rel = pos[axis] - original["叶"][a]["框"][axis] - old[0]
            target = new[0] + round(rel * (len(new) - 1) / max(1, len(old) - 1))
            t = min(avail, key=lambda v: (abs(v - target), v))
            avail.remove(t)
            off = qs[a]["框"][axis] + t - qs[b]["框"][axis]
            opp = SIDES[(SIDES.index(side) + 2) % 4]
            for k, face, slot in ((a, side, t), (b, opp, off)):
                result[k].append(
                    dict(边=face, 向="出" if k == src else "进", 货=it, 速=20, 格=slot)
                )
    for k, q in qs.items():
        rest = list(q["过界带"])
        for r in result[k]:
            rest.remove({f: v for f, v in r.items() if f != "格"})
        result[k] = dict(q, 过界带=result[k] + rest)
    return result


def attempt(root, dest, p, original, meta, hints, args, end):
    fit = Fit(root, dest, args.seconds)
    qs = p["叶"]
    free, failures, history = {}, {}, []

    def ask(k, q, phase, **kw):
        lim = max(0.05, min(end - time.monotonic(), kw.pop("seconds", args.seconds)))
        return fit.ask(p, k, q, phase, seconds=lim, **kw)

    for k, q in qs.items():
        if time.monotonic() >= end:
            return None, dict(
                结果="时限", 挡叶=[k], 阶段="不定格未调用", 叶步=fit.steps
            )
        init = hints.get(k) if q["框"] == original["叶"][k]["框"] else None
        r, s = ask(k, q, "不定格", incumbent=init)
        if r["状态"] == "证无解":
            failures[k] = r["记录"]
        elif s and good_segments(p, k, s):
            free[k] = s
    if failures:
        return None, dict(
            结果="定边证无解", 挡叶=list(failures), 证据=failures, 叶步=fit.steps
        )
    projected = source_slots(original, p, meta)
    order = sorted(qs, key=lambda k: (-len(qs[k]["过界带"]), k))
    banks = {k: ([free[k]] if k in free else []) for k in qs}
    failcount = Counter()
    for trial in range(args.orders):
        if time.monotonic() >= end:
            break
        chosen = {}
        while len(chosen) < len(qs) and time.monotonic() < end:
            remaining = [k for k in order if k not in chosen]

            def priority(k):
                fixed = contracts_for(p, k, chosen)
                inherited = sum("格" in r for r in fixed["过界带"])
                return (
                    -failcount[k] if trial >= 2 else 0,
                    -inherited,
                    (order.index(k) if trial % 2 == 0 else -order.index(k)),
                )

            k = min(remaining, key=priority)
            q = (
                projected[k]
                if trial == 0 and projected
                else contracts_for(p, k, chosen)
            )
            s = next((v for v in reversed(banks[k]) if satisfies(q, v)), None)
            if s is None:
                r, s = ask(
                    k,
                    q,
                    "原图接点" if trial == 0 and projected else "逐邻实口",
                    segments=segments(p, k),
                    seed=17 + trial,
                )
                if s is None:
                    history.append(
                        dict(
                            次=trial + 1,
                            先行=list(chosen),
                            挡叶=k,
                            结果=r["状态"],
                            证据=r["记录"],
                        )
                    )
                    failcount[k] += 1
                    break
                assert satisfies(q, s) and good_segments(p, k, s)
                banks[k].append(s)
            chosen[k] = s
        if len(chosen) == len(qs):
            # seal validates spec totals, external lanes, every shared segment and official powered geometry.
            try:
                acc = seal(dest, p, chosen)
            except Exception as exc:
                history.append(dict(次=trial + 1, 阶段="父图验收", 原因=repr(exc)))
                continue
            return chosen, dict(结果="零步通过", 用地=acc, 对格=history, 叶步=fit.steps)
    blocked = [v for v, n in failcount.most_common(2)]
    if not blocked:
        blocked = [k for k in qs if k not in free]
    return None, dict(结果="协商没结论", 挡叶=blocked, 对格=history, 叶步=fit.steps)


def run(name, args):
    work = ROOT / "重摆" / name
    if (work / "结论.json").exists():
        return
    start = time.monotonic()
    end = start + args.budget
    orig = read(ROOT / "分法" / name / "分法.json")
    meta = read(ROOT / "分法" / name / "读图.json")
    src = read(ROOT / "原图" / meta["来源"] / "结果.json")
    p = orig
    hints = {
        k: raw_hint(q, meta["原位建议"].get(k, []), src) for k, q in p["叶"].items()
    }
    growth = []
    count_unknown = 0
    for i in range(args.grow + 1):
        d = work / f"轮-{i:02d}"
        output(d / "提案.json", p)
        s, row = attempt(ROOT, d, p, orig, meta, hints, args, end)
        output(d / "过程.json", row)
        print(name, i, p["父"]["框"][2:], row["结果"], row.get("挡叶"), flush=True)
        journal = dict(
            轮=i,
            目录=d.name,
            框=p["父"]["框"],
            结果=row["结果"],
            挡叶=row.get("挡叶", []),
        )
        record(work / "过程.jsonl", journal)
        if s or i == args.grow or time.monotonic() >= end:
            break
        if row["结果"] != "定边证无解":
            if count_unknown >= args.extra:
                break
            count_unknown += 1
        new, change = stretch(p, row["挡叶"])
        if not new:
            break
        change["原因"] = row["结果"]
        growth.append(change)
        p = new
    output(
        work / "结论.json",
        dict(
            **journal,
            增加=growth,
            总秒=round(time.monotonic() - start, 2),
            参数=vars(args),
        ),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--seconds", type=float, default=8)
    ap.add_argument("--budget", type=float, default=400)
    ap.add_argument("--grow", type=int, default=8)
    ap.add_argument("--extra", type=int, default=1)
    ap.add_argument("--orders", type=int, default=5)
    a = ap.parse_args()
    run(a.name, a)
