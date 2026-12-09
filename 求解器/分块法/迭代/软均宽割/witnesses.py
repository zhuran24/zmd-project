"""共享 SQLite 仅发布已封口实物。缓存行含不可变施工、落脚与原始解码线路。"""

from collections import defaultdict, deque
import json
import sqlite3
import zlib
from time import monotonic
from common_u import digest, pole_coords, output, read
from physical_u import certify_leaf, FAILED


def local_contract(q):
    x,y,w,h = q["框"]
    result = dict(q, 框=[w,h], 过界带=sorted(digest(p) for p in q["过界带"]))
    if "核心" in q:
        a,b = q["核心"]["位置"]
        result["核心"] = dict(q["核心"], 位置=[a-x,b-y])
    if "空地" in q:
        a,b = q["空地"]
        result["空地"] = [a-x,b-y]
    if "墙口" in q:
        from common_u import walls
        result["墙口"] = sorted(walls(q))
    return result


def keys(q, seg):
    sections = sorted(
        (s["side"], s["io"], s["item"], s["rate"], s["n"], sorted(s["slots"]))
        for s in seg
    )
    exact = digest([q, sections])
    relative = digest([local_contract(q), sections])
    return exact, relative


def translate(q, old, cand):
    dx, dy = [a - b for a, b in zip(q["框"][:2], old["框"][:2])]
    slots = defaultdict(deque)
    for i, p in enumerate(q["过界带"]):
        slots[digest(p)].append(i)
    renumber = [slots[digest(p)].popleft() for p in old["过界带"]]
    bodies, nets = cand
    bodies = [dict(u, x=u["x"] + dx, y=u["y"] + dy) for u in bodies]
    for u in bodies:
        if "pin" in u:
            u["pin"] = renumber[u["pin"]]
            u["name"] = "界" + str(u["pin"])
    return bodies, [
        (a, b, item, rate, [(x + dx, y + dy) for x, y in path])
        for a, b, item, rate, path in nets
    ]


class Witnesses:
    def __init__(self, folder):
        self.db = sqlite3.connect(folder / "叶见证.sqlite", timeout=30)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS witnesses (
                exact TEXT, relative TEXT, used TEXT, poles TEXT, payload BLOB,
                UNIQUE(exact,used,poles));
            CREATE INDEX IF NOT EXISTS by_relative ON witnesses(relative);
        """)
        self.rejected = set()

    def save(self, q, seg, cand, seen, dest):
        exact, rel = keys(q, seg)
        used = sorted(seen.get("现有桩", []))
        doc = [q, cand, seen, read(dest / "sealed.json")]
        data = zlib.compress(json.dumps(doc, ensure_ascii=False).encode(), 1)
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO witnesses VALUES(?,?,?,?,?)",
                (
                    exact,
                    rel,
                    json.dumps(used),
                    json.dumps(sorted(pole_coords(seen))),
                    data,
                ),
            )

    def fetch(self, q, seg, donors, required, dest):
        exact, rel = keys(q, seg)
        start = monotonic()
        for mode, key in (("exact", exact), ("relative", rel)):
            if not key:
                continue
            for idx, used, poles in self.db.execute(
                f"SELECT rowid,used,poles FROM witnesses WHERE {mode}=? ORDER BY length(used),rowid",
                (key,),
            ):
                if (idx, exact) in self.rejected or mode == "exact" and not set(
                    map(tuple, json.loads(used))
                ) <= set(map(tuple, donors)):
                    continue
                if mode == "exact" and not set(map(tuple, required)) <= set(
                    map(tuple, json.loads(poles))
                ):
                    continue
                data = self.db.execute(
                    "SELECT payload FROM witnesses WHERE rowid=?", (idx,)
                ).fetchone()[0]
                old, cand, seen, sealed = json.loads(zlib.decompress(data))
                if mode == "relative":
                    dx,dy = [a-b for a,b in zip(q["框"][:2], old["框"][:2])]
                    needed = [(x+dx,y+dy) for x,y in json.loads(used)]
                    if not set(needed) <= set(map(tuple,donors)):
                        continue
                    moved = translate(q, old, cand)
                    own = {(u["x"], u["y"]) for u in moved[0] if u["kind"] == "供电桩"}
                    if not set(map(tuple, required)) <= own:
                        continue
                    try:
                        seen = certify_leaf(q, seg, moved, needed, dest)
                    except FAILED:
                        self.rejected.add((idx, exact))
                        continue
                    self.save(q, seg, moved, seen, dest)
                else:
                    output(dest / "合同.json", dict(q=q, segments=seg))
                    output(dest / "见证.json", seen)
                    output(dest / "sealed.json", sealed)
                return seen, dict(
                    mode="cache", status=mode, seconds=monotonic() - start, source=idx
                )
        return None, None
