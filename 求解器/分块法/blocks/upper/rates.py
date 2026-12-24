"""枚举一个有向区间上同种货的带速。每种多重集只出现一次。

n 条非空带，每条速度在 1..limit 之间。给每条先放 1 单位，再按容量
依次填入余量，故 n 到 n*limit 的每个总量都可达。解码时不指定唯一拆法。
"""

from collections import Counter
from dataclasses import dataclass
from typing import NamedTuple

from ..catalog import RATE
from ..partition import Exchange


class Route(NamedTuple):
    src: int
    dst: int
    item: str


class Total(NamedTuple):
    count: int
    amount: int


def distributions(n: int, amount: int, limit: int = RATE, floor: int = 1):
    """非降排列消除同一组带速的置换，不删除任意两种不同的拆法。"""
    if n == 0:
        if amount == 0:
            yield ()
        return
    lowest = max(floor, amount - (n - 1) * limit)
    highest = min(limit, amount // n)
    for value in range(lowest, highest + 1):
        for rest in distributions(n - 1, amount - value, limit, value):
            yield (value, *rest)


@dataclass(frozen=True)
class Bundle:
    route: Route
    total: Total
    fixed: tuple[int, ...] | None = None

    def options(self):
        for speeds in ((self.fixed,) if self.fixed is not None else distributions(*self.total)):
            yield tuple(Exchange(*self.route, speed, n) for speed, n in Counter(speeds).items())


def all_exchanges(bundles: tuple[Bundle, ...]):
    """按需走各组的笛卡尔积。不把所有组合预先放进内存。"""
    if not bundles:
        yield ()
        return
    chosen = [None] * len(bundles)
    choices = [bundles[0].options()]
    while choices:
        i = len(choices) - 1
        selected = next(choices[i], None)
        if selected is None:
            choices.pop()
            continue
        chosen[i] = selected
        if i + 1 == len(bundles):
            yield tuple(f for group in chosen for f in group)
        else:
            choices.append(bundles[i + 1].options())
