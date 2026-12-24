"""真规则几何、219 台规格表读取、三大分层策略开关与统一子块契约校验。

坐标系约定：全局屏幕零基坐标 x in [0..W_root-1] 向右、y in [0..H_root-1] 向下；
所有矩形统一记为 [x, y, w, h]（含左上角与宽、高）。
本模块只依赖 Python 标准库与 `规格清单/规格表.json`，不导入任何历史旧目录。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import groupby
from dataclasses import dataclass, replace
from enum import Enum
import json
import math
from pathlib import Path
from typing import Any, Iterable

SPEC_TABLE_PATH = Path(__file__).resolve().parents[1] / "规格清单" / "规格表.json"
CATALOG: dict[str, Any] = json.loads(SPEC_TABLE_PATH.read_text(encoding="utf-8"))

RATE_UNIT: int = int(CATALOG["速率单位"])
TARGETS: dict[str, int] = {k: int(v) for k, v in CATALOG["目标"].items()}
PRODUCTS: tuple[str, ...] = ("高容谷地电池", "精选荞愈胶囊")
ORES: tuple[str, ...] = ("蓝铁矿", "源矿")
TOTAL_ORE_DEMAND: dict[str, int] = {"蓝铁矿": 34, "源矿": 18}

WALL_PORT_PER_SIDE: int = 23
WALL_PORT_TOTAL: int = 46
CORE_OUTLET_TOTAL: int = 6
CORE_INLET_TOTAL: int = 14
CORE_OUTLET_OFFSETS: tuple[int, ...] = (1, 4, 7)
CORE_INLET_OFFSETS: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7)
BOX_MAX_INLETS: int = 3
MAX_DEDICATED_BOXES: int = 6

# Stage A 实测标定叶规模上限与零魔数后缀池化单调生存净余格阶梯（下标 0..16 对应块内制造台数）：
# n<=6 -> 0, n=7 -> 104, n=8..13 -> 113, n=14..16 -> 138。只作历史参考，直摆、切分和递归窗口独立选择。
DEFAULT_MAX_SLOTS = 8
C_LEAF_MAX: int = 16
F_MIN_HONEST: tuple[int, ...] = (
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    104,
    113,
    113,
    113,
    113,
    113,
    113,
    138,
    138,
    138,
)

SMALL_LEAF_MACHINES = max(i for i, value in enumerate(F_MIN_HONEST) if value == 0)

SIDES: tuple[str, ...] = ("上", "右", "下", "左")
OPPOSITE_SIDE: dict[str, str] = {"上": "下", "下": "上", "左": "右", "右": "左"}
STEP_DELTA: dict[str, tuple[int, int]] = {
    "上": (0, -1),
    "右": (1, 0),
    "下": (0, 1),
    "左": (-1, 0),
}

SIZES3: tuple[tuple[int, int], ...] = ((3, 3), (5, 5), (6, 4))
UNIT_SIZES: dict[str, tuple[int, int]] = {
    "协议储存箱": (3, 3),
    "粉碎机": (3, 3),
    "精炼炉": (3, 3),
    "塑形机": (3, 3),
    "配件机": (3, 3),
    "种植机": (5, 5),
    "采种机": (5, 5),
    "研磨机": (6, 4),
    "封装机": (6, 4),
    "灌装机": (6, 4),
    "协议核心": (9, 9),
    "供电桩": (2, 2),
    "仓库取货口": (3, 1),
    "传送带": (1, 1),
    "桥接器": (1, 1),
    "分流器": (1, 1),
    "汇流器": (1, 1),
    "物品准入口": (1, 1),
}

SPECS: dict[str, dict[str, Any]] = {row["编号"]: row for row in CATALOG["制造规格"]}
SHAPE_INDEX: dict[str, int] = {
    name: SIZES3.index(UNIT_SIZES[row["机型"]]) for name, row in SPECS.items()
}
ITEMS: tuple[str, ...] = tuple(
    sorted(
        {
            item
            for row in SPECS.values()
            for io_key in ("进货", "出货")
            for item, _, _ in row[io_key]
        }
    )
)

POWER_MODES: tuple[str, ...] = (
    "self_contained",
    "fixed_shared",
    "relaxed_ignore",
    "relaxed_shared_pool",
)
DIRECT_MODES: tuple[str, ...] = ("both", "out_only", "none")


class StoragePolicy(str, Enum):
    FREE_0_TO_6 = "FREE_0_TO_6"
    TWO_BOXES = "TWO_BOXES"
    CORE_DIRECT_0 = "CORE_DIRECT_0"


class WallPolicy(str, Enum):
    FREE_47_GAP_FREE_ORE = "FREE_47_GAP_FREE_ORE"
    FIXED_SPEC = "FIXED_SPEC"


class PowerPolicy(str, Enum):
    SHARED_RELAXED_CUT = "SHARED_RELAXED_CUT"
    UPPER_COORDINATED_POLE = "UPPER_COORDINATED_POLE"
    SELF_CONTAINED = "SELF_CONTAINED"

    def subblock_power_mode(self) -> str:
        return {
            PowerPolicy.SHARED_RELAXED_CUT: "relaxed_shared_pool",
            PowerPolicy.UPPER_COORDINATED_POLE: "fixed_shared",
            PowerPolicy.SELF_CONTAINED: "self_contained",
        }[self]


class InterfacePolicy(str, Enum):
    PARALLEL_POOL_JOIN = "PARALLEL_POOL_JOIN"
    UPPER_PINNED = "UPPER_PINNED"
    CORRIDOR_BUFFER = "CORRIDOR_BUFFER"


@dataclass(frozen=True)
class FacilityPolicy:
    storage_policy: str = StoragePolicy.FREE_0_TO_6.value
    wall_policy: str = WallPolicy.FREE_47_GAP_FREE_ORE.value
    half_leaf_three_way: bool = True
    allow_product_merge: bool = True

    def __post_init__(self) -> None:
        sp = (
            self.storage_policy.value
            if isinstance(self.storage_policy, StoragePolicy)
            else str(self.storage_policy)
        )
        wp = (
            self.wall_policy.value
            if isinstance(self.wall_policy, WallPolicy)
            else str(self.wall_policy)
        )
        if sp not in {e.value for e in StoragePolicy}:
            raise ValueError(f"非法 storage_policy: {self.storage_policy}")
        if wp not in {e.value for e in WallPolicy}:
            raise ValueError(f"非法 wall_policy: {self.wall_policy}")
        object.__setattr__(self, "storage_policy", sp)
        object.__setattr__(self, "wall_policy", wp)
        object.__setattr__(self, "half_leaf_three_way", bool(self.half_leaf_three_way))
        object.__setattr__(self, "allow_product_merge", bool(self.allow_product_merge))

    def restricted_by(self, rules: dict[str, Any]) -> FacilityPolicy:
        """上层可关闭可选接法。子题或重试已明确关闭的接法不能由默认配置重新启用。"""
        return replace(
            self,
            allow_product_merge=self.allow_product_merge
            and rules.get("allow_product_merge", True),
            half_leaf_three_way=self.half_leaf_three_way
            and rules.get("half_leaf_three_way", True),
        )


@dataclass(frozen=True)
class WallGapLayout:
    """左+底墙 139 格摆满 46 个 1x3/3x1 取货口后唯一 1 格空隙的几何排布。"""

    index: int
    gap_cell: tuple[int, int]
    corner_owner: str  # "none" | "左" | "下"
    distance_from_corner: int
    h_penalty: int  # 《求解约束.txt》内带缺口 h：角端 0/69 为 9，次角 3/66 为 2，其余中段为 0
    left_starts: tuple[int, ...]
    bottom_starts: tuple[int, ...]
    allowed_left_cuts: tuple[int, ...]
    allowed_bottom_cuts: tuple[int, ...]


def _h_penalty_for_distance(d: int, side_len: int = 70) -> int:
    if d in (0, side_len - 1):
        return 9
    if d in (3, side_len - 4):
        return 2
    return 0


def allowed_wall_cuts(starts: Iterable[int], span: int = 70) -> tuple[int, ...]:
    """给定一面墙上的取货口起点集合，返回不切穿任何 3 格取货口的全部合法切点坐标 [0..span]。"""
    st = tuple(starts)
    return tuple(v for v in range(span + 1) if not any(t < v < t + 3 for t in st))


def enumerate_wall_gap_layouts(
    root_size: tuple[int, int] = (70, 70),
) -> tuple[WallGapLayout, ...]:
    """精确枚举 70x70 左墙+底墙 46 个取货口的全部 47 种合法 1 格空隙排布。

    - index = 0：空隙在左下角 (0, 69)（亦即旧规格固定排布 FIXED_SPEC）；
    - index = 1..23：左下角 (0, 69) 被左墙底口 (0, 67..69) 占用，空隙在左墙 (0, 3*k)，k=0..22；
    - index = 24..46：左下角 (0, 69) 被底墙左口 (0..2, 69) 占用，空隙在底墙 (3*k, 69)，k=1..23。
    """
    w_root, h_root = root_size
    if (w_root, h_root) != (70, 70):
        raise ValueError("46 口 47 种空隙枚举仅定义在 70x70 全厂根框上")
    layouts: list[WallGapLayout] = []

    # 0) 空隙位于左下角 (0, 69)
    left0 = tuple(3 * i for i in range(23))
    bot0 = tuple(1 + 3 * i for i in range(23))
    layouts.append(
        WallGapLayout(
            index=0,
            gap_cell=(0, 69),
            corner_owner="none",
            distance_from_corner=0,
            h_penalty=_h_penalty_for_distance(0),
            left_starts=left0,
            bottom_starts=bot0,
            allowed_left_cuts=allowed_wall_cuts(left0, 70),
            allowed_bottom_cuts=allowed_wall_cuts(bot0, 70),
        )
    )

    # 1..23) 左下角归左墙口，空隙在左墙 y = 3*k (k = 0..22)
    for k in range(23):
        left_k = tuple(3 * i for i in range(k)) + tuple(
            3 * k + 1 + 3 * i for i in range(23 - k)
        )
        d = 69 - 3 * k
        layouts.append(
            WallGapLayout(
                index=len(layouts),
                gap_cell=(0, 3 * k),
                corner_owner="左",
                distance_from_corner=d,
                h_penalty=_h_penalty_for_distance(d),
                left_starts=left_k,
                bottom_starts=bot0,
                allowed_left_cuts=allowed_wall_cuts(left_k, 70),
                allowed_bottom_cuts=allowed_wall_cuts(bot0, 70),
            )
        )

    # 24..46) 左下角归底墙口，空隙在底墙 x = 3*k (k = 1..23)
    for k in range(1, 24):
        bot_k = tuple(3 * i for i in range(k)) + tuple(
            3 * k + 1 + 3 * i for i in range(23 - k)
        )
        d = 3 * k
        layouts.append(
            WallGapLayout(
                index=len(layouts),
                gap_cell=(3 * k, 69),
                corner_owner="下",
                distance_from_corner=d,
                h_penalty=_h_penalty_for_distance(d),
                left_starts=left0,
                bottom_starts=bot_k,
                allowed_left_cuts=allowed_wall_cuts(left0, 70),
                allowed_bottom_cuts=allowed_wall_cuts(bot_k, 70),
            )
        )

    assert len(layouts) == 47
    return tuple(layouts)


WALL_GAP_LAYOUTS: tuple[WallGapLayout, ...] = enumerate_wall_gap_layouts()


def enumerate_ore_splits(wall_policy: str | WallPolicy = WallPolicy.FREE_47_GAP_FREE_ORE) -> list[dict[str, dict[str, int]]]:
    """枚举核心 6 口与墙边 46 口之间的合法总矿种配比（合计恒为 34 蓝铁矿 + 18 源矿）。"""
    wp = wall_policy.value if isinstance(wall_policy, WallPolicy) else str(wall_policy)
    c_values = [6] if wp == WallPolicy.FIXED_SPEC.value else list(range(CORE_OUTLET_TOTAL + 1))
    out: list[dict[str, dict[str, int]]] = []
    for c_src in c_values:
        c_iron = CORE_OUTLET_TOTAL - c_src
        w_src = TOTAL_ORE_DEMAND["源矿"] - c_src
        w_iron = TOTAL_ORE_DEMAND["蓝铁矿"] - c_iron
        out.append(
            {
                "核心": {"源矿": c_src, "蓝铁矿": c_iron},
                "墙口": {"源矿": w_src, "蓝铁矿": w_iron},
            }
        )
    return out


def spec_loads(rows: Iterable[Any]) -> list[tuple[str, int]]:
    """展开规格表进/出货三元组 `[物品, 总速, [各口带速...]]` 为 `[(物品, 单带速), ...]`。"""
    return [( str(item), int(rate) ) for item, _, rates in rows for rate in rates]


def spec_io_variants(
    spec_name: str, *, half_leaf_three_way: bool = True
) -> list[tuple[list[tuple[str, int]], list[tuple[str, int]]]]:
    """返回单台制造规格允许的 `(进货口列表, 出货口列表)` 变体。

    - 所有规格均支持 `规格表.json` 中的基准端口列表；
    - `砂叶半圈种植` / `荞花半圈种植` 额外支持种植机双取货口直出 `[(植物, 10), (植物, 10)]`（0 分流器）；
    - 当 `half_leaf_three_way=True` 时，`砂叶半载粉碎` 额外支持 3 取货口均分 `[("砂叶粉末", 10)] * 3`。
    """
    row = SPECS[spec_name]
    ins = spec_loads(row["进货"])
    outs = spec_loads(row["出货"])
    variants = [(ins, outs)]
    if "半圈种植" in spec_name:
        plant = outs[0][0]
        dual = [(plant, 10), (plant, 10)]
        if dual != outs:
            variants.append((ins, dual))
    elif half_leaf_three_way and spec_name == "砂叶半载粉碎":
        triple = [("砂叶粉末", 10), ("砂叶粉末", 10), ("砂叶粉末", 10)]
        if triple != outs:
            variants.append((ins, triple))
    return variants


def junction_review(q: dict[str, Any]) -> dict[str, list[tuple[int, ...]]]:
    """查找紧凑接法不能覆盖的分汇选择。新题补证和历史证明共用此判断。

    先计入机器、箱、核心和边界的全部端口，再逐物料看两侧的路数。
    单路进出可直接走线，单路与两路间只需原有的一个分/汇器。
    多路对多路即使带速完全相抵也可能需要合并后再分开。
    """
    sources: dict[str, list[int]] = {}
    sinks: dict[str, list[int]] = {}
    half = RATE_UNIT // 2
    flexible = set()
    three = q["边界规则"].get("half_leaf_three_way", False)
    for name, count in q["规格"].items():
        if not count:
            continue
        variants = spec_io_variants(name, half_leaf_three_way=three)
        ins, outs = variants[0]
        for endpoint, lanes in ((sources, outs), (sinks, ins)):
            for item, rate in lanes:
                endpoint.setdefault(item, []).extend([rate] * count)
        if len(variants) > 1:
            flexible.update(item for item, _ in outs)
    for p in q["过界带"]:
        endpoint = sources if p["向"] == "进" else sinks
        endpoint.setdefault(p["货"], []).append(p["速"])
    for box in q["成品箱"]:
        for item, rate in box["带"]:
            sinks.setdefault(item, []).append(rate)
    core = q.get("核心") or {}
    for item, rate in parse_core_sinks(core.get("收货", [])):
        sinks.setdefault(item, []).append(rate)
    for _, item, n in parse_core_ores(core.get("出矿", [])):
        sources.setdefault(item, []).extend([RATE_UNIT] * n)
    for item, n in (extract_wall_ore_quota(q) or Counter(
        wp["矿"] for wp in q.get("墙口", ()) if wp.get("矿")
    )).items():
        sources.setdefault(item, []).extend([RATE_UNIT] * n)

    options = {}
    merge = q["边界规则"].get("allow_product_merge", False)
    for item, inputs in sources.items():
        outputs = sinks.get(item, ())
        a, b = len(inputs), len(outputs)
        if not a or not b or (min(a, b) == 1 and max(a, b) <= 2):
            continue
        if item not in PRODUCTS:
            if half in inputs or half in outputs or item in flexible:
                options[item] = [(half, half)]
            continue
        if not merge and b <= a:
            # 禁止合流且支路数不增加，就不能再分支。
            continue
        groups = _grouped_lanes({item: outputs})
        if merge:
            groups += _grouped_lanes({item: inputs})
        if groups:
            options[item] = sorted({rates for _, rates in groups})
    return options


def product_merger_inputs(q: dict[str, Any]) -> list[tuple[str, tuple[int, ...]]]:
    """由本块自产、外部传入的成品带速列出二入和三入汇流器。"""
    sources: dict[str, list[int]] = {item: [] for item in PRODUCTS}
    for sp, n in q["规格"].items():
        for item, rate in spec_loads(SPECS[sp]["出货"]):
            if item in sources:
                sources[item].extend([rate] * n)
    for pin in q.get("过界带", []):
        if pin["向"] == "进" and pin["货"] in sources:
            sources[pin["货"]].append(pin["速"])
    return _grouped_lanes(sources)


def _grouped_lanes(sources):
    choices = []
    for item, rates in sources.items():
        if len(rates) < 2:
            continue
        states = {()}
        for rate in rates:
            for prev in tuple(states):
                if sum(prev) + rate > RATE_UNIT:
                    continue
                if len(prev) < 3:
                    states.add(tuple(sorted((*prev, rate))))
                for idx, old in enumerate(prev):
                    states.add(tuple(sorted((*prev[:idx], old + rate, *prev[idx + 1 :]))))
        choices.extend((item, row) for row in sorted(states) if len(row) >= 2)
    return choices


def enumerate_product_lanes(allow_product_merge: bool = False) -> dict[str, list[tuple[int, ...]]]:
    """枚举每种成品在到达协议核心或协议储存箱前允许的成品慢带速率划分（升序元组）。

    - `allow_product_merge=False`：原厂 6 条直达成品带（电池 `(4, 4, 4)`，胶囊 `(3, 4, 4)`）；
    - `allow_product_merge=True`：允许同品种成品慢带先经 `1x1` 汇流器合流（单带上限 `<= 20`，
      因电池总速 `12 <= 20`、胶囊总速 `11 <= 20`，任意子集合流均不超端口速率上限）。
    """
    raw: dict[str, tuple[int, ...]] = {
        "高容谷地电池": (4, 4, 4),
        "精选荞愈胶囊": (3, 4, 4),
    }
    if not allow_product_merge:
        return {k: [v] for k, v in raw.items()}

    def set_partitions(nums: tuple[int, ...]) -> list[tuple[int, ...]]:
        seen: set[tuple[int, ...]] = set()

        def rec(idx: int, groups: list[int]) -> None:
            if idx == len(nums):
                cand = tuple(sorted(groups))
                if all(g <= RATE_UNIT for g in cand):
                    seen.add(cand)
                return
            val = nums[idx]
            for i in range(len(groups)):
                if groups[i] + val <= RATE_UNIT:
                    groups[i] += val
                    rec(idx + 1, groups)
                    groups[i] -= val
            groups.append(val)
            rec(idx + 1, groups)
            groups.pop()

        rec(0, [])
        return sorted(seen, key=lambda t: (len(t), t))

    return {item: set_partitions(lanes) for item, lanes in raw.items()}


def enumerate_storage_allocations(
    policy: FacilityPolicy | None = None,
) -> list[dict[str, Any]]:
    """枚举满足 `FacilityPolicy`（单箱单成品专收 `1..3` 口 + 核心 `<=14` 口）的全部成品收口方案。

    每项返回 `{"成品箱": [{"品": item, "带": [(item, r), ...]}, ...], "核心收货": [{"货": item, "速": r, "数": n}, ...]}`。
    """
    pol = policy or FacilityPolicy()
    lane_options = enumerate_product_lanes(pol.allow_product_merge)

    def per_product_splits(
        item: str, lanes: tuple[int, ...]
    ) -> list[tuple[tuple[tuple[int, ...], ...], tuple[int, ...]]]:
        """把 `lanes` 分给若干座单品箱（每箱 1..3 条）与核心存货口，去重同构分配。"""
        results: set[tuple[tuple[tuple[int, ...], ...], tuple[int, ...]]] = set()

        def rec(idx: int, boxes: list[list[int]], core: list[int]) -> None:
            if idx == len(lanes):
                norm_boxes = tuple(sorted(tuple(sorted(b)) for b in boxes))
                norm_core = tuple(sorted(core))
                results.add((norm_boxes, norm_core))
                return
            r = lanes[idx]
            # 放入核心
            core.append(r)
            rec(idx + 1, boxes, core)
            core.pop()
            # 放入已有未满 3 口的同品箱
            tried: set[tuple[int, ...]] = set()
            for b in boxes:
                sig = tuple(sorted(b))
                if len(b) < BOX_MAX_INLETS and sig not in tried:
                    tried.add(sig)
                    b.append(r)
                    rec(idx + 1, boxes, core)
                    b.pop()
            # 新开一座单品箱
            if len(boxes) < MAX_DEDICATED_BOXES:
                boxes.append([r])
                rec(idx + 1, boxes, core)
                boxes.pop()

        rec(0, [], [])
        return sorted(results)

    bat_choices = [
        split
        for lanes in lane_options["高容谷地电池"]
        for split in per_product_splits("高容谷地电池", lanes)
    ]
    cap_choices = [
        split
        for lanes in lane_options["精选荞愈胶囊"]
        for split in per_product_splits("精选荞愈胶囊", lanes)
    ]

    allocations: list[dict[str, Any]] = []
    seen_keys: set[Any] = set()
    for b_boxes, b_core in bat_choices:
        for c_boxes, c_core in cap_choices:
            total_boxes = len(b_boxes) + len(c_boxes)
            total_core = len(b_core) + len(c_core)
            if total_boxes > MAX_DEDICATED_BOXES or total_core > CORE_INLET_TOTAL:
                continue
            if pol.storage_policy == StoragePolicy.CORE_DIRECT_0.value and total_boxes != 0:
                continue
            if pol.storage_policy == StoragePolicy.TWO_BOXES.value and not (
                len(b_boxes) == 1 and len(c_boxes) == 1 and total_core == 0
            ):
                continue
            key = (b_boxes, c_boxes, b_core, c_core)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            boxes_out = [
                {"品": "高容谷地电池", "带": [("高容谷地电池", r) for r in box]}
                for box in b_boxes
            ] + [
                {"品": "精选荞愈胶囊", "带": [("精选荞愈胶囊", r) for r in box]}
                for box in c_boxes
            ]
            core_counter = Counter(
                [("高容谷地电池", r) for r in b_core]
                + [("精选荞愈胶囊", r) for r in c_core]
            )
            core_sinks = [
                {"货": it, "速": r, "数": cnt}
                for (it, r), cnt in sorted(core_counter.items())
            ]
            allocations.append({"成品箱": boxes_out, "核心收货": core_sinks})
    return allocations


def rects_overlap(a: Iterable[int], b: Iterable[int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def rect_inside(inner: Iterable[int], outer: Iterable[int]) -> bool:
    ix, iy, iw, ih = inner
    ox, oy, ow, oh = outer
    return ox <= ix and oy <= iy and ix + iw <= ox + ow and iy + ih <= oy + oh


def step_cell(cell: tuple[int, int], side: str) -> tuple[int, int]:
    dx, dy = STEP_DELTA[side]
    return (cell[0] + dx, cell[1] + dy)


def boundary_cell(frame: Iterable[int], side: str, coord: int) -> tuple[int, int]:
    """给定框 `[x0, y0, w, h]`、边 `side` 与沿该边的**全局坐标** `coord`，返回框内边界格 `(gx, gy)`。"""
    x0, y0, w, h = frame
    if side == "上":
        return (coord, y0)
    if side == "下":
        return (coord, y0 + h - 1)
    if side == "左":
        return (x0, coord)
    if side == "右":
        return (x0 + w - 1, coord)
    raise ValueError(f"未知方向: {side}")


def wall_port_rect(
    wall: dict[str, Any], root_size: tuple[int, int] = (70, 70)
) -> list[int]:
    """返回墙口 `{"边": "左"|"下", "起": pos, "矿": ore}` 的全局占格矩形 `[x, y, w, h]`。"""
    side = wall["边"]
    pos = int(wall["起"])
    _, h_root = root_size
    if side == "左":
        return [0, pos, 1, 3]
    if side == "下":
        return [pos, h_root - 1, 3, 1]
    raise ValueError(f"仓库取货口只允许在左或下边界: {side}")


def wall_port_front_cell(
    wall: dict[str, Any], root_size: tuple[int, int] = (70, 70)
) -> tuple[int, int]:
    """返回墙口唯一取货口正对的基地内部邻格全局坐标 `(gx, gy)`。"""
    side = wall["边"]
    pos = int(wall["起"])
    _, h_root = root_size
    if side == "左":
        return (1, pos + 1)
    if side == "下":
        return (pos + 1, h_root - 2)
    raise ValueError(f"仓库取货口只允许在左或下边界: {side}")


def core_port_cells(
    core_top_left: Iterable[int], axis: str
) -> dict[str, list[tuple[str, int, tuple[int, int], tuple[int, int]]]]:
    """返回 `9x9` 协议核心的全部 20 个端口：

    - `"出矿"`：6 项 `(side, offset, core_cell, outside_neighbor_cell)`（偏移 1, 4, 7）；
    - `"收货"`：14 项 `(side, offset, core_cell, outside_neighbor_cell)`（偏移 1..7）。
    """
    cx, cy = map(int, core_top_left)
    if axis not in ("上下", "左右"):
        raise ValueError(f"非法核心取货轴: {axis}")
    out_sides = ("上", "下") if axis == "上下" else ("左", "右")
    rect = (cx, cy, 9, 9)
    outlets: list[tuple[str, int, tuple[int, int], tuple[int, int]]] = []
    inlets: list[tuple[str, int, tuple[int, int], tuple[int, int]]] = []
    for side in SIDES:
        is_out = side in out_sides
        offsets = CORE_OUTLET_OFFSETS if is_out else CORE_INLET_OFFSETS
        for off in offsets:
            coord = (cx + off) if side in ("上", "下") else (cy + off)
            c_cell = boundary_cell(rect, side, coord)
            n_cell = step_cell(c_cell, side)
            (outlets if is_out else inlets).append((side, off, c_cell, n_cell))
    return {"出矿": outlets, "收货": inlets}


def parse_core_ores(rows: Iterable[Any]) -> list[tuple[str | None, str, int]]:
    """统一解析核心 `"出矿"` 列表为 `[(optional_side, ore_name, port_count), ...]`。

    兼容 `{"矿": ore, "数": n, "边": ...}`、`{"货": ore, "速": 20}`、`(ore, n_or_rate20)` 及单字符串 `ore`。
    """
    parsed: list[tuple[str | None, str, int]] = []
    for r in rows:
        if isinstance(r, str):
            parsed.append((None, r, 1))
        elif isinstance(r, dict):
            ore = str(r["矿"] if "矿" in r else r["货"])
            cnt = int(r.get("数", 1))
            parsed.append((r.get("边"), ore, cnt))
        elif isinstance(r, (list, tuple)) and len(r) == 2:
            val = int(r[1])
            cnt = 1 if val == RATE_UNIT else val
            parsed.append((None, str(r[0]), cnt))
        elif isinstance(r, (list, tuple)) and len(r) == 3:
            val = int(r[2])
            cnt = 1 if val == RATE_UNIT else val
            parsed.append((str(r[0]) if r[0] else None, str(r[1]), cnt))
        else:
            raise ValueError(f"无法解析核心出矿项: {r}")
    return parsed


def parse_core_sinks(rows: Iterable[Any]) -> list[tuple[str, int]]:
    """统一解析核心 `"收货"` 列表为逐端口 `[(item, rate), ...]`。"""
    parsed: list[tuple[str, int]] = []
    for r in rows:
        if isinstance(r, dict):
            item, rate, num = str(r["货"]), int(r["速"]), int(r.get("数", 1))
            if num < 1:
                raise ValueError(f"核心收货条数必须 >= 1: {r}")
            parsed.extend((item, rate) for _ in range(num))
        elif isinstance(r, (list, tuple)) and len(r) == 2:
            parsed.append((str(r[0]), int(r[1])))
        elif isinstance(r, (list, tuple)) and len(r) == 3:
            item, rate, num = str(r[0]), int(r[1]), int(r[2])
            if num < 1:
                raise ValueError(f"核心收货条数必须 >= 1: {r}")
            parsed.extend((item, rate) for _ in range(num))
        else:
            raise ValueError(f"无法解析核心收货项: {r}")
    return parsed


def empty_rect_score(rect: Iterable[int]) -> tuple[int, int]:
    """返回空矩形 `[x, y, W, H]` 的字典序评价指标 `(area, short_side)`。"""
    _, _, rw, rh = map(int, rect)
    return (rw * rh, min(rw, rh))


def can_prune_empty_rect_branch(
    area_ub: int, max_short_side_at_ub: int, best_score: tuple[int, int]
) -> bool:
    """《分层求解思考.txt》第一节第 4 条：仅当面积上限严格小于 L，或面积上限等于 L 且最大短边 <= b* 时方可剪枝。"""
    best_area, best_short = best_score
    if best_area <= 0:
        return False
    return area_ub < best_area or (
        area_ub == best_area and max_short_side_at_ub <= best_short
    )


def empty_rect_valid(
    rect: Iterable[int],
    root_size: tuple[int, int] = (70, 70),
    *,
    has_full_walls: bool | None = None,
    wall_ports: Iterable[dict[str, Any]] | None = None,
    core: dict[str, Any] | None = None,
) -> bool:
    """判定全局空矩形 `[x, y, W, H]` 是否符合真规则与 46 墙口几何硬推论。

    - 真规则：`W >= 6, H >= 6`，完全在 `[0..W_root) x [0..H_root)` 内，允许紧贴上墙 `y=0` 与右墙 `x+W=W_root`；
    - 46 墙口真推论（`has_full_walls=True`，70x70 默认启用）：`left >= 2`、`bottom <= H_root - 2`（68），
      且不含左下内角格 `(2, H_root - 3)`（即 70x70 屏幕坐标 `(2, 67)`，对应左下原点 `(2, 2)`）。
    """
    vals = list(rect)
    if len(vals) != 4 or not all(isinstance(v, int) for v in vals):
        return False
    rx, ry, rw, rh = vals
    w_root, h_root = root_size
    if rw < 6 or rh < 6:
        return False
    if rx < 0 or ry < 0 or rx + rw > w_root or ry + rh > h_root:
        return False
    full_walls = (w_root, h_root) == (70, 70) if has_full_walls is None else has_full_walls
    if full_walls:
        if rx < 2 or ry + rh > h_root - 2:
            return False
        # 不含左下内角格 (2, h_root - 3) = (2, 67)
        if rx <= 2 < rx + rw and ry <= h_root - 3 < ry + rh:
            return False
    if wall_ports is not None:
        for wp in wall_ports:
            if rects_overlap(vals, wall_port_rect(wp, root_size)):
                return False
            fx, fy = wall_port_front_cell(wp, root_size)
            if rx <= fx < rx + rw and ry <= fy < ry + rh:
                return False
    if core is not None:
        cx, cy = map(int, core["左上"])
        if rects_overlap(vals, (cx, cy, 9, 9)):
            return False
    return True


def clip_empty_rect(
    empty_rects: Iterable[int] | Iterable[Iterable[int]] | None,
    block_frame: Iterable[int],
) -> list[list[int]]:
    """将全局空矩形 `[rx, ry, rw, rh]`（或矩形列表）与子块框 `[x0, y0, w, h]` 求交，支持空矩形跨分界线。"""
    if not empty_rects:
        return []
    raw_list = list(empty_rects)
    if not raw_list:
        return []
    if isinstance(raw_list[0], int):
        rects = [raw_list]  # type: ignore[list-item]
    else:
        rects = [list(r) for r in raw_list]  # type: ignore[arg-type]

    x0, y0, w, h = map(int, block_frame)
    bx1, by1 = x0 + w, y0 + h
    clipped: list[list[int]] = []
    for r in rects:
        if len(r) == 2:
            raise ValueError(
                f"未定位的尺寸型空地 {r} 须先由根层确定全局坐标 [x, y, w, h] 后方可裁剪"
            )
        rx, ry, rw, rh = map(int, r)
        ix0, iy0 = max(rx, x0), max(ry, y0)
        ix1, iy1 = min(rx + rw, bx1), min(ry + rh, by1)
        if ix0 < ix1 and iy0 < iy1:
            clipped.append([ix0, iy0, ix1 - ix0, iy1 - iy0])
    return clipped


def core_bound_valid(q: dict[str, Any]) -> bool:
    """核验 `9x9` 协议核心在全局 `70x70` 与当前子块 `框` 内的真规则可行性。

    精确支持：
    1. 存货边紧贴基地上墙 `Y=0`（当 `取货轴 == "左右"`）或右墙 `X=61`（当 `取货轴 == "上下"`），
       另一条存货边仍保留 7 个存货口；
    2. 核心面紧贴子块内部分界线（`gap == 0` 且非基地外墙）：在 `direct_mode in ("both", "out_only")`
       下计入跨分界线直接出矿口（`direct_mode == "both"` 下亦计入跨分界线直接收货口）；
    3. 核心靠近左/底墙口时的窄走廊流量守恒界（`《求解约束.txt》核心离带`：m + 3*delta <= e * w，
       精确放行 `X=2`（m=2, delta=0, e=2）、`X=3`（delta=0, e=2）、`X>=4` 及底墙对称位置）。
    """
    core = q.get("核心")
    if not core:
        return True
    if core.get("左上") is None:
        sinks_u = parse_core_sinks(core.get("收货", []))
        if len(sinks_u) > CORE_INLET_TOTAL:
            return False
        ore_reqs_u = parse_core_ores(core.get("出矿", []))
        tot_ores_u = sum(n for _, _, n in ore_reqs_u)
        if tot_ores_u > CORE_OUTLET_TOTAL or any(
            n < 1 or ore not in ORES for _, ore, n in ore_reqs_u
        ):
            return False
        ax_u = core.get("取货轴")
        if ax_u is not None and ax_u not in ("上下", "左右"):
            return False
        return True
    w_root, h_root = map(int, q.get("根框", [70, 70]))
    x0, y0, w, h = map(int, q["框"])
    cx, cy = map(int, core["左上"])
    axis = core["取货轴"]
    if axis not in ("上下", "左右"):
        return False
    if not rect_inside((cx, cy, 9, 9), (x0, y0, w, h)):
        return False
    if not rect_inside((cx, cy, 9, 9), (0, 0, w_root, h_root)):
        return False

    direct_mode = q.get("边界规则", {}).get("direct_mode", "both")
    forbid_mouths = {
        (int(gx), int(gy), str(sd))
        for gx, gy, sd in q.get("边界规则", {}).get("forbid_mouth_cells", [])
    }

    wall_rects = [wall_port_rect(wp, (w_root, h_root)) for wp in q.get("墙口", [])]
    empty_rects = [list(map(int, r)) for r in q.get("空地", []) if len(r) == 4]
    fixed_obstacles = wall_rects + empty_rects
    for obs in fixed_obstacles:
        if rects_overlap((cx, cy, 9, 9), obs):
            return False

    def cell_blocked(pt: tuple[int, int]) -> bool:
        px, py = pt
        if not (0 <= px < w_root and 0 <= py < h_root):
            return True
        return any(
            ox <= px < ox + ow and oy <= py < oy + oh
            for ox, oy, ow, oh in fixed_obstacles
        )

    ports = core_port_cells((cx, cy), axis)
    out_sides = ("上", "下") if axis == "上下" else ("左", "右")
    in_sides = ("左", "右") if axis == "上下" else ("上", "下")

    gaps = {
        "上": cy - y0,
        "右": (x0 + w) - (cx + 9),
        "下": (y0 + h) - (cy + 9),
        "左": cx - x0,
    }
    touches_root = {
        "上": cy == 0,
        "右": cx + 9 == w_root,
        "下": cy + 9 == h_root,
        "左": cx == 0,
    }

    # 1) 校验存货口可用容量 >= 核心收货总条数
    sinks = parse_core_sinks(core.get("收货", []))
    if len(sinks) > CORE_INLET_TOTAL:
        return False

    cross_in_on_side: dict[str, list[tuple[int, int]]] = {s: [] for s in SIDES}
    cross_out_on_side: dict[str, list[tuple[str, int, int]]] = {s: [] for s in SIDES}
    for pin in q.get("过界带", []):
        sd = pin["边"]
        lo, hi = map(int, pin["段"])
        if pin.get("格") is not None:
            lo = hi = int(pin["格"])
        if pin["向"] == "进":
            cross_in_on_side[sd].append((lo, hi))
        else:
            cross_out_on_side[sd].append(( str(pin["货"]), lo, hi ))

    usable_inlets = 0
    for side in in_sides:
        if touches_root[side]:
            continue
        side_inlets = [
            (off, c_cell, n_cell)
            for sd, off, c_cell, n_cell in ports["收货"]
            if sd == side and (*c_cell, side) not in forbid_mouths
        ]
        if gaps[side] == 0:
            if direct_mode == "both":
                # 最大可匹配到跨界进带区间内的核心存货口数
                cand_coords = [
                    c_cell[0] if side in ("上", "下") else c_cell[1]
                    for _, c_cell, _ in side_inlets
                ]
                usable_inlets += _max_interval_matching(
                    cand_coords, cross_in_on_side[side]
                )
        else:
            usable_inlets += sum(
                1 for _, _, n_cell in side_inlets if not cell_blocked(n_cell)
            )
    if len(sinks) > usable_inlets:
        return False

    # 2) 解析核心出矿需求并枚举合法平行边分配（"上"/"下" 或 "左"/"右" 各 <= 3 口）
    ore_reqs = parse_core_ores(core.get("出矿", []))
    total_ore_ports = sum(n for _, _, n in ore_reqs)
    if total_ore_ports > CORE_OUTLET_TOTAL or any(
        n < 1 or ore not in ORES for _, ore, n in ore_reqs
    ):
        return False
    if any(sd is not None and sd not in out_sides for sd, _, _ in ore_reqs):
        return False

    # 每个取货边可用物理取货口坐标集合
    usable_out_coords: dict[str, list[int]] = {}
    for side in out_sides:
        if touches_root[side]:
            usable_out_coords[side] = []
            continue
        side_outlets = [
            (off, c_cell, n_cell)
            for sd, off, c_cell, n_cell in ports["出矿"]
            if sd == side and (*c_cell, side) not in forbid_mouths
        ]
        if gaps[side] == 0:
            if direct_mode in ("both", "out_only"):
                usable_out_coords[side] = [
                    c_cell[0] if side in ("上", "下") else c_cell[1]
                    for _, c_cell, _ in side_outlets
                ]
            else:
                usable_out_coords[side] = []
        else:
            usable_out_coords[side] = [
                c_cell[0] if side in ("上", "下") else c_cell[1]
                for _, c_cell, n_cell in side_outlets
                if not cell_blocked(n_cell)
            ]

    # 枚举第一条取货边分到的 (蓝铁矿口数, 源矿口数)，核验是否存在至少一种分配通过全部窄走廊界
    fixed_per_side: dict[str, Counter[str]] = {s: Counter() for s in out_sides}
    flex_ores: Counter[str] = Counter()
    for sd, ore, n in ore_reqs:
        if sd is not None:
            fixed_per_side[sd][ore] += n
        else:
            flex_ores[ore] += n

    s0, s1 = out_sides
    for add_iron_0 in range(flex_ores["蓝铁矿"] + 1):
        for add_src_0 in range(flex_ores["源矿"] + 1):
            c0 = Counter(fixed_per_side[s0])
            c1 = Counter(fixed_per_side[s1])
            c0["蓝铁矿"] += add_iron_0
            c0["源矿"] += add_src_0
            c1["蓝铁矿"] += flex_ores["蓝铁矿"] - add_iron_0
            c1["源矿"] += flex_ores["源矿"] - add_src_0
            if sum(c0.values()) > len(usable_out_coords[s0]) or sum(c1.values()) > len(
                usable_out_coords[s1]
            ):
                continue
            if _side_strip_feasible(
                q, s0, c0, usable_out_coords[s0], gaps[s0], cross_out_on_side, cell_blocked
            ) and _side_strip_feasible(
                q, s1, c1, usable_out_coords[s1], gaps[s1], cross_out_on_side, cell_blocked
            ):
                # 同时检查存货边若朝向左墙/底墙时的墙口窄走廊界（k_core_side == 0）
                if all(
                    _side_strip_feasible(
                        q, sin, Counter(), [], gaps[sin], cross_out_on_side, cell_blocked
                    )
                    for sin in in_sides
                ):
                    return True
    return False


def _max_interval_matching(points: list[int], intervals: list[tuple[int, int]]) -> int:
    """二分图贪心最大匹配：点集 `points` 与闭区间集 `intervals`（按右端点升序）。"""
    pts = sorted(points)
    ivs = sorted(intervals, key=lambda t: (t[1], t[0]))
    used = [False] * len(ivs)
    matched = 0
    for p in pts:
        for idx, (lo, hi) in enumerate(ivs):
            if not used[idx] and lo <= p <= hi:
                used[idx] = True
                matched += 1
                break
    return matched


def _side_strip_feasible(
    q: dict[str, Any],
    side: str,
    side_ores: Counter[str],
    usable_coords: list[int],
    gap: int,
    cross_out_on_side: dict[str, list[tuple[str, int, int]]],
    cell_blocked: Any,
) -> bool:
    """核验核心某一侧（含 `gap == 0` 跨缝直出与 `1 <= w_corr <= 2` 窄走廊）的出矿逃逸容量。"""
    x0, y0, w, h = map(int, q["框"])
    cx, cy = map(int, q["核心"]["左上"])
    k_core = sum(side_ores.values())

    # A) gap == 0：核心边直接贴在子块边界上，所有该边出矿必须经同侧过界带跨界直出
    if gap == 0:
        if k_core == 0:
            return True
        for ore, need in side_ores.items():
            if need <= 0:
                continue
            ore_ivs = [
                (lo, hi) for it, lo, hi in cross_out_on_side[side] if it == ore
            ]
            if _max_interval_matching(usable_coords, ore_ivs) < need:
                return False
        total_ivs = [
            (lo, hi)
            for it, lo, hi in cross_out_on_side[side]
            if side_ores[it] > 0
        ]
        return _max_interval_matching(usable_coords, total_ivs) >= k_core

    # 沿核心的坐标记作 along，垂直于这条边的坐标记作 across。
    # 机身需要连续宽度，走带只需要某一格可通，两者分别计算。
    vertical = side in ("左", "右")
    along = cy if vertical else cx
    lo, hi = (y0, y0 + h) if vertical else (x0, x0 + w)
    lateral = ("上", "下") if vertical else ("左", "右")
    across = {
        "左": range(x0, cx),
        "右": range(cx + 9, x0 + w),
        "上": range(y0, cy),
        "下": range(cy + 9, y0 + h),
    }[side]

    walls = [wp for wp in q.get("墙口", []) if wp["边"] == side]
    if gap > 3:
        return True
    if gap == 3:
        # 贴墙一列有连续三格能放机身，就不能要求矿一定从走廊逃出。
        occupied = {int(wp["起"]) + j for wp in walls for j in range(3)}
        if any(
            all(k not in occupied for k in range(start, start + 3))
            for start in range(max(lo, along - 2), min(hi - 2, along + 9))
        ):
            return True

    quota = extract_wall_ore_quota(q)
    active = quota is None or sum(quota.values()) == len(q["墙口"])
    span_ports = sum(along <= wp["起"] + 1 < along + 9 for wp in walls) if active else 0
    if span_ports and gap == 1:
        return False
    required = k_core + span_ports
    if not required:
        return True

    def open_at(a: int, b: int) -> bool:
        return not cell_blocked((b, a) if vertical else (a, b))

    def end_capacity(edge: str, inner: int, outer: int) -> int:
        # 只有穿过该端实际需要的格可用，才计一条带。远处墙口不会占掉此处。
        positions = [b for b in across if open_at(inner, b)]
        if lo <= outer < hi:
            return sum(open_at(outer, b) for b in positions)
        windows = [(a, b) for item, a, b in cross_out_on_side[edge] if item in ORES]
        return _max_interval_matching(positions, windows)

    end_cap = end_capacity(lateral[0], along, along - 1) + end_capacity(
        lateral[1], along + 8, along + 9
    )
    # 同侧正对分界线时，部分核心矿可以走面上的出带。墙口只在基地外墙，
    # 该侧没有过界带，因而这里不需要给自由墙口配额提前指定矿种。
    exits = Counter(
        item
        for item, a, b in cross_out_on_side[side]
        if item in ORES and max(a, along) <= min(b, along + 8)
    )
    return required <= end_cap + sum(min(side_ores[ore], exits[ore]) for ore in ORES)


def shape_counts(q: dict[str, Any], *, include_boxes: bool = True) -> tuple[int, int, int]:
    """统计块内 `(3x3, 5x5, 6x4)` 刚体数量；`include_boxes=True` 时把 `3x3` 成品箱一并计入第 0 维。"""
    counts = [0, 0, 0]
    for spec_name, n in q.get("规格", {}).items():
        if n:
            counts[SHAPE_INDEX[spec_name]] += int(n)
    if include_boxes:
        counts[0] += len(q.get("成品箱", []))
    return (counts[0], counts[1], counts[2])


def empty_score_upper_bound(q: dict[str, Any]) -> tuple[int, int]:
    """只扣必占机身、核心及墙口。预留框是要保住的下限，不能算作占地。"""
    _, _, width, height = q["框"]
    compulsory = machine_body_area(q)
    for kind, count in (
        ("协议核心", int(q.get("核心") is not None)),
        ("仓库取货口", len(q.get("墙口") or [])),
    ):
        w, h = UNIT_SIZES[kind]
        compulsory += count * w * h
    area = max(0, width * height - compulsory)
    return area, min(width, height, math.isqrt(area))


def machine_body_area(q: dict[str, Any], *, include_boxes: bool = False) -> int:
    """计算制造机身总面积（不含或含 `3x3` 成品箱面积）。"""
    c0, c1, c2 = shape_counts(q, include_boxes=include_boxes)
    return 9 * c0 + 25 * c1 + 24 * c2


def default_power_spec(
    policy: PowerPolicy | str = PowerPolicy.SHARED_RELAXED_CUT,
    *,
    fixed_poles: Iterable[Iterable[int]] = (),
    forbidden_poles: Iterable[Iterable[int]] = (),
) -> dict[str, Any]:
    if isinstance(policy, str) and policy in POWER_MODES:
        mode = policy
    else:
        pol = PowerPolicy(policy) if not isinstance(policy, PowerPolicy) else policy
        mode = pol.subblock_power_mode()
    return {
        "mode": mode,
        "fixed_poles": [list(map(int, p)) for p in fixed_poles],
        "forbidden_poles": [list(map(int, p)) for p in forbidden_poles],
    }


def default_boundary_rules(
    facility_policy: FacilityPolicy | None = None,
    *,
    direct_mode: str = "both",
    allow_boundary_bridge: bool = True,
    forbid_mouth_cells: Iterable[Iterable[Any]] = (),
    forbid_bridge_cells: Iterable[Iterable[int]] = (),
) -> dict[str, Any]:
    fp = facility_policy or FacilityPolicy()
    if direct_mode not in DIRECT_MODES:
        raise ValueError(f"非法 direct_mode: {direct_mode}")
    return {
        "direct_mode": direct_mode,
        "allow_boundary_bridge": bool(allow_boundary_bridge),
        "allow_product_merge": fp.allow_product_merge,
        "half_leaf_three_way": fp.half_leaf_three_way,
        "forbid_mouth_cells": [
            [int(gx), int(gy), str(sd)] for gx, gy, sd in forbid_mouth_cells
        ],
        "forbid_bridge_cells": [[int(x), int(y)] for x, y in forbid_bridge_cells],
    }


def local_boundary_bans(frame: Iterable[int], *rules: dict[str, Any]) -> dict[str, list]:
    """拆块与合块共用全局坐标。禁口只跟随对应外边，禁桥始终跟随所在格。"""
    x, y, w, h = frame
    edges = {"左": x, "右": x + w - 1, "上": y, "下": y + h - 1}
    mouths = {
        (gx, gy, side)
        for rule in rules
        for gx, gy, side in rule.get("forbid_mouth_cells", ())
        if x <= gx < x + w
        and y <= gy < y + h
        and (gx if side in ("左", "右") else gy) == edges[side]
    }
    bridges = {
        (gx, gy)
        for rule in rules
        for gx, gy in rule.get("forbid_bridge_cells", ())
        if x <= gx < x + w and y <= gy < y + h
    }
    return {
        "forbid_mouth_cells": [list(cell) for cell in sorted(mouths)],
        "forbid_bridge_cells": [list(cell) for cell in sorted(bridges)],
    }


def extract_wall_ore_quota(q: dict[str, Any]) -> dict[str, int] | None:
    """提取块级墙口矿种总配额 `{"蓝铁矿": a, "源矿": b}`；若未启用块级配额则返回 `None`。"""
    outer = _normalize_wall_quota(q.get("墙口配额"))
    inner = _normalize_wall_quota((q.get("边界规则") or {}).get("墙口配额"))
    if outer is not None and inner is not None and outer != inner:
        raise ValueError("顶层 墙口配额 与 边界规则.墙口配额 不一致")
    return outer if outer is not None else inner


def _normalize_wall_quota(raw: Any) -> dict[str, int] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"墙口配额须为字典: {raw}")
    unknown = set(raw.keys()) - set(ORES)
    if unknown:
        raise ValueError(f"墙口配额含未知矿种: {sorted(unknown)}")
    quota: dict[str, int] = {}
    for ore in ORES:
        val = raw.get(ore, 0)
        if not isinstance(val, int) or isinstance(val, bool) or val < 0:
            raise ValueError(f"墙口配额 {ore} 须为非负整数: {val}")
        quota[ore] = int(val)
    return quota


def normalize_contract(
    q: dict[str, Any], *, facility_policy: FacilityPolicy | None = None
) -> dict[str, Any]:
    """返回拷贝并规范化后的子块契约 `q`（剔除 0 台规格，统一列表与整数类型，同步 `墙口配额`）。"""
    out = dict(q)
    out["根框"] = [int(v) for v in q.get("根框", [70, 70])]
    out["框"] = [int(v) for v in q["框"]]
    for name, n in q.get("规格", {}).items():
        if type(n) is not int or n < 0:
            raise ValueError(f"规格台数须为非负整数: {name}={n!r}")
    out["规格"] = {
        str(k): int(n) for k, n in sorted(q.get("规格", {}).items()) if int(n) > 0
    }
    boxes = []
    for b in q.get("成品箱", []):
        boxes.append(
            {
                "品": str(b["品"]),
                "带": [(str(it), int(r)) for it, r in b["带"]],
            }
        )
    out["成品箱"] = boxes

    quota = extract_wall_ore_quota(q)
    raw_walls_sorted = sorted(
        list(q.get("墙口", [])),
        key=lambda r: (str(r["边"]), int(r["起"])),
    )
    if quota is not None:
        canon_seq: list[str | None] = (
            ["蓝铁矿"] * quota["蓝铁矿"]
            + ["源矿"] * quota["源矿"]
            + [None] * max(0, len(raw_walls_sorted) - sum(quota.values()))
        )
        existing_counts = Counter(
            str(w["矿"])
            for w in raw_walls_sorted
            if w.get("矿") in ORES
        )
        preserve_existing = (
            existing_counts["蓝铁矿"] == quota["蓝铁矿"]
            and existing_counts["源矿"] == quota["源矿"]
            and all(w.get("矿") in (None, *ORES) for w in raw_walls_sorted)
            and sum(1 for w in raw_walls_sorted if w.get("矿") is not None)
            == sum(quota.values())
        )
        norm_walls = []
        for idx_w, w_item in enumerate(raw_walls_sorted):
            ore_val = (
                (None if w_item.get("矿") is None else str(w_item["矿"]))
                if preserve_existing
                else (canon_seq[idx_w] if idx_w < len(canon_seq) else None)
            )
            norm_walls.append(
                {
                    "边": str(w_item["边"]),
                    "起": int(w_item["起"]),
                    "矿": ore_val,
                }
            )
        out["墙口"] = norm_walls
        out["墙口配额"] = dict(quota)
    else:
        out.pop("墙口配额", None)
        out["墙口"] = [
            {"边": str(w["边"]), "起": int(w["起"]), "矿": str(w["矿"])}
            for w in raw_walls_sorted
        ]

    if q.get("核心") is None:
        out.pop("核心", None)
    else:
        c = q["核心"]
        cpos_raw = c.get("左上")
        cax_raw = c.get("取货轴")
        out["核心"] = {
            "左上": None
            if cpos_raw is None
            else [int(cpos_raw[0]), int(cpos_raw[1])],
            "取货轴": None if cax_raw is None else str(cax_raw),
            "出矿": list(c["出矿"]),
            "收货": list(c["收货"]),
        }
    out["空地"] = [[int(v) for v in r] for r in q.get("空地", [])]
    pins = []
    for idx, p in enumerate(q.get("过界带", [])):
        if type(p["速"]) is not int:
            raise ValueError(f"过界带速率须为整数: {p['速']!r}")
        pins.append(
            {
                "id": int(p.get("id", idx)),
                "边": str(p["边"]),
                "向": str(p["向"]),
                "货": str(p["货"]),
                "速": int(p["速"]),
                "段": [int(p["段"][0]), int(p["段"][1])],
                "格": None if p.get("格") is None else int(p["格"]),
            }
        )
    out["过界带"] = pins
    pwr = q.get("供电", {})
    out["供电"] = {
        "mode": str(pwr.get("mode", "relaxed_shared_pool")),
        "fixed_poles": [[int(a), int(b)] for a, b in pwr.get("fixed_poles", [])],
        "forbidden_poles": [[int(a), int(b)] for a, b in pwr.get("forbidden_poles", [])],
    }
    br = q.get("边界规则", {})
    br_out = default_boundary_rules(
        (facility_policy or FacilityPolicy()).restricted_by(br),
        direct_mode=str(br.get("direct_mode", "both")),
        allow_boundary_bridge=br.get("allow_boundary_bridge", True),
        forbid_mouth_cells=br.get("forbid_mouth_cells", ()),
        forbid_bridge_cells=br.get("forbid_bridge_cells", ()),
    )
    if quota is not None:
        br_out["墙口配额"] = dict(quota)
    out["边界规则"] = br_out
    return out


def relaxed_contract(
    q: dict[str, Any],
    *,
    power_scope: str = "relaxed_ignore",
    drop_pin_slots: bool = False,
    drop_seam_forbids: bool = True,
) -> dict[str, Any]:
    """构造回割所依据的题目。去掉暂选桩位和局部禁令，只有单独重证才放开口位。"""
    if power_scope not in ("relaxed_ignore", "self_contained"):
        raise ValueError(f"非法回割供电模式 {power_scope}")
    result = dict(q)
    result["供电"] = {"mode": power_scope, "fixed_poles": [], "forbidden_poles": []}
    if drop_seam_forbids:
        result["边界规则"] = dict(
            q.get("边界规则") or {}, forbid_mouth_cells=[], forbid_bridge_cells=[]
        )
    if drop_pin_slots:
        x, y, w, h = q["框"]
        pins = []
        for pin in q.get("过界带") or []:
            start, length = (y, h) if pin["边"] in ("左", "右") else (x, w)
            pins.append(dict(pin, 格=None, 段=[start, start + length - 1]))
        result["过界带"] = pins
    return result


def device_rates(q: dict[str, Any]) -> tuple[Counter[str], Counter[str]]:
    """按物料统计块内实际产销。分汇、借道与外部进出口不属于本地端点。"""
    supply, demand = Counter(), Counter()
    for spec_name, count in q.get("规格", {}).items():
        if spec_name not in SPECS:
            raise ValueError(f"未知制造规格: {spec_name}")
        row = SPECS[spec_name]
        for item, total_rate, _ in row["出货"]:
            supply[item] += int(total_rate) * int(count)
        for item, total_rate, _ in row["进货"]:
            demand[item] += int(total_rate) * int(count)

    quota = extract_wall_ore_quota(q)
    if quota is not None:
        for ore, cnt in quota.items():
            supply[ore] += RATE_UNIT * int(cnt)
    else:
        for wp in q.get("墙口", []):
            if wp.get("矿") is not None:
                supply[wp["矿"]] += RATE_UNIT

    if core := q.get("核心"):
        for _, ore, num in parse_core_ores(core.get("出矿", [])):
            supply[ore] += RATE_UNIT * num
        for item, rate in parse_core_sinks(core.get("收货", [])):
            demand[item] += rate

    for box in q.get("成品箱", []):
        for item, rate in box["带"]:
            demand[item] += int(rate)
    return supply, demand


def check_material_balance(q: dict[str, Any]) -> Counter[str]:
    """本地供给、需求和外部进出合计必须平衡。"""
    bal, demand = device_rates(q)
    bal.subtract(demand)

    for pin in q.get("过界带", []):
        sign = 1 if pin["向"] == "进" else -1
        bal[pin["货"]] += sign * int(pin["速"])

    return Counter({k: v for k, v in bal.items() if v != 0})


def machine_channels(name: str, side: str):
    """单台设备按物品计的最少端口数，保留半速变体的选择。"""
    return [(item, math.ceil(total / RATE_UNIT)) for item, total, _ in SPECS[name][side]]


def _channel_counts(q):
    allow_merge = (q.get("边界规则") or {}).get(
        "allow_product_merge", FacilityPolicy.allow_product_merge
    )
    outgoing, incoming, ore_need = Counter(), Counter(), Counter()
    for name, count in q.get("规格", {}).items():
        if count <= 0:
            continue
        for target, side in ((incoming, "进货"), (outgoing, "出货")):
            for item, channels in machine_channels(name, side):
                target[item] += channels * count
        for item, total, _ in SPECS[name]["进货"]:
            if item in ORES:
                ore_need[item] += total * count

    for p in q.get("过界带", ()):
        if p["货"] in ORES:
            ore_need[p["货"]] += p["速"] if p["向"] == "出" else -p["速"]
    core = q.get("核心") or {}
    core_channels = 0
    for _, ore, n in parse_core_ores(core.get("出矿", ())):
        ore_need[ore] -= n * RATE_UNIT
        outgoing[ore] += n
        core_channels += n
    active = 0
    for ore, rate in ore_need.items():
        n = math.ceil(max(0, rate) / RATE_UNIT)
        outgoing[ore] += n
        active += n
    stores = [parse_core_sinks(core.get("收货", ()))]
    stores.extend(b["带"] for b in q.get("成品箱", ()))
    for lanes in stores:
        rates = Counter()
        for item, rate in lanes:
            rates[item] += rate if allow_merge else RATE_UNIT
        for item, rate in rates.items():
            incoming[item] += math.ceil(rate / RATE_UNIT)
    return outgoing, incoming, active, core_channels


def min_machine_io_channels(q: dict[str, Any]) -> tuple[int, int, int, int]:
    """返回设备发出、接收、实际出矿墙口和核心出矿的最小通道数。"""
    outgoing, incoming, active, core = _channel_counts(q)
    return sum(outgoing.values()), sum(incoming.values()), active, core


def _pin_window(p, origin, length):
    if p.get("格") is not None:
        return p["格"] - origin, p["格"] - origin
    lo, hi = p.get("段") or (origin, origin + length - 1)
    return max(0, lo - origin), min(length - 1, hi - origin)


def _crossings(axis, length, flows, totals):
    # 允许所有本地端点和跨过截面的窗口任意选边。只有异侧的强制配对计入。
    load = [0] * length
    for item, items in flows.items():
        total = totals[item]
        for i in range(length):
            left_in = right_in = left_out = right_out = 0
            for lo, hi, inbound, rate in items:
                if hi < i:
                    if inbound:
                        left_in += rate
                    else:
                        left_out += rate
                elif lo > i:
                    if inbound:
                        right_in += rate
                    else:
                        right_out += rate
            mandatory = max(0, left_in + right_out - total, right_in + left_out - total)
            load[i] += (mandatory + RATE_UNIT - 1) // RATE_UNIT
    a = 0
    for need, group in groupby(load):
        b = a + sum(1 for _ in group)
        if need:
            yield [axis, a, b - 1, need]
        a = b


def section_loads(q):
    """返回 X、Y 截面必须贯通的带数及各边口的可选区间。"""
    x, y, w, h = q["框"]
    supply, demand = device_rates(q)
    incoming, outgoing = Counter(), Counter()
    for pin in q.get("过界带", ()):
        (incoming if pin["向"] == "进" else outgoing)[pin["货"]] += pin["速"]
    # 左入 + 右出 - 总供给 = 左入 - 其余出口 - 块内消耗。只对配平的物料做投影。
    totals = {
        it: incoming[it] + supply[it] for it in incoming.keys() & outgoing.keys()
        if incoming[it] + supply[it] == outgoing[it] + demand[it]
        and incoming[it] > demand[it]
    }
    xs = defaultdict(list)
    ys = defaultdict(list)
    edges = defaultdict(list)
    for p in q.get("过界带", ()):
        side = p["边"]
        horizontal = side in ("上", "下")
        lo, hi = _pin_window(p, x if horizontal else y, w if horizontal else h)
        edges[side].append((lo, hi))
        if p["货"] not in totals:
            continue
        nx = -1 if side == "左" else w
        ny = -1 if side == "上" else h
        pair = (p["向"] == "进", int(p["速"]))
        xs[p["货"]].append((lo, hi, *pair) if horizontal else (nx, nx, *pair))
        ys[p["货"]].append((ny, ny, *pair) if horizontal else (lo, hi, *pair))
    limits = [*_crossings("x", w, xs, totals), *_crossings("y", h, ys, totals)]
    return limits, edges


def transit_area(limits):
    """同轴占用可逐列或逐行相加。两轴可能共用桥接格。"""
    area = Counter()
    for axis, lo, hi, flow in limits:
        if axis in ("x", "y"):
            area[axis] += (hi - lo + 1) * flow
    return max(area.values(), default=0)


def boundary_transit(q):
    """经过边界、不能由本区设备直接接走的流量至少占几个边格。

    每种货穿过本块的多余流量各需进、出两端。宽高至少两格时，
    只有相邻两面在角上可能共用一格。窄走廊的重合留给截面约束。
    """
    if min(q["框"][2:]) < 2:
        return 0
    _, demand = device_rates(q)
    incoming = Counter()
    sides = set()
    for pin in q["过界带"]:
        sides.add(pin["边"])
        if pin["向"] == "进":
            incoming[pin["货"]] += pin["速"]
    n = sum(math.ceil(rate / RATE_UNIT) for rate in (incoming - demand).values())
    corners = len(sides.intersection("上下")) * len(sides.intersection("左右"))
    return max(0, 2 * n - corners)


def compute_exact_t_min(q: dict[str, Any], *, include_transit: bool = True) -> int:
    """《求解约束:84, 104》100% 零假割 1x1 运输单位（带/桥/分/汇）占格凸包下界 `T_min`。"""
    _, _, w, h = map(int, q["框"])
    _, h_root = map(int, q.get("根框", [70, 70]))
    outgoing, incoming, active_wall_lb, _ = _channel_counts(q)

    br = q.get("边界规则") or {}
    direct_mode = str(br.get("direct_mode", "both"))
    pins = q.get("过界带") or []
    in_pins_all = sum(1 for p in pins if p["向"] == "进")
    out_pins_all = len(pins) - in_pins_all

    # 只有同向、同物品的口才可能直连。即使带速还未定死，每条外带最多抵一个端点。
    for p in pins:
        if p["向"] == "出" and direct_mode in ("both", "out_only"):
            outgoing[p["货"]] -= 1
        if p["向"] == "进" and direct_mode == "both":
            incoming[p["货"]] -= 1
    s_int = sum(n for n in outgoing.values() if n > 0)
    r_int = sum(n for n in incoming.values() if n > 0)

    t_deg4 = math.ceil((s_int + r_int) / 4)
    t_in3 = math.ceil(s_int / 3)
    t_out3 = math.ceil(r_int / 3)

    # 块内部有流墙口正对矿石格下界（w>=2 左墙、h>=2 下墙；左下正交两墙口至多共享 1 格）
    walls = q.get("墙口") or []
    outside_walls = 0
    has_left_corner = False
    has_bot_corner = False
    for wp in walls:
        if wp["边"] == "左":
            if w < 2:
                outside_walls += 1
            elif int(wp["起"]) == h_root - 3:
                has_left_corner = True
        elif wp["边"] == "下":
            if h < 2:
                outside_walls += 1
            elif int(wp["起"]) == 0:
                has_bot_corner = True
    internal_active_walls_lb = max(0, active_wall_lb - outside_walls)
    if has_left_corner and has_bot_corner and internal_active_walls_lb > 0:
        internal_active_walls_lb = max(0, internal_active_walls_lb - 1)

    # 边界非顶线模式（out_only / none）的边口必占运输格下界
    allow_bridge = bool(br.get("allow_boundary_bridge", True))
    core = q.get("核心")
    has_product_flow = (
        bool(q.get("成品箱"))
        or any(p["货"] in PRODUCTS for p in pins)
        or any(
            it in PRODUCTS
            for sp, cnt in (q.get("规格") or {}).items()
            if int(cnt) > 0
            for it, _ in spec_loads(SPECS[sp]["进货"]) + spec_loads(SPECS[sp]["出货"])
        )
        or bool(core and parse_core_sinks(core.get("收货", [])))
    )
    has_junc = (
        (
            bool(
                br.get(
                    "allow_product_merge", FacilityPolicy.allow_product_merge
                )
            )
            and has_product_flow
        )
        or any(
            (int(p["速"]) != 4 if p["货"] in PRODUCTS else int(p["速"]) != 20)
            for p in pins
        )
        or any(
            (r != 4 if it in PRODUCTS else r != 20)
            for sp, cnt in (q.get("规格") or {}).items()
            if int(cnt) > 0
            for it, r in spec_loads(SPECS[sp]["进货"]) + spec_loads(SPECS[sp]["出货"])
        )
    )
    if direct_mode == "both":
        min_boundary_track = 0
    elif direct_mode == "out_only":
        max_in_deg = 3 if has_junc else (2 if allow_bridge else 1)
        min_boundary_track = (in_pins_all + max_in_deg - 1) // max_in_deg
    else:
        if has_junc:
            min_boundary_track = max(
                (in_pins_all + 2) // 3,
                (out_pins_all + 2) // 3,
                (in_pins_all + out_pins_all + 3) // 4,
            )
        elif allow_bridge:
            min_boundary_track = max(
                (in_pins_all + 1) // 2, (out_pins_all + 1) // 2
            )
        else:
            min_boundary_track = max(in_pins_all, out_pins_all)

    return max(
        t_deg4,
        t_in3,
        t_out3,
        internal_active_walls_lb,
        min_boundary_track,
        transit_area(section_loads(q)[0]) if include_transit and pins else 0,
        boundary_transit(q) if include_transit and pins else 0,
    )


def compute_true_net_free(q: dict[str, Any]) -> dict[str, int]:
    """计算子块 `q` 的真实净余自由格 `F_true` 及各物理占格分项（100% 零假割下界）。"""
    w_root, h_root = map(int, q.get("根框", [70, 70]))
    x0, y0, w, h = map(int, q["框"])
    frame = (x0, y0, w, h)
    area = w * h

    machine_area = machine_body_area(q, include_boxes=False)
    box_count = len(q.get("成品箱") or [])
    box_area = 9 * box_count
    body_area = machine_area + box_area

    fixed_cells: set[tuple[int, int]] = set()
    unplaced_fixed_area = 0
    for wp in q.get("墙口") or []:
        wx, wy, ww, wh = wall_port_rect(wp, (w_root, h_root))
        for gx in range(max(x0, wx), min(x0 + w, wx + ww)):
            for gy in range(max(y0, wy), min(y0 + h, wy + wh)):
                fixed_cells.add((gx, gy))

    for er in q.get("空地") or []:
        if len(er) == 2:
            unplaced_fixed_area += int(er[0]) * int(er[1])
        else:
            rx, ry, rw, rh = map(int, er)
            for gx in range(max(x0, rx), min(x0 + w, rx + rw)):
                for gy in range(max(y0, ry), min(y0 + h, ry + rh)):
                    fixed_cells.add((gx, gy))

    core = q.get("核心")
    if core is not None:
        if core.get("左上") is None:
            unplaced_fixed_area += 81
        else:
            cx, cy = map(int, core["左上"])
            for gx in range(max(x0, cx), min(x0 + w, cx + 9)):
                for gy in range(max(y0, cy), min(y0 + h, cy + 9)):
                    fixed_cells.add((gx, gy))

    pwr = q.get("供电") or {}
    pmode = str(pwr.get("mode", "relaxed_shared_pool"))
    fixed_poles = [(int(p[0]), int(p[1])) for p in pwr.get("fixed_poles") or []]
    if pmode != "relaxed_ignore":
        for px, py in fixed_poles:
            for gx in range(max(x0, px), min(x0 + w, px + 2)):
                for gy in range(max(y0, py), min(y0 + h, py + 2)):
                    fixed_cells.add((gx, gy))

    fixed_area = len(fixed_cells) + unplaced_fixed_area

    pole_lb_area = 0
    if pmode == "self_contained":
        s_mach, m_mach, l_mach = shape_counts(q, include_boxes=False)
        pole_weight = 2 * s_mach + 3 * (m_mach + l_mach)
        covering_fixed = sum(
            1 for fp in fixed_poles if pole_covers_rect(fp, frame)
        )
        rem_weight = max(0, pole_weight - 54 * covering_fixed)
        if rem_weight > 0:
            min_new_poles = math.ceil(rem_weight / 54)
        elif box_count > 0 and covering_fixed == 0:
            min_new_poles = 1
        else:
            min_new_poles = 0
        pole_lb_area = 4 * min_new_poles

    t_min = compute_exact_t_min(q)
    occupied_lb = body_area + fixed_area + pole_lb_area + t_min
    net_free = area - occupied_lb
    return {
        "area": area,
        "body_area": body_area,
        "machine_area": machine_area,
        "box_area": box_area,
        "fixed_area": fixed_area,
        "pole_lb_area": pole_lb_area,
        "t_min": t_min,
        "occupied_lb": occupied_lb,
        "net_free": net_free,
    }


def pole_covers_rect(pole_xy: Iterable[int], rect: Iterable[int]) -> bool:
    """桩的 12×12 供电域与矩形有至少一格交集，坐标均为左上角。"""
    px, py = map(int, pole_xy)
    rx, ry, rw, rh = map(int, rect)
    return rx - 6 <= px <= rx + rw + 4 and ry - 6 <= py <= ry + rh + 4


def validate_subblock_contract(
    q: dict[str, Any], *, check_fit: bool = True, virtual_edges: bool = False
) -> None:
    """检查契约格式、设施、边界和物料收支。

    叶求解可将放不下、口位冲突等留给精确模型证明。回割重证时允许在
    原框四边各外扩一个虚拟邻格，供最大跨度的过界带使用。
    """
    required_keys = {
        "根框",
        "框",
        "规格",
        "成品箱",
        "墙口",
        "空地",
        "过界带",
        "供电",
        "边界规则",
    }
    missing = required_keys - set(q.keys())
    if missing:
        raise ValueError(f"子块契约缺少必填字段: {sorted(missing)}")

    root_box = q["根框"]
    frame = q["框"]
    if (
        not isinstance(root_box, (list, tuple))
        or len(root_box) != 2
        or not all(isinstance(v, int) for v in root_box)
    ):
        raise ValueError(f"非法根框: {root_box}")
    w_root, h_root = root_box
    limit = 72 if virtual_edges else 70
    if not (1 <= w_root <= limit and 1 <= h_root <= limit):
        raise ValueError(f"根框尺寸越界: {root_box}")

    if (
        not isinstance(frame, (list, tuple))
        or len(frame) != 4
        or not all(isinstance(v, int) for v in frame)
    ):
        raise ValueError(f"非法子块框: {frame}")
    x0, y0, w, h = frame
    if not (0 <= x0 <= w_root - w and 0 <= y0 <= h_root - h and 1 <= w <= 70 and 1 <= h <= 70):
        raise ValueError(f"子块框越出根框: 框={frame}, 根框={root_box}")

    # 边界规则
    br = q["边界规则"]
    direct_mode = br.get("direct_mode")
    if direct_mode not in DIRECT_MODES:
        raise ValueError(f"非法 direct_mode: {direct_mode}")
    for flag_key in ("allow_boundary_bridge", "allow_product_merge", "half_leaf_three_way"):
        if not isinstance(br.get(flag_key), bool):
            raise ValueError(f"边界规则 {flag_key} 须为 bool")
    for entry in br.get("forbid_mouth_cells", []):
        if len(entry) != 3 or entry[2] not in SIDES:
            raise ValueError(f"非法 forbid_mouth_cells 项: {entry}")
        gx, gy = entry[0], entry[1]
        if not (
            isinstance(gx, int)
            and isinstance(gy, int)
            and 0 <= gx < w_root
            and 0 <= gy < h_root
        ):
            raise ValueError(f"forbid_mouth_cells 坐标越界: {entry}")

    for entry in br.get("forbid_bridge_cells", []):
        if len(entry) != 2 or not all(isinstance(v, int) for v in entry):
            raise ValueError(f"非法 forbid_bridge_cells 项: {entry}")
        if not (0 <= entry[0] < w_root and 0 <= entry[1] < h_root):
            raise ValueError(f"forbid_bridge_cells 坐标越界: {entry}")

    # 供电
    pwr = q["供电"]
    pmode = pwr.get("mode")
    if pmode not in POWER_MODES:
        raise ValueError(f"非法供电 mode: {pmode}")
    fixed_poles: list[tuple[int, int]] = []
    for p in pwr.get("fixed_poles", []):
        if len(p) != 2 or not all(isinstance(v, int) for v in p):
            raise ValueError(f"非法 fixed_poles 坐标: {p}")
        px, py = p[0], p[1]
        if not (0 <= px <= w_root - 2 and 0 <= py <= h_root - 2):
            raise ValueError(f"fixed_poles 越出根框: {p}")
        for ox, oy in fixed_poles:
            if rects_overlap((px, py, 2, 2), (ox, oy, 2, 2)):
                raise ValueError(f"fixed_poles 自身重叠: {(px, py)} vs {(ox, oy)}")
        fixed_poles.append((px, py))
    for p in pwr.get("forbidden_poles", []):
        if len(p) != 2 or not all(isinstance(v, int) for v in p):
            raise ValueError(f"非法 forbidden_poles 坐标: {p}")
        if not (0 <= p[0] <= w_root - 2 and 0 <= p[1] <= h_root - 2):
            raise ValueError(f"forbidden_poles 越出根框: {p}")

    # 规格
    for spec_name, count in q["规格"].items():
        if spec_name not in SPECS:
            raise ValueError(f"未知制造规格: {spec_name}")
        if not isinstance(count, int) or count <= 0:
            raise ValueError(f"规格台数须为正整数: {spec_name}={count}")
        a, b = UNIT_SIZES[SPECS[spec_name]["机型"]]
        if check_fit and not ((a <= w and b <= h) or (b <= w and a <= h)):
            raise ValueError(f"机型 {spec_name} ({a}x{b}) 两种朝向均放不进框 {w}x{h}")

    # 成品箱（0..6 座单品专收无线箱，每箱 1..3 口）
    boxes = q["成品箱"]
    if len(boxes) > MAX_DEDICATED_BOXES:
        raise ValueError(f"成品箱座数超上限 {MAX_DEDICATED_BOXES}: {len(boxes)}")
    for box in boxes:
        prod = box.get("品")
        lanes = box.get("带", [])
        if prod not in PRODUCTS:
            raise ValueError(f"协议储存箱只允许专收成品: {prod}")
        if not (1 <= len(lanes) <= BOX_MAX_INLETS):
            raise ValueError(f"单箱收货带数须在 1..{BOX_MAX_INLETS}: {lanes}")
        for it, rate in lanes:
            if it != prod:
                raise ValueError(f"严禁单箱混收异种成品: 品={prod}, 带={(it, rate)}")
            if not isinstance(rate, int) or not (1 <= rate <= RATE_UNIT):
                raise ValueError(f"非法成品带速率: {(it, rate)}")
        if check_fit and (w < 3 or h < 3):
            raise ValueError(f"3x3 协议储存箱放不进框 {w}x{h}")

    is_root_unsplit = (
        [x0, y0, w, h] == [0, 0, w_root, h_root] and not q["过界带"]
    )

    # 墙口配额校验（支持块级配额或旧版逐口定矿）
    quota = extract_wall_ore_quota(q)
    if quota is not None and sum(quota.values()) > len(q["墙口"]):
        raise ValueError(
            f"墙口配额总数 {sum(quota.values())} 超出物理墙口槽位数 {len(q['墙口'])}"
        )

    # 固定设施（墙口、空地、核心）在框内且互不重叠
    fixed_rects: list[tuple[str, list[int]]] = []
    unplaced_fixed_area = 0
    for wp in q["墙口"]:
        side, ore = wp.get("边"), wp.get("矿")
        pos = wp.get("起")
        ore_ok = (ore in (None, *ORES)) if quota is not None else (ore in ORES)
        if side not in ("左", "下") or not ore_ok or not isinstance(pos, int):
            raise ValueError(f"非法墙口项: {wp}")
        if side == "左" and x0 != 0:
            raise ValueError(f"左墙口所在块未贴基地左边界 x0=0: 框={frame}")
        if side == "下" and y0 + h != h_root:
            raise ValueError(f"下墙口所在块未贴基地下边界 y0+h={h_root}: 框={frame}")
        wrect = wall_port_rect(wp, (w_root, h_root))
        if not rect_inside(wrect, frame):
            raise ValueError(f"墙口占格 {wrect} 超出子块框 {frame}")
        fixed_rects.append(("墙口", wrect))

    for er in q["空地"]:
        if (
            is_root_unsplit
            and isinstance(er, (list, tuple))
            and len(er) == 2
            and all(isinstance(v, int) for v in er)
        ):
            rw, rh = er
            if not (6 <= rw <= w_root and 6 <= rh <= h_root):
                raise ValueError(f"根层自由空地尺寸越界（须 >=6 且 <=根框）: {er}")
            unplaced_fixed_area += rw * rh
            continue
        if len(er) != 4 or not all(isinstance(v, int) for v in er):
            raise ValueError(f"非法空地子矩形: {er}")
        rx, ry, rw, rh = er
        if rw < 1 or rh < 1 or not rect_inside(er, frame):
            raise ValueError(f"空地子矩形 {er} 非正或超出子块框 {frame}")
        fixed_rects.append(("空地", list(er)))

    core = q.get("核心")
    if core is not None:
        cpos = core.get("左上")
        if is_root_unsplit and cpos is None:
            if not core_bound_valid(q):
                raise ValueError("未定坐标核心的出矿/收货端口数或取货轴非法")
            unplaced_fixed_area += 81
        else:
            if (
                not isinstance(cpos, (list, tuple))
                or len(cpos) != 2
                or not all(isinstance(v, int) for v in cpos)
            ):
                raise ValueError(f"非法核心左上坐标: {cpos}")
            crect = [cpos[0], cpos[1], 9, 9]
            if not rect_inside(crect, frame):
                raise ValueError(f"核心 9x9 {crect} 超出子块框 {frame}")
            axis = core.get("取货轴")
            if axis not in ("上下", "左右"):
                raise ValueError(f"非法核心取货轴: {axis}")
            ores = parse_core_ores(core.get("出矿", []))
            if sum(n for _, _, n in ores) > CORE_OUTLET_TOTAL or any(
                n < 1 or ore not in ORES or (side is not None and side not in axis)
                for side, ore, n in ores
            ):
                raise ValueError(f"非法核心出矿契约: {core}")
            sinks = parse_core_sinks(core.get("收货", []))
            if len(sinks) > CORE_INLET_TOTAL or any(
                item not in ITEMS or not (1 <= rate <= RATE_UNIT) for item, rate in sinks
            ):
                raise ValueError(f"非法核心收货契约: {core}")
            fixed_rects.append(("核心", crect))

    for i in range(len(fixed_rects)):
        for j in range(i + 1, len(fixed_rects)):
            if rects_overlap(fixed_rects[i][1], fixed_rects[j][1]):
                raise ValueError(
                    f"固定设施重叠: {fixed_rects[i]} vs {fixed_rects[j]}"
                )

    fixed_pole_cells_in_block: set[tuple[int, int]] = set()
    for px, py in fixed_poles:
        prect = [px, py, 2, 2]
        for kind_name, frect in fixed_rects:
            if check_fit and rects_overlap(prect, frect):
                raise ValueError(f"固定供电桩 {prect} 与 {kind_name} {frect} 重叠")
        for gx in range(max(x0, px), min(x0 + w, px + 2)):
            for gy in range(max(y0, py), min(y0 + h, py + 2)):
                fixed_pole_cells_in_block.add((gx, gy))

    if check_fit and core is not None and not core_bound_valid(q):
        raise ValueError("核心违反端口可用性或窄走廊流量守恒界 (core_bound_valid)")

    # 过界带校验
    seen_ids: set[int] = set()
    pinned_by_side_cell: dict[tuple[str, tuple[int, int]], int] = {}
    empty_cells = {
        (gx, gy)
        for _, (rx, ry, rw, rh) in fixed_rects
        if _ == "空地"
        for gx in range(rx, rx + rw)
        for gy in range(ry, ry + rh)
    }
    for pin in q["过界带"]:
        fid = pin.get("id")
        side = pin.get("边")
        io = pin.get("向")
        item = pin.get("货")
        rate = pin.get("速")
        seg = pin.get("段")
        slot = pin.get("格")
        if not isinstance(fid, int) or fid in seen_ids:
            raise ValueError(f"过界带 id 缺失或重复: {pin}")
        seen_ids.add(fid)
        if side not in SIDES or io not in ("进", "出") or item not in ITEMS:
            raise ValueError(f"过界带边/向/货非法: {pin}")
        if not isinstance(rate, int) or not (1 <= rate <= RATE_UNIT):
            raise ValueError(f"过界带速率越界: {pin}")
        if item not in PRODUCTS and rate not in (10, 20):
            raise ValueError(f"非成品过界带速率须为 10 或 20: {pin}")
        if (
            (side == "左" and x0 == 0)
            or (side == "右" and x0 + w == w_root)
            or (side == "上" and y0 == 0)
            or (side == "下" and y0 + h == h_root)
        ):
            raise ValueError(f"过界带朝向根框外边界: {pin}")
        if (
            not isinstance(seg, (list, tuple))
            or len(seg) != 2
            or not all(isinstance(v, int) for v in seg)
        ):
            raise ValueError(f"过界带段须为闭区间 [lo, hi]: {pin}")
        lo, hi = seg
        ax_lo, ax_hi = (
            (y0, y0 + h - 1) if side in ("左", "右") else (x0, x0 + w - 1)
        )
        if not (ax_lo <= lo <= hi <= ax_hi):
            raise ValueError(
                f"过界带段 [{lo}, {hi}] 超出本块边范围 [{ax_lo}, {ax_hi}]: {pin}"
            )
        if slot is not None:
            if not isinstance(slot, int) or not (lo <= slot <= hi):
                raise ValueError(f"过界带指定格 {slot} 不在段 [{lo}, {hi}] 内: {pin}")
            bcell = boundary_cell(frame, side, slot)
            if check_fit and (bcell in empty_cells or bcell in fixed_pole_cells_in_block):
                raise ValueError(f"过界带指定格 {bcell} 落在空地或固定桩上: {pin}")
            key_sc = (side, bcell)
            if check_fit and key_sc in pinned_by_side_cell:
                raise ValueError(f"同边同一格重复绑定多条过界带: {key_sc}")
            pinned_by_side_cell[key_sc] = fid

    # 19 种物品精确收支守恒
    residual = check_material_balance(q)
    if residual:
        raise ValueError(f"子块物料收支不守恒，余量: {dict(residual)}")
    if not check_fit:
        return

    # 契约级零误杀最低占格下界（兼容待切分紧父框 q_6x3_shared、3x3 紧框、w=1 贴墙条与 1x1 分汇/桥；
    # 叶求解与 L1+ 筛则调用含内部设备通道对偶界的 compute_true_net_free / compute_exact_t_min）
    area_breakdown = compute_true_net_free(q)
    in_pins = sum(1 for p in q["过界带"] if p["向"] == "进")
    out_pins = len(q["过界带"]) - in_pins
    allow_bridge = bool(br.get("allow_boundary_bridge", True))
    has_product_flow = (
        bool(boxes)
        or any(p["货"] in PRODUCTS for p in q["过界带"])
        or any(
            it in PRODUCTS
            for sp in q["规格"]
            for it, _ in spec_loads(SPECS[sp]["进货"]) + spec_loads(SPECS[sp]["出货"])
        )
        or bool(core and parse_core_sinks(core.get("收货", [])))
    )
    has_junc = (
        (
            bool(br.get("allow_product_merge", FacilityPolicy.allow_product_merge))
            and has_product_flow
        )
        or any(
            (int(p["速"]) != 4 if p["货"] in PRODUCTS else int(p["速"]) != 20)
            for p in q["过界带"]
        )
        or any(
            (r != 4 if it in PRODUCTS else r != 20)
            for sp in q["规格"]
            for it, r in spec_loads(SPECS[sp]["进货"]) + spec_loads(SPECS[sp]["出货"])
        )
    )
    if direct_mode == "both":
        min_track_area = 0
    elif direct_mode == "out_only":
        max_in_deg = 3 if has_junc else (2 if allow_bridge else 1)
        min_track_area = (in_pins + max_in_deg - 1) // max_in_deg
    else:
        if has_junc:
            min_track_area = max(
                (in_pins + 2) // 3,
                (out_pins + 2) // 3,
                (in_pins + out_pins + 3) // 4,
            )
        elif allow_bridge:
            min_track_area = max((in_pins + 1) // 2, (out_pins + 1) // 2)
        else:
            min_track_area = max(in_pins, out_pins)

    min_required_area = (
        area_breakdown["body_area"]
        + area_breakdown["fixed_area"]
        + area_breakdown["pole_lb_area"]
        + min_track_area
    )
    if min_required_area > w * h:
        raise ValueError(
            f"刚体与必占格面积超框: 需要至少 {min_required_area} > {w * h}"
        )


def make_problem(
    case: str | int,
    *,
    width: int | None = None,
    height: int | None = None,
    facility_policy: FacilityPolicy | None = None,
    power_policy: PowerPolicy | str = PowerPolicy.SHARED_RELAXED_CUT,
    interface_policy: InterfacePolicy | str = InterfacePolicy.PARALLEL_POOL_JOIN,
    power_mode: str | None = None,
    direct_mode: str = "both",
    allow_boundary_bridge: bool = True,
    gap_index: int = 0,
    core_source_ores: int = 6,
    core_pos: Iterable[int] | None = None,
    core_axis: str = "左右",
    empty_rect: Iterable[int] | None = None,
    boxes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """构造 `"18"` / `"24"` / `"44"` / `"219"` 标准基准题的统一根契约 `q`。"""
    _ = InterfacePolicy(interface_policy) if not isinstance(interface_policy, InterfacePolicy) else interface_policy
    tag = str(case)
    fp = facility_policy or FacilityPolicy()
    if power_mode is not None:
        if power_mode not in POWER_MODES:
            raise ValueError(f"非法 power_mode: {power_mode}")
        pwr_spec: dict[str, Any] = {"mode": power_mode, "fixed_poles": [], "forbidden_poles": []}
    else:
        pwr_spec = default_power_spec(power_policy)
    root_w, root_h = 70, 70

    def full_edge_pin(fid: int, frame: list[int], side: str, io: str, item: str, rate: int) -> dict[str, Any]:
        fx, fy, fw, fh = frame
        lo, hi = (fy, fy + fh - 1) if side in ("左", "右") else (fx, fx + fw - 1)
        return {
            "id": fid,
            "边": side,
            "向": io,
            "货": item,
            "速": rate,
            "段": [lo, hi],
            "格": None,
        }

    if tag in ("18", "24"):
        lines = 3 if tag == "18" else 4
        w = width if width is not None else (20 if lines == 3 else 23)
        h = height if height is not None else (18 if lines == 3 else 24)
        frame = [(root_w - w) // 2, (root_h - h) // 2, w, h]
        specs = {
            "炼蓝铁块": 2 * lines,
            "碎蓝铁块": 2 * lines,
            "研致密蓝铁": lines,
            "炼钢块": lines,
        }
        lanes = (
            [("左", "进", "蓝铁矿", 20)] * (2 * lines)
            + [("上", "进", "砂叶粉末", 20)] * lines
            + [("右", "出", "钢块", 20)] * lines
        )
        pins = [
            full_edge_pin(idx, frame, sd, io, it, rt)
            for idx, (sd, io, it, rt) in enumerate(lanes)
        ]
        q = {
            "根框": [root_w, root_h],
            "框": frame,
            "规格": specs,
            "成品箱": [],
            "墙口": [],
            "空地": [],
            "过界带": pins,
            "供电": dict(pwr_spec),
            "边界规则": default_boundary_rules(
                fp,
                direct_mode=direct_mode,
                allow_boundary_bridge=allow_boundary_bridge,
            ),
        }
        validate_subblock_contract(q)
        return normalize_contract(q)

    if tag == "44":
        w = width if width is not None else 36
        h = height if height is not None else 36
        if not (1 <= w < root_w and 36 <= h <= root_h):
            raise ValueError(f"44 台基准框需满足 1 <= w < 70 且 36 <= h <= 70: {(w, h)}")
        frame = [0, 0, w, h]
        specs = {
            "炼蓝铁块": 12,
            "碎蓝铁块": 12,
            "研致密蓝铁": 6,
            "炼钢块": 6,
            "砂叶整圈种植": 4,
            "砂叶满载采种": 2,
            "砂叶满载粉碎": 2,
        }
        walls = [{"边": "左", "起": 3 * i, "矿": "蓝铁矿"} for i in range(12)]
        pins = [
            full_edge_pin(idx, frame, "右", "出", "钢块", 20) for idx in range(6)
        ]
        q = {
            "根框": [root_w, root_h],
            "框": frame,
            "规格": specs,
            "成品箱": [],
            "墙口": walls,
            "空地": [],
            "过界带": pins,
            "供电": dict(pwr_spec),
            "边界规则": default_boundary_rules(
                fp,
                direct_mode=direct_mode,
                allow_boundary_bridge=allow_boundary_bridge,
            ),
        }
        validate_subblock_contract(q)
        return normalize_contract(q)

    if tag == "219":
        w = width if width is not None else 70
        h = height if height is not None else 70
        if (w, h) != (70, 70):
            raise ValueError(f"219 台全厂根框须为 70x70: {(w, h)}")
        frame = [0, 0, 70, 70]

        if fp.wall_policy == WallPolicy.FIXED_SPEC.value:
            eff_gap_idx = 0
            eff_core_src = 6
        else:
            if not (0 <= gap_index < len(WALL_GAP_LAYOUTS)):
                raise ValueError(f"gap_index 须在 0..46: {gap_index}")
            if not (0 <= core_source_ores <= CORE_OUTLET_TOTAL):
                raise ValueError(f"core_source_ores 须在 0..6: {core_source_ores}")
            eff_gap_idx = gap_index
            eff_core_src = core_source_ores

        layout = WALL_GAP_LAYOUTS[eff_gap_idx]
        eff_core_iron = CORE_OUTLET_TOTAL - eff_core_src
        wall_iron = TOTAL_ORE_DEMAND["蓝铁矿"] - eff_core_iron
        wall_src = TOTAL_ORE_DEMAND["源矿"] - eff_core_src
        ore_seq = ["蓝铁矿"] * wall_iron + ["源矿"] * wall_src
        assert len(ore_seq) == WALL_PORT_TOTAL

        walls = [
            {"边": "左", "起": t, "矿": ore_seq[i]}
            for i, t in enumerate(layout.left_starts)
        ] + [
            {"边": "下", "起": t, "矿": ore_seq[23 + i]}
            for i, t in enumerate(layout.bottom_starts)
        ]

        core_ores = []
        if eff_core_src:
            core_ores.append({"矿": "源矿", "数": eff_core_src})
        if eff_core_iron:
            core_ores.append({"矿": "蓝铁矿", "数": eff_core_iron})

        if boxes is not None:
            chosen_boxes = [
                {"品": str(b["品"]), "带": [(str(it), int(r)) for it, r in b["带"]]}
                for b in boxes
            ]
            # 将未被成品箱承接的剩余成品流量交给核心存货口
            rem_lanes: dict[str, Counter[int]] = {
                "高容谷地电池": Counter([4, 4, 4]),
                "精选荞愈胶囊": Counter([4, 4, 3]),
            }
            if not fp.allow_product_merge:
                for b in chosen_boxes:
                    for it, r in b["带"]:
                        if rem_lanes[it][r] <= 0:
                            raise ValueError(f"成品箱带速无法与未合流原厂成品带匹配: {(it, r)}")
                        rem_lanes[it][r] -= 1
                core_sinks = [
                    {"货": it, "速": r, "数": cnt}
                    for it in PRODUCTS
                    for r, cnt in sorted(rem_lanes[it].items())
                    if cnt > 0
                ]
            else:
                used_rate = Counter()
                for b in chosen_boxes:
                    for it, r in b["带"]:
                        used_rate[it] += r
                core_sinks = []
                for it in PRODUCTS:
                    rem = TARGETS[it] - used_rate[it]
                    if rem < 0:
                        raise ValueError(f"{it} 成品箱总收货速超过目标 {TARGETS[it]}")
                    if rem > 0:
                        core_sinks.append({"货": it, "速": rem, "数": 1})
        elif fp.storage_policy == StoragePolicy.TWO_BOXES.value:
            chosen_boxes = [
                {"品": "高容谷地电池", "带": [("高容谷地电池", 4)] * 3},
                {
                    "品": "精选荞愈胶囊",
                    "带": [("精选荞愈胶囊", 4), ("精选荞愈胶囊", 4), ("精选荞愈胶囊", 3)],
                },
            ]
            core_sinks = []
        else:
            chosen_boxes = []
            core_sinks = [
                {"货": "高容谷地电池", "速": 4, "数": 3},
                {"货": "精选荞愈胶囊", "速": 4, "数": 2},
                {"货": "精选荞愈胶囊", "速": 3, "数": 1},
            ]

        c_xy = list(map(int, core_pos)) if core_pos is not None else None
        core_dict: dict[str, Any] = {
            "左上": c_xy,
            "取货轴": core_axis,
            "出矿": core_ores,
            "收货": core_sinks,
        }
        if empty_rect is None:
            er = [6, 6]
        else:
            er = list(map(int, empty_rect))
            if len(er) == 2:
                if not (6 <= er[0] <= root_w and 6 <= er[1] <= root_h):
                    raise ValueError(f"全局空矩形尺寸须 >=6 且 <=70: {er}")
            elif not empty_rect_valid(
                er,
                (root_w, root_h),
                has_full_walls=True,
                wall_ports=walls,
                core=(core_dict if c_xy is not None else None),
            ):
                raise ValueError(f"全局空矩形违反真规则或撞墙口/核心: {er}")

        q = {
            "根框": [root_w, root_h],
            "框": frame,
            "规格": {k: int(v["台数"]) for k, v in SPECS.items() if int(v["台数"]) > 0},
            "成品箱": chosen_boxes,
            "墙口": walls,
            "核心": core_dict,
            "空地": [er],
            "过界带": [],
            "供电": dict(pwr_spec),
            "边界规则": default_boundary_rules(
                fp,
                direct_mode=direct_mode,
                allow_boundary_bridge=allow_boundary_bridge,
            ),
        }
        validate_subblock_contract(q)
        return normalize_contract(q)

    raise ValueError(f"不支持的基准题编号: {case}（仅支持 '18'/'24'/'44'/'219'）")


def from_legacy_contract(
    p_old: dict[str, Any],
    *,
    direct_mode: str = "out_only",
    allow_boundary_bridge: bool = False,
    power_mode: str = "self_contained",
) -> dict[str, Any]:
    """将旧格式子块合同（局部墙口 `起` / 局部过界带 `格` / `6x6` 空地 `[x, y]`）无损转换为 `#11` 统一全局坐标契约 `q`。"""
    x0, y0, w, h = map(int, p_old["框"])
    root_w, root_h = 70, 70
    specs = {str(k): int(n) for k, n in p_old.get("规格", {}).items() if int(n) > 0}

    boxes: list[dict[str, Any]] = []
    for b in p_old.get("成品箱", []):
        lanes = parse_core_sinks(b.get("收货", []))
        if not lanes:
            continue
        boxes.append({"品": lanes[0][0], "带": lanes})

    walls: list[dict[str, Any]] = []
    for r in p_old.get("墙口", []):
        side = str(r["边"])
        base = y0 if side == "左" else x0
        start = int(r["起"])
        cnt = int(r.get("数", 1))
        for j in range(cnt):
            walls.append({"边": side, "起": base + start + 3 * j, "矿": str(r["矿"])})

    empty_list: list[list[int]] = []
    if "空地" in p_old and p_old["空地"] is not None:
        er = list(p_old["空地"])
        if len(er) == 2:
            empty_list = clip_empty_rect([int(er[0]), int(er[1]), 6, 6], [x0, y0, w, h])
        else:
            empty_list = clip_empty_rect(er, [x0, y0, w, h])

    pins: list[dict[str, Any]] = []
    for idx, r in enumerate(p_old.get("过界带", [])):
        side = str(r["边"])
        base = y0 if side in ("左", "右") else x0
        span = h if side in ("左", "右") else w
        if "格" in r and r["格"] is not None:
            g_slot = base + int(r["格"])
            seg = [g_slot, g_slot]
        elif "位置" in r and r["位置"] is not None:
            gx, gy = map(int, r["位置"])
            g_slot = gy if side in ("左", "右") else gx
            seg = [g_slot, g_slot]
        else:
            g_slot = None
            seg = [base, base + span - 1]
        pins.append(
            {
                "id": idx,
                "边": side,
                "向": str(r["向"]),
                "货": str(r["货"]),
                "速": int(r["速"]),
                "段": seg,
                "格": g_slot,
            }
        )

    fixed_poles = [[int(px), int(py)] for px, py in p_old.get("现有桩", [])]
    eff_pmode = (
        "relaxed_ignore"
        if not p_old.get("允许新桩", True) and not fixed_poles
        else power_mode
    )

    q: dict[str, Any] = {
        "根框": [root_w, root_h],
        "框": [x0, y0, w, h],
        "规格": specs,
        "成品箱": boxes,
        "墙口": walls,
        "空地": empty_list,
        "过界带": pins,
        "供电": {
            "mode": eff_pmode,
            "fixed_poles": fixed_poles,
            "forbidden_poles": [],
        },
        "边界规则": {
            "direct_mode": direct_mode,
            "allow_boundary_bridge": bool(allow_boundary_bridge),
            "allow_product_merge": False,
            "half_leaf_three_way": False,
            "forbid_mouth_cells": [],
        },
    }

    if "核心" in p_old and p_old["核心"] is not None:
        c = p_old["核心"]
        cpos = [int(c["位置"][0]), int(c["位置"][1])]
        axes = [str(c["出矿轴"])] if "出矿轴" in c else ["左右", "上下"]
        chosen_axis = axes[0]
        for ax in axes:
            q["核心"] = {
                "左上": cpos,
                "取货轴": ax,
                "出矿": list(c.get("出矿", [])),
                "收货": list(c.get("收货", [])),
            }
            if core_bound_valid(q):
                chosen_axis = ax
                break
        q["核心"]["取货轴"] = chosen_axis

    return normalize_contract(q)
