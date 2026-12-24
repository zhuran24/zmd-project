"""针对 blocks.verify 三态超时守卫、环路（独立死环与零回流挂靠环）、七项静态规则直测与合图父题重验的变异守卫测试（#311）。"""
from dataclasses import replace
from unittest.mock import patch
from ortools.sat.python import cp_model as cp
import pytest

from blocks.contract import (
    BlockContract,
    Contact,
    Count,
    GridLayout,
    Net,
    Pin,
    Power,
    Rect,
    Rules,
    Unit,
)
from blocks.verify import VerifyUndecidedError, check, combine, verdict
from blocks.verify.channels import Edge, Node, collapse_chains
from blocks.verify.conservation import _build_flow_context, _constrain_transport_nodes
from blocks.verify.geometry import parse_unit


def test_verify_zero_budget_on_invalid_layout_returns_undecided():
    """#311-3 (M01)：非法图配 budget_s<=0 必须在入口直接判 UNDECIDED，不得继续往下执行而误报 INVALID。"""
    q = BlockContract(
        frame=Rect(10, 10, 3, 3),
        specs=(Count("碎源矿", 1),),
        pins=(Pin(0, "左", "进", "源矿", 20, 11, 11, 11), Pin(1, "右", "出", "源石粉末", 20, 11, 11, 11)),
        power=Power("self_contained"),
    )
    obviously_invalid = GridLayout(units=(), pins=())
    assert verdict(q, obviously_invalid, budget_s=1.0).status == "INVALID"

    res = verdict(q, obviously_invalid, budget_s=0.0)
    assert res.status == "UNDECIDED"
    assert "预算已耗尽" in res.reason
    with pytest.raises(VerifyUndecidedError, match="预算已耗尽"):
        check(q, obviously_invalid, budget_s=0.0)


