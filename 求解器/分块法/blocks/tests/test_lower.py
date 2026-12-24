"""针对 blocks.lower.solve 的完备性、交叉反例（墙槽/框外压口/成品先分后汇/临时限制保留）与大块走线测试。"""
from dataclasses import replace
from time import monotonic
from unittest.mock import patch

import pytest

from blocks.contract import (
    BlockContract,
    Count,
    Pin,
    Power,
    Rect,
    Restrictions,
    Rules,
    Wall,
)
from blocks.lower import prefers_exact, solve
from blocks.lower.router import solve_with_router
from blocks.verify import check


def test_product_passthrough_split_remerge_6x3_is_feasible():
    """try_product 反例：6×3 块内两条竖向源矿阻路，水平胶囊(10)在 allow_product_merge=True 时精确先分后汇出图。"""
    q = BlockContract(
        frame=Rect(10, 10, 6, 3),
        pins=(
            Pin(0, "上", "进", "源矿", 20, 11, 11, 11),
            Pin(1, "下", "出", "源矿", 20, 11, 11, 11),
            Pin(2, "上", "进", "源矿", 20, 14, 14, 14),
            Pin(3, "下", "出", "源矿", 20, 14, 14, 14),
            Pin(4, "左", "进", "精选荞愈胶囊", 10, 11, 11, 11),
            Pin(5, "右", "出", "精选荞愈胶囊", 10, 11, 11, 11),
        ),
        power=Power("relaxed_ignore"),
        rules=Rules(allow_product_merge=True),
    )
    res = solve(q, budget_s=10.0)
    assert res.status == "FEASIBLE"
    assert res.layout is not None
    assert check(q, res.layout) == "VALID"


def test_17x3_steel_bottle_full_height_partition_infeasible():
    """17×3 窄条内 3 台炼钢块 + 1 台钢瓶满载（进料需 40 钢块，被 3×3 实心机身隔断），完备证明 INFEASIBLE。"""
    q = BlockContract(
        frame=Rect(10, 10, 17, 3),
        specs=(Count("炼钢块", 3), Count("钢瓶满载", 1)),
        pins=(
            Pin(0, "上", "进", "致密蓝铁粉末", 20, 10, 26),
            Pin(1, "上", "进", "致密蓝铁粉末", 20, 10, 26),
            Pin(2, "上", "进", "致密蓝铁粉末", 20, 10, 26),
            Pin(3, "下", "出", "钢块", 20, 10, 26),
            Pin(4, "下", "出", "钢质瓶", 20, 10, 26),
        ),
        power=Power("relaxed_ignore"),
    )
    res = solve(q, budget_s=10.0)
    assert res.status == "INFEASIBLE"
    assert res.scope == "given_contract"


def test_idle_wall_slot_blocks_machine_and_preserves_feasibility_when_widened():
    """try_walls 反例：闲置墙口槽占据 1×3 空间使 3×3 框放不下 3×3 机器（INFEASIBLE），拓宽到 4×3 后可行。"""
    tight = BlockContract(
        frame=Rect(0, 10, 3, 3),
        specs=(Count("碎源矿", 1),),
        walls=(Wall("左", 10, None),),
        pins=(Pin(0, "上", "进", "源矿", 20, 0, 2), Pin(1, "下", "出", "源石粉末", 20, 0, 2)),
        power=Power("relaxed_ignore"),
    )
    r_tight = solve(tight, budget_s=5.0)
    assert r_tight.status == "INFEASIBLE"
    assert r_tight.scope == "given_contract"

    wide = BlockContract(
        frame=Rect(0, 10, 4, 3),
        specs=(Count("碎源矿", 1),),
        walls=(Wall("左", 10, None),),
        pins=(Pin(0, "上", "进", "源矿", 20, 0, 3), Pin(1, "下", "出", "源石粉末", 20, 0, 3)),
        power=Power("relaxed_ignore"),
    )
    r_wide = solve(wide, budget_s=5.0)
    assert r_wide.status == "FEASIBLE"
    assert r_wide.layout is not None
    assert check(wide, r_wide.layout) == "VALID"


