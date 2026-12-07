"""复现底线、错段提示与负结果隔离的分支，在同一资源入口运行。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch
from common_u import RUN, sections, read, output
from fast_positive import pin_question, candidate, search
from regions_u import attempt
from split_u import leaves
from wall import strips
from physical_u import certify_leaf, exact
from library import assert_proof


class DualTests(unittest.TestCase):
    def test_stage_transitions(self):
        q = dict(版本=1, 框=[12,12,12,12], 规格={}, 过界带=[])
        for first, second, conditional, expected in (
            ("UNKNOWN", "UNKNOWN", False, None),
            ("UNKNOWN", "INFEASIBLE", False, "INFEASIBLE"),
            ("INFEASIBLE", "INFEASIBLE", False, "INFEASIBLE"),
            ("INFEASIBLE", "INFEASIBLE", True, None),
        ):
            floors = []
            def retry(model, *args):
                floors.append(args)
                return None, (second if len(floors) == 1 else "INFEASIBLE")
            with patch("split_u.healthy_solve", return_value=(None, first)), patch(
                "split_u.solve", side_effect=retry), patch("split_u.LeafAllocation.install_rules"):
                _, row = leaves(q, [], [], ["local"] if conditional else [], 17, 0,
                                monotonic()+10)
            self.assertEqual((row["positive"], row["relaxed"]), (second, expected))
            self.assertEqual(len(floors), 1 + (expected is not None))

    def test_only_matching_strict_evidence_can_publish(self):
        rule = dict(level=2, w=8, h=None, loads=[0]*8)
        for evidence in ([dict(size=[8,70], status="UNKNOWN", loads=rule["loads"])],
                         [dict(size=[8,8], status="INFEASIBLE", loads=rule["loads"])]):
            with self.assertRaises(ValueError):
                assert_proof(rule, evidence)
        assert_proof(rule, [dict(size=[8,70], status="INFEASIBLE", loads=rule["loads"])])

    def test_wall_endpoint_and_internal_gap(self):
        q = dict(框=[0,0,10,7], 墙口=[dict(边="左", 数=2, 起=1, 矿="源矿")])
        self.assertEqual(strips(q), [1,0])
        q["墙口"] = [dict(边="左", 数=1, 起=t, 矿="源矿") for t in (0,4)]
        self.assertEqual(strips(q), [0,0])
        q["框"] = [0,10,10,7]
        q["墙口"] = [dict(边="左", 数=2, 起=0, 矿="源矿")]
        self.assertEqual(strips(q), [1,0])
        q["框"][0] = 1
        self.assertEqual(strips(q), [0,0])

    def test_pins_of_repeated_cargo(self):
        pin = dict(边="右", 向="出", 货="源矿", 速=20)
        q = dict(过界带=[pin.copy() for _ in range(3)])
        base = dict(side="右",io="出",item="源矿",rate=20,n=1)
        p = pin_question(q, [dict(base, slots=[7]), dict(base, slots=[2,3]), dict(base, slots=[4])])
        self.assertEqual([r.get("格") for r in p["过界带"]], [7,None,4])
        self.assertTrue(all("格" not in r for r in q["过界带"]))

    def test_wrong_segment_hints_and_known_has_priority(self):
        q = dict(框=[12,12,8,8], 过界带=[dict(边="上",向="出",货="源矿",速=20)], 规格={})
        s = sections(q)
        s[0]["slots"] = [3]
        fast = dict(实际格位=[dict(q["过界带"][0], 格=2)], 施工清单=dict(施工=[]), 线路=[])
        known = dict(fast, 来源="自由")
        for prior, expect in ((None, fast),(known, known)):
            rec = []
            with patch("regions_u.search", return_value=fast), patch("regions_u.exact",
                      return_value=(None,dict(mode="self",status="UNKNOWN"))) as ask:
                self.assertIsNone(attempt(q,s,[],[],monotonic()+10,17,Path("."),rec,10,initial=prior))
            self.assertIs(ask.call_args.args[-1], expect)

    def test_three_negative_seeds_cannot_offer_a_hint(self):
        q = dict(版本=1, 框=[12,12,8,8], 过界带=[], 规格={})
        calls = []
        class Finished:
            def poll(self):
                return 0
        def fake(args, **kwargs):
            calls.append(args)
            path = args[args.index("--mode") - 1]
            output(path, dict(状态="口位割", 放口见证=dict(实际格位=[]), 割=dict(判定="直接")))
            return Finished()
        with patch("fast_positive.subprocess.Popen", side_effect=fake):
            self.assertIsNone(search(q, [], [], monotonic()+3, 317, False))
        self.assertEqual(len({v[-1] for v in calls}), 3)

    def test_free_own_wiring_without_transit(self):
        from wiring import strict
        q = dict(版本=1, 框=[10,10,4,4], 规格={}, 过界带=[dict(边="右",向="出",货="源矿",速=20)])
        with patch("wiring.own", return_value="INFEASIBLE") as ask:
            rule, evidence = strict(q, [], 317)
        self.assertLessEqual(ask.call_args.args[1], 0.8)
        self.assertEqual((rule["level"], evidence[-1]["status"]), (3,"INFEASIBLE"))

    def test_offline_positive_through_common_certifier(self):
        from common_u import HERE
        lower = HERE.parents[1] / "下层"
        q = read(lower / "例题/半载研磨.json")
        w = read(lower / "数据/半载.json")
        self.assertEqual(w["状态"], "摆通")
        with TemporaryDirectory(dir=RUN / "临时") as d:
            seen = certify_leaf(q, sections(q), candidate(q,w), [], Path(d))
            self.assertEqual(seen["静态检查"]["模拟步数"], 0)
            cand, rec = exact(q, sections(q), "self", monotonic()+5, 317, initial=seen)
            self.assertIn(rec["status"], ("OPTIMAL","FEASIBLE","UNKNOWN"))


    def test_verified_whole_triggers_column_search_and_dynamic_driver(self):
        from contextlib import ExitStack
        import experiment
        import factory_accept

        # Keep orchestration independent of whether a timed search finds a whole.
        def macro(parent, n, *args):
            return dict(blocks=[parent]*n, segments=[[] for _ in range(n)], cross=0), [()] * n, {}
        def squeeze(parent, witness, src, dst):
            x,y,w,h = parent["框"]
            return (dict(parent, 框=[x,y,w-1,h]), witness) if w != 35 else None

        with TemporaryDirectory(dir=RUN/"临时") as temp, ExitStack() as mocks:
            for name, kwargs in (("experiment.RUN", dict(new=Path(temp))),
                                 ("experiment.Library", {}), ("witnesses.Witnesses", {}),
                                 ("regions_u.CACHE", dict(new=None)),
                                 ("experiment.macro_pack", dict(return_value=None)),
                                 ("experiment.region", dict(return_value=(dict(joined=True),{}))),
                                 ("experiment.combine", dict(return_value=(dict(整图=True),[])))):
                mocks.enter_context(patch(name, **kwargs))
            upper = mocks.enter_context(patch("experiment.macro", side_effect=macro))
            press = mocks.enter_context(patch("squeeze_verified.squeeze", side_effect=squeeze))
            recover = mocks.enter_context(patch.object(factory_accept, "recover", return_value={"通过":True}))
            experiment.run("44-2","路径测试",override=30)
            self.assertEqual([v.args[0]["框"][2] for v in upper.call_args_list], [36,34])
            self.assertEqual(press.call_count, 7)
            result = read(Path(temp)/"路径测试/44-2/结果.json")
            self.assertEqual(result["minimum"]["width"], 29)
            recover.assert_not_called()
            experiment.run("219-6","路径测试",override=30)
            recover.assert_called_once()
            self.assertEqual(press.call_count, 7)


def load_tests(loader, tests, pattern):
    from importlib.util import spec_from_file_location, module_from_spec
    from common_u import ITER

    spec = spec_from_file_location("archive_squeeze_test", ITER/"消融宽割/test_ablation.py")
    archived = module_from_spec(spec)
    spec.loader.exec_module(archived)
    tests.addTest(archived.AblationTests("test_squeeze_unnamed_belts"))
    return tests


if __name__ == "__main__":
    unittest.main()
