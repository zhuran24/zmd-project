"""同图的读入方式和正确的接线标注应当保持验收结论。"""
from dataclasses import replace

import pytest

from blocks.contract import BlockContract, Box, Contact, GridLayout, Net, Pin, Power, Rect, Unit
from blocks.verify import verdict


def outlet_example(*, gate_first, annotated):
    # 电池入专箱，右侧另一条源矿线汇出。准入口不允许电池通过。
    battery = "高容谷地电池"
    q = BlockContract(
        frame=Rect(10, 10, 8, 3),
        boxes=(Box(battery, (20,)),),
        pins=(
            Pin(0, "左", "进", battery, 20, 11, 11),
            Pin(1, "上", "进", "源矿", 20, 16, 16),
            Pin(2, "右", "出", "源矿", 20, 11, 11),
        ),
        power=Power("relaxed_ignore"),
    )
    belt = ("传送带", "左", "右")
    gate_x, belt_x = (14, 15) if gate_first else (15, 14)
    nets = (
        Net("pin:0", "箱", battery, 20, ((10, 11), (11, 11))),
        Net("pin:1", "pin:2", "源矿", 20, ((16, 10), (16, 11), (17, 11))),
    )
    return q, GridLayout(
        units=(
            Unit(belt, (10, 11)),
            Unit(("协议储存箱", "右"), (11, 10), "箱"),
            Unit(("物品准入口", "右"), (gate_x, 11), "门"),
            Unit(belt, (belt_x, 11)),
            Unit(("传送带", "上", "下"), (16, 10)),
            Unit(("汇流器", "右"), (16, 11)),
            Unit(belt, (17, 11)),
        ),
        pins=(Contact(0, 11, "传送带"), Contact(1, 16, "传送带"), Contact(2, 11, "传送带")),
        nets=nets if annotated else (),
        opening=(("放行", "门", "源矿"),),
    )


@pytest.mark.parametrize("annotated", [False, True])
def test_box_can_only_be_protected_at_the_outlet(annotated):
    q, blocked = outlet_example(gate_first=True, annotated=annotated)
    assert verdict(q, blocked).status == "VALID"
    q, leaks = outlet_example(gate_first=False, annotated=annotated)
    result = verdict(q, leaks)
    assert result.status == "INVALID"
    assert "外泄" in result.reason


@pytest.mark.parametrize("field,change", [
    ("units", {"name": 7}),
    ("units", {"spec": False}),
    ("pins", {"id": False}),
    ("pins", {"slot": True}),
    ("nets", {"src": None}),
    ("nets", {"dst": 7}),
    ("nets", {"path": ((10, 11), (11, True))}),
    ("nets", {"rate": True}),
])
def test_malformed_layout_fields_fail_at_both_boundaries(field, change):
    q, good = outlet_example(gate_first=True, annotated=True)
    first, *rest = getattr(good, field)
    bad = replace(good, **{field: (first._replace(**change), *rest)})
    assert verdict(q, bad).status == "INVALID"
    with pytest.raises(ValueError):
        GridLayout.from_dict(bad.to_dict())


def test_layout_values_are_not_silently_coerced():
    _, good = outlet_example(gate_first=True, annotated=True)
    raw = good.to_dict()
    raw["units"][0]["kind"] = "传送带"
    with pytest.raises(ValueError):
        GridLayout.from_dict(raw)
    with pytest.raises(ValueError):
        GridLayout.from_dict({"units": None})
