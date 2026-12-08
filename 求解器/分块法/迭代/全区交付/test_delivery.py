"""真实封口、零底线回退、拓扑证明域和数据流回归。"""
import ast
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import TestCase, mock

from common_u import HERE, RUN, OK, cases, count, read, sections, solve
from balance import empty_cells
from fast_positive import candidate, search
from physical_u import exact, certify_leaf
from split_u import (LeafAllocation, base_count, complete_proof, fixtures, leaf_kind,
                     leaves, topologies, tree_for)
from audit_unshackled import check_map


def question(frame, amount, inputs=None):
    inputs = amount if inputs is None else inputs
    return dict(版本=1, 框=frame, 规格={"碎源矿":amount}, 过界带=[
        dict(边=side,向=io,货=item,速=20)
        for n,side,io,item in ((inputs,"左","进","源矿"), (amount,"右","出","源石粉末"))
        for _ in range(n)])


class Delivery(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=RUN/"临时")
        self.addCleanup(self.temp.cleanup)
        self.dest = Path(self.temp.name)

    def verify(self,q,seg,name,cand,donors=()):
        self.assertIsNotNone(cand)
        certify_leaf(q,seg,cand,donors,self.dest/name)
        info=check_map(self.dest/name/"sealed.json")[2]
        from shutil import copytree
        copytree(self.dest/name, RUN/"单测实物"/self._testMethodName/name,dirs_exist_ok=True)
        return info

    def test_mixed_reserve_both_engines(self):
        q = question([15,16,14,10],1)
        q["空地"] = [15,16]
        self.assertEqual(leaf_kind(q),"制造")
        seg = sections(q)
        for seed in (73,109,317):
            found,_ = search(q,seg,[],monotonic()+3,seed,False)
            if found:
                break
        self.assertTrue(found)
        self.assertEqual(self.verify(q,seg,"摆块",candidate(q,found[0]))["machines"],1)
        cand,rec = exact(q,seg,"self",monotonic()+9,73)
        self.assertIn(rec["status"], OK)
        self.assertEqual(self.verify(q,seg,"精确块",cand)["machines"],1)

        p = question([15,16,24,10],3)
        p["空地"] = q["空地"]
        j = LeafAllocation(p,sections(p),2,"A2")
        j.m.add(j.counts[0]["碎源矿"] == 1)
        s,st = solve(j.m,monotonic()+3,73,1,True)
        self.assertIn(st, OK)
        child = j.plan(s)["blocks"][0]
        self.assertEqual((child["空地"],leaf_kind(child)),(q["空地"],"制造"))

    def test_core_delivery_and_fallback(self):
        p = question([15,20,36,13],5,4)
        for row in p["过界带"]:
            if row["向"]=="进":
                row["边"]="右"
        p["核心"] = dict(位置=[17,22],出矿轴="左右",出矿=[dict(矿="源矿",数=1,边="右")],收货=[])
        real = __import__("split_u").healthy_solve
        def fallback(model, end, seed, workers, first):
            if solve_calls.call_count <= 2:
                return None, "UNKNOWN"
            return real(model,end,seed,workers,first)
        # A temporary exclusion for another topology must survive both failed
        # positive floors. Its feasible zero-floor plan is still deliverable.
        local = [dict(topology="A1转",knives=[])]
        with mock.patch("split_u.healthy_solve",side_effect=fallback) as solve_calls:
            plan,r = leaves(p,sections(p),[],local,73,0,monotonic()+6,
                            choice=(3,"A1"))
        self.assertIn(r["relaxed"],OK)
        self.assertFalse(r["clean_floor_zero"])
        self.assertEqual(plan["floor"],0)
        i = next(i for i,q in enumerate(plan["blocks"]) if "核心" in q)
        q,seg = plan["blocks"][i],plan["segments"][i]
        cand,rec = exact(q,seg,"self",monotonic()+12,73)
        self.assertIn(rec["status"],OK)
        self.verify(q,seg,"核心",cand)

    def test_core_twelve_real_ports(self):
        from common_u import demand_rows
        core = dict(dict(cases())["丙70x70"]["核心"], 位置=[22,22],出矿轴="左右")
        pins = [dict(边=side,向="出",货=item,速=20,格=t)
                for i,t in enumerate((3,6,9))
                for side,item in (("左","源矿"),("右","源石粉末" if i==0 else "源矿"))]
        for j,(item,rate) in enumerate(demand_rows(core["收货"])):
            pins.append(dict(边="上" if j<3 else "下",向="进",货=item,速=rate,格=(3,6,9)[j%3]))
        q = dict(版本=1,框=[20,20,19,13],规格={"碎源矿":1},过界带=pins,核心=core)
        cand,rec = exact(q,sections(q),"self",monotonic()+12,73)
        self.assertIn(rec["status"],OK)
        self.verify(q,sections(q),"全端口",cand)
        self.assertEqual(len(read(self.dest/"全端口/见证.json")["实际格位"]),12)

    def test_mirrors_and_all_topology_proofs(self):
        p = question([20,20,4,4],13)
        def independent(tree):
            if tree is None:
                return {None}
            axis,left,right = tree
            return {(axis,a,b) for l,r in product(independent(left),independent(right))
                    for a,b in ((l,r),(r,l))}
        evidence = {}
        for m,method in topologies(p):
            j = LeafAllocation(p,sections(p),m,method)
            _,st = solve(j.m,monotonic()+2,73,1,True)
            self.assertEqual(st,"INFEASIBLE")
            evidence[f"{m}/{method}"] = dict(m=m,method=method,status=st,clean_floor_zero=True)
        for m in {c[0] for c in topologies(p)}:
            for method in ("A1","A2","A1转","A2转"):
                actual = {tree_for(n,t) for n,t in topologies(p) if n==m and t.partition("flip")[0]==method}
                self.assertEqual(actual,independent(tree_for(m,method)))
        self.assertTrue(complete_proof(p,evidence))
        flip = next(k for k in evidence if "flip" in k)
        for status in ("FEASIBLE","UNKNOWN"):
            self.assertFalse(complete_proof(p,evidence | {flip:dict(evidence[flip],status=status)}))
        self.assertFalse(complete_proof(p,evidence | {flip:dict(evidence[flip],local=1)}))
        del evidence[flip]
        self.assertFalse(complete_proof(p,evidence))

    def test_132_body_proposal(self):
        from common_u import body_area, labels, SIDES
        archive=RUN.with_name("分块迭代-逐区合拢")/"正式四档/44-2/轮0047"
        p=read(archive/"一级.json")
        split=read(archive/"区0/内01/分法.json")
        self.assertEqual(max(body_area(q) for q in split["blocks"]),132)
        for floor in (0,1):
            j=LeafAllocation(p["blocks"][0],p["segments"][0],len(split["blocks"]),split["topology"])
            if floor:
                j.select(floor)
            for i,q in enumerate(split["blocks"]):
                x,y,w,h=q["框"]
                for v,n in zip(j.g.bounds[i],(x-j.ox,y-j.oy,x+w-j.ox,y+h-j.oy)):
                    j.m.add(v==n)
                for k,z in j.counts[i].items():
                    j.m.add(z==q["规格"].get(k,0))
                pins=labels(q)
                for (tag,d,io),vs in j.ports[i].items():
                    j.m.add(sum(vs)==pins[SIDES[d],io,*tag])
            _,st=solve(j.m,monotonic()+3,73,1,True)
            self.assertIn(st,OK)

    def test_fixture_stems(self):
        import fixture_stems
        r = read(HERE.parent/"按机匀区/复核/借桩原施工.json")
        units, routes = r["candidate"]
        cand = units,[(a,b,t,rate,list(map(tuple,path))) for a,b,t,rate,path in routes]
        with mock.patch.object(fixture_stems,"seal_around_poles",wraps=fixture_stems.seal_around_poles) as fallback:
            info = self.verify(r["q"],r["seg"],"借桩",cand,list(map(tuple,r["donors"])))
        self.assertGreater(fallback.call_count,0)
        self.assertEqual((info["machines"],info["donated"]),(5,1))

    def test_same_batch_translation_with_reserve(self):
        from common_u import output
        from witnesses import Witnesses
        from macro_cache import MacroCache
        from physical_u import assemble_real
        p=question([15,16,16,24],4)
        p["空地"]=[15,16]
        outer=sections(p)
        joint=LeafAllocation(p,outer,2,"A1")
        joint.m.add(joint.layout.cuts[0]==12)
        joint.m.add(joint.counts[0]["碎源矿"]==2)
        joint.m.add(joint.cross==0)
        solver,status=solve(joint.m,monotonic()+3,73,1,True)
        self.assertIn(status,OK)
        plan=joint.plan(solver)
        source=self.dest/"原区"
        cache=Witnesses(self.dest)
        self.addCleanup(cache.db.close)
        known=[]
        dx,dy=7,5
        def shift(q):
            x,y,w,h=q["框"]
            moved=dict(q,框=[x+dx,y+dy,w,h])
            if "空地" in q:
                sx,sy=q["空地"]
                moved["空地"]=[sx+dx,sy+dy]
            return moved
        for i,(q,seg) in enumerate(zip(plan["blocks"],plan["segments"],strict=True)):
            cand,rec=exact(q,seg,"self",monotonic()+6,317+i)
            self.assertIn(rec["status"],OK)
            dest=source/f"叶{i}"
            seen=certify_leaf(q,seg,cand,[],dest)
            cache.save(q,seg,cand,seen,dest)
            known.append(seen)
            other=self.dest/f"平移叶{i}"
            moved,hit=cache.fetch(shift(q),seg,[],[],other)
            self.assertEqual(hit["status"],"relative")
            self.assertEqual(check_map(other/"sealed.json")[2]["machines"],2)
        assemble_real(p,plan["blocks"],known,source/"对口/大区")
        output(source/"分法.json",plan)
        output(source/"定稿叶.json",known)
        macros=MacroCache()
        state=dict(joined=True,path=str(source.relative_to(RUN)))
        macros.save(p,outer,state)
        target=self.dest/"平移区"
        moved,mode=macros.fetch(shift(p),outer,target)
        self.assertEqual((mode,moved["delta"]),("平移",[dx,dy]))
        self.assertEqual(check_map(target/"对口/大区/封口.json")[2]["machines"],4)
        bad=dict(shift(p),空地=[p["空地"][0]+dx+1,p["空地"][1]+dy])
        self.assertIsNone(macros.lookup(bad,outer))

    def test_delivery_build_timeout_cannot_publish_cut(self):
        from schedule import deliver
        from multiprocessing import active_children
        from time import sleep
        q=question([15,16,24,10],4)
        before={p.pid for p in active_children()}
        def delayed(*args,**kwargs):
            sleep(4)
            raise AssertionError("父进程应已回收超时工作进程")
        start=monotonic()
        with mock.patch("schedule.leaves",side_effect=delayed):
            plan,_,evidence=deliver(q,sections(q),[],317,start+.30,8,True)
        self.assertLess(monotonic()-start,1)
        self.assertIsNone(plan)
        self.assertFalse(complete_proof(q,evidence))
        self.assertEqual({p.pid for p in active_children()},before)

    def test_free_upper_and_balance(self):
        import inspect
        from upper_u import macro
        self.assertNotIn("keep",inspect.signature(macro).parameters)
        self.assertFalse((HERE/"archive_seed.py").exists())
        for name in ("upper_u","macro_cache","schedule"):
            tree = ast.parse((HERE/(name+".py")).read_text())
            self.assertFalse(any(isinstance(n,ast.Name) and n.id=="keep" or
                                 isinstance(n,ast.ImportFrom) and n.module=="archive_seed"
                                 for n in ast.walk(tree)))
        p = dict(cases())["丙70x70"]
        self.assertEqual(empty_cells(p),1226)
