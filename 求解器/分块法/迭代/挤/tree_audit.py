"""对含较多叶的切割树分层调用原 2–8 子块核账。"""

from collections import Counter
from contracts import SIDES, edge, rect_cells, step
from audit import audit_plan


def audit_tree(p, kids):
    root = p["父"]

    def node(keys):
        qs = [kids[k] for k in keys]
        if len(keys) == 1:
            return qs[0], 0
        x = min(q["框"][0] for q in qs)
        y = min(q["框"][1] for q in qs)
        w = max(q["框"][0] + q["框"][2] for q in qs) - x
        h = max(q["框"][1] + q["框"][3] for q in qs) - y
        frame = [x, y, w, h]
        region = rect_cells(frame)
        assert sum(q["框"][2] * q["框"][3] for q in qs) == w * h
        pins = []
        walls = []
        for q in qs:
            for r in q["过界带"]:
                side = r["边"]
                c = edge(q["框"], side, r["格"])
                if step(c, SIDES.index(side)) not in region:
                    a = int(side in "左右")
                    assert c == edge(frame, side, c[a] - frame[a])
                    pins.append(dict(r, 格=c[a] - frame[a]))
            for r in q.get("墙口", []):
                assert r["边"] == "左"
                walls.append(dict(r, 起=r["起"] + q["框"][1] - y))
        par = dict(
            版本=1,
            框=frame,
            规格=dict(sum((Counter(q["规格"]) for q in qs), Counter())),
            过界带=pins,
        )
        if walls:
            par["墙口"] = walls
        if len(keys) <= 8:
            return par, audit_plan(par, qs, False)
        choices = []
        for axis in (0, 1):
            for t in sorted({q["框"][axis] for q in qs}):
                left = [
                    k
                    for k in keys
                    if kids[k]["框"][axis] + kids[k]["框"][axis + 2] <= t
                ]
                right = [k for k in keys if kids[k]["框"][axis] >= t]
                if left and right and len(left) + len(right) == len(keys):
                    choices.append((abs(len(left) - len(right)), left, right))
        if not choices:
            raise ValueError("大节点没有横竖切线")
        _, left, right = min(choices)
        a, na = node(left)
        b, nb = node(right)
        return par, na + nb + audit_plan(par, [a, b], False)

    par, seams = node(list(kids))
    assert par["框"] == root["框"] and par["规格"] == root["规格"]
    sig = lambda rows: Counter(
        tuple(r[k] for k in ("边", "向", "货", "速")) for r in rows
    )
    assert sig(par["过界带"]) == sig(root["过界带"])
    assert sorted(par.get("墙口", []), key=lambda r: r["起"]) == sorted(
        root.get("墙口", []), key=lambda r: r["起"]
    )
    return seams
