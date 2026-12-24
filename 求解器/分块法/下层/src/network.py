from collections import Counter, defaultdict
from random import Random
from common import *
from problem import core_options, core_bound, reserved_rects, normalize_core, normalize_boxes


def network(p, free, seed, variant=None):
    # 半速设备有两种接法，墙口的剩余矿种有三种排序。两者共用种子索引。
    if variant is None:
        variant = seed % 6
    rng = Random(seed)
    x, y, w, h = p["框"]
    direct_mode = p.get("边界规则", {}).get("direct_mode", "both")
    half_three = bool(p.get("边界规则", {}).get("half_leaf_three_way", False))
    units = []
    supply = defaultdict(list)
    demand = defaultdict(list)

    def add(kind, name, px=0, py=0, d=0, **kw):
        i = len(units)
        units.append(dict(kind=kind, name=name, x=px, y=py, d=d, **kw))
        return i

    raw_wall_quota = p.get("墙口配额")
    if raw_wall_quota is None:
        raw_wall_quota = (p.get("边界规则") or {}).get("墙口配额")
    if raw_wall_quota is None:
        for k, r in enumerate(p.get("墙口", [])):
            for j in range(r.get("数", 1)):
                px, py = edge([0, 0, w, h], r["边"], r["起"] + 3 * j)
                i = add(
                    "仓库取货口", f"墙{k}.{j}", px, py, (SIDES.index(r["边"]) + 2) % 4, item=r["矿"]
                )
                supply[r["矿"]].append((i, 20))
    else:
        quota_rem = {str(k_o): int(v_o) for k_o, v_o in raw_wall_quota.items() if int(v_o) > 0}
        slot_entries = []
        for k, r in enumerate(p.get("墙口", [])):
            for j in range(r.get("数", 1)):
                px, py = edge([0, 0, w, h], r["边"], r["起"] + 3 * j)
                mx, my = edge([0, 0, w, h], r["边"], r["起"] + 3 * j + 1)
                slot_entries.append((k, j, r["边"], px, py, mx, my))
        assigned_ores = [None] * len(slot_entries)
        free_slot_ids = list(range(len(slot_entries)))
        out_ore_anchors = []
        for pin_r in p.get("过界带", []):
            if pin_r["向"] == "出" and quota_rem.get(pin_r["货"], 0) > 0:
                sd_p = SIDES.index(pin_r["边"])
                len_p = h if sd_p % 2 else w
                if not free and pin_r.get("格") is not None:
                    mid_t = pin_r["格"]
                elif "局段" in pin_r and pin_r["局段"] is not None:
                    mid_t = (pin_r["局段"][0] + pin_r["局段"][1]) // 2
                elif "段" in pin_r and pin_r["段"] is not None:
                    ax0 = y if sd_p % 2 else x
                    mid_t = (pin_r["段"][0] + pin_r["段"][1]) // 2 - ax0
                else:
                    mid_t = len_p // 2
                ax_p, ay_p = edge([0, 0, w, h], pin_r["边"], max(0, min(len_p - 1, mid_t)))
                out_ore_anchors.append((pin_r["货"], ax_p, ay_p))
        if variant > 0:
            rng.shuffle(out_ore_anchors)
        for ore_item, ax_p, ay_p in out_ore_anchors:
            if quota_rem.get(ore_item, 0) <= 0 or not free_slot_ids:
                continue
            best_sid = min(
                free_slot_ids,
                key=lambda s_id: (
                    abs(slot_entries[s_id][5] - ax_p) + abs(slot_entries[s_id][6] - ay_p),
                    rng.random() if variant > 0 else s_id,
                ),
            )
            assigned_ores[best_sid] = ore_item
            quota_rem[ore_item] -= 1
            free_slot_ids.remove(best_sid)
        rem_pool = [
            ore_item
            for ore_item in sorted(quota_rem)
            for _ in range(quota_rem[ore_item])
        ]
        rem_pool.extend([None] * max(0, len(free_slot_ids) - len(rem_pool)))
        if variant % 3 == 1:
            rem_pool.reverse()
        elif variant % 3 == 2:
            rng.shuffle(rem_pool)
        for s_id, ore_item in zip(free_slot_ids, rem_pool):
            assigned_ores[s_id] = ore_item
        for (k, j, side_w, px, py, _, _), ore_item in zip(slot_entries, assigned_ores):
            if ore_item is None:
                add(
                    "禁放区",
                    f"闲墙{k}.{j}",
                    px,
                    py,
                    dimensions=([1, 3] if side_w == "左" else [3, 1]),
                )
            else:
                i = add(
                    "仓库取货口",
                    f"墙{k}.{j}",
                    px,
                    py,
                    (SIDES.index(side_w) + 2) % 4,
                    item=ore_item,
                )
                supply[ore_item].append((i, 20))
    for idx, (rx, ry, rw, rh) in enumerate(reserved_rects(p)):
        add(
            "禁放区",
            f"保留{idx}" if idx else "保留",
            rx - x,
            ry - y,
            dimensions=[rw, rh],
            reserve_index=idx,
        )
    if c := normalize_core(p):
        a, b = c["位置"]
        a -= x
        b -= y
        opts = [o for o in core_options(p) if not core_bound(p, o)]
        if not opts:
            raise SearchMiss("核心几何无可用朝向")
        axis, feeds = rng.choice(opts)
        add("协议核心", "核心", a, b, axis=axis)

        def mouth(side, offset, out, item):
            px, py = edge([a, b, 9, 9], side, offset)
            d = SIDES.index(side)
            return add(
                "核口",
                f"核{side}{offset}",
                px,
                py,
                d if out else (d + 2) % 4,
                side=side,
                output=out,
                item=item,
                offset=offset,
            )

        slots = {s: rng.sample([1, 4, 7], 3) for s in axis}
        for side, item in feeds:
            # A pin on the same face may impose the only usable port.
            # Keep the random order for all other ports.
            start = a if side in "上下" else b
            at_edge = ({"左": a, "右": w-a-9, "上": b, "下": h-b-9}[side] == 0)
            if at_edge and not free and direct_mode != "none":
                for pin in p["过界带"]:
                    if (pin["边"], pin["向"], pin["货"], pin["速"]) != (side, "出", item, 20):
                        continue
                    if pin.get("格") is None:
                        continue
                    offset = pin["格"] - start
                    if offset in slots[side]:
                        slots[side].remove(offset)
                        slots[side].append(offset)
                        break
            i = mouth(side, slots[side].pop(), True, item)
            supply[item].append((i, 20))
        has_in_pin_side = {
            r["边"] for r in p["过界带"] if r["向"] == "进"
        }
        inputs = [
            (s, t)
            for s in SIDES
            if s not in axis
            for t in range(1, 8)
            if (
                0 <= step(edge([a, b, 9, 9], s, t), SIDES.index(s))[0] < w
                and 0 <= step(edge([a, b, 9, 9], s, t), SIDES.index(s))[1] < h
            )
            or (
                direct_mode == "both"
                and s in has_in_pin_side
                and edge([a, b, 9, 9], s, t)
                in {edge([0, 0, w, h], s, z) for z in range(h if s in "左右" else w)}
            )
        ]
        rng.shuffle(inputs)
        for item, q in demand_rows(c["收货"]):
            if not inputs:
                raise SearchMiss("该朝向的核心存货口无可接格")
            i = mouth(*inputs.pop(), False, item)
            demand[item].append((i, q))
    for j, r in enumerate(p["过界带"]):
        side = r["边"]
        sd = SIDES.index(side)
        incoming = r["向"] == "进"
        fixed_slot = not free and r.get("格") is not None
        length = h if sd % 2 else w
        if fixed_slot:
            at = r["格"]
            span = 1
        elif "局段" in r and r["局段"] is not None:
            lo_s, hi_s = r["局段"]
            at = lo_s
            span = hi_s - lo_s + 1
        elif "段" in r and r["段"] is not None:
            axis0 = y if sd % 2 else x
            lo_s, hi_s = r["段"][0] - axis0, r["段"][1] - axis0
            at = lo_s
            span = hi_s - lo_s + 1
        else:
            at = 0
            span = length
        px, py = edge([0, 0, w, h], side, at)
        i = add(
            "边口",
            f"界{j}",
            px,
            py,
            (sd + 2) % 4 if incoming else sd,
            pin=j,
            virtual=True,
            pinned=fixed_slot,
            dimensions=[span, 1],
            incoming=incoming,
        )
        (supply if incoming else demand)[r["货"]].append((i, r["速"]))
    fixed = len(units)
    for k, count in p["规格"].items():
        r = SPECS[k]
        for j in range(count):
            i = add(r["机型"], f"{k}.{j+1}", spec=k)
            for key, pool in [("进货", demand), ("出货", supply)]:
                for item, _, rates in r[key]:
                    pool[item].extend((i, q) for q in rates)
    for j, b in enumerate(normalize_boxes(p)):
        i = add("协议储存箱", f"箱{j}", box=j)
        for item, q in demand_rows(b["收货"]):
            demand[item].append((i, q))
    half_plants = [i for i, u in enumerate(units) if "半圈种植" in u.get("spec", "") or (half_three and u.get("spec") == "砂叶半载粉碎")]
    dual_ports = {
        i for n, i in enumerate(half_plants) if (variant if n == 0 else rng.randrange(2)) % 2 == 0
    }
    nets = []

    def junction(kind, item):
        return add(kind, f"{kind}.{len(units)}", item=item)

    for item in sorted(supply.keys() | demand.keys()):
        src = list(supply[item])
        dst = list(demand[item])
        rng.shuffle(src)
        rng.shuffle(dst)
        # Prefer intact full circles for full-rate sinks. A residual half-circle
        # producer can then choose its second machine port or a real splitter.
        src.sort(key=lambda v: "半圈种植" in units[v[0]].get("spec", ""))
        rem = []
        for i, q in src:
            j = next((n for n, (_, r) in enumerate(dst) if r == q), None)
            if j is None:
                rem.append((i, q))
            else:
                nets.append((i, dst.pop(j)[0], item, q))
        if not rem:
            continue
        # Match residual lane capacities, keeping each prescribed mouth intact
        # by placing branching and joining devices where the lane changes speed.
        parts = []
        bysrc = defaultdict(list)
        bydst = defaultdict(list)
        a = b = 0
        left = rem[0][1]
        right = dst[0][1]
        while a < len(rem):
            q = min(left, right)
            idx = len(parts)
            parts.append([rem[a][0], dst[b][0], item, q])
            bysrc[a].append(idx)
            bydst[b].append(idx)
            left -= q
            right -= q
            if not left:
                a += 1
                if a < len(rem):
                    left = rem[a][1]
            if not right:
                b += 1
                if b < len(dst):
                    right = dst[b][1]

        def branch(end, ids, root):
            kind = "分流器" if end == 0 else "汇流器"
            mid = junction(kind, item)
            ends = (root, mid) if end == 0 else (mid, root)
            nets.append((*ends, item, sum(parts[n][3] for n in ids)))
            for n in ids[:2] if len(ids) > 3 else ids:
                parts[n][end] = mid
            if len(ids) > 3:
                branch(end, ids[2:], mid)

        for end, groups, lanes in [(0, bysrc, rem), (1, bydst, dst)]:
            for lane, ids in groups.items():
                if len(ids) < 2:
                    continue
                root = lanes[lane][0]
                if end == 0 and root in dual_ports and [parts[n][3] for n in ids] == [10, 10]:
                    continue
                branch(end, ids, root)
        nets.extend(tuple(v) for v in parts)
    return units, nets, fixed


