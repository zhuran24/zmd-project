"""保留每个叶的不止一张精确见证，按共边实口选择组合，向未对齐的叶再次问格。"""

import argparse
import time
from collections import Counter, defaultdict
from unittest.mock import patch

from settings import ROOT, output, read
import leaf
from leaf import FIELDS, key, record, translate
from fit import contracts_for, good_segments, pin_rows, proposals, same, satisfies, seal
from plans import segments
from model import Block, cp
from common import SIDES, edge, step
from repack import raw_hint, source_slots, stretch


def warp(src, changes):
    def pt(c):
        v = list(c)
        for row in changes:
            a = "列行".index(row["轴"])
            if v[a] > row["原坐标"]:
                v[a] += 1
        return v

    routes = []
    for line in src["线路"]:
        path = [pt(line["路径"][0])]
        for end in map(pt, line["路径"][1:]):
            for a in (0, 1):
                while path[-1][a] != end[a]:
                    v = path[-1].copy()
                    v[a] += 1 if v[a] < end[a] else -1
                    path.append(v)
        routes.append(dict(line, 路径=path))
    return dict(
        施工清单=dict(
            施工=[dict(v, 位置=pt(v["位置"])) for v in src["施工清单"]["施工"]]
        ),
        线路=routes,
    )


def with_hint_pins(witness, q):
    rows = list(witness["实际格位"])
    ordered = []
    for r in sorted(q["过界带"], key=lambda u: "格" not in u):
        j = next(
            j for j, s in enumerate(rows) if all(s.get(k) == r[k] for k in FIELDS[:4])
        )
        old = rows.pop(j)
        t = r.get("格", old["格"])
        ordered.append(dict(r, 格=t, 位置=list(edge(q["框"], r["边"], t))))
    return dict(witness, 实际格位=ordered)


def shared(p, k, s):
    keys = set()
    for nb, r in pin_rows(p, k, s):
        if nb not in p["叶"]:
            continue
        c = tuple(r["位置"])
        n = step(c, SIDES.index(r["边"]))
        a, b = (c, n) if r["向"] == "出" else (n, c)
        keys.add((a, b, r["货"], r["速"]))
    return frozenset(keys)


class Pool:
    def __init__(self, p):
        self.p = p
        self.sol = {k: {} for k in p["叶"]}

    def add(self, k, s):
        if s and good_segments(self.p, k, s):
            sig = shared(self.p, k, s)
            if sig not in self.sol[k]:
                self.sol[k][sig] = s
                return True
        return False

    def best(self):
        m = cp.CpModel()
        options = {}
        support = defaultdict(list)
        for k, bank in self.sol.items():
            flags = [m.new_bool_var("") for _ in bank]
            m.add_exactly_one(flags)
            for sig, z in zip(bank, flags):
                options[k, sig] = z
                for tag in sig:
                    support[tag].append(z)
        penalties = []
        for flags in support.values():
            delta = m.new_bool_var("")
            pair = m.new_bool_var("")
            m.add(sum(flags) == 2 * pair + delta)
            penalties.append(delta)
        m.minimize(sum(penalties))
        solver = cp.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_time_in_seconds = 2
        code = solver.solve(m)
        if code not in (cp.OPTIMAL, cp.FEASIBLE):
            return {k: next(iter(bank.values())) for k, bank in self.sol.items()}
        return {
            k: self.sol[k][sig] for (k, sig), z in options.items() if solver.value(z)
        }


