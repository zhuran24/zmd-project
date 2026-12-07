"""一个进程负责一个大区的逐叶赠电、二级反馈及多见证对口。"""

from pathlib import Path
from time import monotonic
from common_u import (
    SHAPE,
    SIDES,
    RUN,
    count,
    body_area,
    area_account,
    real_neighbours,
    pole_coords,
    pins_from,
    accepted_segments,
    read,
    output,
    log,
    digest,
)
from split_u import leaves
from physical_u import exact, prove, basic_rule, certify_leaf, assemble_real, FAILED, power_range


def selected_poles(plan, i, known):
    q = plan["blocks"][i]
    x, y, w, h = q["框"]
    return sorted(
        {
            p
            for j, s in known.items()
            if i != j and real_neighbours(q["框"], plan["blocks"][j]["框"])
            for p in pole_coords(s)
            if x - 6 <= p[0] <= x + w + 4 and y - 6 <= p[1] <= y + h + 4
        }
    )


def attempt(q, seg, donors, req, end, seed, dest, rec, seconds):
    cand, r = exact(q, seg, "self", min(end, monotonic() + seconds), seed, donors, req)
    r["request_limit"] = seconds
    rec.append(r)
    if cand:
        try:
            return certify_leaf(q, seg, cand, donors, dest)
        except FAILED as exc:
            r["reject"] = str(exc) or type(exc).__name__
    return None


def pinned(plan, i, assigned, external=None):
    q = plan["blocks"][i]
    result = []
    for r in plan["segments"][i]:
        j = r["peer"]
        other = (external or {}).get(r.get("outer")) if j is None else assigned.get(j)
        if other is None:
            result.append(r)
            continue
        slots = pins_from(q, r, other)
        if len(slots) != r["n"]:
            return None
        result.extend(dict(r, slots=[slot], n=1) for slot in slots)
    return result


def join_region(parent, plan, known, end, seed, dest, external=None):
    qs = plan["blocks"]
    # The archived tightness and connected traversal work for mixed rates.
    from join import leaf_orders

    lines = [
        (i, r["peer"], r["item"], r["n"])
        for i, rs in enumerate(plan["segments"])
        for r in rs
        if r["peer"] is not None and r["io"] == "出"
    ]
    tight, connected, _, _ = leaf_orders(dict(叶=dict(enumerate(qs)), 线路=lines))
    pool = {i: [known[i]] for i in tight}
    notes = []
    for k, order in enumerate([connected, tight, tight[::-1], tight[1:] + tight[:1]]):
        assigned = {}
        for i in order:
            q = qs[i]
            if monotonic() >= end:
                return None, None, notes + ["对口到时"]
            if external is None:
                locked = assigned
            else:
                # All internal ports of all border leaves remain on the accepted seam.
                locked = known
            seg = pinned(plan, i, locked, external)
            if seg is None:
                notes.append("跨区格位不在接收叶配额内")
                break
            current = next((s for s in pool[i] if accepted_segments(q, seg, s)), None)
            if not current:
                if end - monotonic() < 8:
                    return None, None, notes + ["对口余时不足八秒"]
                records = []
                # Keep every physical pole promised on the original macro witness.
                # A new witness never depends on a newly introduced neighbour pole here.
                current = attempt(
                    q,
                    seg,
                    selected_poles(plan, i, known),
                    pole_coords(known[i]),
                    end,
                    seed + k,
                    dest / f"序{k}叶{i}",
                    records,
                    10,
                )
                notes.append(dict(i=i, st=records))
                if not current:
                    break
                pool[i].append(current)
            assigned[i] = current
        if len(assigned) == len(qs):
            try:
                result = assemble_real(
                    parent, qs, [assigned[i] for i in range(len(qs))], dest / "大区"
                )
                return result, assigned, notes
            except FAILED as exc:
                notes.append(str(exc) or type(exc).__name__)
    return None, None, notes


