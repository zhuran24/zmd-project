from collections import Counter, defaultdict
import json, subprocess
from common import *
from fixture import fixture
from problem import reserved_rects, normalize_boxes


def _direct_aware_fixture(p, pins, seed, direct_pins):
    if not direct_pins:
        return fixture(p, pins, seed)
    x, y, w, h = p["框"]
    pieces = []
    tails = {}
    for side in SIDES:
        group = [r for r in pins if r["边"] == side]
        if not group:
            continue
        sd = SIDES.index(side)
        dx, dy = D[sd]
        has_direct = any(r["线"] in direct_pins for r in group)
        offset = 1 if has_direct else 0
        sub_frame = [x + offset * dx, y + offset * dy, w, h]
        caps, paths = fixture({**p, "框": sub_frame}, group, seed)
        pieces.extend(caps)
        for pin in group:
            if not offset:
                tails[pin["线"]] = paths[pin["线"]]
                continue
            start = tuple(pin["位置"])
            forward = sd if pin["向"] == "出" else (sd + 2) % 4
            nxt = step(start, sd)
            pieces.append(
                {
                    "种类": ["传送带", SIDES[(forward + 2) % 4], SIDES[forward]],
                    "名": f"试接带{side}{pin['格']}",
                    "位置": list(nxt),
                }
            )
            tail = paths[pin["线"]]
            assert nxt == tail[0]
            tails[pin["线"]] = [start, *tail]
    return pieces, tails