def test_temporary_restrictions_preserved_on_infeasible_and_external_pole_blocks_pin():
    """try_poles & try_cache 反例：临时限制钉口+必选框外桩压住口外邻格时判无解，且 Result.temporary 原样保留不可升级。"""
    base = BlockContract(
        frame=Rect(10, 10, 4, 4),
        specs=(Count("碎蓝铁块", 1),),
        pins=(Pin(0, "左", "进", "蓝铁块", 20, 10, 13), Pin(1, "右", "出", "蓝铁粉末", 20, 10, 13)),
        power=Power("relaxed_shared_pool"),
    )
    restricted = base.restrict(Restrictions(pinned=((0, 11),), required_poles=((8, 10),)))

    res = solve(restricted, budget_s=5.0)
    assert res.status == "INFEASIBLE"
    assert res.scope == "given_contract"
    assert res.temporary == restricted.temporary

    res_base = solve(base, budget_s=8.0)
    assert res_base.status == "FEASIBLE"
    assert res_base.layout is not None
    assert check(base, res_base.layout) == "VALID"


def test_bidirectional_boundary_bridges_solved():
    """单格公边一进一出反向穿越在允许贴边桥时可由桥接器摆通（#218）。"""
    q = BlockContract(
        frame=Rect(10, 10, 2, 1),
        pins=(
            Pin(0, "左", "进", "源矿", 20, 10, 10, 10),
            Pin(1, "左", "出", "蓝铁矿", 20, 10, 10, 10),
            Pin(2, "右", "出", "源矿", 20, 10, 10, 10),
            Pin(3, "右", "进", "蓝铁矿", 20, 10, 10, 10),
        ),
        power=Power("relaxed_ignore"),
    )
    res = solve(q, budget_s=5.0)
    assert res.status == "FEASIBLE"
    assert res.layout is not None
    assert check(q, res.layout) == "VALID"

    no_bridge = replace(q, rules=Rules(allow_boundary_bridge=False))
    assert solve(no_bridge, budget_s=5.0).status == "INFEASIBLE"


def test_solve_zero_budget_returns_unknown():
    """零预算下 lower.solve 必须立即返回 UNKNOWN，不得误报 INFEASIBLE。"""
    q = BlockContract(
        frame=Rect(10, 10, 14, 14),
        specs=(Count("炼蓝铁块", 2), Count("碎蓝铁块", 2)),
        pins=(Pin(0, "左", "进", "蓝铁矿", 20, 10, 23), Pin(1, "右", "出", "蓝铁粉末", 20, 10, 23)),
        power=Power("self_contained"),
    )
    assert solve(q, budget_s=0.0).status == "UNKNOWN"


@pytest.mark.smoke
def test_large_area_block_routes_via_placement_and_router():
    """面积 > 180 的自包含供电多机块走 placement + router 求解并经 verify.check 守门（单一默认种子与充裕时限）。"""
    q_fast = BlockContract(
        frame=Rect(10, 10, 19, 10),
        specs=(Count("碎蓝铁块", 1),),
        pins=(Pin(0, "左", "进", "蓝铁块", 20, 10, 19), Pin(1, "右", "出", "蓝铁粉末", 20, 10, 19)),
        power=Power("self_contained"),
    )
    assert prefers_exact(q_fast) is False
    r_fast = solve(q_fast, budget_s=10.0)
    assert r_fast.status == "FEASIBLE"
    assert r_fast.layout is not None and check(q_fast, r_fast.layout) == "VALID"

    q_14 = BlockContract(
        frame=Rect(10, 10, 14, 14),
        specs=(Count("炼蓝铁块", 2), Count("碎蓝铁块", 2)),
        pins=(
            Pin(0, "左", "进", "蓝铁矿", 20, 10, 23),
            Pin(1, "左", "进", "蓝铁矿", 20, 10, 23),
            Pin(2, "右", "出", "蓝铁粉末", 20, 10, 23),
            Pin(3, "右", "出", "蓝铁粉末", 20, 10, 23),
        ),
        power=Power("self_contained"),
    )
    res = solve(q_14, budget_s=15.0)
    assert res.status == "FEASIBLE"
    assert res.layout is not None and check(q_14, res.layout) == "VALID"


def test_idle_wall_allows_target_and_reserve_empty_rect_overlap():
    """闲置墙口槽不占实物格，允许与 target / reserves 空地重叠（#249）。"""
    q = BlockContract(frame=Rect(0, 0, 6, 6), walls=(Wall("左", 0),), target=(6, 6))
    res = solve(q, budget_s=2.0)
    assert res.status == "FEASIBLE"
    assert res.layout is not None
    assert check(q, res.layout) == "VALID"


