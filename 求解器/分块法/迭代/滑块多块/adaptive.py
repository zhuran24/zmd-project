"""按需下调天花板滑块 C + 自由长方形多块无缝铺满（含错缝与 5 块风车形）；直解优先，顶层分法限时防独吞。"""
from dataclasses import dataclass, field
import os
from pathlib import Path
from time import monotonic

from common_u import (
    OK,
    RUN,
    SIDES,
    accepted_segments,
    body_area,
    count,
    digest,
    edge,
    face_tag,
    log,
    output,
    pins_from,
    pole_coords,
    read,
    real_neighbours,
    step,
)
from district import district_hits, fast_district_disproof
from fast_positive import raw_search
from physical_u import FAILED, assemble_real, certify_leaf, exact
from regions_u import attempt, join_region
from screens_soft import quick
from split_u import cap_schedule, m_candidates, separate
from wiring import strict


@dataclass
class Result:
    status: str
    seen: dict | None = None
    blocks: list = field(default_factory=list)
    leaves: list = field(default_factory=list)
    machines: int = 0
    passed: int = 0
    rule: dict | None = None
    requests: list = field(default_factory=list)


@dataclass
class Context:
    cache: object
    witnesses: object
    case_dir: Path
    region_rules: list = field(default_factory=list)
    district: int | None = None
    method: str | None = None

    def record_region(self, cut, q, seg, dest, trigger):
        if any(
            c["kind"] == cut["kind"] and c["rule"] == cut["rule"]
            for c in self.region_rules
        ):
            return
        cut["source"] = dict(
            q=q,
            segments=seg,
            path=str(dest.relative_to(RUN)),
            i=self.district,
            method=self.method,
            trigger=trigger,
        )
        self.region_rules.append(cut)
        log(self.case_dir / "永久大区割.jsonl", cut=cut)


def pinned_outer(q, seg, known):
    """邻区/邻块编号 -> 其已验见证。每条合同保留原索引及条数，只收窄真实格位。"""
    out = []
    for r in seg:
        other = known.get(r.get("peer"))
        if other is None:
            out.append(dict(r))
            continue
        slots = pins_from(q, r, other)
        if len(set(slots)) != r["n"]:
            raise ValueError("邻块见证与公共边合同不符")
        out.append(dict(r, slots=sorted(slots)))
    return out


def near(q, donors):
    x, y, w, h = q["框"]
    return sorted(
        {(a, b) for a, b in donors if x - 6 <= a <= x + w + 4 and y - 6 <= b <= y + h + 4}
    )


def atom(q, seen):
    return Result("FEASIBLE", seen, [q], [seen], count(q), 1)


def native_probe(q, seg, donors, end, seed, dest, ctx, rec):
    start = monotonic()
    stream = raw_search(q, seg, donors, end, seed)
    try:
        for cand in stream:
            try:
                seen = certify_leaf(q, seg, cand, donors, dest)
            except FAILED as exc:
                rec.append(dict(mode="摆块", rejected=str(exc)[:180]))
                continue
            ctx.witnesses.save(q, seg, cand, seen, dest)
            rec.append(
                dict(mode="摆块", status="FEASIBLE", seconds=monotonic() - start)
            )
            return atom(q, seen)
    finally:
        stream.close()
    rec.append(dict(mode="摆块", status="UNKNOWN", seconds=monotonic() - start))
    return Result("UNKNOWN")


