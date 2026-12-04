"""验覆盖枚举、暂割撤回、真叶拼接和接口级验收；产物全在外部指定目录。"""

from pathlib import Path
from types import SimpleNamespace
import sys

from contracts import external_work, normalized, output, read, rect_cells, ROOT
from geometry_master import every_cover
from audit import audit_plan, inspect
from loop import Loop, UNK, YES
import loop


def enumerate_check():
    frame = [0, 0, 3, 3]
    allrects = [
        (x, y, w, h)
        for x in range(3)
        for y in range(3)
        for w in range(1, 4 - x)
        for h in range(1, 4 - y)
    ]
    boxes = {r: rect_cells(r) for r in allrects}
    wanted = set()

    def back(rest, parts):
        if not rest:
            if 2 <= len(parts) <= 8:
                wanted.add(tuple(sorted(parts)))
            return
        if len(parts) == 8:
            return
        c = min(rest)
        for r, occ in boxes.items():
            if c in occ and occ <= rest:
                back(rest - occ, parts + [r])

    back(rect_cells(frame), [])
    actual = list(every_cover(frame))
    assert len(actual) == len(wanted) and set(actual) == wanted
    windmill = tuple(
        sorted([(0, 0, 2, 1), (2, 0, 1, 2), (1, 2, 2, 1), (0, 1, 1, 2), (1, 1, 1, 1)])
    )
    assert windmill in wanted
    return len(actual)


def test_problem():
    return normalized(
        dict(
            版本=1,
            框=[20, 20, 12, 12],
            规格={"炼蓝铁块": 2},
            过界带=[
                dict(边=s, 向=io, 货=item, 速=20, 格=t)
                for s, io, item in [("左", "进", "蓝铁矿"), ("右", "出", "蓝铁块")]
                for t in (2, 8)
            ],
        )
    )


def retry_and_join(folder):
    p = test_problem()
    rs = ((20, 20, 12, 6), (20, 26, 12, 6))

    class OnlyCover:
        def __init__(self, *args):
            self.items = [rs]
            self.done = True

        def get(self, index, deadline):
            return self.items[index] if index == 0 else None

    class FirstTimeout(Loop):
        def leaf(self, q, limit, node):
            if limit == 3:
                return dict(状态=UNK, 依据="自检注入的首次无结论", 范围="定格")
            return super().leaf(q, limit, node)

    a = SimpleNamespace(
        budget=180,
        rounds=4,
        inner_rounds=2,
        threshold=1,
        seconds=3,
        workers=1,
        covers="catalog",
        cap=1,
        slots="free",
        one_way_tag=True,
        upper_seconds=3,
        upper_budget=12,
        pack_seconds=1,
        pack_attempts=8,
        seed=7,
        proof_seconds=0.5,
    )
    prev = loop.Covers
    loop.Covers = OnlyCover
    try:
        engine = FirstTimeout(a, folder)
        output(folder / "输入.json", p)
        engine.event("开始", 题量=2, 整厂=False)
        result = engine.compute(p, 0, 3)
        assert result["状态"] == YES, result
        output(folder / "摆法.json", result["解"]["施工清单"])
        stats, rows = inspect(folder)
        assert stats["汇总"]["撤回次数"] == 1 and stats["根轮"][-1]["全父框已实测"]
        return stats
    finally:
        loop.Covers = prev


def direct_seam(folder):
    from assemble import join

    ore = dict(边="左", 向="进", 货="蓝铁矿", 速=20, 格=2)
    steel = dict(边="右", 向="出", 货="蓝铁块", 速=20, 格=2)
    p = dict(版本=1, 框=[20, 20, 9, 5], 规格={"炼蓝铁块": 1}, 过界带=[ore, steel])
    # One input belt plus a three-cell furnace fills the sender width.
    children = [
        dict(p, 框=[20, 20, 4, 5]),
        dict(
            版本=1,
            框=[24, 20, 5, 5],
            规格={},
            过界带=[dict(steel, 边="左", 向="进"), steel],
        ),
    ]
    audit_plan(p, children, False)
    a = SimpleNamespace(budget=120, workers=1, proof_seconds=1)
    runner = Loop(a, folder)
    sols = []
    for i, q in enumerate(children):
        r = runner.leaf(normalized(q), 12, i)
        assert r["状态"] == YES, r
        sol = r["解"]
        sols.append(sol)
        if i == 0:
            pin = next(r for r in sol["实际格位"] if r["向"] == "出")
            assert tuple(pin["位置"]) not in {
                tuple(u["位置"])
                for u in sol["施工清单"]["施工"]
                if u["种类"][0] in ("桥接器", "传送带")
            }
    joined = join(p, children, sols, folder)
    assert len(joined["实际格位"]) == 2
    return dict(通过=True, 跨缝=read(folder / "接缝.json"))


