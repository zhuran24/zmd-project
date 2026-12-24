"""开放子题的框外封口只用于模拟器装配核验。"""

import unittest
from blocks.contract import Unit, GridLayout, Contact
from blocks.replay import seal
from blocks.tests.belt_cases import belt, corridor


class LocalFixture(unittest.TestCase):
    def test_external_boxes_preserve_the_original(self):
        q = corridor(5, 8)
        actual = seal(q, belt())
        self.assertIsNotNone(actual)
        self.assertEqual(actual["施工"][:1], belt().manifest["施工"])
        self.assertEqual(sum(u["种类"][0] == "协议储存箱" for u in actual["施工"]), 2)

    def test_insufficient_room_does_not_invalidate_the_input(self):
        q = corridor(1, 8)
        layout = GridLayout(
            (Unit(("传送带", "左", "右"), (1, 8)),),
            (Contact(20, 8, "传送带"), Contact(21, 8, "传送带")),
        )
        self.assertIsNone(seal(q, layout))

    def test_fixture_has_one_correctly_facing_box_on_each_side(self):
        result = seal(corridor(5, 8), belt())
        boxes = [u for u in result["施工"] if u["种类"][0] == "协议储存箱"]
        self.assertEqual(len(boxes), 2)
        self.assertEqual([b["种类"][1] for b in boxes], ["右", "右"])
        self.assertEqual(sum(b["位置"][0] < 5 for b in boxes), 1)
        for b in boxes:
            self.assertTrue(b["位置"][1] <= 8 < b["位置"][1] + 3)

    def test_each_outer_mouth_is_reached_by_a_continuous_directed_track(self):
        from blocks.contract import BlockContract, Pin, Rect
        from blocks.verify import check

        for entry, exit_side, dx, dy in (
            ("左", "右", 1, 0), ("右", "左", -1, 0),
            ("上", "下", 0, 1), ("下", "上", 0, -1),
        ):
            with self.subTest(entry=entry):
                q = BlockContract(Rect(35, 35, 1, 1), pins=(
                    Pin(0, entry, "进", "源矿", 20, 35, 35),
                    Pin(1, exit_side, "出", "源矿", 20, 35, 35),
                ))
                img = GridLayout(
                    (Unit(("传送带", entry, exit_side), (35, 35)),),
                    (Contact(0, 35, "传送带"), Contact(1, 35, "传送带")),
                )
                self.assertEqual(check(q, img), "VALID")
                plan = seal(q, img)
                self.assertIsNotNone(plan)
                by_cell = {}
                for u in plan["施工"]:
                    x, y = u["位置"]
                    size = 3 if u["种类"][0] == "协议储存箱" else 1
                    for i in range(size):
                        for j in range(size):
                            self.assertNotIn((x + i, y + j), by_cell)
                            by_cell[x + i, y + j] = u
                for direction in (-1, 1):
                    for distance in range(1, 71):
                        point = (35 + direction * dx * distance, 35 + direction * dy * distance)
                        self.assertIn(point, by_cell, f"封口线路在 {point} 中断")
                        kind = by_cell[point]["种类"]
                        if kind[0] == "协议储存箱":
                            self.assertGreater(distance, 1)
                            self.assertEqual(kind[1], exit_side)
                            break
                        self.assertEqual(kind, ["传送带", entry, exit_side])
                    else:
                        self.fail("离开场地前没有接上测试箱")
