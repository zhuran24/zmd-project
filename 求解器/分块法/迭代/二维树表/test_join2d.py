from pathlib import Path
import sys
from time import monotonic
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "挤"))
from join2d import join_candidate, pair_alternatives, shared_slots, transport_cycles
from fit import good_segments, pin_rows
from leaf import edge
from plans import rebuild


def inputs(frames, flows):
    width = max(x + w for x, _, w, _ in frames.values())
    height = max(y + h for _, y, _, h in frames.values())
    return rebuild(
        dict(
            父=dict(框=[0, 0, width, height], 过界带=[]),
            叶={k: dict(框=f, 规格={}) for k, f in frames.items()},
            线路=flows,
        )
    )


def witness(q, rows, through=False):
    ports = [
        dict(row, 位置=list(edge(q["框"], row["边"], row["格"])), 名=f"P{i}")
        for i, row in enumerate(rows)
    ]
    links = []
    if through:
        src, dst = sorted(ports, key=lambda row: row["向"] == "出")
        assert src["向"] == "进" and dst["向"] == "出", ports
        links.append(dict(从=src["名"], 到=dst["名"], 货=src["货"]))
    return dict(实际格位=ports, 线路=links)


class JoinTests(unittest.TestCase):
    def setUp(self):
        self.p = inputs(
            dict(A=[0, 0, 4, 5], B=[4, 0, 4, 2], C=[4, 2, 4, 3]),
            [["A", "B", "甲料", 1], ["A", "C", "甲料", 1], ["C", "A", "乙料", 1]],
        )
        self.qs = self.p["叶"]
        self.free = {
            k: witness(q, [dict(row, 格=slot) for row, slot in zip(q["过界带"], slots)])
            for k, q, slots in (
                ("A", self.qs["A"], (1, 3, 4)),
                ("B", self.qs["B"], (0,)),
                ("C", self.qs["C"], (0, 1)),
            )
        }

    def test_shared_slots_keep_real_t_junction(self):
        staged = shared_slots(self.p, {k: [s] for k, s in self.free.items()}, (2, 2))
        chosen = {k: witness(q, q["过界带"]) for k, q in staged.items()}
        self.assertTrue(all(good_segments(self.p, k, s) for k, s in chosen.items()))
        for k, s in chosen.items():
            for neighbor, port in pin_rows(self.p, k, s):
                matching = [
                    row for nb, row in pin_rows(self.p, neighbor, chosen[neighbor])
                    if nb == k and row["货"] == port["货"]
                ]
                self.assertEqual(len(matching), 1)
                self.assertNotEqual(matching[0]["向"], port["向"])
                self.assertEqual(matching[0]["位置"][1], port["位置"][1])

    def test_seals_after_neighbor_pins(self):
        fetched = []

        def fetch(k, q, sections, seed):
            fetched.append((k, sections, seed))
            if all("格" in row for row in q["过界带"]):
                return {"状态": "摆出"}, witness(q, q["过界带"])
            return {"状态": "没结论"}, None

        directory = object()
        with patch("join2d.seal") as formal:
            chosen, notes = join_candidate(self.p, directory, fetch, self.free, monotonic() + 5)
        self.assertEqual(set(chosen), set(self.qs))
        self.assertTrue(fetched)
        formal.assert_called_once_with(directory, self.p, chosen)
        self.assertEqual(notes[-1]["状态"], "正式零步通过")

    def test_cycle_of_two_reciprocal_lanes(self):
        p = inputs(
            dict(A=[0, 0, 4, 3], B=[4, 0, 4, 3]),
            [["A", "B", "甲料", 1], ["B", "A", "甲料", 1]],
        )
        ss = {
            k: witness(
                q,
                [
                    dict(row, 格=int((k == "A") == (row["向"] == "出")))
                    for row in q["过界带"]
                ],
                through=True,
            )
            for k, q in p["叶"].items()
        }
        rings = transport_cycles(p, ss)
        self.assertEqual(len(rings), 1)
        self.assertEqual({row["叶"] for row in rings[0]}, {"A", "B"})
        pool = {
            k: [
                s,
                witness(
                    p["叶"][k],
                    [
                        dict(row, 格=row["格"] + 1)
                        for row in s["实际格位"]
                    ],
                    through=k == "B",
                ),
            ]
            for k, s in ss.items()
        }
        alt = list(pair_alternatives(p, ss, rings[0], pool))
        self.assertEqual(len(alt), 1)
        self.assertFalse(transport_cycles(p, alt[0]))


if __name__ == "__main__":
    unittest.main()
