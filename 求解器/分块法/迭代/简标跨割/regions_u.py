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
from split_u import leaves, complete_proof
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


def join_region(parent, plan, known, end, seed, dest, external=None, alternatives=None):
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
            donors = selected_poles(plan, i, available)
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
                    parent, qs, [assigned[i] for i in range(len(qs))], dest / "大区"
                )
                return result, assigned, notes
            except FAILED as exc:
                notes.append(str(exc) or type(exc).__name__)
    return None, None, notes


def probe(plan, i, known, end, seed, dest, permanent, alternatives):
    q = plan["blocks"][i]
    seg = plan["segments"][i]
    donors = selected_poles(plan, i, known)
    asks = []
    s = attempt(q, seg, donors, [], end, seed, dest, asks, 10, pinned(plan, i, known), alternatives=alternatives)
    rescued = False
    if not s and asks[-1]["mode"] == "free" and asks[-1]["status"] == "INFEASIBLE":
        rule, evidence = strict(q,seg,seed,end)
        main = asks[-1]
        asks.extend(evidence)
        if rule:
            permanent.append((rule,[main,*evidence]))
    elif not s and asks[-1]["mode"] == "self" and asks[-1]["status"] == "INFEASIBLE":
        candidate, r = exact(q, seg, "outside", min(end, monotonic() + 5), seed)
        asks.append(r)
        if r["status"] == "INFEASIBLE":
            rule, evidence = strict(q, seg, seed, end)
            asks.extend(evidence)
            if rule:
                main = next(a for a in asks if a.get("mode") == "self")
                permanent.append((rule, [main, r, *evidence]))
        if candidate:
            bodies, _ = candidate
            external = [(u["x"], u["y"]) for u in bodies if u["kind"] == "供电桩"]
            requests = [
                dict(
                    machine=u["name"],
                    windows=[p for p in external if power_range(u, p)],
                )
                for u in bodies
                if "spec" in u and not any(power_range(u, p) for p in donors)
            ]

            r["requests"] = requests
            # Only the neighbour owning the entire 2x2 footprint can promise it.
            # Try one request; unfulfilled or multiple-owner requests drive a recut.
            for j, owner in list(known.items()):
                f = plan["blocks"][j]["框"]
                positions = [
                    p
                    for p in external
                    if f[0] <= p[0] <= f[0] + f[2] - 2
                    and f[1] <= p[1] <= f[1] + f[3] - 2
                ]
                if not positions or not real_neighbours(f, q["框"]):
                    continue
                re = []
                neighbour = attempt(
                    plan["blocks"][j],
                    plan["segments"][j],
                    selected_poles(plan, j, known),
                    list(borrowed_poles_only(plan, j, known)) + positions,
                    end,
                    seed,
                    dest / f"借桩叶{j}",
                    re,
                    10,
                    initial=owner,
                )
                asks.extend(re)
                if neighbour:
                    known[j] = neighbour
                    s = attempt(
                        q,
                        seg,
                        selected_poles(plan, i, known),
                        [],
                        end,
                        seed,
                        dest,
                        asks,
                        10,
                    )
                    if s:
                        rescued = True
                        break
    return s, dict(i=i, n=count(q), asked=asks, passed=bool(s), rescued=rescued)


