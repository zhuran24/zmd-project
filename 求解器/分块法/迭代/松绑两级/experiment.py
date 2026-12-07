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
            (read(d / "分法.json"), read(d / "定稿叶.json"), read(d / "对口/大区/见证.json"))
        )
    notes = []
    for turn, order in enumerate([list(range(len(states))), list(reversed(range(len(states))))]):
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
                    p, sub, dict(enumerate(leaves)), end, seed, dest / f"序{turn}区{i}", external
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
            policy="定法A六台",
            main_seconds=12,
            join_seconds=10,
            cpus=sorted(os.sched_getaffinity(0)),
            题目=base,
            sources={f.name: digest(f.read_text()) for f in HERE.glob("*.py")},
        ),
    )
    turn = 0
    successes = []
    while width >= (29 if "核心" not in base else width):
        parent = dict(base, 框=[*base["框"][:2], width, h])
        end = monotonic() + (override or budget)
        avoid = defaultdict(list)
        wide = []
        learned = {}
        cache = {}
        won = False
        while monotonic() < end - 0.8:
            turn += 1
            tick = monotonic()
            seed = 317 + turn * 13
            methods = ("A1", "A2", "A1", "A2") if k > 3 else ("横带", "A2", "A1", "竖带")
            method = methods[(turn - 1) % 4]
            plan, values, rec = macro(
                parent,
                k,
                cap,
                method,
                wide,
                avoid[method][-16:],
                seed,
                min(end, tick + (20 if k > 3 else 2.5)),
                workers,
            )
            rd = dest / f"轮{turn:04}"
            row = dict(turn=turn, width=width, height=h, upper=rec, states=[None] * k, reused=[])
            if plan:
                root = dict(parent)
                for key in ("核心", "空地"):
                    if key in root:
                        root[key] = next(q[key] for q in plan["blocks"] if key in q)
                output(rd / "一级.json", dict(parent=root, **plan))
                row["cross_macro"] = plan["cross"]
                signatures = [digest([q, seg]) for q, seg in zip(plan["blocks"], plan["segments"])]
                todo = []
                for i, sig in enumerate(signatures):
                    if sig in cache:
                        row["states"][i] = cache[sig]
                        row["reused"].append(i)
                    else:
                        todo.append(i)
                for j, i in enumerate(todo):
                    now = monotonic()
                    local_end = min(end, now + min(96, max(0, (end - now) / (len(todo) - j))))
                    best, new = region(
                        (
                            plan["blocks"][i],
                            plan["segments"][i],
                            seed + 97 * i,
                            local_end,
                            rd / f"区{i}",
                            list(learned.values()),
                        )
                    )
                    row["states"][i] = best
                    for rule in new:
                        ident = digest([rule["fixed"], rule["spec"], rule["face"]])
                        if ident not in learned:
                            learned[ident] = rule
                            log(dest / "永久叶割.jsonl", turn=turn, i=i, rule=rule)
                    if best and best["joined"]:
                        cache[signatures[i]] = best
                    else:
                        avoid[method].append((i, values[i]))
                        cut = macro_pack(plan["blocks"][i], min(end, monotonic() + 0.15))
                        if cut and cut not in wide:
                            wide.append(cut)
                            log(dest / "永久大区割.jsonl", turn=turn, i=i, rule=cut)
                if all(s and s["joined"] for s in row["states"]):
                    whole, row["final_join"] = combine(
                        root, plan, row["states"], end, seed, rd / "合拢"
                    )
                    if whole:
                        won = True
                        successes.append(dict(turn=turn, width=width, height=h, area=width * h))
                        if "核心" in parent:
                            import factory_accept

                            BUILD.mkdir(parents=True, exist_ok=True)
                            with patch.object(factory_accept, "BUILD", BUILD):
                                row["dynamic"] = factory_accept.recover(rd / "合拢/全厂")
            row.update(seconds=monotonic() - tick, accepted=won)
            log(dest / "外循环.jsonl", **row)
            output(dest / "结果.json", dict(turns=turn, successes=successes))
            if won:
                break
        if not won or "核心" in parent:
            break
        width -= 1


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("case", choices=CASES)
    p.add_argument("--batch", required=True)
    p.add_argument("--seconds", type=float)
    a = p.parse_args()
    run(a.case, a.batch, a.seconds)
