from itertools import combinations_with_replacement
import unittest

from blocks.upper.rates import distributions
from blocks.upper import Planner, Choices
from blocks.contract import BlockContract, Rect, Pin


class Allocation(unittest.TestCase):
    def test_all_integer_speeds(self):
        for n in range(1, 5):
            expected = {}
            for lanes in combinations_with_replacement(range(1, 21), n):
                expected.setdefault(sum(lanes), set()).add(lanes)
            for total, values in expected.items():
                self.assertEqual(values, set(distributions(n, total, 20)))

    def test_every_decoded_group_can_return_after_other_branches(self):
        # 只有一条左→右公边，能承载至多两条同向。将所有其他流固定为零。
        q = BlockContract(
            Rect(10, 10, 2, 2),
            pins=(Pin(3, "左", "进", "源矿", 7, 10, 11), Pin(7, "右", "出", "源矿", 7, 10, 11)),
        )

        def plans(encoding):
            p = Planner(q, 2, Choices(encoding=encoding))
            p.fix_frames((Rect(10, 10, 1, 2), Rect(11, 10, 1, 2)))
            p.fix_totals({(0, 1, "源矿"): (2, 7)})
            seen = []
            while True:
                result = p.next(budget_s=2)
                if result.status == "EXHAUSTED":
                    return sorted(seen)
                self.assertEqual(result.status, "PROPOSED")
                seen.append(
                    tuple(
                        sorted(pin.rate for pin in result.plan.children[0].pins if pin.side == "右")
                    )
                )
                self.assertLessEqual(len(seen), 3)

        self.assertEqual(plans("totals"), [(1, 6), (2, 5), (3, 4)])
        self.assertEqual(plans("totals"), plans("lanes"))
