"""只保留机身、必需一桩和各机收货面内侧的空带格，用于可跨区的必要条件割。"""

from collections import defaultdict
from base import cp, solve, SIZES3, SPECS, SHAPE, SIDES, edge, step, rect_cells
from model import loads


def input_packing(q, seconds=1):
    w, h = q["框"][2:]
    grid = rect_cells((0, 0, w, h))
    model = cp.CpModel()
    clear = {c: model.new_bool_var("") for c in grid}
    occupied = defaultdict(list)
    groups = defaultdict(int)
    for name, n in q["规格"].items():
        groups[SHAPE[name], len(loads(SPECS[name]["进货"]))] += n
    for (shape, inputs), n in groups.items():
        A, B = SIZES3[shape]
        choices = []
        for d, side in enumerate(SIDES):
            a, b = (B, A) if d % 2 else (A, B)
            for x in range(w - a + 1):
                for y in range(h - b + 1):
                    rect = x, y, a, b
                    front = [
                        step(edge(rect, side, t), d) for t in range(b if d % 2 else a)
                    ]
                    free = [clear[c] for c in front if c in grid]
                    if len(free) < inputs:
                        continue
                    on = model.new_bool_var("")
                    choices.append(on)
                    model.add(sum(free) >= inputs).only_enforce_if(on)
                    for c in rect_cells(rect):
                        occupied[c].append(on)
        model.add(sum(choices) == n)
    if groups:
        choices = []
        for x in range(w - 1):
            for y in range(h - 1):
                on = model.new_bool_var("")
                choices.append(on)
                for c in rect_cells((x, y, 2, 2)):
                    occupied[c].append(on)
        model.add_exactly_one(choices)
    for c in grid:
        model.add(clear[c] + sum(occupied[c]) == 1)
    return solve(model, seconds, 1)[1]["status"]
