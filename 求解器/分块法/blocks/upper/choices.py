"""显式的研究选项。普通导入题的已给决定一律固定。"""

from dataclasses import dataclass, replace
from typing import Literal

from ..catalog import BASE_SIDE, WALLS_PER_SIDE, CORE_OUTPUTS_MAX, PRODUCTS
from ..cases import wall_layouts
from ..contract import BlockContract
from ..flow import balance
from ..validate import require, validate


@dataclass(frozen=True, slots=True)
class Choices:
    cap: int | None = None
    move_core: bool = False
    turn_core: bool = False
    move_reserve: bool = False
    wall_gap: bool = False
    ore_split: bool = False
    product_sinks: Literal["fixed", "free", "core", "boxes"] = "fixed"
    # 关闭时主动缩小非成品带速目录。穷尽这个目录也不能否决父题。
    all_rates: bool = True
    encoding: Literal["totals", "lanes"] = "totals"

    @classmethod
    def factory(cls, **options):
        return cls(
            move_core=True,
            turn_core=True,
            wall_gap=True,
            ore_split=True,
            product_sinks="free",
            **options
        )

    def __post_init__(self):
        if self.encoding not in ("totals", "lanes"):
            raise ValueError("未知带速表示")
        if self.cap is not None and self.cap < 0:
            raise ValueError("台数预算不能为负")
        if self.product_sinks not in ("fixed", "free", "core", "boxes"):
            raise ValueError("成品收口策略无效")
        if type(self.all_rates) is not bool:
            raise ValueError("带速开关必须为布尔值")

    def validate(self, q: BlockContract):
        if self.turn_core and q.core and any(sd for sd, _, _ in q.core.outputs):
            raise ValueError("有指定出矿面的核心不能转轴")
        if self.move_reserve and (len(q.reserves) != 1 or q.target):
            raise ValueError("只有未切开的单个空地可以整体重新选址")
        if self.ore_split or self.wall_gap or self.product_sinks != "fixed":
            if q.frame != (0, 0, BASE_SIDE, BASE_SIDE) or not q.core or q.machines != 219:
                raise ValueError("整厂设施选择只用于 219 台整厂")
            if len(q.walls) != 2 * WALLS_PER_SIDE or q.quota is None:
                raise ValueError("整厂设施选择需要 46 槽及矿种总额")
            if self.ore_split:
                require(not any(s.side for s in q.core.outputs), "已指定出矿面，不能重新分矿")
                require(
                    sum(s.count for s in q.core.outputs) == CORE_OUTPUTS_MAX, "整厂核心须开全六口"
                )

    def check_selection(self, request: BlockContract, actual: BlockContract) -> None:
        """从入口题复核已确定的设施，防止仅对解码器改写后的父题自证。"""
        self.validate(request)
        validate(actual)
        require(actual.target is None, "空地未选址")
        require(balance(request) == balance(actual), "改变了物料总额")
        expected = request
        if request.target or self.move_reserve:
            fixed = () if self.move_reserve else request.reserves
            size = request.target or request.reserves[0][2:]
            require(
                actual.reserves[:-1] == fixed
                and actual.reserves
                and actual.reserves[-1][2:] == size,
                "空地尺寸或固定位置被改变",
            )
            expected = replace(expected, reserves=actual.reserves, target=None)
        if self.wall_gap:
            require(actual.walls in wall_layouts(), "墙口不属于合法的缺口排布")
            expected = replace(expected, walls=actual.walls)
        core = request.core
        if core is not None:
            chosen = actual.core
            require(chosen and chosen.xy is not None, "核心未选址")
            if self.move_core or core.xy is None:
                core = replace(core, xy=chosen.xy)
            if self.turn_core:
                core = replace(core, axis=chosen.axis)
            if self.ore_split:
                require(
                    sum(s.count for s in chosen.outputs) == CORE_OUTPUTS_MAX
                    and all(not s.side for s in chosen.outputs),
                    "核心矿口分配不符",
                )
                expected = replace(expected, quota=actual.quota)
                core = replace(core, outputs=chosen.outputs)
            if self.product_sinks != "fixed":
                require(all(lane.item in PRODUCTS for lane in chosen.inputs), "核心收货物品有误")
                if self.product_sinks == "core":
                    require(not actual.boxes, "核心专收模式多出成品箱")
                if self.product_sinks == "boxes":
                    require(not chosen.inputs, "专箱模式不允许核心收货")
                expected = replace(expected, boxes=actual.boxes)
                core = replace(core, inputs=chosen.inputs)
            expected = replace(expected, core=core)
        require(expected == actual, "选址或分配改变了上级未授权调整的条件")
