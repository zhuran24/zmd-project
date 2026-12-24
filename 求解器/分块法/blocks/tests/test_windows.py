"""实切以原图为见证。另将三个旧命令例题分别检验静态口位、回种和面积。"""

from dataclasses import replace
import json
from pathlib import Path
from time import monotonic

import pytest

from blocks import native, verify
from blocks.contract import BlockContract, Count, GridLayout, Pin, Power, Rect
from blocks.flow import balance
from blocks.lower.necessary import check_necessary
from blocks.native.network import network

WINDOWS = Path(__file__).with_name("evidence") / "实切"


def _pair(name):
    data = json.loads((WINDOWS / f"{name}.json").read_text())
    q = BlockContract.from_dict(data["q"])
    g = GridLayout.from_dict(data["g"])
    assert q.power.mode == "self_contained"
    assert verify.check(q, g) == "VALID"
    return q, g


@pytest.mark.parametrize(
    "name",
    (
        "实01-荞园",
        "实02-研磨",
        "实03-薄块",
        "实04-含核",
        "实05-封装链",
        "实06-下墙",
        "实07-下墙钢链",
        "实08-半载钢瓶",
    ),
)
def test_reference_window(name):
    q, g = _pair(name)
    assert {p.id: p.slot for p in q.pins} == {c.id: c.slot for c in g.pins}
    if name == "实08-半载钢瓶":
        assert g.poles == ((59, 21),)


@pytest.mark.smoke
def test_native_constructs_the_pinned_core_window():
    q, _ = _pair("实04-含核")
    q = replace(q, power=Power("relaxed_shared_pool"))
    native.prepare()
    trial = native.construct(q, budget_s=4, workers=2, seed=317)
    assert trial.layout is not None, trial.reason
    assert verify.check(q, trial.layout) == "VALID"


def test_narrow_fixture_does_not_constrain_the_inner_layout():
    q, g = _pair("对照-窄夹具")
    assert q.frame.x == 1
    assert all(q.frame.contains(unit.xy) for unit in g.units)


def test_half_load_grinding_has_three_fixed_global_slots():
    q, _ = _pair("半载研磨")
    assert [(p.side, p.slot, p.rate) for p in q.pins] == [
        ("左", 23, 20),
        ("上", 26, 10),
        ("右", 27, 10),
    ]


@pytest.mark.parametrize("seed,splitters", [(0, 0), (1, 1)])
def test_half_circle_sand_leaf_returns_seeds_in_both_networks(seed, splitters):
    q, g = _pair("半圈砂叶")
    (plant,) = [u for u in g.units if u.spec == "砂叶半圈种植"]
    assert g.opening == (("放货", plant.name, "砂叶种子", 40),)
    bodies, wires, _ = network(q, seed)
    assert sum(b.kind == "分流器" for b in bodies) == splitters
    (seed_lane,) = [w for w in wires if w.item == "砂叶种子"]
    assert seed_lane.rate == 20
    assert bodies[seed_lane.src].spec == "砂叶半载采种"
    assert bodies[seed_lane.dst].spec == plant.spec


def test_shrunken_window_fails_on_body_area_even_with_free_bottom_pins():
    # 旧题底边的局部 9、10 已越界，放宽到整条底边。框外空地不占本题面积。
    q = BlockContract(
        Rect(30, 0, 7, 7),
        specs=(Count("砂叶满载采种", 1), Count("砂叶整圈种植", 2)),
        pins=(
            Pin(0, "下", "进", "砂叶", 20, 30, 36),
            Pin(1, "下", "出", "砂叶", 20, 30, 36),
            Pin(2, "左", "出", "砂叶", 20, 0, 6, 6),
        ),
    )
    q = BlockContract.from_dict(q.to_dict())
    assert not balance(q)
    denial = check_necessary(q, monotonic() + 1)
    assert denial.complete_space
    assert denial.tag == "rigid_area_exceeds_free:75>49"
