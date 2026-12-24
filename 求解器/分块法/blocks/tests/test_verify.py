"""针对 blocks.verify (check / combine) 的静态规则、闲置墙槽、框外压口、非等分分流与双轴桥拼接测试。"""
from dataclasses import replace
import pytest

from blocks.contract import (
    BlockContract,
    Box,
    Contact,
    Core,
    Count,
    GridLayout,
    Lane,
    Net,
    Pin,
    Power,
    Rect,
    Rules,
    Unit,
    Wall,
)
from blocks.engine import realized
from blocks.lower import solve
from blocks.verify import VerifyUndecidedError, check, combine, verdict
from blocks.verify.geometry import find_empty_rect, parse_unit


def test_non_equal_splitter_passes_static_check():
    """静态校验只核对标注流量守恒，允许分流器 7 -> 3 + 4 非等分支路通过。"""
    q = BlockContract(
        frame=Rect(10, 10, 3, 3),
        pins=(
            Pin(0, "左", "进", "高容谷地电池", 7, 11, 11, 11),
            Pin(1, "右", "出", "高容谷地电池", 3, 11, 11, 11),
            Pin(2, "下", "出", "高容谷地电池", 4, 11, 11, 11),
        ),
        power=Power("relaxed_ignore"),
    )
    layout = GridLayout(
        units=(
            Unit(("传送带", "左", "右"), (10, 11)),
            Unit(("分流器", "左"), (11, 11)),
            Unit(("传送带", "左", "右"), (12, 11)),
            Unit(("传送带", "上", "下"), (11, 12)),
        ),
        pins=(
            Contact(0, 11, "传送带"),
            Contact(1, 11, "传送带"),
            Contact(2, 11, "传送带"),
        ),
    )
    check(q, layout)


def test_product_merge_respects_rule_switch():
    """allow_product_merge=False 时禁止成品多路汇流，True 时允许。"""
    base_q = BlockContract(
        frame=Rect(10, 10, 3, 3),
        pins=(
            Pin(0, "左", "进", "精选荞愈胶囊", 4, 11, 11, 11),
            Pin(1, "上", "进", "精选荞愈胶囊", 6, 11, 11, 11),
            Pin(2, "右", "出", "精选荞愈胶囊", 10, 11, 11, 11),
        ),
        power=Power("relaxed_ignore"),
        rules=Rules(allow_product_merge=False),
    )
    layout = GridLayout(
        units=(
            Unit(("传送带", "左", "右"), (10, 11)),
            Unit(("传送带", "上", "下"), (11, 10)),
            Unit(("汇流器", "右"), (11, 11)),
            Unit(("传送带", "左", "右"), (12, 11)),
        ),
        pins=(
            Contact(0, 11, "传送带"),
            Contact(1, 11, "传送带"),
            Contact(2, 11, "传送带"),
        ),
    )
    with pytest.raises(ValueError, match="不满足题目物料速率守恒或端口配额约束"):
        check(base_q, layout)

    check(replace(base_q, rules=Rules(allow_product_merge=True)), layout)


def test_external_pole_blocking_pin_outside_mouth_is_rejected():
    """供电桩占用边口框外邻格时，check 必须拒绝（try_poles 反例）。"""
    q = BlockContract(
        frame=Rect(10, 10, 4, 4),
        specs=(Count("碎蓝铁块", 1),),
        pins=(
            Pin(0, "左", "进", "蓝铁块", 20, 11, 11, 11),
            Pin(1, "右", "出", "蓝铁粉末", 20, 11, 11, 11),
        ),
        power=Power("relaxed_shared_pool"),
    )
    units = (
        Unit(("制造", "粉碎机", "右"), (10, 10), "m1", "碎蓝铁块"),
        Unit(("传送带", "左", "右"), (13, 11)),
    )
    contacts = (Contact(0, 11, "制造"), Contact(1, 11, "传送带"))

    # 合法框外桩 (10, 8) 不压左口外格 (9, 11) 也不压右口外格 (14, 11)
    check(q, GridLayout(units=units, pins=contacts, poles=((10, 8),)))

    # 非法框外桩 (8, 10) 占据 {8,9}×{10,11}，压住左口外邻格 (9, 11)
    with pytest.raises(ValueError, match="框外邻格"):
        check(q, GridLayout(units=units, pins=contacts, poles=((8, 10),)))


