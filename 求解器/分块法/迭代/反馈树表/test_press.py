import tempfile
from pathlib import Path
from time import monotonic
import unittest
from unittest.mock import Mock, patch

import press
import shared
from plans import cuts, rebuild


WITNESS = dict(施工清单=dict(版本=1, 施工=[], 开局=[]), 实际格位=[], 线路=[])


def board():
    specs = {"炼蓝铁块": 1}
    return rebuild(dict(
        父=dict(框=[10, 10, 14, 8], 规格={"炼蓝铁块": 2}, 过界带=[]),
        叶={"A": dict(框=[10, 10, 7, 8], 规格=specs),
           "B": dict(框=[17, 10, 7, 8], 规格=specs)},
        线路=[],
    ))


class PressTest(unittest.TestCase):
    def setUp(self):
        work = shared.RUN / "自检"
        work.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.start = board()
        self.initial = {k: WITNESS for k in self.start["叶"]}

    def test_counts_two_directions_on_actual_shared_section(self):
        p = dict(叶={
            "A": dict(框=[0, 0, 8, 6]), "B": dict(框=[0, 6, 8, 4]),
            "C": dict(框=[8, 0, 8, 4]), "D": dict(框=[8, 4, 8, 6]),
        }, 线路=[["A", "D", "钢块", 1], ["D", "A", "蓝铁矿", 1]])
        self.assertIsNone(press.capacity_obstruction(p))
        p["线路"][1][-1] = 2
        stop = press.capacity_obstruction(p)
        self.assertEqual(stop["格段"], [("右", [4, 5])])
        self.assertEqual(stop["需过线"], 3)

    def test_first_only_accepts_one_persisted_copy_and_keeps_unchanged_leaf(self):
        action, trial = next(cuts(self.start))
        table = Mock()
        table.ask.return_value = (dict(状态="摆出", 记录="正例"), WITNESS)
        handled = []

        def proposal_order(p, ss):
            return [(action, trial), (action, trial)] if p is self.start else []

        def join(p, directory, fetch, free, deadline):
            self.assertEqual(set(free), {"A", "B"})
            shared.output(directory / "分法.json", p)
            shared.output(directory / "叶见证.json", free)
            handled.append("拼验")
            return free, []

        def adopt(directory, p, ss):
            self.assertEqual(shared.read(directory / "分法.json"), p)
            self.assertEqual(shared.read(directory / "叶见证.json"), ss)
            handled.append("接受")

        with (patch.object(press, "proposal_order", proposal_order),
              patch.object(shared, "join_candidate", join)):
            p, ss, result = press.compress(
                self.start, self.initial, self.folder, table, monotonic() + 30, adopt,
            )
        self.assertEqual(p, trial)
        self.assertEqual(ss, self.initial)
        self.assertEqual(handled, ["拼验", "接受"])
        table.ask.assert_called_once()
        _, name, q, seg, _, seconds = table.ask.call_args.args
        self.assertEqual((name, q, seg, seconds), ("A", trial["叶"]["A"], [], 5))
        self.assertEqual(result["总数"], 0)

    def test_fixed_pin_failure_does_not_certify_the_knife(self):
        trial_list = list(cuts(self.start))[:2]
        table = Mock()
        table.ask.side_effect = [
            (dict(状态="证无解", CP="INFEASIBLE", 记录="叶否证"), None),
            (dict(状态="没结论", CP="UNKNOWN"), None),
        ]
        join = Mock(return_value=(None, [dict(状态="证无解", 钉格=3)]))
        adopt = Mock()
        with (patch.object(press, "proposal_order", return_value=trial_list),
              patch.object(shared, "join_candidate", join)):
            _, _, result = press.compress(
                self.start, self.initial, self.folder, table, monotonic() + 30, adopt,
                final=True,
            )
        self.assertEqual((result["证堵"], result["已试"], result["总数"]), (1, 2, 2))
        self.assertEqual(result["逐刀"][0]["记录"]["证据"], "叶否证")
        self.assertEqual(result["逐刀"][1]["记录"]["结果"], "没结论")
        adopt.assert_not_called()

    def test_deadline_counts_unattempted_candidates(self):
        table, adopt = Mock(), Mock()
        p, _, result = press.compress(
            self.start, self.initial, self.folder, table, monotonic() - 1, adopt,
        )
        self.assertEqual(p, self.start)
        self.assertEqual((result["证堵"], result["已试"], result["总数"]), (0, 0, 3))
        table.ask.assert_not_called()
        adopt.assert_not_called()

    def test_second_run_reuses_only_scoped_full_proof(self):
        trial_list = list(cuts(self.start))[:1]
        table = Mock()
        table.ask.return_value = (dict(状态="证无解", CP="INFEASIBLE", 记录="叶否证"), None)
        adopt = Mock()
        with patch.object(press, "proposal_order", return_value=trial_list):
            press.compress(self.start, self.initial, self.folder, table, monotonic() + 30, adopt)
            _, _, ledger = press.compress(
                self.start, self.initial, self.folder, table, monotonic() + 30, adopt,
                final=True,
            )
        table.ask.assert_called_once()
        self.assertEqual((ledger["证堵"], ledger["已试"], ledger["总数"]), (1, 1, 1))
