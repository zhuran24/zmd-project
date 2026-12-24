"""用上层自身的改善轨迹定搜索开销，用完成过的验证定下层耗时。"""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median
from math import ceil
from .spec import C_LEAF_MAX, DEFAULT_MAX_SLOTS, SMALL_LEAF_MACHINES, compute_true_net_free
from . import observation as obs

# 整厂冷启动的时间选择，单位秒。历史 20 台直摆成功用过约 8 秒，
# 先给布线 10 秒，给区内切分和验图再留出时间。只控制调度，不能用于剪枝。
DISTRICT_WINDOW_S = 16.0
DIRECT_WINDOW_S = 10.0


def grid_load(q):
    """估算逐格模型规模。相同配方共享候选位置，每个边口只枚举允许的格。"""
    w, h = q["框"][2:]
    roles = len(q["规格"]) + bool(q["成品箱"])
    choices = sum(1 if p["格"] is not None else p["段"][1] - p["段"][0] + 1 for p in q["过界带"])
    return w * h * (1 + roles) + choices


def cheap_layout(q):
    # 本机小题中约四千个位置对应三万多变量，单次建模不到一秒。
    # 只控制尝试顺序，不限制解空间。
    return grid_load(q) <= 4096


@dataclass
class SearchClock:
    """预算是可重试的搜索选择，不参与证明。"""

    useful: list[float] = field(default_factory=list)
    completed: list[float] = field(default_factory=list)
    denied: list[float] = field(default_factory=list)
    build_s: float = 0.0
    first_usable_s: float = 0.0

    @property
    def verification(self):
        return median(self.completed) if self.completed else None

    @property
    def useful_s(self):
        return median(self.useful) if self.useful else None

    @property
    def denial(self):
        return median(self.denied) if self.denied else None

    @property
    def watchdog(self):
        if self.verification is not None:
            return self.verification
        if self.denial is None or self.useful_s is None:
            return None
        # 快速否决只反映检查到第一个失败的时间。先保留上层在本题上确实用过的改善窗口。
        return max(self.denial, self.useful_s)

    def search_budget(self, remaining, multiplier, *, prior_useful_s=None):
        # 一次找分法至多花掉余额的一半。到达历史上半数改善所需时间的两倍后，
        # 先交给下层试一轮；较大的 Luby 项仍给慢分法更长的机会。
        limit = max(0.0, remaining / 2)
        useful = self.useful_s or prior_useful_s
        if useful:
            # 上次拿到合格分配用了多少工夫，下一轮至少给一次被打回后重启的机会。
            limit = min(limit, multiplier * max(self.watchdog or 0.0, 2 * useful,
                                                2 * self.first_usable_s + self.build_s))
        return limit

    def observe_partition(self, curve):
        self.build_s = max(self.build_s, curve.get("t_model_built", 0.0))
        if first := curve.get("t_first_usable_s"):
            self.first_usable_s = first
        points = curve.get("improvements", ())
        if not points:
            return
        # 同一空地成绩和余量缺口下才比较跨带与空间偏差。
        tail = points[-1]
        eligible = [
            p
            for p in points
            if p["max_deficit"] == tail["max_deficit"]
            and p.get("empty_score") == tail.get("empty_score")
        ]

        def loss(p):
            return p["max_starve"]

        middle = (loss(eligible[0]) + loss(tail)) / 2
        self.useful.append(next(p["t_rel"] for p in eligible if loss(p) <= middle))

    def observe_verification(self, reason, elapsed, first_denial=None):
        if reason == obs.PROVEN and first_denial is not None:
            self.denied.append(first_denial)
        if elapsed > 0 and reason in (obs.SUCCESS, "SEAM_CONFLICT"):
            self.completed.append(elapsed)


def placement_window(
    q: dict, remaining: float, machines: int, units: int, *, can_split: bool, skip: bool = False,
    district: bool = False,
) -> float:
    """小叶直接求。中等块按预计需要的小叶数留出后续切分时间。"""
    if not can_split:
        return remaining
    if skip or units > 2 * C_LEAF_MAX:
        return 0.0
    if machines <= SMALL_LEAF_MACHINES:
        return remaining
    share = 1 / max(2, ceil(units / SMALL_LEAF_MACHINES))
    # 余地越大的块越值得先试整块摆放。只用题面已有的净空，不依赖求解到一半的缺线数。
    slack = compute_true_net_free(q)
    initial = remaining * min(1 / 2, max(share, slack["net_free"] / slack["area"]))
    if district:
        return max(initial, min(DIRECT_WINDOW_S, remaining * 2 / 3))
    return initial


@dataclass(frozen=True)
class Split:
    slots: int
    optional: bool
    cap: int | None
    kind: str


