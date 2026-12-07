"""覆盖归档中没有的预表、底线切换及真实平移复验分支。"""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from time import monotonic
from common_u import RUN, sections, read
from split_u import base_count, topology, leaves
from pretable import blocked, table
from screens import CLASSES, free_edge_proof
from physical_u import certify_leaf, exact
from witnesses import Witnesses, keys


class PretableTests(unittest.TestCase):
    def test_mixed_transition(self):
        for n in range(1, 41):
            p = {"规格": {"a": n}}
            plain = max(2, (n + 5) // 6)
            self.assertEqual(base_count(p), plain)
            self.assertEqual(
                base_count(dict(p, 核心={})),
                max(plain, 1 + (n + 3) // 6 if n > 2 else 0),
            )
            self.assertEqual(base_count(dict(p, 空地=[1, 1])), plain + 1)
            for turn in range(16):
                self.assertEqual(
                    topology(p, turn)[0], plain + (n >= 12 and turn % 4 == 3)
                )
        self.assertEqual(len(table()), 83)
        for shape in ((1, 1, 0), (0, 1, 1), (1, 1, 1)):
            row = table()[shape]
            for status, name in ((True, "impossible"), (False, "feasible")):
                for w, h in row[name]:
                    self.assertEqual(blocked(shape, w, h), status)
                    self.assertEqual(blocked(shape, h, w), status)

    def test_zero_floor_still_bounds_slack(self):
        from types import SimpleNamespace
        from split_u import LeafAllocation
        from common_u import cp, solve

        for slack, expected in ((-1, "INFEASIBLE"), (0, "OPTIMAL"), (1, "OPTIMAL")):
            a = object.__new__(LeafAllocation)
            a.m = cp.CpModel()
            a.layout = SimpleNamespace(w=10, h=10)
            a.floor = a.m.new_int_var(0, 0, "floor")
            a.enforce_net_floor(100, slack, True)
            self.assertEqual(solve(a.m, monotonic() + 1, workers=1)[1], expected)

    def test_floor_fallback(self):
        q = dict(版本=1, 框=[10, 10, 20, 20], 规格={}, 过界带=[])
        with patch("split_u.healthy_solve", return_value=(None, "UNKNOWN")), patch(
            "split_u.solve"
        ) as retry:
            _, r = leaves(q, [], [], [], 317, 0, monotonic() + 4)
            self.assertIsNone(r["relaxed"])
            retry.assert_not_called()

        def relaxed(model, *args, **kwargs):
            return None, "INFEASIBLE"

        with patch("split_u.healthy_solve", return_value=(None, "INFEASIBLE")), patch(
            "split_u.solve", side_effect=relaxed
        ) as retry:
            _, r = leaves(q, [], [], [], 317, 0, monotonic() + 4)
            self.assertEqual((r["quick"], r["relaxed"]), ("INFEASIBLE", "INFEASIBLE"))
            self.assertEqual(retry.call_count, 1)

    def test_translation_and_required_donors(self):
        q = dict(
            版本=1,
            框=[20, 20, 5, 3],
            规格={},
            过界带=[
                dict(边=s, 向=io, 货="蓝铁矿", 速=20)
                for s, io in (("左", "进"), ("右", "出"))
            ],
        )
        seg = sections(q)
        cand, _ = exact(q, seg, "self", monotonic() + 4, 7)
        self.assertIsNotNone(cand)
        with TemporaryDirectory(dir=RUN / "临时") as tmp:
            root = Path(tmp)
            store = Witnesses(root)
            seen = certify_leaf(q, seg, cand, [], root / "原")
            store.save(q, seg, cand, seen, root / "原")
            hit, rec = store.fetch(q, seg, [], [], root / "同位")
            self.assertEqual(rec["status"], "exact")
            self.assertEqual(hit, read(root / "原/见证.json"))
            shifted = dict(q, 框=[25, 22, 5, 3], 过界带=list(reversed(q["过界带"])))
            translated, trace = store.fetch(shifted, seg, [], [], root / "异位")
            self.assertEqual(trace["status"], "relative")
            self.assertEqual(translated["静态检查"]["模拟步数"], 0)
            self.assertTrue((root / "异位/sealed.json").is_file())
            self.assertEqual(
                store.fetch(q, seg, [], [(21, 20)], root / "需要内桩"), (None, None)
            )
            narrower = deepcopy(seg)
            narrower[0]["slots"] = [0]
            self.assertNotEqual(keys(q, seg)[1], keys(q, narrower)[1])
            self.assertIsNone(keys(dict(q, 空地=[20, 20]), seg)[1])
            # Exercise lookup eligibility in isolation using a marked dependency.
            with store.db:
                store.db.execute(
                    "UPDATE witnesses SET used='[[19, 19]]', relative=NULL"
                )
            self.assertEqual(store.fetch(q, seg, [], [], root / "无供方"), (None, None))
            self.assertEqual(
                store.fetch(q, seg, [(19, 19)], [], root / "有供方")[1]["status"],
                "exact",
            )
            store.db.close()


def load_tests(loader, tests, pattern):
    # Reuse the archived regression cases with this directory's solver modules.
    from importlib.util import spec_from_file_location, module_from_spec
    from common_u import ITER

    spec = spec_from_file_location(
        "archived_ablation_tests", ITER / "消融宽割/test_ablation.py"
    )
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    tests.addTests(loader.loadTestsFromTestCase(module.AblationTests))
    return tests


if __name__ == "__main__":
    unittest.main()
