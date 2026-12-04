"""在公共边上沿用、重定或逐邻传递格位，验收时核原始流向。"""

from collections import Counter, defaultdict
import time
from leaf import (
    FIELDS,
    SIDES,
    area_account,
    cost,
    fixed,
    key,
    normalized,
    output,
    read,
    record,
    rect_cells,
    run,
    step,
    translate,
)
from plans import neighbours, owners, segments
from assemble import join, Rejected
from audit import audit_plan
from tree_audit import audit_tree
from common import FixtureFailure, InvalidCandidate


def line_counts(p):
    c = Counter()
    for a, b, it, n in p["线路"]:
        c[a, b, it] += n
    return c


def pin_rows(p, k, s):
    own = owners(p)
    for r in s["实际格位"]:
        nb = own.get(step(tuple(r["位置"]), SIDES.index(r["边"])), r["边"])
        yield nb, r


def good_segments(p, k, s):
    actual = Counter((nb, r["向"], r["货"]) for nb, r in pin_rows(p, k, s))
    want = Counter()
    for (a, b, it), n in line_counts(p).items():
        if k == a:
            want[b, "出", it] += n
        if k == b:
            want[a, "进", it] += n
    return want == actual


def seal(dest, p, ss):
    qs = p["叶"]
    kids = {k: fixed(q, ss[k]) for k, q in qs.items()}
    assert all(good_segments(p, k, ss[k]) for k in qs)
    n = (
        audit_plan(p["父"], list(kids.values()), False)
        if 2 <= len(kids) <= 8
        else audit_tree(p, kids)
    )
    joined = join(
        p["父"],
        list(kids.values()),
        [ss[k] for k in kids],
        dest,
        opening={"砂叶整圈种植": ["砂叶种子", 40]} if "墙口" in p["父"] else None,
    )
    account = area_account(p["父"], joined["施工清单"])
    local = {k: area_account(q, ss[k]["施工清单"]) for k, q in qs.items()}
    physical = read(dest / "零步.json")["摆件"][: len(joined["施工清单"]["施工"])]
    cells = set()
    for u in physical:
        c = rect_cells(u["矩形"])
        assert not (c & cells)
        cells.update(c)
    assert (
        cells <= rect_cells(p["父"]["框"])
        and len(cells) + account["空格"] == account["框面积"]
    )
    for k in kids:
        assert len(rect_cells(qs[k]["框"]) - cells) == local[k]["空格"]
    output(dest / "定格合同.json", kids)
    output(dest / "叶见证.json", ss)
    output(dest / "分法.json", p)
    return dict(接缝=n, 父框=p["父"]["框"], 占格=account, 分叶=local)


def same(old, p, k):
    if k not in old["叶"]:
        return False
    a, b = [normalized(u["叶"][k], True) for u in (old, p)]
    for q in (a, b):
        x, y, w, h = q["框"]
        q["框"] = [w, h, x == 0, y == 0, x + w == 70, y + h == 70]
    return a == b and sorted(segments(old, k)) == sorted(segments(p, k))


def contracts_for(p, k, chosen):
    """冻结已选择的邻居。其余接口在对应边段内自由。"""
    base = p["叶"][k]
    left = [dict(r) for r in base["过界带"]]
    pins = []
    for a, s in chosen.items():
        if a == k:
            continue
        for nb, r in pin_rows(p, a, s):
            if nb != k:
                continue
            d = SIDES.index(r["边"])
            c = step(tuple(r["位置"]), d)
            side = SIDES[(d + 2) % 4]
            v = dict(
                边=side, 向="出" if r["向"] == "进" else "进", 货=r["货"], 速=r["速"]
            )
            left.remove(v)
            axis = int(side in "左右")
            pins.append(dict(v, 格=c[axis] - base["框"][axis]))
    return dict(base, 过界带=pins + left)


