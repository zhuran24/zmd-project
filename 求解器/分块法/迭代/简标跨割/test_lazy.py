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


    def test_archived_29_by_18(self):
        from split_u import separate
        eighth=RUN.with_name("分块迭代-全区交付")/"四档定稿/44-2"
        turn=read(eighth/"结果.json")["minimum"]["turn"]
        macro=read(eighth/f"轮{turn:04}/一级.json")
        rows=[]
        for i,(q,seg) in enumerate(zip(macro["blocks"],macro["segments"],strict=True)):
            self.assertEqual(q["框"][2:],[29,18])
            self.assertEqual(topologies(q)[0],(4,"A1"))
            plan,rec=separate(q,seg,CutPool(),(),set(),(4,"A1"),317,monotonic()+4,3)
            self.assertIsNotNone(plan)
            self.assertEqual(len(plan["blocks"]),4)
            rows.append(dict(i=i,status=rec["status"],build=rec["build"],seconds=rec["seconds"],
                             cross=plan["cross"],leaves=[p["规格"] for p in plan["blocks"]]))
        output(RUN/"29列对照.json",rows)
