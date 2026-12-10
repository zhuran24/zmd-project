from pathlib import Path
from time import monotonic
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import common_u
from common_u import RUN, count, read, sections, solve, OK
import adaptive
from adaptive import Context, Result, adaptive_node, pinned_outer
from library_soft import Library
from macro_cache import MacroCache
from witnesses import Witnesses
from split_u import BinarySplit, frontier_clauses
import regions_u


def grinders(n,w,h,x=12,y=12):
    return dict(版本=1,框=[x,y,w,h],规格={"碎源矿":n},
                过界带=[dict(边=s,向=io,货=t,速=20) for s,io,t in
                       (("上","进","源矿"),("下","出","源石粉末")) for _ in range(n)])


class Dynamic(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory(dir=RUN)
        self.addCleanup(self.temp.cleanup)
        self.d=Path(self.temp.name)
        self.lib=Library(self.d)
        self.ctx=Context(MacroCache(),Witnesses(self.d),self.d)
        regions_u.CACHE=self.ctx.witnesses
        self.addCleanup(self.lib.db.close)
        self.addCleanup(self.ctx.witnesses.db.close)

    def node(self,q,path=None):
        return adaptive_node(q,sections(q),[],self.lib,ctx=self.ctx,end=monotonic()+45,
                             seed=317,dest=path or self.d/"根")

    def test_large_direct(self):
        from audit_unshackled import check_map
        q=grinders(8,31,7)
        dest=RUN/"单测实物"/"八台直解"
        with patch("adaptive.separate",side_effect=AssertionError("直解误下切")):
            r=self.node(q,dest)
        self.assertEqual(r.status,"FEASIBLE")
        self.assertEqual(len(r.blocks),1)
        check_map(dest/"叶/sealed.json")

    def test_no_pole_room(self):
        q=grinders(2,6,4)
        with patch("adaptive.separate",side_effect=AssertionError("不应二切一")):
            r=self.node(q)
        self.assertEqual(r.status,"NO_POLE_ROOM")
        asks=read(self.d/"根/结点.json")["asked"]
        self.assertIn(("self","INFEASIBLE"),[(e["mode"],e.get("status")) for e in asks])
        self.assertTrue(any(e["mode"]=="outside" and e["status"] in OK for e in asks))
        self.assertEqual(self.lib.entries(),[])

    def test_recut_and_translate(self):
        # Force just the parent's timeout and one real integer knife. All
        # child allocations, routing failures, cuts and joins use the engines.
        q=grinders(4,28,8)
        for r in q["过界带"]:
            r["边"]="上"
        orig=adaptive.separate
        direct=adaptive.direct
        def choose(p,seg,pool,local,active,choice,*args,**kw):
            if p==q and not pool.rules and not local:
                if choice[1]=="横带":
                    return None,dict(status="UNKNOWN")
                def narrow(*a,**kw):
                    model=BinarySplit(*a,**kw)
                    model.m.add(model.layout.cuts[0]==3)
                    model.m.add(model.counts[0]["碎源矿"]==1)
                    model.m.add(model.cross==0)
                    return model
                with patch("split_u.BinarySplit",side_effect=narrow):
                    return orig(p,seg,pool,local,active,choice,*args,**kw)
            return orig(p,seg,pool,local,active,choice,*args,**kw)
        with patch("adaptive.separate",side_effect=choose),patch("adaptive.direct",
                side_effect=lambda p,*a:Result("UNKNOWN") if p==q else direct(p,*a)):
            res=self.node(q)
        events=read(self.d/"根/结点.json")["trials"]
        self.assertEqual(events[0]["children"][0]["status"],"INFEASIBLE")
        self.assertTrue(events[0]["children"][0]["rule"])
        self.assertEqual(res.status,"FEASIBLE")
        self.assertTrue(all(d["pool"] for d in events[-1]["directions"]))
        self.assertNotEqual(events[0]["knife"],events[-1]["knife"])
        shifted=dict(q,框=[14,14,28,8])
        with patch("adaptive.direct",side_effect=AssertionError("缓存未命中")):
            moved=self.node(shifted,self.d/"平移根")
        self.assertEqual(moved.status,"FEASIBLE")
        self.assertEqual(read(self.d/"平移根/结点.json")["reason"],"子树缓存平移")

    def test_pole_failure_moves_parent(self):
        q=grinders(4,18,4)
        orig=adaptive.separate
        direct=adaptive.direct
        def choose(p,seg,pool,local,active,choice,*args,**kw):
            from split_u import BinarySplit
            if p==q and not local:
                if choice[1]=="横带":
                    return None,dict(status="UNKNOWN")
                def first(*a,**kw):
                    m=BinarySplit(*a,**kw)
                    m.m.add(m.layout.cuts[0]==6)
                    m.m.add(m.counts[0]["碎源矿"]==2)
                    return m
                with patch("split_u.BinarySplit",side_effect=first):
                    return orig(p,seg,pool,local,active,choice,*args,**kw)
            return orig(p,seg,pool,local,active,choice,*args,**kw)
        with patch("adaptive.separate",side_effect=choose), patch("adaptive.direct",
                side_effect=lambda p,*a: Result("UNKNOWN") if p==q else direct(p,*a)):
            r=self.node(q)
        ev=read(self.d/"根/结点.json")["trials"]
        self.assertEqual(ev[0]["children"][0]["status"],"NO_POLE_ROOM")
        self.assertGreater(ev[1]["avoid"],0)
        self.assertEqual(r.status,"FEASIBLE")

    def test_pinned_outer(self):
        # Actual south-facing outputs of an already sealed upper district.
        q=grinders(4,19,7)
        q["规格"]={"炼蓝铁块":4}
        for r in q["过界带"]:
            r["货"]="蓝铁矿" if r["向"]=="进" else "蓝铁块"
        a=self.node(q)
        self.assertEqual(a.status,"FEASIBLE")
        b=grinders(4,19,7,12,19)
        b["规格"]={"碎蓝铁块":4}
        from common_u import SPECS
        spec=SPECS["碎蓝铁块"]
        for r in b["过界带"]:
            r["货"]=spec["进货" if r["向"]=="进" else "出货"][0][0]
        seg=sections(b)
        for r in seg:
            if r["side"]=="上": r["peer"]=0
        pinned=pinned_outer(b,seg,{0:a.seen})
        actual=sorted(p["格"] for p in a.seen["实际格位"] if p["边"]=="下")
        self.assertEqual(next(r["slots"] for r in pinned if r["side"]=="上"),actual)
        m=BinarySplit(b,pinned,"竖带")
        m.m.add(m.layout.cuts[0]==9)
        s,st=solve(m.m,monotonic()+3)
        self.assertIn(st,OK)
        plan=m.plan(s)
        observed=[sum(r["n"] for r in rows if r["side"]=="上") for rows in plan["segments"]]
        self.assertEqual(observed,[sum(t<9 for t in actual),sum(t>=9 for t in actual)])

    def test_clean_no_cut_confirms_a_real_leaf(self):
        q=grinders(2,12,5)
        actual=adaptive.exact
        def probe(q,seg,mode,*args,**kw):
            if mode=="outside":
                return None,dict(mode=mode,status="INFEASIBLE")
            return actual(q,seg,mode,*args,**kw)
        with patch("adaptive.direct",return_value=Result("UNKNOWN")), patch("adaptive.separate",
                return_value=(None,dict(status="INFEASIBLE"))), patch("adaptive.exact",side_effect=probe):
            r=self.node(q)
        self.assertEqual(r.status,"FEASIBLE")
        self.assertFalse(self.lib.entries())
        self.assertEqual(read(self.d/"根/结点.json")["reason"],"无刀后单块补验")

    def test_tree_guard_preserves_an_atomic_solution(self):
        from district import fast_district_disproof,orientations,proof_contract
        q=grinders(1,7,7)
        c=fast_district_disproof(q,sections(q),self.lib.pool,monotonic()+5)
        self.assertEqual(c["kind"],"region_wide")
        for guard in orientations(c["kind"],c["rule"]):
            parent=proof_contract(guard)
            for axis in ("横带","竖带"):
                m=BinarySplit(parent,sections(parent),axis,proof_mode=True)
                self.assertEqual(solve(m.m,monotonic()+2,1009,1,True)[1],"INFEASIBLE")
        self.ctx.region_rules.append(c)
        self.assertEqual(self.node(q).status,"FEASIBLE")

    def test_avoid_cancelled_counterflows(self):
        q=grinders(4,19,7)
        seg=sections(q)
        base=BinarySplit(q,seg,"竖带")
        solver,st=solve(base.m,monotonic()+3,317,1)
        self.assertIn(st,OK)
        first=base.plan(solver)
        self.assertEqual(first["cross"],0)
        avoid=dict(kind="seam",method="竖带",i=0,knife=first["knives"],q=first["blocks"][0],raw=first["raw"][0])
        for local in ([],[avoid]):
            m=BinarySplit(q,seg,"竖带",local=local)
            m.m.add(m.layout.cuts[0]==first["knives"][0])
            for name,z in m.counts[0].items():
                m.m.add(z==solver.value(base.counts[0][name]))
            for key,z in m.outer_arcs.items():
                m.m.add(z==solver.value(base.outer_arcs[key]))
            for a,b,tag,z in m.arcs:
                m.m.add(z==int(tag==("源矿",20)))
            s,st=solve(m.m,monotonic()+3,317,1)
            if local:
                self.assertEqual(st,"INFEASIBLE")
            else:
                self.assertIn(st,OK)
                second=m.plan(s)
                self.assertEqual(second["blocks"],first["blocks"])
                self.assertEqual(second["segments"],first["segments"])

    def test_monotone_preconditions(self):
        for amount in (1,2):
            small=set(frontier_clauses((4,1,1),amount))
            self.assertTrue(small)
            self.assertTrue(small <= set(frontier_clauses((20,8,8),amount)))

    def test_archived_three_collisions(self):
        from audit_avoid import replay
        checks = replay()
        self.assertEqual([r["knife"] for r in checks],[0,2,3])
        self.assertTrue(all(r["before"] in OK and r["after"]=="INFEASIBLE" for r in checks))

    def test_child_guard_axes_sides_and_facilities(self):
        failed = grinders(2,7,14)
        for axis,w,h in (("竖带",16,14),("横带",14,16)):
            for knife in (7,9):
                for facility in (None,"核心","空地"):
                    q = grinders(4,w,h)
                    if axis == "横带":
                        for p in q["过界带"]:
                            p["边"] = "左" if p["向"]=="进" else "右"
                    record = dict(failed)
                    if facility:
                        record[facility] = [12,12] if facility=="空地" else {"位置":[12,12]}
                    m = BinarySplit(q,sections(q),axis,local=[dict(kind="child",q=record)])
                    m.m.add(m.layout.cuts[0]==knife)
                    m.m.add(m.counts[0]["碎源矿"]==2)
                    m.m.add(m.cross==0)
                    st = solve(m.m,monotonic()+2,317,1)[1]
                    self.assertIn(st,OK if facility else {"INFEASIBLE"})

    def test_limit_district_proof_and_both_parents(self):
        from library_soft import CutPool
        from split_u import separate
        from upper_u import Upper,install_macro_guards
        q = grinders(2,6,4)
        for p in q["过界带"]:
            p["边"] = "左"
        direct, quick = adaptive.direct, adaptive.quick
        # Reproduce a missed root probe. The first knife, its child's L2
        # disproof and all four clean single-worker proofs are real solves.
        with patch("adaptive.direct",side_effect=lambda p,*a:Result("UNKNOWN") if p==q else direct(p,*a)), \
             patch("adaptive.quick",side_effect=lambda p,*a,**kw:("UNKNOWN",None) if p==q else quick(p,*a,**kw)):
            res = adaptive_node(q,sections(q),[],self.lib,ctx=self.ctx,end=monotonic()+8,seed=317,
                                dest=self.d/"限刀",max_splits=1)
            self.assertEqual(res.status,"INFEASIBLE")
            self.assertEqual(read(self.d/"限刀/结点.json")["reason"],"满刀新增叶割复证")
            self.assertEqual(read(self.d/"限刀/结点.json")["leaf_growth"],[0,1])
            with patch("adaptive.separate",side_effect=AssertionError("命中守卫后仍试刀")):
                self.assertEqual(self.node(q).status,"INFEASIBLE")
        cut, = self.ctx.region_rules
        self.assertEqual(cut["kind"],"region_wide")
        self.assertEqual(len(cut["evidence"]),2)
        for variant in cut["evidence"]:
            self.assertEqual(set(variant),{"2/竖带","2/横带"})
            self.assertTrue(all(t["status"]=="INFEASIBLE" and t["workers"]==1 and
                                t["clean"] and t["local"]==0 for t in variant.values()))
        parent = grinders(4,6,8)
        for p in parent["过界带"]:
            p["边"] = "左"
        def pin(m):
            m.m.add(m.layout.cuts[0]==4)
            m.m.add(m.counts[0]["碎源矿"]==2)
            m.m.add(m.cross==0)
            return m
        for cuts in ([],[cut]):
            upper = pin(Upper(parent,2,2,"横带"))
            install_macro_guards(upper,cuts,[])
            with patch("split_u.BinarySplit",side_effect=lambda *a,**kw:pin(BinarySplit(*a,**kw))):
                plan,t = separate(parent,sections(parent),CutPool(),[],set(),(2,"横带"),
                                  317,monotonic()+3,1,region_rules=cuts)
            expected = {"INFEASIBLE"} if cuts else OK
            self.assertIn(solve(upper.m,monotonic()+3,317,1)[1],expected)
            self.assertIn(t["status"],expected)
            self.assertEqual(bool(plan),not cuts)
            if cuts:
                self.assertTrue(t["rounds"][0]["region_hits"])
        proof = read(self.d/"限刀/刀00/子0/证明.json")
        src = dict(cut["source"],path="限刀")
        common_u.output(RUN/"单测实物/满刀回放.json",
                        dict(cut=dict(cut,source=src),leaf=proof,
                             root=read(self.d/"限刀/结点.json"),parent=parent))


if __name__=="__main__":
    unittest.main()
