"""给定题库键和 K，运行同一套分层闭环。所有相对路径以本实验运行根为基准。"""

from collections import defaultdict
from pathlib import Path
from time import monotonic
import argparse
import os
from unittest.mock import patch
from common_u import (
    RUN,
    BUILD,
    OK,
    cases,
    output,
    read,
    log,
    count,
    assemble,
    digest,
    area_account,
    accepted_segments,
    HERE,
)
from upper_u import macro, macro_pack
from library import Library
from regions_u import region, join_region
from physical_u import assemble_real, FAILED

CASES = {
    "44-2": ("乙26x36", 36, 36, 2, 24, 900),
    "44-3": ("乙26x36", 36, 36, 3, 18, 900),
    "219-6": ("丙70x70", 70, 70, 6, 40, 1200),
    "219-8": ("丙70x70", 70, 70, 8, 32, 1200),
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
    for turn, order in enumerate(
        [list(range(len(states))), list(reversed(range(len(states))))]
    ):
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
            if external:
                s, sol, why = join_region(
                    p,
                    sub,
                    dict(enumerate(leaves)),
                    end,
                    seed,
                    dest / f"序{turn}区{i}",
                    external,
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
            policy="双引擎合拢",
            main_seconds=10,
            join_seconds=10,
            cpus=sorted(os.sched_getaffinity(0)),
            cgroup=Path("/proc/self/cgroup").read_text().strip().split("::")[-1].split("/")[-1],
            memory_max=int((Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().strip().split("::")[-1].lstrip("/") / "memory.max").read_text()),
            题目=base,
            sources={
                f.name: digest(f.read_text())
                for f in HERE.iterdir()
                if (f.suffix in (".py", ".cpp") or f.name == "运行")
                and not f.name.startswith(("audit_", "metrics", "test_"))
            },
        ),
    )
    library = Library(dest.parent)
    from witnesses import Witnesses
    import regions_u

    regions_u.CACHE = Witnesses(dest.parent)
    region_limit = {2: 90, 3: 70, 6: 50, 8: 40}[k]
    healthy = 8 if "核心" in base else 12
    turn = 0
    successes = []
    incumbent = None
    while width >= (29 if "核心" not in base else width):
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
        avoid = defaultdict(list)
        wide = []
        failed_groups = []
        cache = {}
        won = False
        while monotonic() < end - 16:
            turn += 1
            tick = monotonic()
            seed = 317 + turn * 13
            methods = (
                ("A1", "A2", "A1", "A2") if k > 3 else ("横带", "A2", "A1", "竖带")
            )
            method = methods[(turn - 1) % 4]
            plan, values, rec = macro(
                parent,
                k,
                cap,
                method,
                wide,
                avoid[method][-16:],
                seed,
                min(end, tick + (12 if k > 3 else 2.5)),
                workers,
            )
            rd = dest / f"轮{turn:04}"
            row = dict(
                turn=turn,
                width=width,
                height=h,
                upper=rec,
                states=[None] * k,
                reused=[],
            )
            if plan:
                root = dict(parent)
                for key in ("核心", "空地"):
                    if key in root:
                        root[key] = next(q[key] for q in plan["blocks"] if key in q)
                output(rd / "一级.json", dict(parent=root, **plan))
                row["cross_macro"] = plan["cross"]
                signatures = [
                    digest([q, seg]) for q, seg in zip(plan["blocks"], plan["segments"])
                ]
                repeated = next(
                    (g for g in failed_groups if all(sig in signatures for sig in g)),
                    None,
                )
                if repeated:
                    for sig in repeated:
                        i = signatures.index(sig)
                        avoid[method].append((i, values[i]))
                    row.update(
                        repeated=True, seconds=monotonic() - tick, accepted=False
                    )
                    log(dest / "外循环.jsonl", **row)
                    continue
                todo = []
                failures = []

                def lift(i, kind, rule, evidence):
                    if kind == "pack":
                        from library import assert_proof
                        assert_proof(rule, evidence)
                    cut = dict(
                        engine="CP-SAT",
                        kind=kind,
                        rule=rule,
                        i=i,
                        method=method,
                        values=values[i],
                        q=plan["blocks"][i],
                        segments=plan["segments"][i],
                        evidence=evidence,
                    )
                    wide.append(cut)
                    log(dest / "永久大区割.jsonl", turn=turn, cut=cut)

                for i, sig in enumerate(signatures):
                    pack = macro_pack(plan["blocks"][i])
                    if pack:
                        lift(i, "pack", *pack)
                        failures.append(i)
                    elif sig in cache:
                        row["states"][i] = cache[sig]
                        row["reused"].append(i)
                    else:
                        todo.append(i)
                # Rotate first access and fund every region from a bounded outer-round purse.
                shift = (turn - 1) % max(1, len(todo))
                todo = todo[shift:] + todo[:shift]
                outer_end = min(
                    end - 0.2, tick + (190 if "核心" in base else region_limit * k + 3)
                )
                for j, i in enumerate(todo):
                    now = monotonic()
                    # Reserve joining time only once against the hard region ceiling.
                    # Other regions can reuse any unspent join allocation.
                    join_deadline = min(outer_end, now + region_limit)
                    local_end = min(
                        join_deadline - 17, now + (outer_end - now) / (len(todo) - j)
                    )
                    if local_end - now < 1:
                        failures.append(i)
                        continue
                    best, disproved = region(
                        plan["blocks"][i],
                        plan["segments"][i],
                        seed + 97 * i,
                        local_end,
                        rd / f"区{i}",
                        library,
                        healthy,
                        join_deadline,
                    )
                    row["states"][i] = best
                    if best and best["joined"]:
                        cache[signatures[i]] = best
                    else:
                        failures.append(i)
                        if len(disproved) == (
                            8 if count(plan["blocks"][i]) >= 12 else 4
                        ):
                            lift(i, "trees", None, disproved)
                if failures:
                    failed_groups.append([signatures[i] for i in failures])
                    # One tuple per failed set, so a solved sibling can be reused.
                    avoid[method].append(
                        (tuple(failures), [values[i] for i in failures])
                    )
                row["failed"] = failures
                if all(s and s["joined"] for s in row["states"]):
                    whole, row["final_join"] = combine(
                        root, plan, row["states"], end, seed, rd / "合拢"
                    )
                    if whole:
                        won = True
                        successes.append(
                            dict(
                                turn=turn,
                                width=width,
                                height=h,
                                area=width * h,
                                path=str((rd / "合拢/全厂").relative_to(RUN)),
                            )
                        )
                        if "核心" not in parent:
                            incumbent = (root, whole, rd / "合拢/全厂")
                        if "核心" in parent:
                            import factory_accept

                            (dest / "构建").mkdir(parents=True, exist_ok=True)
                            with patch.object(factory_accept, "BUILD", dest / "构建"):
                                row["dynamic"] = factory_accept.recover(
                                    rd / "合拢/全厂"
                                )
            row.update(seconds=monotonic() - tick, accepted=won)
            log(dest / "外循环.jsonl", **row)
            output(dest / "结果.json", dict(turns=turn, successes=successes, minimum=min(successes, key=lambda r: r["area"], default=None)))
            if won:
                break
        if "核心" in parent or (not won and not successes):
            break
        width -= 1


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("case", choices=CASES)
    p.add_argument("--batch", required=True)
    p.add_argument("--seconds", type=float)
    a = p.parse_args()
    run(a.case, a.batch, a.seconds)