def certify(
    p,
    free,
    bodies,
    nets,
    work,
    timeout,
    seed,
    *,
    make_fixture=fixture,
    allow_fixture_corners=False,
    allow_boundary_bridge=None,
):
    root_w, root_h = p.get("根框", [70, 70])
    if allow_boundary_bridge is None:
        allow_boundary_bridge = bool(
            p.get("边界规则", {}).get("allow_boundary_bridge", True)
        )
    prefix = f"块{p['框'][0]},{p['框'][1]}/"
    bodies = [{**u, "name": prefix + u["name"]} for u in bodies]
    core_name = prefix + "核心"
    doc = {"版本": 1, "施工": [], "开局": []}
    tracks = defaultdict(list)
    pins = {}
    through_belts = set()
    direct_pins = set()
    specs = Counter()
    frame = rect_cells(p["框"])
    reserved = {pt for r in reserved_rects(p) for pt in rect_cells(r)}
    norm_boxes = normalize_boxes(p)
    for u in bodies:
        if not u["active"]:
            continue
        k = u["kind"]
        name = u["name"]
        side = SIDES[u["d"]]
        pos = [u["x"], u["y"]]
        if k in ("边口", "禁放区"):
            continue
        if k == "核口":
            if u["output"]:
                doc["开局"].append(
                    [
                        "指向",
                        core_name,
                        u["side"] + " " + str([1, 4, 7].index(u["offset"]) + 1),
                        u["item"],
                    ]
                )
            continue
        if k == "协议核心":
            kind = [k, u["axis"]]
        elif k == "仓库取货口":
            kind = [k, side]
            doc["开局"].append(["指向", name, 1, u["item"]])
        elif k == "供电桩":
            kind = [k]
        elif k == "分流器":
            kind = [k, SIDES[(u["d"] + 2) % 4]]
        elif "spec" in u:
            spec = SPECS[u["spec"]]
            specs[u["spec"]] += 1
            kind = ["制造", k, side]
            if "投种" in spec:
                doc["开局"].append(["放货", name, *spec["投种"]])
        else:
            kind = [k, side]
        doc["施工"].append({"种类": kind, "名": name, "位置": pos})
    if specs != Counter(p["规格"]):
        raise InvalidCandidate("台数不符")
    flows = defaultdict(Counter)
    expected = set()

    def body_name(u):
        return core_name if u["kind"] == "核口" else u["name"]

    for a, b, item, q, path in nets:
        if len(path) == 3 and bodies[a].get("virtual") and bodies[b].get("virtual"):
            through_belts.add(frozenset((bodies[a]["pin"], bodies[b]["pin"])))
        if len(path) == 2:
            if bodies[a].get("virtual") and bodies[b]["kind"] not in ("分流器", "汇流器"):
                direct_pins.add(bodies[a]["pin"])
            elif bodies[b].get("virtual") and bodies[a]["kind"] not in ("分流器", "汇流器"):
                direct_pins.add(bodies[b]["pin"])
        for z, end in ((a, 0), (b, 1)):
            flows[z, end][item, q] += 1
        for z, pi, pj, io in [(a, 0, 1, "进"), (b, -1, -2, "出")]:
            u = bodies[z]
            if not u.get("virtual"):
                continue
            lane = u["pin"]
            spec = p["过界带"][lane]
            side = spec["边"]
            pos = path[pj]
            t = slot_at(p["框"], side, pos)
            if (
                lane in pins
                or pos != edge(p["框"], side, t)
                or path[pi] != step(pos, SIDES.index(side))
                or pos not in frame
                or (spec["货"], spec["速"], spec["向"]) != (item, q, io)
                or (not free and spec.get("格") is not None and t != spec["格"])
            ):
                raise InvalidCandidate("过界带端点或方向不符")
            pins[lane] = {**spec, "格": t, "线": lane, "名": u["name"], "位置": list(pos)}
        for prior, pos, nxt in zip(path, path[1:], path[2:]):
            if pos not in frame:
                raise InvalidCandidate("带子出框")
            tracks[pos].append((direction(pos, prior), direction(pos, nxt)))
        for j, (src, dst) in enumerate(zip(path, path[1:])):
            # External fixture type/name may differ, match its contact geometrically.
            src_name = body_name(bodies[a]) if j == 0 and not bodies[a].get("virtual") else None
            dst_name = (
                body_name(bodies[b])
                if j == len(path) - 2 and not bodies[b].get("virtual")
                else None
            )
            expected.add((src, dst, src_name, dst_name))
    if len(pins) != len(p["过界带"]) or len({(tuple(r["位置"]), r["边"]) for r in pins.values()}) != len(pins):
        raise InvalidCandidate("边口缺失或复用")
    by_cell = defaultdict(set)
    for lane, r in pins.items():
        by_cell[tuple(r["位置"])].add(lane)
    if any(len(lanes) > 1 and frozenset(lanes) not in through_belts for lanes in by_cell.values()):
        raise InvalidCandidate("同格两口必须是同一条单格中转带的两端")
    for i, u in enumerate(bodies):
        if "spec" in u:
            for end, io in [(0, "出货"), (1, "进货")]:
                wanted = Counter((item, q) for item, _, qs in SPECS[u["spec"]][io] for q in qs)
                actual = flows[i, end]
                if actual == wanted:
                    continue
                if (
                    end == 0
                    and "半圈种植" in u["spec"]
                    and actual == Counter({(SPECS[u["spec"]]["配方"], 10): 2})
                ):
                    continue
                if (
                    end == 0
                    and u["spec"] == "砂叶半载粉碎"
                    and actual == Counter({("砂叶粉末", 10): 3})
                ):
                    continue
                raise InvalidCandidate(f"{u['name']} 逐口载荷不符")
        if "box" in u and flows[i, 1] != Counter(demand_rows(norm_boxes[u["box"]]["收货"])):
            raise InvalidCandidate("成品箱逐口载荷不符")
        if u["kind"] in ("分流器", "汇流器"):
            qin = sum(q * n for (item, q), n in flows[i, 1].items())
            if qin != sum(q * n for (item, q), n in flows[i, 0].items()):
                raise InvalidCandidate("分汇不守恒")
    for pos, arcs in sorted(tracks.items()):
        if len(arcs) == 1:
            a, b = arcs[0]
            if a == b:
                raise InvalidCandidate("带子折返")
            kind = ["传送带", SIDES[a], SIDES[b]]
        elif (
            len(arcs) == 2
            and all((a + 2) % 4 == b for a, b in arcs)
            and arcs[0][0] % 2 != arcs[1][0] % 2
        ):
            kind = ["桥接器", "上"]
        else:
            raise InvalidCandidate("线路冲突")
        doc["施工"].append({"种类": kind, "位置": list(pos)})
    pins = [pins[i] for i in range(len(pins))]
    if make_fixture is fixture and direct_pins:
        caps, tails = _direct_aware_fixture(p, pins, seed, direct_pins)
    else:
        caps, tails = make_fixture(p, pins, seed)
    sealed = {**doc, "施工": doc["施工"] + caps}
    f = work / "sealed.json"
    write(f, sealed)
    sim = subprocess.run([SIM, f, "--走", "0"], capture_output=True, timeout=max(0.01, timeout))
    if sim.returncode:
        why = sim.stderr.decode().strip()
        if "历史端口数不合或现布局走不通" in why:
            raise InvalidCandidate(why)
        raise InvalidCandidate("正式组装拒绝 " + why)
    data = json.loads(sim.stdout)
    rows = data["摆件"]
    if (
        data.get("版本") != 1
        or len(rows) != len(sealed["施工"])
        or any("状态" not in u for u in rows)
    ):
        raise RuntimeError("正式组装图面字段不全")
    occupied = set()
    physical = {}
    powered = 0
    contacts = {}
    origins = {}
    external = {}
    interfaces = {(tuple(r["位置"]), r["边"], r["向"] == "出") for r in pins}
    for j, u in enumerate(rows):
        name = u["名"]
        k = u["种类"]
        occ = rect_cells(u["矩形"])
        if j < len(doc["施工"]):
            if not occ <= frame or occ & (reserved | occupied):
                raise InvalidCandidate("块内占地错误")
            occupied.update(occ)
            if u["有电"] is False:
                raise InvalidCandidate("无电 " + str(name))
            powered += u["有电"] is True
        else:
            if occ & frame:
                if k == "供电桩" and not (occ & (reserved | occupied)):
                    occupied.update(occ & frame)
                else:
                    raise FixtureFailure("封口侵入块内")
            x, y, w, h = p["框"]
            if not allow_fixture_corners and any(not (x <= i < x + w or y <= j < y + h) for i, j in occ):
                raise FixtureFailure("封口超出各边的外侧条带")
            for pt in occ:
                external[pt] = u
        if j < len(doc["施工"]) and k in ("桥接器", "分流器", "汇流器", "传送带", "物品准入口"):
            for port in u["端口"]:
                pos = tuple(port["格"])
                peer = step(pos, SIDES.index(port["边"]))
                if (
                    peer not in frame
                    and 0 <= peer[0] < root_w
                    and 0 <= peer[1] < root_h
                    and (pos, port["边"], port["出"]) not in interfaces
                ):
                    if (
                        k == "桥接器"
                        and allow_boundary_bridge
                        and (pos, port["边"], not port["出"]) in interfaces
                    ):
                        continue
                    raise InvalidCandidate("运输件在公共边暴露了题目以外的端口")
        for pt in occ:
            physical[pt] = name
        for port in u["端口"]:
            if not port["接通"]:
                continue
            pos = tuple(port["格"])
            other = step(pos, SIDES.index(port["边"]))
            contacts[pos, other, port["出"]] = port["单位号"]
            origins[port["单位号"]] = k
    for r in pins:
        path = tails[r["线"]]
        out = r["向"] == "出"
        if path[0] != tuple(r["位置"]) or external[path[-1]]["种类"] != "协议储存箱":
            raise FixtureFailure("封口线未到达指定试箱")
        for pos, nxt in zip(path, path[1:]):
            if (pos, nxt, out) not in contacts or (nxt, pos, not out) not in contacts:
                raise InvalidCandidate("封口线在正式图面未接通")
    intended = set()
    for a, b, an, bn in expected:
        if (
            (a, b, True) not in contacts
            or (b, a, False) not in contacts
            or (an and physical.get(a) != an)
            or (bn and physical.get(b) != bn)
        ):
            raise InvalidCandidate(f"实物端口未对接 {a} → {b}")
        intended.add((a, b))
    # Bridge cells also expose idle reverse channels. Only disconnected passive
    # bridge lanes may contribute extra contacts inside the block.
    active = set()
    for a, b in intended:
        active.update((contacts[a, b, True], contacts[b, a, False]))
    for (a, b, out), uid in contacts.items():
        if not out or (a, b) in intended or (a not in frame and b not in frame):
            continue
        # An extra dormant bridge output can face a used bridge/machine inlet.
        # It has no source. A real producer or active lane feeding it is unsafe.
        if origins[uid] != "桥接器" or uid in active:
            raise InvalidCandidate(f"额外的出货通道 {a} → {b}")
    return {
        "施工清单": doc,
        "实际格位": pins,
        "静态检查": {
            "通过": True,
            "模拟步数": 0,
            "正式图面版本": data["版本"],
            "块内摆件数": len(doc["施工"]),
            "占用格": len(occupied),
            "有电设备数": powered,
            "完整线路数": len(nets),
            "核对接通段数": len(intended),
            "桥接器数": sum(r["种类"] == "桥接器" for r in rows[: len(doc["施工"])]),
            "封到试箱路数": len(pins),
            "临时施工": caps,
            "正式摆件总数": len(rows),
        },
        "线路": [
            {
                "从": body_name(bodies[a]),
                "到": body_name(bodies[b]),
                "货": item,
                "速": q,
                "路径": pts,
            }
            for a, b, item, q, pts in nets
        ],
    }