TYPES = {
    "仓库取货口": 0,
    "供电桩": 2,
    "禁放区": 5,
    "协议核心": 6,
    "核口": 7,
    "分流器": 8,
    "汇流器": 9,
}


def save_state(path, p, units, nets):
    w, h = p["框"][2:]
    rows = [[w, 0, h, len(units), len(nets)]]
    for b in units:
        typ = (10 if b["incoming"] else 11) if b.get("virtual") else TYPES.get(b["kind"], 1)
        rows.append([typ, b["x"], b["y"], *(b.get("dimensions") or SIZES[b["kind"]]), b["d"]])
    mats = []
    for a, b, item, q in nets:
        if (item, q) not in mats:
            mats.append((item, q))
        rows.append([a, b, mats.index((item, q)), 0])
    # Only the designated reservation can move. Fixed poles and idle wall
    # slots use the same obstacle type and must retain their coordinates.
    if motion := p.get("_mobility"):
        core = next((i for i,u in enumerate(units) if u["kind"] == "协议核心"), -1)
        reserve = next((i for i,u in enumerate(units) if u.get("reserve_index") == 0), -1)
        rows.append(["MOTION", core if motion.core else -1,
                     reserve if motion.reserve_size else -1,
                     int(not any(r.get("边") for r in (p.get("核心") or {}).get("出矿", ()))),
                     int(motion.full_walls), *p["框"][:2], *p["根框"]])
    path.write_text("".join(" ".join(map(str, row)) + "\n" for row in rows))
    return mats


