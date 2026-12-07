"""实物阳性、设施、直送与物理反例回归。历史图只在本模块和独立审核使用。"""

from collections import Counter
from pathlib import Path
from tempfile import mkdtemp
from time import monotonic
import unittest

from macro_common import (
    BASE,
    RUN,
    OK,
    SIDES,
    read,
    output,
    sections,
    solve,
    cases,
    rect_cells,
    edge,
    step,
    validate_contract,
)
from macro_solver import Domain, Units, route, run_block
from unit_model import separate, projection, geometry_certificate
from relax_macro import Packing, signature, bare
from upper_macro import Upper
from join_macro import pinned, align
from truth_samples import truth_samples


class MacroTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = RUN / "单测"
        folder.mkdir(parents=True, exist_ok=True)
        cls.dest = Path(mkdtemp(dir=folder, prefix="验-"))

    def test_unknown_screen_calls_lower(self):
        import experiment
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        p = dict(cases())["甲3-17x17"]
        proposal = ({"cross": 0, "blocks": [p], "segments": [[]]}, [], {})

        class Finished(Exception):
            pass

        with TemporaryDirectory(dir=self.dest) as d, patch.object(
            experiment, "RUN", Path(d)
        ), patch.object(
            experiment, "propose", side_effect=[proposal, Finished]
        ), patch.object(
            experiment, "screen", return_value=("UNKNOWN", None, 0.01)
        ), patch.object(
            experiment,
            "run_block",
            return_value=(None, None, dict(stop="单位UNKNOWN", turns=1, posed=False)),
        ) as lower:
            with self.assertRaises(Finished):
                experiment.run("18-2", "测试", 3)
            self.assertEqual(lower.call_count, 1)

    def proposal_fixture(self):
        q = dict(
            版本=1,
            框=[20, 20, 8, 7],
            规格={"炼蓝铁块": 1},
            过界带=[
                dict(边="左", 向="进", 货="蓝铁矿", 速=20),
                dict(边="右", 向="出", 货="蓝铁块", 速=20, 格=3),
            ],
        )
        return q, dict(poses=[("炼蓝铁块", 25, 22, 1)], poles=[(20, 20)], axis=None)

    def test_direct_proposal_score(self):
        q, g = self.proposal_fixture()
        good = Domain(q, sections(q)).proposal(317, 0, warm=g)
        bad = Domain(q, sections(q), False).proposal(317, 0, warm=g)
        self.assertEqual(good["stats"]["direct_pairs"], 1)
        self.assertEqual(good["stats"]["missing"], 0)
        self.assertGreater(bad["stats"]["missing"], 0)
        self.assertEqual(good["stats"]["direct_distance"], 0)
        q["过界带"][1]["格"] = 0
        wrong = Domain(q, sections(q)).proposal(317, 0, warm=g)["stats"]
        self.assertEqual(wrong["direct_pairs"], 0)
        self.assertGreater(wrong["missing"], 0)

    def test_poles_are_proposed(self):
        q, g = self.proposal_fixture()
        dom = Domain(q, sections(q))
        self.assertEqual(dom.proposal(317, 0, warm=g)["stats"]["unpowered"], 0)
        self.assertEqual(
            dom.proposal(317, 0, warm=dict(g, poles=[]))["stats"]["unpowered"], 1
        )
        trial = dom.proposal(317, 0.15)
        self.assertTrue(trial["poles"])
        self.assertEqual(trial["stats"]["unpowered"], 0)
        self.assertEqual(trial["stats"]["overlap"], 0)

    def test_native_region_pressure(self):
        q = dict(
            版本=1,
            框=[20, 20, 4, 2],
            规格={},
            过界带=[
                dict(边="左", 向="进", 货="源矿", 速=20),
                dict(边="右", 向="出", 货="源矿", 速=20),
            ],
        )
        dom = Domain(q, sections(q))
        g = dict(poses=[], poles=[(21, 20)], axis=None)
        free, groups = projection(dom, g)
        cut = geometry_certificate(free, groups, {(20, 20), (20, 21)})
        self.assertEqual(
            dom.proposal(73, 0, g, [cut])["stats"]["cut_excess"],
            cut["deficit"] - cut["capacity"],
        )
        self.assertEqual(dom.proposal(73, 0, g)["stats"]["cut_excess"], 0)
        self.assertEqual(dom.proposal(73, 0, g, [g])["stats"]["blocked"], 1)

    def check_fixed(self, q, seg, g, name, seconds=8):
        dest = self.dest / name
        validate_contract(q)
        dom = Domain(q, seg)
        u = Units(dom, known=g)
        s, st = solve(u.m, monotonic() + seconds)
        self.assertIn(st, OK)
        picked = u.result(s)
        self.assertFalse(separate(dom, picked, monotonic() + 2))
        output(dest / "合同.json", dict(q=q, segments=seg))
        output(dest / "单位.json", picked)
        seen, rec = route(dom, picked, monotonic() + seconds, 317, 1, dest)
        output(dest / "计时.json", rec)
        self.assertTrue(seen, rec)
        return seen, rec

    def test_44_positive_columns(self):
        results = []
        for i, (q, seg, g) in enumerate(truth_samples()):
            seen, r = self.check_fixed(q, seg, g, f"真图{i}")
            from macro_common import SIZES3, pose_rect

            c = signature(q, seg)
            relaxation = Packing(c)
            x, y, w, h = q["框"]
            book = Domain(q, seg).book
            rects = [pose_rect(book, p) for p in g["poses"]]
            rects.sort(
                key=lambda a: (
                    next(
                        i
                        for i, shape in enumerate(SIZES3)
                        if a[2:] in (shape, shape[::-1])
                    ),
                    a[0],
                    a[1],
                )
            )
            for (a, b, u, v, _), (X, Y, W, H) in zip(relaxation.rects, rects):
                for expr in (a == X - x, b == Y - y, u == W, v == H):
                    relaxation.m.add(expr)
            poles = sorted(g["poles"])
            for j, (a, b, u, v, on) in enumerate(
                z for z in relaxation.rects if z[-1] is not None
            ):
                relaxation.m.add(on == int(j < len(poles)))
                if j < len(poles):
                    relaxation.m.add(a == poles[j][0] - x)
                    relaxation.m.add(b == poles[j][1] - y)
            self.assertIn(solve(relaxation.m, monotonic() + 5)[1], OK)
            quick = Packing(dict(c, one_witness=True))
            for (a, b, u, v, _), (X, Y, W, H) in zip(quick.rects, rects):
                for expr in (a == X - x, b == Y - y, u == W, v == H):
                    quick.m.add(expr)
            (witness,) = [z for z in quick.rects if z[-1] is not None]
            X, Y, W, H = rects[0]
            px, py = next(
                (i, j)
                for i, j in poles
                if X - 6 <= i <= X + W + 4 and Y - 6 <= j <= Y + H + 4
            )
            quick.m.add(witness[0] == px - x)
            quick.m.add(witness[1] == py - y)
            self.assertIn(solve(quick.m, monotonic() + 5)[1], OK)
            open_q = dict(
                q,
                过界带=[
                    {k: v for k, v in pin.items() if k != "格"} for pin in q["过界带"]
                ],
            )
            _, free_r = self.check_fixed(open_q, sections(open_q), g, f"真图自由段{i}")
            self.assertLess(free_r["seconds"] + free_r["seal_seconds"], 1)
            results.append(
                dict(
                    machines=len(g["poses"]),
                    free_slots=free_r["seconds"] + free_r["seal_seconds"],
                    **r,
                )
            )
        output(self.dest / "真图计时.json", results)
        self.assertEqual(sum(r["machines"] for r in results), 44)
        self.assertTrue(
            all(r["seconds"] + r["seal_seconds"] < 1 for r in results), results
        )

    def test_real_facilities(self):
        q = read(BASE / "下层/例题/设施.json")
        doc = read(BASE / "下层/数据/设施.json")["施工清单"]
        poses = []
        poles = []
        axis = None
        for u in doc["施工"]:
            kind = u["种类"]
            x, y = u["位置"]
            if kind[0] == "协议核心":
                axis = kind[1]
            if kind[0] == "供电桩":
                poles.append([x, y])
            if kind[0] in ("制造", "协议储存箱"):
                k = (
                    "箱0"
                    if kind[0] == "协议储存箱"
                    else u["名"].split("/")[-1].split(".")[0]
                )
                poses.append((k, x, y, SIDES.index(kind[-1])))
        from unittest.mock import patch
        import os

        with patch.dict(os.environ, MACRO_ROUTE_SEARCH="corridor"):
            self.check_fixed(
                q, sections(q), dict(poses=poses, poles=poles, axis=axis), "设施", 25
            )

    def test_free_facilities(self):
        from unittest.mock import patch
        import os

        q = read(BASE / "下层/例题/设施.json")
        with patch.dict(os.environ, MACRO_ROUTE_SEARCH="corridor"):
            seen, g, rec = run_block(
                q, sections(q), monotonic() + 25, 317, 1, self.dest / "全设施自由"
            )
        self.assertTrue(seen, rec)
        self.assertEqual(len(g["poses"]), 2)
        self.assertIn(g["axis"], ("上下", "左右"))

    def test_new_units_lower_wall_and_direct(self):
        # The only allowed exit is at the body's right edge under the selected placement.
        q = dict(
            版本=1,
            框=[24, 63, 6, 7],
            规格={"炼蓝铁块": 1},
            墙口=[dict(边="下", 起=2, 数=1, 矿="蓝铁矿")],
            过界带=[dict(边="右", 向="出", 货="蓝铁块", 速=20)],
        )
        validate_contract(q)
        seg = sections(q)
        seg[0].update(slots=[2, 3], peer=1)
        dom = Domain(q, seg)
        u = Units(dom)
        candidates = [
            v for (k, x, y, d), v in u.poses.items() if x == 27 and d == 1 and y == 64
        ]
        u.m.add_exactly_one(candidates)
        s, st = solve(u.m, monotonic() + 5)
        self.assertIn(st, OK)
        g = u.result(s)
        seen, r = self.check_fixed(q, seg, g, "下墙直送")
        self.assertTrue(any(len(z["路径"]) == 2 for z in seen["线路"]))

    def test_half_speed_pairs(self):
        q = read(BASE / "下层/测试/半圈砂叶.json")
        validate_contract(q)
        dest = self.dest / "双半口"
        seg = sections(q)
        seen, g, rec = run_block(q, seg, monotonic() + 25, 391, 1, dest)
        self.assertTrue(seen, rec)
        half = [r for r in seen["线路"] if "双口@" in r["从"]]
        self.assertEqual([r["速"] for r in half], [10, 10])
        self.assertTrue(any(r["速"] == 10 and "半载采种" in r["到"] for r in half))

    def test_catalogue_contracts(self):
        from macro_common import SPECS
        from unittest.mock import patch
        import os

        verified = set()
        with patch.dict(os.environ, MACRO_ROUTE_SEARCH="corridor"):
            for f in sorted((BASE / "下层/独立考/题目").glob("规格*.json")):
                q = read(f)
                validate_contract(q)
                with self.subTest(spec=f.stem):
                    # All single-unit catalog fixtures get the same centre neighbourhood.
                    # Orientation, pole, chosen mouths, and transport remain solver decisions.
                    seg = sections(q)
                    dom = Domain(q, seg)
                    x, y, w, h = q["框"]
                    seeds = [
                        (k, x + w // 2 - 2, y + h // 2 - 2, d)
                        for k in dom.book
                        for d in range(4)
                    ]
                    stage = Units(dom, seeds, near=True)
                    solver, status = solve(stage.m, monotonic() + 2)
                    seen = None
                    if status in OK:
                        seen, rec = route(
                            dom,
                            stage.result(solver),
                            monotonic() + 4,
                            317,
                            1,
                            self.dest / f.stem / "中心邻域",
                        )
                    if not seen:
                        seen, g, rec = run_block(
                            q,
                            seg,
                            monotonic() + 20,
                            317,
                            1,
                            self.dest / f.stem / "搜索",
                        )
                    self.assertTrue(seen, rec)
                    verified.update(q["规格"])
        self.assertEqual(verified, set(SPECS))

    def test_unused_core_face_rejects_bridge(self):
        from macro_solver import Segmented

        q = dict(
            版本=1,
            框=[15, 15, 15, 15],
            规格={},
            过界带=[],
            核心=dict(位置=[18, 18], 出矿轴="上下", 出矿=[], 收货=[]),
        )
        b = Segmented(Domain(q, []), dict(poses=[], poles=[], axis="上下"))
        b.m.add(b.bridge[19, 17] == 1)
        self.assertEqual(solve(b.m, monotonic() + 2)[1], "INFEASIBLE")

    def test_core_all_faces(self):
        q = dict(
            版本=1,
            框=[24, 24, 15, 15],
            规格={},
            核心=dict(
                位置=[27, 27],
                出矿轴="左右",
                出矿=[dict(矿="源矿", 数=6)],
                收货=[dict(货="高容谷地电池", 速=4, 数=14)],
            ),
            过界带=[],
        )
        for s in SIDES:
            for t in ((1, 4, 7) if s in "左右" else range(1, 8)):
                q["过界带"].append(
                    dict(
                        边=s,
                        格=t + 3,
                        向="出" if s in "左右" else "进",
                        货="源矿" if s in "左右" else "高容谷地电池",
                        速=20 if s in "左右" else 4,
                    )
                )
        self.check_fixed(
            q, sections(q), dict(poses=[], poles=[], axis="左右"), "核心全口"
        )

    def test_shared_power_and_rejected_pole(self):
        q = read(BASE / "下层/例题/设施.json")
        dom = Domain(q, sections(q))
        g = dict(
            poses=[("炼蓝铁块", 22, 35, 1), ("箱0", 28, 36, 1)],
            poles=[(26, 38)],
            axis="上下",
        )
        from unittest.mock import patch
        import os

        with patch.dict(os.environ, MACRO_ROUTE_SEARCH="corridor"):
            seen, r = self.check_fixed(q, sections(q), g, "一桩供两件", 18)
        self.assertEqual(seen["静态检查"]["有电设备数"], 2)
        g["poles"] = []
        self.assertEqual(solve(Units(dom, known=g).m, monotonic() + 3)[1], "INFEASIBLE")

    def test_segment_restriction_and_upper_mix(self):
        # A homogeneous quantity must land on the correct neighbour even with a staggered cut.
        q = dict(
            版本=1,
            框=[20, 20, 4, 3],
            规格={},
            过界带=[
                dict(边="左", 向="进", 货="源矿", 速=20),
                dict(边="右", 向="出", 货="源矿", 速=20),
            ],
        )
        seg = sections(q)
        seg[0].update(peer=1, slots=[0])
        seg[1].update(peer=2, slots=[2])
        self.check_fixed(q, seg, dict(poses=[], poles=[], axis=None), "错列")
        parent = dict(cases())["丙70x70"]
        a = Upper(parent, 6, 40, "A1")
        owners = a.fixtures["核心"][3]
        for i in a.rows:
            a.m.add(sum(a.counts[i].values()) >= 1).only_enforce_if(owners[i])
        # Test model feasibility by its regular fixed-cut pilot, no previous inventory.
        for v, n in zip(a.layout.cuts, a.layout.sample(317, True)):
            a.m.add(v == n)
        s, st = solve(a.m, monotonic() + 15, 317, 1, first=True)
        self.assertIn(st, OK)
        plan = a.plan(s)
        from audit_macro import check_balance

        check_balance(plan, parent)
        self.assertTrue(all(q["规格"] for q in plan["blocks"]))
        self.assertEqual(sum("空地" in q for q in plan["blocks"]), 1)

    def test_physical_proof_and_feedback(self):
        p = dict(版本=1, 框=[20, 20, 3, 3], 规格={"炼钢块": 1}, 过界带=[])
        c = bare(signature(p, []))
        self.assertEqual(solve(Packing(c).m, monotonic() + 3)[1], "INFEASIBLE")
        # Partial anonymous precheck on an unbalanced synthetic fixture is tested only at packing level.
        self.assertNotIn("炼钢块", str(c))
        a = Upper(dict(cases())["甲3-17x17"], 2, 12, "A2", [c])
        self.assertFalse(a.m.validate())


if __name__ == "__main__":
    unittest.main()
