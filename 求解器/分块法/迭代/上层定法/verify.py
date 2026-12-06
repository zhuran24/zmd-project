"""从题面和合同重算物理账；不读取切分树、几何文字或分配模型。"""

import argparse
import json
from collections import Counter, defaultdict
from ortools.sat.python import cp_model as cp
from data import problem, walls, SHAPE, SPECS, SIZES3, SIDES, demand_rows, pack, validate_contract


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def cells(x, y, w, h):
    return {(a, b) for a in range(x, x + w) for b in range(y, y + h)}


def packing(w, h, shapes, poles, seconds):
    bare = pack(w, h, tuple(shapes), seconds)
    if not poles or bare == "证无解":
        return bare, bare
    # The legacy pack API silently zips off a fourth count. Model the poles explicitly.
    m = cp.CpModel()
    ix, iy = [], []
    for (a, b), n in zip([*SIZES3, (2, 2)], [*shapes, poles]):
        last = None
        for _ in range(n):
            rot = m.new_bool_var("") if a != b else 0
            W, H = a + (b - a) * rot, b + (a - b) * rot
            X, Y = m.new_int_var(0, w - 1, ""), m.new_int_var(0, h - 1, "")
            ex, ey = m.new_int_var(0, w, ""), m.new_int_var(0, h, "")
            ix.append(m.new_interval_var(X, W, ex, ""))
            iy.append(m.new_interval_var(Y, H, ey, ""))
            if last is not None:
                m.add(Y * w + X > last)
            last = Y * w + X
    m.add_no_overlap_2d(ix, iy)
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = seconds
    st = s.solve(m)
    return bare, (
        "摆出" if st in (cp.OPTIMAL, cp.FEASIBLE) else "证无解" if st == cp.INFEASIBLE else "超时"
    )


