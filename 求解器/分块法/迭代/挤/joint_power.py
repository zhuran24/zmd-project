"""跨桩对照的联合约束。每个叶有自己的原模型，分界线两侧只共用接点与实桩供电。"""

import time
from collections import Counter, defaultdict
from types import SimpleNamespace
from unittest.mock import patch
from leaf import SIDES, output, read, step
from fit import seal
from plans import owners, segments
from common import SPECS, cells, direction, rect_cells, slot_at
from model import Block, cp, loads
import model
from exact import decode


class Borrow(Block):
    def machines(self):
        # Temporarily satisfy only the original pose-level power test. After
        # construction every selected pose is bound to a real pole variable.
        original = self.existing
        self.existing = self.grid
        try:
            super().machines()
        finally:
            self.existing = original


def assembly(p, bodies, nets):
    x, y = p["框"][:2]
    name = lambda i: f"块{x},{y}/" + bodies[i]["name"]
    pieces = []
    opening = []
    wires = []
    pins = {}
    tracks = defaultdict(list)
    for i, u in enumerate(bodies):
        if u.get("virtual"):
            continue
        side = SIDES[u["d"]]
        if "spec" in u:
            kind = ["制造", u["kind"], side]
            if "投种" in SPECS[u["spec"]]:
                opening.append(["放货", name(i), *SPECS[u["spec"]]["投种"]])
        elif u["kind"] == "供电桩":
            kind = ["供电桩"]
        elif u["kind"] == "仓库取货口":
            kind = [u["kind"], side]
            opening.append(["指向", name(i), 1, u["item"]])
        else:
            raise ValueError(u["kind"])
        pieces.append(dict(名=name(i), 位置=[u["x"], u["y"]], 种类=kind))
    for a, b, it, n, path in nets:
        wires.append(dict(从=name(a), 到=name(b), 货=it, 速=n, 路径=path))
        for i, index, io in ((a, 1, "进"), (b, -2, "出")):
            u = bodies[i]
            if not u.get("virtual"):
                continue
            idx = u["pin"]
            r = p["过界带"][idx]
            pt = path[index]
            assert (r["向"], r["货"], r["速"]) == (io, it, n)
            pins[idx] = dict(
                r, 格=slot_at(p["框"], r["边"], pt), 位置=list(pt), 线=idx, 名=name(i)
            )
        for a0, c, b0 in zip(path, path[1:], path[2:]):
            tracks[c].append((direction(c, a0), direction(c, b0)))
    for c, edges in tracks.items():
        if len(edges) == 1:
            i, j = edges[0]
            kind = ["传送带", SIDES[i], SIDES[j]]
        else:
            assert (
                len(edges) == 2
                and all((i + 2) % 4 == j for i, j in edges)
                and edges[0][0] % 2 != edges[1][0] % 2
            )
            kind = ["桥接器", "上"]
        pieces.append(dict(位置=list(c), 种类=kind))
    return dict(
        施工清单=dict(版本=1, 施工=pieces, 开局=opening),
        线路=wires,
        实际格位=[pins[i] for i in range(len(p["过界带"]))],
    )


def physical(d, p, ss, local=False):
    root = read(d / "零步.json")["摆件"]
    count = len(read(d / "施工.json")["施工"])
    source = {}
    ports = {}
    kinds = {}
    for idx, u in enumerate(root):
        for c in rect_cells(u["矩形"]):
            source[c] = u["名"]
        for r in u["端口"]:
            if r["接通"]:
                c = tuple(r["格"])
                n = step(c, SIDES.index(r["边"]))
                ports[c, n, r["出"]] = r["单位号"]
                kinds[r["单位号"]] = u["种类"]
    targets = set()
    for k, s in ss.items():
        virtual = {r["名"] for r in s["实际格位"]}
        flows = defaultdict(Counter)
        for r in s["线路"]:
            pts = list(map(tuple, r["路径"]))
            for a, b in zip(pts, pts[1:]):
                assert (a, b, True) in ports and (b, a, False) in ports
                targets.add((a, b))
            for n, pt, io in ((r["从"], pts[0], "出货"), (r["到"], pts[-1], "进货")):
                if n not in virtual:
                    assert source[pt] == n
                flows[n, io][r["货"], r["速"]] += 1
        for obj in s["施工清单"]["施工"]:
            if obj["种类"][0] == "制造":
                spec = obj["名"].split("/")[-1].split("@")[0].split(".")[0]
                for io in ("进货", "出货"):
                    assert flows[obj["名"], io] == Counter(loads(SPECS[spec][io]))
    plot = rect_cells(p["父"]["框"])
    active = {ports[a, b, True] for a, b in targets} | {
        ports[b, a, False] for a, b in targets
    }
    for (c, n, out), uid in ports.items():
        if out and c in plot and n in plot and (c, n) not in targets:
            assert kinds[uid] == "桥接器" and uid not in active
    own = owners(p)
    poles = [
        (own[tuple(u["矩形"][:2])], *u["矩形"][:2])
        for u in root[:count]
        if u["种类"] == "供电桩"
    ]
    remote = 0
    for u in root[:count]:
        if u["有电"] is not True:
            continue
        c = rect_cells(u["矩形"])
        k = own[next(iter(c))]
        available = [
            j
            for j, x, y in poles
            if any(x - 5 <= a <= x + 6 and y - 5 <= b <= y + 6 for a, b in c)
        ]
        assert available and (not local or k in available)
        remote += k not in available
    return dict(逐路核对段=len(targets), 实际靠外桩的设备=remote)


