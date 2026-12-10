import unittest
from time import monotonic
from unittest.mock import patch

from common_u import OK, RUN, body_area, cases, digest, sections, solve
from district import macro_screen, fast_district_disproof, orientations, proof_contract, guard_matches
from library_soft import CutPool, profile
from schedule import delivery_trials
from split_u import LeafAllocation, separate, topologies
from upper_u import Upper, install_macro_guards, project_core


def grinders(w=18, h=6, n=4):
    return dict(版本=1, 框=[12,12,w,h], 规格={"碎源矿":n},
                过界带=[dict(边=s, 向=io, 货=t, 速=20) for s,io,t in
                       (("上","进","源矿"),("下","出","源石粉末")) for _ in range(n)])


class Cross(unittest.TestCase):
    def test_targets(self):
        q = dict(cases())["乙26x36"]
        p = dict(q, 框=[*q["框"][:2],36,36])
        a = Upper(p,2,24,"横带")
        s, st = solve(a.m,monotonic()+3,317,1)
        self.assertIn(st,OK)
        self.assertEqual(s.objective_value,s.value(500*a.cross+900*a.max_deviation+
                         220*sum(a.deficits)+2*a.count_deviation))
        q = grinders(12,5)
        j = LeafAllocation(q,sections(q),2,"A1转")
        j.m.add(j.layout.cuts[0]==6)
        s,st = solve(j.m,monotonic()+2)
        self.assertIn(st,OK)
        self.assertEqual(s.objective_value,s.value(500*j.cross+150*sum(j.overloads)+
                         300*j.peak+40*sum(j.deficits)))
        self.assertTrue(all(sum(v["规格"].values())==2 for v in j.plan(s)["blocks"]))

    def test_schedule_order(self):
        q = grinders(n=19)
        choices = topologies(q)
        self.assertEqual(choices[:2],[(choices[0][0],"A1"),(choices[0][0],"A1转")])
        def unresolved(*args,choice,active):
            return None,dict(trials=[dict(status="UNKNOWN")],choice=choice)
        with patch("schedule.leaves",side_effect=unresolved):
            for seed in (1,311):
                self.assertEqual([rec["choice"] for _,rec in delivery_trials(q,[],CutPool(),seed,monotonic()+2)],choices)

    def test_macro_pack(self):
        q = grinders(2,12)
        t = monotonic()
        st,c = macro_screen(q)
        self.assertEqual(st,"INFEASIBLE")
        self.assertLess(monotonic()-t,.25)
        self.assertEqual(c["rule"]["h"],None)
        other = grinders(28,2,n=6)
        self.assertTrue(any(guard_matches(c["kind"],r,other) for r in orientations(c["kind"],c["rule"])))

    def test_relaxed_faces_and_topology_certificate(self):
        q = grinders(7,3,n=4)
        c = fast_district_disproof(q, [], CutPool(), monotonic()+4)
        self.assertEqual(c["kind"],"region_wide")
        for r, evidence in zip(orientations(c["kind"],c["rule"]),c["evidence"],strict=True):
            p = proof_contract(r)
            self.assertEqual(set(evidence),{"%d/%s"%t for t in topologies(p)})
            for t in topologies(p):
                j=LeafAllocation(p,sections(p),*t,proof_mode=True)
                j.m.clear_objective()
                self.assertEqual(solve(j.m,monotonic()+2,1009,1,True)[1],"INFEASIBLE")
        self.assertFalse(guard_matches(c["kind"],c["rule"],grinders(6,3)))
        self.assertTrue(guard_matches(c["kind"],c["rule"],dict(q,框=[54,10,7,3])))
        possible=grinders()
        self.assertIsNone(fast_district_disproof(possible,[],CutPool(),monotonic()+3))

    def test_closed_envelope(self):
        q=dict(grinders(7,4),过界带=[])
        c=fast_district_disproof(q, [], CutPool(), monotonic()+4)
        self.assertTrue(guard_matches(c["kind"],c["rule"],dict(q,框=[25,45,4,3])))

    def test_compiled_guard_all_positions_and_methods(self):
        from library_soft import face
        q=grinders(18,12)
        for method in ("A1","A1转"):
            a=Upper(q,2,3,method)
            for i in a.rows:
                a.m.add(a.counts[i]["碎源矿"]==2)
            s,st=solve(a.m,monotonic()+2)
            self.assertIn(st,OK)
            block=a.plan(s)["blocks"][1]
            p=profile(block)
            c=dict(kind="region_wide",rule={k:p[k] for k in ("w","h","fixture","face","specs")})
            c["rule"]["boxes"]=[]
            # Origin metadata deliberately refers to a different index and topology.
            c["source"]=dict(i=0,method="横带")
            for j,t in enumerate(a.layout.cuts):
                a.m.add(t==s.value(t))
            for row in a.ports:
                for vs in row.values():
                    for z in vs:
                        a.m.add(z==s.value(z))
            install_macro_guards(a,[c],[])
            self.assertEqual(solve(a.m,monotonic()+2)[1],"INFEASIBLE")

    def test_lazy_vs_full(self):
        q=grinders()
        for limit in (6,18):
            guard=dict(level=3,w=6,h=limit,fixture=profile(q)["fixture"],specs=q["规格"]|{"碎源矿":2})
            pool=CutPool([(digest(guard),guard)])
            for cut in range(3,16):
                def fixed(*args):
                    a=LeafAllocation(*args)
                    a.m.add(a.layout.cuts[0]==cut)
                    return a
                a=fixed(q,sections(q),2,"A1转",[guard])
                _,st=solve(a.m,monotonic()+2)
                with patch("split_u.LeafAllocation",side_effect=fixed):
                    p,rec=separate(q,sections(q),pool,(),set(),(2,"A1转"),317,monotonic()+2,1)
                self.assertEqual(st in OK,rec["status"] in OK)
                if p:
                    self.assertFalse(pool.violations(p["blocks"]))

    def test_deep_failure_rechecks_new_pool(self):
        # Exercise the production outer loop. The injected cut is an adversarial
        # separation fixture, used solely in this test, without a permanent DB.
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from types import SimpleNamespace
        from schedule import run_column
        from common_u import read
        q=grinders()
        cut=dict(level=3,w=18,h=6,fixture=profile(q)["fixture"],specs={"碎源矿":2})
        pool=CutPool()
        self.assertIsNone(fast_district_disproof(q,sections(q),pool,monotonic()+3))
        def deep(*args,**kwargs):
            pool.add(digest(cut),cut)
            return None,{}
        def upper(*args):
            return dict(blocks=[q],segments=[sections(q)],cross=0),None,dict(status="OPTIMAL")
        # Stop after the first complete iteration, keeping the real proof clock.
        epoch=monotonic()
        finished=[]
        def stamp():
            return epoch+(20 if finished else 0)
        from common_u import log
        def journal(path,**data):
            log(path,**data)
            if path.name=="外循环.jsonl":
                finished.append(True)
        initial=(dict(blocks=[q]),dict(active=[]),{})
        state=dict(total=1,passed=0,machines=0,joined=False)
        with TemporaryDirectory(dir=RUN/"临时") as d, patch("schedule.monotonic",stamp), \
             patch("schedule.macro",side_effect=upper),patch("schedule.macro_screen",return_value=("OPTIMAL",None)), \
             patch("schedule.deliver",return_value=(initial,[],{})),patch("schedule.log",side_effect=journal), \
             patch("schedule.scan",return_value=state),patch("schedule.region",side_effect=deep):
            # Scan reserve needs more than 20 seconds for large plans; here k=1.
            wide=[]
            run_column("unit",q,1,6,1,6,SimpleNamespace(pool=pool),Path(d),epoch+19,0,
                       None,SimpleNamespace(fetch=lambda *args:(None,None)),wide)
            self.assertEqual([(c["kind"],c["source"]["stage"]) for c in wide],
                             [("region_wide","深攻退出")])
            for e in wide[0]["evidence"]:
                self.assertTrue(any(digest(cut) in trial["installed"] for trial in e.values()))

    def test_avoid_dominance(self):
        from district import avoid_rule
        q=grinders(18,12)
        for method in ("A1","A1转"):
            a=Upper(q,2,3,method)
            guard=avoid_rule(grinders(18,12,n=1))
            install_macro_guards(a,[],[guard])
            self.assertEqual(solve(a.m,monotonic()+2)[1],"INFEASIBLE")

    def test_wall_front_landing_is_required(self):
        from screens_soft import free_pack, fixture, obstacles
        q=dict(grinders(4,3,1),墙口=[dict(边="左",起=0,矿="源矿",数=1)])
        self.assertIn(free_pack(4,3,[1,0,0],obstacles(q),1),OK)
        self.assertEqual(free_pack(4,3,[1,0,0],obstacles(q),1,
                                   wall_ports=fixture(q)["walls"]),"INFEASIBLE")
        self.assertEqual(macro_screen(q)[0],"INFEASIBLE")

    def test_tight_manufacturing_leaf_below_130(self):
        q=dict(版本=1,框=[20,20,24,5],规格={"研细荞半载":2,"砂叶整圈种植":2},过界带=[])
        for side,io,item,rate in (("上","进","荞花粉末",20),("上","进","砂叶粉末",10),
                                  ("上","进","砂叶种子",20),("下","出","细磨荞花粉末",10),
                                  ("下","出","砂叶",20)):
            q["过界带"].extend(dict(边=side,向=io,货=item,速=rate) for _ in range(2))
        j=LeafAllocation(q,sections(q),2,"A1转")
        j.m.add(j.layout.cuts[0]==12)
        for z in j.counts[0].values():
            j.m.add(z==1)
        s,st=solve(j.m,monotonic()+2)
        self.assertIn(st,OK)
        self.assertEqual(s.value(j.body[0]),49)
        self.assertLess(12*5,1.30*49)