def proposals(old, p, ss, method):
    """每条接缝由发送方产生一组坐标，两端读同一组。外口放开。"""
    qs = p["叶"]
    pins = {k: [] for k in qs}
    edges = defaultdict(list)
    for (a, b, it), n in line_counts(p).items():
        if a in qs and b in qs:
            ab = tuple(sorted((a, b)))
            edges[ab].extend([(a, b, it)] * n)
        else:
            k = a if a in qs else b
            pins[k].extend(
                [dict(边=b if a == k else a, 向="出" if a == k else "进", 货=it, 速=20)]
                * n
            )
    for (a, b), lanes in edges.items():
        seg = neighbours(p, a)
        side, ts = next((side, ts) for (nb, side), ts in seg.items() if nb == b)
        oldpins = defaultdict(list)
        oldseg = None
        if old and a in old["叶"] and a in ss:
            oldseg = next(
                (
                    t
                    for (nb, s), t in neighbours(old, a).items()
                    if nb == b and s == side
                ),
                None,
            )
            for nb, r in pin_rows(old, a, ss[a]):
                if nb == b and r["边"] == side:
                    oldpins[r["向"], r["货"]].append(r["格"])
        for v in oldpins.values():
            v.sort(reverse=True)
        if len(lanes) > len(ts):
            return {}
        avail = set(ts)
        for j, (src, dst, it) in enumerate(lanes):
            io = "出" if a == src else "进"
            href = oldpins[io, it]
            t = href.pop() if href and oldseg else None
            if t is None or method == "均排":
                target = ts[(2 * j + 1) * len(ts) // (2 * len(lanes))]
            else:
                rel = t - oldseg[0]
                if method == "靠末端":
                    rel = len(ts) - (len(oldseg) - rel)
                elif method == "按比例":
                    rel = round(rel * (len(ts) - 1) / max(1, len(oldseg) - 1))
                target = ts[0] + rel
            pos = min(avail, key=lambda z: (abs(z - target), z))
            avail.remove(pos)
            d = SIDES.index(side)
            axis = int(side in "左右")
            offset = pos + qs[a]["框"][axis] - qs[b]["框"][axis]
            pins[a].append(dict(边=side, 向=io, 货=it, 速=20, 格=pos))
            pins[b].append(
                dict(
                    边=SIDES[(d + 2) % 4],
                    向="进" if io == "出" else "出",
                    货=it,
                    速=20,
                    格=offset,
                )
            )
    return {k: dict(v, 过界带=pins[k]) for k, v in qs.items()}


def satisfies(q, s):
    want = Counter(tuple(r.get(f) for f in FIELDS) for r in q["过界带"] if "格" in r)
    have = Counter(tuple(r.get(f) for f in FIELDS) for r in s["实际格位"])
    return not (want - have)


class Fit:
    def __init__(self, root, d, seconds, free_seconds=None, min_seconds=120):
        self.root, self.d, self.sec = root, d, seconds
        self.free_sec = free_seconds or seconds
        self.min_sec = min_seconds
        self.log = d / "叶调用.jsonl"
        self.steps = []
        self.electric = {}
        d.mkdir(parents=True, exist_ok=True)

    def ask(self, p, k, q, phase, **kwargs):
        opts = self.electric.get(k, {})
        r, s = run(
            self.root, self.log, k, q, kwargs.pop("seconds", self.sec), **opts, **kwargs
        )
        self.steps.append(
            dict(
                叶=k,
                阶段=phase,
                结果=r["状态"],
                记录=r["记录"],
                CP=r.get("CP"),
                宽高=q["框"][2:],
                **(
                    {"下界": r.get("下界"), "上界": r.get("上界")}
                    if kwargs.get("minimize")
                    else {}
                )
            )
        )
        return r, s

    def test(self, p, old=None, oldsol=None, changed_extra=(), max_orders=4):
        oldsol = oldsol or {}
        qs = p["叶"]
        keep = {}
        for k, q in qs.items():
            if old and k in oldsol and k not in changed_extra and same(old, p, k):
                s = translate(oldsol[k], old["叶"][k]["框"], q["框"])
                if good_segments(p, k, s):
                    keep[k] = s
        changed = [k for k in qs if k not in keep]
        free = {}
        for k in changed:
            r, s = self.ask(p, k, qs[k], "不定格", seconds=self.free_sec)
            if r["状态"] == "证无解":
                return None, dict(结果="定边证无解", 挡叶=k, 证据=r["记录"])
            if s and good_segments(p, k, s):
                free[k] = s
        attempts = []
        seen = set()

        def fit(order, table, label):
            chosen = dict(keep)
            if table and any(not satisfies(table[k], s) for k, s in keep.items()):
                return None
            for k in order:
                q = table[k] if table else contracts_for(p, k, chosen)
                s = free.get(k)
                seg = segments(p, k)
                if not (s and satisfies(q, s)):
                    r, s = self.ask(p, k, q, label, segments=seg)
                    if not s:
                        attempts.append(
                            dict(方法=label, 挡叶=k, 结果=r["状态"], 证据=r["记录"])
                        )
                        return None
                chosen[k] = s
            if len(chosen) != len(qs):
                return None
            try:
                acc = seal(self.d, p, chosen)
            except (
                ValueError,
                AssertionError,
                Rejected,
                RuntimeError,
                StopIteration,
                FixtureFailure,
                InvalidCandidate,
            ) as exc:
                attempts.append(dict(方法=label, 结果="拼验未过", 原因=repr(exc)))
                return None
            attempts.append(dict(方法=label, 结果="零步通过"))
            return chosen

        for method in ("沿旧坐标", "靠末端", "按比例", "均排"):
            table = proposals(old, p, oldsol, method)
            if not table:
                continue
            signature = key(table)
            if signature in seen:
                continue
            seen.add(signature)
            sol = fit(changed, table, method)
            if sol:
                return sol, dict(结果="零步通过", 对格=attempts)
        active = sorted(
            changed, key=lambda k: (-len(segments(p, k)), -len(qs[k]["过界带"]))
        )
        orders = [active, active[::-1], changed, changed[::-1]]
        for order in orders[:max_orders]:
            sig = tuple(order)
            if sig in seen:
                continue
            seen.add(sig)
            sol = fit(order, None, "逐邻 " + "→".join(order))
            if sol:
                return sol, dict(结果="零步通过", 对格=attempts)
        return None, dict(结果="对格未成", 对格=attempts)

    def minimize(self, p, ss, deadline=None):
        bounds = {}
        before = ss.copy()
        for k, q in p["叶"].items():
            old = ss[k]
            budget = (
                self.min_sec
                if deadline is None
                else min(self.min_sec, deadline - time.monotonic())
            )
            if budget <= 0:
                bounds[k] = [0, cost(old)]
                continue
            r, s = self.ask(
                p,
                k,
                fixed(q, old),
                "压占格",
                seconds=budget,
                minimize=True,
                incumbent=old,
            )
            if s and cost(s) <= cost(old):
                ss[k] = s
            bounds[k] = [r.get("下界"), cost(ss[k])]
        try:
            acc = seal(self.d, p, ss)
        except Exception as e:
            # All alternate leaf witnesses must still pass the complete seam test.
            record(self.log, dict(阶段="最少占格拼验", 异常=repr(e)))
            ss.update(before)
            acc = seal(self.d, p, ss)
            for k in ss:
                bounds[k][1] = cost(ss[k])
        acc.update(附加占格界=bounds)
        output(self.d / "用地.json", acc)
        return acc
