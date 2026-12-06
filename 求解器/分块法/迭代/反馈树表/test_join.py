"""用同货的真实共边检验紧度、冲突提序与见证选择。"""
import unittest
from time import monotonic
from unittest.mock import patch

import shared
from contracts import edge
from plans import rebuild


def board(widths, flows):
    leaves = {}
    x = 10
    for k, width in widths:
        leaves[k] = dict(框=[x, 10, width, 8], 规格={"炼蓝铁块": 1})
        x += width
    return rebuild(dict(父=dict(框=[10, 10, x-10, 8]), 叶=leaves, 线路=flows))


def witness(q, slot):
    pins = [dict(row, 格=slot, 位置=list(edge(q["框"], row["边"], slot)), 名=f"口{i}")
            for i, row in enumerate(q["过界带"])]
    return dict(实际格位=pins, 线路=[])


class JoinTests(unittest.TestCase):
    def test_geometric_order_and_connected_expansion(self):
        import join
        p = board([("A", 4), ("B", 25), ("C", 8), ("D", 3)],
                  [["A","B","矿",1], ["B","C","矿",1], ["C","D","矿",1]])
        tight, connected, _, _ = join.leaf_orders(p)
        self.assertEqual(tight, ["D", "A", "C", "B"])
        self.assertEqual(connected, ["D", "C", "B", "A"])

    def test_failed_neighbor_moves_before_its_blocker(self):
        import join
        for status in ("证无解", "没结论"):
            p = board([("A",4), ("B",9)], [["A","B","矿",1]])
            free = {k:witness(q,i) for i,(k,q) in enumerate(p["叶"].items())}
            def fetch(k, q, band, seed):
                if k == "B":
                    return dict(状态=status), None
                return dict(状态="摆出"), witness(q, q["过界带"][0]["格"])
            with patch.object(join, "seal") as seal:
                chosen, notes = join.join_candidate(p, None, fetch, free, monotonic()+5)
            self.assertEqual(notes[0]["挡邻"], ["A"])
            self.assertEqual(notes[0]["提序"], ["B","A"])
            self.assertEqual(chosen["A"]["实际格位"][0]["格"], 1)
            seal.assert_called_once()

    def test_sampled_pair_can_join_without_a_fixed_leaf_solve(self):
        import join
        p = board([("A",4), ("B",12)], [["A","B","矿",1]])
        free = {k:witness(q,i) for i,(k,q) in enumerate(p["叶"].items())}
        calls = []
        def fetch(*args):
            self.fail("已有一对相容见证")
        def sample(k, q, band, seed, seconds, exclude):
            calls.append((k,seed,seconds))
            return (dict(状态="摆出"), witness(q,1)) if k=="A" else (dict(状态="没结论"), None)
        fetch.sample = sample
        with patch.object(join, "seal") as seal:
            chosen, _ = join.join_candidate(p, None, fetch, free, monotonic()+20)
        self.assertEqual(chosen["A"]["实际格位"][0]["格"], 1)
        self.assertEqual(len({seed for k,seed,_ in calls if k=="A"}), 2)
        self.assertTrue(all(0 < seconds <= 1 for _,_,seconds in calls))
        seal.assert_called_once()

    def test_slot_votes_follow_tighter_endpoint_even_if_named_last(self):
        import join
        for widths, expected in (([("A",4),("B",12)],0), ([("A",12),("B",4)],1)):
            p = board(widths, [["A","B","矿",1]])
            pool = {k:[witness(q,i)] for i,(k,q) in enumerate(p["叶"].items())}
            _, _, slack, _ = join.leaf_orders(p)
            table = join.shared_slots(p, pool, slack)
            self.assertEqual([q["过界带"][0]["格"] for q in table.values()], [expected]*2)
