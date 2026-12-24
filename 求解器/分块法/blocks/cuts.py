"""一个割只表达一组重新证过的装箱要求。临时失败不会流入共享库。

读到别的运行留下的记录时，先独立重证记录本身。若重证超时就不用它。
不靠裸的 INFEASIBLE 字符串作答，也不从一次失败推断整个分工不可行。
"""

from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from time import monotonic

from .catalog import BASE_SIDE
from .contract import BlockContract, Result
from .flow import balance
from .relax import Demand, projection, prove_empty, simplify, packing_status


@dataclass(frozen=True, slots=True)
class Rejection:
    cause: str
    premise: Demand | None = None


def encode(d: Demand) -> str:
    return json.dumps(
        dict(
            width=d.width,
            height=d.height,
            bodies=d.bodies,
            blocked=sorted(d.blocked),
            rows=d.rows,
            columns=d.columns,
        ),
        sort_keys=True,
        separators=(",", ":"),
    )


def decode(doc: str) -> Demand:
    raw = json.loads(doc)
    d = Demand(
        raw["width"],
        raw["height"],
        tuple(map(tuple, raw["bodies"])),
        frozenset(map(tuple, raw["blocked"])),
        tuple(raw["rows"]),
        tuple(raw["columns"]),
    )
    if any(type(v) is not int or not 0 < v <= BASE_SIDE for v in (d.width, d.height)):
        raise ValueError("割的尺寸无效")
    if any(
        len(shape) != 2 or any(type(v) is not int or v <= 0 for v in shape) for shape in d.bodies
    ):
        raise ValueError("机身须有两个正整数边长")
    if any(type(v) is not int or v < 0 for v in (*d.rows, *d.columns)):
        raise ValueError("截面需求不是非负整数")
    if len(d.rows) != d.height or len(d.columns) != d.width:
        raise ValueError("割的截面数与框尺寸不符")
    if any(
        type(x) is not int or type(y) is not int or not (0 <= x < d.width and 0 <= y < d.height)
        for x, y in d.blocked
    ):
        raise ValueError("割的障碍超出原框")
    return d


class CutBook:
    """按框尺寸索引。内存、冷读和规划器使用同一份 Demand。"""

    def __init__(self, path: Path | None = None, *, replay_s: float = 1.0, readonly=False):
        self._rules = defaultdict(list)
        self.exact: dict[BlockContract, str] = {}
        self._db = None
        self._last_id = 0
        self.learned = self.imported = self.hits = self.skipped = 0
        if path is None:
            return
        if readonly:
            self._db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        else:
            self._db = sqlite3.connect(path, timeout=5)
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS packing_v1 "
                "(id INTEGER PRIMARY KEY, rule TEXT NOT NULL UNIQUE)"
            )
        try:
            self.sync(replay_s)
        except Exception:
            self._db.close()
            raise

    @property
    def not_reviewed(self) -> int:
        if self._db is None:
            return 0
        return self._db.execute(
            "SELECT count(*) FROM packing_v1 WHERE id>?", (self._last_id,)
        ).fetchone()[0]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self._db is not None:
            self._db.close()

    def _retain(self, d):
        bucket = self._rules[d.width, d.height]
        if any(old.covered_by(d) for old in bucket):
            return False
        bucket[:] = [old for old in bucket if not d.covered_by(old)]
        bucket.append(d)
        return True

    def sync(self, budget_s):
        if self._db is None:
            return
        end = monotonic() + budget_s
        rows = self._db.execute(
            "SELECT id,rule FROM packing_v1 WHERE id>? ORDER BY id", (self._last_id,)
        )
        for i, doc in rows.fetchall():  # 先释放读锁，再用 CP 复查
            if monotonic() >= end:
                break
            d = decode(doc)
            if self._match(d) is None:
                status = packing_status(d, end - monotonic())
                if status == "UNKNOWN":
                    break  # 还有待重证的记录，下次从这里继续
                if status == "INFEASIBLE":
                    self.imported += int(self._retain(d))
                else:
                    self.skipped += 1
            self._last_id = i

    def _match(self, d):
        return next(
            (rule for rule in self._rules.get((d.width, d.height), ()) if rule.covered_by(d)), None
        )

    def remember(self, q: BlockContract, result: Result) -> bool:
        """精确证否只在本次运行按完整原题复用，不向外推断或写入永久库。"""
        if result.status != "INFEASIBLE" or result.scope != "given_contract":
            return False
        if q.temporary or result.temporary or not result.reason or q in self.exact:
            return False
        self.exact[q] = result.reason
        return True

    def rejects(self, q: BlockContract) -> bool:
        return q in self.exact or self._match(projection(q)) is not None

    def inspect(self, q: BlockContract, budget_s: float) -> Rejection | None:
        end = monotonic() + budget_s
        if q in self.exact:
            self.hits += 1
            return Rejection(self.exact[q])
        if balance(q):
            return Rejection("物料收支不平")
        d = projection(q)
        rule = self._match(d)
        if rule is not None:
            self.hits += 1
            return Rejection("命中已证装箱条件", rule)
        if not prove_empty(d, end - monotonic()):
            return None
        if q.temporary:
            return Rejection("临时条件下装不下", d)
        d = simplify(d, end - monotonic())
        if self._retain(d):
            self.learned += 1
            if self._db is not None:
                with self._db:
                    self._db.execute(
                        "INSERT OR IGNORE INTO packing_v1(rule) VALUES (?)", (encode(d),)
                    )
        return Rejection("机身或截面装不下", d)

    def preload(self, planner) -> int:
        """可在决定前直接表达的割先装。其余在子题产生后由 inspect 同一处检查。"""
        return sum(
            planner.exclude_packing(rule) for bucket in self._rules.values() for rule in bucket
        )