def shared_belt_check(folder):
    from assemble import join
    from contracts import initial_contradiction
    from exact import solve
    from master import Master, cp
    from proofs import anonymous, side_counts
    from transport import lower_bound

    def lane(side, io, slot, item="蓝铁块", speed=20):
        return dict(边=side, 向=io, 格=slot, 货=item, 速=speed)

    def tile(frame, pins, machines=None):
        return normalized(dict(版本=1, 框=frame, 规格=machines or {}, 过界带=pins))

    def fixed_master(parent, children):
        statuses = {}
        for style in ("free", "packed"):
            model = Master(parent, [tuple(c["框"]) for c in children], False, 8,
                           slot_policy=style)
            for i, q in enumerate(children):
                model.m.add(model.match(i, q, False) == 1)
            solver = cp.CpSolver()
            solver.parameters.num_workers = 1
            statuses[style] = solver.status_name(solver.solve(model.m))
        return statuses

    ore = lane("左", "进", 2, "蓝铁矿")
    bar = lane("右", "出", 2)
    p = tile([20, 20, 9, 5], [ore, bar], {"炼蓝铁块": 1})
    left = dict(p, 框=[20, 20, 4, 5])
    middle = tile([24, 20, 1, 5], [lane("左", "进", 2), bar])
    right = dict(middle, 框=[25, 20, 4, 5])
    tiny = tile([24, 22, 1, 1], [lane("左", "进", 0), lane("右", "出", 0)])
    plans = {
        "一格宽": [left, middle, right],
        "一格块": [left, tile([24, 20, 1, 2], []), tiny, tile([24, 23, 1, 2], []), right],
    }
    results = {}
    for name, children in plans.items():
        q = middle if name == "一格宽" else tiny
        assert initial_contradiction(q, False) is None
        assert audit_plan(p, children, False) == 2
        upper = fixed_master(p, children)
        assert set(upper.values()) == {"OPTIMAL"}
        assert anonymous(*q["框"][2:], (0, 0, 0), side_counts(q), 3) == "OPTIMAL"
        bounds = [lower_bound(q, free)["运输格下界"] for free in (True, False)]
        assert bounds == [1, 1]
        dest = folder / name
        solutions = []
        for i, child in enumerate(children):
            work = dest / str(i)
            work.mkdir(parents=True)
            sol = solve(child, work, 8, False, direct=True, workers=1)
            assert sol["状态"] == "摆出"
            if child == q:
                assert sol["静态检查"]["占用格"] == 1
            solutions.append(sol)
        join(p, children, solutions, dest)
        sends = sorted(s["发送格"] for s in read(dest / "接缝.json"))
        assert sends == [[23, 22], [24, 22]]
        results[name] = dict(上层=upper, 定边及定格下界=bounds, 拼后跨缝发送格=sends)

    # Keep each label balanced, so the five failures isolate a physical clash.
    a, b = lane("左", "进", 2), lane("右", "出", 2)
    at = lambda pin: dict(pin, 格=3)
    bad = {
        "同面": [a, dict(b, 边="左")],
        "双进": [a, dict(a, 边="右"), at(b), dict(b, 格=4)],
        "双出": [b, dict(b, 边="左"), at(a), dict(a, 格=4)],
        "异货": [a, dict(b, 货="源矿"), dict(at(a), 货="源矿"), at(b)],
        "异速": [dict(a, 货="钢质瓶"), dict(b, 货="钢质瓶", 速=10),
               dict(at(a), 货="钢质瓶", 速=10), dict(at(b), 货="钢质瓶")],
    }
    for name, pins in bad.items():
        q = tile([24, 20, 1, 5], pins)
        parent = dict(q, 框=[24, 20, 1, 7])
        children = [q, tile([24, 25, 1, 2], [])]
        assert initial_contradiction(q, False)
        try:
            audit_plan(parent, children, False)
        except ValueError:
            pass
        else:
            raise AssertionError(name)
        statuses = fixed_master(parent, children)
        work = folder / name
        work.mkdir()
        leaf = solve(q, work, 4, False, direct=True, workers=1)
        assert set(statuses.values()) == {leaf["CP"]} == {"INFEASIBLE"}
        results[name] = dict(上层=statuses, 叶题=leaf["CP"])
    return results


