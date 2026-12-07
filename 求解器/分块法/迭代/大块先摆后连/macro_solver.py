"""同一份合同在单位和精确运输之间反馈；受限候选搜空始终保留为未决。"""

from collections import Counter, defaultdict
from time import monotonic
from unittest.mock import patch
import os
import subprocess
from macro_common import (
    Block,
    SIDES,
    OK,
    core_options,
    solve,
    face,
    pose_rect,
    rect_cells,
    log,
    output,
    decode,
    seal,
    FixtureFailure,
    InvalidCandidate,
)
from unit_model import Domain, Units, separate
from random import Random


class Segmented(Block):
    def __init__(self, dom, g):
        self.dom, self.g = dom, g
        p = dom.q
        if g["axis"]:
            p = dict(p, 核心=dict(p["核心"], 出矿轴=g["axis"]))
        if Counter(p[0] for p in g["poses"]) != Counter(
            {k: v[0] for k, v in dom.book.items()}
        ):
            raise ValueError("固定机位与规格数不符")
        # The exact model consumes a multiset of (side, ore), not an order of ore lanes.
        opts = sorted({(a, tuple(sorted(feeds))) for a, feeds in core_options(p)})
        with patch.dict(Block.facilities.__globals__, core_options=lambda _: opts):
            super().__init__(p, False, dom.direct)
        for r in dom.seg:
            d = SIDES.index(r["side"])
            tag = self.tags[r["item"], r["rate"]]
            vs = [
                z
                for _, c, side, io, label, z in self.pins
                if (side, io, label) == (d, r["io"], tag)
                and c[d % 2] - p["框"][d % 2] in r["slots"]
            ]
            self.m.add(sum(vs) == r["n"])

    def machines(self):
        one = self.m.new_constant(1)
        poles = set(map(tuple, self.g["poles"]))
        if poles - self.poles.keys():
            self.m.add_bool_or([])
        for pt, z in self.poles.items():
            self.m.add(z == int(pt in poles))
        for pose in self.g["poses"]:
            k, x, y, d = pose
            _, ins, outs, f = self.dom.book[k]
            rect = pose_rect(self.dom.book, pose)
            _, _, a, b = rect
            if not rect_cells(rect) <= self.dom.cells or not any(
                x - 6 <= i <= x + a + 4 and y - 6 <= j <= y + b + 4 for i, j in poles
            ):
                self.m.add_bool_or([])
            for c in rect_cells(rect):
                self.cover[c].append(one)
            src = self.register(face(rect, d), True, outs, one, self.direct)
            dst = self.register(face(rect, (d + 2) % 4), False, ins, one)
            self.places.append(
                (one, dict(f, name=f"{k}@{x},{y}", x=x, y=y, d=d), src, dst)
            )


def route(dom, g, end, seed, workers, dest):
    t = monotonic()
    b = Segmented(dom, g)
    built = monotonic() - t
    trials = []
    s = None
    if os.environ.get("MACRO_ROUTE_SEARCH") == "corridor":
        from route_search import probe

        s, st, trials = probe(
            b, dom, g, seed, min(end, t + max(0.01, (end - t) * 0.35)), workers
        )
    if s is None:
        s, st = solve(b.m, end, seed, workers)
    elapsed = monotonic() - t
    rec = dict(
        status=st, seconds=elapsed, build=built, cp=elapsed - built, probes=trials
    )
    seen = None
    if st in OK:
        bodies, nets, removed = decode(b, s)
        rec["removed"] = removed
        try:
            seen = seal(dom.q, dom.seg, bodies, nets, dest, end)
        except (FixtureFailure, InvalidCandidate, subprocess.TimeoutExpired) as e:
            rec["acceptance"] = str(e)
        else:
            rec["acceptance"] = "零步通过"
        rec["seal_seconds"] = monotonic() - t - elapsed
    return seen, rec


def packing_start(dom, seed):
    from physical_seed import pack
    from relax_macro import signature
    from macro_common import SIZES

    packed = pack(signature(dom.q, dom.seg), seed)
    if not packed:
        return None
    rng = Random(seed)
    available = defaultdict(list)
    for x, y, a, b in packed["rects"]:
        available[tuple(sorted((a, b)))].append((x, y, a, b))
    ox, oy = dom.frame[:2]
    poses = []
    for k, (n, _, _, fields) in dom.book.items():
        size = SIZES[fields["kind"]]
        group = available[tuple(sorted(size))]
        rng.shuffle(group)
        for _ in range(n):
            x, y, a, b = group.pop()
            d = rng.choice(
                [t for t in range(4) if size[:: (-1 if t % 2 else 1)] == (a, b)]
            )
            poses.append((k, ox + x, oy + y, d))
    return dict(
        poses=poses, poles=[(ox + x, oy + y) for x, y in packed["poles"]], axis=None
    )