def test_idle_wall_slot_cannot_be_occupied():
    """未分配矿种的闲置墙口槽仍占据 1×3 / 3×1 物理空间，不允许摆传送带或机器（try_walls 反例）。"""
    q = BlockContract(
        frame=Rect(0, 10, 4, 6),
        walls=(Wall("左", 10, "源矿"), Wall("左", 13, None)),
        pins=(Pin(0, "右", "出", "源矿", 20, 11, 14),),
        power=Power("relaxed_ignore"),
    )
    good = GridLayout(
        units=(
            Unit(("仓库取货口", "右"), (0, 10), "w1"),
            Unit(("传送带", "左", "右"), (1, 11)),
            Unit(("传送带", "左", "右"), (2, 11)),
            Unit(("传送带", "左", "右"), (3, 11)),
        ),
        pins=(Contact(0, 11, "传送带"),),
        opening=(("指向", "w1", 1, "源矿"),),
    )
    check(q, good)

    # 在闲置墙口 (0, 13..15) 上非法放一条无关死带或绕行带
    bad = GridLayout(
        units=(
            Unit(("仓库取货口", "右"), (0, 10), "w1"),
            Unit(("传送带", "左", "下"), (1, 11)),
            Unit(("传送带", "上", "下"), (1, 12)),
            Unit(("传送带", "上", "左"), (1, 13)),
            Unit(("传送带", "右", "下"), (0, 13)),
            Unit(("传送带", "上", "右"), (0, 14)),
            Unit(("传送带", "左", "右"), (1, 14)),
            Unit(("传送带", "左", "右"), (2, 14)),
            Unit(("传送带", "左", "右"), (3, 14)),
        ),
        pins=(Contact(0, 14, "传送带"),),
        opening=(("指向", "w1", 1, "源矿"),),
    )
    with pytest.raises(ValueError, match="闲置墙口槽"):
        check(q, bad)


def test_combine_supports_bidirectional_bridge_across_single_seam_cell():
    """两相邻子块在同一公边格两侧均摆桥接器时，支持同格一进一出双向穿越合并。"""
    parent = BlockContract(
        frame=Rect(10, 10, 4, 1),
        pins=(
            Pin(0, "左", "进", "源矿", 20, 10, 10, 10),
            Pin(1, "左", "出", "蓝铁矿", 20, 10, 10, 10),
            Pin(2, "右", "出", "源矿", 20, 10, 10, 10),
            Pin(3, "右", "进", "蓝铁矿", 20, 10, 10, 10),
        ),
        power=Power("relaxed_ignore"),
    )
    left_q = BlockContract(
        frame=Rect(10, 10, 2, 1),
        pins=(
            Pin(0, "左", "进", "源矿", 20, 10, 10, 10),
            Pin(1, "左", "出", "蓝铁矿", 20, 10, 10, 10),
            Pin(100, "右", "出", "源矿", 20, 10, 10, 10),
            Pin(101, "右", "进", "蓝铁矿", 20, 10, 10, 10),
        ),
        power=Power("relaxed_ignore"),
    )
    right_q = BlockContract(
        frame=Rect(12, 10, 2, 1),
        pins=(
            Pin(100, "左", "进", "源矿", 20, 10, 10, 10),
            Pin(101, "左", "出", "蓝铁矿", 20, 10, 10, 10),
            Pin(2, "右", "出", "源矿", 20, 10, 10, 10),
            Pin(3, "右", "进", "蓝铁矿", 20, 10, 10, 10),
        ),
        power=Power("relaxed_ignore"),
    )
    left_l = GridLayout(
        units=(Unit(("桥接器", "右"), (10, 10)), Unit(("桥接器", "右"), (11, 10))),
        pins=(Contact(0, 10, "桥接器"), Contact(1, 10, "桥接器"), Contact(100, 10, "桥接器"), Contact(101, 10, "桥接器")),
    )
    right_l = GridLayout(
        units=(Unit(("桥接器", "右"), (12, 10)), Unit(("桥接器", "右"), (13, 10))),
        pins=(Contact(100, 10, "桥接器"), Contact(101, 10, "桥接器"), Contact(2, 10, "桥接器"), Contact(3, 10, "桥接器")),
    )
    merged = combine(parent, (left_q, right_q), (left_l, right_l), poles=())
    assert len(merged.units) == 4
    assert len(merged.pins) == 4


def test_storage_box_accidental_output_drain_is_rejected():
    """协议储存箱的出货侧一旦碰到邻接运输件入口会导致成品外泄，check 必须拦截。"""
    q = BlockContract(
        frame=Rect(10, 10, 5, 3),
        boxes=(Box("高容谷地电池", (20,)),),
        pins=(
            Pin(0, "左", "进", "高容谷地电池", 20, 11, 11, 11),
            Pin(1, "上", "进", "源矿", 20, 14, 14, 14),
            Pin(2, "下", "出", "源矿", 20, 14, 14, 14),
        ),
        power=Power("relaxed_ignore"),
    )
    # 储存箱在 (11,10..12) 朝右，右侧 (14,11) 摆了朝下汇流器（左侧进端口意外接通箱出货口，且自身直通下口）
    bad = GridLayout(
        units=(
            Unit(("传送带", "左", "右"), (10, 11)),
            Unit(("协议储存箱", "右"), (11, 10), "b1"),
            Unit(("传送带", "上", "下"), (14, 10)),
            Unit(("汇流器", "下"), (14, 11)),
            Unit(("传送带", "上", "下"), (14, 12)),
        ),
        pins=(
            Contact(0, 11, "传送带"),
            Contact(1, 14, "传送带"),
            Contact(2, 14, "传送带"),
        ),
        opening=(("仓储模式", "b1", False),),
    )
    with pytest.raises(ValueError, match="出货侧首跳可放行箱内/预装货种导致外泄"):
        check(q, bad)


