"""复核器对未登记实图、伪上界及跨模型否证的回归。"""

import copy
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

# 模块名与旧 fit 使用的旧 audit 不同，测试无需替换系统模块。
spec = importlib.util.spec_from_file_location(
    "feedback_audit_under_test", Path(__file__).with_name("audit.py")
)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def contract():
    return dict(
        版本=1,
        框=[23, 23, 10, 8],
        规格={"炼蓝铁块": 1},
        过界带=[dict(边="右", 向="出", 货="蓝铁块", 速=20) for _ in range(3)],
    )


def base_upper():
    initial, squeezed = [20, 20, 10, 10], [20, 20, 9, 10]
    adopted = [
        dict(阶段="首拼", 轮=1, 目录="轮-00001", 父框=initial, 面积=100, 原上界=None),
        dict(阶段="快速挤接受", 轮=1, 目录="刀-1", 父框=squeezed, 面积=90, 原上界=100),
        dict(阶段="终图", 轮=2, 目录="终图", 父框=squeezed, 面积=90, 原上界=90),
    ]
    rounds = [
        dict(
            轮=1,
            父框=initial,
            面积=100,
            入轮上界=None,
            出轮上界=90,
            状态="整图通过",
            摆出叶数=4,
            叶数=4,
        ),
        dict(
            轮=2,
            父框=[20, 20, 8, 10],
            面积=80,
            入轮上界=90,
            出轮上界=90,
            状态="定段叶未齐",
            摆出叶数=2,
            叶数=4,
        ),
    ]
    return (
        adopted,
        rounds,
        dict(轮数=2, 搜索后上界=90, 最终面积=90, 搜索停止原因="预算到"),
        adopted[-1],
    )


