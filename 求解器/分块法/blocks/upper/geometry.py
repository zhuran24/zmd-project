"""铺满矩形和公边的几何。只允许靠边交换，不预设横切、竖切或面积比例。"""

from dataclasses import dataclass
from ortools.sat.python import cp_model as cp

from ..catalog import BASE_SIDE
from ..contract import Rect


class Model:
    """每次枚举只排除真实决定。中间计算的辅助变量没有独立的决策权。"""

    def __init__(self):
        self.cp = cp.CpModel()
        self.decisions: list[cp.IntVar] = []

    def choose(self, low, high, name):
        v = self.cp.new_int_var(low, high, name)
        if low < high:
            self.decisions.append(v)
        return v

    def owner(self, n, name):
        flags = [self.choose(0, 1, f"{name}/{i}") for i in range(n)]
        self.cp.add_exactly_one(flags)
        return flags

    def when(self, flag, variable, maximum):
        """把一个共享数量只记到唯一持有者的账上。"""
        if isinstance(variable, int):
            return flag * variable
        owned = self.cp.new_int_var(0, maximum, "")
        self.cp.add(owned == variable).only_enforce_if(flag)
        self.cp.add(owned == 0).only_enforce_if(~flag)
        return owned

    def le(self, a, b):
        flag = self.cp.new_bool_var("")
        self.cp.add(a <= b).only_enforce_if(flag)
        self.cp.add(a > b).only_enforce_if(~flag)
        return flag


@dataclass(frozen=True)
class Frame:
    x: cp.IntVar
    y: cp.IntVar
    w: cp.IntVar
    h: cp.IntVar
    right: cp.IntVar
    bottom: cp.IntVar
    area: cp.IntVar

    def read(self, value):
        return Rect(value(self.x), value(self.y), value(self.w), value(self.h))

    def contain(self, model, x, y, w, h, active):
        for clause in (self.x <= x, self.y <= y, self.right >= x + w, self.bottom >= y + h):
            model.add(clause).only_enforce_if(active)

    def touch(self, model, parent, pin, active):
        lo, hi = pin.window
        face = {
            "左": self.x == parent.x,
            "右": self.right == parent.right,
            "上": self.y == parent.y,
            "下": self.bottom == parent.bottom,
        }[pin.side]
        a, b = (self.y, self.bottom) if pin.side in ("左", "右") else (self.x, self.right)
        for clause in (face, a <= hi, b >= lo + 1):
            model.add(clause).only_enforce_if(active)


def tile(m: Model, parent: Rect, n: int) -> list[Frame]:
    model = m.cp
    boxes, horizontal, vertical = [], [], []
    for i in range(n):
        x = m.choose(parent.x, parent.right - 1, f"x{i}")
        y = m.choose(parent.y, parent.bottom - 1, f"y{i}")
        w = m.choose(1, parent.w, f"w{i}")
        h = m.choose(1, parent.h, f"h{i}")
        r = model.new_int_var(parent.x + 1, parent.right, "")
        b = model.new_int_var(parent.y + 1, parent.bottom, "")
        horizontal.append(model.new_interval_var(x, w, r, ""))
        vertical.append(model.new_interval_var(y, h, b, ""))
        area = model.new_int_var(1, parent.area, "")
        model.add_multiplication_equality(area, [w, h])
        boxes.append(Frame(x, y, w, h, r, b, area))
    model.add_no_overlap_2d(horizontal, vertical)
    model.add(sum(b.area for b in boxes) == parent.area)
    # 这些编号只用来传递决定。按左上角先横后纵排序，消除交换名字的重复。
    for a, b in zip(boxes, boxes[1:]):
        model.add(parent.h * a.x + a.y < parent.h * b.x + b.y)
    model.add(boxes[0].x == parent.x)
    model.add(boxes[0].y == parent.y)
    return boxes


def constrain_edge(m: Model, a: Frame, b: Frame, totals, allow_bridge):
    """按游戏规则第 22、83 行，桥对桥同一格边可双向接通。同向仍然独占。"""
    count = sum(totals)
    capacity_demands = totals if allow_bridge else [count]
    flags = [m.cp.new_bool_var("") for _ in range(3)]
    m.cp.add_at_most_one(flags)
    for flag, touch, lo, hi, other_lo, other_hi in (
        (flags[0], a.right == b.x, a.y, a.bottom, b.y, b.bottom),
        (flags[1], a.bottom == b.y, a.x, a.right, b.x, b.right),
        (flags[2], b.bottom == a.y, a.x, a.right, b.x, b.right),
    ):
        # 排序保证 b 不在 a 左边。min(hi) - max(lo) 等价于四条差约束。
        m.cp.add(touch).only_enforce_if(flag)
        for start in (lo, other_lo):
            for end in (hi, other_hi):
                for needed in capacity_demands:
                    m.cp.add(end - start >= needed).only_enforce_if(flag)
        m.cp.add(count > 0).only_enforce_if(flag)
    m.cp.add(count == 0).only_enforce_if([~f for f in flags])


def intersection_area(model, frame: Frame, rect, parent: Rect):
    def overlap(a, b, c, d):
        length = model.new_int_var(0, max(parent.w, parent.h), "")
        # 各轴交集的长度取四种端点差的最小值，再向零截断。
        delta = model.new_int_var(-BASE_SIDE, BASE_SIDE, "")
        model.add_min_equality(delta, [b - a, b - c, d - a, d - c])
        model.add_max_equality(length, [0, delta])
        return length

    x, y, w, h = rect
    dx = overlap(frame.x, frame.right, x, x + w)
    dy = overlap(frame.y, frame.bottom, y, y + h)
    area = model.new_int_var(0, parent.area, "")
    model.add_multiplication_equality(area, [dx, dy])
    return area
