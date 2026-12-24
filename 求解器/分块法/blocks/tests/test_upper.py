from collections import Counter
import unittest

import pytest

from blocks.contract import BlockContract, Pin, Rect
from blocks.cases import problem
from blocks.partition import Exchange, verify_partition
from blocks.tests.test_partition import serpentine
from blocks.upper import Planner, Choices


def ring():
    pins = []
    for side, io, slot in (
        ("左", "进", 10),
        ("右", "出", 10),
        ("右", "进", 18),
        ("左", "出", 18),
        ("上", "进", 10),
        ("下", "出", 10),
        ("下", "进", 18),
        ("上", "出", 18),
    ):
        item = "源矿" if side in ("上", "下") else "蓝铁矿"
        pins.append(Pin(len(pins), side, io, item, 20, 10, 18, slot))
    return BlockContract(Rect(10, 10, 9, 9), pins=tuple(pins), reserves=(Rect(11, 11, 7, 7),))


class Upper(unittest.TestCase):
    def test_original_directions_and_repeat_crossing(self):
        for q, width, right, left in ((serpentine(), 1, 2, 1), (ring(), 4, 1, 1)):
            with self.subTest(frame=q.frame):
                p = Planner(q, count=2)
                p.fix_frames(
                    (
                        Rect(10, 10, width, q.frame.h),
                        Rect(10 + width, 10, q.frame.w - width, q.frame.h),
                    )
                )
                item = q.pins[0].item
                p.fix_flows((Exchange(0, 1, item, 20, right), Exchange(1, 0, item, 20, left)))
                proposed = p.next(budget_s=2)
                self.assertEqual(proposed.status, "PROPOSED")
                plan = proposed.plan
                verify_partition(q, plan.children, plan.exchanges)
                self.assertEqual(plan.crossings, right + left)
                self.assertEqual(
                    Counter(pin.io for pin in plan.children[0].pins if pin.side == "右"),
                    {"出": right, "进": left},
                )
                self.assertEqual(p.next(budget_s=2).status, "EXHAUSTED")

    def test_full_speed_directory_and_opposite_bridges(self):
        pins = tuple(
            Pin(k, side, io, "源矿", 7, 10, 10, 10)
            for k, (side, io) in enumerate((("左", "进"), ("右", "出"), ("右", "进"), ("左", "出")))
        )
        q = BlockContract(Rect(10, 10, 2, 1), pins=pins)
        p = Planner(q, 2)
        p.fix_flows((Exchange(0, 1, "源矿", 7, 1), Exchange(1, 0, "源矿", 7, 1)))
        result = p.next(budget_s=2)
        self.assertEqual(result.status, "PROPOSED")
        self.assertEqual(result.plan.crossings, 2)
        self.assertTrue(Choices().all_rates)

    @pytest.mark.smoke
    def test_full_factory_and_fixed_core_replay(self):
        from blocks.flow import balance

        q = problem(219)
        p = Planner(q, 2, Choices.factory(cap=218))
        result = p.next(budget_s=5)
        self.assertEqual(result.status, "PROPOSED")
        first = result.plan
        self.assertEqual(sum(b.machines for b in first.children), 219)
        self.assertFalse(balance(first.parent))
        self.assertEqual(first.parent.reserves[0].area, 36)
        self.assertEqual(len(first.parent.walls), 46)
        first.verify_for(q, p.choices)
        from dataclasses import replace

        moved = replace(
            first.parent,
            core=replace(
                first.parent.core, axis=("上下" if first.parent.core.axis == "左右" else "左右")
            ),
        )
        with self.assertRaises(ValueError):
            first.verify_for(moved, Choices())

    def test_idle_wall_slot_is_empty_not_an_extra_unit(self):
        from blocks.contract import Wall

        q = BlockContract(Rect(0, 0, 6, 6), walls=(Wall("左", 0),), target=(6, 6))
        result = Planner(q, 2).next(budget_s=1)
        self.assertEqual(result.status, "PROPOSED")
        self.assertEqual(result.plan.parent.reserves, (q.frame,))

    def test_overlap_counts_the_union_and_same_facility_only_once(self):
        q = BlockContract(Rect(2, 2, 6, 6), reserves=(Rect(2, 2, 2, 2),), target=(6, 6))
        r = Planner(q, 2).next(budget_s=1)
        self.assertEqual(r.status, "PROPOSED")
        self.assertEqual(r.plan.parent.reserves, (*q.reserves, q.frame))

    @pytest.mark.smoke
    def test_free_product_labels_include_split_after_merge(self):
        from blocks.contract import Lane

        q = problem(219)
        desired = (
            tuple(x for x in q.core.inputs if x.item != "高容谷地电池")
            + (Lane("高容谷地电池", 6),) * 2
        )
        p = Planner(q, 2, Choices(move_core=True, product_sinks="core"))
        p.fix_core_inputs(desired)
        r = p.next(budget_s=4)
        self.assertEqual(r.status, "PROPOSED")
        self.assertEqual(Counter(r.plan.parent.core.inputs), Counter(desired))

    def test_finding_a_position_can_resume_after_cp_returns_unknown(self):
        from unittest.mock import patch
        from ortools.sat.python import cp_model as cp
        from blocks.contract import Core
        from blocks.upper.facilities import PositionSearch

        q = BlockContract(Rect(2, 2, 10, 9), reserves=(Rect(2, 2, 1, 1),), core=Core(None, "左右"))
        source = PositionSearch(q, Choices(move_core=True))
        with patch.object(cp.CpSolver, "solve", autospec=True, return_value=cp.UNKNOWN) as solve:
            self.assertEqual(source.choose(2, 317).status, "UNKNOWN")
        solve.assert_called_once()
        self.assertGreater(solve.call_args.args[0].parameters.max_time_in_seconds, 0)
        found = source.choose(2, 317)
        self.assertEqual(found.status, "CHOSEN")
        self.assertEqual(found.question.core.xy, (3, 2))
        self.assertTrue(source.reject_current())
        self.assertEqual(source.choose(1, 317).status, "EXHAUSTED")
