"""两层共用的题库、真实边段和施工入口。"""

from pathlib import Path
import sys
from collections import Counter
from hashlib import sha256
import json

HERE = Path(__file__).resolve().parent
ITER = HERE.parent
sys.path.insert(0, str(ITER / "大块先摆后连"))
import macro_common as old
from macro_common import (
    SIDES,
    OK,
    cp,
    Block,
    SIZES,
    SIZES3,
    SPECS,
    SHAPE,
    edge,
    step,
    geometry,
    rect_cells,
    validate_contract,
    area_account,
    demand_rows,
    solve,
    sections,
    output,
    read,
    log,
    decode,
    certify,
    bounded,
    mixed_fixture,
    SIM,
    FixtureFailure,
    InvalidCandidate,
    cases,
)
from data import recipes, walls
from upper_macro import Upper
from seal import pole_fixture
import assemble
from contracts import body_area

sys.path.insert(0, str(ITER / "反馈树表"))
import shared as join_dependencies
from join2d import transport_cycles

sys.path.insert(0, str(HERE))
RUN = Path.home() / "zmd-work/runs/分块迭代-全区交付"
BUILD = RUN / "构建"
ARCHIVE = ITER / "松绑两级"
sys.path.insert(1, str(ARCHIVE))
sys.path.insert(1, str(ITER / "预表合拢"))
sys.path.insert(1, str(ITER / "双引擎合拢"))


def digest(obj):
    return sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def wall_cells(q):
    return sum(r["数"] for r in q.get("墙口", []))


def face_tag(r):
    return r["side"], r["io"], r["item"], r["rate"]


def labels(q):
    return Counter((r["边"], r["向"], r["货"], r["速"]) for r in q["过界带"])


def fixed_key(q):
    return [
        q["框"],
        sorted(walls(q)),
        q.get("核心"),
        q.get("空地"),
        q.get("成品箱", []),
    ]


def count(q):
    return sum(q["规格"].values())


def pole_coords(seen):
    return [
        tuple(r["位置"]) for r in seen["施工清单"]["施工"] if r["种类"] == ["供电桩"]
    ]


def real_neighbours(a, b):
    x, y, w, h = a
    u, v, W, H = b
    for side, touching, start, end in (
        ("右", x + w == u, max(y, v), min(y + h, v + H)),
        ("左", u + W == x, max(y, v), min(y + h, v + H)),
        ("下", y + h == v, max(x, u), min(x + w, u + W)),
        ("上", v + H == y, max(x, u), min(x + w, u + W)),
    ):
        if touching and start < end:
            return side, range(start, end)
    return None


def accepted_segments(q, seg, witness):
    actual = witness["实际格位"]
    return all(
        sum(
            (p["边"], p["向"], p["货"], p["速"]) == face_tag(r)
            and p["格"] in r["slots"]
            for p in actual
        )
        == r["n"]
        for r in seg
    )


def pins_from(q, r, seen):
    found = []
    d = SIDES.index(r["side"])
    for p in seen["实际格位"]:
        if (p["边"], p["向"], p["货"], p["速"]) != (
            SIDES[(d + 2) % 4],
            "进" if r["io"] == "出" else "出",
            r["item"],
            r["rate"],
        ):
            continue
        c = step(tuple(p["位置"]), (d + 2) % 4)
        slot = c[d % 2] - q["框"][d % 2]
        if slot in r["slots"] and c == edge(q["框"], r["side"], slot):
            found.append(slot)
    return found
