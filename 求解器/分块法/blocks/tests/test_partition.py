"""把实物的交接数代回公开的分块接口。"""

from collections import Counter
from dataclasses import replace
import unittest

from blocks.contract import BlockContract, Pin, Rect
from blocks.partition import Region, Exchange, split, verify_partition


def serpentine():
    return BlockContract(
        Rect(10, 10, 2, 3),
        pins=(
            Pin(0, "左", "进", "源矿", 20, 10, 12, 10),
            Pin(1, "右", "出", "源矿", 20, 10, 12, 12),
        ),
    )


class Transfer(unittest.TestCase):
    def test_unplaced_parent_core_rejected_before_child_checks(self):
        from blocks.contract import Core

        q = BlockContract(Rect(2, 2, 18, 9), core=Core(None, "左右"))
        children = (replace(q, frame=Rect(2, 2, 9, 9)), BlockContract(Rect(11, 2, 9, 9)))
        fixed = Core((2, 2), "左右")
        located = (replace(children[0], core=fixed), children[1])
        verify_partition(replace(q, core=fixed), located, ())
        # 两级都用 ValueError，记录真实校验顺序，确保在读取子题前就拒绝父题。
        from unittest.mock import patch
        from blocks import partition

        with patch.object(partition, "validate", wraps=partition.validate) as validated:
            with self.assertRaises(ValueError):
                verify_partition(q, children, ())
        validated.assert_called_once_with(q)

    def test_child_cannot_introduce_a_new_free_reserve(self):
        q = BlockContract(Rect(2, 2, 4, 2))
        regions = (Region(Rect(2, 2, 2, 2)), Region(Rect(4, 2, 2, 2)))
        plan = split(q, regions, (), ())
        verify_partition(q, plan.children, ())
        a, b = plan.children
        with self.assertRaises(ValueError):
            verify_partition(q, (replace(a, target=(1, 1)), b), ())

    def test_crossings_preserved_and_upstream_slots_checked(self):
        q = serpentine()
        regions = (Region(Rect(10, 10, 1, 3)), Region(Rect(11, 10, 1, 3)))
        flows = (Exchange(0, 1, "源矿", 20, 2), Exchange(1, 0, "源矿", 20, 1))
        plan = split(q, regions, flows, (0, 1))
        self.assertEqual(plan.children[0].pins[0], q.pins[0])
        cross = [p for p in plan.children[0].pins if p.side == "右"]
        self.assertEqual(Counter(p.io for p in cross), {"进": 1, "出": 2})
        a, b = plan.children
        changed = replace(a, pins=(replace(a.pins[0], slot=11), *a.pins[1:]))
        with self.assertRaises(ValueError):
            verify_partition(q, (changed, b), flows)

    def test_opposite_directions_have_separate_capacity(self):
        # 桥的同一边有两个方向的独立端口。这里只验上层的必要容量。
        pins = tuple(
            Pin(k, side, io, "源矿", 20, 10, 10, 10)
            for k, (side, io) in enumerate((("左", "进"), ("右", "出"), ("右", "进"), ("左", "出")))
        )
        q = BlockContract(Rect(10, 10, 2, 1), pins=pins)
        regions = (Region(Rect(10, 10, 1, 1)), Region(Rect(11, 10, 1, 1)))
        flows = (Exchange(0, 1, "源矿", 20, 1), Exchange(1, 0, "源矿", 20, 1))
        plan = split(q, regions, flows, (0, 1, 1, 0))
        self.assertEqual(plan.crossings, 2)
        with self.assertRaises(ValueError):
            verify_partition(replace(q, target=(1, 1)), plan.children, flows)
        with self.assertRaises(ValueError):
            verify_partition(q, plan.children, ())
        with self.assertRaises(ValueError):
            verify_partition(q, tuple(replace(c, pins=c.pins[:2]) for c in plan.children), flows)
