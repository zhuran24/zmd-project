import unittest
from copy import deepcopy
from base import SIDES, RUN, read, verify, problem, validate_contract, solve
from checks import flatten, segment_rows
from regions import slots
from census import ports
from model import Block


def row(frame):
    return dict(
        合同=dict(版本=1, 框=list(frame), 规格={}, 过界带=[]), 半圈拆分={}, 电桩=0
    )


def miniature():
    """10 个空叶，两侧分行错列。同货不同速来回通过各自指定的真实段。"""
    parent = row([0, 0, 12, 12])["合同"]
    regions = [row([0, 0, 6, 12]), row([6, 0, 6, 12])]
    # 只检覆盖/层级投影时可用空线路，带速专例另测。
    inputs = []
    for x, heights in [(0, [2, 2, 2, 3, 3]), (6, [3, 3, 2, 2, 2])]:
        leaves = []
        y = 0
        for h in heights:
            leaves.append(row([x, y, 6, h]))
            y += h
        inputs.append([dict(块=leaves, 线路=[]), []])
    return parent, dict(
        macro=dict(块=regions, 线路=[]),
        children=inputs,
        tickets=[[], []],
        budgets=[5, 5],
        cap=6,
    )


class HierarchyTests(unittest.TestCase):
    def test_cover_and_projection(self):
        p, b = miniature()
        flat, _ = flatten(b, p)
        self.assertEqual(len(flat["块"]), 10)
        for change in (
            "overlap",
            "missing",
            "specs",
            "pole",
            "half",
            "fixture",
            "routing",
        ):
            corrupt = deepcopy(b)
            r = corrupt["children"][0][0]["块"][0]
            if change == "overlap":
                r["合同"]["框"][3] += 1
            if change == "missing":
                corrupt["children"][1][0]["块"].pop()
            if change == "specs":
                r["合同"]["规格"]["碎源矿"] = 1
            if change == "pole":
                corrupt["macro"]["块"][1]["电桩"] = -1
            if change == "half":
                r["半圈拆分"]["砂叶半圈种植"] = 1
            if change == "fixture":
                r["合同"]["空地"] = [0, 0]
            if change == "routing":
                corrupt["macro"]["线路"].append([0, 1, "砂叶", 10, 1])
            with self.subTest(change=change), self.assertRaises(ValueError):
                flatten(corrupt, p)

    def test_staggered_and_fixed(self):
        flat = dict(
            块=[row([0, 5, 5, 6]), row([5, 5, 3, 2]), row([5, 7, 3, 4])],
            线路=[[0, 1, "砂叶", 10, 2], [0, 2, "砂叶", 20, 1]],
        )
        a = segment_rows(flat)[0]
        self.assertEqual(
            [(r["rate"], r["slots"]) for r in a], [(10, [0, 1]), (20, [2, 3, 4, 5])]
        )
        self.assertEqual(slots([0, 0, 5, 6], [0, 6, 5, 4], {(2, 6)})[-1], [0, 1, 3, 4])
        flat["线路"][0][-1] = 3
        with self.assertRaises(ValueError):
            segment_rows(flat)

    def test_rate_cannot_escape_band(self):
        q = dict(
            版本=1,
            框=[8, 8, 4, 2],
            规格={},
            过界带=[
                dict(边=side, 向=io, 货="砂叶", 速=rate)
                for side, io in (("左", "进"), ("右", "出"))
                for rate in (10, 20)
            ],
        )
        validate_contract(q)
        spans = [
            dict(
                side=p["边"],
                io=p["向"],
                item="砂叶",
                rate=p["速"],
                n=1,
                slots=[int(p["速"] == 20)],
            )
            for p in q["过界带"]
        ]
        b = Block(q, False, True)
        ports(b, spans)
        self.assertIn(solve(b.m, 1, 1)[1]["status"], ("OPTIMAL", "FEASIBLE"))
        next(p for p in q["过界带"] if p["速"] == 10)["格"] = 1
        b = Block(q, False, True)
        ports(b, spans)
        self.assertEqual(solve(b.m, 1, 1)[1]["status"], "INFEASIBLE")

    def test_input_face_packing_is_orientation_aware(self):
        from mouths import input_packing

        one = {"电池封装": 1}
        self.assertEqual(input_packing(dict(框=[0, 0, 8, 4], 规格=one)), "INFEASIBLE")
        self.assertIn(
            input_packing(dict(框=[0, 0, 8, 6], 规格=one)), ("OPTIMAL", "FEASIBLE")
        )
        self.assertIn(
            input_packing(dict(框=[0, 0, 6, 8], 规格=one)), ("OPTIMAL", "FEASIBLE")
        )

    def test_missing_balanced_seed_still_obtains_cp_proof(self):
        from regions import Joint, optimize

        model = Joint(row([58, 0, 12, 2])["合同"], 6, 8, "A1")
        witness, rec = optimize(model, 1, 1, 317)
        self.assertIsNone(witness)
        self.assertEqual(rec["fixed"]["status"], "NO_GEOMETRY_SEED")
        self.assertEqual(rec["joint"]["status"], "INFEASIBLE")

    def test_full_case_data(self):
        p = problem(70)
        validate_contract(p)
        self.assertEqual(
            (len(p["规格"]), sum(p["规格"].values()), len(p["墙口"])), (26, 219, 46)
        )
        self.assertEqual(sum(r["数"] for r in p["核心"]["出矿"]), 6)
        self.assertEqual({r["速"] for r in p["核心"]["收货"]}, {3, 4})


class RecordedTests(unittest.TestCase):
    def test_positive_and_corrupt_full_plan(self):
        paths = sorted(RUN.glob("*/*/轮*/层级.json"))
        if not paths:
            self.skipTest("尚无实测整厂分解")
        bundle = read(paths[0])
        flat, _ = flatten(bundle)
        self.assertEqual(flat, read(paths[0].with_name("全厂.json")))
        for change in (
            "wall",
            "core",
            "space",
            "rate",
            "segment",
            "owner",
            "port",
            "spec",
            "half",
        ):
            b = deepcopy(bundle)
            rows = [r for plan, _ in b["children"] for r in plan["块"]]
            if change == "wall":
                next(r for r in rows if r["合同"].get("墙口"))["合同"]["墙口"][0][
                    "起"
                ] += 1
            elif change in ("core", "space"):
                name = "核心" if change == "core" else "空地"
                del next(r for r in rows if name in r["合同"])["合同"][name]
            elif change == "spec":
                r = next(r for r in rows if r["合同"]["规格"])
                r["合同"]["规格"][next(iter(r["合同"]["规格"]))] += 1
            elif change == "half":
                r = next(r for r in rows if any(r["半圈拆分"].values()))
                r["半圈拆分"].clear()
            elif change == "port":
                next(r for r in rows if r["合同"]["过界带"])["合同"]["过界带"].pop()
            else:
                m = next(i for i, rs in enumerate(b["tickets"]) if rs)
                t = b["tickets"][m][0]
                if change == "rate":
                    t[4] += 1
                elif change == "segment":
                    t[5] += 1
                else:
                    b["children"][m][1][0] = 100
            with self.subTest(change=change), self.assertRaises(ValueError):
                flatten(b)


if __name__ == "__main__":
    unittest.main()
