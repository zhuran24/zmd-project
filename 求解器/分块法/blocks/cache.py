"""局部正图库。索引只选候选，能否交付始终由目标契约与实际图面决定。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import json
from pathlib import Path
from time import monotonic
import sqlite3

from .contract import BlockContract, GridLayout, pin_name
from .verify import check, verdict, VerifyUndecidedError


def _key(q: BlockContract):
    f = q.frame
    # 不含方向与速率以外的具体口位，允许用原图兑现收窄后的区间。
    pins = sorted((p.side, p.io, p.item, p.rate) for p in q.pins)
    boxes = sorted((b.item, sorted(b.rates)) for b in q.boxes)
    return json.dumps(
        [f.w, f.h, sorted(q.specs), boxes, pins, len(q.walls), bool(q.core)], ensure_ascii=False
    )


def _bind(source, picture, target, dx, dy):
    """同边同货的已知点与区间匹配。按点递增，把截止最早的可用区间交给它。"""
    pins = {p.id: p for p in source.pins}
    groups = defaultdict(list)
    for p in target.pins:
        groups[p.side, p.io, p.item, p.rate].append(p)

    rebound = []
    names = {}
    for contact in sorted(picture.pins, key=lambda c: c.slot):
        p = pins[contact.id]
        location = contact.slot + (dx if p.side in ("上", "下") else dy)
        pool = groups[p.side, p.io, p.item, p.rate]
        candidates = (k for k in pool if k.window[0] <= location <= k.window[1])
        assigned = min(candidates, key=lambda k: (k.window[1], k.id), default=None)
        if assigned is None:
            return None
        pool.remove(assigned)
        names[pin_name(contact.id)] = pin_name(assigned.id)
        rebound.append(contact._replace(id=assigned.id, slot=location))
    if any(groups.values()):
        return None
    return tuple(rebound), names


def translate(
    source: BlockContract, picture: GridLayout, target: BlockContract
) -> GridLayout | None:
    """平移全局坐标。设备名是标识符，不解析其中形似坐标的文字。"""
    if _key(source) != _key(target):
        return None
    dx, dy = target.frame.x - source.frame.x, target.frame.y - source.frame.y
    match = _bind(source, picture, target, dx, dy)
    if match is None:
        return None
    pins, names = match

    def move(p):
        return (p[0] + dx, p[1] + dy)

    return replace(
        picture,
        units=tuple(u._replace(xy=move(u.xy)) for u in picture.units),
        pins=pins,
        poles=tuple(map(move, picture.poles)),
        new_poles=tuple(map(move, picture.new_poles)),
        occupied_cells=tuple(map(move, picture.occupied_cells)),
        exposed_ports=tuple(p._replace(xy=move(p.xy)) for p in picture.exposed_ports),
        nets=tuple(
            n._replace(
                src=names.get(n.src, n.src),
                dst=names.get(n.dst, n.dst),
                path=tuple(map(move, n.path)),
            )
            for n in picture.nets
        ),
    )


def _dump(obj):
    return json.dumps(obj.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Pictures:
    """按整张图事务性提交、删除。不同进程不在同一文本文件里拼接半行。"""

    def __init__(self, path: Path | None = None):
        self.db = sqlite3.connect(path or ":memory:", timeout=5)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS pictures_v1 "
            "(bucket TEXT, question TEXT, image TEXT, UNIQUE(question,image))"
        )
        self.db.execute("CREATE INDEX IF NOT EXISTS buckets ON pictures_v1(bucket)")
        self.hits = self.rejected = self.undecided = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def add(self, q: BlockContract, picture: GridLayout, *, budget_s: float = 10) -> bool:

        if q.temporary:
            return False
        if budget_s <= 0:
            raise VerifyUndecidedError("未留出入库验图时间")
        check(q, picture, budget_s=budget_s)
        with self.db:
            row = self.db.execute(
                "INSERT OR IGNORE INTO pictures_v1 VALUES (?,?,?)",
                (_key(q), _dump(q), _dump(picture)),
            )
            return row.rowcount == 1

    def get(self, q: BlockContract, *, excluded=(), budget_s: float = 10.0) -> GridLayout | None:
        deadline = monotonic() + budget_s

        rows = self.db.execute(
            "SELECT question,image FROM pictures_v1 WHERE bucket=? ORDER BY rowid DESC", (_key(q),)
        )
        for raw, image in rows.fetchall():  # 在耗时验图前释放读锁
            if monotonic() >= deadline:
                return None
            src = BlockContract.from_dict(json.loads(raw))
            picture = translate(src, GridLayout.from_dict(json.loads(image)), q)
            if picture is None or picture in excluded:
                continue
            checked = verdict(q, picture, budget_s=max(0, deadline - monotonic()))
            if checked.status == "UNDECIDED":
                self.undecided += 1
                continue
            if checked.status == "INVALID":
                self.rejected += 1
                continue
            self.hits += 1
            return picture
        return None
