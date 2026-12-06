import unittest
from copy import deepcopy
from modules import Block, SIDES, cp, parent, solve
from master import Master, bands, margin
from cuts import apply, covers
from proofs_closed import earth, loads, port_counts, wall, pack_with_poles, own_proof, edge_proof
from lower import exact_model, pinned_slots
from run import frames
from recheck import admitted, instance

from random import Random


def lane(side, io, item):
    return dict(边=side, 向=io, 货=item, 速=20)


def ore(ref=(8, 8, 6, 4)):
    return dict(
        版本=1,
        框=list(ref),
        规格={"炼蓝铁块": 1},
        过界带=[lane("左", "进", "蓝铁矿"), lane("右", "出", "蓝铁块")],
    )


class SegmentTests(unittest.TestCase):
    def test_staggered_wall_endpoint(self):
        top = lane("右", "出", "钢块")
        p = {
            "叶": {
                "a": dict(框=[0, 0, 3, 6], 过界带=[top] * 3),
                "b": dict(框=[3, 0, 4, 2], 过界带=[]),
                "c": dict(框=[3, 2, 4, 4], 过界带=[]),
            },
            "线路": [["a", "b", "钢块", 2], ["a", "c", "钢块", 1]],
        }
        self.assertEqual(
            bands(p, "a"), [("右", "出", "钢块", 0, 1, 2), ("右", "出", "钢块", 2, 5, 1)]
        )
        self.assertEqual(pinned_slots(bands(p, "a")), {("右", 0), ("右", 1)})
        p = {
            "叶": {
                "a": dict(
                    框=[0, 0, 5, 3],
                    墙口=[dict(边="左", 起=0, 数=1, 矿="蓝铁矿")],
                    过界带=[lane("下", "出", "蓝铁矿")],
                ),
                "b": dict(框=[0, 3, 5, 3], 过界带=[]),
            },
            "线路": [["a", "b", "蓝铁矿", 1]],
        }
        self.assertEqual(bands(p, "a"), [("下", "出", "蓝铁矿", 1, 4, 1)])

    def test_mixed_full_band_permutation(self):
        rows = [lane("左", "进", it) for it in ("钢块", "蓝铁块")]
        rows += [lane("右", "出", it) for it in ("钢块", "蓝铁块")]
        seg = [("左", "进", it, 0, 1, 1) for it in ("钢块", "蓝铁块")]
        self.assertEqual(pinned_slots(seg), {("左", 0), ("左", 1)})
        for slot in (0, 1):
            q = dict(版本=1, 框=[8, 8, 3, 2], 规格={}, 过界带=[dict(rows[0], 格=slot), *rows[1:]])
            b = exact_model(q, seg, False, True)
            self.assertIn(solve(b.m, 1)[1], ("OPTIMAL", "FEASIBLE"))


class ProofTests(unittest.TestCase):
    def test_segment_failure_does_not_imply_face_failure(self):
        # 两股料若共用这条横缝反向穿越会冲突。交换上侧两口就可各自拐出。
        pins = [
            dict(lane("上", "进", "钢块"), 格=0),
            dict(lane("上", "进", "蓝铁块"), 格=1),
            lane("左", "出", "蓝铁块"),
            lane("右", "出", "钢块"),
        ]
        q = dict(版本=1, 框=[8, 8, 2, 1], 规格={}, 过界带=pins)
        self.assertEqual(solve(Block(q, False, True).m, 1)[1], "INFEASIBLE")
        q["过界带"] = [{k: v for k, v in r.items() if k != "格"} for r in pins]
        self.assertIn(solve(Block(q, False, True).m, 1)[1], ("OPTIMAL", "FEASIBLE"))
        self.assertIn(edge_proof(q, 1), ("OPTIMAL", "FEASIBLE"))

    def test_three_physical_models_and_positive(self):
        q = ore()
        self.assertIn(own_proof(q, 2), ("OPTIMAL", "FEASIBLE"))
        for f in (
            lambda p: pack_with_poles(p),
            lambda p: own_proof(p, 2),
            lambda p: edge_proof(p, 1),
        ):
            self.assertEqual(f(ore((8, 8, 3, 3))), "INFEASIBLE")

    def test_cut_scope(self):
        q = ore()
        base = dict(size=[6, 4], specs=q["规格"], walls=[], i=0)
        c = dict(base, level="narrow", earth=earth(q), ports=port_counts(q))
        self.assertTrue(covers(c, q, 0))
        self.assertFalse(covers(c, q, 1))
        c = dict(base, level=3, loads=loads(q))
        self.assertTrue(covers(c, q, 1))
        self.assertTrue(admitted(c, instance(c, q, Random(73))))
        q["过界带"][0]["边"] = "上"
        self.assertFalse(covers(c, q, 1))
        self.assertTrue(covers(dict(base, level=2), q, 1))
        rotated = ore((0, 8, 4, 6))
        self.assertTrue(covers(dict(base, level=1, shapes=[1, 0, 0]), rotated, 1))


class MasterTests(unittest.TestCase):
    def test_no_groups_external_contracts_and_shorter_frames(self):
        for n, method in ((18, "横带"), (24, "A1")):
            p = parent(n, *({18: (20, 19), 24: (21, 24)}[n]))
            a = Master(p, 3 if n == 18 else 4, method)
            s, status = solve(a.m, 4)
            self.assertIn(status, ("OPTIMAL", "FEASIBLE"))
            plan, _ = a.plan(s)
            self.assertEqual(sum(sum(q["规格"].values()) for q in plan["叶"].values()), n)
            self.assertTrue(all(w * h < p["框"][2] * p["框"][3] for w, h in frames(p)))
        self.assertEqual(frames(parent(44, 35, 36)), [(34, 36)])

    def test_false_clause_and_temporary_scope(self):
        a = Master(parent(18, 20, 19), 3, "横带")
        s, st = solve(a.m, 3)
        self.assertIn(st, ("OPTIMAL", "FEASIBLE"))
        plan, _ = a.plan(s)
        q = plan["叶"]["0"]
        c = dict(
            level="temporary", source=a.exact_context(0, s), i=0, size=q["框"][2:], specs=q["规格"]
        )

        # 固定完整旧解；仅与目标模型、父框、编号、切线及流全部相同才被禁。
        def pinned_status(cut):
            b = Master(parent(18, 20, 19), 3, "横带")
            for i, val in enumerate(s.response_proto.solution):
                b.m.add(b.m.get_int_var_from_proto_index(i) == val)
            apply(b, cut)
            return solve(b.m, 1)[1]

        self.assertEqual(pinned_status(c), "INFEASIBLE")
        self.assertIn(
            pinned_status(dict(c, source=dict(c["source"], method="A2"))), ("OPTIMAL", "FEASIBLE")
        )

    def test_foreign_clause_is_active(self):
        a = Master(parent(18, 20, 19), 3, "横带")
        c = dict(level=1, i=0, size=[20, 19], shapes=[1, 0, 0], specs={}, walls=[])
        # 源编号换成场外标记，全部三叶的拒绝只可能来自异块行。
        apply(a, dict(c, i=-1))
        self.assertGreaterEqual(len(a.foreign_clauses), 3)
        self.assertEqual(solve(a.m, 1)[1], "INFEASIBLE")


if __name__ == "__main__":
    unittest.main()
