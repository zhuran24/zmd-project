"""十代在真实归档割库和可穷举小合同上的回归。"""
from contextlib import closing
import sqlite3
import json
import unittest
from time import monotonic
from unittest.mock import patch
from common_u import RUN, OK, cases, cp, digest, output, read, sections, solve
from library_soft import CutPool, covers, profile, variants
from split_u import LeafAllocation, leaves, soft_solve, topologies
from upper_u import Upper, project_core


def planter():
    return dict(版本=1, 框=[20,20,9,5], 规格={"砂叶整圈种植":1},
                过界带=[dict(边="上",向="进",货="砂叶种子",速=20),
                        dict(边="下",向="出",货="砂叶",速=20)])


class Lazy(unittest.TestCase):
    def test_tight_120_percent(self):
        q = planter()
        j = LeafAllocation(q, sections(q), 2, "A2")
        j.m.add(j.layout.cuts[0] == 6)
        j.m.add(j.shape[0][1] == 1)
        s, status = solve(j.m, monotonic()+2, 317, 1)
        self.assertIn(status, OK)
        leaf = j.plan(s)["blocks"][0]
        self.assertEqual(leaf["框"][2:], [6,5])
        self.assertEqual(30*100, 120*s.value(j.body[0]))

    def test_separation_including_transposed_only_hit(self):
        q = planter()
        # Every manufacturing child is at most 8 by 5. Only the reflection
        # of the given L3 orientation covers leaves six to eight cells wide.
        guard = dict(level=3, w=5, h=8, fixture=profile(q)["fixture"], specs=q["规格"])
        pool = CutPool([(digest(guard), guard)])
        choice = next(c for c in topologies(q) if c[0]==2 and c[1]=="A2")
        p, rec = leaves(q, sections(q), pool, (), 317, 0, monotonic()+4, choice)
        self.assertIsNone(p)
        self.assertEqual(rec["preloaded"], 0)
        self.assertEqual(rec["status"], "INFEASIBLE")
        self.assertTrue(rec["clean"])
        self.assertEqual(rec["rounds"][0]["violated"], [digest(guard)])
        full = LeafAllocation(q, sections(q), *choice, [guard])
        self.assertEqual(soft_solve(full.m, monotonic()+2, 317, 1)[1], "INFEASIBLE")
        self.assertEqual(rec["installed"], list(pool.rules))
        p, rec = leaves(q, sections(q), [], (), 317, 0, monotonic()+3, choice)
        self.assertIn(rec["status"], OK)
        self.assertTrue(p)
        # Compare the static index against exhaustive enumeration, including
        # both orientations, on every candidate leaf.
        self.assertEqual(pool.violations(p["blocks"]),
                         [(i,digest(guard)) for i,v in enumerate(p["blocks"]) if covers(guard,v)])
        active = {digest(guard)}
        _, again = leaves(q, sections(q), pool, (), 317, 0, monotonic()+3, choice, active)
        self.assertEqual((again["preloaded"], len(again["rounds"])), (1,1))

    def test_real_pool_build(self):
        base = RUN.with_name("分块迭代-软均宽割") / "四档实测"
        guards = {}
        for case in sorted(base.glob("*/永久割.sqlite")):
            with closing(sqlite3.connect(f"file:{case}?mode=ro", uri=True)) as db:
                guards.update((k,json.loads(r)) for k,r in db.execute("SELECT id,rule FROM cuts"))
        self.assertGreater(len(guards), 2000)
        pool = CutPool(guards.items())
        upper = read(base/"44-2/轮0001/一级.json")
        q, seg = upper["blocks"][0], upper["segments"][0]
        choice = topologies(q)[0]
        start = monotonic()
        full = LeafAllocation(q, seg, *choice, guards.values())
        full_time = monotonic()-start
        plan, rec = leaves(q, seg, pool, (), 317, 0, monotonic()+6, choice)
        first = rec["trials"][0]
        stats = dict(guards=len(guards), full_build=full_time, lazy_build=first["build"],
                     preload=first["preloaded"], full_constraints=len(full.m.proto.constraints),
                     parent=q, topology=choice, candidate_status=rec["status"], rounds=first["rounds"])
        output(RUN/"对照建模.json", stats)
        self.assertLess(first["build"], .08, stats)
        self.assertAlmostEqual(first["rounds"][0]["budget"], 1.10, places=5)
        if plan:
            self.assertFalse(any(covers(r,v) for v in plan["blocks"] for r in guards.values()))

    def test_feasible_repair_and_each_fixed_knife(self):
        q = dict(planter(), 框=[20,20,14,5])
        seg, choice = sections(q), (2, "A2")
        # Exclude a one-cell strip in both orientations. Every other knife
        # position must keep precisely its original feasibility with this cut.
        guard = dict(level=3, w=1, h=5, specs={}, fixture=profile(q)["fixture"])
        pool = CutPool([(digest(guard), guard)])
        plan, rec = leaves(q, seg, pool, (), 317, 0, monotonic()+3, choice)
        self.assertIn(rec["status"], OK)
        self.assertTrue(rec["rounds"][0]["violated"])
        self.assertEqual(rec["rounds"][-1]["violated"], [])
        self.assertFalse(any(covers(guard, v) for v in plan["blocks"]))
        for knife in range(1, 14):
            def fixed(*args):
                joint = LeafAllocation(*args)
                joint.m.add(joint.layout.cuts[0] == knife)
                return joint
            full = fixed(q, seg, *choice, [guard])
            expected = soft_solve(full.m, monotonic()+3, 317, 1)[1]
            with patch("split_u.LeafAllocation", side_effect=fixed):
                plan, rec = leaves(q, seg, pool, (), 317, 0, monotonic()+3, choice)
            self.assertEqual(rec["status"], expected, knife)
            if plan:
                self.assertFalse(pool.violations(plan["blocks"]))

    def test_free_unknown_receives_continuous_self_budget(self):
        from regions_u import attempt
        q = planter()
        budgets = {}
        def unresolved(q, seg, mode, end, *args, **kwargs):
            budgets[mode] = end - monotonic()
            return None, dict(mode=mode, status="UNKNOWN")
        with patch("regions_u.search", return_value=([], None)), patch("regions_u.exact", side_effect=unresolved):
            attempt(q, sections(q), [], [], monotonic()+20, 317, RUN/"临时", [], 10)
        self.assertEqual(set(budgets), {"free", "self"})
        self.assertAlmostEqual(budgets["free"], 2, delta=.02)
        self.assertAlmostEqual(budgets["self"], 11, delta=.02)

    def test_delivery_proves_every_impossible_tree(self):
        from schedule import deliver
        from split_u import complete_proof
        from audit_soft import independent_domain
        q = dict(版本=1, 框=[20,20,4,4], 规格={"碎源矿":13}, 过界带=[
            dict(边=side, 向=io, 货=item, 速=20)
            for side,io,item in (("左","进","源矿"),("右","出","源石粉末")) for _ in range(13)])
        seg = sections(q)
        plan, trace, proof = deliver(q, seg, CutPool(), 317, monotonic()+5)
        self.assertIsNone(plan)
        self.assertEqual(set(proof), independent_domain(q))
        self.assertTrue(complete_proof(q, proof))
        cold = {}
        for key, e in proof.items():
            joint = LeafAllocation(q, seg, e["m"], e["method"])
            joint.m.clear_objective()
            _, st = solve(joint.m, monotonic()+2, 1009, 1, True)
            self.assertEqual(st, "INFEASIBLE")
            cold[key] = st
        self.assertFalse(complete_proof(q, dict(list(proof.items())[1:])))
        output(RUN/"单测大区冷核.json", dict(q=q, online=proof, independent=cold))

    def test_followup_topologies(self):
        q = planter()
        choices = topologies(q)
        def ask(*args):
            m, method = args[5]
            return None, dict(m=m, method=method, status="UNKNOWN", clean=True)
        with patch("split_u.separate", side_effect=ask):
            _, rec = leaves(q, sections(q), [], (), 317, 0, monotonic()+2)
        self.assertEqual([(t["m"],t["method"]) for t in rec["trials"]], choices[:3])

    def test_nine_projected_core(self):
        # Observe the actual model at the macro entry point, with the same
        # nine-leaf geometry. Check each forbidden side, owner edge and reserve.
        from upper_u import macro
        q = dict(cases())["丙70x70"]
        with patch("upper_u.project_core", wraps=project_core) as applied:
            macro(q, 9, 34, "A1", [], [], 317, monotonic(), 1)
        a = applied.call_args.args[0]
        X,Y,axis,owners = a.fixtures["核心"]
        sx,sy,*_ = a.fixtures["空地"]
        dx,dy = 2-axis,1+axis
        x,y,u,v = a.g.bounds[4]
        for violation in (X-dx<8, Y-dy<2, X+9+dx>68, Y+9+dy>62, sx<3, sy>62,
                          X<x+dx,Y<y+dy,X+9+dx>u,Y+9+dy>v):
            model = a.m.clone()
            model.add(violation)
            model.add(owners[4] == 1)
            self.assertEqual(soft_solve(model, monotonic()+2, 317, 1)[1], "INFEASIBLE")

    def test_l3_static_transpose(self):
        q = planter()
        p = profile(q)
        r = dict(level=3, w=5, h=9, fixture=p["fixture"], specs=p["specs"])
        self.assertTrue(covers(r,q))
        self.assertEqual(list(variants(r))[1]["w"], 9)
