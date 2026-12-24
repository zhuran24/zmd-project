"""先画出摆法，沿所有可选直缝拆开，再把下发的两份契约和原图对回去。"""

from collections import Counter
import unittest

from blocks import seam, verify
from blocks.contract import Contact, GridLayout, Rect, Unit
from blocks.partition import Exchange
from blocks.upper import Planner
from blocks.tests.test_partition import serpentine
from blocks.tests.test_upper import ring


def deliver(plan, units, slots):
    pictures = []
    for child in plan.children:
        piece = tuple(u for u in units if child.frame.contains(u.xy))
        kinds = {u.xy: u.kind[0] for u in piece}
        contacts = []
        for p in child.pins:
            slot = p.slot if p.slot is not None else slots[p.id]
            xy = child.frame.cell(p.side, slot)
            contacts.append(Contact(p.id, slot, kinds[xy]))
        pictures.append(GridLayout(piece, tuple(contacts), occupied_cells=tuple(kinds)))
    return tuple(pictures)


class RoundTrip(unittest.TestCase):
    def check_two_blocks(self, q, units, rectangles, flows, slots):
        planner = Planner(q, 2)
        planner.fix_frames(rectangles)
        planner.fix_flows(flows)
        proposed = planner.next(budget_s=1)
        self.assertEqual(proposed.status, "PROPOSED")
        plan = proposed.plan
        pictures = deliver(plan, units, slots)
        for child, layout in zip(plan.children, pictures):
            verify.check(child, layout)
        joined = seam.combine(plan, pictures, 1)
        self.assertIsNotNone(joined.layout, joined.reason)
        self.assertEqual(
            Counter((u.xy, u.kind) for u in joined.layout.units),
            Counter((u.xy, u.kind) for u in units),
        )
        verify.check(q, joined.layout)
        return plan, pictures

    def test_ring_across_every_vertical_and_horizontal_cut(self):
        # 中央 7×7 留空。在上、下两条路上反向送同一种矿。竖向另有两条反向源矿。
        units = [Unit(("桥接器", "上"), (x, y)) for x in (10, 18) for y in (10, 18)]
        for i in range(11, 18):
            units.extend(
                [
                    Unit(("传送带", "左", "右"), (i, 10)),
                    Unit(("传送带", "右", "左"), (i, 18)),
                    Unit(("传送带", "上", "下"), (10, i)),
                    Unit(("传送带", "下", "上"), (18, i)),
                ]
            )
        for n in range(1, 9):
            for vertical in (True, False):
                if vertical:
                    rectangles = (Rect(10, 10, n, 9), Rect(10 + n, 10, 9 - n, 9))
                    item = "蓝铁矿"
                else:
                    rectangles = (Rect(10, 10, 9, n), Rect(10, 10 + n, 9, 9 - n))
                    item = "源矿"
                with self.subTest(n=n, vertical=vertical):
                    self.check_two_blocks(
                        ring(),
                        units,
                        rectangles,
                        (Exchange(0, 1, item, 20, 1), Exchange(1, 0, item, 20, 1)),
                        {8: 10, 9: 18},
                    )

    def test_serpentine_three_crossings_one_source(self):
        units = [
            Unit(("传送带", a, b), (x + 10, y + 10))
            for x, y, a, b in [
                (0, 0, "左", "右"),
                (1, 0, "左", "下"),
                (1, 1, "上", "左"),
                (0, 1, "右", "下"),
                (0, 2, "上", "右"),
                (1, 2, "左", "右"),
            ]
        ]
        self.check_two_blocks(
            serpentine(),
            units,
            (Rect(10, 10, 1, 3), Rect(11, 10, 1, 3)),
            (Exchange(0, 1, "源矿", 20, 2), Exchange(1, 0, "源矿", 20, 1)),
            {2: 10, 3: 12, 4: 11},
        )
