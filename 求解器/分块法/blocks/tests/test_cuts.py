import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from blocks.contract import BlockContract, Count, Pin, Rect, Restrictions
from blocks.cuts import CutBook
from blocks.cases import problem
from blocks.upper import Planner


def crowded(x=10):
    return BlockContract(
        Rect(x, 10, 5, 4),
        specs=(Count("炼蓝铁块", 2),),
        pins=tuple(
            Pin(
                i,
                "左" if i < 2 else "右",
                "进" if i < 2 else "出",
                "蓝铁矿" if i < 2 else "蓝铁块",
                20,
                10,
                13,
            )
            for i in range(4)
        ),
    )


class Rejection(unittest.TestCase):
    def test_only_unconditional_rejections_survive(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "facts.db"
            with CutBook(path) as book:
                self.assertIsNotNone(
                    book.inspect(crowded().restrict(Restrictions(pinned=((0, 10),))), budget_s=0.5)
                )
                self.assertFalse(book.rejects(crowded()))
                self.assertIsNotNone(book.inspect(crowded(), budget_s=0.5))
                self.assertTrue(book.rejects(crowded(23)))
                self.assertFalse(book.rejects(problem(18)))
            with CutBook(path) as restored:
                self.assertTrue(restored.rejects(crowded(29)))

    def test_preloaded_rule_applies_to_all_regions(self):
        from blocks.contract import Pin

        parent = BlockContract(
            Rect(10, 10, 10, 4), specs=(Count("炼蓝铁块", 2),), pins=crowded().pins
        )
        with CutBook() as book:
            book.inspect(crowded(), budget_s=0.5)
            planner = Planner(parent, 2)
            planner.fix_frames((Rect(10, 10, 5, 4), Rect(15, 10, 5, 4)))
            planner.fix_machines(({"炼蓝铁块": 2}, {}))
            self.assertEqual(book.preload(planner), 1)
            self.assertEqual(planner.next(budget_s=1).status, "EXHAUSTED")

    def test_cut_decoder_rejects_malformed_dimensions(self):
        from blocks.cuts import decode, encode
        from blocks.relax import projection
        import json

        data = json.loads(encode(projection(crowded())))
        for k, v in [
            ("width", 0),
            ("bodies", [[3, -1]]),
            ("bodies", [[3.0, 3]]),
            ("bodies", [[1, 2, 3]]),
        ]:
            with self.subTest(k=k, v=v), self.assertRaises(ValueError):
                decode(json.dumps({**data, k: v}))

    def test_unknown_recheck_keeps_the_same_cut_pending(self):
        from unittest.mock import patch

        with TemporaryDirectory() as d:
            path = Path(d) / "cuts.db"
            with CutBook(path) as source:
                self.assertIsNotNone(source.inspect(crowded(), 2))
            with CutBook(path, replay_s=0) as book:
                with patch("blocks.cuts.packing_status", return_value="UNKNOWN") as check:
                    book.sync(2)
                check.assert_called_once()
                self.assertGreater(check.call_args.args[1], 0)
                self.assertEqual((book.not_reviewed, book.skipped, book.imported), (1, 0, 0))
                self.assertFalse(book.rejects(crowded()))
                book.sync(2)
                self.assertEqual((book.not_reviewed, book.skipped, book.imported), (0, 0, 1))
                self.assertTrue(book.rejects(crowded()))

    def test_exact_book_demands_a_proof_of_the_given_contract(self):
        from blocks.contract import Result
        from blocks.tests.belt_cases import corridor

        q = corridor(5, 8)
        with CutBook() as book:
            for scope in ("", "subset"):
                denial = Result("INFEASIBLE", reason="局部无解", scope=scope)
                self.assertFalse(book.remember(q, denial))
                self.assertEqual(book.exact, {})
            valid = Result("INFEASIBLE", reason="完整证明", scope="given_contract")
            self.assertTrue(book.remember(q, valid))
            self.assertEqual(book.exact, {q: valid.reason})

    def test_exact_failure_is_reusable_only_for_this_question(self):
        from blocks.contract import Result
        from blocks.tests.belt_cases import corridor
        from dataclasses import replace

        q = corridor(7, 9)
        # 一格被强制留空仍须有带子。仓库里没有宽化的证明。
        tight = replace(q, reserves=(q.frame,))
        with CutBook() as book:
            self.assertFalse(book.remember(tight, Result("UNKNOWN", reason="timeout")))
            trial = tight.restrict(Restrictions(pinned=((20, 9),)))
            no = Result(
                "INFEASIBLE", reason="fixed", scope="given_contract", temporary=trial.temporary
            )
            self.assertFalse(book.remember(trial, no))
            self.assertFalse(book.rejects(tight))
            self.assertTrue(book.remember(tight, replace(no, temporary=Restrictions())))
            self.assertTrue(book.rejects(tight))
            self.assertFalse(book.rejects(q))

    def test_replay_counts_records_that_never_reached_recheck(self):
        from blocks.replay import replay

        with TemporaryDirectory() as directory:
            path = Path(directory) / "search.db"
            with CutBook(path) as book:
                self.assertIsNotNone(book.inspect(crowded(), 0.4))
            with CutBook(path, replay_s=0) as cold:
                result = replay({}, cold, 0.2)
                self.assertGreater(result["not_reviewed"], 0)
                self.assertFalse(result["passed"])
                cold.sync(0.5)
                self.assertTrue(replay({}, cold, 0.2)["passed"])

    def test_newly_loaded_cut_also_blocks_queued_rate_variants(self):
        from dataclasses import replace
        from blocks.upper.rates import Route, Total

        parent = replace(crowded(), frame=Rect(10, 10, 10, 4))
        with CutBook() as book:
            planner = Planner(parent, 2)
            planner.fix_frames((Rect(10, 10, 5, 4), Rect(15, 10, 5, 4)))
            planner.fix_machines(({"炼蓝铁块": 2}, {}))
            planner.fix_totals({Route(0, 1, "蓝铁块"): Total(3, 40)})
            first = planner.next(budget_s=1)
            self.assertEqual(first.status, "PROPOSED")
            self.assertTrue(book.inspect(first.plan.children[0], 0.5))
            self.assertEqual(book.preload(planner), 1)
            self.assertEqual(planner.next(budget_s=1).status, "EXHAUSTED")