def solve_geometry(d, p, original, meta, source, changes, args, end):
    bank = Pool(p)
    projected = source_slots(original, p, meta)
    previous = d.parent / "邻口基准.json"
    inherited = {}
    if previous.exists():
        last = read(previous)
        old, ss = last["分法"], last["叶见证"]
        projected = proposals(old, p, ss, "按比例") or projected
        for k, q in p["叶"].items():
            if same(old, p, k):
                s = translate(ss[k], old["叶"][k]["框"], q["框"])
                if bank.add(k, s):
                    inherited[k] = s
    warped = warp(source, changes)
    qs = p["叶"]
    hints = {}
    for k, q in qs.items():
        # Only internal positions are suggested by the projection. External positions
        # remain free, with the original slot clipped to the new side as a CP hint.
        coords = []
        for row in (projected.get(k, q))["过界带"]:
            side = row["边"]
            options = [
                u
                for u in meta["原位建议"][k]
                if all(u[f] == row[f] for f in FIELDS[:4])
            ]
            t = row.get("格", options[len(coords) % len(options)]["格"])
            coords.append(dict(row, 格=min(t, q["框"][2 + int(side in "左右")] - 1)))
        hints[k] = raw_hint(q, coords, warped)
    log = d / "协商.jsonl"
    tried = defaultdict(set)

    def solve(k, q, phase, *, soft=None, base=None, forbid=(), seed=17):
        if time.monotonic() >= end:
            return None, {"状态": "没结论", "记录": None}
        kw = dict(seed=seed, incumbent=with_hint_pins(base or hints[k], q))
        if phase != "不定格":
            kw["segments"] = segments(p, k)
        local_root = ROOT
        if soft is not None:
            desired = {tuple(r[f] for f in FIELDS) for r in soft if "格" in r}

            class Prefer(Block):
                def __init__(self, *a, **opts):
                    super().__init__(*a, **opts)
                    good = []
                    for ids, c, di, io, tag, z in self.pins:
                        row = self.p["过界带"][ids[0]]
                        axis = int(di % 2 == 1)
                        if (
                            SIDES[di],
                            io,
                            row["货"],
                            row["速"],
                            c[axis] - self.p["框"][axis],
                        ) in desired:
                            good.append(z)
                    self.m.maximize(sum(good))

            local_root = ROOT / "偏好叶缓存" / key(sorted(desired))
        else:
            Prefer = Block
        # An immutable subset of source poses can accelerate routing. Its failures
        # never enter the unrestricted cache or become a negative statement.
        if phase in ("原格投影", "照齐邻居", "邻段偏好") and time.monotonic() + 1 < end:
            wanted = {
                (
                    tuple(u["位置"]),
                    u["种类"][2],
                    u["名"].split("/")[-1].split(".")[0].split("@")[0],
                )
                for u in warped["施工清单"]["施工"]
                if u["种类"][0] == "制造" and meta["机器归属"][u["名"]] == k
            }

            class Poses(Prefer):
                def __init__(self, *a, **opts):
                    super().__init__(*a, **opts)
                    for v, u, _, _ in self.places:
                        if ((u["x"], u["y"]), SIDES[u["d"]], u.get("spec")) in wanted:
                            self.m.add(v == 1)

            lock_root = local_root / "原机位试摆" / key(sorted(wanted))
            with patch.object(leaf, "Block", Poses):
                rr, ss = leaf.run(
                    lock_root,
                    log,
                    k,
                    q,
                    min(4, max(0.1, end - time.monotonic())),
                    forbidden=forbid,
                    **kw,
                )
            ref = str((lock_root / rr["记录"]).relative_to(ROOT))
            record(log, dict(阶段="固定原机位试摆", 叶=k, 结果=rr["状态"], 记录=ref))
            if ss:
                bank.add(k, ss)
                return ss, dict(状态="摆出", 记录=ref)
        with patch.object(leaf, "Block", Prefer):
            r, s = leaf.run(
                local_root,
                log,
                k,
                q,
                min(args.seconds, max(0.1, end - time.monotonic())),
                forbidden=forbid,
                **kw,
            )
        location = str((local_root / r["记录"]).relative_to(ROOT))
        record(
            log,
            dict(
                阶段=phase,
                叶=k,
                CP=r["CP"],
                状态=r["状态"],
                记录=location,
                命中目标=soft,
            ),
        )
        bank.add(k, s)
        return s, dict(状态=r["状态"], 记录=location)

    free = {}
    failed = []
    for k, q in qs.items():
        if k in inherited:
            free[k] = inherited[k]
            record(log, dict(阶段="上轮同题平移", 叶=k))
            continue
        free[k], r = solve(k, q, "不定格")
        if r["状态"] == "证无解":
            failed.append(k)
    if failed:
        return None, dict(结果="定边证无解", 挡叶=failed)
    labels = sorted(
        qs, key=lambda k: (not bool(bank.sol[k]), len(qs[k]["过界带"])), reverse=True
    )
    for k in labels:
        if time.monotonic() >= end:
            break
        if projected:
            q = projected[k]
            if any(satisfies(q, v) for v in bank.sol[k].values()):
                continue
            s, r = solve(k, q, "原格投影", base=hints[k])
            if s:
                continue
        s, r = solve(
            k, qs[k], "邻段偏好", soft=(projected or qs)[k]["过界带"], base=free[k]
        )
    missing = [k for k, b in bank.sol.items() if not b]
    if missing:
        return None, dict(结果="叶未取得定段见证", 挡叶=missing)
    best, fail_count = 10**6, Counter()
    for i in range(args.rounds + 1):
        chosen = bank.best()
        signatures = {k: shared(p, k, s) for k, s in chosen.items()}
        counts = Counter(t for sig in signatures.values() for t in sig)
        bad = {t for t, count in counts.items() if count == 1}
        if not bad:
            try:
                acc = seal(d, p, chosen)
            except Exception as e:
                from seam_cycles import cycles
                from untangle import resolve

                output(d / "待验见证.json", chosen)
                loops = cycles(p, chosen)
                if loops:
                    output(previous, dict(分法=p, 叶见证=chosen, 错位端数=0))
                    return resolve(p, chosen, d, end, args.seconds)
                return None, dict(结果="父图验收未过", 原因=repr(e), 挡叶=[])
            return chosen, dict(结果="零步通过", 用地=acc, 轮=i)
        if len(bad) < best:
            output(previous, dict(分法=p, 叶见证=chosen, 错位端数=len(bad)))
        best = min(best, len(bad))
        mismatch = Counter()
        for k, sig in signatures.items():
            own = len(sig & bad)
            if own:
                mismatch[k] = own
        order = sorted(mismatch, key=lambda k: (fail_count[k], -mismatch[k], k))
        record(
            log,
            dict(
                轮=i,
                错位端数=len(bad),
                冲突叶=dict(mismatch),
                各叶见证数={k: len(b) for k, b in bank.sol.items()},
            ),
        )
        if time.monotonic() >= end or i == args.rounds:
            break
        improved = False
        for k in order:
            q = contracts_for(p, k, {a: s for a, s in chosen.items() if a != k})
            target = key(q)
            if target not in tried[k]:
                tried[k].add(target)
                s, r = solve(k, q, "照齐邻居", base=chosen[k], seed=17 + i)
                if s:
                    improved = True
                    break
            blocked = []
            for old in bank.sol[k].values():
                sig = tuple(
                    tuple(r[f] for f in FIELDS)
                    for nb, r in pin_rows(p, k, old)
                    if nb in qs
                )
                if sig:
                    blocked.append(sig)
            s, r = solve(
                k,
                qs[k],
                "换一组近邻格",
                soft=q["过界带"],
                forbid=blocked,
                base=chosen[k],
                seed=53 + i,
            )
            fail_count[k] += 1
            if s:
                improved = True
                break
            if time.monotonic() >= end:
                break
        if not improved:
            break
    return None, dict(
        结果="协商没结论", 挡叶=order, 最少错位端=best, 冲突=dict(mismatch)
    )


