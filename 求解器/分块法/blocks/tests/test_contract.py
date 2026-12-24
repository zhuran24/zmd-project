"""合同字段和按货种分别记账的进出流。"""

from collections import Counter
import unittest

import pytest

from blocks.contract import BlockContract, Pin, Rect, Restrictions
from blocks.flow import balance


class ContractBoundary(unittest.TestCase):
    def test_grid_step_and_port_names_round_trip(self):
        from blocks.contract import SIDES, direction_between, parse_pin_name, pin_name, step

        for point in ((0, 0), (69, 69)):
            for side in SIDES:
                self.assertEqual(direction_between(point, step(point, side)), side)
        for number in (0, 1, 20, 103):
            self.assertEqual(parse_pin_name(pin_name(number)), number)
        for value in (-1, True, 1.5, "20"):
            with self.assertRaises(ValueError):
                pin_name(value)
        for name in ("pin:", "pin:00", "pin:-1", "pin:²", "20", None):
            with self.assertRaises(ValueError):
                parse_pin_name(name)

    def test_catalog_names_the_inventory_limits(self):
        from blocks.catalog import BOX_SLOTS, DUAL_SLOT_MACHINES, STOCK_PER_SLOT

        self.assertEqual((STOCK_PER_SLOT, BOX_SLOTS), (50, 6))
        self.assertEqual(set(DUAL_SLOT_MACHINES), {"研磨机", "封装机", "灌装机"})

    def test_covering_poles_match_physical_intersection(self):
        from blocks.contract import Rect, coverage, covering_pole_coords, pole_body

        field = Rect(3, 4, 23, 25)
        for device in (Rect(3, 4, 1, 1), Rect(12, 12, 3, 5), Rect(24, 25, 2, 4)):
            expected = {
                p for p in field.cells()
                if field.intersect(pole_body(p)) == pole_body(p) and coverage(p).intersect(device)
            }
            self.assertEqual(set(covering_pole_coords(device, field)), expected)

    def test_restriction_is_an_intersection(self):
        q = BlockContract.from_dict(
            {
                "框": [10, 10, 2, 3],
                "过界带": [
                    dict(id=9, 边="左", 向="进", 货="源矿", 速=20, 段=[10, 12], 格=10),
                    dict(id=5, 边="右", 向="出", 货="源矿", 速=20, 段=[10, 12]),
                ],
            }
        )
        with self.assertRaises(ValueError):
            q.restrict(Restrictions(pinned=((9, 11),)))
        narrowed = q.restrict(Restrictions(pinned=((5, 11),)))
        self.assertIsNone(q.pins[1].slot)
        self.assertEqual(narrowed.pins[1].slot, 11)
        self.assertEqual(BlockContract.from_dict(narrowed.to_dict()), narrowed)
        self.assertTrue(narrowed.temporary)
        self.assertFalse(q.temporary)

    def test_documented_problems(self):
        from blocks.cases import problem, wall_layouts

        for n in (18, 24, 44, 219):
            q = problem(n)
            self.assertEqual(q.machines, n)
            self.assertEqual(balance(q), Counter())
            self.assertEqual(q, BlockContract.from_dict(q.to_dict()))
        self.assertEqual(len(wall_layouts()), 47)
        for layout in wall_layouts():
            cells = set(c for wall in layout for c in wall.rect((70, 70)).cells())
            self.assertEqual(len(cells), 138)
        self.assertEqual(problem(44).frame.w, 28)
        self.assertEqual(problem(219).target, (6, 6))

    def test_invalid_data_fails_before_solve(self):
        from blocks.contract import Rect, Count, Core, CoreOutput, Wall, Pin, Rules
        from blocks.validate import validate
        from dataclasses import replace

        q = BlockContract(Rect(0, 10, 15, 15), walls=(Wall("左", 10),))
        for bad in (
            (Count("源矿", -1),),
            (Count("油", 0),),
            (Count("源矿", 0), Count("源矿", 0)),
            (Count("源矿", 0.5),),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate(replace(q, quota=bad))
        with self.assertRaises(ValueError):
            validate(replace(q, quota=(Count("源矿", 1),), walls=(Wall("左", 10, "源矿"),)))
        with self.assertRaises(ValueError):
            validate(replace(q, core=Core((4, 13), "上下", (CoreOutput("上", "源矿", 4),))))
        with self.assertRaises(ValueError):
            validate(replace(q, rules=Rules(forbid_mouth_cells=((4, 13, "上"),))))
        q = replace(q, pins=(Pin(2, "上", "进", "源矿", 20, 0, 14),))
        with self.assertRaises(ValueError):
            q.restrict(Restrictions(pinned=((2, 10.5),)))

    def test_both_input_forms_reject_the_same_impossible_types(self):
        from blocks.contract import Box, Core, Lane, Power, Rect, Wall
        from blocks.validate import validate
        from dataclasses import replace

        valid = BlockContract(Rect(0, 0, 30, 30))
        for bad in (
            replace(valid, power=Power(fixed=((1.2, 1),))),
            replace(valid, boxes=(Box("高容谷地电池", (4.5,)),)),
            replace(valid, core=Core((1, 1), "左右", inputs=(Lane("源矿", True),))),
            replace(valid, walls=(Wall("左", 0), Wall("左", 0))),
            replace(valid, reserves=(Rect(0.5, 0, 2, 3),)),
            replace(valid, target=(-1, 1)),
        ):
            with self.subTest(q=bad):
                with self.assertRaises(ValueError):
                    validate(bad)
                with self.assertRaises(ValueError):
                    BlockContract.from_dict(bad.to_dict())
        with self.assertRaises(ValueError):
            BlockContract.from_dict({"框": [0, 0, 6, 6], "禁用格": [[0, 0]]})

    def test_empty_wall_slot_and_seeding(self):
        from blocks.contract import Unit, Rect, Wall, Count
        from dataclasses import replace

        wall = Wall("左", 0)
        q = BlockContract(Rect(0, 0, 6, 6), walls=(wall, Wall("左", 3)))
        self.assertTrue(q.is_idle(wall))
        flexible = replace(q, quota=(Count("蓝铁矿", 1),))
        self.assertFalse(flexible.is_idle(wall))
        self.assertTrue(flexible.may_be_idle(wall))
        unit = Unit(("制造", "种植机", "右"), (0, 0), "甲", "砂叶整圈种植")
        self.assertEqual(unit.seed_command, ("放货", "甲", "砂叶种子", 20))

    def test_factory_cannot_count_a_strip_as_the_minimum_square(self):
        from blocks.cases import problem
        from blocks.contract import Rect
        from dataclasses import replace

        q = replace(problem(219), target=None, reserves=(Rect(20, 20, 1, 1),))
        self.assertEqual(q.required_size, (6, 6))

    def test_nested_unknown_keys_are_never_ignored(self):
        for value in [
            {"墙口": [{"边": "左", "起": 0, "数": 2, "矿": "源矿"}]},
            {"供电": {"modee": "fixed_shared"}},
            {"核心": {"取货轴": "左右", "出矿": [{"矿": "源矿", "数": 1, "侧": "上"}]}},
            {"过界带": [{"边": "右", "向": "出", "货": "源矿", "速": 20, "固定格": 2}]},
        ]:
            with self.subTest(case=value), self.assertRaises(ValueError):
                BlockContract.from_dict({"框": [0, 0, 12, 12], **value})


@pytest.mark.parametrize("incoming,outgoing,expected", [
    (("源矿", 20), None, {"源矿": 20}),
    (None, ("源矿", 20), {"源矿": -20}),
    (("源矿", 20), ("源矿", 7), {"源矿": 13}),
    (("源矿", 20), ("蓝铁矿", 20), {"源矿": 20, "蓝铁矿": -20}),
])
def test_external_supply_and_demand_keep_sign_and_item(incoming, outgoing, expected):
    pins = []
    if incoming:
        pins.append(Pin(1, "左", "进", *incoming, 8, 8))
    if outgoing:
        pins.append(Pin(2, "右", "出", *outgoing, 8, 8))
    q = BlockContract(Rect(5, 8, 1, 1), pins=tuple(pins))
    assert balance(q) == Counter(expected)
