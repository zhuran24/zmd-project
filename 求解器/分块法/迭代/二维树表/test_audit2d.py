"""验收层的错列共边和跨合同复用反例。"""

import copy
from pathlib import Path
import unittest

from audit2d import (
    case_folder,
    compare_contracts,
    geometry,
    grouping,
    model_key,
    pin_check,
)


def wall_plan():
    frame = [0, 0, 12, 36]
    mouths = [dict(边="左", 起=3 * i, 数=1, 矿="蓝铁矿") for i in range(12)]
    parent = dict(版本=1, 框=frame, 规格={}, 过界带=[], 墙口=mouths)
    leaf = {
        k: dict(版本=1, 框=f, 规格={}, 过界带=[])
        for k, f in {
            "A": [0, 0, 6, 18],
            "B": [0, 18, 6, 18],
            "C": [6, 0, 6, 17],
            "D": [6, 17, 6, 19],
        }.items()
    }
    leaf["A"]["墙口"] = mouths[:6]
    leaf["B"]["墙口"] = mouths[:6]
    leaf["A"]["过界带"] = [dict(边="右", 向="出", 货="蓝铁矿", 速=20)]
    leaf["D"]["过界带"] = [dict(边="左", 向="进", 货="蓝铁矿", 速=20)]
    return dict(父=parent, 叶=leaf, 线路=[["A", "D", "蓝铁矿", 1]])


class AuditTests(unittest.TestCase):
    def test_group_machine_inventory_is_exact(self):
        original = dict(版本=1, 框=[7, 7, 9, 9], 过界带=[], 规格={"炼蓝铁块": 2})
        group = dict(
            父=original,
            叶上限=5,
            成员={"A": ["炼蓝铁块/1"], "B": ["炼蓝铁块/2"]},
            规格={"A": {"炼蓝铁块": 1}, "B": {"炼蓝铁块": 1}},
        )
        self.assertEqual(grouping(group, original, "44甲细"), (5, 2))
        with self.assertRaisesRegex(ValueError, "台数上限"):
            grouping(group, original, "44甲")
        wrong = copy.deepcopy(group)
        wrong["规格"]["B"] = {"研致密蓝铁": 1}
        with self.assertRaisesRegex(ValueError, "归档规格"):
            grouping(wrong, original, "44甲细")
        wrong = copy.deepcopy(group)
        wrong["成员"]["B"] = ["炼蓝铁块/1"]
        with self.assertRaisesRegex(ValueError, "覆盖标准题"):
            grouping(wrong, original, "44甲细")

    def test_case_name_cannot_select_another_directory(self):
        root = Path.cwd()
        self.assertEqual(case_folder(root, "44甲"), root / "44甲")
        for name in ("..", "../18甲", "44甲/../18甲", str(root / "18甲")):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "案例目录名非法"):
                    case_folder(root, name)

    def test_single_row_overlap_and_wall_rounding(self):
        plan = wall_plan()
        own, tree = geometry(plan, plan["父"], 6)
        self.assertEqual(len(own), 12 * 36)
        self.assertEqual(tree[0], 0)
        plan["线路"][0][3] = 2
        with self.assertRaisesRegex(ValueError, "超真实共边容量"):
            geometry(plan, plan["父"], 6)

    def test_zero_overlap_is_not_a_route(self):
        plan = wall_plan()
        plan["叶"]["C"]["框"][3] = 18
        plan["叶"]["D"]["框"][1::2] = [18, 18]
        with self.assertRaisesRegex(ValueError, "缺乏真实共边"):
            geometry(plan, plan["父"], 6)

    def test_one_changed_wall_mouth_is_rejected(self):
        plan = wall_plan()
        plan["叶"]["B"]["墙口"] = copy.deepcopy(plan["叶"]["B"]["墙口"])
        plan["叶"]["B"]["墙口"][0]["起"] = 1
        with self.assertRaisesRegex(ValueError, "相对墙口"):
            geometry(plan, plan["父"], 6)

    def test_cache_translation_with_same_base_side_and_wall_mouths(self):
        plan = wall_plan()
        source, target = plan["叶"]["A"], copy.deepcopy(plan["叶"]["A"])
        # Move inside the base vertically without changing any base border.
        source = dict(source, 框=[0, 9, 6, 18])
        target["框"] = [0, 12, 6, 18]
        self.assertFalse(
            compare_contracts(
                source, target, model_key(source), model_key(target), "证无解"
            )
        )
        for wrong in (
            dict(target, 框=[1, 12, 6, 18]),
            dict(target, 框=[0, 12, 7, 18]),
            dict(target, 墙口=target["墙口"][1:]),
            dict(target, 过界带=[dict(target["过界带"][0], 速=10)]),
            dict(target, 规格={"炼蓝铁块": 1}),
        ):
            with self.subTest(contradiction=wrong):
                with self.assertRaisesRegex(ValueError, "同合同复用"):
                    compare_contracts(
                        source, wrong, model_key(source), model_key(wrong), "证无解"
                    )

    def test_fixed_port_can_be_proven_by_witness_only(self):
        source = wall_plan()["叶"]["A"]
        fixed = dict(source["过界带"][0], 格=5)
        target = dict(source, 过界带=[fixed])
        self.assertEqual(
            compare_contracts(
                source, target, model_key(source), model_key(target), "摆出"
            ),
            "见证满足新格段",
        )
        with self.assertRaisesRegex(ValueError, "不同约束"):
            compare_contracts(
                source, target, model_key(source), model_key(target), "证无解"
            )
        witness = dict(
            实际格位=[dict(fixed, 名="口", 位置=[5, 5])],
            线路=[dict(从="机", 到="口", 货="蓝铁矿", 速=20, 路径=[[5, 5], [6, 5]])],
        )
        self.assertEqual(len(pin_check(target, witness)), 1)
        witness["线路"][0]["速"] = 10
        with self.assertRaisesRegex(ValueError, "货速"):
            pin_check(target, witness)


if __name__ == "__main__":
    unittest.main()
