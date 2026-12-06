from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import native_leaf as native
from common import edge
from shared import RUN, model_key, output, read


def lane(item, side="右", io="进", slot=None, rate=20):
    row = dict(货=item, 边=side, 向=io, 速=rate)
    if slot is not None:
        row["格"] = slot
    return row


def contract(rows):
    return dict(版本=1, 框=[10, 10, 8, 8], 规格={}, 过界带=rows)


class NativeTests(unittest.TestCase):
    def test_force_only_free_required_face_slots(self):
        q = contract([lane("甲", slot=2), lane("甲"), lane("甲"), lane("乙", slot=1)])
        seg = (("右", "进", "甲", 0, 3, 3),)
        forced = native.force_full_segments(q, seg)
        self.assertEqual([row.get("格") for row in q["过界带"]], [2, None, None, 1])
        self.assertEqual([row["格"] for row in forced["过界带"]], [2, 0, 3, 1])
        self.assertEqual(native.force_full_segments(forced, seg), forced)

    def test_force_propagates_and_leaves_ambiguous_speed_free(self):
        q = contract([lane("甲"), lane("甲"), lane("乙")])
        seg = (("右", "进", "甲", 0, 2, 2), ("右", "进", "乙", 1, 1, 1))
        f = native.force_full_segments(q, seg)
        self.assertEqual([row["格"] for row in f["过界带"]], [0, 2, 1])

        mixed = contract([lane("甲", rate=10), lane("甲", rate=20)])
        self.assertEqual(native.force_full_segments(mixed, (("右", "进", "甲", 0, 1, 2),)), mixed)

    def test_shared_slots_and_uncovered_remainder(self):
        q = contract([lane("甲") for _ in range(3)] + [lane("乙", io="出"), lane("丙", "上")])
        seg = (("右", "进", "甲", 1, 5, 2), ("右", "出", "乙", 1, 5, 1),
               ("上", "进", "丙", 6, 7, 1), ("右", "进", "甲", 0, 0, 0))
        samples = []
        for salt in range(12):
            trial = native._sample_pins(q, seg, salt)
            pins = trial["过界带"]
            native._check_segments(pins, seg)
            self.assertEqual(len({edge(q["框"], r["边"], r["格"]) for r in pins}), 5)
            self.assertEqual(trial, native._sample_pins(q, seg, salt))
            samples.append(tuple(sorted((r["货"], r["格"]) for r in pins)))
        self.assertGreater(len(set(samples)), 1)
        self.assertTrue(all("格" not in row for row in q["过界带"]))

    def test_uses_trial_for_network_and_original_for_certification_and_cache(self):
        q = contract([lane("甲"), lane("甲")])
        seg = (("右", "进", "甲", 2, 4, 2),)
        trial_pins = []

        def network(trial, free, salt, variant):
            trial_pins.extend(trial["过界带"])
            native._check_segments(trial_pins, seg)
            return [], [], 0

        def router(args, **kwargs):
            Path(str(args[2]) + ".best.state").touch()
            return SimpleNamespace(returncode=0)

        def certify(original, free, bodies, paths, work, timeout, salt, **kwargs):
            self.assertEqual(original, q)
            self.assertFalse(free)
            output(work / "sealed.json", dict(版本=1, 施工=[], 开局=[]))
            return dict(施工清单=dict(施工=[]), 实际格位=trial_pins, 线路=[])

        with (
            TemporaryDirectory(dir=RUN) as directory,
            patch.multiple(
                native,
                network=Mock(side_effect=network), positions=Mock(), save_state=Mock(),
                solution=Mock(return_value=([], [])), certify=Mock(side_effect=certify),
            ),
            patch.object(native.subprocess, "run", side_effect=router),
        ):
            root = Path(directory)
            log = root / "调用.jsonl"
            result, witness = native.search_leaf(root, log, "L00", q, 1, 17, seg)
            self.assertEqual(result["状态"], "摆出")
            self.assertEqual(witness["实际格位"], trial_pins)
            source = root / result["记录"]
            self.assertEqual(read(source / "题目.json"), q)
            self.assertEqual(read(source / "条件.json")["分段"], [list(seg[0])])
            self.assertEqual(read(source / "结果.json"), result)
            success = source / result["成功尝试"]
            trial = read(success / "临时定格题目.json")
            self.assertEqual(trial["过界带"], trial_pins)
            self.assertEqual(read(source / "sealed.json"), read(success / "sealed.json"))
            self.assertEqual(read(success / "回话.json")["种子"], 118)
            self.assertNotEqual(model_key(q, seg), model_key(trial, seg))
            cached, again = native.search_leaf(root, log, "L00", q, 1, 21, seg)
            self.assertEqual(cached, result)
            self.assertEqual(again, witness)
            native.network.assert_called_once()

    def test_native_timeout_journal_keeps_limit_without_command_paths(self):
        q = contract([lane("甲")])
        with TemporaryDirectory(dir=RUN) as directory:
            root = Path(directory)
            timeout = native.subprocess.TimeoutExpired([root/"router", root/"start"], 0.25)
            with patch.object(native, "_attempt", side_effect=timeout):
                r, seen = native.search_leaf(root, root/"叶调用.jsonl", "A", q, 0.015, 42)
            self.assertIsNone(seen)
            self.assertEqual(r["末因"], "router 超时（0.250 秒）")
            for reply in (root/r["记录"]).glob("尝试-*/回话.json"):
                self.assertEqual(read(reply)["末因"], r["末因"])

    def test_sampling_bypasses_native_marker_and_rejects_duplicate_ports(self):
        q = contract([lane("甲", slot=2)])
        first = {"实际格位": q["过界带"], "线路": []}
        with TemporaryDirectory(dir=RUN) as directory, patch.object(native, "_attempt") as attempt:
            root = Path(directory)
            marker = root/"构造表"/native.key(model_key(q))/"已验.json"
            output(marker, {"记录": "已有实物"})
            r, seen = native.search_leaf(root, root/"叶调用.jsonl", "A", q, 0.1, 123,
                                         exclude={native.witness_pins(first)})
            self.assertIsNone(seen)
            self.assertEqual(r["状态"], "没结论")
            self.assertEqual(read(marker), {"记录":"已有实物"})
            attempt.assert_not_called()
            self.assertFalse(native.shared.lines(root/"叶调用.jsonl")[0]["复用"])

    def test_assignment_failure_is_not_a_cached_refutation(self):
        q = contract([lane("甲"), lane("乙")])
        seg = (("右", "进", "甲", 0, 0, 1), ("右", "进", "乙", 0, 0, 1))
        with TemporaryDirectory(dir=RUN) as directory, patch.object(native, "network") as net:
            root = Path(directory)
            for _ in range(2):
                result, witness = native.search_leaf(root, root / "调用.jsonl", "L00", q, 1, 17, seg)
                self.assertEqual(result["状态"], "没结论")
                self.assertIsNone(witness)
            self.assertFalse(list(root.glob("构造表/*/已验.json")))
            self.assertEqual(len(list(root.glob("构造表/*/*/结果.json"))), 2)
            net.assert_not_called()

    def test_pinned_segment_conflict_is_a_sampling_miss(self):
        q = contract([lane("蓝铁矿", "左", slot=1)])
        for seg in (
            (("左", "进", "蓝铁矿", 2, 2, 1),),
            (("左", "进", "蓝铁矿", 1, 1, 0),),
        ):
            with self.subTest(seg=seg):
                with self.assertRaisesRegex(native.SearchMiss, "边段计数不合"):
                    native._sample_pins(q, seg, 17)


if __name__ == "__main__":
    unittest.main()
