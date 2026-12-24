"""用可手算的局部状态核对锚点、带速标签和 C++ 朝向。"""

import pytest

from blocks.cases import problem
from blocks.contract import BlockContract, Core, CoreOutput, Count, Pin, Rect, Wall
from blocks.native.min_assignment import min_cost_bipartite_assign
from blocks.native.network import network
from blocks.native.placement import _fixed_grid, positions
from blocks.native.protocol import save_state, solution
from blocks.native.state import Body, Network, SearchMiss, Wire


def test_wall_rotated_once_and_pinned_edge_does_not_take_land(tmp_path):
    q = BlockContract(
        Rect(0, 12, 8, 6),
        walls=(Wall("左", 12), Wall("左", 15)),
        quota=(Count("源矿", 1),),
        pins=(Pin(3, "右", "出", "源矿", 20, 12, 17, 13),),
    )
    graph = network(q, 0)
    assert graph.fixed == 3
    assert graph.bodies[0].rect == Rect(0, 0, 1, 3)
    grid = _fixed_grid(q.frame, graph)
    assert grid.sum() == 6 and grid[1, 7] == 0
    assert save_state(tmp_path / "in", q.frame, graph) == [("源矿", 20)]
    assert (tmp_path / "in").read_text().splitlines() == [
        "8 0 6 3 1",
        "0 0 0 3 1 1",
        "5 0 3 1 3 0",
        "11 7 1 1 1 1",
        "0 2 0 0",
    ]


def test_pinned_core_outlet_has_priority_on_an_unassigned_face():
    q = BlockContract(
        Rect(10, 20, 9, 9),
        core=Core((10, 20), "上下", (CoreOutput(None, "蓝铁矿", 1),)),
        pins=(Pin(0, "下", "出", "蓝铁矿", 20, 10, 18, 14),),
    )
    for seed in range(6):
        graph = network(q, seed)
        core, mouth, pin = graph.bodies
        assert core.rect == Rect(0, 0, 9, 9)
        assert mouth.rect == pin.rect == Rect(4, 8, 1, 1)
        assert mouth.attributes["side"] == "下"


def test_vertical_window_keeps_its_span_and_distinct_material_rates(tmp_path):
    q = BlockContract(
        Rect(10, 20, 6, 8),
        pins=(
            Pin(0, "左", "进", "砂叶", 20, 21, 24),
            Pin(1, "下", "出", "砂叶", 10, 10, 15),
            Pin(2, "右", "出", "砂叶", 10, 22, 25),
        ),
    )
    graph = network(q, 0)
    assert graph.bodies[0].size == (4, 1)
    assert graph.bodies[0].rect == Rect(0, 1, 1, 4)
    assert save_state(tmp_path / "in", q.frame, graph) == [("砂叶", 20), ("砂叶", 10)]


def test_readback_restores_origin_and_only_enables_built_poles(tmp_path):
    src, dst = Body("分流器", "分"), Body("汇流器", "汇")
    file = tmp_path / "out"
    file.write_text(
        "6 0 7 4 1\n8 1 1 1 1 3\n9 2 1 1 1 1\n" "2 0 3 2 2 0\n3 3 3 2 2 0\n0 1 0 2 1 1 2 1\n"
    )
    bodies, paths = solution(file, Rect(10, 20, 6, 7), [src, dst], [("砂叶", 10)])
    assert paths == [(0, 1, "砂叶", 10, [(11, 21), (12, 21)])]
    assert bodies[0]["d"] == 3
    assert [b["active"] for b in bodies] == [True, True, True, False]
    with pytest.raises(SearchMiss, match="走线长度不足"):
        solution(
            file, Rect(10, 20, 6, 7), [Body("精炼炉", "甲"), Body("精炼炉", "乙")], [("砂叶", 10)]
        )


def test_matching_and_geometric_fallback(monkeypatch):
    assert min_cost_bipartite_assign([[1, 2, 9], [1, 5, 7]]) == [1, 0]
    assert min_cost_bipartite_assign([[1], [1]]) is None
    from blocks.native import placement

    monkeypatch.setattr(placement, "_greedy", lambda *args: False)
    bodies = [Body("精炼炉", "甲"), Body("精炼炉", "乙")]
    net = Network(bodies, [Wire(0, 1, "蓝铁块", 20)], 0)
    positions(Rect(8, 10, 6, 3), net, 3, 2)
    assert {body.rect for body in bodies} == {Rect(0, 0, 3, 3), Rect(3, 0, 3, 3)}


def test_machines_are_available_for_placement():
    q = problem(18)
    graph = network(q, 0)
    machines = [i for i, body in enumerate(graph.bodies) if body.spec]
    assert len(machines) == q.machines
    assert min(machines) == graph.fixed


def test_five_product_inputs_use_two_three_way_mergers():
    item = "高容谷地电池"
    q = BlockContract(
        Rect(10, 20, 8, 7),
        pins=tuple(Pin(i, "上", "进", item, 4, 10, 17) for i in range(5))
        + (Pin(5, "下", "出", item, 20, 10, 17),),
    )
    graph = network(q, 0)
    mergers = [i for i, body in enumerate(graph.bodies) if body.kind == "汇流器"]
    assert len(mergers) == 2
    for i in mergers:
        incoming = [w.rate for w in graph.wires if w.dst == i]
        outgoing = [w.rate for w in graph.wires if w.src == i]
        assert 2 <= len(incoming) <= 3
        assert outgoing == [sum(incoming)]
    assert [w.rate for w in graph.wires if w.dst == 5] == [20]
