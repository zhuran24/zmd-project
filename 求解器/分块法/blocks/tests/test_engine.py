"""调度出口与搜索树。需实际构造或多线程搜索的用例单标 smoke。"""

from dataclasses import replace
from io import StringIO
import json
import unittest
from unittest.mock import patch

import pytest

from blocks import engine, native, seam, verify
from blocks.cache import Pictures
from blocks.cases import problem
from blocks.contract import (
    BlockContract, Contact, Core, CoreOutput, Count, GridLayout, Pin, Rect,
    Restrictions, Result, Rules, Unit,
)
from blocks.cuts import CutBook
from blocks.engine import Answer, Node, Run, SearchTree, solve
from blocks.partition import Exchange, Region, split
from blocks.policy import Search
from blocks.tests.belt_cases import corridor
from blocks.upper import Choices, Proposal
from blocks.upper.facilities import Position


class Resolution(unittest.TestCase):
    def test_screen_rejects_insufficient_space_with_a_reason(self):
        impossible = BlockContract(
            Rect(10, 10, 5, 4),
            specs=(Count("炼钢块", 2),),
            pins=tuple(
                Pin(
                    i,
                    "左" if i < 2 else "右",
                    "进" if i < 2 else "出",
                    "致密蓝铁粉末" if i < 2 else "钢块",
                    20,
                    10,
                    13,
                )
                for i in range(4)
            ),
        )
        result = solve(impossible, Search(seconds=1))
        self.assertEqual(result.status, "INFEASIBLE")
        self.assertEqual(result.terminal, "PROVEN_INFEASIBLE")
        self.assertTrue(result.answer.result.reason)

    def test_cache_hit_keeps_the_callers_temporary_conditions(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        free = BlockContract(Rect(10, 10, 3, 3))
        trial = free.restrict(Restrictions(forbidden_poles=((10, 10),)))
        with TemporaryDirectory() as folder:
            store = Path(folder)
            self.assertEqual(solve(free, Search(seconds=2), store=store).status, "FEASIBLE")
            receipt = solve(trial, Search(seconds=2), store=store)
        self.assertEqual(receipt.counters["cached"], 1)
        self.assertEqual(receipt.answer.result.temporary, trial.temporary)

    def test_zero_budget_and_task_limit_cannot_prove_impossibility(self):
        q = problem(219)
        report = solve(q, Search(seconds=0))
        self.assertEqual((report.status, report.terminal), ("UNKNOWN", "BUDGET_EXHAUSTED"))
        report = solve(q, Search(seconds=5, task_limit=1, root_count=2))
        self.assertEqual(report.status, "UNKNOWN")
        self.assertEqual(report.terminal, "TASK_LIMIT")
        self.assertEqual(report.tasks, 1)

    def test_cap_only_applies_at_the_specified_depths(self):
        q = problem(219)
        policy = Search(caps=(40, 16))
        self.assertEqual(
            [policy.choices_at(q, depth, Choices()).cap for depth in range(3)],
            [40, 16, None],
        )

    def test_split_is_a_proposal_not_a_proof(self):
        # 两台能在 6×3 分别直出。固定要求两块各 0 台，只有这个实验选择无解。
        p = BlockContract(
            Rect(10, 10, 6, 3),
            specs=(Count("碎源矿", 2),),
            pins=tuple(
                Pin(
                    i,
                    "上" if i < 2 else "下",
                    "进" if i < 2 else "出",
                    "源矿" if i < 2 else "源石粉末",
                    20,
                    10,
                    15,
                )
                for i in range(4)
            ),
        )
        limited = solve(p, Search(seconds=2, root_count=2, caps=(0,), direct=False))
        self.assertEqual(limited.status, "UNKNOWN")
        self.assertEqual(limited.terminal, "NO_MORE_ATTEMPTS")

    def test_explicit_rate_language_remains_in_force(self):
        opt = Choices(all_rates=False, encoding="lanes")
        self.assertEqual(Search().choices_at(problem(18), 0, opt), opt)
        with self.assertRaises(ValueError):
            Choices(encoding="invented")

    @pytest.mark.smoke
    def test_recorded_repeat_proposal_replays_at_the_task_limit(self):
        from blocks.replay import replay_plan

        events = StringIO()
        # 44 台只派三项任务，留下的分法要可独立恢复。
        q = problem(44)
        report = solve(
            q, Search(seconds=4, workers=1, task_limit=3, repeat=True, direct=False), events=events
        )
        self.assertEqual(report.terminal, "TASK_LIMIT")
        rows = [json.loads(x) for x in events.getvalue().splitlines()]
        records = [e for e in rows if e["event"] == "proposal"]
        first = replay_plan(records[0])
        self.assertEqual(first.parent, q)
        self.assertEqual([s.machines for s in first.children], [22, 22])
        starts = [r["task"] for r in rows if r["event"] == "start"]
        stops = [r["task"] for r in rows if r["event"] == "done"]
        self.assertEqual(starts, stops)
        self.assertTrue(all(r["path"].startswith("r") for r in rows))

    @pytest.mark.smoke
    def test_medium_constructor_at_public_entry(self):
        q = problem(18)
        result = solve(
            q,
            Search(
                seconds=10,
                workers=4,
                leaf_workers=3,
                direct_first=24,
                direct_s=6,
                constructor="auto",
                seed=317,
            ),
        )
        self.assertEqual(result.terminal, "SOLVED")
        self.assertEqual(verify.check(q, result.answer.result.layout), "VALID")
        self.assertGreater(result.counters["router_starts"], 0)
        self.assertLessEqual(result.counters["router_starts"], 3 * result.counters["direct"])

    @pytest.mark.smoke
    def test_repeated_siblings_see_new_images_before_paying_for_a_second_search(self):
        q = BlockContract(
            Rect(10, 10, 3, 6),
            specs=(Count("碎源矿", 2),),
            pins=tuple(
                Pin(
                    i,
                    "左" if i < 2 else "右",
                    "进" if i < 2 else "出",
                    "源矿" if i < 2 else "源石粉末",
                    20,
                    10,
                    15,
                )
                for i in range(4)
            ),
        )
        result = solve(
            q,
            Search(
                seconds=4,
                root_count=2,
                repeat=True,
                constructor="python",
                direct_first=1,
                workers=1,
            ),
        )
        self.assertEqual(result.status, "FEASIBLE")
        self.assertEqual(result.counters.get("join"), 1)
        self.assertEqual(result.counters["direct"], 1)
        self.assertEqual(result.counters["cached"], 1)

    @pytest.mark.smoke
    def test_one_block_can_choose_missing_or_movable_position(self):
        cases = [
            BlockContract(Rect(2, 2, 10, 9), reserves=(Rect(2, 2, 1, 1),), core=Core(xy, "左右"))
            for xy in (None, (2, 2))
        ]
        for q in cases:
            with self.subTest(start=q.core.xy):
                answer = solve(q, Search(seconds=2), choices=Choices(move_core=True))
                self.assertEqual(answer.status, "FEASIBLE")
                self.assertEqual(answer.answer.question.core.xy, (3, 2))
        q = BlockContract(
            Rect(10, 10, 9, 6),
            target=(6, 6),
            specs=(Count("炼蓝铁块", 1),),
            pins=(
                Pin(1, "左", "进", "蓝铁矿", 20, 10, 15),
                Pin(2, "上", "出", "蓝铁块", 20, 10, 12),
            ),
        )
        result = solve(q, Search(seconds=3))
        self.assertEqual(result.status, "FEASIBLE")
        self.assertEqual(result.answer.question.reserves[0].area, 36)

    def test_auto_proves_imbalance_before_preparing_any_router(self):
        q = BlockContract(Rect(8, 8, 14, 14), specs=(Count("炼蓝铁块", 1),))
        with patch.object(native, "prepare") as prepare:
            report = solve(q)
        self.assertEqual(report.terminal, "PROVEN_INFEASIBLE")
        self.assertEqual(report.counters["screen"], 1)
        self.assertNotIn("direct", report.counters)
        prepare.assert_not_called()

    def test_an_eligible_cached_picture_never_requires_a_native_build(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from blocks.contract import Power

        q = BlockContract(
            Rect(10, 10, 14, 14), specs=(Count("碎源矿", 1),),
            pins=(Pin(1, "左", "进", "源矿", 20, 11, 11),
                  Pin(2, "右", "出", "源石粉末", 20, 11, 11)),
            power=Power("relaxed_ignore"),
        )
        mill = Unit(("制造", "粉碎机", "右"), (10, 10), "机", "碎源矿")
        belts = tuple(Unit(("传送带", "左", "右"), (x, 11)) for x in range(13, 24))
        image = GridLayout((mill, *belts), (Contact(1, 11, "制造"), Contact(2, 11, "传送带")))
        self.assertTrue(native.eligible(q))
        self.assertTrue(Search().use_router(q, 0))
        with TemporaryDirectory() as directory:
            store = Path(directory)
            with Pictures(store / "search.db") as pictures:
                self.assertTrue(pictures.add(q, image))
            with patch.object(native, "prepare") as prepare:
                report = solve(q, store=store)
        self.assertEqual(report.counters["cached"], 1)
        self.assertEqual(report.answer.result.layout, image)
        prepare.assert_not_called()

    def test_mobility_does_not_erase_unconditional_material_failure(self):
        q = BlockContract(
            Rect(8, 8, 14, 14), specs=(Count("炼蓝铁块", 1),), reserves=(Rect(8, 8, 1, 1),)
        )
        result = solve(q, Search(seconds=1, constructor="python"), choices=Choices(move_reserve=True))
        self.assertEqual(result.terminal, "PROVEN_INFEASIBLE")
        self.assertNotIn("direct", result.counters)

    @pytest.mark.smoke
    def test_free_core_leaves_a_column_for_the_output_belt(self):
        q = BlockContract(
            Rect(2, 2, 10, 9),
            core=Core(None, "左右", (CoreOutput("左", "源矿", 1),)),
            pins=(Pin(0, "左", "出", "源矿", 20, 3, 3),),
            rules=Rules(direct_mode="none"),
        )
        r = solve(
            q,
            Search(seconds=2, task_limit=5, constructor="python"),
            choices=Choices(move_core=True),
        )
        self.assertEqual(r.status, "FEASIBLE")
        self.assertEqual(r.answer.question.core.xy, (3, 2))

    def test_transport_only_neighbour_is_a_real_choice_by_default(self):
        from blocks.upper import Planner

        q = BlockContract(
            Rect(2, 2, 6, 4),
            specs=(Count("炼蓝铁块", 2),),
            pins=tuple(
                Pin(i, side, io, item, 20, x, x)
                for i, (side, io, item, x) in enumerate(
                    (
                        ("上", "进", "蓝铁矿", 3),
                        ("上", "进", "蓝铁矿", 6),
                        ("下", "出", "蓝铁块", 3),
                        ("下", "出", "蓝铁块", 6),
                    )
                )
            ),
        )
        for config, status in (
            (Search(root_count=2), "PROPOSED"),
            (Search(root_count=2, split_machines=True), "EXHAUSTED"),
        ):
            planner = Planner(q, 2, config.choices_at(q, 0, Choices()))
            planner.fix_frames((Rect(2, 2, 6, 3), Rect(2, 5, 6, 1)))
            self.assertEqual(planner.next(budget_s=1).status, status)


@pytest.fixture
def tree():
    """从两秒总预算中先扣去半秒，后续耗时由每项测试自行推进。"""
    with Pictures() as images, CutBook() as book, patch.object(engine, "monotonic") as clock:
        clock.return_value = 100.0
        settings = Search(seconds=2, direct_s=4, join_s=0.25, constructor="python", check_offline=True)
        run = Run(settings, StringIO())
        clock.return_value = 100.5  # 启动后已经过去半秒。
        yield SearchTree(run, book, images, factory=True), clock


def factory_picture():
    q = BlockContract(Rect(0, 0, 70, 70), core=Core((10, 10), "左右"))
    picture = GridLayout((Unit(("协议核心", "左右"), (10, 10), "核心"),), ())
    return Node(q, Choices()), Answer.solved(q, picture)


def rejected(online, offline):
    return dict(
        passed=False,
        status="FAILED" if "FAILED" in (online, offline) else "UNDECIDED",
        online_status=online,
        offline_status=offline,
        reasons=["本次动态检查没有通过"],
    )


@pytest.mark.parametrize("online,offline,calls,size", [
    ("UNDECIDED", "UNDECIDED", 2, 0),
    ("PASSED", "FAILED", 2, 0),
    ("FAILED", "PASSED", 1, 1),
])
def test_only_online_failure_blocks_a_second_submission(tree, online, offline, calls, size):
    search, _ = tree
    node, answer = factory_picture()
    assert search.pictures.add(node.q, answer.result.layout)
    with patch.object(verify, "factory", return_value=rejected(online, offline)) as probe:
        for _ in range(2):
            # 每次访问到首个让出点，处理一张缓存候选，尚未开始下一次搜索。
            assert next(search.visit(node)) is None
    assert probe.call_count == calls
    assert all(c.kwargs["check_offline"] for c in probe.call_args_list)
    assert len(search.failed_images) == size
    assert (answer.result.layout in search.failed_images) == bool(size)


def test_factory_only_receives_time_left_after_parent_recheck(tree):
    search, clock = tree
    node, answer = factory_picture()

    assert search.pictures.add(node.q, answer.result.layout)

    def recheck(question, picture, *, budget_s=10):
        assert (question, picture) == (node.q, answer.result.layout)
        assert budget_s == pytest.approx(1.5)
        clock.return_value += 0.25
        return "VALID"

    with (
        patch.object(verify, "check", side_effect=recheck) as static,
        patch.object(verify, "factory", return_value=rejected("UNDECIDED", "UNDECIDED")) as probe,
    ):
        assert next(search.visit(node)) is None
    static.assert_called_once()
    probe.assert_called_once()
    assert probe.call_args.kwargs["timeout_s"] == pytest.approx(1.25)


def test_lazy_native_build_is_charged_once_outside_both_search_budgets():
    stream = StringIO()
    settings = Search(seconds=2, direct_s=1.75, constructor="native", counts=(), task_limit=3)
    budgets = []

    def prepare():
        # 大于整题的两秒预算，若扣在任务里，首次调用就不再有搜索窗口。
        clock.return_value += 7

    def miss(q, *, budget_s, **kwargs):
        budgets.append(budget_s)
        clock.return_value += 0.5
        return native.Trial(None, 1, "没有找到图")

    with (
        patch.object(engine, "monotonic", return_value=10.0) as clock,
        patch.object(native, "prepare", side_effect=prepare) as build,
        patch.object(native, "construct", side_effect=miss),
    ):
        report = solve(problem(18), settings, events=stream)
    build.assert_called_once()
    assert budgets == pytest.approx([1.75, 1.5])
    assert report.elapsed_s == pytest.approx(1)
    events = list(map(json.loads, stream.getvalue().splitlines()))
    ready, = [e for e in events if e["event"] == "ready"]
    assert "prepare_s" not in ready
    rows = [e for e in events if e["event"] == "done" and e["action"] == "direct"]
    assert [e["elapsed_s"] for e in rows] == pytest.approx([0.5, 0.5])
    assert [e.get("prepare_s", 0) for e in rows] == pytest.approx([7, 0])


def test_direct_respects_total_time_after_placement_search(tree):
    search, clock = tree
    node = Node(corridor(5, 8), Choices())

    def choose(budget_s, seed):
        assert budget_s == pytest.approx(1.5)
        clock.return_value += 0.25
        return Position("CHOSEN", node.q)

    with (
        patch.object(engine.PositionSearch, "choose", side_effect=choose),
        patch.object(engine.lower, "solve", return_value=Result("UNKNOWN")) as solve,
    ):
        assert next(search.direct(node)) is None
    solve.assert_called_once()
    assert solve.call_args.kwargs["budget_s"] == pytest.approx(1.25)


@pytest.mark.parametrize("scope,temporary", [
    ("", Restrictions()),
    ("subset", Restrictions()),
    ("given_contract", Restrictions(pinned=((20, 8),))),
])
def test_direct_rejects_a_proof_of_another_question(tree, scope, temporary):
    search, _ = tree
    node = Node(corridor(5, 8), Choices())
    denial = Result("INFEASIBLE", reason="模拟下层否决", scope=scope, temporary=temporary)
    with patch.object(engine.lower, "solve", return_value=denial) as solve:
        with pytest.raises(ValueError, match="下层否决缺少证明范围或改变了试探前提"):
            next(search.direct(node))
    solve.assert_called_once()
    assert search.cuts.exact == {}


def test_direct_keeps_an_unconditional_proof_on_the_original_question(tree):
    search, _ = tree
    # 同一条直带进 20 出 7，真实下层能证否。直调 direct 避免外层筛查提前返回。
    q = corridor(5, 8)
    q = replace(q, pins=(q.pins[0], replace(q.pins[1], rate=7)))
    answer = next(search.direct(Node(q, Choices())))
    assert answer.result.status == "INFEASIBLE"
    assert answer.result.scope == "given_contract"
    assert search.cuts.exact == {q: answer.result.reason}


def solve_one_plan(plan, *, lower=None):
    """固定上层提案，提交、筛查、定口、子图验证和合图都走 solve。"""
    stream = StringIO()
    policy = Search(
        root_count=len(plan.children), counts=(), constructor="python", direct=lower is not None,
        seconds=3, task_limit=32, join_s=0.25,
    )
    proposals = [Proposal("PROPOSED", plan, 0), Proposal("EXHAUSTED", None, 0)]
    with (
        patch.object(engine.Planner, "next", side_effect=proposals),
        patch.object(engine.lower, "solve", side_effect=lower) as construct,
        patch.object(engine, "monotonic", return_value=100.0),
    ):
        report = solve(plan.parent, policy, events=stream)
    if lower is None:
        construct.assert_not_called()
    return report, list(map(json.loads, stream.getvalue().splitlines()))


def parent_with_forbidden_pole(height):
    # 直拼只需一行；错位场景保留第二行，给定口重摆一次真实的选择。
    q = BlockContract(
        Rect(5, 8, 2, height),
        pins=(Pin(20, "左", "进", "源矿", 20, 8, 7 + height),
              Pin(21, "右", "出", "源矿", 20, 8, 7 + height)),
    ).restrict(Restrictions(forbidden_poles=((5, 8),)))
    return split(q, (Region(Rect(5, 8, 1, height)), Region(Rect(6, 8, 1, height))),
                 (Exchange(0, 1, "源矿", 20, 1),), (0, 1))


def solve_belt_pair(rows):
    plan = parent_with_forbidden_pole(max(rows) - 7)
    seam_id = next(p.id for p in plan.children[0].pins if p.side == "右")
    generated = []

    def construct(q, **_):
        if q.frame == plan.parent.frame:
            return Result("UNKNOWN", temporary=q.temporary)
        # 只规定首次摆哪一行。后续由求解器下发的定口决定。
        row = dict(q.temporary.pinned).get(seam_id, rows[q.frame.x - 5])
        image = GridLayout(
            (Unit(("传送带", "左", "右"), (q.frame.x, row)),),
            tuple(Contact(p.id, row, "传送带") for p in q.pins),
        )
        generated.append((q, image))
        return Result("FEASIBLE", image, temporary=q.temporary)

    try:
        report, events = solve_one_plan(plan, lower=construct)
    except ValueError as exc:
        raise AssertionError("单格直带合图必须保留父题条件并通过复验") from exc
    joins = [e for e in events if e["event"] == "done" and e["action"] == "join"]
    return report, joins, generated


@pytest.mark.parametrize("rows,expected", [((8, 8), ["JOINED"]), ((8, 9), ["CONFLICT", "JOINED"])],
                         ids=["direct", "repin"])
def test_join_keeps_parent_trial_but_not_child_pins(rows, expected):
    parent = parent_with_forbidden_pole(max(rows) - 7).parent
    report, joins, generated = solve_belt_pair(rows)
    assert [j["status"] for j in joins] == expected
    assert len(generated) == len(expected) + 1
    if rows[0] != rows[1]:
        revised, picture = generated[-1]
        assert revised.temporary.pinned
        assert {contact.slot for contact in picture.pins} == {revised.temporary.pinned[0][1]}
    assert report.status == "FEASIBLE"
    assert report.answer.question == parent
    assert report.answer.result.temporary == parent.temporary
    assert verify.check(parent, report.answer.result.layout) == "VALID"


def test_second_child_rejects_plan_before_third_is_started():
    q = BlockContract(
        Rect(5, 8, 12, 3), specs=(Count("碎源矿", 1),),
        pins=(Pin(0, "左", "进", "源矿", 20, 8, 10), Pin(1, "右", "出", "源石粉末", 20, 8, 10)),
    )
    # 第一块只过带。第二块宽 2，容不下唯一一台宽 3 的粉碎机。
    plan = split(
        q,
        (Region(Rect(5, 8, 5, 3)), Region(Rect(10, 8, 2, 3), q.specs), Region(Rect(12, 8, 5, 3))),
        (Exchange(0, 1, "源矿", 20, 1), Exchange(1, 2, "源石粉末", 20, 1)),
        (0, 2),
    )
    report, events = solve_one_plan(plan)
    assert report.status == "UNKNOWN"
    screened = [e["path"] for e in events if e["event"] == "start" and e["action"] == "screen"]
    assert screened == ["r", "r.a1.b0", "r.a1.b1"]
    rejection, = [e for e in events if e["event"] == "reject_plan"]
    assert rejection["child"] == 1
    assert rejection["cancelled"] == [0]
    assert rejection["not_started"] == [2]


def test_merge_retries_the_same_children_after_an_undecided_attempt():
    with (
        patch.object(seam, "select_poles", side_effect=[seam.PoleTimeout("未定"), ()]),
        patch.object(seam, "combine", wraps=seam.combine) as combine,
    ):
        report, joins, generated = solve_belt_pair((8, 8))
    assert [j["status"] for j in joins] == ["UNDECIDED", "JOINED"]
    assert len(generated) == 2
    first, second = combine.call_args_list
    assert first.args[:2] == second.args[:2]
    assert (first.args[2], second.args[2]) == (0.25, 0.5)
    assert report.status == "FEASIBLE"


def test_direct_retries_free_core_only_after_rejecting_one_concrete_pose(tree):
    search, _ = tree
    q = BlockContract(
        Rect(2, 2, 10, 9), core=Core(None, "左右", (CoreOutput("左", "源矿", 1),)),
        pins=(Pin(0, "左", "出", "源矿", 20, 3, 3),), rules=Rules(direct_mode="none"),
    )
    poses = [replace(q, core=replace(q.core, xy=(x, 2))) for x in (2, 3)]
    good = GridLayout(
        (Unit(("协议核心", "左右"), (3, 2), "核心"), Unit(("传送带", "右", "左"), (2, 3))),
        (Contact(0, 3, "传送带"),), opening=(("指向", "核心", "左 1", "源矿"),),
    )
    verify.check(poses[1], good)
    responses = [
        Result("INFEASIBLE", scope="given_contract", reason="第一种位置没有接带空格"),
        Result("FEASIBLE", good),
    ]
    with (
        patch.object(engine, "PositionSearch", autospec=True) as positions,
        patch.object(engine.lower, "solve", side_effect=responses) as solve,
    ):
        source = positions.return_value
        source.choose.side_effect = [Position("CHOSEN", pose) for pose in poses]
        source.reject_current.return_value = True
        attempts = search.direct(Node(q, Choices(move_core=True)))
        ended = object()
        assert next(attempts, ended) is None, "第一种选址失败不应结束整次直摆"
        source.reject_current.assert_called_once_with()
        answer = next(attempts, None)
        assert answer is not None and answer.question == poses[1]
        assert answer.result.layout == good
    assert [c.args[0] for c in solve.call_args_list] == poses
    assert set(search.cuts.exact) == {poses[0]}
