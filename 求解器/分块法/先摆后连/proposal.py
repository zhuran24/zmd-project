"""可选的机身候选。搜索的打分和限制均不参与否定证明。"""

import subprocess
from collections import Counter
from geometry import SIZES, SIDES


def propose(inst, binary, seed, seconds, enhanced=False, initial=None):
    x, y, w, h = inst.p["框"]
    tags = {tag: i for i, tag in enumerate(inst.lines)}
    keys, units, mouths = [], [], []
    for key, (n, ins, outs, f) in inst.roles.items():
        for _ in range(n):
            j = len(keys)
            keys.append(key)
            units.append(SIZES[f["kind"]])
            for side, src, loads in ((0, 1, outs), (2, 0, ins)):
                for tag, qty in Counter(loads).items():
                    mouths.append((j, side, tags[tag], src, qty, -1))
    for (side, io, tag, slot), rows in inst.pins.items():
        mouths.append(
            (
                -1,
                SIDES.index(side),
                tags[tag],
                int(io == "进"),
                len(rows),
                slot if slot is not None else -1,
            )
        )
    tail = []
    if enhanced:
        pole_count = 1 if max(w, h) <= 16 else 2
        units.extend([(2, 2)] * pole_count)
        tail = [(1,), (int(initial is not None),)]
        if initial:
            poses, poles = initial
            by_key = {k: [] for k in inst.roles}
            for k, a, b, d in poses:
                by_key[k].append((a - x, b - y, d))
            tail.extend(by_key[k].pop() for k in keys)
            tail.extend([(a - x, b - y, 0) for a, b in poles][:pole_count])
            tail.extend([(w // 2, h // 2, 0)] * max(0, pole_count - len(poles)))
    head = [(w, h, len(units), len(mouths), len(tags), seed, seconds)]
    data = "".join(
        " ".join(map(str, row)) + "\n" for row in [*head, *units, *mouths, *tail]
    )
    r = subprocess.run([binary], input=data, text=True, capture_output=True, check=True)
    result = []
    for key, row in zip(keys, r.stdout.splitlines()[: len(keys)], strict=True):
        a, b, d = map(int, row.split())
        result.append((key, x + a, y + b, d))
    return sorted(result)