def direct(q, seg, donors, end, seed, dest, ctx, rec):
    """不切块直解：N > 24 仅 0.5s 摆块快探；N <= 24 跑摆块；N <= 10 追加 FreePower / self / outside。"""
    n = count(q)

    def ask(mode, seconds, **kwargs):
        if monotonic() >= end:
            row = dict(mode=mode, status="UNKNOWN", budget=0, seconds=0)
            cand = None
        else:
            cand, row = exact(
                q, seg, mode, min(end, monotonic() + seconds), seed, **kwargs
            )
        rec.append(row)
        return cand, row["status"]

    def accept(cand, mode):
        if cand is None:
            return None
        try:
            seen = certify_leaf(q, seg, cand, donors, dest)
        except FAILED as exc:
            rec.append(dict(mode=mode, rejected=str(exc)[:180]))
            return None
        ctx.witnesses.save(q, seg, cand, seen, dest)
        return seen

    special = not n or ("核心" in q and n <= 2)
    if special:
        seen = attempt(q, seg, (), [], end, seed, dest, rec, 8)
        if seen:
            return atom(q, seen)
        last = next(
            (r for r in reversed(rec) if r.get("mode") in ("free", "self")), {}
        )
        if last.get("status") != "INFEASIBLE":
            return Result("UNKNOWN")
        if last["mode"] == "free":
            return Result("INFEASIBLE")
    else:
        duration = 0.5 if n > 24 else (0.9 if n > 10 else 1.6)
        placed = native_probe(
            q, seg, donors, min(end, monotonic() + duration), seed, dest, ctx, rec
        )
        if placed.status == "FEASIBLE" or n > 10:
            return placed
        free, st = ask("free", 1.2 if n >= 8 else 1.8)
        if st == "INFEASIBLE":
            return Result("INFEASIBLE")
        if free:
            posed, _ = ask("power_poses", 0.5, donated=donors, initial=free)
            if seen := accept(posed, "power_poses"):
                return atom(q, seen)
        cand, st = ask("self", 2.5 if n >= 8 else 8.0)
        if seen := accept(cand, "self"):
            return atom(q, seen)
        if st != "INFEASIBLE":
            if donors:
                cand, _ = ask("self", 2.5, donated=donors)
                if seen := accept(cand, "rescued"):
                    rec.append(dict(mode="rescued", status="FEASIBLE"))
                    return atom(q, seen)
            return Result("UNKNOWN")

    external, outside = ask("outside", 3.0)
    requests = (
        [
            (u["x"], u["y"])
            for u in external[0]
            if u["kind"] == "供电桩" and u.get("active", True)
        ]
        if external
        else []
    )
    if donors:
        cand, st = ask("self", 3.0, donated=donors)
        rec[-1]["donors"] = donors
        rec[-1]["mode"] = "rescued"
        if seen := accept(cand, "rescued"):
            return atom(q, seen)
        if st != "INFEASIBLE":
            return Result("UNKNOWN")
    if outside == "INFEASIBLE":
        return Result("INFEASIBLE")
    return Result("NO_POLE_ROOM", requests=requests)


def atomic_plan(q, seg, blocks, leaves):
    """从实际格对还原原子邻接关系（适用任意多块、T 字错缝与 5 块风车形），外口回指当前节点段号。"""
    owners = {}
    for i, b in enumerate(blocks):
        x, y, w, h = b["框"]
        for a in range(x, x + w):
            for t in range(y, y + h):
                owners[a, t] = i
    segments, cross = [], 0
    for b, seen in zip(blocks, leaves, strict=True):
        rows = []
        for p in seen["实际格位"]:
            side, io, it, rate = (p[k] for k in ("边", "向", "货", "速"))
            d = SIDES.index(side)
            peer = owners.get(step(p["位置"], d))
            outer = None
            if peer is None:
                t = p["位置"][d % 2] - q["框"][d % 2]
                outer = next(
                    j
                    for j, r in enumerate(seg)
                    if face_tag(r) == (side, io, it, rate)
                    and t in r["slots"]
                    and tuple(p["位置"]) == edge(q["框"], side, t)
                )
            else:
                cross += int(io == "出")
            rows.append(
                dict(
                    side=side,
                    io=io,
                    item=it,
                    rate=rate,
                    n=1,
                    slots=[p["格"]],
                    peer=peer,
                    outer=outer,
                )
            )
        segments.append(rows)
    return dict(blocks=blocks, segments=segments, cross=cross)


