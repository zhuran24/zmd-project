"""多层子块中比直接子进程晚退出的写入者也要计入工作目录寿命。"""

from multiprocessing import get_context
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

from 重写.accept import safe_tmpdir
from 重写.parallel import HardwareProfile, execute_subblock_batch
from 重写.tests.test_parallel import _ProcProbeResult, _make_subblock


def delayed_writer(path, notification, ready):
    os.setpgrp()
    ready.send(True)
    ready.close()
    sleep(0.28)
    notification.write_text("available" if path.is_dir() else "removed")


def run_nested(q, budget_s, **kwargs):
    ctx = get_context("fork")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(
        target=delayed_writer, args=(Path(os.environ["TMPDIR"]), Path(q["marker"]), child)
    )
    proc.start()
    child.close()
    parent.recv()
    parent.close()
    # 提前交回结果，外层会结束这个进程，另一组里仍有写入者。
    return _ProcProbeResult("UNKNOWN")


class WorkerLifetime(unittest.TestCase):
    def test_early_return_waits_for_nested_writers_before_cleanup(self):
        with TemporaryDirectory(dir=safe_tmpdir()) as td:
            marker = Path(td) / "observed"
            q = _make_subblock([1, 1, 6, 6], {"炼蓝铁块": 1})
            q["marker"] = str(marker)
            out = execute_subblock_batch(
                [0],
                [q],
                stage_budget_s=3,
                deadline=monotonic() + 3,
                hw=HardwareProfile.detect(total_workers=1),
                solve_leaf_fn=run_nested,
                force_multiprocess=True,
            )
            at_return = marker.is_file()
            end = monotonic() + 2
            while not marker.is_file() and monotonic() < end:
                sleep(0.01)
            self.assertEqual(out.results[0].status, "UNKNOWN")
            self.assertEqual(marker.read_text(), "available")
            self.assertTrue(at_return)