def trim_poles(dom, g):
    """Only remove redundant chosen poles; a superset blocking clause remains respected."""
    remaining = [pose_rect(dom.book, p) for p in g["poses"]]
    keep = []
    poles = list(g["poles"])
    while remaining:

        def covered(p):
            px, py = p
            return [
                r
                for r in remaining
                if r[0] - 6 <= px <= r[0] + r[2] + 4
                and r[1] - 6 <= py <= r[1] + r[3] + 4
            ]

        pole = max(poles, key=lambda p: len(covered(p)))
        served = set(covered(pole))
        if not served:
            raise AssertionError("单位模型交付了无电机位")
        keep.append(pole)
        poles.remove(pole)
        remaining = [r for r in remaining if r not in served]
    return dict(g, poles=keep)


def run_block(q, seg, end, seed, workers, dest, previous=None):
    dom = Domain(q, seg)
    cuts = []
    warm = previous
    dest.mkdir(parents=True, exist_ok=True)
    output(dest / "合同.json", dict(q=q, segments=seg))
    turn = 0
    posed = False
    last = "UNKNOWN"
    focus = None
    while monotonic() < end - 0.05:
        turn += 1
        t = monotonic()
        # Periodically try all poses. Only this unrestricted call may prove unit infeasibility.
        full = turn % 7 == 0
        limit = min(end, t + min(18, max(3, (end - t) * 0.65)))
        local_focus = focus is not None and not full
        seed_trial = None
        native = None
        if full:
            proposed = None
        elif local_focus:
            proposed, focus = focus, None
        else:
            initial = warm
            if turn % 3 == 1 and (initial is None or turn > 1):
                initial = packing_start(dom, seed + turn) or initial
            native = dom.proposal(
                seed + turn, min(2, max(0.1, (limit - t) * 0.13)), initial, cuts
            )
            proposed = native["poses"]
        try:
            st = "UNKNOWN"
            if (
                native
                and native["stats"]
                and not any(
                    native["stats"][k]
                    for k in (
                        "overlap",
                        "missing",
                        "unpowered",
                        "cut_excess",
                        "blocked",
                    )
                )
            ):
                g = dict(poses=proposed, poles=native["poles"], axis=None)
                master = Units(dom, known=g, cuts=cuts, end=limit)
                s, st = solve(
                    master.m,
                    min(limit, monotonic() + 0.7),
                    seed + turn,
                    workers,
                    first=True,
                )
                seed_trial = st
            if st not in OK:
                master = Units(
                    dom,
                    proposed,
                    near=not (full or local_focus),
                    cuts=cuts,
                    end=limit,
                    flexible=local_focus,
                    pole_hint=native and native["poles"],
                )
                s, st = solve(master.m, limit, seed + turn, workers, first=True)
        except TimeoutError:
            st = "UNKNOWN"
        row = dict(
            turn=turn,
            domain=(
                "全域"
                if full
                else (
                    "拥堵邻域"
                    if local_focus
                    else "提示已验" if seed_trial in OK else "邻域"
                )
            ),
            seed_trial=seed_trial,
            proposal=native and native["stats"],
            regions_seen=native and native.get("regions", 0),
            unit=st,
            unit_s=monotonic() - t,
        )
        if st not in OK:
            log(dest / "内循环.jsonl", **row)
            if full and st == "INFEASIBLE":
                last = "单位证否"
                break
            if st == "INFEASIBLE":
                last = "候选域证否"
            else:
                last = "单位UNKNOWN"
            continue
        posed = True
        g = trim_poles(dom, master.result(s))
        warm = g
        trial = dest / f"位{turn:03}"
        output(trial / "单位.json", g)
        seen, rec = route(
            dom, g, min(end, monotonic() + 8), seed + turn, workers, trial
        )
        row["route"] = rec
        last = rec["status"]
        if seen:
            log(dest / "内循环.jsonl", **row)
            return seen, g, dict(turns=turn, posed=True, stop="零步通过")
        if last == "INFEASIBLE":
            found = separate(dom, g, min(end, monotonic() + 0.6))
            cuts.extend(found or [g])
            if os.environ.get("MACRO_FOCUS") == "1":
                from unit_model import congested_neighbourhood

                focus = congested_neighbourhood(dom, g, found)
            output(trial / "反馈.json", dict(regions=found, blocked=not found))
            row["regions"] = len(found)
        elif last in OK:
            last = "封口未验"
        log(dest / "内循环.jsonl", **row)
    return None, None, dict(turns=turn, posed=posed, stop=last)