def verify(p, plan, cap, k, pack_seconds=0.2):
    leaves = plan["块"]
    require(len(leaves) == k, "块数")
    W, H = p["框"][2:]
    owner = {}
    fixed = set()
    feeds = set()
    coords = []
    counts = Counter()
    ore_locations = Counter()
    ore_types = Counter()
    facilities = Counter()
    expected = [Counter() for _ in leaves]
    actual = [Counter() for _ in leaves]
    records = []
    for i, leaf in enumerate(leaves):
        q = leaf["合同"]
        validate_contract(q)
        x, y, w, h = q["框"]
        coords.append((x, y, w, h))
        space = cells(x, y, w, h)
        require(
            x >= 0
            and y >= 0
            and x + w <= W
            and y + h <= H
            and space
            and not space.intersection(owner),
            "覆盖越界或重叠",
        )
        owner.update(dict.fromkeys(space, i))
        balance = Counter()
        demands = Counter()
        shape = [0] * 3
        for name, n in q["规格"].items():
            require(name in p["规格"] and type(n) == int and n >= 0, "机型")
            counts[name] += n
            shape[SHAPE[name]] += n
            for field, sign in [("进货", -1), ("出货", 1)]:
                for item, _, rates in SPECS[name][field]:
                    for speed in rates:
                        balance[item, speed] += sign * n
                        if sign < 0:
                            demands[item, speed] += n
        for name, n in leaf["半圈拆分"].items():
            require(
                name in p["规格"]
                and "半圈种植" in name
                and type(n) == int
                and 0 <= n <= q["规格"].get(name, 0),
                "半圈拆分",
            )
            item = SPECS[name]["配方"]
            balance[item, 20] -= n
            balance[item, 10] += 2 * n
        n = sum(shape)
        poles = leaf["电桩"]
        require(n <= cap and type(poles) == int and poles >= (n + 7) // 8, "台数或电桩")
        for (a, b), count in zip(SIZES3, shape):
            require(not count or (w >= a and h >= b + 1) or (h >= a and w >= b + 1), "接货面")
            require(a != b or count <= (w // a) * (h // a), "方机容量")
        local_fixed = 0
        for side, start, ore in walls(q):
            t = start + (y if side == "左" else x)
            require((x == 0 if side == "左" else y + h == H), "墙口贴墙")
            occ = cells(0, t, 1, 3) if side == "左" else cells(t, H - 1, 3, 1)
            front = (1, t + 1) if side == "左" else (t + 1, H - 2)
            require(
                occ <= space
                and front in space
                and not occ.intersection(fixed | feeds)
                and front not in fixed,
                "墙口劈裂或遮挡",
            )
            ore_locations[side, t] += 1
            ore_types[ore] += 1
            fixed.update(occ)
            feeds.add(front)
            local_fixed += 4
            balance[ore, 20] += 1
        for name, size in [("核心", 9), ("空地", 6)]:
            if name not in q:
                continue
            facilities[name] += 1
            pos = q[name]["位置"] if name == "核心" else q[name]
            X, Y = pos
            occ = cells(X, Y, size, size)
            require(occ <= space and not occ.intersection(fixed | feeds), "固定件越界或重叠")
            fixed.update(occ)
            local_fixed += size * size
            if name == "核心":
                obj = q[name]
                require(
                    name in p and all(obj[f] == p[name][f] for f in ("出矿", "收货")), "核心供需"
                )
                axis = obj.get("出矿轴")
                require(
                    (axis == "左右" and X > x and X + 9 < x + w)
                    or (axis == "上下" and Y > y and Y + 9 < y + h),
                    "核心轴无双侧余格",
                )
                for row in obj["出矿"]:
                    balance[row["矿"], 20] += row["数"]
                for tag in demand_rows(obj["收货"]):
                    balance[tag] -= 1
                    demands[tag] += 1
        for r in q["过界带"]:
            require("格" not in r, "上层钉住格位")
            s, d, item, speed = (r[f] for f in ("边", "向", "货", "速"))
            actual[i][s, d, item, speed] += 1
            balance[item, speed] += 1 if d == "进" else -1
        require(not any(balance.values()), "逐货速失衡")
        avail = w * h - local_fixed - 4 * poles - sum(a * b * n for (a, b), n in zip(SIZES3, shape))
        records.append((shape, poles, avail, demands))
    require(len(owner) == W * H and counts == Counter(p["规格"]), "漏铺或总台数")
    require(
        ore_locations == Counter((s, t) for s, t, _ in walls(p))
        and ore_types == Counter(o for _, _, o in walls(p)),
        "墙口总账",
    )
    require(facilities == Counter(name for name in ("核心", "空地") if name in p), "设施数量")
    seams = defaultdict(list)
    for (x, y), i in owner.items():
        for dx, dy, s, t in [(1, 0, "右", "左"), (0, 1, "下", "上")]:
            pt = x + dx, y + dy
            j = owner.get(pt)
            if j is not None and i != j:
                free = pt not in fixed and (x, y) not in fixed
                seams[i, j].append((s, free))
                seams[j, i].append((t, free))
    traffic = Counter()
    for a, b, item, speed, n in plan["线路"]:
        require(type(n) == int and n > 0 and (a, b) in seams, "非相邻流量或条数")
        traffic[tuple(sorted((a, b)))] += n
        for i, j, d in [(a, b, "出"), (b, a, "进")]:
            expected[i][seams[i, j][0][0], d, item, speed] += n
    for (i, j), n in traffic.items():
        require(n <= sum(f for _, f in seams[i, j]), "接缝超容")
    outside = Counter()
    packs = []
    for i, ((x, y, w, h), (shape, poles, avail, demand)) in enumerate(zip(coords, records)):
        require(all(actual[i][t] >= n for t, n in expected[i].items()), "两侧合同与线路不对称")
        rest = actual[i] - expected[i]
        if rest:
            require(
                x + w == W and all(s == "右" and d == "出" for s, d, item, rate in rest), "意外外口"
            )
            require(
                sum(rest.values()) <= sum((W - 1, t) not in fixed for t in range(y, y + h)),
                "外口容量",
            )
        outside.update(rest)
        groups = actual[i]
        incoming = sum(n for (s, d, it, q), n in groups.items() if d == "进")
        via = mid = 0
        tags = {(it, q) for s, d, it, q in groups}
        for tag in tags:
            ins = [groups[s, "进", *tag] for s in SIDES]
            outs = [groups[s, "出", *tag] for s in SIDES]
            via += max(0, sum(ins) - demand[tag])
            for idx, n in enumerate(ins):
                opp = (idx + 2) % 4
                mid += max(0, (w if idx % 2 else h) - 2) * max(
                    0, n - demand[tag] - sum(outs) + outs[opp]
                )
        sinks = sum(demand.values())
        needed = max(0, 2 * (incoming + via) + mid + max(0, sinks - incoming + via) - 2 * avail)
        require(avail >= incoming and 2 * avail >= incoming + sinks, "单块带面积")
        if needed > 0:
            require(shared_possible(groups, w, h, (needed + 1) // 2), "借道带面积")
        packs.append(packing(w, h, shape, poles, pack_seconds))
    require(
        outside == Counter((r["边"], r["向"], r["货"], r["速"]) for r in p["过界带"]), "外口总账"
    )
    return dict(
        裸机身=dict(Counter(a for a, b in packs)),
        含桩=dict(Counter(b for a, b in packs)),
        逐块=packs,
    )


def shared_possible(groups, w, h, needed):
    """仅当结论依赖角格共享时，独立检验按面、货速聚合的共享量。"""
    m = cp.CpModel()
    caps = defaultdict(list)
    by_port = defaultdict(list)
    terms = []
    for (s, d, it, q), n in groups.items():
        if d != "进":
            continue
        for t in SIDES:
            other = (t, "出", it, q)
            if s == t or not groups[other]:
                continue
            pair = tuple(sorted([s, t]))
            lim = {
                tuple(sorted("左右")): h if w == 1 else 0,
                tuple(sorted("上下")): w if h == 1 else 0,
            }.get(pair, 1)
            v = m.new_int_var(0, min(lim, n, groups[other]), "")
            caps[pair].append(v)
            by_port[s, d, it, q].append(v)
            by_port[other].append(v)
            terms.append(v)
            m.add(sum(caps[pair]) <= lim)
    for port, vs in by_port.items():
        m.add(sum(vs) <= groups[port])
    m.add(sum(terms) >= needed)
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    return solver.solve(m) in (cp.OPTIMAL, cp.FEASIBLE)


if __name__ == "__main__":
    from data import RUN

    ap = argparse.ArgumentParser()
    ap.add_argument("record")
    rec = json.loads((RUN / ap.parse_args().record).read_text())
    args = rec["args"]
    print(verify(problem(args["width"]), rec["plan"], args["cap"], args["k"]))
