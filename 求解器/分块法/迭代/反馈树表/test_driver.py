"""用小型几何和替身逐步检验上界闭环，正式图由独立复验另行核算。"""
from pathlib import Path
import tempfile
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import shared
import driver
from test_audit import audit


def frontier(areas, table=None):
    if table is None:
        table = Mock()
        table.rejected.return_value = False
        table.timeout_tries.return_value = 0
    return driver.Frontier({"父": {}, "规格": areas}, table, areas, 5)


class DriverTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=shared.RUN / "临时")
        self.addCleanup(self.temp.cleanup)
        self.case = Path(self.temp.name)

    def test_rejects_larger_and_equal_before_route(self):
        front = frontier({"A": 1})
        frames = {"A": [0, 0, 5, 4]}
        proposals = [("A", frames, 0), ("A", {"A": [0, 0, 7, 4]}, 0)]
        with patch.object(driver, "materialize", side_effect=AssertionError("不应再配路")):
            proposal, stats = front.select(proposals, 20, monotonic()+5)
        self.assertIsNone(proposal)
        self.assertEqual(stats["面积过滤"], 2)

    def test_root_failures_do_not_skip_siblings_with_same_parent_size(self):
        front = frontier({"A": 1, "B": 1})
        def route(group, frames):
            p = dict(父=dict(框=[0,0,8,4]), 叶={k:dict(框=v, 过界带=[]) for k,v in frames.items()}, 线路=[])
            return p, [], {}, 0
        shapes = [([0,"A","B"], {"A":[0,0,i,4], "B":[i,0,8-i,4]},0) for i in (3,5)]
        with (patch.object(driver,"segments", return_value=[]),
              patch.object(driver,"materialize", side_effect=lambda g,f: route(g,f)[:3])):
            first,_ = front.select(shapes,None,monotonic()+5)
            front.tried.add(first[1])
            second,_ = front.select(shapes,None,monotonic()+5)
        self.assertNotEqual(first[1],second[1])

    def test_new_best_quick_press_then_search_again_then_terminal(self):
        group = dict(父={}, 规格={"A": {}})
        limits = []
        class Engine:
            page_info = {"pages":1}
            table = SimpleNamespace(areas={"A": 1})
            shape_stats = {}
            def __init__(self, *_): pass
            def proposals(self, best):
                limits.append(best)
                for w in (10, 8, 7):
                    if w == {None:10,36:8,32:7}.get(best,0):
                        yield "A", {"A":[0,0,w,4]}, 0
            def update(self, *args, **kwargs): pass
        def route(g, fs):
            return dict(父=dict(框=fs["A"]),叶={"A":dict(框=fs["A"],过界带=[],规格={})},线路=[]), [], {}
        def archive(d,p,s):
            shared.output(d/"分法.json",p)
            shared.output(d/"零步.json",{})
        def join(p,d,fetch,free,deadline):
            archive(d,p,free)
            return free,[]
        def compact(p,ss,d,table,end,callback,*,final=False):
            if p["父"]["框"][2]==10:
                q=route(group,{"A":[0,0,9,4]})[0]
                archive(d,q,ss)
                callback(d,q,ss)
                return q,ss,{}
            return p,ss,{}
        fake=Mock()
        fake.rejected.return_value=False
        fake.timeout_tries.return_value=0
        fake.ask.return_value=({"状态":"摆出"}, {"测试":True})
        with (patch("shapes.Engine",Engine), patch("leaf_table.LeafTable",return_value=fake),
              patch("press.compress",side_effect=compact), patch("fit.seal",side_effect=archive),
              patch.object(driver,"materialize",side_effect=route), patch.object(driver,"segments",return_value=[]),
              patch.object(driver,"matches",return_value=True), patch.object(driver,"join_candidate",side_effect=join)):
            stop=driver.solve_case(self.case,group,driver.Settings())
        self.assertEqual(limits,[None,36,32,28])
        self.assertEqual(stop["最终面积"],28)
        adopted=shared.lines(self.case/"采用.jsonl")
        self.assertEqual([r["阶段"] for r in adopted],["首拼","快速挤接受","更优拼图","更优拼图","终图"])
        self.assertEqual([r["面积"] for r in adopted],[40,36,32,28,28])
        self.assertEqual(len(list((self.case/"终图").glob("零步.json"))),1)

    def test_phase_scores_timeout_priority_and_routed_margin(self):
        front = frontier({"A": 100})
        def route(_, frames):
            return {"叶": {"A": dict(框=frames["A"], 过界带=[])}, "线路": []}, [], {}
        proposals = [("A", {"A": [0, 0, w, 10]}, 0) for w in (16, 18)]
        def pick(bound):
            selected, stats = front.select(proposals, bound, monotonic()+5)
            return selected[3][0]["叶"]["A"]["框"][2], selected[2], stats
        with patch.object(driver, "materialize", side_effect=route), patch.object(driver, "segments", return_value=[]):
            self.assertEqual(pick(None)[:2], (18, 0.12))
            self.assertEqual(pick(181)[:2], (16, 0.12 * 160))
            front.table.timeout_tries.side_effect = lambda q, *_: 2 if q["框"][2] == 18 else 0
            self.assertEqual(pick(None)[0], 16)
            front.table.timeout_tries.side_effect = lambda q, *_: 3 if q["框"][2] == 18 else 5
            self.assertEqual(pick(181)[2]["入选累计超时"], 3)
        q = dict(框=[0, 0, 16, 10], 墙口=[{}], 过界带=[{}] * 16)
        self.assertAlmostEqual(front.margin("A", q, {"A": 5}), 150 - (140 + 4 + 1.2*6 + 5.5*5))

    def test_short_circuit_keeps_only_actual_observations_and_audits_skips(self):
        group = {"父": {}, "规格": dict.fromkeys("ABCD", {})}
        areas = {"A": 8, "B": 20, "C": 1, "D": 10}
        frames = {k: [i*4, 0, 4, 4] for i, k in enumerate(areas)}
        leaves = {k: dict(框=v, 规格={}, 过界带=[]) for k, v in frames.items()}
        plan = dict(父=dict(框=[0,0,16,4]), 叶=leaves, 线路=[])
        for status in ("没结论", "证无解"):
            case = self.case / status
            engine = Mock()
            engine.table.areas = areas
            engine.page_info = {"pages": 1}
            engine.shape_stats = {("B",4,4,False): SimpleNamespace(witnessed=True)}
            engine.proposals.side_effect = [[("树", frames, 0)], []]
            table = Mock()
            table.rejected.return_value = False
            table.timeout_tries.return_value = 0
            table.has_witness.side_effect = lambda q, _: q == leaves["C"]
            calls = []
            def ask(d, k, *args, purpose):
                result = "摆出" if k == "C" else status
                calls.append(dict(叶=k, 结果=result, 用途=purpose))
                return {"状态": result}, {} if k == "C" else None
            table.ask.side_effect = ask
            with (patch("shapes.Engine", return_value=engine), patch("leaf_table.LeafTable", return_value=table),
                  patch.object(driver, "materialize", return_value=(plan, [], {})),
                  patch.object(driver, "matches", return_value=True), patch.object(driver, "join_candidate") as join):
                driver.solve_case(case, group, driver.Settings())
            join.assert_not_called()
            row, = shared.lines(case/"逐轮.jsonl")
            self.assertEqual([r["叶"] for r in calls], ["C", "D"])
            self.assertEqual([r[0] for r in engine.update.call_args.args[0]], ["C", "D"])
            self.assertEqual(row["失败"][1:], [dict(叶=k, 状态="未问", 原因="前叶未过短路") for k in ("A", "B")])
            audit.check_first_stage(row, plan, calls)
            with self.assertRaisesRegex(ValueError, "计数不合"):
                audit.check_first_stage(row, plan, calls + [dict(叶="A", 结果="没结论", 用途="第一阶段")])

    def test_transit_deficit_and_timeout_leaf_count_each_change_the_winner(self):
        front = frontier({"A": 50, "B": 10})
        proposals = []
        for width in (6, 7):
            frames = {"A": [0, 0, width, 10], "B": [width, 0, 12-width, 10]}
            proposals.append(("树", frames, 0))
        def route(_, frames):
            leaves = {k: dict(框=f, 过界带=[{}]*4) for k, f in frames.items()}
            return {"叶": leaves, "线路": []}, [], {"A": 2}
        def winner():
            selected, _ = front.select(proposals, None, monotonic()+5)
            return selected[3][0]["叶"]["A"]["框"][2]
        with patch.object(driver, "materialize", side_effect=route), patch.object(driver, "segments", return_value=[]):
            self.assertEqual(winner(), 7)
            # 六列切法一片叶超时十次，七列切法两片叶各超时一次。
            front.table.timeout_tries.side_effect = lambda q, *_: (
                10 if q["框"][2:] == [6, 10] and q["框"][0] == 0 else int(q["框"][2] != 6))
            self.assertEqual(winner(), 6)
