import unittest
from dataclasses import replace

from blocks.contract import BlockContract, Count, Rect, Pin
from blocks.relax import inspect_block, packing_status, projection, prove_empty
from blocks.tests.test_upper import ring


class Projection(unittest.TestCase):
    def test_no_time_is_not_a_packing_proof(self):
        # 两个 3×3 可并排放下。该例会进入装箱求解，不能被快速面积筛判死。
        q = BlockContract(Rect(10, 10, 6, 3), specs=(Count("炼蓝铁块", 2),))
        demand = projection(q)
        self.assertEqual(packing_status(demand, 0), "UNKNOWN")
        self.assertIs(prove_empty(demand, 0), False)
        self.assertEqual(packing_status(demand, 2), "FEASIBLE")
        self.assertIs(prove_empty(demand, 2), False)

    def test_only_the_forced_section_matters(self):
        pins = (Pin(0, "左", "进", "源矿", 20, 10, 14), Pin(1, "右", "出", "源矿", 20, 10, 14))
        q = BlockContract(Rect(10, 10, 6, 5), pins=pins, reserves=(Rect(12, 10, 1, 5),))
        certificate = inspect_block(q, budget_s=0.1)
        self.assertIsNotNone(certificate)
        self.assertTrue(certificate.matches(q))
        open_one_cell = replace(q, reserves=(Rect(12, 10, 1, 4),))
        self.assertFalse(certificate.matches(open_one_cell))
        self.assertIsNone(inspect_block(open_one_cell, budget_s=0.1))
        self.assertIsNone(inspect_block(ring(), budget_s=0.1))

    def test_area_is_not_sufficient_for_packing(self):
        two = BlockContract(Rect(10, 10, 5, 4), specs=(Count("炼蓝铁块", 2),))
        self.assertTrue(prove_empty(projection(two), 0.5))
        self.assertFalse(prove_empty(projection(replace(two, frame=Rect(10, 10, 6, 3))), 0.5))
