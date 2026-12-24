"""可复跑产物，不能把静态候选或旧运行的结果写成新答案。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys
import unittest

import pytest


class Entry(unittest.TestCase):
    @pytest.mark.smoke
    def test_real_entry_uses_this_request_only(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "result"
            args = [
                sys.executable,
                "-m",
                "blocks",
                "--case",
                "219",
                "--root-k",
                "2",
                "--budget",
                "3",
                "--run-dir",
                str(out),
            ]
            for limit in (1, 2):
                res = subprocess.run(
                    [*args, "--task-limit", str(limit)], capture_output=True, text=True, timeout=10
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                payload = json.loads(res.stdout)
                self.assertEqual(payload["terminal"], "TASK_LIMIT")
                self.assertEqual(payload["tasks"], limit)
                folder = Path(payload["run"])
                self.assertTrue((folder / "request.json").is_file())
                self.assertFalse((folder / "manifest.json").exists())
                self.assertEqual(json.loads((folder / "report.json").read_text()), payload)
                self.assertNotIn("FEASIBLE", payload["status"])
                self.assertEqual(payload["acceptance"], "unverified")

    def test_summary_cannot_upgrade_a_static_answer(self):
        from blocks.__main__ import begin, finish, recheck
        from blocks.tests.belt_cases import corridor, belt
        from blocks.cache import Pictures
        from blocks.engine import solve
        from blocks.policy import Search
        from blocks.upper import Choices

        with TemporaryDirectory() as tmp:
            store = Path(tmp)
            q = corridor(5, 8)
            with Pictures(store / "search.db") as library:
                library.add(q, belt())
            settings = Search(seconds=2)
            folder = begin(store, q, Choices(), settings, False)
            report = finish(folder, solve(q, settings, store=store))
            self.assertEqual(recheck(folder)["acceptance"], "static")
            (folder / "events.jsonl").write_text("{}")
            with self.assertRaises(ValueError):
                recheck(folder)
            (folder / "events.jsonl").unlink()
            for extra in (
                {"tasks": 99999},
                {"elapsed_s": -1},
                {"acceptance": "sampled_cycles"},
                {"score": [4900, 70]},
                {"proof_complete": True},
            ):
                (folder / "report.json").write_text(json.dumps({**report, **extra}))
                with self.assertRaises(ValueError):
                    recheck(folder)

    @pytest.mark.smoke
    def test_launcher_rejects_repo_output_and_temp_and_negative_seed(self):
        import os
        from blocks.paths import ROOT
        from blocks.policy import Search
        from blocks.engine import solve
        from blocks.cases import problem

        with self.assertRaises(ValueError):
            Search(seed=-1)
        target = ROOT / "must-not-create-blocks-run"
        with self.assertRaises(ValueError):
            solve(problem(18), Search(seconds=0), store=target)
        # 当前目录已经存在，避免测试代码在仓内创建任何目录。
        program = ROOT / "求解器/分块法/blocks/运行"
        proc = subprocess.run(
            [program, "--help"],
            env=dict(os.environ, BLOCKS_TMPDIR=str(ROOT), ZMD_LIMIT="/bin/true"),
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(target.exists())

    def test_free_search_and_repeated_plans_are_different_explicit_choices(self):
        from blocks.__main__ import parser

        raw = parser().parse_args(["--case", "219"])
        self.assertFalse(raw.check_offline)
        self.assertFalse(raw.split_machines)
        self.assertFalse(raw.repeat)
        self.assertFalse(raw.limited_rates)
        self.assertEqual(raw.caps, ())
        self.assertTrue(parser().parse_args(["--prepare"]).prepare)