def test_direct_out_left_wall_1x3_is_feasible():
    """1×3 左墙取货口顶线直出不被 necessary 误判无解（#239-5）。"""
    q_wall = BlockContract(
        frame=Rect(0, 10, 1, 3),
        walls=(Wall("左", 10, "源矿"),),
        pins=(Pin(0, "右", "出", "源矿", 20, 11, 11, 11),),
        power=Power("relaxed_ignore"),
    )
    rw = solve(q_wall, budget_s=2.0)
    assert rw.status == "FEASIBLE"
    assert rw.layout is not None and check(q_wall, rw.layout) == "VALID"


def test_planter_automatically_emits_seed_opening_command():
    """种植机出图自动生成投种开局指令并通过验图（#252）。"""
    q_plant = BlockContract(
        frame=Rect(8, 8, 5, 5),
        specs=(Count("砂叶整圈种植", 1),),
        pins=(Pin(0, "左", "进", "砂叶种子", 20, 10, 10, 10), Pin(1, "右", "出", "砂叶", 20, 10, 10, 10)),
        power=Power("relaxed_ignore"),
    )
    rp = solve(q_plant, budget_s=2.0)
    assert rp.status == "FEASIBLE"
    assert rp.layout is not None
    assert ("放货", "m_0", "砂叶种子", 20) in rp.layout.opening
    assert check(q_plant, rp.layout) == "VALID"


def test_half_leaf_three_way_rule_toggles_lower_feasibility():
    """half_leaf_three_way=False 禁三口均分出粉并完备报 INFEASIBLE，开启后可行（#265）。"""
    q_three = BlockContract(
        frame=Rect(8, 8, 3, 3),
        specs=(Count("砂叶半载粉碎", 1),),
        pins=(
            Pin(0, "左", "进", "砂叶", 10, 8, 10),
            *(Pin(1 + i, "右", "出", "砂叶粉末", 10, 8, 10) for i in range(3)),
        ),
        rules=Rules(half_leaf_three_way=False),
        power=Power("relaxed_ignore"),
    )
    assert prefers_exact(q_three) is True
    r_off = solve(q_three, budget_s=3.0)
    assert r_off.status == "INFEASIBLE"
    assert r_off.scope == "given_contract"
    assert solve(replace(q_three, rules=Rules(half_leaf_three_way=True)), budget_s=3.0).status == "FEASIBLE"


def test_router_handles_dual_direct_rigid_pins():
    """3×3 双直连块直接走 router 须扣减刚体进出支路需求并成功返回（#241-1）。"""
    q_dual = BlockContract(
        frame=Rect(10, 10, 3, 3),
        specs=(Count("碎源矿", 1),),
        pins=(Pin(0, "左", "进", "源矿", 20, 10, 12), Pin(1, "右", "出", "源石粉末", 20, 10, 12)),
        power=Power("relaxed_ignore"),
    )
    att_dual = solve_with_router(q_dual, monotonic() + 3.0)
    assert att_dual.layout is not None
    assert check(q_dual, att_dual.layout) == "VALID"


def test_router_avoids_selected_target_empty_rect():
    """6×6 含 3×5 目标空地：placement 将选定 target_rect 传给 router 避让走线（#261-3）。"""
    q_target = BlockContract(
        frame=Rect(10, 10, 6, 6),
        specs=(Count("碎源矿", 1),),
        pins=(Pin(0, "左", "进", "源矿", 20, 10, 15), Pin(1, "右", "出", "源石粉末", 20, 10, 15)),
        target=(3, 5),
        power=Power("relaxed_ignore"),
    )
    att_target = solve_with_router(q_target, monotonic() + 3.0)
    assert att_target.layout is not None
    assert check(q_target, att_target.layout) == "VALID"


def test_vacant_block_builds_only_required_poles_without_routing():
    """没有设施或过界带时，必留桩仍要施工，空地仍要复验。"""
    plain = BlockContract(frame=Rect(48, 29, 12, 2), power=Power("self_contained"))
    reserved = replace(plain, reserves=(Rect(50, 29, 10, 2),))
    fixed = reserved.restrict(Restrictions(required_poles=((48, 29),)))
    with patch("blocks.lower.solve.solve_exact", side_effect=AssertionError("空地没有布线决策")):
        for q in (plain, fixed):
            result = solve(q, budget_s=1)
            assert result.status == "FEASIBLE"
            assert result.temporary == q.temporary
            assert result.layout is not None
            assert result.layout.poles == q.power.fixed
            assert tuple(unit.xy for unit in result.layout.units) == q.power.fixed
            assert check(q, result.layout) == "VALID"