def offer_poles(child, owner, wanted, donors, end, seed, dest, ctx):
    """仅向拥有整个 2×2 足迹的相邻兄弟叶申请桩，保住它已承诺的所有接点与桩。"""
    leaves = list(owner.leaves)
    changed = False
    for j, (q, seen) in enumerate(zip(owner.blocks, leaves, strict=True)):
        x, y, w, h = q["框"]
        need = {p for p in wanted if x <= p[0] <= x + w - 2 and y <= p[1] <= y + h - 2}
        if not need or not real_neighbours(child["框"], q["框"]) or monotonic() >= end:
            continue
        own = set(pole_coords(seen))
        if need <= own:
            continue
        ports = [
            dict(
                side=p["边"],
                io=p["向"],
                item=p["货"],
                rate=p["速"],
                n=1,
                slots=[p["格"]],
                peer=None,
            )
            for p in seen["实际格位"]
        ]
        borrowed = list(map(tuple, seen.get("现有桩", [])))
        cand, _ = exact(
            q,
            ports,
            "self",
            min(end, monotonic() + 2.5),
            seed,
            donated=borrowed,
            required=sorted(own | need),
        )
        if cand:
            try:
                leaves[j] = certify_leaf(q, ports, cand, borrowed, dest / f"叶{j}")
            except FAILED:
                continue
            ctx.witnesses.save(q, ports, cand, leaves[j], dest / f"叶{j}")
            changed = True
    return leaves if changed else None


