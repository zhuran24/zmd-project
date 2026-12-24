"""保留一份实际的整厂决定，任意一种上层表示都须容纳它。"""

from collections import Counter
import json
from pathlib import Path
import unittest

import pytest

from blocks.cases import problem, wall_layouts
from blocks.contract import Rect, Box
from blocks.partition import Exchange
from blocks.upper import Choices, Planner


class FactoryProjection(unittest.TestCase):
    @pytest.mark.smoke
    def test_all_97_crossings(self):
        sample = json.loads(Path(__file__).with_name("factory-12.json").read_text())
        request = problem(219)
        edges = tuple(Exchange(**e) for e in sample["flows"])
        regions = sample["regions"]
        boxes = tuple(
            tuple(Box(b["item"], tuple(b["rates"])) for b in region["boxes"]) for region in regions
        )
        for encoding in ("totals", "lanes"):
            with self.subTest(encoding=encoding):
                planner = Planner(request, len(regions), Choices.factory(encoding=encoding))
                planner.fix_frames(tuple(Rect(*item["frame"]) for item in regions))
                planner.fix_machines(tuple(item["specs"] for item in regions))
                planner.fix_flows(edges)
                planner.fix_facilities(
                    gap=sample["gap"],
                    core=tuple(sample["core"]),
                    axis=sample["axis"],
                    reserve=Rect(*sample["reserve"]),
                    boxes=boxes,
                )
                result = planner.next(budget_s=4)
                self.assertEqual(result.status, "PROPOSED")
                plan = result.plan
                self.assertEqual(plan.parent.walls, wall_layouts()[sample["gap"]])
                self.assertEqual(plan.parent.core.xy, tuple(sample["core"]))
                self.assertEqual(plan.parent.core.axis, sample["axis"])
                self.assertEqual(plan.parent.reserves, (Rect(*sample["reserve"]),))
                self.assertEqual(plan.crossings, 97)
                self.assertEqual(Counter(plan.exchanges), Counter(edges))
                for i, child in enumerate(plan.children):
                    original = regions[i]
                    self.assertEqual(child.frame, tuple(original["frame"]))
                    self.assertEqual(dict(child.specs), original["specs"])
                    self.assertEqual(Counter(child.boxes), Counter(boxes[i]))
                    self.assertEqual(Counter(dict(child.quota)), Counter(original["walls"] or {}))
