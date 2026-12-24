"""从同一个大区抽出的形状与出矿条件。只检查装箱，不假定具体配方。"""

from __future__ import annotations
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import json
import unittest
from 重写 import bare_table, cuts, packing, upper, spec
from 重写.accept import safe_tmpdir


def example(height=37):
    w = 9
    y0 = 70 - height if height == 37 else 10
    walls = (
        [{"边": "下", "起": x, "矿": "蓝铁矿"} for x in (10, 13, 16)] if height == 37 else []
    )
    shapes = (
        {"砂叶整圈种植": 4, "研致密源石": 4}
        if height == 37
        else {"炼蓝铁块": 6, "研致密源石": 1}
    )
    return {
        "根框": [70, 70],
        "框": [10, y0, w, height],
        "墙口": walls,
        "空地": [],
        "规格": shapes,
        "成品箱": [],
        "墙口配额": {"蓝铁矿": len(walls), "源矿": 0},
        "核心": {
            "左上": [10, y0 + 6],
            "取货轴": "上下",
            "出矿": [{"矿": "蓝铁矿", "数": 6}],
            "收货": [],
        },
        "供电": {"mode": "relaxed_ignore"},
        "边界规则": {"direct_mode": "both"},
        "过界带": [],
    }


class Projections(unittest.TestCase):
    def test_wall_front_gap_needs_active_mines_but_no_recipe_identity(self):
        from 重写.tests.test_replay import block
        walls = [{"边":"左", "起":t, "矿":"蓝铁矿"} for t in (10,13,16)]
        ends = [("下","出","蓝铁块",20)] * 3 + [
            ("上","进","蓝铁粉末",20), ("上","进","蓝铁粉末",20),
            ("上","进","砂叶粉末",20), ("右","出","致密蓝铁粉末",20)]
        q = block(8, 9, {"炼蓝铁块":3,"研致密蓝铁":1}, ends, x=0, walls=walls)
        spec.validate_subblock_contract(q)
        self.assertEqual(bare_table.check_arith_l1_plus_infeasible(q),
                         (True, "wall_front_gap"))
        r = cuts.wall_front_rule(q)
        self.assertTrue(cuts.cold_reverify_rule(r, timeout_s=1))
        lib = cuts.CutLibrary()
        cuts.record_l1_plus_failure(lib, q, monotonic()+1, 0, "test", "wall_front_gap")
        self.assertTrue(lib.violated_by(q))
        other = dict(q, 规格={"碎源矿":3,"研致密蓝铁":1},
                     墙口=[dict(w, 矿="源矿") for w in walls],
                     过界带=[dict(p, 货="源石粉末") if p["货"]=="蓝铁块" else p
                             for p in q["过界带"]])
        self.assertTrue(lib.violated_by(other))
        incoming = dict(q["过界带"][0], id=66, 货="蓝铁矿", 向="进")
        idle = dict(q, 墙口配额={"蓝铁矿":2,"源矿":0}, 过界带=q["过界带"] + [incoming])
        self.assertFalse(lib.violated_by(idle))

    def test_strip_capacity_counts_movable_facilities_without_choosing_a_position(self):
        # 整厂第一个 20 台大区。行容量 36×3，核、空地、机身至少占 27+12+48+24。
        q = example()
        q.update(框=[0,0,12,36], 空地=[[2,0,6,6]],
                 墙口=[{"边":"左", "起":i} for i in range(0,36,3)],
                 规格={"碎源矿":16,"研致密源石":4})
        for pos in ([3,7], [2,23]):
            q["核心"]["左上"] = pos
            self.assertEqual(bare_table.check_arith_l1_plus_infeasible(q, free_facilities=True),
                             (True, "rigid_strip_capacity"))
        q["规格"]["碎源矿"] -= 1
        # 容量刚好相等不能推无解。
        self.assertFalse(bare_table.check_arith_l1_plus_infeasible(q, free_facilities=True)[0])
        q["规格"]["碎源矿"] += 1
        q["墙口"].pop()
        self.assertFalse(bare_table.check_arith_l1_plus_infeasible(q, free_facilities=True)[0])

    def test_confirmed_packing_without_landings_survives_the_refinement_deadline(self):
        q = example(19)
        del q["核心"]
        q["框"] = [10, 10, 5, 5]
        q["规格"] = {"炼蓝铁块": 2}
        self.assertEqual(packing.solve(packing.from_contract(q), (2, 0, 0, 0, 0), 1),
                         "INFEASIBLE")
        lib = cuts.CutLibrary()
        records = lib.record_packing(q, deadline=monotonic(), confirmed=True)
        self.assertEqual([r["kind"] for r in records], ["L1"])
        self.assertTrue(cuts.cold_reverify_rule(records[0], timeout_s=1))

    def test_unrelated_small_bodies_and_names_do_not_matter(self):
        q = example()
        grid = packing.from_contract(q)
        self.assertEqual(grid.landings(6, 3), (6, 3))
        for pt, expected in [
            ((0, 4, 4, 6, 2), "INFEASIBLE"),
            ((0, 4, 4, 6, 1), "FEASIBLE"),
            ((0, 4, 4, 5, 3), "FEASIBLE"),
            ((0, 3, 4, 6, 3), "FEASIBLE"),
            ((0, 4, 3, 6, 3), "FEASIBLE"),
        ]:
            self.assertEqual(packing.solve(grid, pt, 2), expected)
        result = packing.reduce_failure(grid, (2, 4, 4, 6, 3), monotonic() + 2)
        self.assertIn((0, 4, 4, 6, 2), result)
        self.assertTrue(all(packing.solve(grid, t, 1) == "INFEASIBLE" for t in result))

    def test_two_incomparable_reasons_survive(self):
        grid = packing.from_contract(example(19))
        values = packing.reduce_failure(grid, (6, 0, 1, 6, 0), monotonic() + 2)
        self.assertEqual(set(values), {(5, 0, 1, 6, 0), (6, 0, 1, 3, 0)})

    def test_unconfirmed_removal_never_yields_a_rule(self):
        g = packing.from_contract(example())
        self.assertEqual(packing.reduce_failure(g, (0, 4, 4, 6, 3), monotonic() - 1), [])
        self.assertEqual(packing.reduce_failure(g, (0, 4, 3, 6, 3), monotonic() + 1), [])

    def test_rule_storage_and_translated_match(self):
        q = example()
        with TemporaryDirectory(dir=safe_tmpdir()) as d:
            dest = Path(d) / "cuts.jsonl"
            lib = cuts.CutLibrary(jsonl_path=dest)
            entries = lib.record_packing(q, deadline=monotonic() + 3)
            self.assertTrue(entries)
            rule = entries[0]
            self.assertEqual(rule["kind"], "L1_plus")
            self.assertTrue(cuts.cold_reverify_rule(rule, timeout_s=1))
            self.assertTrue(lib.violated_by(q))
            translated = example()
            translated["框"][0] += 3
            for w in translated["墙口"]:
                w["起"] += 3
            translated["核心"]["左上"][0] += 3
            translated["规格"] = {"荞花整圈种植": 4, "研致密蓝铁": 4, "碎源矿": 1}
            self.assertTrue(lib.violated_by(translated))
            translated["核心"]["取货轴"] = "左右"
            self.assertFalse(lib.violated_by(translated))
            other = cuts.CutLibrary()
            self.assertGreater(other.import_external_cuts(dest, force=True)["imported"], 0)
            self.assertTrue(other.violated_by(q))
            q["墙口配额"] = {"蓝铁矿": 1, "源矿": 0}
            self.assertFalse(other.violated_by(q))
            for item in dest.read_text().splitlines():
                cuts.validate_external_cut_record(json.loads(item))
            self.assertTrue(lib.export_antichain_records())
            self.assertTrue(
                upper.FreeRectPartitioner(spec.make_problem("219"), m=8).install_cut_variant(
                    rule
                )
            )