def adaptive_node(
    q,
    seg,
    donors,
    library,
    *,
    ctx,
    end,
    seed,
    dest,
    depth=0,
    max_splits=None,
    scan_only=False,
):
    started = monotonic()
    whole_budget = max(0.0, end - started)
    donors = near(q, donors)
    n = count(q)
    caps = cap_schedule(n)
    journal = dict(
        q=q,
        segments=seg,
        donors=donors,
        depth=depth,
        cap_schedule=caps,
        asked=[],
        trials=[],
    )
    asks = journal["asked"]

    def finish(value, reason):
        if (
            depth == 0
            and value.status == "FEASIBLE"
            and reason in ("单块", "快摆扫描", "叶缓存", "无刀后单块补验")
        ):
            ctx.cache.save(
                q,
                seg,
                dict(
                    joined=True,
                    atomic=True,
                    path=str((dest / "叶").relative_to(RUN)),
                    donors=value.seen.get("现有桩", []),
                ),
            )
        journal.update(
            status=value.status,
            reason=reason,
            machines=value.machines,
            passed=value.passed,
            seconds=monotonic() - started,
        )
        output(dest / "结点.json", journal)
        return value

    def publish(rule, evidence):
        key = digest(rule)
        output(
            dest / "证明.json",
            dict(id=key, q=q, segments=seg, rule=rule, evidence=evidence),
        )
        library.publish(
            rule,
            evidence,
            dict(q=q, segments=seg, path=str(dest.relative_to(RUN))),
        )
        return Result("INFEASIBLE", rule=rule)

    def fallback_positive(cand, mode):
        if cand is None:
            return None
        try:
            seen = certify_leaf(q, seg, cand, donors, dest / "叶")
        except FAILED as exc:
            asks.append(dict(mode=mode, rejected=str(exc)[:180]))
            return None
        ctx.witnesses.save(q, seg, cand, seen, dest / "叶")
        return finish(atom(q, seen), "无刀后单块补验")

    def confirmed(reason):
        r, ev = strict(q, seg, seed, end)
        base = [
            row
            for row in asks
            if row.get("mode") in ("self", "outside", "free")
            and row.get("status") == "INFEASIBLE"
        ]
        asks.extend(ev)
        if r:
            return finish(publish(r, base + ev), reason)
        if any(row["mode"] == "free" for row in base):
            return finish(Result("INFEASIBLE"), reason)
        status = "NO_POLE_ROOM" if any(row["mode"] == "self" for row in base) else "UNKNOWN"
        return finish(Result(status), reason + "（无整面永久证明）")

    def check_district(seconds, trigger):
        cut = fast_district_disproof(
            q, seg, library.pool, min(end, monotonic() + seconds)
        )
        if cut:
            ctx.record_region(cut, q, seg, dest, trigger)
            return finish(Result("INFEASIBLE"), trigger)
        return None

    if monotonic() >= end:
        return finish(Result("UNKNOWN"), "deadline")

    state, how = ctx.cache.fetch(q, seg, dest / "平移", donors)
    if state:
        folder = RUN / state["path"]
        journal["cache_source"] = state["path"]
        if state.get("atomic"):
            seen = read(folder / "见证.json")
            if accepted_segments(q, seg, seen):
                return finish(atom(q, seen), "大区单叶缓存" + how)
            raise ValueError("大区单叶缓存错段")
        seen = read(folder / "对口/大区/见证.json")
        if accepted_segments(q, seg, seen):
            blocks = read(folder / "分法.json")["blocks"]
            return finish(
                Result(
                    "FEASIBLE",
                    seen,
                    blocks,
                    read(folder / "定稿叶.json"),
                    n,
                    len(blocks),
                ),
                "子树缓存" + how,
            )

    seen, hit = ctx.witnesses.fetch(q, seg, donors, [], dest / "叶")
    if seen and accepted_segments(q, seg, seen):
        return finish(atom(q, seen), "叶缓存")

    if scan_only:
        return finish(
            native_probe(q, seg, donors, end, seed, dest / "叶", ctx, asks), "快摆扫描"
        )

    initial_leaves = len(library.pool.rules)
    hits = library.pool.violations([q])
    if hits:
        return finish(
            Result("INFEASIBLE", rule=library.pool.rules[hits[0][1]]), "永久割命中"
        )

    for level, sec in ((1, 0.22), (2, 0.30)):
        if level == 2 and n > 14:
            continue
        st, proof = quick(q, level, deadline=min(end, monotonic() + sec))
        asks.append(dict(mode=f"快筛{level}", status=st))
        if proof:
            return finish(publish(*proof), "快筛证死")

    result = direct(q, seg, donors, end, seed, dest / "叶", ctx, asks)
    if result.status == "INFEASIBLE":
        return confirmed("单块严格证死")
    if result.status != "UNKNOWN" or (
        n < 2 and not (n and ("核心" in q or "空地" in q))
    ):
        return finish(result, "单块")

    if next(district_hits(ctx.region_rules, [q]), None) is not None:
        return finish(Result("INFEASIBLE"), "多块域守卫")

    best = Result("UNKNOWN")
    local, active = [], set()
    limit = (
        max_splits
        if max_splits is not None
        else (6 if depth else (28 if whole_budget > 120.0 else 12))
    )
    gear = 0
    unknown_streak = 0
    workers = min(3, len(os.sched_getaffinity(0)))

    for turn in range(limit):
        if monotonic() + 0.05 >= end:
            break
        cap = caps[gear]
        ms = m_candidates(q, cap)
        if not ms:
            break
        plans, trials = [], []
        for m in ms:
            if monotonic() + 0.03 >= end:
                break
            per_m = 0.85 if m <= 2 else (1.15 if m <= 4 else 1.40)
            plan, record = separate(
                q,
                seg,
                library.pool,
                local,
                active,
                (m, cap),
                seed + 31 * turn + 7 * m,
                min(end, monotonic() + per_m),
                workers,
                region_rules=ctx.region_rules,
            )
            trials.append(record)
            if plan:
                plans.append(plan)

        event = dict(
            gear=gear,
            cap=cap,
            ms=ms,
            directions=trials,
            avoid=len(local),
        )
        journal["trials"].append(event)

        if not plans:
            if gear + 1 < len(caps):
                old_c = caps[gear]
                gear += 1
                unknown_streak = 0
                event["slider_shift"] = dict(
                    from_cap=old_c, to_cap=caps[gear], reason="当前档无可行分法"
                )
                continue
            if trials and all(t["status"] == "INFEASIBLE" for t in trials):
                if n <= 7:
                    for mode in ("free", "outside"):
                        if monotonic() >= end:
                            break
                        cand, row = exact(q, seg, mode, min(end, monotonic() + 5), seed)
                        asks.append(row)
                        if mode == "free":
                            value = fallback_positive(cand, mode)
                            if value:
                                return value
                            if row["status"] == "INFEASIBLE":
                                return confirmed("无切法后免费供电证否")
                        elif row["status"] == "INFEASIBLE" and monotonic() < end:
                            sc, sr = exact(
                                q,
                                seg,
                                "self",
                                min(end, monotonic() + 5),
                                seed,
                                donated=donors,
                            )
                            if donors:
                                sr["mode"] = "rescued"
                            asks.append(sr)
                            value = fallback_positive(sc, sr["mode"])
                            if value:
                                return value
                            if sr["status"] == "INFEASIBLE" and not donors:
                                return confirmed("无切法后自供与外桩证否")
                if not local and monotonic() < end:
                    disproved = check_district(3.0, "无刀干净复证")
                    if disproved:
                        return disproved
                break
            continue

        plan = min(plans, key=lambda p: p["objective"])
        m = len(plan["blocks"])
        folder = dest / f"刀{turn:02}"
        output(folder / "分块.json", plan)

        # 顶层大区（depth == 0）单次候选分法划定独立子时限，杜绝首种分法独吞整区 75 秒
        if depth == 0:
            rem = max(0.0, end - monotonic())
            if whole_budget > 120.0:
                slice_sec = max(14.0, min(32.0, 0.25 * rem))
            else:
                slice_sec = max(11.5, min(16.5, 0.32 * rem))
            attempt_end = min(end, monotonic() + slice_sec)
        else:
            attempt_end = end

        event.update(
            m=m,
            method=plan["topology"],
            tiling=plan["tiling"],
            cross=plan["cross"],
            knife=plan["knives"],
            sizes=[count(b) for b in plan["blocks"]],
            attempt_budget=round(max(0.0, attempt_end - monotonic()), 3),
            children=[],
        )

        order = sorted(
            range(m),
            key=lambda i: (count(plan["blocks"][i]), body_area(plan["blocks"][i]), i),
        )
        children, known = {}, {}
        for pos_idx, i in enumerate(order):
            child = plan["blocks"][i]
            rem_attempt = max(0.0, attempt_end - monotonic())
            heavy_after = sum(
                1 for k_idx in order[pos_idx + 1 :] if count(plan["blocks"][k_idx]) > 0
            )
            if (
                heavy_after > 0
                and count(child) > 10
                and rem_attempt > 3.0 * (heavy_after + 1)
            ):
                child_end = monotonic() + max(4.0, rem_attempt - 2.2 * heavy_after)
            else:
                child_end = attempt_end

            ports = pinned_outer(child, plan["segments"][i], known)
            available = donors + [p for s in known.values() for p in pole_coords(s)]
            res = adaptive_node(
                child,
                ports,
                available,
                library,
                ctx=ctx,
                end=child_end,
                seed=seed + 53 * (turn + 1) + i,
                dest=folder / f"子{i}",
                depth=depth + 1,
            )
            if res.requests and children and monotonic() < attempt_end:
                for j in order:
                    if j not in children or not real_neighbours(
                        child["框"], plan["blocks"][j]["框"]
                    ):
                        continue
                    previous = children[j]
                    moved = offer_poles(
                        child,
                        previous,
                        res.requests,
                        donors,
                        min(attempt_end, monotonic() + 3.0),
                        seed,
                        folder / f"借桩{j}给{i}",
                        ctx,
                    )
                    if moved:
                        try:
                            fixed = (
                                moved[0]
                                if len(moved) == 1
                                else assemble_real(
                                    plan["blocks"][j],
                                    previous.blocks,
                                    moved,
                                    folder / f"借桩{j}给{i}/子树",
                                    donors,
                                )
                            )
                        except FAILED:
                            fixed = None
                        if fixed:
                            previous.seen, previous.leaves, known[j] = (
                                fixed,
                                moved,
                                fixed,
                            )
                            available = donors + [
                                p for s in known.values() for p in pole_coords(s)
                            ]
                            res = adaptive_node(
                                child,
                                ports,
                                available,
                                library,
                                ctx=ctx,
                                end=attempt_end,
                                seed=seed + 71 + j,
                                dest=folder / f"借桩子{i}",
                                depth=depth + 1,
                            )
                            event["rescued"] = res.status == "FEASIBLE"
                            if res.status == "FEASIBLE":
                                break

            event["children"].append(
                dict(
                    i=i,
                    n=count(child),
                    status=res.status,
                    rule=digest(res.rule) if res.rule else None,
                )
            )
            covered = res.machines + sum(s.machines for s in children.values())
            passed = res.passed + sum(s.passed for s in children.values())
            if (covered, passed) > (best.machines, best.passed):
                best = Result("UNKNOWN", machines=covered, passed=passed)
            if res.status != "FEASIBLE":
                if res.rule:
                    active.add(digest(res.rule))
                local.append(dict(kind="child", q=child))
                if res.status in ("INFEASIBLE", "NO_POLE_ROOM"):
                    # 严格无解或缺桩：留在当前滑块档位 C 换分法重排
                    unknown_streak = 0
                else:
                    # 连续超时未决（UNKNOWN）：自动将滑块下调至下一档更小的 C（整厂大区重子块超时一次即下调）
                    unknown_streak += 1
                    threshold = (
                        1
                        if (n > 24 and count(child) > 12) or (end - monotonic()) <= 36.0
                        else 2
                    )
                    if unknown_streak >= threshold and gear + 1 < len(caps):
                        old_c = caps[gear]
                        gear += 1
                        unknown_streak = 0
                        event["slider_shift"] = dict(
                            from_cap=old_c,
                            to_cap=caps[gear],
                            reason="子块超时下调滑块",
                        )
                break
            children[i], known[i] = res, res.seen
        else:
            blocks = [b for i in range(m) for b in children[i].blocks]
            leaves = [s for i in range(m) for s in children[i].leaves]
            flat = atomic_plan(q, seg, blocks, leaves)
            seen, chosen, notes = join_region(
                q,
                flat,
                dict(enumerate(leaves)),
                min(end, monotonic() + 6.0),
                seed,
                folder / "对口",
                donors_outer=donors,
            )
            event["join"] = notes
            if seen and accepted_segments(q, seg, seen):
                leaves = [chosen[j] for j in range(len(blocks))]
                output(folder / "定稿叶.json", leaves)
                output(folder / "分法.json", flat)
                journal["chosen"] = str(folder.relative_to(RUN))
                ctx.cache.save(
                    q,
                    seg,
                    dict(
                        path=str(folder.relative_to(RUN)),
                        joined=True,
                        donors=seen.get("现有桩", []),
                    ),
                )
                return finish(
                    Result("FEASIBLE", seen, blocks, leaves, n, len(blocks)),
                    "子树合拢",
                )
            local.append(
                dict(
                    kind="seam",
                    m=m,
                    boxes=plan["local_boxes"],
                    raw=plan["raw"],
                )
            )
            unknown_streak = 0
    else:
        if len(library.pool.rules) > initial_leaves and monotonic() < end:
            journal["leaf_growth"] = [initial_leaves, len(library.pool.rules)]
            disproved = check_district(1.5, "满刀新增叶割复证")
            if disproved:
                return disproved

    return finish(best, "滑块退出")
