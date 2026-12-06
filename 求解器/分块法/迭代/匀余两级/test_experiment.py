import unittest
from copy import deepcopy
from shared import RUN, read
from audit_run import audit_plan, verify_survey
from allocation_a import capacity, cp
from linear import integer
from screen import screen


class Regression(unittest.TestCase):
    def test_fixed_dimension(self):
        for w, h, n in [(15, 6, 3), (15, 10, 5), (15, 12, 6), (18, 10, 6)]:
            with self.subTest(w=w, h=h):
                self.assertLess(capacity(w, h)[1], n)
                self.assertLess(capacity(h, w)[1], n)

    def test_integer_bounds(self):
        m = cp.CpModel()
        x = m.new_int_var(-5, 9, "x")
        m.add(x >= 3)
        m.maximize(x)
        sol, rec = integer(m, 0.5)
        self.assertEqual(sol.value(x), 9)

    def test_wall_contact(self):
        q = dict(
            框=[0, 0, 6, 6],
            规格={"炼钢块": 3},
            墙口=[dict(边="左", 起=0, 数=2, 矿="蓝铁矿")],
        )
        t = screen(q)
        self.assertEqual(t["status"], "INFEASIBLE")
        self.assertLess(t["seconds"], 0.5)

    def test_input_and_output_axis(self):
        bad = screen(dict(框=[20, 20, 8, 4], 规格={"电池封装": 1}))
        self.assertEqual(bad["status"], "INFEASIBLE")
        for w, h in ((8, 7), (7, 8)):
            with self.subTest(w=w, h=h):
                good = screen(dict(框=[20, 20, w, h], 规格={"电池封装": 1}))
                self.assertIn(good["status"], ("OPTIMAL", "FEASIBLE"))

    def test_false_core_segment(self):
        from core_leaf import sample, straight

        q, seg = sample(15, 15, "上下")
        bad = deepcopy(seg)
        next(r for r in bad if r["io"] == "出")["slots"] = [0]
        with self.assertRaises(ValueError):
            straight(q, bad, RUN / "核心单测反例")

    def test_archived_factory(self):
        ds = sorted((RUN / "正式").glob("cap*/首轮/层级.json"))
        self.assertEqual(len(ds), 3)
        for p in ds:
            b = read(p)
            audit_plan(b)
            verify_survey(p.parent)
        for case in (
            "覆盖",
            "墙口",
            "核心",
            "空地",
            "规格",
            "半圈",
            "边段",
            "货速",
            "协调格",
        ):
            b = deepcopy(read(ds[0]))
            rows = [r for sub, _ in b["children"] for r in sub["块"]]
            if case == "覆盖":
                rows[0]["合同"]["框"][3] += 1
            if case == "墙口":
                next(r["合同"]["墙口"] for r in rows if r["合同"].get("墙口"))[0][
                    "起"
                ] += 1
            if case in ("核心", "空地"):
                del next(r["合同"] for r in rows if case in r["合同"])[case]
            if case == "规格":
                q = next(r["合同"] for r in rows if r["合同"]["规格"])
                q["规格"][next(iter(q["规格"]))] += 1
            if case == "半圈":
                next(r for r in rows if sum(r["半圈拆分"].values()))["半圈拆分"].clear()
            if case in ("边段", "货速", "协调格"):
                ticket = next(ts[0] for ts in b["tickets"] if ts)
                ticket[{"边段": 5, "货速": 4, "协调格": 7}[case]] += 100
            with self.subTest(case=case), self.assertRaises(ValueError):
                audit_plan(b)


if __name__ == "__main__":
    unittest.main()