def solve_joint(
    p,
    d,
    seconds,
    cross,
    table=None,
    previous=None,
    workers=1,
    minimize=False,
    territories=None,
    lower_floors=None,
):
    qs = p["叶"]
    own = owners(p)
    m = cp.CpModel()
    blocks = {}
    start = time.monotonic()
    for k, q in qs.items():
        inp = table[k] if table else q
        with patch.object(model, "cp", SimpleNamespace(CpModel=lambda: m)):
            blocks[k] = (Borrow if cross else Block)(inp, False, True, False, False)
        b = blocks[k]
        if territories and k in territories:
            from territory import restrict, variable

            spec = territories[k]
            (variable if "曲线活动范围" in spec else restrict)(b, spec)
        for side, io, it, lo, hi, n in segments(p, k):
            flags = [
                z
                for ids, c, d0, way, tag, z in b.pins
                if SIDES[d0] == side
                and io == way
                and b.p["过界带"][ids[0]]["货"] == it
                and lo <= slot_at(q["框"], side, c) <= hi
            ]
            m.add(sum(flags) == n)
    faces = defaultdict(lambda: [[], []])
    for k, b in blocks.items():
        for ids, c, d0, io, tag, z in b.pins:
            n = step(c, d0)
            if n not in own:
                continue
            item = b.p["过界带"][ids[0]]["货"]
            face = (c, n, item) if io == "出" else (n, c, item)
            faces[face][int(io == "进")].append(z)
    for a, both in faces.items():
        m.add(sum(both[0]) == sum(both[1]))
    if cross:
        poles = {pt: z for b in blocks.values() for pt, z in b.poles.items()}
        coverage = {}
        for b in blocks.values():
            for z, u, _, _ in b.places:
                if "spec" not in u:
                    continue
                xmin, ymin = u["x"], u["y"]
                xmax, ymax = map(max, zip(*cells(u)))
                box = xmin, ymin, xmax, ymax
                if box not in coverage:
                    opts = [
                        v
                        for (x, y), v in poles.items()
                        if xmin - 6 <= x <= xmax + 5 and ymin - 6 <= y <= ymax + 5
                    ]
                    coverage[box] = m.new_bool_var("")
                    m.add_bool_or(opts).only_enforce_if(coverage[box])
                m.add_implication(z, coverage[box])
    if lower_floors:
        for k, b in blocks.items():
            poles = sum(b.poles.values())
            tracks = sum(b.track.values())
            for cond in lower_floors[k]:
                count = cond["至少内桩"]
                if cond["CP"] == "INFEASIBLE":
                    m.add(poles < count)
                elif count == 0:
                    m.add(tracks >= cond["带桥下界"])
                else:
                    used = m.new_bool_var("")
                    m.add(poles >= count).only_enforce_if(used)
                    m.add(poles < count).only_enforce_if(~used)
                    m.add(tracks >= cond["带桥下界"]).only_enforce_if(used)
    if previous:
        # Only pose and pole coordinates are needed for this warm start.
        for k, b in blocks.items():
            if k not in previous:
                continue
            if minimize:
                from hint import hint
                from leaf import poses

                hint(b, dict(previous[k], 新立桩=poses(previous[k])))
                continue
            pieces = previous[k]["施工清单"]["施工"]
            mach = {
                (tuple(v["位置"]), v["种类"][2], v["名"].split("/")[-1].split("@")[0])
                for v in pieces
                if v["种类"][0] == "制造"
            }
            pol = {tuple(v["位置"]) for v in pieces if v["种类"][0] == "供电桩"}
            for z, u, _, _ in b.places:
                if "spec" in u:
                    m.add_hint(
                        z, int(((u["x"], u["y"]), SIDES[u["d"]], u["spec"]) in mach)
                    )
            for c, z in b.poles.items():
                m.add_hint(z, int(c in pol))
    if minimize:
        from leaf import cost
        from strength import strengthen

        objective = sum(
            sum(b.track.values()) + 4 * sum(b.poles.values()) for b in blocks.values()
        )
        for b in blocks.values():
            strengthen(b)
        if previous:
            m.add(objective <= sum(cost(s) for s in previous.values()))
        m.minimize(objective)
    solver = cp.CpSolver()
    if minimize:
        solver.parameters.linearization_level = 2
    solver.parameters.num_workers = workers
    solver.parameters.max_time_in_seconds = seconds
    st = solver.solve(m)
    res = dict(
        CP=solver.status_name(st),
        跨块供电=cross,
        格位="指定" if table else "自由且逐缝相等",
        时限=seconds,
        线程=workers,
        总秒=round(time.monotonic() - start, 3),
        结果="没结论",
    )
    ss = None
    if st in (cp.OPTIMAL, cp.FEASIBLE):
        ss = {}
        for k, b in blocks.items():
            bodies, nets, _ = decode(b, solver)
            ss[k] = assembly(b.p, bodies, nets)
        acc = seal(d, p, ss)
        res.update(结果="零步通过", **acc, **physical(d, p, ss, not cross))
        if territories:
            res["曲线"] = {
                k: [solver.value(z) for z in b.partition_split]
                for k, b in blocks.items()
                if hasattr(b, "partition_split")
            }
        if minimize:
            res.update(
                附加占格下界=solver.best_objective_bound,
                附加占格上界=acc["占格"]["桩"] + acc["占格"]["带桥"],
            )
    elif st == cp.INFEASIBLE:
        res["结果"] = "联合合同证无解"
    if minimize and st in (cp.OPTIMAL, cp.FEASIBLE, cp.UNKNOWN):
        res["附加占格下界"] = solver.best_objective_bound
    output(d / "联合结果.json", res)
    return ss, res
