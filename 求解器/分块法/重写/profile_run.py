"""按一份真实运行的 run_id 汇总。不把并行区间相加当作墙钟耗时。"""

from __future__ import annotations
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median
from .observation import read_events


def union_seconds(intervals):
    total = 0.0
    until = 0.0
    for start, end in sorted(intervals):
        total += max(0.0, end - max(until, start))
        until = max(until, end)
    return round(total, 4)


def _describe(values):
    xs = list(values)
    if not xs:
        return None
    return dict(
        count=len(xs),
        total=round(sum(xs), 4),
        median=round(median(xs), 4),
        max=round(max(xs), 4),
    )


def profile(directory: Path, run_id=None):
    if run_id is None:
        for e in read_events(directory):
            if e["event"] == "run_start":
                run_id = e["run_id"]
    if not run_id:
        raise ValueError("此目录没有可读的求解轨迹")
    ev = list(read_events(directory, run_id))
    if not ev:
        raise ValueError(f"无对应运行 {run_id}")

    def where(kind, d=None):
        return [r for r in ev if r["event"] == kind and (d is None or r["depth"] == d)]

    starts = where("node_start")
    trials = {r["node_path"] for r in starts if r.get("placement_trial")}
    paths = {r["node_path"] for r in starts}
    ends = {r["node_path"] for r in where("node_end")}
    root = where("run_end")
    levels = {}
    upper_intervals = []
    for d in sorted({r["depth"] for r in starts}):
        nodes = [r for r in where("node_start", d) if not r.get("placement_trial")]
        searches = where("partition", d)
        joins = where("join", d)
        tasks = where("task_done", d)
        pending = where("partial_plan", d)
        batches = where("batch", d)
        precheck = where("precheck", d)
        cut_results = where("refine_end", d)
        valid = [
            r for r in searches if r.get("t_first_usable_s", r["t_first_valid_sol"]) is not None
        ]
        free = [r for r in searches if r["t_first_valid_sol"] is not None]
        production = [r for r in joins + pending if "solved_production" in r]
        intervals = [(r["t"] - r["elapsed_s"], r["t"]) for r in searches]
        if d < 2:
            upper_intervals.extend(intervals)
        levels[d] = dict(
            started=len(nodes),
            tasks=Counter(r["kind"] for r in tasks),
            task_seconds={k: round(sum(r["elapsed_s"] for r in tasks if r["kind"] == k), 4)
                          for k in sorted({r["kind"] for r in tasks})},
            repair_requests=len(where("repair_request", d)),
            repair_rejected=len(where("repair_rejected", d)),
            open_proposals=len(pending),
            never_started_children=sum(r["not_started"] for r in pending),
            returned=Counter(r["terminal"] for r in where("node_end", d)
                             if r["node_path"] not in trials),
            placement_trials=sum(bool(r.get("placement_trial")) for r in where("node_start", d)),
            moved=sum(bool(r["changed"]) for r in where("placement", d)),
            unreturned=sum(r["node_path"] not in ends for r in nodes),
            decisions=len(where("allocation", d)),
            searches=len(searches),
            stop=Counter(r["stop_reason"] for r in searches),
            valid=len(valid),
            first_valid_s=_describe(r["t_first_valid_sol"] for r in free),
            after_first_s=_describe(r["elapsed_s"] - r["t_first_valid_sol"] for r in free),
            first_usable_s=_describe(
                r.get("t_first_usable_s", r["t_first_valid_sol"]) for r in valid
            ),
            free_valid=len(free),
            solution_sources=Counter(r.get("solution_source", "free") for r in valid),
            no_plan_s=union_seconds(
                (r["t"] - r["elapsed_s"], r["t"]) for r in searches if not r["m"]
            ),
            no_raw_s=union_seconds(
                (r["t"] - r["elapsed_s"], r["t"])
                for r in searches
                if r["t_first_raw_sol"] is None
            ),
            all_rejected_s=union_seconds(
                (r["t"] - r["elapsed_s"], r["t"])
                for r in searches
                if r["t_first_raw_sol"] is not None and r["t_first_valid_sol"] is None
            ),
            search_wall_s=union_seconds(intervals),
            crossing_pairs=[
                (r["improvements"][0]["cross_belts"], r["cross_belts"])
                for r in valid
                if r["improvements"]
            ],
            joined=len(joins),
            complete=sum(r["status"] == "FEASIBLE" for r in joins),
            join_status=Counter(r["terminal"] for r in joins),
            partial=sum(bool(r["solved"]) for r in joins),
            production_samples=len(production),
            with_production=sum(r["solved_production"] > 0 for r in production),
            max_solved_production=max(
                (r["solved_production"] for r in production), default=None
            ),
            max_solved_machines=max((r["solved_machines"] for r in production), default=None),
            join_s=_describe(r["elapsed_s"] for r in joins),
            first_denial_s=_describe(
                r["first_proof_s"] for r in joins if r["first_proof_s"] is not None
            ),
            precheck=Counter(r["reason"] for r in precheck),
            child_states=Counter(
                v for r in batches + precheck for v in r["terminals"].values()
            ),
            refinement_s=_describe(
                r["refinement_s"] for r in cut_results if r["refinement_s"] is not None
            ),
            cut_kinds=Counter(r["kind"] for r in where("cut", d)),
        )
    native = where("native")
    return dict(
        run_id=run_id,
        done=root[-1] if root else None,
        errors=len(where("error")),
        duplicate_paths=len(starts) - len(paths),
        missing_parents=sum(
            bool(e["parent_path"] and e["parent_path"] not in paths) for e in starts
        ),
        upper_busy_s=union_seconds(upper_intervals),
        levels=levels,
        native=dict(
            calls=len(native),
            seeds_attempted=sum(r.get("seeds_attempted", 0) for r in native),
            router_launches=sum(r["trials"] for r in native if "seeds_attempted" in r),
            facility_moves=sum(r.get("facility_moves", 0) for r in native),
            with_measurement=sum(r["best"] is not None for r in native),
            accepted=sum(r["accepted"] for r in native),
            missing=_describe(r["best"]["missing"] for r in native if r["best"] is not None),
        ),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--run-id")
    args = parser.parse_args()
    print(json.dumps(profile(args.directory, args.run_id), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
