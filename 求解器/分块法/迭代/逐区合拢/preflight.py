"""同一案的三个席位并行快检。到时未决，只有干净的零底线证否可上提。"""
import multiprocessing as mp
import os
from time import monotonic
from multiprocessing.connection import wait
from common_u import OK, solve, count
from split_u import base_count, LeafAllocation, healthy_solve
from screens import quick


def inspect(conn, cpu, q, seg, entries, seed, healthy, deadline):
    os.sched_setaffinity(0, {cpu})
    try:
        status, pack = quick(q, 1, deadline=min(deadline, monotonic()+0.18))
        conn.send(("pack", status))
        if pack:
            conn.send(("cut", ("pack", *pack)))
            return
        base = base_count(q)
        evidence = {}
        for m in range(base, base + 1 + (count(q) >= 12)):
            for method in ("A1", "A2", "A1转", "A2转"):
                if monotonic() >= deadline:
                    return
                joint = LeafAllocation(q, seg, m, method, [r for _, r in entries])
                joint.floor.proto.domain[0] = healthy
                s, st = healthy_solve(joint.m, min(deadline, monotonic()+0.42), seed, 1)
                conn.send(("first", st))
                if st in OK:
                    try:
                        plan = joint.plan(s)
                    except ValueError:
                        return
                    rec = dict(m=m, method=method, quick=st, positive=None, relaxed=None,
                               status=st, retained=[], clean_floor_zero=False,
                               seconds=0, workers=1, floor_limit=healthy)
                    conn.send(("plan", (plan, rec)))
                    return
                joint.floor.proto.domain[0] = 0
                _, st = solve(joint.m, deadline, seed, 1, True)
                if st != "INFEASIBLE":
                    return
                evidence[f"{m}/{method}"] = dict(m=m, method=method, engine="CP-SAT",
                        status=st, phase="A", ids=[k for k, _ in entries])
                conn.send(("proof", evidence.copy()))
        conn.send(("cut", ("trees", None, evidence)))
    finally:
        conn.close()


def preflight(plan, cache, entries, seed, healthy, end):
    ctx = mp.get_context("fork")
    cpus = sorted(os.sched_getaffinity(0))
    pending = list(range(len(plan["blocks"])))
    notes = [dict(cache=cache.lookup(q, s), first="UNKNOWN") for q,s in
             zip(plan["blocks"], plan["segments"])]
    candidates = {}
    cut = None
    deadline = min(end, monotonic()+3.65)
    while pending and cut is None and monotonic() < deadline:
        waves = (len(pending)+len(cpus)-1)//len(cpus)
        until = monotonic()+(deadline-monotonic())/waves
        group, pending = pending[:len(cpus)], pending[len(cpus):]
        jobs, readers = [], {}
        try:
            for i, cpu in zip(group, cpus):
                reader, writer = ctx.Pipe(False)
                proc = ctx.Process(target=inspect, args=(writer,cpu,plan["blocks"][i],
                    plan["segments"][i],entries,seed+97*i,healthy,until-0.025))
                proc.start()
                writer.close()
                jobs.append((proc,reader))
                readers[reader] = i
            while readers and cut is None and monotonic() < until:
                for reader in wait(readers, max(0, until-monotonic())):
                    i = readers[reader]
                    try:
                        tag, value = reader.recv()
                    except EOFError:
                        del readers[reader]
                        continue
                    if tag == "cut":
                        cut = (i, *value)
                        break
                    if tag == "plan":
                        candidates[i] = (*value, entries)
                    else:
                        notes[i][tag] = value
        finally:
            for proc, reader in jobs:
                if proc.is_alive():
                    proc.kill()
                proc.join()
                reader.close()
                if proc.exitcode not in (0, -9):
                    raise RuntimeError(f"区快检异常退出 {proc.exitcode}")
    return notes, candidates, cut
