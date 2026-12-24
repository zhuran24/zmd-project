"""整厂授予的选址范围和每次尝试的具体位姿。题面、缓存和割始终使用具体值。"""

from __future__ import annotations

from dataclasses import dataclass
from random import Random

from .spec import WALL_PORT_TOTAL, empty_rect_valid, parse_core_ores, validate_subblock_contract


@dataclass(frozen=True)
class Mobility:
    core: bool = False
    reserve_size: tuple[int, int] | None = None
    full_walls: bool = False

    @property
    def active(self):
        return self.core or self.reserve_size is not None

    @classmethod
    def from_request(cls, request, target=None, *, resolved=None):
        """只有初始请求能授予自由度。固定坐标优先，之后切块只能缩小范围。"""
        core = request.get("核心")
        empty = request.get("空地") or []
        rect = empty[0] if len(empty) == 1 else None
        if (rect is None or len(rect) == 2) and target is not None:
            rect = target
        size = None
        if len(empty) <= 1 and rect and len(rect) == 2:
            placed = (resolved or {}).get("空地") or [rect]
            size = tuple(placed[0][-2:])
        return cls(core is not None and core.get("左上") is None, size,
                   len(request.get("墙口", ())) == WALL_PORT_TOTAL)

    def for_block(self, q):
        if not self.active:
            return self
        whole = q.get("空地") or []
        keep = len(whole) == 1 and tuple(whole[0][2:]) == self.reserve_size
        return Mobility(self.core and "核心" in q, self.reserve_size if keep else None, self.full_walls)


FIXED = Mobility()


@dataclass(frozen=True)
class Placement:
    core: tuple[int, int, str] | None = None
    reserve: tuple[int, int, int, int] | None = None

    @classmethod
    def read(cls, q, mobility):
        core = q.get("核心")
        return cls(
            (*core["左上"], core["取货轴"]) if mobility.core else None,
            tuple(q["空地"][0]) if mobility.reserve_size else None,
        )

    @classmethod
    def sample(cls, q, mobility, seed):
        """一次原生搜索的起点。位姿仍可在同一个退火状态中改变。"""
        rng = Random(seed)
        x, y, w, h = q["框"]
        core = reserve = None
        if mobility.core:
            fixed = any(side for side, _, _ in parse_core_ores(q["核心"]["出矿"]))
            axis = q["核心"]["取货轴"] if fixed else rng.choice(("上下", "左右"))
            core = (x + rng.randrange(w - 8), y + rng.randrange(h - 8), axis)
        if mobility.reserve_size:
            a, b = mobility.reserve_size
            reserve = (x + rng.randrange(w-a+1), y + rng.randrange(h-b+1), a, b)
        return cls(core, reserve)

    @classmethod
    def from_native(cls, bodies, mobility):
        core = reserve = None
        if mobility.core:
            unit = next(b for b in bodies if b["kind"] == "协议核心")
            core = (unit["x"], unit["y"], unit["axis"])
        if mobility.reserve_size:
            unit = next(b for b in bodies if b.get("reserve_index") == 0)
            reserve = (unit["x"], unit["y"], *mobility.reserve_size)
        return cls(core, reserve)

    def checked(self, q, mobility):
        result = self.apply(q)
        validate_subblock_contract(result)
        if self.reserve and mobility.full_walls and not empty_rect_valid(
            self.reserve, tuple(q["根框"]), has_full_walls=True,
            wall_ports=q["墙口"], core=result.get("核心"),
        ):
            raise ValueError("自由空地挡住取货墙")
        return result

    def apply(self, q):
        # 保留本次拼口要求和父层全部流量合同，不把子块的临时限制抄到父块。
        result = dict(q)
        if self.core:
            x, y, axis = self.core
            result["核心"] = dict(q["核心"], 左上=[x, y], 取货轴=axis)
        if self.reserve:
            result["空地"] = [list(self.reserve)]
        return result


def resolved_contracts(parent, blocks, witnesses):
    """将选中见证携带的实际位姿逐层写回，未选中的候选不改变题面。"""
    resolved = parent
    children = list(blocks)
    for i, wit in enumerate(witnesses):
        pose = getattr(wit, "placement", None)
        if pose is not None:
            children[i] = pose.apply(blocks[i])
            resolved = pose.apply(resolved)
    if resolved is not parent:
        validate_subblock_contract(resolved)
        if (resolved["框"] == [0, 0, *resolved["根框"]]
                and len(resolved["墙口"]) == WALL_PORT_TOTAL and resolved["空地"]
                and not empty_rect_valid(resolved["空地"][0], tuple(resolved["根框"]),
                                         wall_ports=resolved["墙口"], core=resolved.get("核心"))):
            raise ValueError("重选后的空地与整厂设施冲突")
    return resolved, children
