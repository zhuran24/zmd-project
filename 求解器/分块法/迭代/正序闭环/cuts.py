"""把严格证明的否定前件翻译成 CP 子句；精确键含边段上下文。"""

from modules import cp, shape_counts
from proofs_closed import loads, wall, port_counts, earth


def covers(c, q, i):
    w, h = q["框"][2:]
    W, H = c["size"]
    lv = c["level"]
    if lv == 1:
        return ((w <= W and h <= H) or (w <= H and h <= W)) and all(
            a >= b for a, b in zip(shape_counts(q), c["shapes"])
        )
    if q["规格"] != c["specs"]:
        return False
    if lv == 2:
        return w <= W and h <= H
    if lv == 3:
        return (
            w <= W
            and h <= H
            and wall(q) == c["walls"]
            and all(a >= b for a, b in zip(loads(q), c["loads"]))
        )
    return (
        lv == "narrow"
        and c["i"] == i
        and [w, h] == c["size"]
        and wall(q) == c["walls"]
        and earth(q) == c["earth"]
        and port_counts(q) == c["ports"]
    )


def apply(a, c):
    level = c["level"]
    W, H = c["size"]

    def forbid(terms):
        literals = []
        for expr, op, v in terms:
            if isinstance(expr, int):
                if not {"eq": expr == v, "ge": expr >= v, "le": expr <= v}[op]:
                    return
                continue
            # 每个文字表示前件的一处违反，重复的台数和尺寸共用文字。
            flat = cp.FlatIntExpr(expr)
            ident = (tuple(z.index for z in flat.vars), tuple(flat.coeffs), flat.offset, op, v)
            if ident not in a.index:
                flag = a.flag()
                restriction = {
                    "eq": lambda: expr != v,
                    "ge": lambda: expr < v,
                    "le": lambda: expr > v,
                }[op]
                a.m.add(restriction()).only_enforce_if(flag)
                a.index[ident] = flag
            literals.append(a.index[ident])
        index = len(a.m.proto.constraints)
        a.m.add_bool_or(literals)
        if level in (1, 2, 3) and i != c["i"]:
            a.foreign_clauses.append(index)

    for i in a.rows if level in (1, 2, 3) else (c["i"],):
        x, y, u, v = a.g.bounds[i]
        w, h = u - x, v - y
        if level == 1:
            counts = [(v, "ge", n) for v, n in zip(a.shape[i], c["shapes"]) if n]
            for A, B in {(W, H), (H, W)}:
                forbid([(w, "le", A), (h, "le", B), *counts])
            continue
        terms = [(expr, "eq", c["specs"].get(s, 0)) for s, expr in a.counts[i].items()]
        if level in ("segmented", "temporary"):
            ctx = c["source"]
            if a.method != ctx["method"] or a.parent["框"] != ctx["frame"]:
                continue
            vs = [
                *a.layout.cuts,
                *(z for j, k, t, z in a.arcs if i in (j, k)),
                *(z for k, z in a.boundary.items() if k[0] == i),
            ]
            vals = [*ctx["cuts"], *ctx["arcs"], *ctx["outer"]]
            forbid(terms + [(z, "eq", n) for z, n in zip(vs, vals, strict=True)])
            continue
        op = "le" if level in (2, 3) else "eq"
        terms.extend([(w, op, W), (h, op, H)])
        ids = a.layout.leaves[i]
        if level != 2:
            # 本矩阵的矿墙是全长同货、整口分割，口数唯一决定局部签名。
            for side in ("左", "下"):
                terms.append(
                    (a.g.get(("wall", i, side)), "eq", sum(r[0] == side for r in c["walls"]))
                )
        if level == 3:
            for d in range(4):
                for j, io in enumerate(("进", "出")):
                    n = c["loads"][2 * d + j]
                    if n:
                        total = sum(
                            sum(vs) for (_, s, t), vs in a.ports[i].items() if s == d and io == t
                        )
                        terms.append((total, "ge", n))
        if level == "narrow":
            ox, oy, pw, ph = a.parent["框"]
            if [
                oy == 0 and ids[1] == -2,
                ox + pw == 70 and ids[2] == -3,
                oy + ph == 70 and ids[3] == -4,
                ox == 0 and ids[0] == -1,
            ] != c["earth"]:
                continue
            want = {(it, rate, s, io): n for it, rate, s, io, n in c["ports"]}
            for ((it, rate), s, io), vs in a.ports[i].items():
                terms.append((sum(vs), "eq", want.pop((it, rate, s, io), 0)))
            if want:
                continue
        forbid(terms)
