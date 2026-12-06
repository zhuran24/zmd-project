"""覆盖独立验收、可提升的假设割、线性内层与装箱补检。"""

import unittest
from collections import Counter
from copy import deepcopy
from ortools.sat.python import cp_model as cp

from allocation import Allocation
from data import problem, SPECS, loads
from experiment import core, cut_core, solve, SUCCESS
from geometry import Arithmetic, Features, fixture_capacity
from layout import Layout
from verify import verify, packing, shared_possible


class UpperTest(unittest.TestCase):
    def test_models_at_same_coordinates(self):
        for topology in ["A1", "A2"]:
            p = problem(36)
            layout = Layout(p, 10, topology)
            coords = layout.sample(317, True)
            for dynamic in [True, False]:
                model = Allocation(layout, 6, None if dynamic else coords)
                if dynamic:
                    for cut, value in zip(layout.cuts, coords):
                        model.m.add(cut == value)
                else:
                    self.assertTrue(
                        all(c.has_linear() or c.has_bool_or() for c in model.m.proto.constraints)
                    )
                solver, st, _ = solve(model.m, 4)
                self.assertIn(st, SUCCESS)
                result = verify(p, model.decode(solver), 6, 10)
                self.assertEqual(sum(result["含桩"].values()), 10)

    def test_full_geometry_linear_and_features(self):
        p = problem(70)
        layout = Layout(p, 38, "A1")
        cuts = layout.sample(317, True)
        model = Allocation(layout, 8, cuts)
        self.assertTrue(all(c.has_linear() or c.has_bool_or() for c in model.m.proto.constraints))
        self.assertEqual(len(model.counts[0]), 26)
        self.assertEqual(len(model.half[0]), 2)
        self.assertEqual(
            sum(model.g.get(("wall", i, s)) for i in model.rows for s in ("下", "左")), 46
        )

    def test_physical_segment(self):
        for w in (29, 70):
            for topo in ("A1", "A2"):
                layout = Layout(problem(w), 10 if w == 29 else 38, topo)
                for seed in range(5):
                    cuts = layout.sample(seed, False)
                    features = Features(layout, cp.CpModel(), cuts)
                    W, H = layout.w, layout.h
                    occupied = {(0, t) for s in layout.wall_starts["左"] for t in range(s, s + 3)}
                    occupied.update(
                        (t, H - 1) for s in layout.wall_starts["下"] for t in range(s, s + 3)
                    )
                    for i, j, ax in layout.seams:
                        a, b = features.bounds[i], features.bounds[j]
                        t = a[2 + ax]
                        rg = range(max(a[1 - ax], b[1 - ax]), min(a[3 - ax], b[3 - ax]))
                        n = sum(
                            all(((v, q) if ax == 0 else (q, v)) not in occupied for v in (t - 1, t))
                            for q in rg
                        )
                        self.assertEqual(features.get(("seam", i, j, ax)), n)

    def test_fixture_union(self):
        for line, rects in [
            (9, [(0, 2, 9), (9, 4, 6)]),
            (10, [(0, 2, 9), (10, 4, 6)]),
            (18, [(0, 2, 9), (10, 4, 6)]),
            (4, [(0, 2, 9), (9, 4, 6)]),
        ]:
            for linear in [True, False]:
                ar = Arithmetic(cp.CpModel(), linear)
                objects = []
                for x, y, s in rects:
                    X, Y = ar.var(x, x), ar.var(y, y)
                    objects.append((X, Y, s))
                cap = fixture_capacity(ar, (line, 1, 11), 0, objects, 10)
                solver, status, _ = solve(ar.m, 1)
                self.assertIn(status, SUCCESS)
                expected = sum(
                    not any(x <= line <= x + s and y <= t < y + s for x, y, s in rects)
                    for t in range(1, 11)
                )
                self.assertEqual(solver.value(cap), expected)

    def test_validation_mutations(self):
        p = problem(32)
        layout = Layout(p, 10, "A1")
        alloc = Allocation(layout, 6, layout.sample(0, True))
        solver, st, _ = solve(alloc.m, 3)
        self.assertIn(st, SUCCESS)
        plan = alloc.decode(solver)
        for defect in ["tile", "wall", "spec", "pole", "seam", "speed", "half", "outer"]:
            q = deepcopy(plan)
            blocks = q["块"]
            if defect == "tile":
                blocks[0]["合同"]["框"][2] += 1
            elif defect == "wall":
                next(b for b in blocks if "墙口" in b["合同"])["合同"]["墙口"][0]["起"] += 1
            elif defect == "spec":
                next(b for b in blocks if b["合同"]["规格"])["合同"]["规格"].clear()
            elif defect == "pole":
                next(b for b in blocks if b["电桩"])["电桩"] = 0
            elif defect == "seam":
                q["线路"][0][-1] += 1
            elif defect == "speed":
                q["线路"][0][-2] = 10
            elif defect == "half":
                blocks[0]["半圈拆分"]["炼钢块"] = 1
            else:
                b = next(
                    b
                    for b in blocks
                    if any(r["货"] == "钢块" and r["边"] == "右" for r in b["合同"]["过界带"])
                )
                next(r for r in b["合同"]["过界带"] if r["货"] == "钢块" and r["边"] == "右")[
                    "边"
                ] = "上"
            with self.subTest(defect=defect), self.assertRaises(ValueError):
                verify(p, q, 6, 10)

    def test_core_and_half(self):
        p = problem(70)
        bal = Counter()
        for name, n in p["规格"].items():
            for tag in loads(SPECS[name]["出货"]):
                bal[tag] += n
            for tag in loads(SPECS[name]["进货"]):
                bal[tag] -= n
        half = {k: bal[SPECS[k]["配方"], 20] for k in p["规格"] if "半圈种植" in k}
        orig = dict(p, 核心=dict(p["核心"], 出矿轴="左右"))
        plan = dict(块=[dict(合同=orig, 半圈拆分=half, 电桩=28)], 线路=[])
        verify(p, plan, 219, 1, 0.01)
        for which in ("axis", "overlap", "sink", "split", "ore"):
            q = deepcopy(plan)
            leaf = q["块"][0]
            obj = leaf["合同"]["核心"]
            if which == "axis":
                obj["位置"][0] = 0
            elif which == "overlap":
                leaf["合同"]["空地"] = obj["位置"]
            elif which == "sink":
                obj["收货"][0]["数"] -= 1
            elif which == "split":
                k = next(iter(half))
                leaf["半圈拆分"][k] = 1 - half[k]
            else:
                leaf["合同"]["墙口"][0]["矿"] = "源矿"
            with self.subTest(which=which), self.assertRaises(ValueError):
                verify(p, q, 219, 1, 0.01)

    def test_empty_core(self):
        import time

        layout = Layout(problem(70), 36, "A1")
        cuts = layout.sample(317, True)
        inner = Allocation(layout, 6, cuts, True)
        s, st, _ = solve(inner.m, 1)
        self.assertEqual(st, cp.INFEASIBLE)
        facts, proof = core(inner, s, time.monotonic() + 1, True, cuts)
        self.assertEqual(facts, [])
        self.assertTrue(proof["minimal"])
        cut_core(layout, Features(layout, layout.model), inner, facts)
        self.assertEqual(solve(layout.model, 1)[1], cp.INFEASIBLE)

    def test_proof_lifting(self):
        # Two adjacent cuts move together. An area upper bound must exclude
        # smaller areas as well, but leave an independently feasible partition.
        p = problem(32)
        layout = Layout(p, 10, "A1")
        counts = layout.sample(317, True)
        inner = Allocation(layout, 6, counts, True)
        x, y, u, v = inner.g.bounds[0]
        bound = (u - x) * (v - y)
        cut_core(layout, Features(layout, layout.model), inner, [(("area", 0), "le")])
        for delta in [-3, 0, 3]:
            values = list(counts)
            values[layout.leaves[0][3]] += delta
            m = layout.model.clone()
            for var, value in zip(layout.cuts, values):
                m.add(var == value)
            self.assertEqual(solve(m, 1)[1] in SUCCESS, (v - y + delta) * (u - x) > bound)

    def test_seam_capacity_rejects_balanced_roundtrip(self):
        # Both child contracts and the central ledger balance tag by tag.
        # Only the physical joint capacity rules out the extra round trip.
        p = problem(36)
        layout = Layout(p, 10, "A1")
        alloc = Allocation(layout, 6, layout.sample(0, True))
        s, st, _ = solve(alloc.m, 3)
        self.assertIn(st, SUCCESS)
        plan = alloc.decode(s)
        a, b, item, q, _ = plan["线路"][0]
        x, y, w, h = plan["块"][a]["合同"]["框"]
        X, Y, W, H = plan["块"][b]["合同"]["框"]
        sa = "右" if x + w == X else "左" if X + W == x else "下" if y + h == Y else "上"
        sb = {"上": "下", "下": "上", "右": "左", "左": "右"}[sa]
        for src, dst in [(a, b), (b, a)]:
            plan["线路"].append([src, dst, item, q, 71])
        for i, side in [(a, sa), (b, sb)]:
            for d in ("出", "进"):
                plan["块"][i]["合同"]["过界带"].extend(
                    dict(边=side, 向=d, 货=item, 速=q) for _ in range(71)
                )
        with self.assertRaisesRegex(ValueError, "接缝超容"):
            verify(p, plan, 6, 10)

    def test_actual_core_excludes_other_infeasible_geometry(self):
        import time

        p = problem(32)
        layout = Layout(p, 10, "A1")
        cuts = layout.sample(318, False)
        inner = Allocation(layout, 6, cuts)
        s, st, _ = solve(inner.m, 3)
        self.assertEqual(st, cp.INFEASIBLE)
        facts, proof = core(inner, s, time.monotonic() + 4, True, cuts)
        self.assertTrue(facts)
        cut_core(layout, Features(layout, layout.model), inner, facts)
        # Change exactly one legal cut. Check the CP cut really rejects a
        # different tiling and independently solve that tiling's full allocation.
        for pos in range(len(cuts)):
            for delta in (-3, 3):
                other = list(cuts)
                other[pos] += delta
                base = Layout(p, 10, "A1")
                for var, v in zip(base.cuts, other):
                    base.model.add(var == v)
                if solve(base.model, 1)[1] not in SUCCESS:
                    continue
                rejected = layout.model.clone()
                for var, v in zip(layout.cuts, other):
                    rejected.add(var == v)
                if solve(rejected, 1)[1] == cp.INFEASIBLE:
                    alt = Allocation(base, 6, other)
                    self.assertEqual(solve(alt.m, 3)[1], cp.INFEASIBLE)
                    return
        self.fail("没有找到被同一非空核排除的第二份覆盖")

    def test_pack_poles_and_matching(self):
        self.assertEqual(packing(3, 3, (1, 0, 0), 1, 0.3), ("摆出", "证无解"))
        self.assertEqual(packing(5, 3, (1, 0, 0), 1, 0.3), ("摆出", "摆出"))
        g = Counter({("上", "进", "矿", 20): 2, ("右", "出", "矿", 20): 2})
        self.assertTrue(shared_possible(g, 4, 4, 1))
        self.assertFalse(shared_possible(g, 4, 4, 2))
        g = Counter({("上", "进", "矿", 20): 3, ("下", "出", "矿", 20): 3})
        self.assertTrue(shared_possible(g, 4, 1, 3))
        self.assertFalse(shared_possible(g, 4, 2, 1))


if __name__ == "__main__":
    unittest.main()
