"""C++ 状态文件。写局部坐标和未旋转尺寸，读回时仅在此处恢复全局坐标。"""

from pathlib import Path

from ..contract import Rect
from .state import Body, Network, SearchMiss

_TYPES = {
    "仓库取货口": 0,
    "供电桩": 2,
    "禁放区": 5,
    "协议核心": 6,
    "核口": 7,
    "分流器": 8,
    "汇流器": 9,
}


def _code(body):
    if body.kind == "边口":
        return 10 if body.attributes["incoming"] else 11
    return _TYPES.get(body.kind, 1)


def save_state(path: Path, frame: Rect, network: Network):
    bodies, wires, _ = network
    rows = [(frame.w, 0, frame.h, len(bodies), len(wires))]
    for body in bodies:
        rows.append((_code(body), body.x, body.y, *body.size, body.d))
    labels = {}
    for src, dst, item, rate in wires:
        index = labels.setdefault((item, rate), len(labels))
        rows.append((src, dst, index, 0))
    path.write_text("".join(" ".join(map(str, row)) + "\n" for row in rows))
    return list(labels)


def _read_body(row, index, bodies, frame):
    typ, x, y, _, _, d = map(int, row.split())
    body = bodies[index] if index < len(bodies) else Body("供电桩", f"桩{index}")
    return dict(
        kind=body.kind,
        name=body.name,
        x=x + frame.x,
        y=y + frame.y,
        d=d,
        active=typ != 3,
        **body.attributes,
    )


def _read_route(row, bodies, labels, frame):
    src, dst, label, length, *coords = map(int, row.split())
    direct = any(bodies[i]["kind"] in ("边口", "分流器", "汇流器") for i in (src, dst))
    if len(coords) != length * 2 or length < (2 if direct else 3):
        raise SearchMiss("走线长度不足")
    points = [(x + frame.x, y + frame.y) for x, y in zip(coords[::2], coords[1::2])]
    return src, dst, *labels[label], points


def solution(path: Path, frame: Rect, bodies: list[Body], labels):
    rows = iter(path.read_text().splitlines())
    try:
        _, _, _, n, m = map(int, next(rows).split())
        placed = [_read_body(next(rows), i, bodies, frame) for i in range(n)]
        paths = [_read_route(next(rows), placed, labels, frame) for _ in range(m)]
    except (IndexError, ValueError, StopIteration) as exc:
        raise SearchMiss(f"布线结果格式错误 {exc}") from exc
    return placed, paths