def region(parent, outer, seed, end, dest, library, join_deadline, initial=None, max_turns=24, baseline=False):
    begin = monotonic()
    conditional = []
    disproved = dict(initial[2]) if initial else {}
    active = set(initial[1]["active"]) if initial else set()
    best = None
    fresh = []

    def publish(i, proof):
        rule, evidence = proof
        source = dict(
            path=str(folder.relative_to(RUN)),
            i=i,
            q=qs[i],
            segments=plan["segments"][i],
        )
        if library.publish(rule, evidence, source):
            active.add(digest(rule))
            fresh.append(digest(rule))
            return True
        return False

    from split_u import topologies
    choices = topologies(parent)
    tried = {tuple(c) for c in initial[1].get("delivery_choices", [])} if initial else set()
    remaining = [c for c in choices if c not in tried]
    deep_turns = 0
    for turn in range(72):
        if monotonic() + .1 >= end or deep_turns >= max_turns:
            break
        folder = dest / f"内{turn:02}"
        local = conditional[-8:]
        if initial is not None and turn == 0 and initial[0]:
            plan, rec, _ = initial
        else:
            if not remaining:
                remaining = list(choices)
            plan, rec = leaves(parent, outer, library.pool, local, seed + 31*turn, turn,
                               end, choice=remaining.pop(0), active=active)
        rec.update(turn=turn, conditional=len(local), local_rules=list(local), added_conditions=[])
        rec["seed"] = seed + 31 * turn
        for trial in rec["trials"]:
            if trial["status"] == "INFEASIBLE" and trial["clean"]:
                m, method = trial["m"], trial["method"]
                disproved[f"{m}/{method}"] = dict(m=m, method=method, ids=trial["installed"],
                    turn=turn, engine="CP-SAT", clean=True, status="INFEASIBLE")
        if plan:
            output(folder / "分法.json", plan)
            qs = plan["blocks"]
            known = {}
            pool = {i: [] for i in range(len(qs))}
            rec.update(checks=[], screens=[], cuts=[], join=None)
            live_hits = library.pool.violations(qs)
            active.update(key for _, key in live_hits)
            rec["live_hits"] = live_hits
            dead = bool(live_hits)
            screen_start = monotonic()
            for i, q in enumerate(qs):
                checks = []
                for lv in (1, 2):
                    deadline = screen_start + (
                        i + (0.22 if lv == 1 else 1)
                    ) * 1.10 / len(qs)
                    st, proof = quick(q, lv, deadline=min(deadline,end))
                    checks.append(st)
                    if proof:
                        publish(i, proof)
                        rec["cuts"].append(digest(proof[0]))
                        dead = True
                        break
                rec["screens"].append(checks)
            rec["screen_seconds"] = monotonic() - screen_start

            if not dead:
                deep_turns += 1
            rec["deep_turns"] = deep_turns

            def priority(i):
                q = qs[i]
                area = q["框"][2] * q["框"][3]
                slack = (
                    area
                    - body_area(q)
                    - len(q["过界带"])
                    - area_account(q)["固定及预留"]
                )
                # Penalize difficult ports at equal room per machine.
                burden = (
                    0.14 * any(SHAPE[k] == 1 for k in q["规格"])
                    + 0.012 * len(q["过界带"])
                    + 0.016 * count(q)
                )
                return count(q), body_area(q), burden - slack / area, i

            pending = sorted(range(len(qs)), key=priority)
            result = None
            while pending and not dead:
                # A cache hit can supply the next one. Recompute donors after every adoption.
                for i in list(pending):
                    seen, hit = CACHE.fetch(
                        qs[i],
                        plan["segments"][i],
                        selected_poles(plan, i, known),
                        [],
                        folder / f"叶{i}",
                    )
                    if hit:
                        known[i] = seen
                        rec["checks"].append(
                            dict(
                                i=i,
                                n=count(qs[i]),
                                asked=[hit],
                                passed=True,
                                rescued=False,
                            )
                        )
                        pending.remove(i)
                        break
                else:
                    i = pending.pop(0)
                    if monotonic() + 0.25 >= end:
                        break
                    leaf_end = (monotonic() + (end-monotonic()) / (1+len(pending))
                                if baseline else end)
                    proof = []
                    seen, check = probe(
                        plan,
                        i,
                        known,
                        leaf_end,
                        seed + i + turn,
                        folder / f"叶{i}",
                        proof,
                        pool[i],
                    )
                    rec["checks"].append(check)
                    unknown = next((ask for ask in reversed(check["asked"])
                                    if ask.get("mode") in ("self","outside","free")
                                    and ask["status"]=="UNKNOWN"), None)
                    defer = not baseline and not seen and not proof and unknown is not None
                    if defer:
                        condition = dict(q=qs[i], i=i, turn=turn,
                                         mode=unknown["mode"], status="UNKNOWN")
                        conditional.append(condition)
                        rec["added_conditions"].append(condition)
                    if seen:
                        known[i] = seen
                    if defer and len(known) < len(qs) - 1:
                        break
                    if proof:
                        publish(i, proof[0])
                        rec["cuts"].append(digest(proof[0][0]))
                        if (
                            not baseline and turn < max_turns - 1
                            and end - monotonic() > 8
                            and len(known) < 0.6 * len(qs)
                        ):
                            break
            if len(known) == len(qs):
                join_end = join_deadline
                rec["join_budget"] = join_end - monotonic()
                result, chosen, rec["join"] = join_region(
                    parent, plan, known, join_end, seed, folder / "对口", alternatives=pool
                )
                if chosen:
                    known = chosen
                    output(folder / "定稿叶.json", [known[i] for i in range(len(qs))])
            snap = dict(
                path=str(folder.relative_to(RUN)),
                turn=turn,
                passed=len(known),
                total=len(qs),
                machines=sum(count(qs[i]) for i in known),
                cross=plan["cross"],
                joined=bool(result),
                verified=sorted(known), checked=len(rec["checks"]), screened=dead,
            )

            def score(s):
                return (s["joined"], s["machines"], s["passed"], -s["cross"])

            if best is None or score(snap) > score(best):
                best = snap
        log(dest / "内循环.jsonl", **rec)
        if (best and (best["joined"] or baseline)) or complete_proof(parent, disproved):
            break
    output(
        dest / "区域结果.json",
        dict(best=best, cuts=fresh, topologies=disproved, seconds=monotonic() - begin),
    )
    return best, disproved
