"""定法 A 的固定刀位子问题。一级库存带下一级身形容量投影，二级逐规格落叶。"""

from collections import Counter, defaultdict
from shared import (
    OK,
    RUN,
    SIDES,
    demand_rows,
    edge,
    problem,
    read,
    rect_cells,
    solve,
    step,
    sys,
    write,
)
from base import cp, walls, SHAPE, SIZES3, geometry
from model import roles
from regions import side_of, slots

FACTORY = problem(70)
ROLES = list(roles(FACTORY))
SPECS = [fields["spec"] for _, n, ins, outs, fields in ROLES]
TOTAL = Counter(FACTORY["规格"])
SIZE = {k: SIZES3[SHAPE[k]] for k in SPECS}
INS = {r[4]["spec"]: Counter(r[2]) for r in ROLES}
OUT = {r[4]["spec"]: Counter(r[3]) for r in ROLES}
TAGS = sorted(set().union(*INS.values(), *OUT.values()))
HALF = {fields["spec"]: n for name, n, _, _, fields in ROLES if name.endswith("双口")}
PORTS = {k: sum(INS[k].values()) + sum(OUT[k].values()) for k in SPECS}


def row(q, stocks):
    return dict(
        合同=dict(q, 规格={k: n for k, n in stocks.items() if n}),
        半圈拆分={k: stocks.get(k, 0) for k in HALF},
        电桩=int(bool(sum(stocks.values()))),
    )