class AuditTests(unittest.TestCase):
    def test_only_full_loose_infeasibility_can_flow_to_strict(self):
        loose = contract()
        strict = copy.deepcopy(loose)
        strict["过界带"][0]["格"] = 1
        band = [("右", "出", "蓝铁块", 1, 3, 3)]
        old = loose, audit.model_key(loose)
        new = strict, audit.model_key(strict, band)
        audit.application(old, new, "证无解", "松键否证")
        with self.assertRaisesRegex(ValueError, "全松键"):
            audit.application(new, old, "证无解", "松键否证")
        with self.assertRaisesRegex(ValueError, "跨不同约束"):
            audit.application(old, new, "证无解", "同键取表")
        with self.assertRaisesRegex(ValueError, "严格不同"):
            audit.application(old, new, "没结论", "松键否证")
        changed = dict(strict, 框=[23, 23, 11, 8])
        with self.assertRaisesRegex(ValueError, "全松键"):
            audit.application(
                old, (changed, audit.model_key(changed, band)), "证无解", "松键否证"
            )

    def test_forced_slots_accounts_for_pins_of_other_goods(self):
        q = contract()
        q["过界带"].append(dict(边="右", 向="进", 货="蓝铁矿", 速=20, 格=2))
        forced = audit.forced_slots(q, [("右", "出", "蓝铁块", 1, 4, 3)])
        self.assertEqual(
            forced,
            {
                ("右", "进", "蓝铁矿", 20, 2): 1,
                **{("右", "出", "蓝铁块", 20, i): 1 for i in (1, 3, 4)},
            },
        )

    def test_empty_segments_cannot_pass_if_true_overlap_has_parts(self):
        q = contract()
        plan = dict(
            父={"框": [23, 23, 20, 8]},
            叶={
                "A": q,
                "B": dict(q, 框=[33, 23, 10, 4]),
                "C": dict(q, 框=[33, 27, 10, 4]),
            },
            线路=[["A", "B", "蓝铁块", 3]],
        )
        condition = audit.model_key(q)
        row = dict(
            叶="A",
            记录="test",
            目标合同=q,
            目标条件=condition,
            目标键=audit.key(condition),
        )
        with self.assertRaisesRegex(ValueError, "真实共边段"):
            audit.target_matches_plan(plan, row, first=True)

    def test_upper_bound_links_accepted_images_and_followup_rounds(self):
        a, rounds, stop, best = base_upper()
        got = audit.upper_bounds(a, rounds, stop, best)
        self.assertEqual(got["上界轨迹"], [100, 90])
        self.assertEqual(got["首拼后继续搜索轮"], 1)
        rounds[1]["父框"][2] = 9
        rounds[1]["面积"] = 90
        with self.assertRaisesRegex(ValueError, "不小于真实上界"):
            audit.upper_bounds(a, rounds, stop, best)

    def test_equal_area_search_improvement_is_rejected(self):
        a, rounds, stop, best = base_upper()
        a[1]["父框"] = a[0]["父框"]
        a[1]["面积"] = 100
        with self.assertRaisesRegex(ValueError, "严格降低"):
            audit.upper_bounds(a, rounds, stop, best)

    def test_zero_valid_case_preserves_actual_round_count(self):
        row = dict(
            轮=1,
            父框=[20, 20, 8, 10],
            面积=80,
            入轮上界=None,
            出轮上界=None,
            状态="定段叶未齐",
            摆出叶数=1,
            叶数=4,
        )
        got = audit.upper_bounds(
            [],
            [row],
            {
                "轮数": 1,
                "最终面积": None,
                "搜索后上界": None,
                "搜索停止原因": "预算到",
            },
            None,
        )
        self.assertEqual(got["上界轨迹"], [])
        self.assertEqual(got["搜索轮"], 1)

    def test_unregistered_complete_simulator_stage_is_detected(self):
        with TemporaryDirectory() as work:
            case = Path(work)
            sealed = case / "轮-00001"
            sealed.mkdir()
            for file in audit.STAGE_FILES:
                (sealed / file).touch()
            with self.assertRaisesRegex(ValueError, "正式图与采用账不合"):
                audit.adopted_folders(case, [])
            self.assertEqual(
                audit.adopted_folders(case, [{"目录": sealed.name}]), [sealed]
            )

    def test_independent_bare_model_needs_wall_and_pole_space(self):
        self.assertEqual(audit.bare_replay(((3, 3, 1),), 4, 3, True), "INFEASIBLE")
        self.assertEqual(audit.bare_replay(((3, 3, 1),), 6, 3, True), "OPTIMAL")

    def test_serialized_native_trial_matches_segment_pins(self):
        q = contract()
        band = [("右", "出", "蓝铁块", 0, 2, 3)]
        trial = copy.deepcopy(q)
        for i, lane in enumerate(trial["过界带"]):
            lane["格"] = i
        audit.native_trial(q, trial, band)
        with TemporaryDirectory() as folder:
            native = Path(folder) / "start"
            text = "10 0 8 3 0\n" + "".join(f"11 9 {i} 1 1 1\n" for i in range(3))
            native.write_text(text)
            audit.native_start(native, trial)
            native.write_text(text.replace("11 9 2", "11 9 7"))
            with self.assertRaisesRegex(ValueError, "给定段内格"):
                audit.native_start(native, trial)
        trial["过界带"][-1]["格"] = 7
        with self.assertRaisesRegex(ValueError, "真实边段配额"):
            audit.native_trial(q, trial, band)

    def test_sample_miss_requires_both_real_call_and_exact_table_entry(self):
        from unittest.mock import patch
        import shared
        import native_leaf
        from leaf_table import LeafTable
        q = contract()
        plan = dict(父=dict(框=q["框"]), 叶={"A":q}, 线路=[["A","右","蓝铁块",3]])
        with TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root/"轮-00001"
            shared.output(folder/"提案.json", plan)
            table = LeafTable(root)
            with patch.object(native_leaf, "_sample_pins", side_effect=native_leaf.SearchMiss("未得新格")):
                table.sample(folder, "A", q, (), 17, 0.2, set(), purpose="对格采样")
            counts, _ = audit.audit_reuse(root)
            self.assertEqual((counts["采样实问"], counts["实问"], counts["表项"]), (1,1,1))
            (root/"表项.jsonl").write_text("")
            with self.assertRaisesRegex(ValueError, "逐笔对应"):
                audit.audit_reuse(root)

    def test_sampled_port_vector_must_differ_from_translated_witness(self):
        import shared
        with TemporaryDirectory() as temp:
            case = Path(temp)
            seen = {"实际格位":[dict(边="右", 向="出", 货="钢块", 速=20, 格=1)]}
            shared.output(case/"原生"/"见证.json", seen)
            shared.output(case/"原生"/"结果.json", {"时限":0.5, "种子":42})
            event = dict(用途="挤压对格采样", 叶="A", 结果="摆出", 记录="原生")
            row = dict(event, 时限=0.5, 种子=42, 新格组=True)
            notes = [dict(方法="紧叶采样", 采样=[row], 紧度序=["A"], 预算秒=0.5)]
            audit.audit_samples(case, [event], notes, 3)
            with self.assertRaisesRegex(ValueError, "已有的端口格组"):
                audit.audit_samples(case, [event], notes, 3, {"A": seen})
            with self.assertRaisesRegex(ValueError, "超出对格预算"):
                audit.audit_samples(case, [event], notes, 1)

    def test_call_phases_split_rounds_from_nested_pressure(self):
        case = Path("case")
        names = [
            "轮-00002/叶调用.jsonl",
            "轮-00003/叶调用.jsonl",
            "轮-00003/快速挤/刀-1/叶调用.jsonl",
            "终局挤/刀-2/叶调用.jsonl",
        ]
        self.assertEqual(
            [audit.request_purpose(case / row, case, 2) for row in names],
            ["首拼前及首拼轮", "首拼后续搜", "快速挤", "终局挤"],
        )


if __name__ == "__main__":
    unittest.main()