def test_annotated_nets_reject_fake_endpoint_or_wrong_item():
    """带 Net 标注时逐边直接核对：虚构端点、错误货种或不守恒速率必须直接判错，不靠 CP 猜流掩盖。"""
    q = BlockContract(
        frame=Rect(10, 10, 3, 1),
        pins=(
            Pin(0, "左", "进", "源矿", 20, 10, 10, 10),
            Pin(1, "右", "出", "源矿", 20, 10, 10, 10),
        ),
        power=Power("relaxed_ignore"),
    )
    units = (
        Unit(("传送带", "左", "右"), (10, 10)),
        Unit(("传送带", "左", "右"), (11, 10)),
        Unit(("传送带", "左", "右"), (12, 10)),
    )
    contacts = (Contact(0, 10, "传送带"), Contact(1, 10, "传送带"))

    # 正确标注通过
    good = GridLayout(
        units=units,
        pins=contacts,
        nets=(Net("pin:0", "pin:1", "源矿", 20, ((10, 10), (11, 10), (12, 10))),),
    )
    assert check(q, good) == "VALID"
    assert verdict(q, good).status == "VALID"

    # 虚构端点被拒
    fake_ep = replace(good, nets=(Net("ghost_src", "pin:1", "源矿", 20, ((10, 10), (11, 10), (12, 10))),))
    with pytest.raises(ValueError, match="不存在的起点"):
        check(q, fake_ep)

    # 错误货种被拒
    wrong_item = replace(good, nets=(Net("pin:0", "pin:1", "蓝铁矿", 20, ((10, 10), (11, 10), (12, 10))),))
    with pytest.raises(ValueError, match="货种"):
        check(q, wrong_item)


def test_zero_flow_branch_blocked_by_gate_passes_static_check():
    """分流器多出一条被准入口拦住的零流量支路时，静态守恒核验应放行（#207 / #228-3）。"""
    q = BlockContract(
        frame=Rect(10, 10, 4, 5),
        boxes=(Box("高容谷地电池", (20,)),),
        pins=(
            Pin(0, "左", "进", "源矿", 20, 10, 10, 10),
            Pin(1, "右", "出", "源矿", 20, 10, 10, 10),
            Pin(2, "右", "进", "高容谷地电池", 20, 11, 11, 11),
        ),
        power=Power("relaxed_ignore"),
    )
    # (11,10) 分流器把源矿送往右侧 (12,10)->(13,10)，同时下口 (11,11) 接了仅放行电池的准入口连入箱子 (11,12) 顶部左口；
    # 电池从右口 (13,11) 转下直入箱子 (13,12) 顶部右口。
    layout = GridLayout(
        units=(
            Unit(("传送带", "左", "右"), (10, 10)),
            Unit(("分流器", "左"), (11, 10)),
            Unit(("传送带", "左", "右"), (12, 10)),
            Unit(("传送带", "左", "右"), (13, 10)),
            Unit(("物品准入口", "下"), (11, 11), "g_block"),
            Unit(("传送带", "右", "下"), (13, 11)),
            Unit(("协议储存箱", "下"), (11, 12), "b1"),
        ),
        pins=(
            Contact(0, 10, "传送带"),
            Contact(1, 10, "传送带"),
            Contact(2, 11, "传送带"),
        ),
        opening=(
            ("放行", "g_block", "高容谷地电池"),
            ("仓储模式", "b1", False),
        ),
    )
    assert check(q, layout) == "VALID"


def test_self_contained_requires_built_poles_in_units():
    """self_contained 模式下供电桩必须作为施工实体出现在 units 中，仅写在 poles 中必须判错。"""
    q = BlockContract(
        frame=Rect(10, 10, 6, 4),
        specs=(Count("碎蓝铁块", 1),),
        pins=(
            Pin(0, "左", "进", "蓝铁块", 20, 11, 11, 11),
            Pin(1, "右", "出", "蓝铁粉末", 20, 11, 11, 11),
        ),
        power=Power("self_contained"),
    )
    base_units = (
        Unit(("制造", "粉碎机", "右"), (10, 10), "m1", "碎蓝铁块"),
        Unit(("传送带", "左", "右"), (13, 11)),
        Unit(("传送带", "左", "右"), (14, 11)),
        Unit(("传送带", "左", "右"), (15, 11)),
    )
    contacts = (Contact(0, 11, "制造"), Contact(1, 11, "传送带"))

    # 未施工的框内桩必须拒绝
    with pytest.raises(ValueError, match="未写入施工"):
        check(q, GridLayout(units=base_units, pins=contacts, poles=((14, 12),)))

    # 写入施工清单后通过
    built = (*base_units, Unit(("供电桩",), (14, 12)))
    assert check(q, GridLayout(units=built, pins=contacts, poles=((14, 12),))) == "VALID"


