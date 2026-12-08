"""从归档现场取正例验证边界情况，运行目录使用本批临时目录。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import TestCase, mock
from common_u import RUN, cp, count, read, output, cases
from split_u import fixtures, base_count, LeafAllocation
from balance import empty_cells, sample
from layout import Layout
from fast_positive import search


class Balance(TestCase):
    def test_factory_slack_and_weighted_cut(self):
        q = dict(cases())["丙70x70"]
        self.assertEqual((empty_cells(q),count(q)),(1274,219))
        layout = Layout(q, 8, "A1")
        for seed in range(8):
            cut = sample(layout, seed)[0]
            self.assertLessEqual(abs(cut-70*2/8), 3.5)

    def test_axis_envelope(self):
        q = dict(框=[0,0,40,40], 核心=dict(位置=[5,6], 出矿轴="上下"))
        self.assertEqual(fixtures(q)[0][2],[4,4,11,13])
        q["核心"]["出矿轴"]="左右"
        self.assertEqual(fixtures(q)[0][2],[3,5,13,11])

    def test_no_heuristic_failure_survives(self):
        q = dict(版本=1,框=[3,3,12,9],规格={},过界带=[])
        def finish(cmd, **kwargs):
            output(Path(cmd[5]), dict(状态="口位割", 放口见证=dict(实际格位=[])))
            return mock.Mock(poll=lambda:0)
        with mock.patch("fast_positive.subprocess.Popen",side_effect=finish):
            self.assertEqual(search(q,[],[],monotonic()+1,317,False),([],None))

    def test_extra_manufacturing_leaf(self):
        from split_u import topology
        root = RUN.with_name("分块迭代-逐区合拢")/"正式四档/44-2/轮0001"
        q = read(root/"一级.json")["blocks"][0]
        self.assertEqual(base_count(q),4)
        self.assertEqual(topology(q,3)[0],5)

    def test_reroute_before_unrestricted_enquiry(self):
        from regions_u import attempt
        q = dict(框=[8,8,9,9],规格={})
        seg = [dict(side="右", io="出", item="钢块", rate=20, n=1, slots=[5])]
        hint = dict(实际格位=[dict(边="右",向="出",货="钢块",速=20,格=4)])
        fixed = dict(mode="fixed_poses", status="INFEASIBLE")
        free = dict(mode="self",status="UNKNOWN")
        with TemporaryDirectory(dir=RUN/"临时") as tmp, mock.patch("regions_u.CACHE", None), \
             mock.patch("regions_u.search", return_value=([],hint)), \
             mock.patch("regions_u.exact", side_effect=[(None,fixed),(None,free)]) as exact:
            rec = []
            self.assertIsNone(attempt(q,seg,[],[],monotonic()+2,317,Path(tmp),rec,1))
            self.assertEqual([call.args[2] for call in exact.call_args_list],["fixed_poses","self"])
            self.assertIs(exact.call_args_list[-1].args[-1],hint)

    def test_first_infeasible_with_temporary_conditions_cannot_lift(self):
        from split_u import leaves
        root = RUN.with_name("分块迭代-逐区合拢")/"正式四档/44-2/轮0001"
        upper = read(root/"一级.json")
        q = upper["blocks"][0]
        bad = dict(topology="different",knives=[])
        with mock.patch("split_u.healthy_solve",return_value=(None,"UNKNOWN")), \
             mock.patch("split_u.solve",return_value=(None,"INFEASIBLE")):
            _, evidence = leaves(q,upper["segments"][0],[],[bad],317,0,monotonic()+10)
            self.assertEqual(evidence["positive"],"INFEASIBLE")
            self.assertIsNone(evidence["relaxed"])

    def test_reseal_archived_last_leaf(self):
        from physical_u import exact, certify_leaf, assemble_real
        from regions_u import pinned, selected_poles, borrowed_poles_only
        from audit_unshackled import check_map
        folder = RUN.with_name("分块迭代-逐区合拢")/"正式四档/44-3/轮0045/区0/内00"
        plan = read(folder/"分法.json")
        upper = read(folder.parents[1]/"一级.json")
        known = {i:read(folder/f"叶{i}/见证.json") for i in range(3)}
        known[1] = read(folder/"对口/序0叶1/见证.json")
        seg = pinned(plan,0,{1:known[1],2:known[2]})
        q = plan["blocks"][0]
        donors = selected_poles(plan,0,known)
        # The fixture regression must exercise the same CP incumbent. A new
        # timed search can select another placement or return UNKNOWN.
        from fast_positive import candidate
        from common_u import HERE
        cand = candidate(q,read(HERE/"复核/末叶内部施工.json"))
        with TemporaryDirectory(dir=RUN/"临时") as tmp:
            root = Path(tmp)
            known[0] = certify_leaf(q,seg,cand,donors,root/"叶")
            self.assertEqual(check_map(root/"叶/sealed.json")[2]["machines"],count(q))
            result = assemble_real(upper["blocks"][0],plan["blocks"],
                                   [known[i] for i in range(3)],root/"大区")
            self.assertEqual(len(result["实际格位"]),len(upper["blocks"][0]["过界带"]))

    def test_joint_choice_enforces_both_leaf_quotas(self):
        from seam_plan import shared_slots
        upper = dict(segments=[[dict(peer=1)], [dict(peer=0)]])
        def half(x, side, io, slots, actual):
            r = dict(side=side,io=io,item="钢块",rate=20,n=1,outer=0,peer=None,slots=slots)
            w = dict(实际格位=[dict(边=side,向=io,货="钢块",速=20,格=actual)])
            return dict(blocks=[dict(框=[x,5,6,6])],segments=[[r]]),[w],{}
        proofs = [half(5,"右","出",[1,2],1), half(11,"左","进",[2,3],3)]
        chosen = shared_slots(upper,proofs,317,monotonic()+2)
        self.assertEqual([q["segments"][0][0]["slots"] for q in chosen],[[2],[2]])
        proofs[1] = half(11,"左","进",[3],3)
        self.assertIsNone(shared_slots(upper,proofs,317,monotonic()+2))

    def test_large_historical_leaf_survives_clean_proof_model(self):
        from split_u import retain_witnesses
        from common_u import body_area, solve, OK
        archive = RUN.with_name("分块迭代-逐区合拢")/"正式四档/44-2/轮0047"
        upper = read(archive/"一级.json")
        p = read(archive/"区0/内01/分法.json")
        self.assertEqual(max(map(body_area,p["blocks"])),132)
        for select in (False,True):
            j=LeafAllocation(upper["blocks"][0],upper["segments"][0],len(p["blocks"]),p["topology"])
            retain_witnesses(j, list(enumerate(p["blocks"])))
            if select:
                j.select(1)
            _,st=solve(j.m,monotonic()+3,317,1,True)
            self.assertIn(st,{"INFEASIBLE"} if select else OK)

    def test_external_stems_keep_exact_internal_candidate(self):
        from importlib.util import module_from_spec, spec_from_file_location
        from common_u import HERE
        from physical_u import certify_leaf, InvalidCandidate
        from audit_balance import check_map
        r=read(HERE/"复核/借桩原施工.json")
        units, routes=r["candidate"]
        cand=units,[(a,b,t,rate,[tuple(c) for c in path]) for a,b,t,rate,path in routes]
        donors=list(map(tuple,r["donors"]))
        spec=spec_from_file_location("frozen_physical",HERE/"复核/定稿源码/physical_u.py")
        frozen=module_from_spec(spec)
        spec.loader.exec_module(frozen)
        with TemporaryDirectory(dir=RUN/"临时") as tmp:
            with self.assertRaisesRegex(InvalidCandidate,"重叠"):
                frozen.certify_leaf(r["q"],r["seg"],cand,donors,Path(tmp)/"定稿")
            target=Path(tmp)/"绕桩"
            certify_leaf(r["q"],r["seg"],cand,donors,target)
            _,_,stats=check_map(target/"sealed.json")
            self.assertEqual((stats["machines"],stats["donated"]),(5,1))

    def test_verified_nonstraight_column_contraction(self):
        from squeeze_verified import squeeze
        from audit_balance import check_map
        archive=RUN.with_name("分块迭代-逐区合拢")/"正式四档/44-2/轮0040/合拢/全厂"
        original=read(archive/"合同.json")
        self.assertEqual(original["框"][2:], [33,36])
        with TemporaryDirectory(dir=RUN/"临时") as tmp:
            target=Path(tmp)/"缩框"
            result=squeeze(original,read(archive/"见证.json"),archive,target)
            self.assertIsNotNone(result)
            self.assertEqual(result[0]["框"][2:], [32,36])
            self.assertEqual(check_map(target/"封口.json")[2]["machines"],44)
