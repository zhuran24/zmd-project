import unittest
from dataclasses import replace

from blocks.contract import BlockContract, Pin, Rect, Power, Unit, Contact, GridLayout, Count
from blocks.power import select_poles


class SharedPower(unittest.TestCase):
    def test_outer_neighbour_cannot_be_used_as_a_pole(self):
        # 左侧直带不占用框外的两格，但它必须能和上方邻区相接。
        q = BlockContract(
            Rect(30, 30, 4, 3),
            specs=(Count("碎源矿", 1),),
            pins=(Pin(0, "上", "进", "钢块", 20, 30, 30, 30),),
        )
        units = (Unit(("制造", "粉碎机", "下"), (31, 30), "m", "碎源矿"),)
        cells = tuple(q.frame.cells())
        picture = GridLayout(units, (Contact(0, 30, "传送带"),), occupied_cells=cells)
        forbidden = tuple(
            (x, y) for x in range(24, 39) for y in range(24, 38) if (x, y) != (30, 28)
        )
        limited = replace(q, power=Power(forbidden=forbidden))
        self.assertIsNone(select_poles(limited, (picture,), 1))
        allowed = select_poles(q, (picture,), 1)
        self.assertTrue(allowed)
        self.assertNotIn((30, 28), allowed)
        self.assertIsNone(select_poles(replace(q, power=Power("fixed_shared")), (picture,), 1))


class Pinning(unittest.TestCase):
    def test_slot_assignment_finds_the_permutation_and_respects_fixed_values(self):
        from blocks.seam import slot_choices

        a = BlockContract(
            Rect(10, 10, 3, 2),
            pins=(Pin(8, "右", "出", "源矿", 20, 10, 11), Pin(1, "右", "出", "源矿", 20, 10, 10)),
        )
        b = BlockContract(
            Rect(13, 10, 3, 2),
            pins=(Pin(8, "左", "进", "源矿", 20, 10, 11), Pin(1, "左", "进", "源矿", 20, 10, 11)),
        )
        self.assertEqual(next(slot_choices((a, b), 1)), {8: 11, 1: 10})
        b = replace(b, pins=(replace(b.pins[0], slot=10), b.pins[1]))
        self.assertEqual(list(slot_choices((a, b), 1)), [])

    def test_unmatched_or_mismatched_ports_do_not_become_a_seam(self):
        from blocks.seam import links

        a = BlockContract(Rect(10, 10, 3, 2), pins=(Pin(10, "右", "出", "源矿", 20, 10, 11),))
        b = BlockContract(Rect(13, 10, 3, 2), pins=(Pin(10, "左", "进", "蓝铁矿", 20, 10, 11),))
        with self.assertRaises(ValueError):
            links((a, b))
        # 没有共同编号的内缝不能被当成父块外口。
        b = replace(b, pins=(replace(b.pins[0], id=40),))
        with self.assertRaises(ValueError):
            links((a, b))


class PoleScope(unittest.TestCase):
    def test_fixed_shared_can_add_only_inside(self):
        q = BlockContract(
            Rect(10, 10, 5, 3), specs=(Count("碎源矿", 1),), power=Power("fixed_shared")
        )
        unit = Unit(("制造", "粉碎机", "下"), (10, 10), "machine", "碎源矿")
        g = GridLayout((unit,), ())
        placed = select_poles(q, (g,), 1)
        self.assertTrue(placed)
        self.assertTrue(all(p in ((13, 10), (13, 11)) for p in placed))
        external = (8, 10)
        self.assertEqual(
            select_poles(replace(q, power=Power("fixed_shared", (external,))), (g,), 1), (external,)
        )
        self.assertIsNone(
            select_poles(replace(q, power=Power("self_contained", (external,))), (g,), 1)
        )


class ReservationTime(unittest.TestCase):
    def test_solver_time_between_choices_does_not_spend_slot_budget(self):
        from unittest.mock import patch
        from blocks.seam import slot_choices

        a = BlockContract(Rect(10, 10, 3, 2), pins=(Pin(8, "右", "出", "源矿", 20, 10, 11),))
        b = BlockContract(Rect(13, 10, 3, 2), pins=(Pin(8, "左", "进", "源矿", 20, 10, 11),))
        with patch("blocks.seam.monotonic", return_value=1.0) as clock:
            stream = slot_choices((a, b), 1)
            first = next(stream)
            clock.return_value = 10.0
            self.assertEqual({first[8], next(stream)[8]}, {10, 11})


