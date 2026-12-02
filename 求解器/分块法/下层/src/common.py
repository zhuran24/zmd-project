"""Coordinates are absolute in JSON, local in the native search state."""

import json
import os
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = json.loads(
    Path(os.environ.get("LOWER_CATALOG", ROOT.parent / "规格清单/规格表.json")).read_text()
)
SPECS = {r["编号"]: r for r in CATALOG["制造规格"]}
ITEMS = sorted({item for r in SPECS.values() for k in ("进货", "出货") for item, _, _ in r[k]})
PRODUCTS = set(CATALOG["目标"])
ORES = {"源矿", "蓝铁矿"}
SIDES = "上右下左"
D = [(0, -1), (1, 0), (0, 1), (-1, 0)]
SIZES = {k: (3, 3) for k in ("协议储存箱", "精炼炉", "粉碎机", "塑形机", "配件机")}
SIZES.update({k: (6, 4) for k in ("研磨机", "封装机", "灌装机")})
SIZES.update({k: (5, 5) for k in ("种植机", "采种机")})
SIZES.update({"仓库取货口": (3, 1), "供电桩": (2, 2), "协议核心": (9, 9), "禁放区": (6, 6)})
SIZES.update({k: (1, 1) for k in ("边口", "核口", "分流器", "汇流器", "传送带", "桥接器")})
SIM = Path(os.environ.get("ENDFIELD_SIM", ROOT.parents[2] / "规则模拟器/target/release/endfield-sim"))


class SearchMiss(Exception):
    pass


class InvalidCandidate(Exception):
    pass


class FixtureFailure(Exception):
    pass


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def output(path, value):
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def cells(b):
    w, h = b.get("dimensions") or SIZES[b["kind"]]
    if b["d"] % 2:
        w, h = h, w
    return ((b["x"] + i, b["y"] + j) for i in range(w) for j in range(h))


def rect_cells(rect):
    x, y, w, h = rect
    return {(i, j) for i in range(x, x + w) for j in range(y, y + h)}


def edge(rect, side, slot):
    x, y, w, h = rect
    return {
        "上": (x + slot, y),
        "下": (x + slot, y + h - 1),
        "左": (x, y + slot),
        "右": (x + w - 1, y + slot),
    }[side]


def slot_at(rect, side, p):
    dim = 1 if side in "左右" else 0
    return p[dim] - rect[dim]


def step(p, d):
    dx, dy = D[d]
    return (p[0] + dx, p[1] + dy)


def direction(a, b):
    return D.index((b[0] - a[0], b[1] - a[1]))


def lane_rates(item):
    return set(range(1, 21)) if item in PRODUCTS else {10, 20}


def demand_rows(rows):
    return [(r["货"], r["速"]) for r in rows for _ in range(r["数"])]


def rectangles(points):
    spans = defaultdict(list)
    for x, y in sorted(points, key=lambda p: (p[1], p[0])):
        if spans[y] and x == spans[y][-1][1]:
            spans[y][-1][1] = x + 1
        else:
            spans[y].append([x, x + 1])
    last = {}
    for y in sorted(spans):
        current = {tuple(pair) for pair in spans[y]}
        for span, (start, end) in list(last.items()):
            if span not in current or end != y:
                yield span[0], start, span[1] - span[0], end - start
                del last[span]
        for span in current:
            last[span] = (last[span][0] if span in last else y, y + 1)
    for (a, b), (start, end) in last.items():
        yield a, start, b - a, end - start
