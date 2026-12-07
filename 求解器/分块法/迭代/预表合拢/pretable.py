"""零负荷双道自由落脚的穷举、Pareto 边界与见证。"""

import ctypes as C
from functools import lru_cache
from itertools import product
from pathlib import Path
import subprocess
from common_u import RUN, HERE, output, read, OK, SIZES3, SPECS, SHAPE, digest


@lru_cache(None)
def native():
    build = RUN / "构建"
    build.mkdir(exist_ok=True)
    source = HERE / "edge_enum.cpp"
    library = build / ("edges-" + digest(source.read_text())[:16] + ".so")
    if not library.exists():
        from tempfile import TemporaryDirectory

        with TemporaryDirectory(dir=build) as tmp:
            obj = Path(tmp) / "edges.so"
            subprocess.run(
                ["c++", "-O3", "-std=c++17", "-fPIC", "-shared", source, "-o", obj],
                check=True,
            )
            obj.replace(library)
    func = C.CDLL(str(library)).minimum_edges
    func.argtypes = [C.c_int] * 5 + [C.POINTER(C.c_int), C.POINTER(C.c_uint64)]
    return func


def minimum_edges(w, h, shape):
    assert 1 <= w <= 70 and 1 <= h <= 70 and 0 < sum(shape) <= 6
    poses, nodes = (C.c_int * 48)(), C.c_uint64()
    ok = native()(w, h, *shape, poses, C.byref(nodes))
    return dict(
        w=w,
        h=h,
        status="FEASIBLE" if ok else "INFEASIBLE",
        nodes=nodes.value,
        poses=[list(poses[i * 8 : i * 8 + 7]) for i in range(sum(shape))] if ok else [],
    )


def inventory():
    return sorted(
        (s for s in product(range(7), repeat=3) if 1 <= sum(s) <= 6),
        key=lambda s: (sum(s), s),
    )


def prove(shape):
    from screens import CLASSES, free_edge_proof

    mins = [(0, 1, 1), (1, 1, 1), (2, 2, 1)]
    counts = [shape[mins.index(r)] if r in mins else 0 for r in CLASSES]
    queries = {}

    def decision(w, h):
        if (w, h) not in queries:
            queries[w, h] = free_edge_proof(
                w, h, counts, [0] * 8, (), True, certificate=True
            )
        return queries[w, h]["status"] in OK

    for w in range(1, 71):
        if not decision(w, 70):
            continue
        lo, hi = w - 1, 70
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if decision(w, mid):
                hi = mid
            else:
                lo = mid
        if hi == w:
            break
    feasible, forbidden = set(), set()
    for (w, h), v in queries.items():
        bucket = feasible if v["status"] in OK else forbidden
        bucket.update(((w, h), (h, w)))
    low = sorted(
        (w, h)
        for w, h in feasible
        if not any((x, y) != (w, h) and x <= w and y <= h for x, y in feasible)
    )
    high = sorted(
        (w, h)
        for w, h in forbidden
        if not any((x, y) != (w, h) and x >= w and y >= h for x, y in forbidden)
    )
    # Every cell of the complete finite domain has exactly one justified polarity.
    for w, h in product(range(1, 71), repeat=2):
        assert any(x <= w and y <= h for x, y in low) != any(
            x >= w and y >= h for x, y in high
        )
    return dict(
        shape=shape, impossible=high, feasible=low, queries=list(queries.values())
    )


@lru_cache(None)
def table():
    return {
        tuple(row["shape"]): row for row in read(RUN / "混装包络证明.json")["groups"]
    }


def blocked(shape, w, h):
    return any(
        w <= x and h <= y
        for x, y in table().get(tuple(shape), {}).get("impossible", [])
    )


def main():
    from screens import ROLE

    assert len(SPECS) == 26 and all(
        i >= (2 if t == 2 else 1) and o >= 1 for t, i, o in ROLE.values()
    )
    rows = []
    for s in inventory():
        rows.append(prove(s))
        print(len(rows), s, flush=True)
    assert len(rows) == 83
    output(
        RUN / "混装包络证明.json",
        dict(
            domain=70,
            roles=[[3, 3, 1, 1], [5, 5, 1, 1], [6, 4, 2, 1]],
            loads=[0] * 8,
            obstacles=[],
            double=True,
            groups=rows,
        ),
    )


if __name__ == "__main__":
    main()