def test_verify_conservation_cp_unknown_returns_undecided():
    """#311-3 (M15)：守恒 CP-SAT 返回 UNKNOWN 时必须返回 UNDECIDED / 抛 VerifyUndecidedError，不得混淆为 ValueError。"""
    q = BlockContract(
        frame=Rect(10, 10, 2, 1),
        pins=(Pin(0, "左", "进", "源矿", 20, 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    valid_layout = GridLayout(
        units=(Unit(("传送带", "左", "右"), (10, 10)), Unit(("传送带", "左", "右"), (11, 10))),
        pins=(Contact(0, 10, "传送带"), Contact(1, 10, "传送带")),
    )
    with patch("blocks.verify.conservation.cp.CpSolver.solve", return_value=cp.UNKNOWN):
        res = verdict(q, valid_layout, budget_s=5.0)
        assert res.status == "UNDECIDED"
        assert "未决" in res.reason
        with pytest.raises(VerifyUndecidedError, match="未决"):
            check(q, valid_layout, budget_s=5.0)


def _disconnected_loop_fixture() -> tuple[BlockContract, tuple[Unit, ...], tuple[Contact, ...]]:
    q = BlockContract(
        frame=Rect(10, 10, 3, 3),
        pins=(Pin(0, "左", "进", "源矿", 10, 10, 10, 10), Pin(1, "右", "出", "源矿", 10, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    units = (
        Unit(("传送带", "左", "右"), (10, 10)),
        Unit(("传送带", "左", "右"), (11, 10)),
        Unit(("传送带", "左", "右"), (12, 10)),
        Unit(("传送带", "下", "右"), (10, 11)),
        Unit(("传送带", "左", "下"), (11, 11)),
        Unit(("传送带", "上", "左"), (11, 12)),
        Unit(("传送带", "右", "上"), (10, 12)),
    )
    contacts = (Contact(0, 10, "传送带"), Contact(1, 10, "传送带"))
    return q, units, contacts


def test_disconnected_four_cell_loop_without_nets_is_rejected():
    """#311-4 (M11)：合法通路旁另摆一个四格独立死环（无 nets）必须判 INVALID。"""
    q, units, contacts = _disconnected_loop_fixture()
    res = verdict(q, GridLayout(units=units, pins=contacts))
    assert res.status == "INVALID"
    assert "无法通达有效终点" in res.reason


def test_disconnected_four_cell_loop_with_nets_is_rejected():
    """#311-4 (M11)：合法通路旁另摆一个四格独立死环（带主路 nets）同样必须判 INVALID。"""
    q, units, contacts = _disconnected_loop_fixture()
    nets = (Net("pin:0", "pin:1", "源矿", 10, ((10, 10), (11, 10), (12, 10))),)
    res = verdict(q, GridLayout(units=units, pins=contacts, nets=nets))
    assert res.status == "INVALID"
    assert "无法通达有效终点" in res.reason


def test_collapse_chains_rejects_isolated_belt_ring():
    """#311-4 (M14)：collapse_chains 遇到未通终端的四格闭合传送带环时必须抛独立闭合死环错误。"""
    ring_units = (
        Unit(("传送带", "下", "右"), (0, 0)),
        Unit(("传送带", "左", "下"), (1, 0)),
        Unit(("传送带", "上", "左"), (1, 1)),
        Unit(("传送带", "右", "上"), (0, 1)),
    )
    pieces = tuple(parse_unit(i, u) for i, u in enumerate(ring_units))
    edges = tuple(
        Edge(Node("piece", i), Node("piece", (i + 1) % 4), pieces[i].ports[1], pieces[(i + 1) % 4].ports[0])
        for i in range(4)
    )
    with pytest.raises(ValueError, match="存在独立闭合运输死环"):
        collapse_chains(pieces, edges)


def test_attached_loop_zero_backflow_consistency_and_dag_rank_constraint():
    """#311-4 & #318 (M16)：挂靠环零回流与无标注均合法、正回流被拒；底层 DAG 秩约束禁正环、放行零回边。"""
    q = BlockContract(
        frame=Rect(10, 10, 3, 3),
        pins=(Pin(0, "左", "进", "源矿", 10, 10, 10, 10), Pin(1, "右", "出", "源矿", 10, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    units = (
        Unit(("传送带", "左", "右"), (10, 10)),
        Unit(("汇流器", "右"), (11, 10), "mg1"),
        Unit(("分流器", "左"), (12, 10), "sp1"),
        Unit(("传送带", "上", "左"), (12, 11)),
        Unit(("传送带", "右", "上"), (11, 11)),
    )
    contacts = (Contact(0, 10, "传送带"), Contact(1, 10, "分流器"))
    zero_backflow_nets = (
        Net("pin:0", "mg1", "源矿", 10, ((10, 10), (11, 10))),
        Net("mg1", "sp1", "源矿", 10, ((11, 10), (12, 10))),
        Net("sp1", "pin:1", "源矿", 10, ((12, 10),)),
    )
    assert verdict(q, GridLayout(units, contacts)).status == "VALID"
    assert verdict(q, GridLayout(units, contacts, nets=zero_backflow_nets)).status == "VALID"

    pieces = tuple(parse_unit(i, u) for i, u in enumerate(units))
    flow_edges = (
        Edge(Node("pin_in", 0), Node("piece", 1)),
        Edge(Node("piece", 1), Node("piece", 2)),
        Edge(Node("piece", 2), Node("pin_out", 1)),
        Edge(Node("piece", 2), Node("piece", 1)),
    )
    for back_rate, allowed in ((5, (cp.INFEASIBLE,)), (0, (cp.OPTIMAL, cp.FEASIBLE))):
        m = cp.CpModel()
        ctx = _build_flow_context(q, m, flow_edges, None)
        _constrain_transport_nodes(m, ctx, pieces, include_pass_nodes=False)
        it_i = ctx.item_idx["源矿"]
        for e_i, r in enumerate((10, 10 + back_rate, 10, back_rate)):
            m.add(ctx.edge_rate[e_i][it_i] == r)
            m.add(ctx.edge_total[e_i] == r)
        assert cp.CpSolver().solve(m) in allowed


def _direct_rule_cases() -> list[tuple[str, BlockContract, BlockContract, GridLayout, str]]:
    m_unit = (Unit(("制造", "粉碎机", "右"), (10, 10), "m_0", "碎源矿"),)
    m_pins = (Pin(0, "左", "进", "源矿", 20, 11, 11, 11), Pin(1, "右", "出", "源石粉末", 20, 11, 11, 11))
    m_q_ok = BlockContract(Rect(10, 10, 3, 3), specs=(Count("碎源矿", 1),), pins=m_pins, power=Power("relaxed_ignore"))
    m_lay = GridLayout(m_unit, (Contact(0, 11, "制造"), Contact(1, 11, "制造")))

    br_pins = (Pin(0, "左", "进", "源矿", 20, 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10, 10))
    br_q_ok = BlockContract(Rect(10, 10, 1, 1), pins=br_pins, power=Power("relaxed_ignore"))
    br_lay = GridLayout((Unit(("桥接器", "右"), (10, 10)),), (Contact(0, 10, "桥接器"), Contact(1, 10, "桥接器")))

    dup_q_bad = BlockContract(
        Rect(10, 10, 1, 1),
        pins=(Pin(0, "左", "进", "源矿", 10, 10, 10, 10), Pin(1, "左", "进", "源矿", 10, 10, 10, 10), Pin(2, "右", "出", "源矿", 20, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    dup_lay = GridLayout((Unit(("桥接器", "右"), (10, 10)),), (Contact(0, 10, "桥接器"), Contact(1, 10, "桥接器"), Contact(2, 10, "桥接器")))

    pole_q_ok = BlockContract(Rect(10, 10, 2, 2), power=Power("self_contained"))
    pole_lay = GridLayout((Unit(("供电桩",), (10, 10)),), (), poles=((10, 10),))

    hl_pins = (Pin(0, "左", "进", "砂叶", 10, 11, 11, 11), *(Pin(1 + i, "右", "出", "砂叶粉末", 10, 10 + i, 10 + i, 10 + i) for i in range(3)))
    hl_q_ok = BlockContract(Rect(10, 10, 3, 3), specs=(Count("砂叶半载粉碎", 1),), pins=hl_pins, power=Power("relaxed_ignore"), rules=Rules(half_leaf_three_way=True))
    hl_lay = GridLayout((Unit(("制造", "粉碎机", "右"), (10, 10), "m_0", "砂叶半载粉碎"),), (Contact(0, 11, "制造"), *(Contact(1 + i, 10 + i, "制造") for i in range(3))))

    return [
        ("power_coverage", replace(m_q_ok, power=Power("self_contained")), m_q_ok, m_lay, "未被任何合法供电桩覆盖"),
        ("forbidden_mouth", replace(m_q_ok, rules=Rules(forbid_mouth_cells=((12, 11, "右"),))), m_q_ok, m_lay, "禁口 (12, 11, '右') 上出现了非运输刚体端口"),
        ("boundary_bridge", replace(br_q_ok, rules=Rules(allow_boundary_bridge=False)), br_q_ok, br_lay, "边界规则禁止桥接器在边口"),
        ("bridge_same_dir_pins", dup_q_bad, br_q_ok, dup_lay, "重复分配了多条同向过界带"),
        ("forbidden_pole", replace(pole_q_ok, power=Power("self_contained", forbidden=((10, 10),))), pole_q_ok, pole_lay, "使用了被禁止的供电桩"),
        ("half_leaf_three_way", replace(hl_q_ok, rules=Rules(half_leaf_three_way=False)), hl_q_ok, hl_lay, "不满足题目物料速率守恒或端口配额约束"),
    ]


@pytest.mark.parametrize("case_id,bad_q,good_q,layout,expected_reason", _direct_rule_cases(), ids=lambda x: x if isinstance(x, str) else "")
def test_verify_direct_rule_counterexamples_return_invalid_with_exact_reason(
    case_id: str, bad_q: BlockContract, good_q: BlockContract, layout: GridLayout, expected_reason: str
):
    """#311-5 (M03..M07, M18)：参数化最小反例直调 verdict，断言 INVALID 与精确原因词，且单条件放宽后为 VALID。"""
    if case_id != "bridge_same_dir_pins":
        assert verdict(good_q, layout).status == "VALID"
    res = verdict(bad_q, layout)
    assert res.status == "INVALID", f"{case_id} 未拦截"
    assert expected_reason in res.reason


def test_verify_direct_channel_rate_cap_20_counterexample():
    """#311-5 (M13, channels.py:307)：两条速率 15 的 Net 共用同一物理通道累计 30 > 20 时，直调 verdict 精确报超过上限 20。"""
    q = BlockContract(
        frame=Rect(10, 10, 3, 2),
        pins=(
            Pin(0, "左", "进", "源矿", 15, 10, 10, 10),
            Pin(1, "左", "进", "源矿", 15, 11, 11, 11),
            Pin(2, "右", "出", "源矿", 15, 10, 10, 10),
            Pin(3, "右", "出", "源矿", 15, 11, 11, 11),
        ),
        power=Power("relaxed_ignore"),
    )
    units = (
        Unit(("传送带", "左", "右"), (10, 10)),
        Unit(("传送带", "左", "右"), (10, 11)),
        Unit(("汇流器", "右"), (11, 10), "mg1"),
        Unit(("传送带", "左", "上"), (11, 11)),
        Unit(("分流器", "左"), (12, 10), "sp1"),
        Unit(("传送带", "上", "右"), (12, 11)),
    )
    contacts = (Contact(0, 10, "传送带"), Contact(1, 11, "传送带"), Contact(2, 10, "分流器"), Contact(3, 11, "传送带"))
    nets = (
        Net("pin:0", "mg1", "源矿", 15, ((10, 10), (11, 10))),
        Net("pin:1", "mg1", "源矿", 15, ((10, 11), (11, 11), (11, 10))),
        Net("mg1", "sp1", "源矿", 15, ((11, 10), (12, 10))),
        Net("mg1", "sp1", "源矿", 15, ((11, 10), (12, 10))),
        Net("sp1", "pin:2", "源矿", 15, ((12, 10),)),
        Net("sp1", "pin:3", "源矿", 15, ((12, 10), (12, 11))),
    )
    res = verdict(q, GridLayout(units, contacts, nets=nets))
    assert res.status == "INVALID"
    assert "超过上限 20" in res.reason


def test_combine_rechecks_merged_layout_against_parent_reserves_and_forbidden_poles():
    """#311-6 (combine.py:58)：两个子块各自 VALID，但合并后违反父题 reserves 或禁桩时，combine 必须抛错拦截。"""
    c0 = BlockContract(Rect(10, 10, 2, 1), pins=(Pin(0, "左", "进", "源矿", 20, 10, 10, 10), Pin(9, "右", "出", "源矿", 20, 10, 10, 10)), power=Power("relaxed_ignore"))
    c1 = BlockContract(Rect(12, 10, 2, 1), pins=(Pin(9, "左", "进", "源矿", 20, 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10, 10)), power=Power("relaxed_ignore"))
    l0 = GridLayout((Unit(("传送带", "左", "右"), (10, 10)), Unit(("传送带", "左", "右"), (11, 10))), (Contact(0, 10, "传送带"), Contact(9, 10, "传送带")))
    l1 = GridLayout((Unit(("传送带", "左", "右"), (12, 10)), Unit(("传送带", "左", "右"), (13, 10))), (Contact(9, 10, "传送带"), Contact(1, 10, "传送带")))
    assert check(c0, l0) == "VALID" and check(c1, l1) == "VALID"

    p_base = BlockContract(Rect(10, 10, 4, 1), pins=(Pin(0, "左", "进", "源矿", 20, 10, 10, 10), Pin(1, "右", "出", "源矿", 20, 10, 10, 10)), power=Power("relaxed_shared_pool"))
    assert combine(p_base, (c0, c1), (l0, l1), ()) is not None

    with pytest.raises(ValueError, match="保留空地"):
        combine(replace(p_base, reserves=(Rect(11, 10, 1, 1),)), (c0, c1), (l0, l1), ())
    with pytest.raises(ValueError, match="被禁止的供电桩"):
        combine(replace(p_base, power=Power("relaxed_shared_pool", forbidden=((10, 11),))), (c0, c1), (l0, l1), ((10, 11),))
