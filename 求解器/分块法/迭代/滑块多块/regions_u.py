"""一个进程负责一个大区的逐叶赠电、二级反馈及多见证对口。"""

from fast_positive import search, candidate, port_key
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

from screens_soft import quick, fixture
from wiring import strict
from physical_u import exact, certify_leaf, assemble_real, FAILED, power_range

CACHE = None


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


def reroute_fixed_poses(q, seg, donors, req, end, seed, dest, rec, witness):
    start = monotonic()
    cand, record = exact(q, seg, "fixed_poses", min(end, start+0.35), seed,
                         donors, req, initial=witness)
    rec.append(record)
    if cand:
        try:
            seen = certify_leaf(q, seg, cand, donors, dest)
        except FAILED as exc:
            record["reject"] = str(exc) or type(exc).__name__
        else:
            record.update(accepted=True, seconds=monotonic()-start)
            output(dest/"来源.json", record)
            if CACHE:
                CACHE.save(q, seg, cand, seen, dest)
            return seen
    return None


def empty_leaf(q):
    return not count(q) and not q["过界带"] and not any(
        q.get(key) for key in ("核心","墙口","成品箱"))


def attempt(
    q, seg, donors, req, end, seed, dest, rec, seconds, preferred=None, initial=None, alternatives=None
):
    if CACHE:
        seen, hit = CACHE.fetch(q, seg, donors, req, dest)
        if hit:
            rec.append(hit)
            return seen
    if not req and empty_leaf(q):
        cand = [], []
        seen = certify_leaf(q, seg, cand, (), dest)
        rec.append(dict(mode="空叶",status="验通"))
        if CACHE:
            CACHE.save(q,seg,cand,seen,dest)
        return seen
    align = initial is not None
    start = monotonic()
    candidates, hint = search(q, seg, req, end, seed, align)
    fr = dict(mode="摆块", status="无正式正例", seconds=monotonic() - start,
              phase="对口" if align else "自由", required=list(req), verified=0)
    rec.append(fr)
    adopted = []
    for fast in candidates:
        target = dest if not adopted else dest / f"候选{len(adopted)}"
        cand = candidate(q, fast)
        try:
            seen = certify_leaf(q, seg, cand, donors, target)
        except FAILED as exc:
            fr["reject"] = str(exc) or type(exc).__name__
            continue
        adopted.append(seen)
        fr.update(status="验通", seconds=monotonic() - start, verified=len(adopted))
        output(target / "来源.json", fr)
        if CACHE:
            CACHE.save(q, seg, cand, seen, target)
        if alternatives is None:
            break
    if adopted:
        if alternatives is not None:
            alternatives.extend(adopted[1:])
        return adopted[0]
    rescue = hint or initial
    if rescue:
        seen = reroute_fixed_poses(q, seg, donors, req, end, seed, dest, rec, rescue)
        if seen:
            return seen
    if align and count(q) and "墙口" in q and min(q["框"][2:]) >= 10:
        # Keep the accepted machine positions while allowing all local poles
        # to move, including the corner leaf's own required donor poles.
        cand, record = exact(q,seg,"power_poses",min(end,monotonic()+.45),seed,
                             donors,req,initial=candidate(q,initial))
        rec.append(record)
        if cand:
            try:
                seen = certify_leaf(q,seg,cand,donors,dest)
            except FAILED as exc:
                record["reject"] = str(exc) or type(exc).__name__
            else:
                record["accepted"] = True
                if CACHE:
                    CACHE.save(q,seg,cand,seen,dest)
                output(dest/"来源.json",record)
                return seen
    if not align and not req and count(q):
        free, evidence = exact(q,seg,"free",min(end,monotonic()+2.0),seed)
        rec.append(evidence)
        if evidence["status"] == "INFEASIBLE":
            return None
        if free:
            cand, record = exact(q,seg,"power_poses",min(end,monotonic()+.50),
                                 seed,donors,initial=free)
            rec.append(record)
            if cand:
                try:
                    seen = certify_leaf(q,seg,cand,donors,dest)
                except FAILED as exc:
                    record["reject"] = str(exc) or type(exc).__name__
                else:
                    record["accepted"] = True
                    output(dest/"来源.json",record)
                    if CACHE:
                        CACHE.save(q,seg,cand,seen,dest)
                    return seen
        rescue = None
        seconds = 11.0
    initial = rescue
    cp_start = monotonic()
    cand, r = exact(
        q,
        seg,
        "self",
        min(end, monotonic() + seconds),
        seed,
        donors,
        req,
        preferred,
        initial,
    )
    r.update(request_limit=seconds, initial=("known" if align else "摆块") if initial else None)
    rec.append(r)
    if cand:
        try:
            seen = certify_leaf(q, seg, cand, donors, dest)
            r.update(accepted=True, seconds=monotonic() - cp_start)
            output(dest / "来源.json", r)
            if CACHE:
                CACHE.save(q, seg, cand, seen, dest)
            return seen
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


