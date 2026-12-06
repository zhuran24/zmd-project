"""按轮回放、同尺寸备选和证据口径的回归测试。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from os import utime
import unittest

from verified_table import ALL_LEAVES, RUN, key, model_key, output, query, read, rebuild, rows
from leaf import record


def problem(frame, units=1):
    return dict(版本=1, 框=frame, 规格={"炼蓝铁块": units}, 过界带=[])


class VerifiedTableTests(unittest.TestCase):
    def setUp(self):
        RUN.mkdir(parents=True, exist_ok=True)
        temporary = TemporaryDirectory(dir=RUN, prefix="根表测试-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.base = self.root / "案例"
        self.group = dict(父=problem([20, 20, 20, 10], 2),
                          规格={k: {"炼蓝铁块": 1} for k in ("A", "B")}, 叶上限=6)
        output(self.base / "分组.json", self.group)

    def round(self, ix, split):
        tree = [0, "A", "B"]
        leaves = {"A": problem([20, 20, split, 10]), "B": problem([20 + split, 20, 20 - split, 10])}
        plan = dict(父=self.group["父"], 叶=leaves, 线路=[])
        folder = self.base / f"轮-{ix:05d}"
        output(folder / "提案.json", plan)
        output(folder / "选树.json", dict(树=tree, 路由=[], 路过={}))
        return folder, plan

    def leaf(self, folder, name, q, status, *, source=None, sections=()):
        original = source or q
        origin_condition = model_key(original)
        witness = self.root / "叶缓存" / key(origin_condition) / f"{folder.name}-{name}-{status}"
        ref = str(witness.relative_to(self.root))
        output(witness / "题目.json", original)
        output(witness / "条件.json", origin_condition)
        cp = {"摆出": "OPTIMAL", "证无解": "INFEASIBLE", "没结论": "UNKNOWN"}
        output(witness / "结果.json", dict(状态=status, CP=cp[status], 工作线程=1))
        if status == "摆出":
            output(witness / "见证.json", dict(实际格位=[], 线路=[], 施工清单=dict(施工=[], 开局=[])))
            output(witness / "sealed.json", {})
        record(folder / "叶调用.jsonl", dict(叶=name, 框=q["框"], 阶段="求可行", 结果=status, 复用=False,
                                          记录=ref, 目标合同=q, 目标条件=model_key(q, sections)))
        return witness

    def finish(self, ix, plan, folder, joined):
        if joined:
            output(folder / "分法.json", plan)
            for f in ("叶见证.json", "施工.json", "零步.json"):
                output(folder / f, {})
        else:
            output(folder / "对格.json", [dict(状态="未拼成")])
        record(folder.parent / "逐轮.jsonl", dict(轮=ix, 父框=plan["父"]["框"], 叶数=2, 自由通过=2, 失败=[], 拼成=joined))

    def test_same_width_height_retains_failed_then_joined_sizes(self):
        for ix, split in ((1, 8), (2, 9)):
            folder, p = self.round(ix, split)
            for name, q in p["叶"].items():
                self.leaf(folder, name, q, "摆出")
            self.finish(ix, p, folder, joined=ix == 2)
        old = query(rebuild(self.root, self.base, through=1))
        self.assertIsNone(old["最小正式零步"])
        report = rebuild(self.root, self.base)
        pair, = report["根尺寸表"]
        self.assertEqual(pair["不同直接子尺寸组数"], 2)
        self.assertEqual([r["子尺寸"] for r in pair["备选"]], [[[8, 10], [12, 10]], [[9, 10], [11, 10]]])
        self.assertEqual(pair["备选"][0]["逐轮"][0]["对格状态"], "未拼成")
        self.assertEqual(query(report)["最小正式零步"]["命中轮"], 2)
        self.assertIsNone(query(report, fit=(19, 10))["最小全叶有见证"])

    def test_partial_round_keeps_unknown_unasked_and_exact_false_distinct(self):
        folder, p = self.round(1, 8)
        self.leaf(folder, "A", p["叶"]["A"], "没结论")
        second, other = self.round(2, 8)
        self.leaf(second, "A", other["叶"]["A"], "证无解")
        report = rebuild(self.root, self.base)
        first, second = report["逐轮"]
        self.assertEqual(first["自由状态"], "没结论")
        self.assertEqual(first["叶"]["B"]["状态"], "未问")
        self.assertEqual(second["自由状态"], "证无解")
        self.assertEqual(second["叶"]["A"]["放格调用"][0]["CP"], "INFEASIBLE")
        self.assertIsNone(query(report)["最小全叶有见证"])

    def test_smaller_source_never_certifies_target(self):
        folder, p = self.round(1, 8)
        q = p["叶"]["A"]
        self.leaf(folder, "A", q, "摆出", source=problem([20, 20, 7, 10]))
        with self.assertRaisesRegex(ValueError, "精确宽高"):
            rebuild(self.root, self.base)

    def test_fixed_pin_negative_does_not_block_a_free_size(self):
        folder, p = self.round(1, 8)
        a, b = p["叶"].values()
        out = dict(边="右", 向="出", 货="蓝铁块", 速=20)
        a["过界带"].append(out)
        b["过界带"].append(dict(out, 边="左", 向="进"))
        p["线路"].append(["A", "B", "蓝铁块", 1])
        output(folder / "提案.json", p)
        output(folder / "选树.json", dict(树=[0, "A", "B"], 路由=[["蓝铁块", ["A", "B"]]], 路过={}))
        self.leaf(folder, "A", dict(a, 过界带=[dict(out, 格=1)]), "证无解")
        event, = rebuild(self.root, self.base)["逐轮"]
        self.assertEqual(event["自由状态"], "未问")
        proof, = event["叶"]["A"]["定格定段调用"]
        self.assertEqual(proof["状态"], "证无解")

    def test_positive_requires_zero_step_source(self):
        folder, p = self.round(1, 8)
        witness = self.leaf(folder, "A", p["叶"]["A"], "摆出")
        (witness / "sealed.json").unlink()
        with self.assertRaisesRegex(ValueError, "正例缺本次源题"):
            rebuild(self.root, self.base)

    def test_cached_dimension_keeps_round_specific_state(self):
        for ix, state in ((1, "没结论"), (2, "摆出")):
            folder, p = self.round(ix, 8)
            self.leaf(folder, "A", p["叶"]["A"], state)
            self.leaf(folder, "B", p["叶"]["B"], state)
        report = rebuild(self.root, self.base)
        self.assertEqual(query(report)["最小全叶有见证"]["命中轮"], 2)
        variant, = report["根尺寸表"][0]["备选"]
        self.assertEqual([r["自由状态"] for r in variant["逐轮"]], ["没结论", ALL_LEAVES])

    def test_fixed_segment_retry_is_chronological_and_keeps_original_failure(self):
        folder, p = self.round(1, 8)
        for name, q in p["叶"].items():
            self.leaf(folder, name, q, "摆出")
        self.finish(1, p, folder, joined=False)
        second, _ = self.round(2, 10)
        retry = self.base / "定段复试-01"
        output(retry / "提案.json", p)
        output(retry / "选树.json", read(folder / "选树.json"))
        output(retry / "来源.json", dict(原轮=1))
        for name, q in p["叶"].items():
            self.leaf(retry, name, q, "摆出")
        output(retry / "结论.json", dict(拼成=True, 父框=p["父"]["框"]))
        output(retry / "分法.json", p)
        for f in ("叶见证.json", "施工.json", "零步.json"):
            output(retry / f, {})
        output(self.base / "首次.json", dict(轮=1, 目录=retry.name, 父框=p["父"]["框"], 对格续试=1))
        for clock, d in enumerate((folder, second, retry), 1):
            utime(d / "提案.json", (clock, clock))

        report = rebuild(self.root, self.base)
        initial, next_round, resumed = report["逐轮"]
        self.assertEqual(initial["对格状态"], "未拼成")
        self.assertEqual(next_round["目录"], second.name)
        self.assertEqual(resumed["来源"]["目录"], folder.name)
        self.assertEqual(resumed["阶段"], "定段续试")
        self.assertEqual(resumed["序"], 3)
        self.assertEqual(resumed["根项"], initial["根项"])
        matched = query(report)["最小正式零步"]
        self.assertEqual(matched["命中序"], 3)
        self.assertEqual(matched["命中目录"], retry.name)
        self.assertIsNone(query(rebuild(self.root, self.base, through=2))["最小正式零步"])
        self.assertIsNone(query(rebuild(self.root, self.base, through_event=2))["最小正式零步"])

    def test_extra_time_regular_round_retains_and_checks_its_source(self):
        first, p = self.round(1, 8)
        for name, q in p["叶"].items():
            self.leaf(first, name, q, "摆出")
        self.finish(1, p, first, joined=False)

        extra = self.root / "案例加时"
        folder = extra / "轮-00001"
        output(extra / "分组.json", self.group)
        output(extra / "来源.json", dict(案例=self.base.name, 截至轮=1, 候选=[1]))
        output(folder / "提案.json", p)
        output(folder / "选树.json", read(first / "选树.json"))
        for row in rows(first / "叶调用.jsonl"):
            record(folder / "叶调用.jsonl", dict(row, 阶段="来源轮放格实物", 复用=True))

        resumed, = rebuild(self.root, extra)["逐轮"]
        self.assertEqual(resumed["阶段"], "加时")
        self.assertEqual(resumed["来源"], dict(案例=self.base.name, 目录=first.name, 轮=1))
        self.assertEqual(resumed["自由状态"], ALL_LEAVES)
        self.assertEqual(resumed["对格状态"], "未试")
        output(folder / "选树.json", dict(树=[0, "B", "A"], 路由=[], 路过={}))
        with self.assertRaisesRegex(ValueError, "改变了来源轮"):
            rebuild(self.root, extra)


if __name__ == "__main__":
    unittest.main()
