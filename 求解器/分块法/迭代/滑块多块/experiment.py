"""第十四代滑块多块五档空库正式入口；每列为独立墙钟，永久叶割及已验实物仅在本案内复用。"""
import argparse
import os
from pathlib import Path
from time import monotonic, time
from unittest.mock import patch

from adaptive import Context, adaptive_node, pinned_outer
from common_u import (
    HERE,
    RUN,
    cases,
    count,
    digest,
    log,
    output,
    pole_coords,
    sections,
)
from district import avoid_rule, macro_screen
from library_soft import Library
from macro_cache import MacroCache
from physical_u import FAILED, assemble_real
import regions_u
from upper_u import macro
from witnesses import Witnesses

CASES = {
    "44-1": ("乙26x36", 36, 36, 1, None, 600),
    "44-2": ("乙26x36", 36, 36, 2, 24, 750),
    "219-6": ("丙70x70", 70, 70, 6, 42, 1800),
    "219-8": ("丙70x70", 70, 70, 8, 32, 1800),
    "219-10": ("丙70x70", 70, 70, 10, 26, 1800),
}


def solve_districts(plan, row, folder, ctx, library, avoid, seed, end):
    qs, segments = plan["blocks"], plan["segments"]
    k = len(qs)
    known, states = {}, {}
    started = monotonic()
    row["screens"], row["scan"] = [], []
    ctx.method = row["upper"]["method"]
    for i, q in enumerate(qs):
        if monotonic() >= end:
            return known, states
        status, cut = macro_screen(q)
        row["screens"].append(dict(i=i, status=status))
        if cut:
            src = folder / "快检" / f"区{i}"
            output(
                src / "快检.json",
                dict(
                    q=q,
                    segments=segments[i],
                    status=status,
                    evidence=cut["evidence"],
                ),
            )
            ctx.district = i
            ctx.record_region(cut, q, segments[i], src, "全区快检")
            row["screen_rejected"] = i
            return known, states

    def ask(i, until, scan):
        ctx.district = i
        seg = pinned_outer(qs[i], segments[i], known)
        donors = [p for seen in known.values() for p in pole_coords(seen)]
        path = (folder / "快扫" if scan else folder) / f"区{i}"
        res = adaptive_node(
            qs[i],
            seg,
            donors,
            library,
            ctx=ctx,
            seed=seed + 97 * i,
            end=until,
            dest=path,
            scan_only=scan,
        )
        state = dict(
            i=i,
            status=res.status,
            machines=res.machines,
            leaves=res.passed,
            path=str(path.relative_to(folder)),
            phase="快扫" if scan else "深攻",
            pins=sum(r["n"] for r in seg if r.get("peer") in known),
        )
        if scan:
            row["scan"].append(state)
        if res.status == "FEASIBLE":
            known[i] = res.seen
        if not scan or i in known:
            states[i] = res
            row["states"].append(state)
        return res

    if k >= 6:
        for i in range(k):
            if monotonic() >= end:
                break
            ask(i, min(end, monotonic() + 0.45), True)
        row["scan_machines"] = sum(s["machines"] for s in row["scan"])
        row["scan_seconds"] = monotonic() - started

    pending = sorted(
        (i for i in range(k) if i not in known), key=lambda i: (count(qs[i]), i)
    )
    for j, i in enumerate(pending):
        now = monotonic()
        if now >= end:
            break
        remaining = len(pending) - j
        until = (
            end
            if k == 1
            else now + min(100 if k == 2 else 75, (end - now) / remaining)
        )
        res = ask(i, until, False)
        if res.status != "FEASIBLE" and k > 1:
            expiry = row["turn"] + (6 if k >= 6 else 3)
            avoid.append((expiry, avoid_rule(qs[i])))
            if k >= 6:
                row["first_failure"] = dict(i=i, status=res.status, expiry=expiry)
                break
    return known, states


