"""题目采用的单线生产规格。整数 20 表示每 tick 一件。"""

from collections import Counter
import json
from pathlib import Path

# 《游戏规则》基地、制造单位、仓储单位、供电单位，均按格计。
BASE_SIDE = 70
MIN_EMPTY_SIDE = 6  # 《求解任务》要求空矩形短边至少 6 格。
CORE_SIDE = 9
CORE_INPUTS_MAX = 14
CORE_OUTLET_OFFSETS = (1, 4, 7)
CORE_OUTPUTS_MAX = 2 * len(CORE_OUTLET_OFFSETS)
WALL_LENGTH = 3
WALLS_PER_SIDE = BASE_SIDE // WALL_LENGTH
POLE_SIDE = 2
POLE_REACH = 12
POLE_MARGIN = (POLE_REACH - POLE_SIDE) // 2
BOX_SIDE = 3
STOCK_PER_SLOT = 50
BOX_SLOTS = 6
DUAL_SLOT_MACHINES = ("研磨机", "封装机", "灌装机")

CATALOG_PATH = Path(__file__).resolve().parents[1] / "规格清单" / "规格表.json"
_catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
RATE = _catalog["速率单位"]
SPECS = {r["编号"]: r for r in _catalog["制造规格"]}
TARGET_RATES = dict(_catalog["目标"])
PRODUCTS = tuple(TARGET_RATES)
ORES = ("源矿", "蓝铁矿")
TRANSPORT = frozenset(("传送带", "分流器", "汇流器", "物品准入口", "桥接器"))
MACHINE_SIZES = {
    **dict.fromkeys(("粉碎机", "精炼炉", "配件机", "塑形机"), (3, 3)),
    **dict.fromkeys(("采种机", "种植机"), (5, 5)),
    **dict.fromkeys(DUAL_SLOT_MACHINES, (6, 4)),
}
SIZES = {
    **MACHINE_SIZES,
    "协议储存箱": (BOX_SIDE, BOX_SIDE),
    "协议核心": (CORE_SIDE, CORE_SIDE),
    "供电桩": (POLE_SIDE, POLE_SIDE),
    "仓库取货口": (WALL_LENGTH, 1),
}
ITEMS = frozenset(
    item for row in SPECS.values() for side in ("进货", "出货") for item, _, _ in row[side]
)


def size(name: str) -> tuple[int, int]:
    return SIZES[SPECS[name]["机型"]]


def lanes(name: str, side: str) -> tuple[tuple[str, int], ...]:
    return tuple((item, r) for item, _, rates in SPECS[name][side] for r in rates)


def machine_balance(specs: tuple[tuple[str, int], ...]) -> Counter:
    """按物料核总量。只在此处对实际生产量求差，不对接线做抵消。"""
    result = Counter()
    for name, n in specs:
        for side, sign in (("进货", -1), ("出货", 1)):
            for item, total, _ in SPECS[name][side]:
                result[item] += n * total * sign
    return result
