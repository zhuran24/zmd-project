"""带断端的自由接线，及保留货速的整面自由电力证明。"""

from collections import Counter, defaultdict
from time import monotonic
from unittest.mock import patch
import os
from common_u import (
    Block,
    SIDES,
    edge,
    step,
    solve,
    SPECS,
    SIZES3,
    SHAPE,
    RUN,
    output,
    read,
)
from physical_u import FreePower
import model as block_module
from screens import fixture, half
from library import face
from contracts import loads


def local(q):
    x, y, w, h = q["框"]
    # Ignore absolute base walls. boundary() below offers every side even at width 70.
    p = dict(
        q,
        框=[1, 1, w, h],
        允许新桩=False,
        过界带=[{k: r[k] for k in ("货", "速", "边", "向")} for r in q["过界带"]],
    )
    p.pop("现有桩", None)
    if "核心" in p:
        X, Y = p["核心"]["位置"]
        p["核心"] = dict(p["核心"], 位置=[X - x + 1, Y - y + 1])
    if "空地" in p:
        X, Y = p["空地"]
        p["空地"] = [X - x + 1, Y - y + 1]
    return p


class OpenPower(FreePower):
    def boundary(self):
        m = self.m
        used = defaultdict(list)
        for s, io, it, rate, n in face(self.p):
            d = SIDES.index(s)
            tag = self.tag((it, rate))
            vs = []
            for t in range(self.p["框"][2 + d % 2]):
                c = edge(self.p["框"], s, t)
                z = m.new_bool_var("")
                self.pins.append(([], c, d, io, tag, z))
                self.external[c, d, io].append(z)
                used[c, d].append(z)
                if io == "进":
                    m.add(z <= self.track[c])
                vs.append(z)
            m.add(sum(vs) == n)
        for vs in used.values():
            m.add_at_most_one(vs)
        return 0


class FreeOwnWiring(FreePower):
    """删除机器时，它原有的有效端口可成为任意货速的内部线路断端。"""

    anonymous = False

    def boundary(self):
        # Track labels at a free boundary or at a deleted unit are unrestricted.
        for d, s in enumerate(SIDES):
            for t in range(self.p["框"][2 + d % 2]):
                c = edge(self.p["框"], s, t)
                i, o = [self.m.new_bool_var("") for _ in range(2)]
                self.external[c, d, "进"].append(i)
                self.external[c, d, "出"].append(o)
                self.m.add_at_most_one(i, o)
                self.m.add(i <= self.track[c])
        return 0

    def machines(self):
        def units(p):
            for k, n in p["规格"].items():
                recipe = SPECS[k]
                ins, outs = [loads(recipe[s]) for s in ("进货", "出货")]
                if self.anonymous:
                    ins = outs = [("任意", 20)]
                self.split_role = "半圈种植" in k
                yield k, n, ins, outs, dict(kind=recipe["机型"], spec=k)

        with patch.object(block_module, "roles", units):
            super().machines()
        for c in self.grid:
            gone = self.m.new_bool_var("")
            self.cover[c].append(gone)
            for d in range(4):
                n = step(c, d)
                if n not in self.track:
                    continue
                for out, arc in (
                    (True, self.arc[c, d]),
                    (False, self.arc[n, (d + 2) % 4]),
                ):
                    stub = self.m.new_bool_var("")
                    self.m.add(stub <= gone)
                    self.m.add(stub <= arc)
                    self.mouths[c, d, out].append(stub)

    def register(self, ports, outgoing, labels, active, direct=False):
        if not self.anonymous and not (outgoing and getattr(self, "split_role", False)):
            return super().register(ports, outgoing, labels, active, direct)
        arcs = []
        for c, d in ports:
            n = step(c, d)
            if n not in self.track and not (direct and self.external[c, d, "出"]):
                continue
            self.mouths[c, d, outgoing].append(active)
            arcs.append(self.arc[c, d] if outgoing else self.arc[n, (d + 2) % 4])
        self.m.add(sum(arcs) >= 1).only_enforce_if(active)
        return []


class EnvelopePower(FreeOwnWiring):
    anonymous = True


def transit(q):
    from model import roles

    demand = Counter()
    for _, n, ins, _, _ in roles(q):
        demand.update({t: c * n for t, c in Counter(ins).items()})
    from common_u import demand_rows

    demand.update(demand_rows(q.get("核心", {}).get("收货", [])))
    incoming = Counter((r["货"], r["速"]) for r in q["过界带"] if r["向"] == "进")
    return sum((incoming - demand).values())


def own(q, sec, anonymous=False, workers=1):
    until = monotonic() + sec
    p = local(q)
    for k in ("墙口", "核心", "空地", "成品箱"):
        p.pop(k, None)
    p["过界带"] = []
    b = (EnvelopePower if anonymous else FreeOwnWiring)(p, False, direct=True)
    return solve(b.m, until, workers=workers, first=True)[1]


def strict(q, seg, seed):
    evidence = []
    if transit(q):
        s = own(q, 1.2, workers=min(3, len(os.sched_getaffinity(0))))
        evidence.append(dict(mode="L3", status=s))
        if s == "INFEASIBLE":
            return (
                dict(
                    level=3,
                    w=q["框"][2],
                    h=q["框"][3],
                    fixture=fixture(q),
                    specs=q["规格"],
                ),
                evidence,
            )
    until = monotonic() + 3
    model = OpenPower(local(q), False, direct=True)
    s = solve(model.m, until, seed, min(3, len(os.sched_getaffinity(0))), first=True)[1]
    evidence.append(dict(mode="L4", status=s))
    if s == "INFEASIBLE":
        return (
            dict(
                level=4,
                w=q["框"][2],
                h=q["框"][3],
                fixture=fixture(q),
                specs=q["规格"],
                face=face(q),
            ),
            evidence,
        )
    return None, evidence


def envelopes():
    from contracts import shape_counts

    proof = []
    for t, (a, b) in enumerate(SIZES3):
        k = next(k for k in SPECS if SHAPE[k] == t)
        for n in range(1, 7):
            short = min(a, b)
            # The adjacent input requires at least one landing cell per machine on a single-file strip.
            # Ask both orientations. Only a strict refutation enters the model.
            long = (max(a, b) + 1) * n - 1
            sizes = {long, max(a, b) * n + (n + 1) // 2 - 1, 70}
            pairs = (
                {(L, short) for L in sizes}
                | {(short, L) for L in sizes}
                | {(70, short - 1), (short - 1, 70)}
            )
            for w, h in sorted(pairs):
                q = dict(版本=1, 框=[1, 1, w, h], 规格={k: n}, 过界带=[])
                s = own(q, 2.5, True)
                proof.append(dict(t=t, n=n, w=w, h=h, status=s))
    output(RUN / "包络证明.json", proof)
    print(Counter(r["status"] for r in proof), flush=True)


if __name__ == "__main__":
    envelopes()
