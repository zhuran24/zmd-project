"""给定两级库存，在每条真实共边同时解整数多货速网络和负荷余量账。"""

from collections import Counter, defaultdict
from copy import deepcopy
from allocation_a import (
    FACTORY,
    HALF,
    INS,
    PORTS,
    RUN,
    SHAPE,
    SIDES,
    SIZE,
    TAGS,
    TOTAL,
    assign_child,
    blanks,
    capacity,
    cp,
    deficit,
    demand_rows,
    edge,
    endpoint,
    flows,
    geometry,
    make_root,
    read,
    rect_cells,
    row,
    seam,
    shapes,
    side_of,
    slots,
    stocks,
    sys,
    walls,
    write,
)
from regions import present


def account(r):
    q = r["合同"]
    n = sum(q["规格"].values())
    body = sum(SIZE[k][0] * SIZE[k][1] * v for k, v in q["规格"].items())
    machine_ports = sum(PORTS[k] * v for k, v in q["规格"].items())
    sinks = Counter(demand_rows(q.get("核心", {}).get("收货", [])))
    for k, v in q["规格"].items():
        sinks.update({t: z * v for t, z in INS[k].items()})
    incoming = Counter((p["货"], p["速"]) for p in q["过界带"] if p["向"] == "进")
    via = sum((incoming - sinks).values())
    w, h = q["框"][2:]
    wall = len(q.get("墙口", []))
    avail = (
        w * h
        - body
        - 3 * wall
        - 4 * r["电桩"]
        - 81 * ("核心" in q)
        - 36 * ("空地" in q)
    )
    load = body + 3 * machine_ports + 2 * wall + 2 * len(q["过界带"]) + 4 * via
    return dict(
        n=n,
        body=body,
        machine_ports=machine_ports,
        wall=wall,
        ports=len(q["过界带"]),
        transit=via,
        avail=avail,
        load=load,
        margin=8 * avail - load,
    )


