"""历史正例回放。外部数据只读。旧格式的同义多写法在这里核对后收成一种。"""

from argparse import ArgumentParser
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path

from ortools.sat.python import cp_model as cp

from dataclasses import asdict
from .catalog import BOX_SIDE
from .contract import Box, Count
from .partition import Exchange, Plan, Region, split
from .contract import BlockContract, Rect, GridLayout, Unit, OPPOSITE, STEP
from .flow import balance
from .relax import packing_status, projection
from .cuts import CutBook


def record_plan(plan: Plan) -> dict:
    """只记一次分块决定，不重复抄写所有交接的两端。"""
    parent_ids = {pin.id for pin in plan.parent.pins}
    owners = {p.id: i for i, c in enumerate(plan.children) for p in c.pins if p.id in parent_ids}
    return {
        "parent": plan.parent.to_dict(),
        "regions": [
            dict(frame=c.frame, specs=c.specs, boxes=[asdict(b) for b in c.boxes], quota=c.quota)
            for c in plan.children
        ],
        "exchanges": [asdict(flow) for flow in plan.exchanges],
        "outer": [owners[p.id] for p in plan.parent.pins],
    }


def replay_plan(event: dict) -> Plan:
    """仅用日志恢复一张已提交分法，经过与在线交付相同的父子条件核对。"""
    d = event["plan"]
    q = BlockContract.from_dict(d["parent"])
    regions = tuple(
        Region(
            Rect(*r["frame"]),
            tuple(Count(*c) for c in r["specs"]),
            tuple(Box(b["item"], tuple(b["rates"])) for b in r["boxes"]),
            None if r["quota"] is None else tuple(Count(*x) for x in r["quota"]),
        )
        for r in d["regions"]
    )
    return split(q, regions, tuple(Exchange(**v) for v in d["exchanges"]), tuple(d["outer"]))


def historical(raw: dict) -> BlockContract:
    data = deepcopy(raw)
    rules = data.get("边界规则", {})
    if "墙口配额" in rules:
        if rules.pop("墙口配额") != data.get("墙口配额"):
            raise ValueError("两份历史墙口配额不同")
    if "墙口配额" in data and any(w.get("矿") for w in data["墙口"]):
        assigned = Counter(w["矿"] for w in data["墙口"] if w.get("矿"))
        if assigned != Counter(data["墙口配额"]):
            raise ValueError("已给出的墙口与矿种配额不符")
        del data["墙口配额"]  # 逐口固定比只给配额更具体，保留原始逐口值。
    return BlockContract.from_dict(data)


def replay(contracts: dict, book: CutBook, seconds: float):
    failures = []
    pending = []
    for key, raw in contracts.items():
        q = historical(raw)
        if BlockContract.from_dict(q.to_dict()) != q:
            failures.append((key, "读写不一致"))
        if balance(q):
            failures.append((key, "物料收支"))
        status = packing_status(projection(q), seconds)
        if status == "INFEASIBLE":
            failures.append((key, "装箱或截面"))
        elif status == "UNKNOWN":
            pending.append(key)
        if book.rejects(q):
            failures.append((key, "历史割命中"))
    return dict(
        checked=len(contracts),
        failures=failures,
        unknown=pending,
        loaded=book.imported,
        skipped=book.skipped,
        not_reviewed=book.not_reviewed,
        passed=not (failures or pending or book.skipped or book.not_reviewed),
    )


def _adapters(frame, pin, slot, field, occupied):
    """在边口的法线上试摆直带与测试箱。箱体可在该边错开至多两格。"""
    side = pin.side
    direction = side if pin.io == "出" else OPPOSITE[side]
    dx, dy = STEP[side]
    x, y = frame.outside(side, slot)
    track = []
    while field.contains((x, y)) and (x, y) not in occupied:
        track.append(Unit(("传送带", OPPOSITE[direction], direction), (x, y)))
        x, y = x + dx, y + dy
        for shift in range(BOX_SIDE):
            bx = x - (BOX_SIDE - 1 if dx < 0 else 0) - (shift if dy else 0)
            by = y - (BOX_SIDE - 1 if dy < 0 else 0) - (shift if dx else 0)
            box = Unit(("协议储存箱", direction), (bx, by))
            if field.intersect(box.rect) != box.rect or occupied.intersection(box.rect.cells()):
                continue
            yield box, tuple(track)


def seal(q: BlockContract, layout: GridLayout, budget_s: float = 2) -> dict | None:
    """保持原施工指令顺序不变。框外没有测试空间时只表示本种封口没成功。"""
    field = Rect(0, 0, *q.root)
    occupied = {cell for u in layout.units for cell in u.rect.cells()}
    occupied.update(q.frame.cells())
    slots = {p.id: p.slot for p in layout.pins}
    model = cp.CpModel()
    boxes, tracks = {}, []
    occupancy = {}
    for pin in q.pins:
        candidates = []
        for box, track in _adapters(q.frame, pin, slots[pin.id], field, occupied):
            chosen = model.new_bool_var("")
            candidates.append(chosen)
            tracks.append((chosen, track))
            if box not in boxes:
                boxes[box] = []
            boxes[box].append(chosen)
            for u in track:
                occupancy.setdefault(u.xy, []).append(chosen)
        if not candidates:
            return None
        model.add_exactly_one(candidates)
    active = {}
    for box, uses in boxes.items():
        present = model.new_bool_var("")
        active[box] = present
        model.add_max_equality(present, uses)
        for xy in box.rect.cells():
            occupancy.setdefault(xy, []).append(present)
    for variables in occupancy.values():
        model.add_at_most_one(variables)
    solver = cp.CpSolver()
    solver.parameters.max_time_in_seconds = budget_s
    solver.parameters.num_search_workers = 1
    status = solver.solve(model)
    if status == cp.MODEL_INVALID:
        raise ValueError(solver.solution_info())
    if status not in (cp.FEASIBLE, cp.OPTIMAL):
        return None
    extras = [b for b, flag in active.items() if solver.value(flag)]
    extras.extend(u for flag, row in tracks if solver.value(flag) for u in row)
    return GridLayout(layout.units + tuple(extras), (), opening=layout.opening).manifest


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("positive", type=Path)
    p.add_argument("--book", type=Path, help="新格式 SQLite 的副本")
    p.add_argument("--seconds", type=float, default=2)
    opts = p.parse_args()
    data = json.loads(opts.positive.read_text(encoding="utf-8"))
    if opts.book is not None and not opts.book.is_file():
        p.error("指定的割库不存在，不得按空库验收")
    if not data:
        p.error("正例集为空")
    with CutBook(opts.book, replay_s=60, readonly=True) as book:
        report = replay(data, book, opts.seconds)
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit(0 if report["passed"] else 1)
