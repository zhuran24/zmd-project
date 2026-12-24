"""原生候选没有否决权限。"""

import unittest

import pytest
from blocks.native import construct, eligible, prepare
from blocks.cases import problem
from blocks import verify


class Native(unittest.TestCase):
    def test_unstarted_is_unknown(self):
        self.assertIsNone(construct(problem(18), budget_s=0, workers=1, seed=317).layout)

    @pytest.mark.smoke
    def test_cold_medium_search_and_static_recheck(self):
        prepare()
        q = problem(18)
        self.assertTrue(eligible(q))
        trial = construct(q, budget_s=8, workers=3, seed=317)
        self.assertIsNotNone(trial.layout, trial)
        verify.check(q, trial.layout)
        self.assertGreater(trial.launched, 0)

    def test_restricted_input_goes_to_the_declared_python_path(self):
        from dataclasses import replace
        from blocks.contract import Power, Rules

        q = problem(24)
        for limited in (
            replace(q, power=Power("fixed_shared")),
            replace(q, power=Power(forbidden=((30, 31),))),
            replace(q, rules=Rules(forbid_bridge_cells=((25, 30),))),
            replace(q, rules=Rules(forbid_mouth_cells=((23, 30, "左"),))),
        ):
            with self.subTest(q=limited):
                self.assertFalse(eligible(limited))

    def test_adapter_preserves_local_origin(self):
        from blocks.contract import (
            BlockContract,
            Core,
            Box,
            Count,
            CoreOutput,
            Lane,
            Rect,
            Pin,
            Power,
            Wall,
        )
        from blocks.native.adapter import to_router

        q = BlockContract(
            Rect(0, 20, 20, 21),
            walls=(Wall("左", 29),),
            pins=(Pin(4, "右", "出", "源矿", 20, 20, 40, 22),),
            core=Core((5, 24), "左右", (CoreOutput("左", "源矿", 1),), (Lane("高容谷地电池", 4),)),
            boxes=(Box("高容谷地电池", (4, 4)),),
            power=Power(fixed=((2, 25),)),
            quota=(Count("源矿", 1),),
        )
        encoded = to_router(q)
        self.assertEqual(encoded["过界带"][0]["格"], 2)
        self.assertEqual(encoded["墙口"][0]["起"], 9)
        self.assertEqual(encoded["墙口配额"], {"源矿": 1, "蓝铁矿": 0})
        self.assertEqual(encoded["核心"]["位置"], [5, 24])
        self.assertEqual(encoded["成品箱"][0]["收货"][0]["数"], 2)
        self.assertIn([2, 25, 2, 2], encoded["空地"])

    @staticmethod
    def bridge():
        from blocks.contract import Rect, Pin, BlockContract

        q = BlockContract(
            Rect(10, 10, 1, 1),
            pins=tuple(
                Pin(i, side, io, item, 20, 10, 10)
                for i, (side, io, item) in enumerate(
                    [
                        ("左", "进", "源矿"),
                        ("右", "出", "源矿"),
                        ("上", "进", "蓝铁矿"),
                        ("下", "出", "蓝铁矿"),
                    ]
                )
            ),
        )
        bodies = [dict(kind="边口", pin=i, virtual=True) for i in range(4)]
        paths = [
            (0, 1, "源矿", 20, [(9, 10), (10, 10), (11, 10)]),
            (2, 3, "蓝铁矿", 20, [(10, 9), (10, 10), (10, 11)]),
        ]
        return q, bodies, paths

    def test_single_bridge_uses_real_ports(self):
        from blocks.native.adapter import from_router

        q, bodies, paths = self.bridge()
        raw = from_router(q, bodies, paths)
        self.assertEqual(verify.check(q, raw), "VALID")
        self.assertEqual(len(raw.exposed_ports), 8)

    def test_path_with_a_skipped_cell_reports_the_bad_step(self):
        from blocks.native.adapter import BadCandidate, from_router

        q, bodies, paths = self.bridge()
        paths[0] = (0, 1, "源矿", 20, [(9, 10), (11, 10)])
        with self.assertRaisesRegex(BadCandidate, r"两点不相邻 .*9, 10.*11, 10"):
            from_router(q, bodies, paths)

    def test_paths_cannot_turn_inside_a_shared_bridge(self):
        from dataclasses import replace
        from blocks.native.adapter import BadCandidate, from_router

        q, bodies, paths = self.bridge()
        # 两路同货，只交换出边；转弯之外，口位、货种和速率仍匹配。
        q = replace(q, pins=tuple(replace(p, item="源矿") for p in q.pins))
        paths[1] = (2, 3, "源矿", 20, paths[1][-1])
        self.assertEqual(verify.check(q, from_router(q, bodies, paths)), "VALID")
        turns = [
            (0, 3, "源矿", 20, [(9, 10), (10, 10), (10, 11)]),
            (2, 1, "源矿", 20, [(10, 9), (10, 10), (11, 10)]),
        ]
        with self.assertRaisesRegex(BadCandidate, "桥接器不能转弯"):
            from_router(q, bodies, turns)

    def test_reusing_an_existing_pin_is_rejected_before_missing_pins(self):
        from blocks.native.adapter import BadCandidate, from_router

        q, bodies, paths = self.bridge()
        paths.append(paths[0])
        with self.assertRaisesRegex(BadCandidate, "同一边口被使用两次"):
            from_router(q, bodies, paths)

    def test_short_route_with_valid_endpoints_still_needs_two_points(self):
        from blocks.native.adapter import BadCandidate, from_router

        q, bodies, paths = self.bridge()
        paths[0] = (0, 1, "源矿", 20, [(9, 10)])
        with self.assertRaisesRegex(BadCandidate, "线路缺少端点"):
            from_router(q, bodies, paths)

    def test_completed_worker_cannot_publish_a_candidate_pending_verification(self):
        import json
        from pathlib import Path
        import sys
        from unittest.mock import Mock, patch
        from blocks import native
        from blocks.contract import BlockContract, Count, Pin, Power, Rect

        q = BlockContract(
            Rect(10, 10, 3, 3), specs=(Count("碎源矿", 1),), power=Power("relaxed_ignore"),
            pins=(Pin(0, "左", "进", "源矿", 20, 11, 11), Pin(1, "右", "出", "源石粉末", 20, 11, 11)),
        )
        # 原生进程的文件协议。只替换可执行文件定位和启动，候选解析与交付走 construct。
        def completed_worker(stack, folder, seed, seconds, binary):
            folder.mkdir()
            (folder / "started").touch()
            bodies = [dict(kind="边口", pin=i, virtual=True) for i in (0, 1)]
            bodies.append(dict(kind="粉碎机", spec="碎源矿", name="m", x=10, y=10, d=1))
            paths = [(0, 2, "源矿", 20, [(9, 11), (10, 11)]),
                     (2, 1, "源石粉末", 20, [(12, 11), (13, 11)])]
            (folder / "candidate.json").write_text(json.dumps(dict(bodies=bodies, paths=paths)))
            proc = Mock(returncode=0)
            proc.poll.return_value = 0
            return proc

        with (
            patch.object(native, "_binary", return_value=Path(sys.executable)),
            patch.object(native, "_launch", side_effect=completed_worker),
            patch.object(native, "monotonic", return_value=10),
        ):
            pending = verify.VerifyVerdict("UNDECIDED", "守恒待验")
            with patch.object(native, "verdict", return_value=pending) as check:
                trial = construct(q, budget_s=2, workers=1, seed=317)
            check.assert_called_once()
            self.assertEqual(check.call_args.kwargs["budget_s"], 2)
            self.assertEqual(trial.launched, 1)
            self.assertIsNone(trial.layout)
            self.assertEqual(trial.reason, "UNDECIDED 守恒待验")
            accepted = construct(q, budget_s=2, workers=1, seed=317)
            self.assertEqual(verify.check(q, accepted.layout), "VALID")
