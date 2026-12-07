import unittest
from time import monotonic
from common_u import RUN, read, cp
from wiring import own, transit, strict
from library import covers, face
from screens import fixture, quick, free_pack


class AblationTests(unittest.TestCase):
    def test_ablated_axis(self):
        q = dict(框=[1, 1, 2, 9], 规格={"炼钢块": 1}, 过界带=[])
        st, (rule, _) = quick(q, 1)
        self.assertEqual(st, "INFEASIBLE")
        self.assertIsNone(rule["h"])
        self.assertTrue(covers(rule, dict(q, 框=[48, 20, 20, 2])))
        self.assertFalse(covers(rule, dict(q, 框=[1, 1, 3, 3])))

    def test_own_projection(self):
        examples = read(RUN / "门槛正例.json")
        used = 0
        for q in sorted(examples, key=lambda q: q["框"][2] * q["框"][3]):
            if (
                sum(q["规格"].values()) < 2
                or not transit(q)
                or any("半圈种植" in k for k in q["规格"])
            ):
                continue
            # Delete an actual producer/consumer and leave its contacts available as stubs.
            spec = dict(q["规格"])
            k = next(iter(spec))
            spec[k] -= 1
            p = dict(q, 规格={k: n for k, n in spec.items() if n})
            self.assertIn(own(p, 2), ("OPTIMAL", "FEASIBLE"))
            self.assertIn(own(q, 3), ("OPTIMAL", "FEASIBLE"))
            used += 1
            if used == 4:
                break
        self.assertEqual(used, 4)

    def test_role_transfer(self):
        q = dict(框=[0, 0, 6, 10], 规格={"炼钢块": 2}, 过界带=[])
        from screens import roles

        rule = dict(
            level=2,
            w=6,
            h=10,
            fixture=fixture(q),
            roles=roles(q),
            double=False,
            loads=[1, 0, 0, 0, 0, 0, 0, 0],
        )
        t = dict(
            q,
            框=[27, 8, 10, 6],
            规格={"碎源矿": 3},
            过界带=[dict(边="左", 向="进", 货="源矿", 速=20)],
        )
        self.assertTrue(covers(rule, t))
        self.assertFalse(covers(rule, dict(t, 规格=dict(t["规格"], 砂叶半圈种植=1))))
        rule = dict(level=3, w=6, h=10, fixture=fixture(q), specs=q["规格"])
        self.assertFalse(covers(rule, dict(q, 框=t["框"])))
        self.assertTrue(covers(rule, dict(q, 框=[7, 8, 6, 10], 规格={"炼钢块": 3})))

    def test_l3_physical_control(self):
        from contracts import loads
        from common_u import SPECS, sections
        from audit_unshackled import cold

        key = next(
            k
            for k, v in SPECS.items()
            if len(loads(v["进货"])) == len(loads(v["出货"])) == 1
        )
        spec = SPECS[key]
        pins = [
            dict(边=s, 向=io, 货=t, 速=rate)
            for s, io, kind in (("上", "进", "进货"), ("下", "出", "出货"))
            for t, rate in loads(spec[kind])
        ]
        bypass = next(
            t
            for v in SPECS.values()
            for t, r in loads(v["进货"])
            if r == 20 and t not in {p["货"] for p in pins}
        )
        pins.extend(
            dict(边=s, 向=io, 货=bypass, 速=20)
            for s, io in (("左", "进"), ("右", "出"))
        )
        q = dict(版本=1, 框=[10, 10, 3, 3], 规格={key: 1}, 过界带=pins)
        rule, record = strict(q, sections(q), 317)
        self.assertEqual(rule["level"], 3)
        self.assertEqual(record[-1]["status"], "INFEASIBLE")
        self.assertTrue(covers(rule, dict(q, 框=[25, 25, 3, 3], 规格={key: 2})))
        self.assertFalse(any(covers(rule, z) for z in read(RUN / "门槛正例.json")))
        self.assertEqual(
            [cold(dict(q=q, segments=sections(q)), out, 5) for out in (True, False)],
            ["INFEASIBLE"] * 2,
        )

    def test_fixed_macro_projection(self):
        from types import SimpleNamespace
        from library import literal
        from upper_u import fixed_pack_terms

        # A translated 9-cell-tall strip holding two intact left-wall ore mouths.
        q = dict(
            框=[0, 6, 8, 9],
            规格={"炼钢块": 3},
            过界带=[],
            墙口=[dict(边="左", 起=0, 数=2, 矿="蓝铁矿")],
        )
        rule = dict(level=1, w=12, h=None, shapes=[2, 0, 0], fixture=fixture(q))
        for offsets, want in (([6, 9], True), ([7, 10], False)):
            a = SimpleNamespace(
                m=cp.CpModel(),
                literals={},
                fixtures={},
                ores={(0, "左"): {"蓝铁矿": 2}},
                g=SimpleNamespace(bounds=[(0, 6, 8, 15)]),
                shape=[[3, 0, 0]],
                layout=SimpleNamespace(wall_starts={"左": offsets, "下": []}),
            )
            flags = [literal(a, *t) for t in fixed_pack_terms(a, 0, rule)]
            self.assertEqual(all(flags), want)

    def test_squeeze_unnamed_belts(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from common_u import assemble
        from squeeze_verified import squeeze

        with TemporaryDirectory(dir=RUN / "临时") as tmp:
            root = Path(tmp)
            old = root / "起图"
            old.mkdir()
            pins = [
                dict(边=s, 向=io, 货="蓝铁矿", 速=20)
                for s, io in (("左", "进"), ("右", "出"))
            ]
            q = dict(版本=1, 框=[20, 20, 9, 4], 规格={}, 过界带=pins)
            seen = dict(
                施工清单=dict(
                    版本=1,
                    开局=[],
                    施工=[
                        dict(种类=["传送带", "左", "右"], 位置=[x, 21])
                        for x in range(20, 29)
                    ],
                ),
                实际格位=[
                    dict(p, 格=1, 线=i, 名=f"界{i}", 位置=[x, 21])
                    for i, (p, x) in enumerate(zip(pins, (20, 28)))
                ],
            )
            accepted = assemble.join(q, [q], [seen], old)
            dest = root / "缩一列"
            new, witness = squeeze(q, accepted, old, dest)
            self.assertEqual(new["框"], [20, 20, 8, 4])
            self.assertEqual(len(witness["施工清单"]["施工"]), 8)
            self.assertTrue((dest / "封口.json").is_file())

    def test_anonymous_port_one_axis(self):
        from common_u import SHAPE, SPECS

        key = next(k for k in SPECS if SHAPE[k] == 2)
        q = dict(版本=1, 框=[2, 2, 14, 4], 规格={key: 1}, 过界带=[])
        self.assertIn(quick(q, 1)[0], ("FEASIBLE", "OPTIMAL"))
        st, (r, evidence) = quick(q, 2)
        self.assertEqual(st, "INFEASIBLE")
        self.assertIsNone(r["w"])
        self.assertEqual(r["loads"], [0] * 8)
        self.assertTrue(covers(r, dict(q, 框=[20, 20, 4, 42])))
        self.assertFalse(covers(r, dict(q, 框=[20, 20, 14, 5])))
