"""在线与离线终态、原题留空需求和实际子进程超时。"""

from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import pytest

from blocks.contract import BlockContract, Core, GridLayout, Rect, Unit
from blocks.verify import factory
from blocks.verify.factory import evaluate_probes, validate_ip_report, validate_joint_report


class OnlineAcceptance(unittest.TestCase):
    def test_real_ip_reports(self):
        # 由两份参照图实际运行公共驱动生成。命令及输入见 evidence/README.md。
        fixture = Path(__file__).with_name("evidence")
        for label, rate in (("电池线", 0.60), ("胶囊线", 0.55)):
            with self.subTest(label=label):
                data = json.loads((fixture / f"{label}.json").read_text(encoding="utf-8"))
                self.assertEqual(data["开局后零干预"]["每tick产量"], rate)
                self.assertEqual(validate_ip_report(data, label, check_offline=True)[0], "PASSED")
                joint = json.loads((fixture / f"joint-{label}.json").read_text(encoding="utf-8"))
                self.assertEqual(validate_joint_report(joint)[0], "FAILED")

                # 只拿掉离线证据。在线首图仍应通过，开启离线则不能通过。
                del data["离线重建"]
                self.assertEqual(validate_ip_report(data, label)[0], "PASSED")
                self.assertEqual(validate_ip_report(data, label, check_offline=True)[0], "FAILED")
                data["堵满后放开"][0]["放开后"] = {"未检出循环": 1000}
                self.assertEqual(validate_ip_report(data, label)[0], "UNDECIDED")

    def test_tiny_target_rejected_before_process_and_zero_time_is_undecided(self):
        q = BlockContract(Rect(0, 0, 70, 70), core=Core((10, 10), "左右"))
        # 此例没有产量，不应当因测试给了一个 1×1 目标而开始动态验收。
        g = GridLayout((Unit(("协议核心", "左右"), (10, 10), "核心"),), ())
        with patch("subprocess.run", side_effect=AssertionError("不应启动外部进程")):
            self.assertEqual(factory(q, g, target=(1, 1))["status"], "FAILED")
            self.assertEqual(factory(q, g, timeout_s=0)["status"], "UNDECIDED")

    @staticmethod
    def reports():

        both = {
            "通过": True,
            "首测": {"通过": True},
            "堵仓": [
                {"堵仓": blocked, "步": step, "放开后": {"通过": True}}
                for blocked in ((True, True), (False, True), (True, False))
                for step in (4000, 40000)
            ],
        }
        folder = Path(__file__).with_name("evidence")
        battery = json.loads((folder / "电池线.json").read_text())
        capsule = json.loads((folder / "胶囊线.json").read_text())
        return dict(joint=both, battery=battery, capsule=capsule)

    def test_offline_failure_is_a_separate_conclusion(self):
        data = self.reports()
        data["battery"]["离线重建"][1]["结果"]["达标"] = False
        report = evaluate_probes(data, Rect(10, 10, 6, 6), check_offline=True)
        self.assertEqual(report["status"], "FAILED")
        self.assertEqual(report["online_status"], "PASSED")
        self.assertEqual(report["offline_status"], "FAILED")
        self.assertEqual(
            evaluate_probes(data, Rect(10, 10, 6, 6), check_offline=False)["status"], "PASSED"
        )

    def test_offline_was_not_run_after_initial_probe_hit_step_limit(self):
        data = self.reports()
        battery = data["battery"]
        battery["开局后零干预"] = {"未检出循环": 1000}
        del battery["离线重建"], battery["堵满后放开"]
        self.assertEqual(validate_ip_report(battery, "电池", check_offline=True)[0], "UNDECIDED")
        for requested in (True, False):
            report = evaluate_probes(data, Rect(10, 10, 6, 6), check_offline=requested)
            self.assertEqual(report["online_status"], "UNDECIDED")
            self.assertEqual(report["offline_status"], "UNDECIDED" if requested else "NOT_CHECKED")
            self.assertEqual(report["status"], "UNDECIDED")
        data["capsule"]["离线重建"][0]["结果"]["达标"] = False
        report = evaluate_probes(data, Rect(10, 10, 6, 6), check_offline=True)
        self.assertEqual(report["status"], "FAILED")
        self.assertEqual(report["online_status"], "UNDECIDED")
        self.assertEqual(report["offline_status"], "FAILED")