def split_options(n: int, fixed_slots: int | None) -> list[Split]:
    """尝试粒度时仅限制本次提案。最后保留去掉试探上限的搜索。"""
    if fixed_slots is not None:
        return [Split(fixed_slots, False, None, "fixed")]
    if n <= SMALL_LEAF_MACHINES:
        return [Split(min(DEFAULT_MAX_SLOTS, max(2, n)), True, None, "open")]

    slots = min(DEFAULT_MAX_SLOTS, max(2, ceil(n / SMALL_LEAF_MACHINES)))
    # 预计一层能分到小叶时直接试，一层容不下时先分到中等块。
    if n > DEFAULT_MAX_SLOTS * SMALL_LEAF_MACHINES:
        fine_cap = max(2 * C_LEAF_MAX, ceil(n / slots))
    elif n <= C_LEAF_MAX:
        fine_cap = max(SMALL_LEAF_MACHINES, ceil(n / 2))
    else:
        fine_cap = max(SMALL_LEAF_MACHINES, ceil(C_LEAF_MAX / 2))
    fine = Split(slots, True, fine_cap, "fine")
    coarse_slots = min(DEFAULT_MAX_SLOTS, max(2, ceil(n / (2 * C_LEAF_MAX))))
    coarse = Split(
        coarse_slots,
        False,
        min(n - 2, max(DEFAULT_MAX_SLOTS * SMALL_LEAF_MACHINES, ceil(n / coarse_slots))),
        "coarse",
    )
    options = [fine, coarse] if n <= C_LEAF_MAX else [coarse, fine]
    if coarse_slots < slots:
        # 多开一个槽位只改变块数，仍保持每个子树能在下一层展开。
        options.append(Split(coarse_slots + 1, False, coarse.cap, "alternate"))
    options.append(Split(DEFAULT_MAX_SLOTS, True, n - 1, "open"))
    return options


def initial_partition_cap(n: int, slots: int, optional: bool) -> int:
    """单独调用上层时，大题采用能匹配该槽位设置的首个搜索粒度。"""
    if optional and n > DEFAULT_MAX_SLOTS * SMALL_LEAF_MACHINES:
        for choice in split_options(n, None):
            if choice.slots == slots and choice.optional and choice.cap is not None:
                return choice.cap
    return n - int(n > 1)


class SplitPolicy:
    """一次限时尝试只决定换哪种搜索。受限上层无解时可以转到更自由的设置。"""

    def __init__(self, n: int, fixed_slots: int | None = None, *, cap: int | None = None):
        if cap is None:
            self.options = split_options(n, fixed_slots)
        else:
            # 指定分层试验只搜这一层的范围。没有满足规模的划分不构成父块无解。
            slots = (
                fixed_slots
                if fixed_slots is not None
                else min(
                    DEFAULT_MAX_SLOTS, max(2, ceil(n / SMALL_LEAF_MACHINES), ceil(n / cap))
                )
            )
            self.options = [
                Split(slots, fixed_slots is None, min(cap, n - int(n > 1)), "bounded")
            ]
        self.current = self.options[0]
        self.clocks = {option: SearchClock() for option in self.options}
        self.trials = 0

    def search_budget(self, remaining: float, multiplier: int, *, factory=False) -> float:
        # 同样多的槽位，换了单块上限后可借用该规模的改进耗时。不能借用其他粒度的下层时间。
        prior = max(
            (
                clock.useful_s
                for option, clock in self.clocks.items()
                if option.slots == self.current.slots and clock.useful
            ),
            default=None,
        )
        estimate = self.clocks[self.current].search_budget(
            remaining, multiplier, prior_useful_s=prior
        )
        if not factory:
            return estimate
        # 根层一次最多占当前余额的四分之一。长跑靠 Luby 轮次扩窗，
        # 避免一次无首解搜索吃掉几百秒，也避免一次特别快的初解挤掉后续轮次。
        return min(remaining / 4, 2 * DISTRICT_WINDOW_S * multiplier,
                   max(DISTRICT_WINDOW_S, estimate))

    def exhaust(self):
        if len(self.options) == 1:
            return False
        self.options.remove(self.current)
        self.current = self.options[0]
        return True

    def feedback(self, reason):
        if self.current != self.options[0]:
            # 额外粒度只试一轮，连一次合法分法也没搜到时同样退回主粒度。
            self.current = self.options[0]
        elif reason == obs.EXHAUSTED and len(self.options) > 1:
            # 只有受限上层已经穷尽，才回退到不设试探上限的范围。
            alternatives = [s for s in self.options[1:] if s.kind != "open"]
            if alternatives:
                self.current = alternatives[self.trials % len(alternatives)]
                self.trials += 1


def initial_child_window(remaining: float, waves: int, *, factory=False) -> float:
    """复合层遇未决会早停。给首个真实大区一次机会，整批仍共享父级硬截止。"""
    even_share = remaining / (2 * max(1, waves))
    if not factory:
        return even_share
    return max(even_share, min(remaining / 2, DISTRICT_WINDOW_S))