def solution(path, p, units, mats):
    rows = iter(path.read_text().splitlines())
    _, _, _, n, m = map(int, next(rows).split())
    bodies = []
    for i in range(n):
        typ, x, y, _, _, d = map(int, next(rows).split())
        body = units[i].copy() if i < len(units) else dict(kind="供电桩", name=f"桩{i}")
        body.update(x=x + p["框"][0], y=y + p["框"][1], d=d, active=typ != 3)
        bodies.append(body)
    if p.get("_mobility"):
        for u in bodies:
            if u["kind"] == "协议核心":
                cx, cy = u["x"], u["y"]
                if u["d"] % 2:
                    u["axis"] = "上下" if u["axis"] == "左右" else "左右"
            elif u["kind"] == "核口":
                side = SIDES[u["d"] if u["output"] else (u["d"] + 2) % 4]
                u.update(side=side, offset=u["x"]-cx if side in "上下" else u["y"]-cy)
    nets = []
    for _ in range(m):
        a, b, mat, l, *coords = map(int, next(rows).split())
        direct = any(
            u.get("virtual") or u["kind"] in ("分流器", "汇流器")
            for u in (bodies[a], bodies[b])
        )
        min_len = 2 if direct else 3
        if len(coords) != l * 2 or l < min_len:
            raise InvalidCandidate("走线长度不足")
        pts = [(x + p["框"][0], y + p["框"][1]) for x, y in zip(coords[::2], coords[1::2])]
        nets.append((a, b, *mats[mat], pts))
    return bodies, nets
