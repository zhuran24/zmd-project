"""用两个真实本地进程模拟两台执行端。无实例创建或远端清理。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import multiprocessing
import sqlite3
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import pytest


from blocks.cache import Pictures
from blocks.contract import Rect
from blocks.cuts import CutBook
from blocks.tests.belt_cases import belt, corridor
from blocks.tests.test_cuts import crowded


def _write_pair(index, path, ready):
    """在发出 INSERT 前同步。SQLite 同时只能有一个写者，拿到写锁后不能等对方。"""
    reached = []

    class AlignedConnection(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql.lstrip().upper().startswith("INSERT "):
                reached.append(self)
                ready.wait(timeout=10)
            return super().execute(sql, *args, **kwargs)

    connect = sqlite3.connect

    def aligned_connect(*args, **kwargs):
        return connect(*args, **kwargs, factory=AlignedConnection)

    q = corridor()
    item = ("源矿", "蓝铁矿")[index]
    question = replace(q, pins=tuple(replace(p, item=item) for p in q.pins))
    failure = replace(crowded(), frame=Rect(10, 10, 5, 4 + index))
    with patch.object(sqlite3, "connect", aligned_connect), CutBook(path) as cuts, Pictures(path) as cache:
        if not cuts.inspect(failure, 2) or not cache.add(question, belt()):
            raise AssertionError("本进程没有写全割和图")
    if len(reached) != 2 or reached[0] is reached[1]:
        raise AssertionError("割库和图库两次写入前都要到达屏障")


class WorkerIsolation(unittest.TestCase):
    @pytest.mark.smoke
    def test_two_processes_have_independent_budgets_and_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def run(worker):
                args = [
                    sys.executable,
                    "-B",
                    "-m",
                    "blocks",
                    "--case",
                    "219",
                    "--task-limit",
                    str(worker),
                    "--budget",
                    "4",
                    "--workers",
                    "1",
                    "--seed",
                    str(500 + worker),
                    "--root-k",
                    "2",
                    "--store",
                    str(root / "shared"),
                    "--run-dir",
                    str(root / "out"),
                ]
                done = subprocess.run(args, text=True, capture_output=True, timeout=12)
                self.assertEqual(done.returncode, 0, done.stderr)
                return json.loads(done.stdout)

            with ThreadPoolExecutor(2) as pool:
                first, second = pool.map(run, (1, 2))
            self.assertNotEqual(first["run"], second["run"])
            for index, data in enumerate((first, second), 1):
                self.assertEqual(data["tasks"], index)
                self.assertEqual(data["terminal"], "TASK_LIMIT")
                request = json.loads((Path(data["run"]) / "request.json").read_text())
                self.assertEqual(request["settings"]["seed"], 500 + index)
                self.assertFalse((Path(data["run"]) / "error.json").exists())

    @pytest.mark.smoke
    def test_cold_database_opened_together(self):
        from threading import Barrier

        sync = Barrier(2)

        def read(target):
            sync.wait(timeout=5)
            with CutBook(target) as cuts, Pictures(target) as cache:
                return cuts.imported, cache.hits

        with tempfile.TemporaryDirectory() as root, ThreadPoolExecutor(2) as pool:
            for index in range(25):
                target = Path(root) / f"cold{index}.db"
                self.assertEqual(list(pool.map(read, (target, target))), [(0, 0), (0, 0)])

    @pytest.mark.smoke
    def test_concurrent_commits_are_visible_to_another_process(self):
        ctx = multiprocessing.get_context("spawn")
        ready = ctx.Barrier(2)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "combined.db"
            procs = [ctx.Process(target=_write_pair, args=(i, path, ready)) for i in (0, 1)]
            try:
                for proc in procs:
                    proc.start()
                for proc in procs:
                    proc.join(timeout=25)
                self.assertEqual([p.exitcode for p in procs], [0, 0])
            finally:
                for proc in procs:
                    if proc.is_alive():
                        proc.kill()
                        proc.join()

            # 独立连接重读，既要读到两个提交，也要逐一核验。
            with CutBook(path) as cuts, Pictures(path) as db:
                self.assertEqual(cuts.imported, 2)
                q = corridor(6, 9)
                for it in ("蓝铁矿", "源矿"):
                    target = replace(q, pins=tuple(replace(p, item=it) for p in q.pins))
                    self.assertIsNotNone(db.get(target))
