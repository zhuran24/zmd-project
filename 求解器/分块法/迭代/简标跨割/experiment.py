"""给定题库键和 K，运行同一套分层闭环。所有相对路径以本实验运行根为基准。"""

from pathlib import Path
from time import monotonic
import argparse
import os
from unittest.mock import patch
from common_u import (
    RUN,
    cases,
    output,
    read,
    log,
    digest,
    HERE,
)
from library_soft import Library
from regions_u import join_region
from physical_u import assemble_real, FAILED

CASES = {
    "44-2": ("乙26x36", 36, 36, 2, 24, 900),
    "219-8": ("丙70x70", 70, 70, 8, 32, 1800),
    "219-10": ("丙70x70", 70, 70, 10, 26, 1800),
    "219-12": ("丙70x70", 70, 70, 12, 24, 1800),
}


def combine(parent, plan, states, end, seed, dest):
    proofs = []
    for i, snap in enumerate(states):
        d = RUN / snap["path"]
        proofs.append(
            (
                read(d / "分法.json"),
                read(d / "定稿叶.json"),
                read(d / "对口/大区/见证.json"),
            )
        )
    notes = []
    from seam_plan import shared_slots
    from common_u import accepted_segments
    original = list(range(len(states)))
    degree = sorted(original, key=lambda i: -len({r["peer"] for r in plan["segments"][i]
                                                  if r["peer"] is not None}))
    coordinated = shared_slots(plan, proofs, seed, end)
    tactics = [(original, coordinated)] if coordinated else []
    tactics.extend((list(order),None) for order in dict.fromkeys(
        (tuple(degree),tuple(original),tuple(reversed(original)))))
    for turn,(order,agreement) in enumerate(tactics):
        until = min(end,monotonic()+max(1,(end-monotonic())/(len(tactics)-turn)))
        accepted = {}
        chosen = {}
        for i in order:
            p = plan["blocks"][i]
            sub, leaves, s = proofs[i]
            external = {
                j: accepted[r["peer"]]
                for j, r in enumerate(plan["segments"][i])
                if r["peer"] in accepted
            }
            if agreement:
                sub = agreement[i]
                external = {}
            needs = agreement and any(not accepted_segments(q,rs,w) for q,rs,w
                                      in zip(sub["blocks"],sub["segments"],leaves,strict=True))
            if external or needs:
                s, sol, why = join_region(
                    p,
                    sub,
                    dict(enumerate(leaves)),
                    until,
                    seed,
                    dest / f"序{turn}区{i}",
                    external if not agreement else None,
                )
                notes.append(dict(i=i, notes=why))
                if not s:
                    break
                leaves = [sol[j] for j in range(len(leaves))]
            accepted[i] = s
            chosen[i] = leaves
        if len(chosen) == len(states):
            all_q = [q for sub, _, _ in proofs for q in sub["blocks"]]
            all_s = [leaf for i in range(len(states)) for leaf in chosen[i]]
            try:
                return assemble_real(parent, all_q, all_s, dest / "全厂"), notes
            except FAILED as exc:
                notes.append(str(exc) or type(exc).__name__)
    return None, notes


def run(case, batch, override=None):
    name, width, h, k, cap, budget = CASES[case]
    if Path(batch).name != batch or batch in (".", "..", ""):
        raise ValueError("批次名须为一层")
    dest = RUN / batch / case
    dest.mkdir(parents=True, exist_ok=False)
    base = dict(cases())[name]
    workers = min(3, len(os.sched_getaffinity(0)))
    output(
        dest / "参数.json",
        dict(
            case=case,
            workers=workers,
            seconds=override or budget,
            policy="简标跨割",
            main_seconds=11.0,
            join_seconds=10,
            cpus=sorted(os.sched_getaffinity(0)),
            cgroup=Path("/proc/self/cgroup").read_text().strip().split("::")[-1].split("/")[-1],
            memory_max=int((Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().strip().split("::")[-1].lstrip("/") / "memory.max").read_text()),
            题目=base,
            sources={
                f.name: digest(f.read_text())
                for f in HERE.iterdir()
                if (f.suffix in (".py", ".cpp") or f.name in ("运行","同域执行"))
                and not f.name.startswith(("audit_", "metrics", "test_"))
            },
        ),
    )
    library = Library(dest)
    from witnesses import Witnesses
    import regions_u

    regions_u.CACHE = Witnesses(dest)
    output(dest/"空库.json",dict(永久割=len(library.entries()),叶见证=regions_u.CACHE.db.execute("select count(*) from witnesses").fetchone()[0],大区=0))
    region_limit = {2:110,8:90,10:85,12:65}[k]
    from macro_cache import MacroCache
    cache = MacroCache()
    wide = []
    turn = 0
    successes = []
    incumbent = None
    while width >= (26 if "核心" not in base else 70):
        parent = dict(base, 框=[*base["框"][:2], width, h])
        end = monotonic() + (override or budget)
        if incumbent and incumbent[0]["框"][2] == width + 1:
            from squeeze_verified import squeeze

            folder = dest / "缩框" / str(width)
            new = squeeze(*incumbent, folder)
            log(dest / "缩框.jsonl", width=width, passed=bool(new))
            if new:
                incumbent = (*new, folder)
                successes.append(
                    dict(
                        width=width,
                        height=h,
                        area=width * h,
                        path=str(folder.relative_to(RUN)),
                    )
                )
                output(dest / "结果.json", dict(turns=turn, successes=successes, minimum=min(successes, key=lambda r: r["area"], default=None)))
                width -= 1
                continue
        from schedule import run_column
        turn, joined = run_column(case,parent,k,cap,workers,region_limit,library,
                                  dest,end,turn,combine,cache=cache,wide=wide)
        if joined:
            root,whole,folder = joined
            successes.append(dict(turn=turn,width=width,height=h,area=width*h,
                                  path=str(folder.relative_to(RUN))))
            if "核心" in parent:
                import factory_accept
                (dest / "构建").mkdir(exist_ok=True)
                with patch.object(factory_accept, "BUILD", dest / "构建"):
                    factory_accept.recover(folder)
            else:
                incumbent = joined
        output(dest / "结果.json", dict(turns=turn, successes=successes,
               minimum=min(successes,key=lambda r:r["area"],default=None)))
        if "核心" in parent:
            break
        width -= 1

    group = Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().strip().split("::")[-1].lstrip("/")
    output(dest/"资源.json",dict(peak=int((group/"memory.peak").read_text()),
                               cpus=sorted(os.sched_getaffinity(0)),turns=turn))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("case", choices=CASES)
    p.add_argument("--batch", required=True)
    p.add_argument("--seconds", type=float)
    a = p.parse_args()
    run(a.case, a.batch, a.seconds)
