"""题库、归一化的接口与按三种机身计算的上层条件。"""

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXACT = HERE.parent / "精确块"
REPO = HERE.parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(EXACT))
from config import SPECS, SIZES, read, output, external_work, problem_cases
from common import CATALOG, SIDES, edge, rect_cells, slot_at, step, demand_rows
from model import loads, roles
from problem import geometry, validate

ROOT = Path.home() / "zmd-work/runs/分块迭代"
SIZES3 = ((3, 3), (5, 5), (6, 4))
SHAPE = {k: SIZES3.index(SIZES[v["机型"]]) for k, v in SPECS.items()}


def key(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def normalized(p, free=False):
    q = dict(p)
    q["规格"] = {k: n for k, n in p["规格"].items() if n}
    pins = [{k: v for k, v in r.items() if not free or k != "格"} for r in p["过界带"]]
    q["过界带"] = sorted(
        pins, key=lambda r: (r["边"], r["向"], r["货"], r["速"], r.get("格", -1))
    )
    if "墙口" in q:
        q["墙口"] = sorted(
            [
                dict(r, 起=r["起"] + 3 * i, 数=1)
                for r in q["墙口"]
                for i in range(r["数"])
            ],
            key=lambda r: (r["边"], r["起"]),
        )
    return q


def shape_counts(p):
    counts = [0, 0, 0]
    for k, n in p["规格"].items():
        counts[SHAPE[k]] += n
    return counts


def body_area(p):
    return sum(a * b * n for (a, b), n in zip(SIZES3, shape_counts(p)))


def cases():
    steel = dict(problem_cases())
    for lines, sizes in [
        (4, [(23, 24), (21, 21), (20, 19), (19, 18)]),
        (3, [(17, 17), (16, 16)]),
    ]:
        for w, h in sizes:
            p = dict(steel[f"炼钢{lines}-2.0"], 框=[(70 - w) // 2, (70 - h) // 2, w, h])
            yield f"甲{lines}-{w}x{h}", normalized(p)
    # 六钢的七条配方逐项翻译为标准规格；12 个墙口恰占满 36 行。
    yield "乙26x36", normalized(
        dict(
            版本=1,
            框=[0, 0, 26, 36],
            规格={
                "炼蓝铁块": 12,
                "碎蓝铁块": 12,
                "研致密蓝铁": 6,
                "炼钢块": 6,
                "砂叶整圈种植": 4,
                "砂叶满载采种": 2,
                "砂叶满载粉碎": 2,
            },
            过界带=[dict(边="右", 向="出", 货="钢块", 速=20) for _ in range(6)],
            墙口=[dict(边="左", 起=0, 数=12, 矿="蓝铁矿")],
        )
    )
    ores = [
        item
        for building, item, n, q in CATALOG["矿源"]
        if building == "仓库取货口"
        for _ in range(n)
    ]
    assert len(ores) == 46
    core_ores = [
        dict(矿=item, 数=n)
        for building, item, n, q in CATALOG["矿源"]
        if building == "协议核心"
    ]
    wall = [
        dict(边=side, 起=start + 3 * i, 数=1, 矿=ores[j * 23 + i])
        for j, (side, start) in enumerate([("左", 0), ("下", 1)])
        for i in range(23)
    ]
    sinks = [
        dict(货=item, 速=q, 数=n)
        for _, item, q, n in CATALOG["成品收口"]["核心直入"][0][2]
    ]
    yield "丙70x70", normalized(
        dict(
            版本=1,
            框=[0, 0, 70, 70],
            规格={k: v["台数"] for k, v in SPECS.items()},
            过界带=[],
            墙口=wall,
            核心=dict(位置=[30, 30], 出矿=core_ores, 收货=sinks),
            空地=[60, 60],
        )
    )


def validate_contract(p):
    validate(p)
    list(roles(p))


def area_account(p, doc=None):
    _, _, w, h = p["框"]
    fixed = sum(a * b for _, (_, _, a, b) in geometry(p))
    result = dict(
        框面积=w * h,
        机身=body_area(p),
        固定及预留=fixed,
        成品箱=9 * len(p.get("成品箱", [])),
        带桥=None,
        桩=None,
        空格=None,
    )
    if doc is not None:
        ks = Counter(r["种类"][0] for r in doc["施工"])
        belts = ks["传送带"] + ks["桥接器"]
        poles = 4 * ks["供电桩"]
        result.update(
            带桥=belts,
            桩=poles,
            空格=w * h - fixed - result["机身"] - result["成品箱"] - belts - poles,
        )
    return result


def geometry_class(frame):
    x, y, w, h = frame
    return (w, h, x == 0, y == 0, x + w == 70, y + h == 70)


def relocate(q, frame):
    assert geometry_class(q["框"]) == geometry_class(frame)
    p = dict(q, 框=list(frame))
    dx = frame[0] - q["框"][0]
    dy = frame[1] - q["框"][1]
    if "核心" in q:
        x, y = q["核心"]["位置"]
        p["核心"] = dict(q["核心"], 位置=[x + dx, y + dy])
    if "空地" in q:
        x, y = q["空地"]
        p["空地"] = [x + dx, y + dy]
    return p


def compatible_ports(a, b):
    return (a["边"] != b["边"] and a["向"] != b["向"]
            and (a["货"], a["速"]) == (b["货"], b["速"]))


def initial_contradiction(p, movable):
    try:
        list(roles(p))
    except ValueError as err:
        return str(err)
    frame = rect_cells(p["框"])
    occupied = set()
    for kind, rect in geometry(p):
        if movable and kind != "仓库取货口":
            continue
        cells = rect_cells(rect)
        if cells - frame or cells & occupied:
            return dict(原因="固定设施越界或相交", 种类=kind, 矩形=rect)
        occupied |= cells
    fixed = {}
    for r in p["过界带"]:
        c = edge(p["框"], r["边"], r.get("格", 0))
        other = step(c, SIDES.index(r["边"]))
        if not all(0 <= a < 70 for a in other):
            return dict(原因="接口朝基地外", 口=r)
        if "格" in r:
            if c not in frame or c in occupied or any(
                not compatible_ports(r, s) for s in fixed.get(c, [])
            ):
                return dict(原因="固定接口越界、重复或占固定件", 口=r)
            fixed.setdefault(c, []).append(r)
    return None
