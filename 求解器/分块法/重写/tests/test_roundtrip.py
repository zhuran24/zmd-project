"""从能摆出的实物推回契约，并通过求解、分割和拼接的公开入口复查。"""
from __future__ import annotations

import unittest

from 重写 import leaf, seam, upper
from 重写.tests.test_replay import block


def square_frame():
    # 四条直路分走四边，每一角一座桥。四条带中的每一条都有外部起点和终点。
    return block(9, 9, {}, [
        ("左", "进", "蓝铁矿", 20, 10), ("右", "出", "蓝铁矿", 20, 10),
        ("右", "进", "蓝铁矿", 20, 18), ("左", "出", "蓝铁矿", 20, 18),
        ("上", "进", "源矿", 20, 10), ("下", "出", "源矿", 20, 10),
        ("下", "进", "源矿", 20, 18), ("上", "出", "源矿", 20, 18),
    ], empty=[[11, 11, 7, 7]])


class FlowRoundTrip(unittest.TestCase):
    def test_one_lane_can_cross_the_same_border_three_times(self):
        # 2×3 中单条带蛇形穿过左、右两列，依次向右、向左、再向右。
        q = block(2, 3, {}, [("左", "进", "源矿", 20, 10), ("右", "出", "源矿", 20, 12)])
        model = upper.FreeRectPartitioner(q, m=2, proof_mode=True)
        model.model.add(model.widths[0] == 1)
        model.model.add(model.heights[0] == 3)
        model.model.add(model.pair_flows[0, 1, ("源矿", 20)] == 2)
        model.model.add(model.pair_flows[1, 0, ("源矿", 20)] == 1)
        plan = model.solve(workers=1, budget_s=2)
        self.assertEqual(plan.status, "FEASIBLE")
        links, _ = seam.extract_internal_links(plan.blocks)
        self.assertEqual(len(links), 3)
        slots = {}
        for k, link in enumerate(links):
            slots[link.fid] = 11 if link.src_block == 1 else (10 if k == 0 else 12)
        pieces = [seam.apply_pinned_slots(b, slots) for b in plan.blocks]
        joined = seam.solve_and_join_children(q, pieces, budget_s=3, workers=1)
        self.assertEqual(joined.status, "FEASIBLE")
        self.assertEqual(leaf.verify_leaf_contract_in_memory(q, joined.witness)["运输格"], 6)

    def test_reverse_transit_survives_partition_and_join(self):
        q = square_frame()
        for proof in (True, False):
            with self.subTest(proof=proof):
                model = upper.FreeRectPartitioner(q, m=2, optional_slots=False, proof_mode=proof)
                model.model.add(model.widths[0] == 4)
                model.model.add(model.heights[0] == 9)
                for a, b in ((0, 1), (1, 0)):
                    model.model.add(model.pair_flows[a, b, ("蓝铁矿", 20)] == 1)
                    model.model.add(model.pair_flows[a, b, ("源矿", 20)] == 0)
                plan = model.solve(workers=1, budget_s=3)
                self.assertEqual(plan.status, "FEASIBLE")
                links, outer = seam.extract_internal_links(plan.blocks)
                self.assertCountEqual(
                    [(l.src_block, l.dst_block, l.item, l.rate) for l in links],
                    [(0, 1, "蓝铁矿", 20), (1, 0, "蓝铁矿", 20)],
                )
                self.assertEqual(len(outer), 8)
                pools = {}
                for i, child in enumerate(plan.blocks):
                    r = leaf.solve_leaf(child, workers=1, budget_s=2)
                    self.assertEqual(r.status, "FEASIBLE")
                    pools[i] = r.witnesses
                joined = seam.solve_and_join_children(
                    q, plan.blocks, initial_pools=pools, workers=1, budget_s=3
                )
                self.assertEqual(joined.status, "FEASIBLE")
                check = leaf.verify_leaf_contract_in_memory(q, joined.witness)
                self.assertEqual((check["通过"], check["运输格"]), (True, 32))