def lanes(
    rows,
    region,
    sec,
    seed,
    external=(),
    inventory=None,
    cap=None,
    cuts=(),
    focus=None,
    fixed_edges=None,
):
    qs = [r["合同"] for r in rows]
    adj = seam(qs)
    m = cp.CpModel()
    ports = defaultdict(list)
    links = []
    cross = []
    macro = []
    floor = m.new_int_var(-4900, 4900, "最紧叶")
    variable = inventory is not None
    stock = (
        [stocks(m, inventory, cap) for q in qs] if variable else [q["规格"] for q in qs]
    )
    if variable:
        for k, n in inventory.items():
            m.add(sum(st[k] for st in stock) == n)
        for i, (q, st) in enumerate(zip(qs, stock)):
            shape = [sum(n for k, n in st.items() if SHAPE[k] == z) for z in range(3)]
            shapes(m, q, shape, cap, ())
            for cut in cuts:
                if cut["frame"] != q["框"]:
                    continue
                terms = (
                    zip(shape, cut["shape"])
                    if "shape" in cut
                    else ((st.get(k, 0), n) for k, n in cut["specs"].items())
                )
                flags = []
                for count, old in terms:
                    if old:
                        flag = m.new_bool_var("")
                        m.add(count <= old - 1 + cap * (1 - flag))
                        flags.append(flag)
                m.add(sum(flags) >= 1)
    ep_local = [endpoint(q) for q in qs]
    for i, s, io, it, rt in external:
        ep_local[i][it, rt] += 1 if io == "进" else -1
    limits = {
        t: sum(max(0, e[t] + flows(q["规格"], t)) for e, q in zip(ep_local, qs))
        for t in TAGS
    }
    for (i, j), (side, lo, hi, legal) in adj.items():
        if any("空地" in qs[a] for a in (i, j)):
            continue
        d = SIDES.index(side)
        edgevars = []
        for a, b, e in [(i, j, d), (j, i, (d + 2) % 4)]:
            for t in TAGS:
                limit = len(legal) if variable else min(len(legal), limits[t])
                for z, io, f in [(a, "出", e), (b, "进", (e + 2) % 4)]:
                    if "核心" not in qs[z]:
                        continue
                    c = qs[z]["核心"]
                    axis = f % 2
                    side_z = SIDES[f]
                    out = side_z in c["出矿轴"]
                    accepted = (
                        Counter({(r["矿"], 20): r["数"] for r in c["出矿"]})
                        if out
                        else Counter(demand_rows(c["收货"]))
                    )
                    ts = (1, 4, 7) if out else range(1, 8)
                    room = sum(c["位置"][axis] + v in legal for v in ts)
                    if out != (io == "出"):
                        limit = 0
                    else:
                        limit = min(limit, accepted[t], room)
                if limit:
                    v = m.new_int_var(0, limit, "")
                    if fixed_edges is not None:
                        locked, old = fixed_edges
                        if a in locked or b in locked:
                            m.add(v == old[a, b, t])
                    ports[a, t, e, "出"].append(v)
                    ports[b, t, (e + 2) % 4, "进"].append(v)
                    links.append((a, b, t, v))
                    edgevars.append(v)
        # 核心邻边的所有货速共用直道容量。
        for z, f in ((i, d), (j, (d + 2) % 4)):
            if "核心" in qs[z]:
                c = qs[z]["核心"]
                ts = (1, 4, 7) if SIDES[f] in c["出矿轴"] else range(1, 8)
                m.add(sum(edgevars) <= sum(c["位置"][f % 2] + v in legal for v in ts))
        m.add(sum(edgevars) <= len(legal))
        cross.extend(edgevars)
        if region[i] != region[j]:
            macro.extend(edgevars)
    for i, side, io, it, rate in external:
        ports[i, (it, rate), SIDES.index(side), io].append(1)
    for i, q in enumerate(qs):
        ep = endpoint(q)
        dmd = Counter(demand_rows(q.get("核心", {}).get("收货", [])))
        for k, v in stock[i].items():
            dmd.update({t: z * v for t, z in INS[k].items()})
        inc = []
        bounds = []
        via = []
        mid = []
        w, h = q["框"][2:]
        for t in TAGS:
            ins = [sum(ports[i, t, d, "进"]) for d in range(4)]
            outs = [sum(ports[i, t, d, "出"]) for d in range(4)]
            m.add(ep[t] + flows(stock[i], t) + sum(ins) == sum(outs))
            inc.extend(ins)
            bounds.extend(ins + outs)
            via.append(deficit(m, sum(ins) - dmd[t]))
            for d, z in enumerate(ins):
                mid.append(
                    max(0, (h, w)[d % 2] - 2)
                    * deficit(m, z - dmd[t] - sum(outs) + outs[(d + 2) % 4])
                )
        if "核心" in q or "空地" in q:
            if "空地" in q:
                m.add(sum(bounds) == 0)
            else:
                m.add(
                    sum(bounds)
                    == len(list(demand_rows(q["核心"]["收货"])))
                    + sum(r["数"] for r in q["核心"]["出矿"])
                )
            continue
        acc = account(rows[i])
        if variable:
            acc["body"] = sum(SIZE[k][0] * SIZE[k][1] * v for k, v in stock[i].items())
            acc["machine_ports"] = sum(PORTS[k] * v for k, v in stock[i].items())
            acc["avail"] = w * h - acc["body"] - 3 * acc["wall"] - 4
        avail = acc["avail"] - acc["wall"]
        incoming = sum(inc)
        through = sum(via)
        m.add(avail >= incoming)
        cost = 2 * (incoming + through) + sum(mid)
        m.add(2 * avail >= cost)
        m.add(2 * avail >= cost + sum(dmd.values()) - incoming + through)
        margin = (
            8 * acc["avail"]
            - acc["body"]
            - 3 * acc["machine_ports"]
            - 2 * acc["wall"]
            - 2 * sum(bounds)
            - 4 * through
        )
        m.add(floor <= margin - (50 if i == focus else 0))
        if i == focus:
            m.add(through == 0)
            m.add(
                4 * acc["avail"]
                >= acc["body"] + 4 * sum(bounds) + 2 * acc["machine_ports"]
            )
    from linear import integer

    total = sum(cross)
    m.minimize(total)
    s, first = integer(m, sec * 0.55)
    rec = dict(first=first)
    if s is not None:
        limit = (s.value(total) * 110 + 99) // 100
        m.add(total <= limit)
        m.maximize(512 * floor - total)
        s2, second = integer(m, sec * 0.45)
        if s2 is not None and s2.value(floor) >= s.value(floor):
            s = s2
        rec.update(
            second=second, cross=s.value(total), limit=limit, floor=s.value(floor)
        )
    if s is None:
        return None, rec
    lines = [[a, b, *t, s.value(v)] for a, b, t, v in links if s.value(v)]
    if variable:
        for i, (q, st) in enumerate(zip(qs, stock)):
            rows[i] = row(q, {k: s.value(v) for k, v in st.items()})
    return lines, rec


