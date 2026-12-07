"""按全部无桩短边界取证，附一组同形真实规格在达界尺寸上的全边摆法。"""

from common_u import RUN, read, output, SIZES3, SHAPE, SPECS, SIDES, solve
from contracts import loads
from physical_u import FreePower
from time import monotonic


def witness(shape, n):
    a, b = SIZES3[shape]
    # Choose a real single-output role with the fewest inputs. A witness supplies
    # an upper bound on the minimum over all recipes of that physical shape.
    key = min(
        (k for k in SPECS if SHAPE[k] == shape and "半圈种植" not in k),
        key=lambda k: (len(loads(SPECS[k]["出货"])), len(loads(SPECS[k]["进货"])), k),
    )
    ins, outs = [loads(SPECS[key][kind]) for kind in ("进货", "出货")]
    q = dict(版本=1, 规格={key: n}, 过界带=[], 允许新桩=False)
    poses = set()
    if a == b:
        w, h = (a + 2) * n, b
        for j in range(n):
            poses.add((2 + j * (a + 2), 1, 1))
        sides = ("上", "上")
    else:
        w, h = a * n, b + 1
        for j in range(n):
            poses.add((1 + j * a, 1, 0))
        sides = ("下", "上")
    q["框"] = [1, 1, w, h]
    for side, io, tags in zip(sides, ("进", "出"), (ins, outs)):
        q["过界带"].extend(
            dict(边=side, 向=io, 货=t, 速=r) for _ in range(n) for t, r in tags
        )
    b = FreePower(q, False, direct=True)
    for v, unit, *_ in b.places:
        if "spec" in unit:
            b.m.add(v == int((unit["x"], unit["y"], unit["d"]) in poses))
    solver, st = solve(b.m, monotonic() + 20, 317, 1, True)
    return dict(
        shape=shape,
        count=n,
        spec=key,
        size=[w, h],
        status=st,
        poses=sorted(poses),
        contacts=[
            [*cell, SIDES[d], io, tag]
            for _, cell, d, io, tag, z in b.pins
            if st in ("OPTIMAL", "FEASIBLE") and solver.value(z)
        ],
    )


if __name__ == "__main__":
    certs = read(RUN / "包络证明.json")
    records = []
    for t in range(3):
        for n in range(1, 7):
            result = witness(t, n)
            s = min(result["size"])
            result["lower"] = [
                r
                for r in certs
                if r["t"] == t
                and r["n"] == n
                and sorted((r["w"], r["h"])) == [s - 1, 70]
            ]
            assert len(result["lower"]) == 2 and all(
                r["status"] == "INFEASIBLE" for r in result["lower"]
            )
            assert result["status"] in ("FEASIBLE", "OPTIMAL"), result
            records.append(result)
    output(RUN / "包络达界.json", records)
    print(len(records), "个达界正例")