def probe(plan, i, known, end, seed, dest, permanent, conditional):
    q = plan["blocks"][i]
    seg = plan["segments"][i]
    donors = selected_poles(plan, i, known)
    asks = []
    # Begin with already available poles. If they work, test self-supply cold
    # to distinguish gratuitous borrowing from a strictly attributable rescue.
    s = attempt(q, seg, donors, [], end, seed, dest, asks, 12)
    rescued = False
    if s and donors:
        _, r = exact(q, seg, "self", min(end, monotonic() + 5), seed)
        r["check"] = "独立自供对照"
        asks.append(r)
        rescued = r["status"] == "INFEASIBLE"
    if not s and asks[0]["status"] == "INFEASIBLE":
        candidate, r = exact(q, seg, "outside", min(end, monotonic() + 5), seed)
        asks.append(r)
        if r["status"] == "INFEASIBLE":
            rule = prove(q, seg, asks, min(end, monotonic() + 5), seed)
            if rule:
                permanent.append(rule)
        if candidate:
            bodies, _ = candidate
            external = [(u["x"], u["y"]) for u in bodies if u["kind"] == "供电桩"]
            requests = [
                dict(machine=u["name"], windows=[p for p in external if power_range(u, p)])
                for u in bodies
                if "spec" in u and not any(power_range(u, p) for p in donors)
            ]
            conditional.append(dict(basic_rule(q), q=q))
            r["requests"] = requests
            # Only the neighbour owning the entire 2x2 footprint can promise it.
            # Try one request; unfulfilled or multiple-owner requests drive a recut.
            for j, owner in list(known.items()):
                f = plan["blocks"][j]["框"]
                positions = [
                    p
                    for p in external
                    if f[0] <= p[0] <= f[0] + f[2] - 2 and f[1] <= p[1] <= f[1] + f[3] - 2
                ]
                if not positions or not real_neighbours(f, q["框"]):
                    continue
                re = []
                neighbour = attempt(
                    plan["blocks"][j],
                    plan["segments"][j],
                    selected_poles(plan, j, known),
                    pole_coords(owner) + positions,
                    end,
                    seed,
                    dest / f"借桩叶{j}",
                    re,
                    10,
                )
                asks.extend(re)
                if neighbour:
                    known[j] = neighbour
                    s = attempt(
                        q, seg, selected_poles(plan, i, known), [], end, seed, dest, asks, 12
                    )
                    if s:
                        rescued = True
                        break
    return s, dict(i=i, n=count(q), asked=asks, passed=bool(s), rescued=rescued)


def region(args):
    parent, outer, seed, end, dest, permanent = args
    begin = monotonic()
    dest = Path(dest)
    fresh, conditional = [], []
    best = None
    for turn in range(8):
        if end - monotonic() < 10:
            break
        folder = dest / f"内{turn:02}"
        plan, rec = leaves(
            parent, outer, permanent + fresh, conditional[-12:], seed + turn * 31, turn, end
        )
        rec.update(turn=turn)
        if plan:
            output(folder / "分法.json", plan)
            known = {}
            rec["checks"] = []
            order = sorted(
                range(len(plan["blocks"])),
                key=lambda i: (
                    any(SHAPE[k] == 1 for k in plan["blocks"][i]["规格"]),
                    -count(plan["blocks"][i]),
                    i,
                ),
            )
            start = monotonic()
            for i in order:
                if end - monotonic() < 10:
                    break
                s, check = probe(
                    plan, i, known, end, seed + i + turn, folder / f"叶{i}", fresh, conditional
                )
                rec["checks"].append(check)
                if s:
                    known[i] = s
            result = None
            if len(known) == len(order):
                result, chosen, rec["join"] = join_region(
                    parent, plan, known, end, seed, folder / "对口"
                )
                if chosen:
                    known = chosen
            rec.update(
                physical_seconds=monotonic() - start,
                passed=len(known),
                total=len(order),
                machines=sum(count(plan["blocks"][i]) for i in known),
                cross=plan["cross"],
                joined=bool(result),
            )
            snap = dict(
                path=str(folder.relative_to(RUN)),
                turn=turn,
                passed=rec["passed"],
                machines=rec["machines"],
                total=len(order),
                cross=plan["cross"],
                joined=bool(result),
                verified=sorted(known),
            )
            if result:
                output(folder / "定稿叶.json", [known[i] for i in range(len(order))])
            score = lambda z: (z["joined"], z["machines"], z["passed"], -z["cross"])
            if best is None or score(snap) > score(best):
                best = snap
        log(dest / "内循环.jsonl", **rec)
        if best and best["joined"]:
            break
    output(dest / "区域结果.json", dict(best=best, cuts=fresh, seconds=monotonic() - begin))
    return best, fresh
