from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from leaf_table import LeafTable, edge, key, lines, model_key, normalized, record
from shared import RUN, output


class LeafTableTest(unittest.TestCase):
    def setUp(self):
        parent = RUN / "临时"
        parent.mkdir(parents=True, exist_ok=True)
        temp = TemporaryDirectory(dir=parent)
        self.addCleanup(temp.cleanup)
        self.case = Path(temp.name)
        self.calls = []
        self.table = LeafTable(self.case)
        self.frame = [10, 15, 8, 7]
        self.lane = dict(边="左", 向="进", 货="蓝铁矿", 速=20)
        self.q = dict(版本=1, 框=self.frame, 规格={"炼蓝铁块": 1}, 过界带=[self.lane])
        self.seg = (("左", "进", "蓝铁矿", 2, 2, 1),)

    def make_backend(self, kind, status, *, slot=2):
        def backend(root, log, leaf, q, seconds, seed, segments):
            self.assertEqual(root, self.case)
            self.calls.append((kind, q, tuple(segments), seconds, seed))
            ref = Path("叶模型") / f"问-{len(self.calls)}"
            folder = root / ref
            output(folder / "题目.json", q)
            output(folder / "条件.json", model_key(q, segments))
            r = dict(状态=status, 框=q["框"], 记录=str(ref), 工作线程=1)
            r["CP"] = {"证无解": "INFEASIBLE", "没结论": "UNKNOWN", "摆出": "FEASIBLE"}[status]
            witness = None
            if status == "摆出":
                witness = dict(
                    施工清单=dict(版本=1, 施工=[], 开局=[]), 线路=[],
                    实际格位=[dict(self.lane, 格=slot, 名="边口", 位置=edge(q["框"], "左", slot))],
                )
                if kind == "搜图":
                    r["成功尝试"] = "尝试-0001"
                output(folder / r.get("成功尝试", "") / "sealed.json", witness["施工清单"])
                output(folder / "见证.json", witness)
            output(folder / "结果.json", r)
            record(log, dict(叶=leaf, 框=q["框"], 结果=status, 复用=False, 记录=str(ref), 阶段=kind))
            return r, witness

        return backend

    def ask(self, q, bands=(), name="试验", table=None):
        return (table or self.table).ask(self.case / name, "叶", q, bands, 41, 5, purpose="第一阶段")

    def test_strict_refusal_does_not_poison_loose_or_other_segment(self):
        nearby = (("左", "进", "蓝铁矿", 3, 3, 1),)
        with (
            patch("leaf_table.native_leaf.search_leaf", side_effect=self.make_backend("搜图", "没结论")),
            patch("leaf_table.leaf.run", side_effect=self.make_backend("求可行", "证无解")),
        ):
            r, s = self.ask(self.q, self.seg)
        self.assertIsNone(s)
        self.assertEqual(r["状态"], "证无解")
        self.assertTrue(self.table.rejected(self.q, self.seg))
        self.assertFalse(self.table.rejected(self.q))
        self.assertFalse(self.table.rejected(self.q, nearby))
        self.assertEqual([row[1]["过界带"][0]["格"] for row in self.calls], [2, 2])
        [row] = lines(self.case / "表项.jsonl")
        self.assertEqual(row["来源键"], row["目标键"])
        self.assertNotEqual(row["松键"], row["目标键"])

    def test_loose_refusal_reuses_exact_origin_without_copying_hard_status(self):
        with (
            patch("leaf_table.native_leaf.search_leaf", side_effect=self.make_backend("搜图", "没结论")),
            patch("leaf_table.leaf.run", side_effect=self.make_backend("求可行", "证无解")),
        ):
            original, _ = self.ask(self.q)
        q = dict(self.q, 框=[15, 24, 8, 7])
        reloaded = LeafTable(self.case)
        self.assertTrue(reloaded.rejected(q, self.seg))
        self.assertTrue(reloaded.rejected(dict(q, 框=[25, 21, 8, 7]), self.seg))
        self.assertFalse(reloaded.rejected(dict(q, 框=[0, 24, 8, 7]), self.seg))
        with patch("leaf_table.native_leaf.search_leaf") as cold:
            r, s = self.ask(q, self.seg, name="复用", table=reloaded)
            cold.assert_not_called()
        self.assertIsNone(s)
        self.assertEqual(r["记录"], original["记录"])
        self.assertEqual(r["依据"], "松键否证")
        [row] = lines(self.case / "复用" / "叶调用.jsonl")
        self.assertEqual(row["来源合同"], self.q)
        self.assertEqual(row["目标合同"]["过界带"][0]["格"], 2)
        self.assertEqual(row["来源键"], key(model_key(normalized(q, True))))
        self.assertEqual(row["目标键"], key(model_key(row["目标合同"], self.seg)))
        self.assertNotEqual(row["来源键"], row["目标键"])
        self.assertTrue(row["复用"])
        self.assertEqual(len(lines(self.case / "表项.jsonl")), 1)
        [preflight] = lines(self.case / "根过滤.jsonl")
        self.assertEqual(preflight["目标键"], row["目标键"])
        self.assertEqual(preflight["目标合同"], row["目标合同"])
        self.assertEqual(preflight["依据"], "松键否证")
        self.assertFalse(preflight["计入叶调用"])

    def test_a_valid_witness_can_promote_and_fit_another_segment(self):
        with (
            patch("leaf_table.native_leaf.search_leaf", side_effect=self.make_backend("搜图", "摆出")),
            patch("leaf_table.leaf.run") as exact,
        ):
            origin, _ = self.ask(self.q, self.seg)
            exact.assert_not_called()
        entry, loose = lines(self.case / "表项.jsonl")
        self.assertEqual(loose["依据"], "正例推广")
        self.assertEqual(loose["来源键"], entry["目标键"])
        self.assertEqual(loose["目标键"], entry["松键"])
        self.assertTrue(self.table.has_witness(self.q))
        moved = dict(self.q, 框=[11, 18, 8, 7])
        wider = (("左", "进", "蓝铁矿", 1, 3, 1),)
        self.assertTrue(self.table.has_witness(moved, wider))
        self.assertFalse(self.table.has_witness(moved, (("左", "进", "蓝铁矿", 3, 4, 1),)))
        with patch("leaf_table.native_leaf.search_leaf") as cold:
            r, s = self.ask(moved, wider)
            cold.assert_not_called()
        self.assertEqual(r["记录"], origin["记录"])
        self.assertEqual(r["依据"], "实物核严")
        self.assertEqual(s["实际格位"][0]["位置"], [11, 20])
        self.assertTrue(self.table.has_witness(moved, wider))

    def test_unproven_never_prefilters_and_is_retried(self):
        with (
            patch("leaf_table.native_leaf.search_leaf", side_effect=self.make_backend("搜图", "没结论")),
            patch("leaf_table.leaf.run", side_effect=self.make_backend("求可行", "没结论")),
        ):
            self.ask(self.q, self.seg)
            table = LeafTable(self.case)
            self.assertEqual(table.timeout_tries(self.q, self.seg, 5), 1)
            self.assertEqual(table.timeout_tries(self.q, self.seg, 6), 0)
            self.assertEqual(table.timeout_tries(self.q, (), 5), 0)
            table.ask(self.case/"短片", "叶", self.q, self.seg, 41, 1)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual([call[-1] for call in self.calls], [41, 41, 138, 138])
        restored = LeafTable(self.case)
        self.assertEqual(restored.timeout_tries(self.q, self.seg, 5), 2)
        self.assertFalse(restored.entries)
        self.assertFalse(restored.rejected(self.q, self.seg))
        self.assertFalse(restored.has_witness(self.q, self.seg))
        self.assertEqual([r["状态"] for r in lines(self.case / "表项.jsonl")], ["没结论", "没结论"])

    def test_nominally_positive_witness_is_checked_before_promotion(self):
        with patch("leaf_table.native_leaf.search_leaf", side_effect=self.make_backend("搜图", "摆出", slot=3)):
            with self.assertRaisesRegex(ValueError, "分段与钉格"):
                self.ask(self.q, self.seg)
        self.assertFalse(self.table.has_witness(self.q))
        self.assertEqual(lines(self.case / "表项.jsonl"), [])

    def test_legacy_call_recovers_exact_budget_not_native_attempt(self):
        from shared import read
        with (
            patch("leaf_table.native_leaf.search_leaf", side_effect=self.make_backend("搜图", "没结论")),
            patch("leaf_table.leaf.run", side_effect=self.make_backend("求可行", "没结论")),
        ):
            self.ask(self.q, self.seg)
        log = self.case/"试验"/"叶调用.jsonl"
        native, exact = lines(log)
        seconds = exact.pop("精确时限")
        path = self.case/exact["记录"]/"结果.json"
        output(path, dict(read(path), 时限=seconds))
        log.unlink()
        record(log, native)
        record(log, exact)
        restored = LeafTable(self.case)
        self.assertEqual(restored.timeout_tries(self.q, self.seg, seconds), 1)
        self.assertFalse(restored.rejected(self.q, self.seg))


if __name__ == "__main__":
    unittest.main()
