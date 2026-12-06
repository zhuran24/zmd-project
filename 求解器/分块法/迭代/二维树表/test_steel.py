from collections import Counter
from pathlib import Path
import unittest

from steel import pool_dir, row_queries, selections
from leaf import edge


class SteelPoolTest(unittest.TestCase):
    def test_seed_contracts_conserve_steel_and_throughput(self):
        for n in (18, 24):
            rows = list(row_queries(n, [18, 19], [6, 7]))
            self.assertEqual(len(rows), n * 4 // 6)
            for remaining, q in rows:
                self.assertEqual(sum(q["规格"].values()), 6)
                self.assertEqual(
                    Counter((r["边"], r["向"], r["货"], r["速"]) for r in q["过界带"]),
                    Counter({
                        ("上", "进", "砂叶粉末", 20): remaining,
                        ("下", "出", "砂叶粉末", 20): remaining - 1,
                        ("左", "进", "蓝铁矿", 20): 2,
                        ("右", "出", "钢块", 20): 1,
                    }),
                )

    def test_pool_key_keeps_dimensions_side_rate_and_base_edge(self):
        _, q = next(row_queries(18, [18], [6]))
        root = Path("根")
        x, y, w, h = q["框"]
        fixed = dict(q, 过界带=[dict(r, 格=i) for i, r in enumerate(q["过界带"])])
        self.assertEqual(pool_dir(root, q), pool_dir(root, fixed))
        self.assertEqual(pool_dir(root, q), pool_dir(root, dict(q, 框=[x + 1, y, w, h])))
        changed = [
            dict(q, 框=[x, y, w, h + 1]),
            dict(q, 框=[0, y, w, h]),
            dict(q, 过界带=[dict(q["过界带"][0], 速=10), *q["过界带"][1:]]),
            dict(q, 过界带=[dict(q["过界带"][0], 边="右"), *q["过界带"][1:]]),
        ]
        self.assertTrue(all(pool_dir(root, q) != pool_dir(root, s) for s in changed))

    def test_selections_match_absolute_slot_and_neighbour(self):
        def lane(side, io):
            return dict(边=side, 向=io, 货="砂叶粉末", 速=20)

        def candidate(k, slot):
            spec = plan["叶"][k]
            r = spec["过界带"][0]
            return k + str(slot), {
                "实际格位": [dict(r, 格=slot, 位置=edge(spec["框"], r["边"], slot))]
            }

        plan = dict(
            叶={
                "A": dict(框=[24, 24, 12, 6], 过界带=[lane("下", "出")]),
                "B": dict(框=[27, 30, 9, 6], 过界带=[lane("上", "进")]),
                "C": dict(框=[24, 30, 3, 6], 过界带=[]),
            },
            线路=[["A", "B", "砂叶粉末", 1]],
        )
        options = {
            "A": [candidate("A", 1), candidate("A", 5), candidate("A", 8)],
            "B": [candidate("B", 2), candidate("B", 8)],
            "C": [("C", {"实际格位": []})],
        }
        result = [{k: r for k, (r, _) in selected.items()} for selected in selections(plan, options)]
        self.assertEqual(result, [{"A": "A5", "B": "B2", "C": "C"}])


if __name__ == "__main__":
    unittest.main()