class RetryRealSeam(unittest.TestCase):
    def test_blank_contact_kind_cannot_turn_belts_into_machines(self):
        from blocks.partition import Region, split, Exchange
        from blocks.seam import combine

        q = BlockContract(
            Rect(10, 10, 2, 1),
            pins=(Pin(0, "左", "进", "源矿", 20, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10)),
        )
        plan = split(
            q,
            (Region(Rect(10, 10, 1, 1)), Region(Rect(11, 10, 1, 1))),
            (Exchange(0, 1, "源矿", 20, 1),),
            (0, 1),
        )
        images = tuple(
            GridLayout(
                (Unit(("传送带", "左", "右"), (c.frame.x, 10)),),
                tuple(Contact(p.id, 10, "") for p in c.pins),
            )
            for c in plan.children
        )
        self.assertIsNotNone(combine(plan, images, 1).layout)
        self.assertEqual(combine(plan, images, 0).status, "UNDECIDED")

    def test_repair_can_avoid_an_extra_bridge_without_rewriting_slots(self):
        from blocks.seam import repairs, combine
        from blocks.partition import Region, split, Exchange
        from blocks.lower.shared import assemble_layout

        q = BlockContract(
            Rect(2, 2, 6, 4),
            specs=(Count("炼蓝铁块", 2),),
            pins=tuple(
                Pin(i, side, io, item, 20, x, x)
                for i, (side, io, item, x) in enumerate(
                    (
                        ("上", "进", "蓝铁矿", 3),
                        ("上", "进", "蓝铁矿", 6),
                        ("下", "出", "蓝铁块", 3),
                        ("下", "出", "蓝铁块", 6),
                    )
                )
            ),
            power=Power("relaxed_ignore"),
        )
        plan = split(
            q,
            (Region(Rect(2, 2, 6, 3), q.specs), Region(Rect(2, 5, 6, 1))),
            (Exchange(0, 1, "蓝铁块", 20, 2),),
            (0, 0, 1, 1),
        )
        furnaces = [Unit(("制造", "精炼炉", "下"), (x, 2), f"m{x}", "炼蓝铁块") for x in (2, 5)]
        lines = [Unit(("传送带", "上", "下"), (x, 5)) for x in (3, 6)]
        labels = {2: 3, 3: 6, 4: 3, 5: 6}
        a = assemble_layout(plan.children[0], furnaces, (), {0: 3, 1: 6, 4: 3, 5: 6}, [], "test")
        b = assemble_layout(
            plan.children[1], lines + [Unit(("桥接器", "上"), (4, 5))], (), labels, [], "test"
        )
        self.assertEqual(combine(plan, (a, b), 1).status, "CONFLICT")
        self.assertTrue(
            any(
                (4, 5) in variants[1].temporary.forbidden_bridges
                for variants in repairs(plan, (a, b), 1)
            )
        )
        c = assemble_layout(plan.children[1], lines, (), labels, [], "test")
        self.assertEqual(combine(plan, (a, c), 1).status, "JOINED")


class ParentBoundary(unittest.TestCase):
    def test_merged_image_is_checked_against_the_parent_outer_mouth(self):
        from unittest.mock import patch
        from blocks import seam, verify
        from blocks.tests.belt_cases import straight_seam

        plan, pictures = straight_seam()
        for child, image in zip(plan.children, pictures, strict=True):
            self.assertEqual(verify.check(child, image), "VALID")

        # 桩体覆盖 (3,8) 到 (4,9)，恰好堵住父题左口的外邻格 (4,8)。
        with patch.object(seam, "select_poles", return_value=((3, 8),)):
            blocked = seam.combine(plan, pictures, 2)
        self.assertEqual(blocked.status, "CONFLICT")
        self.assertIn("框外邻格", blocked.reason)
        self.assertIsNone(blocked.layout)

        with patch.object(seam, "select_poles", return_value=((3, 10),)):
            clear = seam.combine(plan, pictures, 2)
        self.assertEqual(clear.status, "JOINED")
        self.assertEqual(clear.layout.poles, ((3, 10),))
        self.assertEqual(verify.check(plan.parent, clear.layout), "VALID")

    def test_pole_search_timeout_does_not_reject_the_pair_of_images(self):
        from unittest.mock import patch
        from blocks import seam
        from blocks.tests.belt_cases import straight_seam

        plan, pictures = straight_seam()
        with patch.object(seam, "select_poles", side_effect=seam.PoleTimeout("选桩到时")) as choose:
            result = seam.combine(plan, pictures, 2)
        choose.assert_called_once()
        self.assertGreater(choose.call_args.args[2], 0)
        self.assertEqual((result.status, result.reason), ("UNDECIDED", "选桩到时"))
