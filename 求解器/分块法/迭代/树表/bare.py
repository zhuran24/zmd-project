"""区别一条直刀的机身挡叶，和所有更小面积的长方形都排不下裸机身的叶。"""

import argparse
from collections import Counter
from grouping import output, read, SPECS, SIZES
from contracts import external_work
from model import cp


def pack(q, w, h, seconds):
    fixed = [(0, r["起"], 1, 3) for r in q.get("墙口", [])]
    assert all(r["边"] == "左" and r["数"] == 1 for r in q.get("墙口", []))
    if any(x + a > w or y + b > h for x, y, a, b in fixed):
        return "INFEASIBLE", []
    m = cp.CpModel()
    ix = [m.new_fixed_size_interval_var(x, a, "") for x, y, a, b in fixed]
    iy = [m.new_fixed_size_interval_var(y, b, "") for x, y, a, b in fixed]
    dims = Counter()
    for s, n in q["规格"].items():
        dims[tuple(sorted(SIZES[SPECS[s]["机型"]]))] += n
    poses = []
    for (a, b), number in dims.items():
        if max(w, h) < b or min(w, h) < a:
            return "INFEASIBLE", []
        prev = None
        for i in range(number):
            X = m.new_int_var(0, w - a, "")
            Y = m.new_int_var(0, h - a, "")
            A = m.new_int_var(a, b, "")
            B = m.new_int_var(a, b, "")
            if a != b:
                flip = m.new_bool_var("")
                m.add(A == a + (b - a) * flip)
                m.add(B == b - (b - a) * flip)
            xe = m.new_int_var(0, w, "")
            ye = m.new_int_var(0, h, "")
            ix.append(m.new_interval_var(X, A, xe, ""))
            iy.append(m.new_interval_var(Y, B, ye, ""))
            if prev is not None:
                m.add(Y * w + X > prev)
            prev = Y * w + X
            poses.append((X, Y, A, B))
    m.add_no_overlap_2d(ix, iy)
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    st = solver.solve(m)
    if st not in (cp.OPTIMAL, cp.FEASIBLE):
        return solver.status_name(st), []
    arr = [tuple(solver.value(v) for v in pos) for pos in poses]
    cells = set()
    for x, y, a, b in fixed + arr:
        footprint = {(i, j) for i in range(x, x + a) for j in range(y, y + b)}
        assert not cells & footprint and 0 <= x <= w - a and 0 <= y <= h - b
        cells |= footprint
    return solver.status_name(st), arr


def probe(q, seconds):
    x, y, W, H = q["框"]
    fixed = 3 * len(q.get("墙口", []))
    area = fixed + sum(
        n * SIZES[SPECS[s]["机型"]][0] * SIZES[SPECS[s]["机型"]][1]
        for s, n in q["规格"].items()
    )
    maxw = 70 - (x > 0) - (x + W < 70)
    maxh = 70 - (y > 0) - (y + H < 70)
    dim = [
        (w, h)
        for w in range(1, maxw + 1)
        for h in range(1, maxh + 1)
        if area <= w * h < W * H
    ]
    dim.sort(key=lambda s: (abs(s[0] - W) + abs(s[1] - H), -s[0] * s[1], s))
    history = []
    for w, h in dim:
        status, poses = pack(q, w, h, seconds)
        history.append([w, h, status])
        if status in ("OPTIMAL", "FEASIBLE"):
            return dict(
                状态="有更小的裸机身框",
                现框=[W, H],
                见证框=[w, h],
                相对机身=poses,
                逐题=history,
            )
    negative = all(v[2] == "INFEASIBLE" for v in history)
    return dict(
        状态="更小面积裸机身框全否" if negative else "未判",
        现框=[W, H],
        候选数=len(dim),
        逐题=history,
    )


def analyze(folder, seconds):
    ledger = read(folder / "实测总账.json")
    last = ledger["末次"]
    if not last:
        return
    p = read(folder / last["目录"] / "分法.json")
    checked = {k: probe(q, seconds) for k, q in p["叶"].items()}
    totals = Counter()
    for k, z in checked.items():
        totals[z["状态"]] += last["分叶"][k]["空格"]
    result = dict(
        框=last["框"], 来源=last["目录"], 逐叶=checked, 按状态的实物空格=dict(totals)
    )
    output(folder / "更小裸机身框.json", result)
    return dict(Counter(z["状态"] for z in checked.values())), dict(totals)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("case", nargs="+", type=external_work)
    ap.add_argument("--seconds", type=float, default=0.3)
    a = ap.parse_args()
    for folder in a.case:
        print(folder.name, analyze(folder, a.seconds))