def borrowed_poles_only(plan, i, known):
    """按封口所用的实际邻桩，加验受电设备与其本叶内桩的覆盖。"""
    needed = set()
    own = set(pole_coords(known[i]))
    for j, seen in known.items():
        if i == j or not real_neighbours(plan["blocks"][i]["框"], plan["blocks"][j]["框"]):
            continue
        used = own.intersection(map(tuple, seen.get("现有桩", ())))
        if not used:
            continue
        inside = pole_coords(seen)
        for obj in seen["施工清单"]["施工"]:
            k = obj["种类"]
            if k[0] not in ("制造", "协议储存箱"):
                continue
            unit = dict(x=obj["位置"][0], y=obj["位置"][1],
                        kind=k[1] if k[0] == "制造" else k[0], d=SIDES.index(k[-1]))
            if not any(power_range(unit, p) for p in inside):
                needed.update(p for p in used if power_range(unit, p))
    return tuple(sorted(needed))


def join_region(parent, plan, known, end, seed, dest, external=None, alternatives=None, donors_outer=()):
    qs = plan["blocks"]
    # The archived tightness and connected traversal work for mixed rates.
    from join import leaf_orders

    lines = [
        (i, r["peer"], r["item"], r["n"])
        for i, rs in enumerate(plan["segments"])
        for r in rs
        if r["peer"] is not None and r["io"] == "出"
    ]
    tight, connected, _, adjacency = leaf_orders(dict(叶=dict(enumerate(qs)), 线路=lines))
    pool = {i: [known[i], *(alternatives or {}).get(i, [])][:3] for i in tight}
    degree = sorted(tight, key=lambda i: -len(adjacency[i]))
    orders = [degree]
    for i in tight:
        opposite = [j for j in tight if j != i and not real_neighbours(qs[i]["框"], qs[j]["框"])]
        if opposite:
            first = [i, opposite[0]]
            orders.append(first + [j for j in tight if j not in first])
    orders.extend([connected, tight, tight[::-1], tight[1:] + tight[:1]])
    orders = list(dict.fromkeys(map(tuple, orders)))
    notes = []
    for k, order in enumerate(orders):
        order_end = min(end, monotonic() + max(2.4, (end-monotonic()) / (len(orders)-k)))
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
            available = known | assigned
            req = borrowed_poles_only(plan, i, available)
            donors = set(selected_poles(plan, i, available)) | set(donors_outer)
            eligible = [s for s in pool[i] if accepted_segments(q, seg, s)
                        and set(req) <= set(pole_coords(s))
                        and set(map(tuple, s.get("现有桩", []))) <= set(donors)]
            current = eligible[k % len(eligible)] if eligible else None
            if not current:
                if monotonic() >= order_end:
                    break
                records = []
                current = attempt(
                    q, seg, donors, req, order_end, seed + k,
                    dest / f"序{k}叶{i}", records, 10, initial=known[i],
                )
                notes.append(dict(i=i, st=records))
                if not current:
                    break
                if port_key(current) not in {port_key(s) for s in pool[i]}:
                    pool[i] = [*pool[i][:2], current]
            assigned[i] = current
        if len(assigned) == len(qs):
            try:
                result = assemble_real(
                    parent, qs, [assigned[i] for i in range(len(qs))], dest / "大区", donors_outer
                )
                return result, assigned, notes
            except FAILED as exc:
                notes.append(str(exc) or type(exc).__name__)
    return None, None, notes

