"""针对交付待办 1–4 项的失败回归测试（公开 combine 字段校验、专箱预装货首跳外泄、规范 pin:N 名称、常量与哨兵）。"""
from dataclasses import replace
import pytest

from blocks.cache import translate
from blocks.catalog import BOX_SLOTS, DUAL_SLOT_MACHINES, STOCK_PER_SLOT
from blocks.contract import (
    BlockContract,
    Box,
    Contact,
    Count,
    GridLayout,
    Net,
    Pin,
    Power,
    Rect,
    Unit,
    Wall,
)
from blocks.verify import check, combine, verdict


def test_public_combine_validates_child_layout_schema_before_import():
    """待办 1：直接调用公开 verify.combine 时也必须先跑 validate_layout，拦截布尔口号或 Net.src=None。"""
    parent = BlockContract(
        frame=Rect(10, 10, 2, 1),
        pins=(Pin(0, "左", "进", "源矿", 20, 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    c0 = BlockContract(
        frame=Rect(10, 10, 1, 1),
        pins=(Pin(0, "左", "进", "源矿", 20, 10, 10, 10), Pin(2, "右", "出", "源矿", 20, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    c1 = BlockContract(
        frame=Rect(11, 10, 1, 1),
        pins=(Pin(2, "左", "进", "源矿", 20, 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    l0_ok = GridLayout((Unit(("传送带", "左", "右"), (10, 10)),), (Contact(0, 10, "传送带"), Contact(2, 10, "传送带")))
    l1_ok = GridLayout((Unit(("传送带", "左", "右"), (11, 10)),), (Contact(2, 10, "传送带"), Contact(1, 10, "传送带")))
    assert check(parent, combine(parent, (c0, c1), (l0_ok, l1_ok), ())) == "VALID"

    # Contact.id = True（isinstance(True, int) 为真但 type is not int）必须被公开 combine 拒掉
    l1_bool_pin = GridLayout(
        (Unit(("传送带", "左", "右"), (11, 10)),),
        (Contact(2, 10, "传送带"), Contact(True, 10, "传送带")),  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError):
        combine(parent, (c0, c1), (l0_ok, l1_bool_pin), ())

    # 子图含非法 Net(src=None, ...) 也不能借 combine 丢弃子图 nets 混成 VALID
    l0_bad_net = replace(l0_ok, nets=(Net(None, "pin:2", "源矿", 20, ((10, 10),)),))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        combine(parent, (c0, c1), (l0_bad_net, l1_ok), ())


def test_box_preloaded_items_participate_in_first_hop_leakage_check():
    """待办 2：电池专箱预装胶囊时，首跳紧贴放行胶囊的准入口须判外泄（保留放行源矿时的合法混放）。"""
    battery = "高容谷地电池"
    capsule = "精选荞愈胶囊"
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
    nets = (
        Net("pin:0", "箱一", battery, 4, ((11, 10),)),
        Net("pin:1", "箱二", battery, 4, ((10, 13), (10, 14))),
    )

    # 预装胶囊，首跳准入口放行源矿 -> 电池与胶囊均出不去，合法混放保留 VALID
    safe_mixed = GridLayout(
        units, contacts, opening=(("放货", "箱一", capsule, 1), ("放行", "准入口", "源矿")),
    )
    assert check(q, safe_mixed) == "VALID"
    assert check(q, replace(safe_mixed, nets=nets)) == "VALID"

    # 预装胶囊，首跳准入口恰好放行胶囊 -> 预装胶囊会外泄，无论有无 Net 标注均须判 INVALID
    leak_preloaded = GridLayout(
        units, contacts, opening=(("放货", "箱一", capsule, 1), ("放行", "准入口", capsule)),
    )
    assert verdict(q, leak_preloaded).status == "INVALID"
    assert verdict(q, replace(leak_preloaded, nets=nets)).status == "INVALID"


def test_canonical_pin_name_rejects_leading_zeros_and_matches_cache_translate():
    """待办 3：边口端点只接受规范写法 pin:20，pin:020 等非规范写法在验图解析时即拒掉。"""
    q = BlockContract(
        frame=Rect(5, 8, 1, 1),
        pins=(Pin(20, "左", "进", "源矿", 20, 8, 8, 8), Pin(21, "右", "出", "源矿", 20, 8, 8, 8)),
        power=Power("relaxed_ignore"),
    )
    base = GridLayout(
        units=(Unit(("传送带", "左", "右"), (5, 8)),),
        pins=(Contact(20, 8, "传送带"), Contact(21, 8, "传送带")),
        nets=(Net("pin:20", "pin:21", "源矿", 20, ((5, 8),)),),
    )
    assert check(q, base) == "VALID"

    for bad_src in ("pin:020", "pin:+20", "pin: 20", "pin:20 "):
        assert verdict(q, replace(base, nets=(Net(bad_src, "pin:21", "源矿", 20, ((5, 8),)),))).status == "INVALID"

    target = BlockContract(
        frame=Rect(15, 19, 1, 1),
        pins=(Pin(0, "左", "进", "源矿", 20, 19, 19, 19), Pin(7, "右", "出", "源矿", 20, 19, 19, 19)),
        power=Power("relaxed_ignore"),
    )
    moved = translate(q, base, target)
    assert moved is not None
    assert check(target, moved) == "VALID"


def test_catalog_stock_constants_for_dual_slot_machines_and_boxes():
    """待办 4a：存货常量（STOCK_PER_SLOT=50 / BOX_SLOTS=6 / DUAL_SLOT_MACHINES）边界回归。"""
    assert STOCK_PER_SLOT == 50
    assert BOX_SLOTS == 6
    assert set(DUAL_SLOT_MACHINES) == {"研磨机", "封装机", "灌装机"}

    # 双格机型（封装机：电池满载需钢制零件 + 致密源石粉末）允许放 2 种原料各 <=50，第 51 件拦截
    q_dual = BlockContract(
        frame=Rect(10, 10, 6, 4),
        specs=(Count("电池封装", 1),),
        pins=(
            Pin(0, "上", "进", "钢制零件", 20, 10, 15, 10),
            Pin(1, "上", "进", "钢制零件", 20, 10, 15, 11),
            Pin(2, "上", "进", "致密源石粉末", 20, 10, 15, 12),
            Pin(3, "上", "进", "致密源石粉末", 20, 10, 15, 13),
            Pin(4, "上", "进", "致密源石粉末", 20, 10, 15, 14),
            Pin(5, "下", "出", "高容谷地电池", 4, 10, 15, 10),
        ),
        power=Power("relaxed_ignore"),
    )
    u_dual = (Unit(("制造", "封装机", "下"), (10, 10), "m_0", "电池封装"),)
    c_dual = (*(Contact(i, 10 + i, "制造") for i in range(5)), Contact(5, 10, "制造"))
    ok_dual = GridLayout(
        u_dual, c_dual,
        opening=(("放货", "m_0", "钢制零件", STOCK_PER_SLOT), ("放货", "m_0", "致密源石粉末", STOCK_PER_SLOT)),
    )
    assert check(q_dual, ok_dual) == "VALID"
    assert verdict(
        q_dual,
        replace(ok_dual, opening=(*ok_dual.opening, ("放货", "m_0", "钢制零件", 1))),
    ).status == "INVALID"

    # 专箱 6×50 = 300 件上限：300 件合法，301 件判 INVALID
    q_box = BlockContract(
        frame=Rect(10, 10, 3, 3),
        boxes=(Box("高容谷地电池", (4,)),),
        pins=(Pin(0, "左", "进", "高容谷地电池", 4, 10, 10, 10),),
        power=Power("relaxed_ignore"),
    )
    box_l = GridLayout(
        (Unit(("协议储存箱", "右"), (10, 10), "b0"),),
        (Contact(0, 10, "协议储存箱"),),
        opening=tuple(("放货", "b0", "高容谷地电池", STOCK_PER_SLOT) for _ in range(BOX_SLOTS)),
    )
    assert check(q_box, box_l) == "VALID"
    assert verdict(
        q_box, replace(box_l, opening=(*box_l.opening, ("放货", "b0", "高容谷地电池", 1))),
    ).status == "INVALID"



def test_shared_wall_outlet_sentinel_distinguishes_missing_and_disabled():
    """待办 4b：固定与配额墙口共用 _UNSET 哨兵与取货约束，严格区分缺失指向与显式关闭(None)。"""
    q_wall = BlockContract(
        frame=Rect(0, 0, 1, 3),
        walls=(Wall("左", 0, "源矿"),),
        pins=(Pin(0, "右", "出", "源矿", 20, 1, 1, 1),),
        power=Power("relaxed_ignore"),
    )
    wall_l = GridLayout((Unit(("仓库取货口", "右"), (0, 0), "w0"),), (Contact(0, 1, "仓库取货口"),))
    assert verdict(q_wall, wall_l).status == "INVALID"
    assert check(q_wall, replace(wall_l, opening=(("指向", "w0", 1, "源矿"),))) == "VALID"
    q_quota = BlockContract(
        frame=Rect(0, 0, 1, 6),
        walls=(Wall("左", 0), Wall("左", 3)),
        quota=(Count("源矿", 1),),
        pins=(Pin(0, "右", "出", "源矿", 20, 1, 1, 1),),
        power=Power("relaxed_ignore"),
    )
    two_built = GridLayout(
        (Unit(("仓库取货口", "右"), (0, 0), "w0"), Unit(("仓库取货口", "右"), (0, 3), "w1")),
        (Contact(0, 1, "仓库取货口"),),
        opening=(("指向", "w0", 1, "源矿"),),
    )
    assert verdict(q_quota, two_built).status == "INVALID"
    assert check(q_quota, replace(two_built, opening=(("指向", "w0", 1, "源矿"), ("指向", "w1", 1, None)))) == "VALID"
