import unittest
from shared import RUN, write
from core_leaf import sample, straight, margins


class CoreTest(unittest.TestCase):
    def test_actual_factory(self):
        cases = []
        for w, h in [(14, 15), (15, 14), (15, 15)]:
            for axis in ("上下", "左右"):
                with self.subTest(w=w, h=h, axis=axis):
                    q, seg = sample(w, h, axis)
                    self.assertEqual(len(q["过界带"]), 12)
                    self.assertGreaterEqual(min(margins(q)), 2)
                    d = RUN / "核心单测" / f"{w}x{h}-{axis}"
                    r = straight(q, seg, d)
                    write(d / "题目.json", q)
                    write(d / "实边.json", seg)
                    cases.append(dict(w=w, h=h, axis=axis, **r))
                    self.assertLess(r["seconds"], 2)
        write(RUN / "核心单测" / "总账.json", cases)


if __name__ == "__main__":
    unittest.main()