def unique_clearance():
    """用间距 6 的桩阵挡住其余每个 6×6 窗口，右下角改放核心。"""
    clear = Rect(0, 0, 6, 6)
    core = Unit(("协议核心", "左右"), (60, 60), "核心")
    poles = tuple(
        (x, y) for x in range(0, 69, 6) for y in range(0, 69, 6)
        if (x, y) != (0, 0) and not core.rect.contains((x, y))
    )
    q = BlockContract(Rect(0, 0, 70, 70), core=Core(core.xy, "左右"), reserves=(clear,))
    units = (core, *(Unit(("供电桩",), p) for p in poles))
    return q, GridLayout(units, (), poles=poles)


def test_joint_probe_step_limit_does_not_prove_failure():
    status, reasons = validate_joint_report({"首测": {"未入环": 160000}})
    assert status == "UNDECIDED"
    assert "未入环" in reasons[0]


def test_already_reserved_six_square_is_available_to_the_dynamic_probe():
    q, image = unique_clearance()
    with patch("blocks.verify.factory._run_dynamic_probes") as probe:
        assert factory(q, image, timeout_s=3) is probe.return_value
    probe.assert_called_once()
    assert probe.call_args.args[1] == Rect(0, 0, 6, 6)


def test_callers_smaller_target_cannot_replace_original_seven_square():
    q, image = unique_clearance()
    original = replace(q, reserves=(), target=(7, 7))
    with patch("blocks.verify.factory._run_dynamic_probes") as probe:
        result = factory(original, image, target=(6, 6), timeout_s=3)
    probe.assert_not_called()
    assert result["status"] == "FAILED"
    assert "(7, 7)" in result["reasons"][0]


def test_timeout_after_positive_budget_reaches_dynamic_probe():
    from subprocess import TimeoutExpired

    q, image = unique_clearance()
    with patch("blocks.verify.factory._run_dynamic_probes", side_effect=TimeoutExpired("sim", 2)) as probe:
        report = factory(q, image, timeout_s=3)
    probe.assert_called_once()
    assert report["status"] == report["online_status"] == "UNDECIDED"
    assert report["empty_rect"] == q.reserves[0]
    assert "验收超时" in report["reasons"][0]


@pytest.mark.smoke
def test_process_timeout_really_reaches_subprocess_run(tmp_path, monkeypatch):
    import subprocess
    import time

    started = tmp_path / "started"
    slow = tmp_path / "slow-sim"
    slow.write_text('#!/bin/sh\n: > "$(dirname "$0")/started"\nexec sleep 20\n')
    slow.chmod(0o700)
    monkeypatch.setenv("BLOCKS_BUILD_DIR", str(tmp_path / "build"))

    class WaitForStart(subprocess.Popen):
        def communicate(self, *args, **kwargs):
            # 先以独立上限检查启动。确认进程已运行，再由标准库真正执行超时与回收。
            deadline = time.monotonic() + 10
            while not started.exists():
                if self.poll() is not None or time.monotonic() >= deadline:
                    pytest.fail("模拟器替身没有成功启动")
                time.sleep(0.01)
            return super().communicate(*args, **kwargs)

    q, image = unique_clearance()
    with (
        patch("blocks.verify.factory.prepare", return_value=(slow, None, None)),
        patch("blocks.verify.factory.monotonic", return_value=100),
        patch.object(subprocess, "Popen", WaitForStart),
    ):
        result = factory(q, image, timeout_s=0.25)
    assert started.exists()
    assert result["status"] == "UNDECIDED"
    assert "验收超时" in result["reasons"][0]
