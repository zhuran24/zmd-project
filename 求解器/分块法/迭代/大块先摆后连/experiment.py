"""全部规模共用的闭环。矩阵只指定父题、外框、块数、cap 和墙钟。"""

import argparse
import json
from collections import defaultdict
from math import ceil
from time import monotonic
from macro_common import RUN, BUILD, OK, cases, output, read, key, log, area_account
from upper_macro import propose
from relax_macro import screen
from macro_solver import run_block
from join_macro import align

MATRIX = {
    "18-2": ("甲3-17x17", 20, 19, 2, 12, 240, 4),
    "24-2": ("甲4-23x24", 23, 24, 2, 16, 240, 4),
    "44-2": ("乙26x36", 36, 36, 2, 24, 720, 4),
    "44-3": ("乙26x36", 36, 36, 3, 18, 720, 4),
    "44-4": ("乙26x36", 36, 36, 4, 14, 720, 4),
    "219-6": ("丙70x70", 70, 70, 6, 40, 900, 4),
    "219-8": ("丙70x70", 70, 70, 8, 32, 900, 4),
}


def run(case, batch, budget=None, scale=1):
    name, width, h, k, cap, seconds, workers = MATRIX[case]
    width, h = ceil(width * scale), ceil(h * scale)
    if not batch or "/" in batch or batch in (".", ".."):
        raise ValueError("批次须为单层目录名")
    dest = RUN / batch / case
    dest.mkdir(parents=True, exist_ok=False)
    start = monotonic()
    end = start + (seconds if budget is None else budget)
    import os

    output(
        dest / "参数.json",
        dict(
            case=case,
            width=width,
            height=h,
            cap=cap,
            blocks=k,
            seconds=end - start,
            workers=workers,
            cpus=sorted(os.sched_getaffinity(0)),
            route=os.environ.get("MACRO_ROUTE_SEARCH", "cold"),
        ),
    )
    original = dict(cases())[name]
    factory = "核心" in original
    lib = []
    avoid = defaultdict(list)
    best = None
    turn = 0
    cache = {}
    while monotonic() < end - 0.3:
        turn += 1
        t = monotonic()
        method = ("横带", "A2", "A1", "竖带")[(turn - 1) % 4]
        if factory:
            method = ("A1", "A2", "横带", "竖带")[(turn - 1) % 4]
        seed = 317 + turn
        pos = (0, 0) if original.get("墙口") else ((70 - width) // 2, (70 - h) // 2)
        parent = dict(original, 框=[*pos, width, h])
        rd = dest / f"轮{turn:04}"
        rd.mkdir()
        spent = min(end - t, 18 if factory else 2.5)
        plan, signature, upper = propose(
            parent,
            k,
            cap,
            method,
            lib,
            seed,
            spent,
            workers,
            avoid[width, method][-40:],
        )
        row = dict(turn=turn, width=width, height=h, upper=upper, blocks=[], reused=0)
        if plan:
            output(rd / "提案.json", plan)
            row["cross"] = plan["cross"]
            avoid[width, method].append(signature)
            solutions = {}
            pending = []
            veto = False
            for i, (q, seg) in enumerate(zip(plan["blocks"], plan["segments"])):
                n = sum(q["规格"].values())
                rec = dict(i=i, n=n, relax="未问", relax_s=0, stop="整档截止")
                row["blocks"].append(rec)
                if monotonic() >= end:
                    continue
                st, cut, dt = screen(q, seg, min(end, monotonic() + 0.65), seed + i)
                rec.update(relax=st, relax_s=dt)
                if cut is not None:
                    if st != "INFEASIBLE":
                        raise ValueError("永久割缺严格否证")
                    veto = True
                    if cut not in lib:
                        lib.append(cut)
                        log(dest / "永久.jsonl", turn=turn, block=i, cut=cut)
                    rec["stop"] = "联合放宽证否"
                    continue
                ident = key([q, seg])
                if ident in cache:
                    solutions[i] = cache[ident]
                    rec.update(turns=0, posed=True, stop="复用零步")
                    row["reused"] += 1
                else:
                    pending.append((i, ident))
            # Rotate the first queried leaf so a persistent early miss cannot
            # hide the rest of the inventory. A strict veto already settles this plan.
            pending.sort(key=lambda pair: (pair[0] - (turn - 1)) % k)
            for i, ident in pending:
                rec = row["blocks"][i]
                if veto:
                    rec["stop"] = "同轮已失败未问"
                    continue
                if monotonic() >= end - 0.05:
                    continue
                lim = min(end, monotonic() + (55 if factory else 40))
                rec["budget"] = lim - monotonic()
                q = plan["blocks"][i]
                seg = plan["segments"][i]
                seen, g, res = run_block(
                    q, seg, lim, seed + 17 * i, workers, rd / f"块{i}"
                )
                rec.update(res)
                if seen:
                    cache[ident] = solutions[i] = (seen, g)
                else:
                    veto = True
            if len(solutions) == k:
                seen = align(parent, plan, solutions, end, seed, workers, rd / "拼图")
                if seen:
                    area = area_account(parent, seen["施工清单"])
                    best = dict(
                        turn=turn,
                        width=width,
                        height=h,
                        area=area,
                        seconds=monotonic() - start,
                    )
                    row["accepted"] = best
                    if factory:
                        from factory_accept import recover

                        row["recovery"] = recover(rd / "拼图")
                    width -= 1
        row["seconds"] = monotonic() - t
        log(dest / "外循环.jsonl", **row)
        output(
            dest / "结果.json", dict(turns=turn, best=best, elapsed=monotonic() - start)
        )
        if best and (factory or width < 29 and original.get("墙口")):
            break


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("case", choices=MATRIX)
    ap.add_argument("--batch", default="修后正式")
    ap.add_argument("--seconds", type=float)
    ap.add_argument("--scale", type=float, default=1)
    ap.add_argument("--route-search", choices=("cold", "corridor"), default="corridor")
    a = ap.parse_args()
    import os

    os.environ["MACRO_ROUTE_SEARCH"] = a.route_search
    run(a.case, a.batch, a.seconds, a.scale)