def test_opening_reduces_final_state_and_none_gate_is_open():
    """开局指令按顺序归并最终状态：先关后开应放行，放行 None 为全部放行，向准入口放货必须拒绝。"""
    q = BlockContract(
        frame=Rect(10, 10, 6, 4),
        specs=(Count("碎蓝铁块", 1),),
        pins=(
            Pin(0, "左", "进", "蓝铁块", 20, 11, 11, 11),
            Pin(1, "右", "出", "蓝铁粉末", 20, 11, 11, 11),
        ),
        power=Power("self_contained"),
    )
    units = (
        Unit(("制造", "粉碎机", "右"), (10, 10), "m1", "碎蓝铁块"),
        Unit(("物品准入口", "右"), (13, 11), "g1"),
        Unit(("传送带", "左", "右"), (14, 11)),
        Unit(("传送带", "左", "右"), (15, 11)),
        Unit(("供电桩",), (14, 12)),
    )
    contacts = (Contact(0, 11, "制造"), Contact(1, 11, "传送带"))

    # 先关再开 m1，且 g1 先限制源矿再设为 None（全部放行）
    ok_layout = GridLayout(
        units=units,
        pins=contacts,
        poles=((14, 12),),
        opening=(
            ("开关", "m1", False),
            ("开关", "m1", True),
            ("放行", "g1", "源矿"),
            ("放行", "g1", None),
        ),
    )
    assert check(q, ok_layout) == "VALID"

    # 向准入口放货非法
    bad_put = replace(ok_layout, opening=(("放货", "g1", "蓝铁块", 5),))
    with pytest.raises(ValueError, match="放货指令不能作用于"):
        check(q, bad_put)


def test_storage_mode_true_stops_wireless_delivery_and_is_rejected():
    """step.rs:139 storage=True 停止无线入仓，必须判不合格；默认或显式 False 判合格（#236-1）。"""
    q = BlockContract(
        frame=Rect(10, 10, 4, 3),
        boxes=(Box("高容谷地电池", (20,)),),
        pins=(Pin(0, "左", "进", "高容谷地电池", 20, 11, 11, 11),),
        power=Power("relaxed_ignore"),
    )
    base = GridLayout(
        units=(
            Unit(("传送带", "左", "右"), (10, 11)),
            Unit(("协议储存箱", "右"), (11, 10), "b1"),
        ),
        pins=(Contact(0, 11, "传送带"),),
    )
    assert check(q, base) == "VALID"
    assert check(q, replace(base, opening=(("仓储模式", "b1", False),))) == "VALID"
    with pytest.raises(ValueError, match="仓储模式"):
        check(q, replace(base, opening=(("仓储模式", "b1", True),)))


def _attached_loop_fixture() -> tuple[BlockContract, tuple[Unit, ...], tuple[Contact, ...]]:
    q = BlockContract(
        frame=Rect(10, 10, 3, 3),
        pins=(
            Pin(0, "左", "进", "源矿", 10, 10, 10, 10),
            Pin(1, "右", "出", "源矿", 10, 10, 10, 10),
        ),
        power=Power("relaxed_ignore"),
    )
    units = (
        Unit(("传送带", "左", "右"), (10, 10)),
        Unit(("汇流器", "右"), (11, 10), "mg1"),
        Unit(("分流器", "左"), (12, 10), "sp1"),
        Unit(("传送带", "上", "左"), (12, 11)),
        Unit(("传送带", "右", "上"), (11, 11)),
    )
    contacts = (Contact(0, 10, "传送带"), Contact(1, 10, "分流器"))
    return q, units, contacts


def test_annotated_nets_reject_attached_positive_transport_cycle():
    """layout.nets 标注正流量回环（pin:0(10)->mg1(15)->sp1->pin:1(10) 且 sp1(5)->mg1）须拦截（#236-2）。"""
    q, units, contacts = _attached_loop_fixture()
    loop_layout = GridLayout(
        units=units,
        pins=contacts,
        nets=(
            Net("pin:0", "mg1", "源矿", 10, ((10, 10), (11, 10))),
            Net("mg1", "sp1", "源矿", 15, ((11, 10), (12, 10))),
            Net("sp1", "pin:1", "源矿", 10, ((12, 10),)),
            Net("sp1", "mg1", "源矿", 5, ((12, 10), (12, 11), (11, 11), (11, 10))),
        ),
    )
    with pytest.raises(ValueError, match="正流量纯运输闭环"):
        check(q, loop_layout)


def test_annotated_nets_reject_zero_step_internal_net():
    """0 步退化内部 Net（未经过任何物理通道）必须按精确原因拒绝（#236-4）。"""
    q, units, contacts = _attached_loop_fixture()
    zero_step = GridLayout(units, contacts, nets=(Net("mg1", "mg1", "源矿", 5, ((11, 10),)),))
    with pytest.raises(ValueError, match="未经过任何物理通道或存在重复经过的环路边"):
        check(q, zero_step)