def blanks(layout, axis):
    qs = []
    for f, special in layout:
        x, y, w, h = f
        q = dict(版本=1, 框=list(f), 规格={}, 过界带=[])
        for side, t, ore in walls(FACTORY):
            if (side == "左" and x == 0 and y <= t < t + 3 <= y + h) or (
                side == "下" and y + h == 70 and x <= t < t + 3 <= x + w
            ):
                q.setdefault("墙口", []).append(
                    dict(边=side, 起=t - (y if side == "左" else x), 矿=ore, 数=1)
                )
        if special == "核心":
            q[special] = dict(
                FACTORY[special], 位置=[x + (w - 9) // 2, y + (h - 9) // 2], 出矿轴=axis
            )
        if special == "空地":
            q[special] = [x, y]
        qs.append(q)
    return qs


def stocks(m, inventory, cap):
    return {k: m.new_int_var(0, min(n, cap), k) for k, n in inventory.items() if n}


def flows(stock, t):
    return sum((OUT[k][t] - INS[k][t]) * n for k, n in stock.items())


def endpoint(q):
    c = Counter((ore, 20) for _, _, ore in walls(q))
    if "核心" in q:
        c.update({(r["矿"], 20): r["数"] for r in q["核心"]["出矿"]})
        c.subtract(demand_rows(q["核心"]["收货"]))
    return c


def capacity(w, h):
    # 单朝向留出行间共用通道；并排满排的大机另由接触格投影确认。
    def lanes(a, b):
        return max(
            (w // a) * (max(0, h - 1) // (b + 1)), (h // a) * (max(0, w - 1) // (b + 1))
        )

    return [w // 3 * (h // 3), lanes(5, 5), max(lanes(6, 4), lanes(4, 6))]


def shapes(m, q, S, cap, cuts):
    n = sum(S)
    x, y, w, h = q["框"]
    if "核心" in q or "空地" in q:
        m.add(n == 0)
        return 0
    m.add_linear_constraint(n, 3, cap)
    for v, lim in zip(S, capacity(w, h)):
        m.add(v <= lim)
    avail = (
        w * h
        - 3 * len(q.get("墙口", []))
        - 4
        - sum(a * b * v for (a, b), v in zip(SIZES3, S))
    )
    m.add(avail >= 2 * n + len(q.get("墙口", [])) + 3)
    for cut in cuts:
        if cut["frame"] == q["框"] and "shape" in cut:
            m.add_forbidden_assignments(S, [cut["shape"]])
    return avail


def geometry_vars(m, q, cap, cuts):
    S = [m.new_int_var(0, cap, "形") for _ in SIZES3]
    return S, shapes(m, q, S, cap, cuts)


def deficit(m, expr, bound=1000):
    v = m.new_int_var(0, bound, "")
    m.add(v >= expr)
    return v


def seam(qs):
    fixed = {p for q in qs for _, f in geometry(q) for p in rect_cells(f)}
    pairs = {}
    for i, q in enumerate(qs):
        for j in range(i + 1, len(qs)):
            try:
                side, lo, hi, legal = slots(q["框"], qs[j]["框"], fixed)
            except ValueError:
                continue
            if legal:
                pairs[i, j] = (side, lo, hi, legal)
    return pairs


def choose(m, seconds, seed, workers=1):
    s, rec = solve(m, seconds, workers, seed)
    return (s if rec["status"] in OK else None), rec


def make_root(boxes, groups, cap, cuts, seed, seconds):
    m = cp.CpModel()
    macro = []
    floor = m.new_int_var(-2000, 2000, "大区最小负荷净余")
    parent = []
    for f, qs in zip(boxes, groups):
        nman = sum("核心" not in q and "空地" not in q for q in qs)
        inv = stocks(m, TOTAL, cap * nman)
        vs = [geometry_vars(m, q, cap, cuts) for q in qs]
        for a in range(3):
            m.add(
                sum(S[a] for S, _ in vs)
                == sum(n for k, n in inv.items() if SHAPE[k] == a)
            )
        avail = sum(v for _, v in vs)
        body = sum(SIZE[k][0] * SIZE[k][1] * n for k, n in inv.items())
        machine_ports = sum(PORTS[k] * n for k, n in inv.items())
        macro.append(inv)
        p = dict(框=list(f), 过界带=[], 规格={}, 版本=1)
        x, y, w, h = f
        for q in qs:
            for side, t, ore in walls(q):
                pos = t + q["框"][side == "左"] - f[side == "左"]
                p.setdefault("墙口", []).append(dict(边=side, 起=pos, 数=1, 矿=ore))
            for name in ("核心", "空地"):
                if name in q:
                    p[name] = q[name]
        parent.append(p)
        # 扣全额专用叶面积和每制造子叶一桩。过界和借道留待网络变量确定。
        p["_ledger"] = (
            avail,
            body + 3 * machine_ports + 2 * len(p.get("墙口", [])),
            nman,
        )
    for k, n in TOTAL.items():
        m.add(sum(inv[k] for inv in macro) == n)
    adj = seam(parent)
    arcs = defaultdict(list)
    crossings = []
    for (i, j), (_, _, _, points) in adj.items():
        edgevars = []
        for t in TAGS:
            for a, b in ((i, j), (j, i)):
                v = m.new_int_var(0, len(points), "")
                arcs[a, t, "出"].append(v)
                arcs[b, t, "进"].append(v)
                edgevars.append(v)
        m.add(sum(edgevars) <= len(points))
        crossings.extend(edgevars)
    for i, (p, inv) in enumerate(zip(parent, macro)):
        ep = endpoint(p)
        through = []
        for t in TAGS:
            incoming = sum(arcs[i, t, "进"])
            outgoing = sum(arcs[i, t, "出"])
            m.add(ep[t] + flows(inv, t) + incoming == outgoing)
            sinks = (
                sum(INS[k][t] * n for k, n in inv.items())
                + Counter(demand_rows(p.get("核心", {}).get("收货", [])))[t]
            )
            through.append(deficit(m, incoming - sinks))
        bounds = sum(v for t in TAGS for d in ("进", "出") for v in arcs[i, t, d])
        avail, load, nman = p.pop("_ledger")
        m.add(nman * floor <= 8 * avail - load - 2 * bounds - 4 * sum(through))
    cross = sum(crossings)
    s, rec = balance(m, cross, floor, seconds, seed, 6)
    return (
        [{k: s.value(v) for k, v in inv.items() if s.value(v)} for inv in macro]
        if s
        else None
    ), rec


def balance(m, cross, floor, seconds, seed, workers=1):
    m.minimize(cross)
    s, first = choose(m, seconds * 0.52, seed, workers)
    if s is None:
        return None, dict(first=first)
    lim = (s.value(cross) * 115 + 99) // 100
    m.add(cross <= lim)
    m.maximize(floor)
    for i, v in enumerate(s.response_proto.solution):
        m.add_hint(m.get_int_var_from_proto_index(i), v)
    s2, second = choose(m, seconds * 0.48, seed, workers)
    best = s2 if s2 and s2.value(floor) >= s.value(floor) else s
    return best, dict(
        first=first,
        second=second,
        limit=lim,
        cross=best.value(cross),
        floor=best.value(floor),
    )


def assign_child(args):
    qs, inventory, cap, cuts, seed, sec = args
    m = cp.CpModel()
    rows = []
    cross = []
    floor = m.new_int_var(-2000, 2000, "最小负荷净余")
    for q in qs:
        inv = stocks(m, inventory, cap)
        rows.append(inv)
        shape = [sum(v for k, v in inv.items() if SHAPE[k] == s) for s in range(3)]
        S, avail = geometry_vars(m, q, cap, cuts)
        for u, v in zip(S, shape):
            m.add(u == v)
        for rule in cuts:
            if rule["frame"] == q["框"] and "specs" in rule:
                m.add_forbidden_assignments(
                    list(inv.values()), [[rule["specs"].get(k, 0) for k in inv]]
                )
        if "核心" in q or "空地" in q:
            continue
        ep = endpoint(q)
        need = [deficit(m, flows(inv, t) + ep[t]) for t in TAGS]
        leave = sum(need)
        receive = leave - sum(flows(inv, t) + ep[t] for t in TAGS)
        boundary = receive + leave
        cross.append(boundary)
        body = sum(SIZE[k][0] * SIZE[k][1] * v for k, v in inv.items())
        load = (
            body
            + 3 * sum(PORTS[k] * v for k, v in inv.items())
            + 2 * (len(q.get("墙口", [])) + boundary)
        )
        m.add(floor <= 8 * avail - load)
    for k, n in inventory.items():
        m.add(sum(inv[k] for inv in rows) == n)
    s, rec = balance(m, sum(cross), floor, sec, seed)
    return (
        [row(q, {k: s.value(v) for k, v in inv.items()}) for q, inv in zip(qs, rows)]
        if s
        else None
    ), rec
