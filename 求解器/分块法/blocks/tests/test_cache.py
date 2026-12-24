"""平移复用要重算口位，并用目标题重验。"""

from dataclasses import replace
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from blocks.contract import BlockContract, Contact, GridLayout, Rect, Pin, Power, Unit, Restrictions
from blocks.cache import Pictures, translate
from blocks import verify
from blocks.tests.belt_cases import belt, corridor


class Reuse(unittest.TestCase):
    def test_translation_binds_by_port_not_order(self):
        src = corridor(5, 8)
        target = corridor(15, 19)
        target = replace(
            target, pins=tuple(replace(p, id=50 + i) for i, p in enumerate(reversed(target.pins)))
        )
        pic = translate(src, belt(), target)
        self.assertEqual(pic.units[0].xy, (15, 19))
        self.assertEqual({p.id: p.slot for p in pic.pins}, {51: 19, 50: 19})
        self.assertEqual(belt().pins[0].id, 20)

    def test_persist_revalidate_and_no_temporary_promotion(self):
        src = corridor(5, 8)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "cache.db"
            with Pictures(path) as cache:
                cache.add(src, belt())
                temp = src.restrict(Restrictions(pinned=((20, 8),)))
                self.assertFalse(cache.add(temp, belt()))
            with Pictures(path) as cache:
                self.assertIsNotNone(cache.get(corridor(11, 8)))
                obstruction = replace(corridor(11, 8), power=Power(fixed=((12, 8),)))
                self.assertIsNone(cache.get(obstruction))
                second = replace(belt(), engine="second")
                cache.add(src, second)
                self.assertEqual(cache.get(src, excluded={second}), belt())

    def test_candidate_bucket_handles_boxes_and_reordering(self):
        from blocks.contract import Box, Count

        a = Box("高容谷地电池", (4, 4))
        b = Box("精选荞愈胶囊", (3,))
        src = replace(corridor(5, 8), boxes=(a, b), specs=(Count("炼钢块", 1), Count("碎源矿", 1)))
        target = replace(src, boxes=(b, a), specs=tuple(reversed(src.specs)))
        # 候选匹配只预选，下面这张单格假图仍须在入库时被拒。
        self.assertIsNotNone(translate(src, belt(), target))
        with Pictures() as cache:
            with self.assertRaises(ValueError):
                cache.add(src, belt())
            self.assertIsNone(cache.get(target))

    def test_timed_out_lookup_does_not_discard_good_candidate(self):
        with Pictures() as library:
            q = corridor(5, 8)
            self.assertTrue(library.add(q, belt()))
            from ortools.sat.python import cp_model as cp

            with patch.object(cp.CpSolver, "solve", return_value=cp.UNKNOWN) as solve:
                self.assertIsNone(library.get(q, budget_s=2))
            solve.assert_called_once()
            self.assertEqual((library.undecided, library.rejected, library.hits), (1, 0, 0))
            self.assertEqual(library.get(q, budget_s=2), belt())
            self.assertEqual((library.undecided, library.rejected, library.hits), (1, 0, 1))

    def test_lookup_verification_gets_only_the_remaining_budget(self):
        q = corridor(5, 8)
        with Pictures() as library:
            self.assertTrue(library.add(q, belt()))
            def slow_translation(*args):
                clock.return_value += 0.1
                return translate(*args)

            with (
                patch("blocks.cache.monotonic", return_value=100.0) as clock,
                patch("blocks.cache.translate", side_effect=slow_translation),
                patch("blocks.cache.verdict", wraps=verify.verdict) as verify_image,
            ):
                self.assertEqual(library.get(q, budget_s=0.3), belt())
            verify_image.assert_called_once()
            self.assertAlmostEqual(verify_image.call_args.kwargs["budget_s"], 0.2)

    def test_different_box_lane_groups_do_not_share_a_bucket(self):
        from blocks.contract import Box
        item = "高容谷地电池"
        src = BlockContract(
            Rect(5, 8, 5, 3), boxes=(Box(item, (7,)),),
            pins=(Pin(0, "左", "进", item, 7, 9, 9),),
            power=Power("relaxed_ignore"),
        )
        tgt = replace(src, boxes=(Box(item, (3, 4)),))
        layout = GridLayout((
            Unit(("传送带", "左", "右"), (5, 9)),
            Unit(("传送带", "左", "右"), (6, 9)),
            Unit(("协议储存箱", "右"), (7, 8), "箱"),
        ), (Contact(0, 9, "传送带"),))
        with Pictures() as library:
            self.assertTrue(library.add(src, layout))
            # 即使预选误命中，目标题的两条入箱带也不能由原来单口图兑现。
            self.assertEqual(verify.verdict(tgt, layout).status, "INVALID")
            with patch("blocks.cache.translate", wraps=translate) as move:
                self.assertIsNone(library.get(tgt))
            move.assert_not_called()
            self.assertIsNone(translate(src, layout, tgt))
            self.assertEqual(library.rejected, 0)
            self.assertIsNotNone(library.get(src))

    def test_self_contained_box_and_new_pole_move_as_one_layout(self):
        from blocks.contract import Box
        from blocks.verify.geometry import derive_grid_layout

        item = "高容谷地电池"
        src = BlockContract(
            Rect(10, 10, 5, 3), boxes=(Box(item, (7,)),),
            pins=(Pin(0, "左", "进", item, 7, 11, 11),), power=Power("self_contained"),
        )
        box = Unit(("协议储存箱", "右"), (10, 10), "箱")
        image = derive_grid_layout(src, [box], ((13, 10),), {0: 11}, [], "fixture")
        self.assertEqual(verify.check(src, image), "VALID")
        target = replace(src, frame=Rect(20, 10, 5, 3))
        moved = translate(src, image, target)
        self.assertIsNotNone(moved)
        self.assertEqual(moved.units, (
            box._replace(xy=(20, 10)), Unit(("供电桩",), (23, 10)),
        ))
        self.assertEqual(moved.poles, ((23, 10),))
        self.assertEqual(moved.new_poles, ((23, 10),))
        expected = set(Rect(20, 10, 3, 3).cells()) | set(Rect(23, 10, 2, 2).cells())
        self.assertEqual(moved.occupied_cells, tuple(sorted(expected)))
        self.assertEqual(verify.check(target, moved), "VALID")

    def test_required_pole_blocks_a_cached_inlet_but_preserves_the_free_image(self):
        free = corridor(5, 8)
        # 桩体覆盖 x=3、4，堵住进口的外邻格 (4,8)，直带本身仍放得下。
        restricted = free.restrict(Restrictions(required_poles=((3, 8),)))
        with Pictures() as library:
            self.assertTrue(library.add(free, belt()))
            self.assertIsNone(library.get(restricted))
            self.assertEqual((library.rejected, library.hits, library.undecided), (1, 0, 0))
            self.assertEqual(library.get(free), belt())
            self.assertEqual((library.rejected, library.hits), (1, 1))

    def test_noncanonical_endpoint_rejected_before_cache_can_rename_it(self):
        from blocks.contract import Net
        from blocks.verify import verdict

        src = corridor(5, 8)
        for label in ("pin:020", "pin:２０", "pin:+20", "pin: 20", "pin:20 "):
            with self.subTest(label=label):
                net = Net(label, "pin:21", "源矿", 20, ((5, 8),))
                picture = replace(belt(), nets=(net,))
                self.assertEqual(verdict(src, picture).status, "INVALID")
                with self.assertRaises(ValueError):
                    GridLayout.from_dict(picture.to_dict())

    def test_net_labels_and_virtual_points_follow_translated_contacts(self):
        from blocks.contract import Net
        from blocks.verify import check

        original = corridor(5, 8)
        picture = replace(
            belt(), nets=(Net("pin:20", "pin:21", "源矿", 20, ((4, 8), (5, 8), (6, 8))),)
        )
        check(original, picture)
        target = corridor(0, 2)
        target = replace(
            target, pins=tuple(replace(p, id=80 + i) for i, p in enumerate(target.pins))
        )
        with Pictures() as db:
            db.add(original, picture)
            translated = db.get(target)
            self.assertIsNotNone(translated)
            self.assertEqual(translated.nets[0].src, "pin:80")
            self.assertEqual(translated.nets[0].path[0], (-1, 2))
            db.add(target, translated)
            self.assertEqual(db.get(target), translated)

    def test_store_never_publishes_an_unchecked_layout(self):
        from blocks.verify import VerifyUndecidedError

        with Pictures() as db:
            q = corridor(5, 8)
            with self.assertRaises(VerifyUndecidedError):
                db.add(q, belt(), budget_s=0)
            self.assertIsNone(db.get(q))