def test_annotated_nets_reject_noncanonical_or_unprefixed_pin_endpoints():
    """边口端点既拒缺 'pin:' 前缀的裸数字，也拒非规范 'pin:00' / 'pin_0'（#236-6, #295-3）。"""
    q, units, contacts = _attached_loop_fixture()
    path = ((10, 10), (11, 10), (12, 10))
    with pytest.raises(ValueError, match="不存在的起点"):
        check(q, GridLayout(units, contacts, nets=(Net("0", "pin:1", "源矿", 10, path),)))
    with pytest.raises(ValueError, match="不存在的起点"):
        check(q, GridLayout(units, contacts, nets=(Net("pin_0", "pin:1", "源矿", 10, path),)))
    with pytest.raises(ValueError, match="无效的边口端点"):
        check(q, GridLayout(units, contacts, nets=(Net("pin:00", "pin:1", "源矿", 10, path),)))


def test_zero_budget_verify_on_valid_layout_raises_undecided():
    """预算 <= 0 直接抛 VerifyUndecidedError，不得强抬成 10ms（#236-7）。"""
    simple_q = BlockContract(
        frame=Rect(10, 10, 2, 1),
        pins=(Pin(0, "左", "进", "源矿", 20, 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    simple_l = GridLayout(
        units=(Unit(("传送带", "左", "右"), (10, 10)), Unit(("传送带", "左", "右"), (11, 10))),
        pins=(Contact(0, 10, "传送带"), Contact(1, 10, "传送带")),
    )
    with pytest.raises(VerifyUndecidedError, match="预算已耗尽"):
        check(simple_q, simple_l, budget_s=0.0)


def test_straddling_unbuilt_pole_and_empty_poles_mismatch_are_rejected():
    """骑在框线上但未施工的桩 (9,13) 以及施工桩未记录于 layout.poles 均须拦截（#236-3）。"""
    q = BlockContract(
        frame=Rect(10, 10, 4, 4),
        specs=(Count("碎蓝铁块", 1),),
        pins=(
            Pin(0, "左", "进", "蓝铁块", 20, 11, 11, 11),
            Pin(1, "右", "出", "蓝铁粉末", 20, 11, 11, 11),
        ),
        power=Power("relaxed_shared_pool"),
    )
    units = (
        Unit(("制造", "粉碎机", "右"), (10, 10), "m1", "碎蓝铁块"),
        Unit(("传送带", "左", "右"), (13, 11)),
    )
    contacts = (Contact(0, 11, "制造"), Contact(1, 11, "传送带"))

    # (9, 13) 骑跨左边界占据框内 (10,13)，未写入施工 units 必须拦截
    with pytest.raises(ValueError, match="侵入或骑跨"):
        check(q, GridLayout(units=units, pins=contacts, poles=((9, 13),)))

    # 施工清单含框内桩但 layout.poles=() 为空必须拦截
    built = (*units, Unit(("供电桩",), (12, 12)))
    with pytest.raises(ValueError, match="layout.poles"):
        check(q, GridLayout(units=built, pins=contacts, poles=()))


def test_single_cell_bridge_cross_axis_turn_in_nets_is_rejected():
    """单格桥左、上各进 20，右、下各出 20：直穿 VALID，把 Net 写成左->下、上->右须按窜轴拦截（#256）。"""
    from blocks.contract import Net

    q = BlockContract(
        frame=Rect(10, 10, 1, 1),
        pins=tuple(Pin(i, s, "进" if i < 2 else "出", "源矿", 20, 10, 10, 10) for i, s in enumerate(("左", "上", "右", "下"))),
    )
    contacts = tuple(Contact(i, 10, "桥接器") for i in range(4))
    br_units = (Unit(("桥接器", "上"), (10, 10)),)

    straight = GridLayout(
        br_units,
        contacts,
        nets=(Net("pin:0", "pin:2", "源矿", 20, ((10, 10),)), Net("pin:1", "pin:3", "源矿", 20, ((10, 10),))),
    )
    assert check(q, straight) == "VALID"

    turned = GridLayout(
        br_units,
        contacts,
        nets=(Net("pin:0", "pin:3", "源矿", 20, ((10, 10),)), Net("pin:1", "pin:2", "源矿", 20, ((10, 10),))),
    )
    with pytest.raises(ValueError, match="窜轴"):
        check(q, turned)


def test_put_stock_enforces_cap_50_slot_count_and_species():
    """开局放货必须核对单格上限 50、存货格数与机器配方原料物种（#252）。"""
    q = BlockContract(
        frame=Rect(8, 8, 5, 5),
        specs=(Count("砂叶整圈种植", 1),),
        pins=(Pin(0, "左", "进", "砂叶种子", 20, 10, 10, 10), Pin(1, "右", "出", "砂叶", 20, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    base = GridLayout(
        units=(Unit(("制造", "种植机", "右"), (8, 8), "m_0", "砂叶整圈种植"),),
        pins=(Contact(0, 10, "制造"), Contact(1, 10, "制造")),
        opening=(("放货", "m_0", "砂叶种子", 20),),
    )
    assert check(q, base) == "VALID"

    with pytest.raises(ValueError, match="上限 50"):
        check(q, replace(base, opening=(("放货", "m_0", "砂叶种子", 51),)))
    with pytest.raises(ValueError, match="用料"):
        check(q, replace(base, opening=(("放货", "m_0", "荞花种子", 20),)))


def test_quota_wall_opening_targets_match_quota_and_missing_rejected():
    """配额墙口显式开局指向须与配额严格一致，且区分未启用(None)与缺失指向（#257）。"""
    q = BlockContract(
        frame=Rect(0, 0, 2, 6),
        walls=(Wall("左", 0), Wall("左", 3)),
        quota=(Count("源矿", 1), Count("蓝铁矿", 0)),
        pins=(Pin(0, "右", "出", "源矿", 20, 2, 2, 2),),
        power=Power("relaxed_ignore"),
    )
    units = (
        Unit(("仓库取货口", "右"), (0, 0), "w0"),
        Unit(("仓库取货口", "右"), (0, 3), "w1"),
        Unit(("传送带", "左", "下"), (1, 1)),
        Unit(("汇流器", "右"), (1, 2)),
        Unit(("传送带", "下", "上"), (1, 3)),
        Unit(("传送带", "左", "上"), (1, 4)),
    )
    contacts = (Contact(0, 2, "汇流器"),)

    assert check(q, GridLayout(units, contacts, opening=(("指向", "w0", 1, "源矿"), ("指向", "w1", 1, None)))) == "VALID"
    with pytest.raises(ValueError, match="配额"):
        check(q, GridLayout(units, contacts, opening=(("指向", "w0", 1, "源矿"), ("指向", "w1", 1, "蓝铁矿"))))
    with pytest.raises(ValueError, match="配额"):
        check(q, GridLayout(units, contacts, opening=(("指向", "w0", 1, "源矿"), ("指向", "w1", 1, "源矿"))))
    with pytest.raises(ValueError, match="缺少开局指向"):
        check(q, GridLayout(units, contacts, opening=(("指向", "w0", 1, "源矿"),)))


def test_filtered_gate_on_box_output_side_allows_non_matching_filter():
    """专箱出货侧贴邻仅放行其他物料的准入口不会外泄，放行本箱物料或全放行才判外泄（#258）。"""
    battery = "高容谷地电池"
    q = BlockContract(
        frame=Rect(10, 10, 3, 7),
        boxes=(Box(battery, (4,)),) * 2,
        pins=(Pin(0, "上", "进", battery, 4, 11, 11, 11), Pin(1, "左", "进", battery, 4, 13, 13, 13)),
        power=Power("relaxed_ignore"),
    )
    units = (
        Unit(("协议储存箱", "下"), (10, 10), "箱一"),
        Unit(("协议储存箱", "下"), (10, 14), "箱二"),
        Unit(("传送带", "左", "下"), (10, 13)),
        Unit(("物品准入口", "下"), (11, 13), "准入口"),
    )
    contacts = (Contact(0, 11, "协议储存箱"), Contact(1, 13, "传送带"))
    assert check(q, GridLayout(units, contacts, opening=(("放行", "准入口", "源矿"),))) == "VALID"
    with pytest.raises(ValueError, match="外泄"):
        check(q, GridLayout(units, contacts, opening=(("放行", "准入口", battery),)))


def test_combine_rejects_undeclared_cross_seam_channel():
    """零穿越方案下两侧分流/汇流器贴缝形成未声明跨缝通道时，combine 必须拦截（#239-1）。"""
    p_zero = BlockContract(
        frame=Rect(10, 10, 2, 2),
        pins=(
            Pin(0, "上", "进", "源矿", 20, 10, 10, 10),
            Pin(1, "下", "出", "源矿", 20, 10, 10, 10),
            Pin(2, "上", "进", "源矿", 20, 11, 11, 11),
            Pin(3, "下", "出", "源矿", 20, 11, 11, 11),
        ),
        power=Power("relaxed_ignore"),
    )
    c0 = BlockContract(Rect(10, 10, 1, 2), pins=(Pin(0, "上", "进", "源矿", 20, 10, 10, 10), Pin(1, "下", "出", "源矿", 20, 10, 10, 10)), power=Power("relaxed_ignore"))
    c1 = BlockContract(Rect(11, 10, 1, 2), pins=(Pin(2, "上", "进", "源矿", 20, 11, 11, 11), Pin(3, "下", "出", "源矿", 20, 11, 11, 11)), power=Power("relaxed_ignore"))
    l0 = GridLayout((Unit(("分流器", "上"), (10, 10)), Unit(("传送带", "上", "下"), (10, 11))), (Contact(0, 10, "分流器"), Contact(1, 10, "传送带")))
    l1 = GridLayout((Unit(("汇流器", "下"), (11, 10)), Unit(("传送带", "上", "下"), (11, 11))), (Contact(2, 11, "汇流器"), Contact(3, 11, "传送带")))
    assert check(c0, l0) == "VALID" and check(c1, l1) == "VALID"
    with pytest.raises(ValueError, match="跨缝实际物理通道"):
        combine(p_zero, (c0, c1), (l0, l1), ())


def test_combine_rejects_duplicate_same_direction_seam_pins():
    """两条同向跨缝口压在同一缝格时，combine 重数校验必须拦截（#261-2）。"""
    p_dup = BlockContract(
        frame=Rect(10, 10, 2, 1),
        pins=(Pin(0, "左", "进", "源矿", 20, 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    cd0 = BlockContract(Rect(10, 10, 1, 1), pins=(Pin(0, "左", "进", "源矿", 20, 10, 10), Pin(10, "右", "出", "源矿", 10, 10, 10), Pin(11, "右", "出", "源矿", 10, 10, 10)), power=Power("relaxed_ignore"))
    cd1 = BlockContract(Rect(11, 10, 1, 1), pins=(Pin(10, "左", "进", "源矿", 10, 10, 10), Pin(11, "左", "进", "源矿", 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10)), power=Power("relaxed_ignore"))
    ld0 = GridLayout((Unit(("传送带", "左", "右"), (10, 10)),), (Contact(0, 10, "传送带"), Contact(10, 10, "传送带"), Contact(11, 10, "传送带")))
    ld1 = GridLayout((Unit(("传送带", "左", "右"), (11, 10)),), (Contact(10, 10, "传送带"), Contact(11, 10, "传送带"), Contact(1, 10, "传送带")))
    with pytest.raises(ValueError, match="重复分配了多条同向口"):
        combine(p_dup, (cd0, cd1), (ld0, ld1), ())


def test_combine_renames_colliding_child_planters_and_preserves_openings():
    """两个平移复用子块均含 'm_0' 种植机与投种指令时，combine 自动重命名并同步双份投种（#263）。"""
    p_plant = BlockContract(
        frame=Rect(10, 10, 5, 10),
        specs=(Count("砂叶整圈种植", 2),),
        pins=(
            Pin(0, "左", "进", "砂叶种子", 20, 12, 12, 12),
            Pin(1, "右", "出", "砂叶", 20, 12, 12, 12),
            Pin(2, "左", "进", "砂叶种子", 20, 17, 17, 17),
            Pin(3, "右", "出", "砂叶", 20, 17, 17, 17),
        ),
        power=Power("relaxed_ignore"),
    )
    cp0 = BlockContract(Rect(10, 10, 5, 5), specs=(Count("砂叶整圈种植", 1),), pins=(Pin(0, "左", "进", "砂叶种子", 20, 12, 12, 12), Pin(1, "右", "出", "砂叶", 20, 12, 12, 12)), power=Power("relaxed_ignore"))
    cp1 = BlockContract(Rect(10, 15, 5, 5), specs=(Count("砂叶整圈种植", 1),), pins=(Pin(2, "左", "进", "砂叶种子", 20, 17, 17, 17), Pin(3, "右", "出", "砂叶", 20, 17, 17, 17)), power=Power("relaxed_ignore"))
    lp0 = GridLayout((Unit(("制造", "种植机", "右"), (10, 10), "m_0", "砂叶整圈种植"),), (Contact(0, 12, "制造"), Contact(1, 12, "制造")), opening=(("放货", "m_0", "砂叶种子", 20),))
    lp1 = GridLayout((Unit(("制造", "种植机", "右"), (10, 15), "m_0", "砂叶整圈种植"),), (Contact(2, 17, "制造"), Contact(3, 17, "制造")), opening=(("放货", "m_0", "砂叶种子", 20),))
    merged = combine(p_plant, (cp0, cp1), (lp0, lp1), ())
    assert [u.name for u in merged.units] == ["m_0", "c1_m_0"]
    assert merged.opening == (("放货", "m_0", "砂叶种子", 20), ("放货", "c1_m_0", "砂叶种子", 20))


def test_core_has_strictly_14_inlets_and_6_outlets_for_both_axes():
    """协议核心出矿两面仅 1/4/7 共 6 出，另两面 1..7 共 14 进，出矿面其余偏移无进货口（#272-1）。"""
    for axis, out_sides in (("上下", {"上", "下"}), ("左右", {"左", "右"})):
        cp_p = parse_unit(0, Unit(("协议核心", axis), (10, 10), "核心"))
        ins = [gp for gp in cp_p.ports if gp.io == "进"]
        outs = [gp for gp in cp_p.ports if gp.io == "出"]
        assert len(ins) == 14
        assert len(outs) == 6
        assert all(gp.side not in out_sides for gp in ins)
        assert all(gp.side in out_sides for gp in outs)

    # 往出矿面偏移 2（(12, 9) -> (12, 10)）送货必须因核心无该进口而判 INVALID
    q = BlockContract(
        frame=Rect(10, 9, 9, 10),
        core=Core((10, 10), "上下", inputs=(Lane("高容谷地电池", 20),)),
        pins=(Pin(0, "上", "进", "高容谷地电池", 20, 12, 12, 12),),
        power=Power("relaxed_ignore"),
    )
    bogus_in = GridLayout(
        units=(Unit(("协议核心", "上下"), (10, 10), "核心"), Unit(("传送带", "上", "下"), (12, 9))),
        pins=(Contact(0, 12, "传送带"),),
    )
    assert verdict(q, bogus_in).status == "INVALID"


def test_target_orientation_is_axis_fixed_across_verify_lower_and_realized():
    """6×7 框要求 (7, 6) 空地须在 verify / lower / realized 三处一致拒绝，7×6 框一致通过（#272-2）。"""
    q_bad = BlockContract(frame=Rect(0, 0, 6, 7), target=(7, 6))
    empty_l = GridLayout((), ())
    assert find_empty_rect(set(), q_bad.frame, q_bad.target) is None
    assert verdict(q_bad, empty_l).status == "INVALID"
    assert solve(q_bad, budget_s=1.0).status == "INFEASIBLE"

    q_ok = BlockContract(frame=Rect(0, 0, 7, 6), target=(7, 6))
    assert check(q_ok, empty_l) == "VALID"
    assert solve(q_ok, budget_s=1.0).status == "FEASIBLE"
    r_q = realized(q_ok, empty_l)
    assert r_q.reserves == (Rect(0, 0, 7, 6),)


def test_combine_explicit_empty_poles_drops_child_poles():
    """combine 显式传 poles=() 绝不恢复子图旧桩（poles=None 才继承）（#272-3）。"""
    p_q = BlockContract(
        frame=Rect(10, 10, 4, 3),
        pins=(Pin(0, "左", "进", "源矿", 20, 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    c0 = BlockContract(Rect(10, 10, 2, 3), pins=(Pin(0, "左", "进", "源矿", 20, 10, 10, 10), Pin(9, "右", "出", "源矿", 20, 10, 10, 10)), power=Power("relaxed_ignore"))
    c1 = BlockContract(Rect(12, 10, 2, 3), pins=(Pin(9, "左", "进", "源矿", 20, 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10, 10)), power=Power("relaxed_ignore"))
    # 子图 c0 在 (10,11) 曾带有一根 2×2 旧桩，显式传 poles=() 后父图必须为 0 桩
    l0_old_pole = GridLayout(
        (Unit(("传送带", "左", "右"), (10, 10)), Unit(("传送带", "左", "右"), (11, 10)), Unit(("供电桩",), (10, 11))),
        (Contact(0, 10, "传送带"), Contact(9, 10, "传送带")),
        poles=((10, 11),),
    )
    l1 = GridLayout(
        (Unit(("传送带", "左", "右"), (12, 10)), Unit(("传送带", "左", "右"), (13, 10))),
        (Contact(9, 10, "传送带"), Contact(1, 10, "传送带")),
    )
    merged_empty = combine(p_q, (c0, c1), (l0_old_pole, l1), ())
    assert merged_empty.poles == ()
    assert not any(u.kind[0] == "供电桩" for u in merged_empty.units)


def test_combine_reserves_core_name_independent_of_child_order():
    """另一子块含名为 '核心' 的普通准入口时，无论子块先后顺序均预留核心名并重命名普通件（#272-4）。"""
    p_core = BlockContract(
        frame=Rect(0, 0, 10, 9),
        core=Core((0, 0), "上下"),
        pins=(Pin(0, "上", "进", "源矿", 20, 9, 9, 9), Pin(1, "下", "出", "源矿", 20, 9, 9, 9)),
        power=Power("relaxed_ignore"),
    )
    ca = BlockContract(Rect(0, 0, 9, 9), core=Core((0, 0), "上下"), power=Power("relaxed_ignore"))
    cb = BlockContract(Rect(9, 0, 1, 9), pins=p_core.pins, power=Power("relaxed_ignore"))
    la = GridLayout((Unit(("协议核心", "上下"), (0, 0), "核心"),), ())
    lb = GridLayout(
        (Unit(("物品准入口", "下"), (9, 0), "核心"), *(Unit(("传送带", "上", "下"), (9, y)) for y in range(1, 9))),
        (Contact(0, 9, "物品准入口"), Contact(1, 9, "传送带")),
        opening=(("放行", "核心", "源矿"),),
    )
    m_ab = combine(p_core, (ca, cb), (la, lb), ())
    m_ba = combine(p_core, (cb, ca), (lb, la), ())
    assert check(p_core, m_ab) == "VALID"
    assert check(p_core, m_ba) == "VALID"


def test_malformed_unit_schema_returns_invalid_instead_of_index_or_key_error():
    """缺参数或未知机型的非法 Unit 必须由 verdict 统一返回 INVALID，绝不泄漏 IndexError/KeyError（#272-5）。"""
    q = BlockContract(frame=Rect(0, 0, 5, 5), power=Power("relaxed_ignore"))
    for bad_u in (
        Unit(("制造",), (0, 0)),
        Unit(("制造", "火星未知机", "右"), (0, 0)),
        Unit(("仓库取货口",), (0, 0)),
        Unit((), (0, 0)),
    ):
        v = verdict(q, GridLayout((bad_u,), ()))
        assert v.status == "INVALID"
