import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from accelerated_press import LeafRequests
from leaf import key, model_key


class AcceleratedPressTest(unittest.TestCase):
    def setUp(self):
        experiment = SimpleNamespace(root=Path("现场"), known={})
        self.ask = LeafRequests(experiment, Path("试验"), float("inf"), True)
        self.source = dict(版本=1, 框=[8, 25, 8, 6], 规格={"炼钢块": 1}, 过界带=[])

    def test_memo_hit_translates_and_records_target(self):
        q = dict(self.source, 框=[12, 28, 8, 6])
        result = dict(状态="摆出", 记录="证据", 框=self.source["框"])
        witness = {
            "施工清单": {"版本": 1, "施工": [{"种类": ["供电桩"], "位置": [9, 26]}], "开局": []},
            "实际格位": [],
            "线路": [],
        }
        self.ask.memo[key(model_key(self.source))] = result, witness, self.source["框"]
        with patch("accelerated_press.record") as log:
            got, moved = self.ask.request({}, "测试叶", q, (), 19, "冻结邻口")
        self.assertEqual(got, result)
        self.assertEqual(moved["施工清单"]["施工"][0]["位置"], [13, 29])
        self.assertEqual(witness["施工清单"]["施工"][0]["位置"], [9, 26])
        journal, call = log.call_args.args
        self.assertEqual(journal.target, {"目标合同": q, "目标条件": model_key(q)})
        self.assertTrue(call["复用"])
        self.assertEqual(call["记录"], "证据")

    def test_pinned_refusal_does_not_block_the_direct_cut(self):
        pin = dict(边="左", 向="进", 货="蓝铁矿", 速=20, 格=1)
        fixed = dict(self.source, 过界带=[pin])
        flexible = dict(self.source, 过界带=[{k: v for k, v in pin.items() if k != "格"}])
        result = dict(状态="证无解", CP="INFEASIBLE", 记录="证据")
        with patch.object(self.ask, "construct", return_value=(result, None)):
            self.ask.request({}, "测试叶", fixed, (), 19, "冻结邻口")
            self.assertIsNone(self.ask.proof)
            self.ask.request({}, "测试叶", flexible, (), 19, "真实共边段放格")
        self.assertEqual(self.ask.proof, dict(结果="定边证无解", 挡叶="测试叶", 证据="证据"))


if __name__ == "__main__":
    unittest.main()
