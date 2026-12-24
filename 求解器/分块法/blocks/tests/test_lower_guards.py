"""针对 blocks.lower 三态收口守门（verdict.decide 必过 verify）与未完备搜索禁签无解（exact/placement/router）的变异守卫测试（#311）。"""
from time import monotonic
from unittest.mock import patch
from ortools.sat.python import cp_model as cp

from blocks.contract import (
    BlockContract,
    Contact,
    Count,
    GridLayout,
    Pin,
    Power,
    Rect,
    Unit,
)
from blocks.lower import solve
from blocks.lower.exact_cpsat import solve_exact
from blocks.lower.placement import PlacementEnumerator
from blocks.lower.router import solve_with_router
from blocks.lower.verdict import Attempt, decide
from blocks.verify import VerifyUndecidedError


def _two_cell_belt_contract() -> tuple[BlockContract, GridLayout]:
    q = BlockContract(
        frame=Rect(10, 10, 2, 1),
        pins=(Pin(0, "左", "进", "源矿", 20, 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    ok = GridLayout(
        units=(Unit(("传送带", "左", "右"), (10, 10)), Unit(("传送带", "左", "右"), (11, 10))),
        pins=(Contact(0, 10, "传送带"), Contact(1, 10, "传送带")),
    )
    return q, ok


def test_decide_rejects_invalid_candidate_to_unknown_even_before_exhausted():
    """#311-1 (M24, M25)：decide 收到非法候选图时必须经 verify.check 拦截并回 UNKNOWN（含 rejected_candidate），即使后续跟有 EXHAUSTED 也不得误报 FEASIBLE 或 INFEASIBLE。"""
    q, _ = _two_cell_belt_contract()
    bad_layout = GridLayout(units=(), pins=())

    res_single = decide(q, (Attempt("LAYOUT", bad_layout, True, "bad_gen"),))
    assert res_single.status == "UNKNOWN"
    assert "rejected_candidate(bad_gen)" in res_single.reason

    res_followed = decide(
        q,
        (
            Attempt("LAYOUT", bad_layout, True, "bad_gen"),
            Attempt("EXHAUSTED", None, True, "exhausted_after"),
        ),
    )
    assert res_followed.status == "UNKNOWN"
    assert "rejected_candidate(bad_gen)" in res_followed.reason


def test_decide_incomplete_exhausted_space_returns_unknown():
    """#311-1：Attempt('EXHAUSTED', complete_space=False) 代表未覆盖完备搜索空间，decide 必须返回 UNKNOWN。"""
    q, _ = _two_cell_belt_contract()
    res = decide(q, (Attempt("EXHAUSTED", None, complete_space=False, tag="partial_space"),))
    assert res.status == "UNKNOWN"
    assert res.reason == "partial_space"


def test_decide_verify_undecided_or_expired_deadline_returns_unknown():
    """#311-1：候选图核验遇到截止时间耗尽或 VerifyUndecidedError 时，decide 必须返回 UNKNOWN。"""
    q, ok_layout = _two_cell_belt_contract()
    expired = decide(
        q,
        (Attempt("LAYOUT", ok_layout, True, "late_gen"), Attempt("EXHAUSTED", None, True, "after")),
        deadline=monotonic() - 1.0,
    )
    assert expired.status == "UNKNOWN"
    assert "verify_budget_exhausted(late_gen)" in expired.reason

    with patch("blocks.lower.verdict.check", side_effect=VerifyUndecidedError("cp timeout")):
        undec = decide(
            q,
            (Attempt("LAYOUT", ok_layout, True, "slow_verify"), Attempt("EXHAUSTED", None, True, "after")),
        )
        assert undec.status == "UNKNOWN"
        assert "verify_undecided(slow_verify)" in undec.reason


def test_exact_cpsat_solver_unknown_returns_incomplete_attempt():
    """#311-2 (M28, exact_cpsat.py:112)：exact_cpsat 求解超时返回 cp.UNKNOWN 时必须产 INCOMPLETE(False)，绝不签 INFEASIBLE。"""
    q, _ = _two_cell_belt_contract()
    with (
        patch("blocks.lower.solve.check_necessary", return_value=None),
        patch("blocks.lower.exact_cpsat.cp.CpSolver.solve", return_value=cp.UNKNOWN),
    ):
        att = solve_exact(q, monotonic() + 5.0)
        assert att == Attempt("INCOMPLETE", None, False, "exact_cpsat_timeout")

        res = solve(q, budget_s=5.0)
        assert res.status == "UNKNOWN"
        assert res.reason == "exact_cpsat_timeout"


def test_placement_infeasible_after_adding_cut_returns_incomplete_attempt():
    """#311-2 (M29, placement.py:79)：加过至少一条摆位割（cuts_added>=1）后遇到 cp.INFEASIBLE，必须回 INCOMPLETE(False)。"""
    q_unique = BlockContract(
        frame=Rect(10, 10, 3, 3),
        specs=(Count("碎源矿", 1),),
        pins=(Pin(0, "左", "进", "源矿", 20, 10, 12), Pin(1, "右", "出", "源石粉末", 20, 10, 12)),
        power=Power("relaxed_ignore"),
    )
    enumerator = PlacementEnumerator(q_unique, monotonic() + 5.0)
    first = enumerator.next_candidate()
    assert not isinstance(first, Attempt)

    enumerator.forbid_candidate(first)
    assert enumerator.cuts_added == 1

    second = enumerator.next_candidate()
    assert second == Attempt("INCOMPLETE", None, False, "placement_cuts_exhausted")


def test_router_clock_exhausted_after_failed_route_returns_incomplete_attempt():
    """#311-2 (M30, router.py:74)：单次走线失败加割后截止时钟耗尽时，solve_with_router 必须回 INCOMPLETE(False)。"""
    q_two = BlockContract(
        frame=Rect(10, 10, 4, 3),
        specs=(Count("碎源矿", 1),),
        pins=(Pin(0, "左", "进", "源矿", 20, 10, 12), Pin(1, "右", "出", "源石粉末", 20, 10, 12)),
        power=Power("relaxed_ignore"),
    )
    clock_ticks = iter((100.0, 100.1, 105.0))
    with (
        patch("blocks.lower.router.monotonic", side_effect=lambda: next(clock_ticks)),
        patch("blocks.lower.placement.monotonic", return_value=100.0),
        patch("blocks.lower.shared.monotonic", return_value=100.0),
        patch("blocks.lower.router._route_candidate", return_value=None),
    ):
        att = solve_with_router(q_two, 101.0)
    assert att == Attempt("INCOMPLETE", None, False, "router_budget_exhausted")
