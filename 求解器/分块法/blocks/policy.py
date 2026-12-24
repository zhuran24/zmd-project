"""哪些尝试先做以及给多少资源。这里的选择没有证明权限。"""

from dataclasses import dataclass, replace
import math

from .contract import BlockContract, Count, Rect
from .partition import Region, split
from .upper import Choices
from .lower import prefers_exact

SEED_RANGE = 1 << 31  # CP-SAT 的有符号 32 位随机种子，所有入口只用非负部分。


@dataclass(frozen=True, slots=True)
class Search:
    seconds: float = 60
    workers: int = 1
    leaf_workers: int | None = None
    task_limit: int | None = None
    root_count: int | None = None
    counts: tuple[int, ...] = (2, 3)
    caps: tuple[int, ...] = ()
    split_machines: bool = False
    screen_s: float = 0.1
    plan_s: float = 5
    direct_s: float = 4
    join_s: float = 1
    work_limit: float | None = None
    seed: int = 317
    direct: bool = True
    direct_first: int = 16
    constructor: str = "auto"
    repeat: bool = False
    allow_reposition: bool = True
    replay_s: float = 1.0
    check_offline: bool = False

    def __post_init__(self):
        if type(self.seed) is not int or not 0 <= self.seed < SEED_RANGE:
            raise ValueError("随机种子须为 0..2147483647 的整数")
        if self.constructor not in ("auto", "python", "native"):
            raise ValueError("未知直摆方式")
        if not math.isfinite(self.seconds) or self.seconds < 0:
            raise ValueError("总时间须为非负有限数")
        if any(
            not math.isfinite(t) or t <= 0
            for t in (self.plan_s, self.direct_s, self.join_s, self.screen_s, self.replay_s)
        ):
            raise ValueError("各步骤的时间须为正数")
        if self.work_limit is not None and (
            not math.isfinite(self.work_limit) or self.work_limit <= 0
        ):
            raise ValueError("确定性工作量须为正数")
        if self.workers < 1 or (self.leaf_workers is not None and self.leaf_workers < 1):
            raise ValueError("至少需要一个工作线程")
        if self.task_limit is not None and self.task_limit < 0:
            raise ValueError("任务数不能为负")
        if any(n < 2 for n in self.counts) or (self.root_count is not None and self.root_count < 2):
            raise ValueError("每次至少切成两块")
        if any(c < 0 for c in self.caps):
            raise ValueError("台数预算不能为负")

    @property
    def leaf_threads(self):
        return min(self.workers, self.leaf_workers or self.workers)

    def splits(self, q: BlockContract, depth: int):
        # 正面积铺满的两个子框面积都严格小于父框。允许把机器留在一侧，另一侧单独走线。
        if self.split_machines and q.machines < 2:
            return ()
        counts = (self.root_count,) if depth == 0 and self.root_count is not None else self.counts
        return tuple(m for m in counts if m <= q.frame.area)

    def choices_at(self, q: BlockContract, depth: int, freedom: Choices):
        limits = []
        if self.split_machines:
            limits.append(max(0, q.machines - 1))
        if depth < len(self.caps):
            limits.append(self.caps[depth])
        if freedom.cap is not None:
            limits.append(freedom.cap)
        return replace(freedom, cap=min(limits, default=None))

    def use_router(self, q, attempt: int):
        """中等及以上先原生多起点，未定时交替试另一条路线。只决定尝试顺序。"""
        if self.constructor != "auto":
            return self.constructor == "native"
        return not prefers_exact(q) and attempt % 2 == 0

    def first_is_direct(self, q):
        return q.machines <= self.direct_first


def repeated_plan(q, parts, cap):
    """尝试沿纵向平分重复产线，所有区独立。只处理可直接确定归属的输入。"""
    if q.core or q.reserves or q.target or q.quota is not None or q.boxes:
        return None
    if q.frame.h % parts or any(n % parts for _, n in q.specs):
        return None
    f = q.frame
    h = f.h // parts
    if cap is not None and q.machines // parts > cap:
        return None
    specs = tuple(Count(name, n // parts) for name, n in q.specs)
    regions = tuple(Region(Rect(f.x, f.y + i * h, f.w, h), specs) for i in range(parts))
    if any(
        sum(w.rect(q.root).intersect(r.frame) is not None for r in regions) != 1 for w in q.walls
    ):
        return None
    # 外口按同侧、同货、同速分配。已钉定的位置不会改动。
    groups = {}
    for index, p in enumerate(q.pins):
        if p.side not in ("左", "右") or p.window != f.span(p.side):
            return None
        groups.setdefault((p.side, p.io, p.item, p.rate), []).append(index)
    owners = [0] * len(q.pins)
    for indexes in groups.values():
        if len(indexes) % parts:
            return None
        for i, j in enumerate(indexes):
            owners[j] = i % parts
    try:
        return split(q, regions, (), tuple(owners))
    except ValueError:
        # 各区分得的固定矿源可能不同，按完整物料账否掉这一次构造。
        return None
