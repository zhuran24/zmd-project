"""从规格清单构造四道基准题。是否把某项选择交给分块器，显式写在策略里。"""

from functools import lru_cache

from .catalog import SPECS, RATE, PRODUCTS, BASE_SIDE, WALL_LENGTH, WALLS_PER_SIDE
from .contract import BlockContract, Core, Pin, Rect, Wall, Count, CoreOutput, Lane
from .validate import validate


def wall_order():
    """沿左上到左下再到右下，依次给每段编号。起点还没计入空隙的偏移。"""
    for side in ("左", "下"):
        for i in range(WALLS_PER_SIDE):
            yield side, WALL_LENGTH * i


@lru_cache(maxsize=1)
def wall_layouts() -> tuple[tuple[Wall, ...], ...]:
    """左墙和底墙共 139 格，46 个口占 138 格。缺口之后的口均前移一格。"""
    order = tuple(wall_order())
    return tuple(
        tuple(
            Wall(side, start + (1 if index >= gap else 0))
            for index, (side, start) in enumerate(order)
        )
        for gap in range(len(order) + 1)
    )


def _steel(n: int, frame: Rect) -> BlockContract:
    count = {18: 3, 24: 4, 44: 6}[n]
    specs = {"炼蓝铁块": 2 * count, "碎蓝铁块": 2 * count, "炼钢块": count, "研致密蓝铁": count}
    pins = []
    walls = ()

    def add(side, io, item, amount):
        for _ in range(amount):
            pins.append(Pin(len(pins), side, io, item, RATE, *frame.span(side)))

    if n == 44:
        specs.update(砂叶整圈种植=4, 砂叶满载采种=2, 砂叶满载粉碎=2)
        walls = tuple(Wall("左", i * WALL_LENGTH, "蓝铁矿") for i in range(12))
    else:
        add("左", "进", "蓝铁矿", 2 * count)
        add("上", "进", "砂叶粉末", count)
    add("右", "出", "钢块", count)
    return BlockContract(
        frame,
        specs=tuple(Count(k, n) for k, n in sorted(specs.items())),
        pins=tuple(pins),
        walls=walls,
    )


def problem(
    case: int,
    *,
    width: int | None = None,
    height: int | None = None,
    target: tuple[int, int] = (6, 6),
) -> BlockContract:
    """44 台默认取已知能摆的 28×36。219 台的根位置和留空位置尚未选择。"""
    case = int(case)
    if case == 219:
        if width not in (None, BASE_SIDE) or height not in (None, BASE_SIDE):
            raise ValueError("219 台的基地是 70×70")
        specs = tuple(sorted(Count(k, r["台数"]) for k, r in SPECS.items()))
        ends = tuple(
            Lane(it, rate)
            for k, n in specs
            for it, _, rates in SPECS[k]["出货"]
            if it in PRODUCTS
            for rate in rates
            for _ in range(n)
        )
        # 传入的初始位置在两墙交角。只有显式开放 gap 时才可由模型改选。
        q = BlockContract(
            Rect(0, 0, BASE_SIDE, BASE_SIDE),
            specs=specs,
            walls=wall_layouts()[WALLS_PER_SIDE],
            quota=(Count("源矿", 12), Count("蓝铁矿", 34)),
            core=Core(None, "左右", (CoreOutput(None, "源矿", 6),), ends),
            target=target,
        )
    elif case in (18, 24, 44):
        w, h = {18: (20, 18), 24: (23, 24), 44: (28, 36)}[case]
        w = w if width is None else width
        h = h if height is None else height
        x, y = (0, 0) if case == 44 else ((BASE_SIDE - w) // 2, (BASE_SIDE - h) // 2)
        q = _steel(case, Rect(x, y, w, h))
    else:
        raise ValueError(f"未知题目 {case}")
    validate(q)
    return q
