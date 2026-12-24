"""对一组已核过的图重新选择供电桩。无组合只影响当前这些图。"""

from collections import defaultdict
from time import monotonic

from ortools.sat.python import cp_model as cp

from .contract import BlockContract, GridLayout, Point, Rect, covering_pole_coords, pole_body, coverage


class PoleTimeout(TimeoutError):
    """本次没有算完，原图有待再验。"""


def _unavailable(q, layouts):
    blocked = {p for r in q.reserves for p in r.cells()}
    blocked.update(p for w in q.walls for p in w.rect(q.root).cells())
    outer = {p.id: p for p in q.pins}
    for layout in layouts:
        replaceable = {v for xy in layout.poles for v in pole_body(xy).cells()}
        blocked.update(set(layout.occupied_cells) - replaceable)
        for unit in layout.units:
            if unit.kind[0] != "供电桩":
                blocked.update(unit.rect.cells())
        for contact in layout.pins:
            if contact.id in outer:
                blocked.add(q.frame.outside(outer[contact.id].side, contact.slot))
    return blocked


def select_poles(
    q: BlockContract, layouts: tuple[GridLayout, ...], budget_s: float
) -> tuple[Point, ...] | None:
    """固定桩一律保留。未定或不可行都只能报告这一组图没拼成。"""
    deadline = monotonic() + budget_s
    blocked = _unavailable(q, layouts)
    fixed = q.power.fixed
    for p in fixed:
        if q.power.mode == "self_contained" and q.frame.intersect(pole_body(p)) != pole_body(p):
            return None
        cells = set(pole_body(p).cells())
        if cells & blocked or p in q.power.forbidden:
            return None
        blocked.update(cells)
    if q.power.mode == "relaxed_ignore":
        return fixed
    devices = [
        u.rect for layout in layouts for u in layout.units if u.kind[0] in ("制造", "协议储存箱")
    ]
    needs = [d for d in devices if not any(coverage(p).intersect(d) for p in fixed)]
    if not needs:
        return fixed
    return _cover(q, needs, blocked, deadline)


def _cover(q, needs, blocked, deadline):
    fixed = q.power.fixed
    bounds = Rect(0, 0, *q.root) if q.power.mode == "relaxed_shared_pool" else q.frame
    forbidden = set(q.power.forbidden)
    model = cp.CpModel()
    choices = {}
    occupancy = defaultdict(list)
    for body in needs:
        if monotonic() >= deadline:
            raise PoleTimeout("选桩时间用完")
        available = []
        for p in covering_pole_coords(body, bounds):
            if p in forbidden:
                continue
            if p not in choices:
                cells = tuple(pole_body(p).cells())
                if blocked.intersection(cells):
                    forbidden.add(p)
                    continue
                choices[p] = model.new_bool_var("")
                for cell in cells:
                    occupancy[cell].append(choices[p])
            available.append(choices[p])
        if not available:
            return None
        model.add_bool_or(available)
    for candidates in occupancy.values():
        if len(candidates) > 1:
            model.add_at_most_one(candidates)
    solver = cp.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = max(0, deadline - monotonic())
    status = solver.solve(model)
    if status == cp.MODEL_INVALID:
        raise ValueError(solver.solution_info())
    if status == cp.UNKNOWN:
        raise PoleTimeout("选桩未定")
    if status not in (cp.FEASIBLE, cp.OPTIMAL):
        return None
    return tuple(sorted((*fixed, *(p for p, used in choices.items() if solver.value(used)))))
