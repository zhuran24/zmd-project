"""定法 A 的外边输入输出变量和按邻居解码。所有刀位与台数始终是联合模型变量。"""

from collections import Counter
from unittest.mock import patch
from modules import (
    Allocation,
    Layout,
    SIDES,
    partition,
    plans,
    fixed_geometry,
    rect_cells,
    edge,
    step,
    audit2d,
    validate_contract,
    body_area,
    roles,
)


class Master(Allocation):
    def __init__(self, p, k, method):
        self.parent = p
        self.method = method
        local = dict(p, 框=[0, 0, *p["框"][2:]], 过界带=[])
        if method == "横带":
            with patch.dict(
                Layout.__init__.__globals__, topology=lambda n, _: partition([None] * n, 1)
            ):
                layout = Layout(local, k, method)
        else:
            layout = Layout(local, k, method)
        super().__init__(layout, 6)
        self.index = {}
        self.foreign_clauses = []
        self.prefer = self.flag()
        # 同跨带数下优先提高最紧块的余量。系数保证跨带数严格优先。
        floor = self.var(-2000, 2000)
        for i in self.rows:
            lanes = sum(sum(v) for v in self.ports[i].values())
            self.m.add(
                floor
                <= 2 * self.g.get(("area", i)) - 3 * self.body[i] - 2 * self.fixed[i] - 3 * lanes
            )
            x, y, u, v = self.g.bounds[i]
            # 可撤销的搜索层，仅按本块未知的机身面积、带数分配布线余量。
            self.m.add(
                2 * self.g.get(("area", i)) >= 3 * self.body[i] + 2 * self.fixed[i] + 3 * lanes
            ).only_enforce_if(self.prefer)
            for span in (u - x, v - y):
                self.m.add(span >= 5).only_enforce_if(self.prefer)
        self.m.minimize(4001 * self.cross - floor)

    def flow(self):
        super().flow()
        self.boundary = {}
        groups = Counter((r["边"], r["向"], r["货"], r["速"]) for r in self.parent["过界带"])
        for (side, io, item, rate), count in groups.items():
            d = SIDES.index(side)
            ids_axis = (1, 2, 3, 0)[d]
            values = []
            for i, ids in enumerate(self.layout.leaves):
                if ids[ids_axis] != -1 - ids_axis:
                    continue
                v = self.var(0, count)
                self.ports[i][(item, rate), d, io].append(v)
                self.boundary[i, side, io, item, rate] = v
                values.append(v)
            self.m.add(sum(values) == count)
        for i, (x, y, u, v) in enumerate(self.g.bounds):
            for d in range(4):
                self.m.add(
                    sum(sum(vs) for (_, side, _), vs in self.ports[i].items() if side == d)
                    <= (v - y if d % 2 else u - x)
                )

    def plan(self, solver):
        raw = self.decode(solver)
        leaves = {}
        lines = []
        for a, b, item, rate, n in raw["线路"]:
            if rate != 20:
                raise ValueError("当前对口器只接受三道题面的满速带")
            lines.append([str(a), str(b), item, n])
        ox, oy = self.parent["框"][:2]
        for i, row in enumerate(raw["块"]):
            q = row["合同"]
            x, y, w, h = q["框"]
            leaves[str(i)] = dict(q, 框=[ox + x, oy + y, w, h], 过界带=list(q["过界带"]))
        for (i, s, io, item, rate), var in self.boundary.items():
            n = solver.value(var)
            if n:
                a, b = (str(i), s) if io == "出" else (s, str(i))
                lines.append([a, b, item, n])
                r = dict(边=s, 向=io, 货=item, 速=rate)
                leaves[str(i)]["过界带"].extend(r.copy() for _ in range(n))
        plan = dict(父=self.parent, 叶=leaves, 线路=lines)
        audit2d.geometry(plan, self.parent, self.cap)
        for q in leaves.values():
            validate_contract(q)
        return plan, raw

    def exact_context(self, i, solver):
        return dict(
            method=self.method,
            frame=self.parent["框"],
            i=i,
            cuts=[solver.value(v) for v in self.layout.cuts],
            arcs=[solver.value(v) for a, b, t, v in self.arcs if i in (a, b)],
            outer=[solver.value(v) for key, v in self.boundary.items() if key[0] == i],
        )


def bands(p, k):
    q = p["叶"][k]
    who = plans.owners(p)
    blocked = {
        c for leaf in p["叶"].values() for _, rect in fixed_geometry(leaf) for c in rect_cells(rect)
    }
    wants = Counter()
    for a, b, it, n in p["线路"]:
        if a == k:
            wants[b, "出", it] += n
        if b == k:
            wants[a, "进", it] += n
    result = []
    for (nb, side), ts in plans.neighbours(p, k, who).items():
        d = SIDES.index(side)
        free = [
            t
            for t in ts
            if edge(q["框"], side, t) not in blocked
            and step(edge(q["框"], side, t), d) not in blocked
        ]
        if not free:
            if any(n for (other, _, _), n in wants.items() if other == nb):
                raise ValueError("实边段为空")
            continue
        if len(free) != free[-1] - free[0] + 1:
            raise ValueError("当前三个题面的墙体应只裁去段端")
        for io, it in sorted({(r["向"], r["货"]) for r in q["过界带"] if r["边"] == side}):
            result.append((side, io, it, free[0], free[-1], wants[nb, io, it]))
    return sorted(result)


def margin(q):
    _, _, w, h = q["框"]
    return (
        w * h
        - body_area(q)
        - 4 * bool(q["规格"])
        - sum(a * b for _, (_, _, a, b) in fixed_geometry(q))
    )


def transit(q):
    demand = Counter()
    for _, n, ins, _, _ in roles(q):
        for tag in ins:
            demand[tag] += n
    incoming = Counter((r["货"], r["速"]) for r in q["过界带"] if r["向"] == "进")
    return sum((incoming - demand).values())