def run(case, batch, seconds=None):
    if Path(batch).name != batch or batch in ("", ".", ".."):
        raise ValueError("批次须为单层目录名")
    dest = RUN / batch / case
    dest.mkdir(parents=True, exist_ok=False)
    group = (
        Path("/sys/fs/cgroup")
        / Path("/proc/self/cgroup")
        .read_text()
        .strip()
        .split("::")[-1]
        .lstrip("/")
    )
    name, width, h, k, cap, budget = CASES[case]
    base = dict(cases())[name]
    cpus = sorted(os.sched_getaffinity(0))
    if len(cpus) != 3 or int((group / "memory.max").read_text()) != 6 * 1024**3:
        raise RuntimeError("实验必须在 3 核、6 GiB 资源域执行")
    output(
        dest / "参数.json",
        dict(
            case=case,
            k=k,
            cap=cap,
            seconds=seconds or budget,
            workers=len(cpus),
            cpus=cpus,
            memory_max=int((group / "memory.max").read_text()),
            start=time(),
            题目=base,
            sources={
                p.name: digest(p.read_text())
                for p in sorted(HERE.glob("*.py"))
                if not p.name.startswith(("test", "audit", "report", "metrics"))
            },
        ),
    )
    library = Library(dest)
    ctx = Context(MacroCache(), Witnesses(dest), dest)
    regions_u.CACHE = ctx.witnesses
    output(
        dest / "空库.json",
        dict(
            永久割=len(library.entries()),
            叶见证=ctx.witnesses.db.execute("SELECT COUNT(*) FROM witnesses").fetchone()[
                0
            ],
            大区=len(ctx.cache.exact),
        ),
    )
    successes, columns = [], []
    turn = 0
    for w in range(width, (27 if width == 36 else 69), -1):
        parent = dict(base, 框=[*base["框"][:2], w, h])
        start = monotonic()
        end = start + (seconds or budget)
        avoid = []
        rounds = []
        while monotonic() + 0.12 < end:
            turn += 1
            seed = 317 + 13 * turn
            folder = dest / f"轮{turn:04}"
            avoid = [(expiry, r) for expiry, r in avoid if expiry >= turn]
            if k == 1:
                plan = dict(blocks=[parent], segments=[sections(parent)], cross=0)
                upper = dict(method="整框", status="FEASIBLE")
            else:
                method = (
                    ("横带", "横带", "横带", "竖带")
                    if k == 2
                    else ("A1", "A1转", "A2", "A2转")
                )[(turn - 1) % 4]
                plan, _, upper = macro(
                    parent,
                    k,
                    cap,
                    method,
                    ctx.region_rules,
                    [r for expiry, r in avoid],
                    seed,
                    min(end, monotonic() + (2.5 if k == 2 else 14.0)),
                    3,
                )
            row = dict(turn=turn, width=w, upper=upper, states=[], accepted=False)
            if plan:
                root = dict(parent)
                qs = plan["blocks"]
                for key in ("核心", "空地"):
                    if key in root:
                        root[key] = next(q[key] for q in qs if key in q)
                output(folder / "一级.json", dict(parent=root, **plan))
                known, states = solve_districts(
                    plan, row, folder, ctx, library, avoid, seed, end
                )
                if len(known) == k:
                    blocks = [b for i in range(k) for b in states[i].blocks]
                    seen = [s for i in range(k) for s in states[i].leaves]
                    try:
                        assemble_real(root, blocks, seen, folder / "全厂")
                    except FAILED as exc:
                        row["join_error"] = str(exc)[:400]
                    else:
                        row["accepted"] = True
                        path = folder / "全厂"
                        successes.append(
                            dict(
                                turn=turn,
                                width=w,
                                height=h,
                                area=w * h,
                                path=str(path.relative_to(RUN)),
                            )
                        )
                        if k >= 6:
                            import factory_accept

                            (dest / "构建").mkdir(exist_ok=True)
                            with patch.object(factory_accept, "BUILD", dest / "构建"):
                                factory_accept.recover(path)
            row.update(
                machines=sum(s["machines"] for s in row["states"]),
                joined=sum(s["status"] == "FEASIBLE" for s in row["states"]),
                leaves=sum(s["leaves"] for s in row["states"]),
            )
            log(dest / "外循环.jsonl", **row)
            rounds.append(row)
            if row["accepted"] or (
                k == 1
                and (
                    "screen_rejected" in row
                    or any(st["status"] == "INFEASIBLE" for st in row["states"])
                )
            ):
                break
        best = max(
            rounds,
            key=lambda r: (r["accepted"], r["machines"], r["joined"]),
            default={},
        )
        columns.append(
            dict(
                width=w,
                seconds=monotonic() - start,
                rounds=len(rounds),
                best=best,
            )
        )
        output(
            dest / "结果.json",
            dict(turns=turn, successes=successes, columns=columns),
        )
    output(
        dest / "资源.json",
        dict(
            end=time(),
            peak=int((group / "memory.peak").read_text()),
            cpus=cpus,
        ),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("case", choices=CASES)
    p.add_argument("--batch", required=True)
    p.add_argument("--seconds", type=float)
    a = p.parse_args()
    run(a.case, a.batch, a.seconds)
