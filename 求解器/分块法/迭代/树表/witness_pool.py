"""在本批已经花钱求过的实物中对公共边做等值连接，必要时只重解一片缺叶。"""

from collections import defaultdict
from itertools import chain
from time import monotonic
from types import SimpleNamespace
from grouping import read, output
from frontier import signature
from leaf import key, record, translate
from fit import contracts_for, good_segments, pin_rows, seal
from plans import segments
from squeeze import proposal_order
from press import Experiment
from finish import Refit
from assemble import Rejected
from common import InvalidCandidate, FixtureFailure


def wanted(q):
    return signature(q), *q["框"][2:]


def options(root, p, d):
    keys = defaultdict(list)
    pool = {k: [] for k in p["叶"]}
    seen = {k: defaultdict(int) for k in pool}
    for k, q in p["叶"].items():
        keys[wanted(q)].append(k)
    files = chain(
        root.glob("叶缓存/*/*/见证.json"),
        root.glob("构造表/*/*/见证.json"),
        root.glob("实物扩框/*/见证.json"),
        root.glob("*/轮-*/叶/*/见证.json"),
        root.glob("*/基本/试验-*/删线/*/*/见证.json"),
    )
    for file in sorted(files):
        src = read(file.parent / "题目.json")
        use = keys.get(wanted(src))
        if not use:
            continue
        original = read(file)
        ref = str(file.parent.relative_to(root))
        for k in use:
            s = translate(original, src["框"], p["叶"][k]["框"])
            if not good_segments(p, k, s):
                continue
            links = defaultdict(list)
            for nb, r in pin_rows(p, k, s):
                if nb not in pool:
                    continue
                axis = int(r["边"] in "左右")
                sender = k if r["向"] == "出" else nb
                links[nb].append((sender, r["货"], r["速"], r["位置"][axis]))
            sig = {nb: tuple(sorted(v)) for nb, v in links.items()}
            token = key(sig)
            if seen[k][token] >= 2:
                continue
            seen[k][token] += 1
            pool[k].append((s, sig, ref))
            record(d / "查表.jsonl", dict(阶段="已验实口", 状态="摆出", 叶=k, 记录=ref))
    return pool


def combinations(pool, keep, end, cap=2500):
    nodes = 0

    def search(chosen):
        nonlocal nodes
        if monotonic() >= end or nodes >= cap:
            return
        nodes += 1
        if len(chosen) == len(keep):
            yield chosen.copy()
            return
        remaining = [k for k in keep if k not in chosen]

        def fits(k, entry):
            links = entry[1]
            return all(
                nb not in chosen or chosen[nb][1].get(k) == sig
                for nb, sig in links.items()
            )

        available = {k: [v for v in pool[k] if fits(k, v)] for k in remaining}
        k = min(remaining, key=lambda j: len(available[j]))
        for entry in available[k]:
            chosen[k] = entry
            yield from search(chosen)
            del chosen[k]
            if monotonic() >= end or nodes >= cap:
                return

    yield from search({})


def repair(ex, p, d, end, seconds, tries):
    pool = options(ex.root, p, d)
    qs = p["叶"]
    fit = Refit(ex.root, d, seconds)
    misses = []
    asked = {}
    examined = 0

    def test(chosen):
        try:
            seal(d, p, chosen)
        except (
            ValueError,
            AssertionError,
            RuntimeError,
            StopIteration,
            InvalidCandidate,
            FixtureFailure,
            Rejected,
        ) as exc:
            misses.append(dict(状态="拼验未过", 原因=repr(exc)))
            return False
        return True

    def report():
        return dict(
            备选张数={k: len(v) for k, v in pool.items()},
            全缝匹配数=examined,
            补问数=len(asked),
            失配=misses,
        )

    for choice in combinations(pool, list(qs), end):
        examined += 1
        chosen = {k: e[0] for k, e in choice.items()}
        if test(chosen):
            return chosen, report()
        if examined >= 40:
            break
    for k in sorted(qs, key=lambda j: len(pool[j])):
        for choice in combinations(pool, [u for u in qs if u != k], end):
            chosen = {u: e[0] for u, e in choice.items()}
            q = contracts_for(p, k, chosen)
            token = key(q)
            if token not in asked:
                if len(asked) >= tries or monotonic() >= end:
                    return None, report()
                r, s = fit.ask(
                    p,
                    k,
                    q,
                    "照表内实口补一叶",
                    seconds=min(seconds, end - monotonic()),
                    segments=segments(p, k),
                )
                asked[token] = s
                if not s:
                    misses.append(dict(叶=k, 状态=r["状态"], 记录=r["记录"]))
            s = asked[token]
            if s and test(dict(chosen, **{k: s})):
                return dict(chosen, **{k: s}), report()
    return None, report()


def sweep(args):
    ex = Experiment(
        SimpleNamespace(
            root=args.root,
            name=args.case,
            branch="基本",
            allow_interval=True,
            seconds=args.seconds,
            min_seconds=15,
            budget=args.pool_budget,
        )
    )
    ex.setup()
    prior = read(ex.base / "停止.json")
    start = ex.step
    proven = {v["动作"] for v in prior.get("逐刀", []) if "证无解" in v["结果"]}
    while monotonic() < ex.end:
        changed = False
        for label, p in proposal_order(ex.p, ex.ss):
            if label in proven or monotonic() >= ex.end:
                continue
            ex.count += 1
            d = ex.base / f"试验-{ex.count:05d}"
            output(d / "提案.json", p)
            found, response = repair(
                ex,
                p,
                d,
                min(ex.end, monotonic() + args.per_cut),
                args.seconds,
                args.pool_tries,
            )
            row = dict(
                轮=ex.step,
                类别="缩框",
                动作=label + "，表内实口",
                目录=d.name,
                宽高=p["父"]["框"][2:],
                结果="零步通过" if found else "已查表内实口未拼成",
                **response,
            )
            record(ex.journal, row)
            output(d / "过程.json", row)
            print(row["动作"], row["结果"], row["备选张数"], row["补问数"], flush=True)
            if found:
                ex.accept(p, found, row["动作"])
                changed = True
                proven.clear()
                break
        if not changed:
            break
    output(
        ex.base.parent / "表内实口.json",
        dict(新接受数=ex.step - start, 末框=ex.p["父"]["框"], 试验数=ex.count),
    )
    if ex.step == start:
        prior.update(试验数=ex.count, 表内实口已试=True)
        output(ex.base / "停止.json", prior)
    else:
        output(
            ex.base / "停止.json",
            dict(
                原因="表内实口缩成新框，待查新框的直接刀",
                试验数=ex.count,
                接受数=ex.step,
                末框=ex.p["父"]["框"],
            ),
        )
    return ex.step > start
