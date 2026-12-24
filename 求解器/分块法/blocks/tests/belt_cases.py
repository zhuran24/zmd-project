"""测试用的一格直带、两段接缝。每个外口各传一条源矿满带。"""
from blocks.contract import BlockContract, Contact, GridLayout, Pin, Rect, Unit
from blocks.partition import Exchange, Region, split


def corridor(x=5, y=8):
    return BlockContract(
        Rect(x, y, 1, 1),
        pins=(Pin(20, "左", "进", "源矿", 20, y, y), Pin(21, "右", "出", "源矿", 20, y, y)),
    )


def belt():
    return GridLayout(
        units=(Unit(("传送带", "左", "右"), (5, 8)),),
        pins=(Contact(20, 8, "传送带"), Contact(21, 8, "传送带")),
        occupied_cells=((5, 8),),
    )


def straight_seam():
    q = BlockContract(Rect(5, 8, 2, 1), pins=corridor().pins)
    plan = split(
        q, (Region(Rect(5, 8, 1, 1)), Region(Rect(6, 8, 1, 1))),
        (Exchange(0, 1, "源矿", 20, 1),), (0, 1),
    )
    pictures = tuple(
        GridLayout(
            units=(Unit(("传送带", "左", "右"), (child.frame.x, 8)),),
            pins=tuple(Contact(p.id, 8, "传送带") for p in child.pins),
            occupied_cells=((child.frame.x, 8),),
        )
        for child in plan.children
    )
    return plan, pictures