def emit(boxes, budgets, groups, lines, cap):
    """将最终逐段流投影到大区及子叶，自物理共边构造两侧唯一协调坐标。"""
    rows = deepcopy([r for g in groups for r in g])
    reg = [i for i, n in enumerate(budgets) for _ in range(n)]
    local = [j for n in budgets for j in range(n)]
    macro_rows = []
    children = []
    tickets = [[] for _ in boxes]
    macro_lines = Counter()
    for mi, (f, g) in enumerate(zip(boxes, groups)):
        x, y, w, h = f
        stock = Counter()
        half = Counter()
        q = dict(版本=1, 框=list(f), 过界带=[])
        for r in g:
            a = r["合同"]
            stock.update(a["规格"])
            half.update(r["半圈拆分"])
            for side, t, ore in walls(a):
                ax = int(side == "左")
                q.setdefault("墙口", []).append(
                    dict(边=side, 起=a["框"][ax] + t - f[ax], 数=1, 矿=ore)
                )
            for key in ("核心", "空地"):
                if key in a:
                    q[key] = a[key]
        q["规格"] = dict(stock)
        macro_rows.append(
            dict(合同=q, 半圈拆分=dict(half), 电桩=sum(r["电桩"] for r in g))
        )
        children.append(
            [dict(块=[r for i, r in enumerate(rows) if reg[i] == mi], 线路=[]), []]
        )
    pairs = defaultdict(list)
    for a, b, it, rate, n in lines:
        fa, fb = [rows[z]["合同"]["框"] for z in (a, b)]
        side, _, _ = side_of(fa, fb)
        other = SIDES[(SIDES.index(side) + 2) % 4]
        for z, s, io in [(a, side, "出"), (b, other, "进")]:
            tag = dict(边=s, 向=io, 货=it, 速=rate)
            rows[z]["合同"]["过界带"].extend([tag] * n)
            if reg[a] != reg[b]:
                macro_rows[reg[z]]["合同"]["过界带"].extend([tag] * n)
        if reg[a] == reg[b]:
            children[reg[a]][0]["线路"].append([local[a], local[b], it, rate, n])
        else:
            macro_lines[reg[a], reg[b], it, rate] += n
            pairs[min(a, b), max(a, b)].extend([(a, b, it, rate)] * n)
    fixed = {c for r in rows for _, f in geometry(r["合同"]) for c in rect_cells(f)}
    for (a, b), items in pairs.items():
        fa, fb = [rows[z]["合同"]["框"] for z in (a, b)]
        side, _, _, ts = slots(fa, fb, fixed)
        _, lo, hi = side_of(boxes[reg[a]], boxes[reg[b]])
        other = SIDES[(SIDES.index(side) + 2) % 4]
        for j, (src, dst, it, rate) in enumerate(items):
            t = ts[(2 * j + 1) * len(ts) // (2 * len(items))]
            for z, nb, s in [(a, b, side), (b, a, other)]:
                tickets[reg[z]].append(
                    [reg[nb], s, "出" if z == src else "进", it, rate, lo, hi, t]
                )
                children[reg[z]][1].append(local[z])
    macro = dict(块=macro_rows, 线路=[[*k, v] for k, v in sorted(macro_lines.items())])
    return dict(
        macro=macro, children=children, tickets=tickets, cap=cap, budgets=budgets
    )