def run(a):
    name = a.name
    first = ROOT / "重摆" / name
    state = read(first / "结论.json")
    work = ROOT / "再对格" / name
    if state["结果"] == "零步通过" or (work / "结论.json").exists():
        return
    orig = read(ROOT / "分法" / name / "分法.json")
    meta = read(ROOT / "分法" / name / "读图.json")
    src = read(ROOT / "原图" / meta["来源"] / "结果.json")
    end = time.monotonic() + a.budget
    # Start at the last actually tested geometry and reuse proven ranges.
    p = read(first / state["目录"] / "提案.json")
    growth = state["增加"][:]
    for i in range(a.grow + 1):
        d = work / f"轮-{i:02d}"
        output(d / "提案.json", p)
        s, row = solve_geometry(
            d, p, orig, meta, src, growth, a, min(end, time.monotonic() + a.slice)
        )
        output(d / "过程.json", row)
        print(name, i, p["父"]["框"], row["结果"], row.get("挡叶"), flush=True)
        if s or time.monotonic() >= end or i == a.grow:
            break
        nxt, change = stretch(p, row["挡叶"][:2])
        if not nxt:
            break
        growth.append(dict(change, 原因=row["结果"]))
        p = nxt
    output(
        work / "结论.json",
        dict(目录=d.name, 框=p["父"]["框"], 增加=growth, 参数=vars(a), **row),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--seconds", type=float, default=18)
    ap.add_argument("--slice", type=float, default=250)
    ap.add_argument("--budget", type=float, default=680)
    ap.add_argument("--grow", type=int, default=3)
    ap.add_argument("--rounds", type=int, default=24)
    run(ap.parse_args())
