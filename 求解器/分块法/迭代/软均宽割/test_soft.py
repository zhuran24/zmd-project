"""构造真实紧框、门前落脚、供电重连与两级 CP-SAT 拓扑回归。"""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from common_u import RUN, HERE, OK, cases, cp, sections, solve, count, body_area, output, read
from split_u import LeafAllocation, tree_for, topologies, complete_proof
from upper_u import Upper
from balance import sample
from screens_soft import CLASSES, free_edge_proof, fixture
from library_soft import variants
from physical_u import exact, certify_leaf
from audit_unshackled import check_map


def tight():
    # The six-by-four grinder faces down. A five-by-five planter faces right.
    q = dict(版本=1,框=[20,20,12,5],规格={"研细荞半载":1,"砂叶整圈种植":1},过界带=[])
    for side,io,item,rate,slot in (
        ("上","进","荞花粉末",20,1),("上","进","砂叶粉末",10,4),
        ("上","进","砂叶种子",20,6),("下","出","细磨荞花粉末",10,1),
        ("右","出","砂叶",20,1)):
        q["过界带"].append(dict(边=side,向=io,货=item,速=rate,格=slot))
    return q


class Soft(unittest.TestCase):
    def test_tight_manufacturing_leaf(self):
        q = tight()
        self.assertEqual((body_area(q),q["框"][2]*q["框"][3]),(49,60))
        parent = dict(q,框=[20,20,16,5])
        j = LeafAllocation(parent,sections(parent),2,"A2")
        j.m.add(j.layout.cuts[0]==12)
        j.m.add(sum(j.shape[0])==2)
        s,st = solve(j.m,monotonic()+3,317,1)
        self.assertIn(st,OK)
        left=j.plan(s)["blocks"][0]
        self.assertEqual((left["规格"],left["框"]),(q["规格"],q["框"]))
        # Fix neither ports nor pole positions in the allocator. Reify the
        # same tight inventory/rectangle with real ports and a real donor.
        poses=[dict(spec=k,x=x,y=y,d=d) for k,x,y,d in
               (("研细荞半载",20,21,2),("砂叶整圈种植",27,20,1))]
        donors=[(25,16)]
        cand,ask=exact(q,sections(q),"power_poses",monotonic()+2,317,donors,initial=(poses,[]))
        self.assertIn(ask["status"],OK)
        folder=RUN/"单测实物/紧叶"
        certify_leaf(q,sections(q),cand,donors,folder)
        self.assertEqual(check_map(folder/"sealed.json")[2]["machines"],2)

    def test_free_to_power_poses(self):
        q=dict(版本=1,框=[20,20,9,8],规格={"碎源矿":1},过界带=[
            dict(边="左",向="进",货="源矿",速=20),dict(边="右",向="出",货="源石粉末",速=20)])
        seg=sections(q)
        machine,st=exact(q,seg,"free",monotonic()+4.2,101)
        self.assertIn(st["status"],OK)
        fixed,st=exact(q,seg,"power_poses",monotonic()+.45,101,initial=machine)
        self.assertIn(st["status"],OK)
        poses=lambda c: {(u["spec"],u["x"],u["y"],u["d"]) for u in c[0] if "spec" in u}
        self.assertEqual(poses(machine),poses(fixed))
        self.assertTrue(any(u["kind"]=="供电桩" for u in fixed[0]))
        folder=RUN/"单测实物/定机重连"
        certify_leaf(q,seg,fixed,[],folder)
        self.assertEqual(check_map(folder/"sealed.json")[2]["machines"],1)

    def test_nine_and_mirrors(self):
        p=dict(cases())["丙70x70"]
        for method in ("A1","A1转","A2","A2转"):
            a=Upper(p,9,34,method)
            vals=sample(a.layout,317)
            self.assertEqual(len(vals),8)
            self.assertEqual(len(set(a.layout.bounds(ids,vals) for ids in a.layout.leaves)),9)
            self.assertEqual(a.m.validate(),"")
            j=LeafAllocation(tight(),sections(tight()),9,method)
            self.assertEqual(len(j.g.bounds),9)
        opts=topologies(dict(tight(),规格={"砂叶整圈种植":13}))
        self.assertEqual(len(opts),len(set(tree_for(*c) for c in opts)))
        self.assertTrue(any("flip" in name for _,name in opts))
        evidence={f"{m}/{name}":dict(status="INFEASIBLE",clean=True) for m,name in opts}
        q=dict(tight(),规格={"砂叶整圈种植":13})
        self.assertTrue(complete_proof(q,evidence))
        evidence[next(iter(evidence))]["clean"]=False
        self.assertFalse(complete_proof(q,evidence))

    def test_all_clean_trees_strictly_impossible(self):
        from audit_soft import independent_domain
        q=dict(版本=1,框=[20,20,4,4],规格={"碎源矿":13},过界带=[
            dict(边=side,向=io,货=item,速=20)
            for side,io,item in (("左","进","源矿"),("右","出","源石粉末")) for _ in range(13)])
        proof={}
        for m,method in topologies(q):
            joint=LeafAllocation(q,sections(q),m,method)
            _,status=solve(joint.m,monotonic()+2,317,1,True)
            self.assertEqual(status,"INFEASIBLE")
            proof[f"{m}/{method}"]=dict(status=status,clean=True)
        self.assertEqual(set(proof),independent_domain(q))
        self.assertTrue(complete_proof(q,proof))
        proof.pop(next(iter(proof)))
        self.assertFalse(complete_proof(q,proof))

    def test_landing_and_transpose(self):
        # The only body pose leaves the wall itself clear, covers all
        # three possible landings and can receive via the top margin.
        counts=[int(c==(0,1,1)) for c in CLASSES]
        args=(4,4,counts,[0]*8,[(0,1,1,3)])
        self.assertIn(free_edge_proof(*args,seconds=1),OK)
        # Force the only x=1..3 body to overlap the entire entrance
        # using a 1x1 reserve in the otherwise available corner.
        args=(4,4,counts,[0]*8,[(0,1,1,3),(1,0,1,1)])
        self.assertIn(free_edge_proof(*args,seconds=1),OK)
        self.assertEqual(free_edge_proof(*args,seconds=1,wall_ports=[("左",1,"源矿",0)]),"INFEASIBLE")
        bottom=(4,4,counts,[0]*8,[(1,3,3,1),(0,2,1,1)])
        self.assertIn(free_edge_proof(*bottom,seconds=1),OK)
        self.assertEqual(free_edge_proof(*bottom,seconds=1,wall_ports=[("下",1,"源矿",3)]),"INFEASIBLE")
        r=dict(level=4,w=11,h=8,specs={},fixture=fixture(tight()),face=[["上","出","源矿",20,1]])
        flip=list(variants(r))[1]
        self.assertEqual((flip["w"],flip["h"],flip["face"]), (8,11,[["左","出","源矿",20,1]]))
        self.assertEqual(list(variants(flip))[1],r)
        self.assertEqual(list(variants(dict(r,fixture=dict(r["fixture"],reserve=[0,0])))),
                         [dict(r,fixture=dict(r["fixture"],reserve=[0,0]))])

    def test_mixed_core_reserve_and_large_bodies(self):
        q=dict(版本=1,框=[10,10,44,24],规格={"砂叶整圈种植":6},
               核心=dict(位置=[10,10],出矿轴="左右",出矿=[],收货=[]),空地=[19,10],
               过界带=[dict(边=s,向=io,货=t,速=20)
                    for s,io,t in (("上","进","砂叶种子"),("下","出","砂叶")) for _ in range(6)])
        for a in (Upper(q,2,6,"A2"),LeafAllocation(q,sections(q),2,"A2")):
            a.m.add(a.layout.cuts[0]==22)
            a.m.add(a.counts[0]["砂叶整圈种植"]==6)
            if isinstance(a,Upper):
                for name,xpos in (("核心",0),("空地",9)):
                    x,y,_,owners=a.fixtures[name]
                    a.m.add(x==xpos)
                    a.m.add(y==0)
                    a.m.add(owners[0]==1)
            solver,st=solve(a.m,monotonic()+3,317,1,True)
            self.assertIn(st,OK)
            self.assertEqual(solver.value(a.body[0]),150)
            child=a.plan(solver)["blocks"][0]
            self.assertIn("核心",child)
            self.assertIn("空地",child)

    def test_unknown_exclusion_is_local_and_cross_topology(self):
        q = tight()
        for method in ("A2", "A1转"):
            for temporary in (False,True):
                parent = dict(q,框=[20,20,16,5])
                local = [dict(q=q,topology="another",status="UNKNOWN")] if temporary else []
                j = LeafAllocation(parent,sections(parent),2,method,local=local)
                j.m.add(j.layout.cuts[0]==12)
                j.m.add(sum(j.shape[0])==2)
                _,st = solve(j.m,monotonic()+2,317,1,True)
                self.assertTrue(st=="INFEASIBLE" if temporary else st in OK,(method,st))

    def test_free_negative_bypasses_both_power_queries(self):
        import regions_u
        q=tight()
        plan=dict(blocks=[q],segments=[sections(q)])
        def ask(q,seg,mode,*args,**kwargs):
            self.assertEqual(mode,"free")
            return None,dict(mode=mode,status="INFEASIBLE")
        with TemporaryDirectory(dir=RUN/"临时") as d, patch("regions_u.search",return_value=([],None)), \
             patch("regions_u.exact",side_effect=ask) as physical, \
             patch("regions_u.strict",return_value=(None,[])) as strict:
            seen,check=regions_u.probe(plan,0,{},monotonic()+3,101,Path(d),[],[])
            self.assertIsNone(seen)
            self.assertEqual(physical.call_count,1)
            self.assertEqual(strict.call_count,1)
            self.assertEqual(check["asked"][-1]["mode"],"free")

    def test_fixture_stems_preserve_real_donor(self):
        import fixture_stems
        record=read(HERE.parent/"按机匀区/复核/借桩原施工.json")
        units,routes=record["candidate"]
        cand=units,[(a,b,item,rate,list(map(tuple,path))) for a,b,item,rate,path in routes]
        folder=RUN/"单测实物/借桩绕封"
        with patch.object(fixture_stems,"seal_around_poles",wraps=fixture_stems.seal_around_poles) as fallback:
            certify_leaf(record["q"],record["seg"],cand,list(map(tuple,record["donors"])),folder)
            self.assertGreater(fallback.call_count,0)
        info=check_map(folder/"sealed.json")[2]
        self.assertEqual((info["machines"],info["donated"]),(5,1))

    def test_empty_leaf_preserves_required_poles(self):
        import regions_u
        q=dict(版本=1,框=[20,20,4,4],规格={},过界带=[])
        with TemporaryDirectory(dir=RUN/"临时") as d, patch("regions_u.search",return_value=([],None)):
            seen=regions_u.attempt(q,[],[],[(21,21)],monotonic()+2,19,Path(d),[],1)
            self.assertTrue(seen)
            self.assertIn((21,21),regions_u.pole_coords(seen))


if __name__=="__main__":
    unittest.main()
