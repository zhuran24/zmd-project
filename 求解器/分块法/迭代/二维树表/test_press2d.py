import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import press2d
from press2d import body_check, capacity_obstruction, checked_tree, squeeze_tally, terminal_status
from leaf import output, record
from plans import rebuild


RUN = Path.home() / "zmd-work/runs/分块迭代-二维树表/自检"


class PressTest(unittest.TestCase):
    def test_shared_capacity_uses_both_directions_and_real_overlap(self):
        p = {
            "叶": {
                "A": {"框": [0, 0, 8, 6]},
                "B": {"框": [0, 6, 8, 4]},
                "C": {"框": [8, 0, 8, 4]},
                "D": {"框": [8, 4, 8, 6]},
            },
            "线路": [["A", "D", "钢块", 1], ["D", "A", "蓝铁矿", 1]],
        }
        self.assertIsNone(capacity_obstruction(p))
        p["线路"][1][-1] = 2
        reason = capacity_obstruction(p)
        self.assertEqual(reason["需过线"], 3)
        self.assertEqual(reason["格段"], [4, 5])

    def test_left_wall_uses_real_frame_and_inside_can_misalign(self):
        ore = dict(边="左", 起=0, 数=1, 矿="蓝铁矿")
        specs = {k: {"炼蓝铁块": 1} for k in "ABCD"}
        group = dict(叶上限=1, 成员={k: [k] for k in specs}, 规格=specs)
        parent = dict(规格={"炼蓝铁块": 4}, 框=[0, 0, 16, 36], 过界带=[], 墙口=[dict(ore, 起=i) for i in range(0, 36, 3)])
        group["父"] = parent
        frames = ([(0, 0, 8, 9), (0, 9, 8, 27), (8, 0, 8, 10), (8, 10, 8, 26)])
        leaves = {k: dict(框=list(frame), 规格=specs[k]) for k, frame in zip(specs, frames, strict=True)}
        p = rebuild(dict(父=parent, 叶=leaves, 线路=[]))
        self.assertEqual(checked_tree(p, group), [0, [1, "A", "B"], [1, "C", "D"]])
        leaves["A"]["框"][-1] = 10
        leaves["B"]["框"] = [0, 10, 8, 26]
        rebuild(p)
        with self.assertRaises(AssertionError):
            checked_tree(p, group)

    def test_relaxed_body_pack_rotates_and_respects_fixtures(self):
        self.assertEqual(body_check(4, 6, ((6, 4),), ()), "OPTIMAL")
        self.assertEqual(body_check(4, 6, ((6, 4),), ((0, 0, 1, 3),)), "INFEASIBLE")

    def test_terminal_separates_untried_and_specific_pin_failure_from_proof(self):
        RUN.mkdir(parents=True, exist_ok=True)
        active = {"父": {"框": [0, 0, 11, 11]}}
        proposals = [(str(i), {"案": i}) for i in range(3)]
        with tempfile.TemporaryDirectory(dir=RUN) as folder:
            base = Path(folder)
            for index, step, outcome in ((0, 2, "定边证无解"), (1, 2, "对格未成"), (2, 1, "机身证无解")):
                directory = f"试验-{index:05d}"
                output(base / directory / "提案.json", proposals[index][1])
                record(base / "尝试.jsonl", dict(
                    轮=step, 类别="缩框", 目录=directory, 结果=outcome, 对格=[{"结果": "证无解"}]
                ))
            with patch.object(press2d, "cuts", return_value=proposals):
                result = terminal_status(base, active, 2)
        self.assertEqual((result["证堵"], result["已试"], result["不同直接缩法"]), (1, 2, 3))
        self.assertIsNone(result["逐刀"][-1]["记录"])

    def test_tally_counts_subdivisions_and_skips_nonrequests(self):
        RUN.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=RUN) as folder:
            base = Path(folder)
            log = base / "试验-00001" / "叶调用.jsonl"
            for phase in ("实物删线", "母图延长", "搜图", "求可行"):
                record(log, dict(阶段=phase, 复用=False))
            record(log, dict(阶段="钢叶实物拼缝", 复用=True))
            record(log, dict(阶段="最少占格拼验", 异常="原方案可用"))
            record(log.with_name("机身检验.jsonl"), dict(复用=True))
            result = squeeze_tally(base)
        self.assertEqual(result, dict(
            实际=4, 取表=1, 实问精确=1, 实问原生=1, 实物扩框=1, 实物删线=1,
            裸机身实问=0, 裸机身取表=1,
        ))


if __name__ == "__main__":
    unittest.main()