def check_direct_scan(folder):
    from collections import Counter
    from itertools import combinations
    import time
    import fastproof
    from contracts import SIDES, SIZES, SPECS, edge, step

    sys.path.insert(0, str(fastproof.STAGED))
    exe = fastproof.binary(folder, True)
    results = []
    for kind, n, w, h in [
        ("炼蓝铁块", 1, 4, 5),
        ("炼蓝铁块", 2, 8, 6),
        ("研致密蓝铁", 1, 8, 7),
    ]:
        spec = SPECS[kind]
        a, b = SIZES[spec["机型"]]
        lanes = [
            dict(边=side, 向=direction, 货=item, 速=q)
            for field, side, direction in (("进货", "左", "进"), ("出货", "右", "出"))
            for item, _, rates in spec[field]
            for q in rates
            for _ in range(n)
        ]
        p = dict(版本=1, 框=[20, 20, w, h], 规格={kind: n}, 过界带=lanes)
        grid = rect_cells(p["框"])
        poses = {}
        for d in range(4):
            W, H = (b, a) if d % 2 else (a, b)
            for x in range(20, 21 + w - W):
                for y in range(20, 21 + h - H):
                    poses.setdefault((x, y, W, H), []).append(d)
        expected = set()
        for pieces in combinations(poses, n):
            occupied = set().union(*(rect_cells(r) for r in pieces))
            if len(occupied) != n * a * b:
                continue
            free = grid - occupied
            poles = [(x, y) for x, y in free if rect_cells((x, y, 2, 2)) <= free]
            if any(
                not any(
                    any(
                        px - 5 <= x <= px + 6 and py - 5 <= y <= py + 6
                        for x, y in rect_cells(r)
                    )
                    for px, py in poles
                )
                for r in pieces
            ):
                continue
            if sum(edge(p["框"], "左", t) in free for t in range(h)) < sum(
                r["向"] == "进" for r in lanes
            ):
                continue
            good = True
            for r in pieces:
                options = []
                for d in poses[r]:

                    def count(side):
                        face = SIDES[side]
                        return sum(
                            step(edge(r, face, t), side) in free
                            for t in range(r[3] if side % 2 else r[2])
                        )

                    ni = sum(len(g[2]) for g in spec["进货"])
                    no = sum(len(g[2]) for g in spec["出货"])
                    direct = d == 1 and r[0] + r[2] == 20 + w
                    options.append(
                        count((d + 2) % 4) >= ni and (direct or count(d) >= no)
                    )
                good &= any(options)
            if good:
                expected.add(tuple(sorted(pieces)))
        seen = set()
        for k in range(4):
            scanner = fastproof.direct_reader(p, exe, k, 4)
            try:
                while True:
                    status, rs = scanner.next(time.monotonic() + 10)
                    if status == "INFEASIBLE":
                        break
                    assert status == "FEASIBLE" and tuple(sorted(rs)) not in seen
                    seen.add(tuple(sorted(rs)))
            finally:
                scanner.close()
        assert seen == expected, (kind, len(seen), len(expected))
        results.append(dict(规格=kind, 台=n, 框=[w, h], 矩形集=len(seen)))
    output(folder / "独立对照.json", results)
    return results


def main(work):
    if work.exists() and any(work.iterdir()):
        raise ValueError("自检需要空运行目录")
    work.mkdir(parents=True, exist_ok=True)
    stats = dict(
        顶线枚举=check_direct_scan(work / "顶线枚举"),
        三乘三覆盖=enumerate_check(),
        撤回重解=retry_and_join(work / "撤回"),
        顶线进走廊=direct_seam(work / "走廊"),
        异面同带=shared_belt_check(work / "异面同带"),
    )
    output(work / "自检.json", stats)
    print("通过", stats["三乘三覆盖"], stats["撤回重解"]["汇总"], stats["顶线进走廊"])


if __name__ == "__main__":
    main(external_work(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "自检"))
