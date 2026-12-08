"""覆盖固定相位、负结果隔离、借桩判定与真实工地的平移接缝。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import TestCase, mock

from common_u import RUN, read, output
from fast_positive import guided_question, search
from macro_cache import MacroCache, relative
from regions_u import borrowed_poles_only


class Boundaries(TestCase):
    def test_three_negative_outputs_are_discarded(self):
        q = dict(版本=1, 框=[10,10,10,10], 过界带=[], 规格={})
        for align, mode in ((False, "free"), (True, "fixed")):
            args = []
            def finish(command, **kwargs):
                args.append(command)
                output(Path(command[5]), dict(状态="口位割", 放口见证={"实际格位":[]}))
                return mock.Mock(poll=lambda: 0)
            with mock.patch("fast_positive.subprocess.Popen", side_effect=finish):
                self.assertEqual(search(q,[],[],monotonic()+3,317,align), ([],None))
            self.assertEqual(len(args), 3)
            self.assertEqual({row[7] for row in args}, {mode})

    def test_fixed_driver_only_one_full_phase(self):
        import sys
        # Import in isolation: the native lower CLI has its own 'common' module.
        import subprocess
        import textwrap
        script = textwrap.dedent("""
            from unittest.mock import patch
            from pathlib import Path
            import fixed_driver
            args = []
            def miss(q,free,end,seed,work,search):
                args.append((free,end))
                return dict(成功=False,尝试次数=1)
            with patch.object(fixed_driver.solve,'phase',side_effect=miss), patch.object(
                    fixed_driver.solve,'validate'), patch.object(fixed_driver,'monotonic',return_value=31):
                out=fixed_driver.fixed({},2,317,'fixed',Path('.'),Path('.'))
            assert args == [(False,33)] and out['状态'] != '摆通'
        """)
        subprocess.run([sys.executable,"-B","-c",script],check=True)

    def test_overlapping_segment_windows(self):
        q = dict(版本=1, 框=[10,10,12,9], 规格={}, 过界带=[
            dict(边="右",向="出",货="钢块",速=20) for _ in range(5)])
        seg = [dict(side="右",io="出",item="钢块",rate=20,n=n,slots=slots)
               for n,slots in ((2,[1,2,3,4]), (2,[1,2]), (1,[5,6,7]))]
        for spaced in (True,False):
            pins = [p["格"] for p in guided_question(q,seg,17,spaced)["过界带"]]
            self.assertEqual(len(set(pins)),5)
            self.assertEqual(set(pins[:2]),{3,4})
            self.assertEqual(set(pins[2:4]),{1,2})
            self.assertIn(pins[-1],[5,6,7])
        self.assertFalse(any("格" in p for p in q["过界带"]))

    def test_actual_borrower_only(self):
        def pole(x,y):
            return dict(种类=["供电桩"],位置=[x,y])
        def seen(parts, external=()):
            return dict(施工清单=dict(施工=parts), 现有桩=list(external))
        p = dict(blocks=[dict(框=[0,0,10,12]),dict(框=[10,0,10,12])])
        unit = dict(种类=["制造","精炼炉","上"],位置=[10,1])
        owner = seen([pole(7,2),pole(0,10)])
        self.assertEqual(borrowed_poles_only(p,0,{0:owner,1:seen([unit,pole(14,5)],[[7,2]])}),())
        self.assertEqual(borrowed_poles_only(p,0,{0:owner,1:seen([unit],[[7,2]])}),((7,2),))

    def test_macro_key_includes_wall_goods_and_segment_slots(self):
        q = dict(框=[0,0,10,12], 规格={}, 过界带=[], 墙口=[dict(边="左",起=0,数=1,矿="源矿")])
        r = dict(side="右",io="出",item="钢块",rate=20,n=1,slots=[1,2])
        self.assertEqual(relative(q,[r]), relative(dict(q,框=[0,12,10,12]),[dict(r,peer=9)]))
        self.assertNotEqual(relative(q,[r]), relative(q,[dict(r,slots=[0,1])]))
        self.assertNotEqual(relative(q,[r]), relative(dict(q,墙口=[]),[r]))
        self.assertIsNone(relative(dict(q,空地=[1,1]),[r]))

    def test_real_symmetric_half_factory(self):
        from experiment import combine
        from audit_unshackled import check_map
        cache = MacroCache()
        cache.enable_archive()
        archive = RUN.with_name("分块迭代-双引擎合拢")
        plan = read(archive/"四档定稿/44-2/轮0001/一级.json")
        with TemporaryDirectory(dir=RUN/"临时") as tmp:
            states = []
            for i,(q,s) in enumerate(zip(plan["blocks"],plan["segments"])):
                state,mode = cache.fetch(q,s,Path(tmp)/f"区{i}")
                self.assertTrue(state["joined"])
                states.append(state)
            result,notes = combine(plan["parent"],plan,states,monotonic()+10,317,Path(tmp)/"合拢")
            self.assertIsNotNone(result, notes)
            _,_,audit = check_map(Path(tmp)/"合拢/全厂/封口.json")
            self.assertEqual(audit["machines"],44)


class Feedback(TestCase):
    def test_clean_model_at_floor_zero(self):
        from split_u import leaves
        made = []
        def model(parent, outer, m, method, permanent, local=()):
            obj = mock.MagicMock()
            obj.floor.proto.domain=[0,100]
            obj.layout.cuts=[]
            obj.layout.sample.return_value=[]
            made.append((list(local),obj))
            return obj
        with mock.patch("split_u.LeafAllocation",side_effect=model), mock.patch(
                "split_u.healthy_solve",return_value=(None,"UNKNOWN")), mock.patch(
                "split_u.solve",return_value=(None,"INFEASIBLE")):
            plan,rec = leaves(dict(框=[1,1,10,10],规格={}),[],[],["之前的未决"],
                              317,0,monotonic()+10)
        self.assertIsNone(plan)
        self.assertEqual([rules for rules,_ in made],[["之前的未决"],[]])
        self.assertEqual([model.floor.proto.domain[0] for _,model in made],[1,0])
        self.assertTrue(rec["clean_floor_zero"])

    def test_distinct_fast_witnesses_share_pool_after_certification(self):
        from regions_u import attempt
        q = dict(过界带=[],规格={})
        candidates = [dict(编号=i) for i in range(3)]
        pool, rec = [], []
        with TemporaryDirectory(dir=RUN/"临时") as tmp, mock.patch("regions_u.CACHE",None), mock.patch(
                "regions_u.search", return_value=(candidates,None)), mock.patch(
                "regions_u.candidate", side_effect=lambda q,s:s), mock.patch(
                "regions_u.certify_leaf",side_effect=lambda q,s,c,d,path:c) as certify:
            accepted = attempt(q,[],[],[],monotonic()+10,17,Path(tmp),rec,10,alternatives=pool)
            self.assertEqual([accepted,*pool],candidates)
            self.assertEqual(certify.call_count,3)
            self.assertTrue((Path(tmp)/"候选2/来源.json").exists())

    def test_lower_cli_fixed_uses_only_the_fixed_phase(self):
        from common_u import HERE
        from subprocess import run
        import os
        lower = HERE.parents[1]/"下层"
        with TemporaryDirectory(dir=RUN/"临时") as tmp:
            tmp = Path(tmp)
            path = tmp/"结果.json"
            run([lower/"摆块", lower/"例题/半载研磨.json", path,"--mode","fixed",
                 "--seconds","0.25","--seed","317"],check=True,capture_output=True,
                env=dict(os.environ,LOWER_RUN_DIR=str(tmp/"执行")))
            self.assertEqual([s["阶段"] for s in read(path)["阶段"]], ["定口"])

    def test_dynamic_driver_uses_run_tmpdir(self):
        import os
        import factory_accept
        with TemporaryDirectory(dir=RUN/"临时") as tmp:
            def driver(plan,dest):
                factory_accept.accept_factory.subprocess.run(["cargo","build"],env={"TMPDIR":"其他构建目录"})
                self.assertEqual(plan,dest/"封口.json")
                self.assertTrue(Path(os.environ["IP_CHECK"]).is_file())
                return {"双品":True}
            with mock.patch("factory_accept.accept_factory.check_factory",side_effect=driver), mock.patch(
                    "factory_accept.subprocess.run") as execute:
                report = factory_accept.recover(Path(tmp))
            self.assertEqual(execute.call_args.kwargs["env"]["TMPDIR"],os.environ["TMPDIR"])
            self.assertEqual(read(Path(tmp)/"满仓恢复.json"),report)
