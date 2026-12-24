"""一次原生构造的局部状态。编号就是实体入表的顺序，初摆和布线均沿用。"""

from dataclasses import dataclass, field
from typing import NamedTuple

from ..catalog import SIZES, TRANSPORT
from ..contract import Point, Rect


class SearchMiss(Exception):
    """这次构造没有交出候选图，不能据此判定原题无解。"""


@dataclass(slots=True)
class Body:
    kind: str
    name: str
    x: int = 0
    y: int = 0
    d: int = 0
    attributes: dict = field(default_factory=dict)

    @classmethod
    def at(cls, frame: Rect, xy: Point, kind: str, name: str, d: int = 0, **attributes):
        """所有固定实体在入表时从合同全局格转成布线器的框内格。"""
        x, y = xy
        return cls(kind, name, x - frame.x, y - frame.y, d, attributes)

    @property
    def size(self) -> Point:
        """向上时的尺寸。虚拟边口以第一维记录可选跨度。"""
        if "dimensions" in self.attributes:
            return tuple(self.attributes["dimensions"])
        if self.kind == "核口" or self.kind in TRANSPORT:
            return 1, 1
        return SIZES[self.kind]

    @property
    def rect(self) -> Rect:
        w, h = self.size
        return Rect(self.x, self.y, h, w) if self.d % 2 else Rect(self.x, self.y, w, h)

    @property
    def spec(self) -> str:
        return self.attributes.get("spec", "")


class Wire(NamedTuple):
    src: int
    dst: int
    item: str
    rate: int


class Network(NamedTuple):
    bodies: list[Body]
    wires: list[Wire]
    fixed: int  # 前 fixed 个实体不参与初摆移动，虚拟边口只牵引、不占地。
