from collections import Counter, defaultdict
from itertools import product, combinations
from random import Random
from common import *


def reserved_rects(p):
    """Normalize 空地 into a list of [x, y, w, h] rectangles (supports legacy [x, y] 6x6)."""
    if "空地" not in p or p["空地"] is None:
        return []
    raw = p["空地"]
    if not isinstance(raw, list):
        raise ValueError(f"空地格式无效 {raw}")
    if not raw:
        return []
    root_w, root_h = p.get("根框", [70, 70])
    if len(raw) == 2 and all(type(z) is int for z in raw):
        rx, ry = raw
        if not (0 <= rx < root_w and 0 <= ry < root_h):
            raise ValueError(f"整数越界 {raw}")
        return [[rx, ry, 6, 6]]
    if len(raw) == 4 and all(type(z) is int for z in raw):
        rects = [raw]
    else:
        rects = raw
    out = []
    for r in rects:
        if (
            not isinstance(r, (list, tuple))
            or len(r) != 4
            or any(type(z) is not int for z in r)
        ):
            raise ValueError(f"空地子矩形格式无效 {r}")
        rx, ry, rw, rh = r
        if rx < 0 or ry < 0 or rw < 1 or rh < 1 or rx + rw > root_w or ry + rh > root_h:
            raise ValueError(f"空地子矩形越界 {r}")
        out.append([rx, ry, rw, rh])
    return out


def normalize_boxes(p):
    """Support both legacy [{'收货': [{'货', '速', '数'}]}] and q [{'品', '带': [(item, rate)]}]."""
    out = []
    for b in p.get("成品箱", []):
        if "收货" in b:
            out.append(b)
        elif "带" in b:
            cnt = Counter((str(it), int(rt)) for it, rt in b["带"])
            out.append(
                {
                    "收货": [
                        {"货": it, "速": rt, "数": n}
                        for (it, rt), n in sorted(cnt.items())
                    ]
                }
            )
        else:
            raise ValueError(f"成品箱字段不符 {b}")
    return out


def normalize_core(p):
    c = p.get("核心")
    if not c:
        return None
    pos = c.get("位置") if "位置" in c else c.get("左上")
    axis = c.get("出矿轴") if "出矿轴" in c else c.get("取货轴")
    ores = []
    for r in c.get("出矿", []):
        if isinstance(r, dict):
            row = {"矿": r["矿"], "数": r["数"]}
            if r.get("边"):
                row["边"] = r["边"]
            ores.append(row)
        elif isinstance(r, (list, tuple)) and len(r) == 2:
            ores.append({"矿": r[0], "数": r[1]})
        elif isinstance(r, (list, tuple)) and len(r) == 3:
            row = {"矿": r[1], "数": r[2]}
            if r[0]:
                row["边"] = r[0]
            ores.append(row)
        else:
            raise ValueError(f"核心出矿项无效 {r}")
    sinks = []
    for r in c.get("收货", []):
        if isinstance(r, dict):
            sinks.append({"货": r["货"], "速": r["速"], "数": r.get("数", 1)})
        elif isinstance(r, (list, tuple)) and len(r) == 2:
            sinks.append({"货": r[0], "速": r[1], "数": 1})
        elif isinstance(r, (list, tuple)) and len(r) == 3:
            sinks.append({"货": r[0], "速": r[1], "数": r[2]})
        else:
            raise ValueError(f"核心收货项无效 {r}")
    res = {"位置": list(pos), "出矿": ores, "收货": sinks}
    if axis is not None:
        res["出矿轴"] = axis
    return res


def validate_schema(v, s):
    """Evaluate exactly the draft-2020-12 keywords used by this interface."""
    if "const" in s and (v != s["const"] or type(v) != type(s["const"])):
        raise ValueError(f"常量不符 {v}")
    if "enum" in s and not any(v == q and type(v) == type(q) for q in s["enum"]):
        raise ValueError(f"枚举值非法 {v}")
    t = s.get("type")
    if t == "object":
        if not isinstance(v, dict) or not set(s.get("required", [])) <= v.keys():
            raise ValueError("对象或必填字段不符")
        for key, val in v.items():
            if "propertyNames" in s:
                validate_schema(key, s["propertyNames"])
            sub = s.get("properties", {}).get(key, s.get("additionalProperties", {}))
            if sub is False:
                raise ValueError(f"未知字段 {key}")
            validate_schema(val, sub)
    if t == "array":
        if type(v) != list or not s.get("minItems", 0) <= len(v) <= s.get("maxItems", float("inf")):
            raise ValueError(f"数组长度不符 {v}")
        for i, val in enumerate(v):
            validate_schema(val, s["prefixItems"][i] if "prefixItems" in s else s["items"])
    if t == "integer" and (type(v) != int or not s["minimum"] <= v <= s["maximum"]):
        raise ValueError(f"整数越界 {v}")
    for rule in s.get("allOf", []):
        if v["货"] == rule["if"]["properties"]["货"]["const"]:
            validate_schema(v["速"], rule["then"]["properties"]["速"])


def validate(p):
    if not isinstance(p, dict):
        raise ValueError("对象或必填字段不符")
    ext_keys = {"根框", "供电", "边界规则"}
    has_ext = bool(ext_keys & p.keys()) or (
        "空地" in p
        and not (
            isinstance(p["空地"], list)
            and len(p["空地"]) == 2
            and all(type(z) is int for z in p["空地"])
        )
    )
    root_w, root_h = p.get("根框", [70, 70])
    if "根框" in p:
        rb = p["根框"]
        if (
            not isinstance(rb, (list, tuple))
            or len(rb) != 2
            or any(type(z) is not int for z in rb)
            or not (1 <= rb[0] <= 70 and 1 <= rb[1] <= 70)
        ):
            raise ValueError(f"非法根框 {rb}")
    if "空地" in p:
        reserved_rects(p)
    schema_doc = {k: v for k, v in p.items() if k not in ext_keys}
    if not has_ext and "版本" in schema_doc:
        validate_schema(schema_doc, read(ROOT / "题目.schema.json"))
    else:
        schema_doc = dict(schema_doc)
        schema_doc.setdefault("版本", 1)
        schema_doc.pop("空地", None)
        if "核心" in schema_doc:
            if schema_doc["核心"] is None:
                schema_doc.pop("核心")
            else:
                schema_doc["核心"] = normalize_core(p)
        if "成品箱" in schema_doc:
            schema_doc["成品箱"] = normalize_boxes(p)
        if "墙口" in schema_doc:
            x0, y0, _, _ = p["框"]
            walls = []
            for w_row in schema_doc["墙口"]:
                w_copy = dict(w_row)
                w_copy.setdefault("数", 1)
                walls.append(w_copy)
            schema_doc["墙口"] = walls
        if "过界带" in schema_doc:
            allow_merge = bool(p.get("边界规则", {}).get("allow_product_merge", False))
            pins = []
            for r in schema_doc["过界带"]:
                if not isinstance(r, dict):
                    raise ValueError("过界带项须为对象")
                extra_pin = set(r) - {"边", "货", "速", "向", "格", "id", "段", "局段"}
                if extra_pin:
                    raise ValueError(f"未知字段 {sorted(extra_pin)}")
                rc = {k: v for k, v in r.items() if k in {"边", "货", "速", "向", "格"} and v is not None}
                if allow_merge and rc.get("货") in ITEMS and type(rc.get("速")) is int and 1 <= rc["速"] <= 20:
                    rc_chk = dict(rc, 货="高容谷地电池")
                    validate_schema(rc_chk, read(ROOT / "题目.schema.json")["properties"]["过界带"]["items"])
                else:
                    pins.append(rc)
                    continue
                pins.append(dict(rc, 货="高容谷地电池", 速=min(20, max(1, rc["速"]))))
            schema_doc["过界带"] = pins
        validate_schema(schema_doc, read(ROOT / "题目.schema.json"))

    x, y, w, h = p["框"]
    if x + w > root_w or y + h > root_h:
        raise ValueError("框超出基地")
    for r in p.get("墙口", []):
        if (r["边"] == "左" and x != 0) or (r["边"] == "下" and y + h != root_h):
            raise ValueError("取货口未贴基地墙")
    boxes = normalize_boxes(p)
    for b in boxes:
        if sum(r["数"] for r in b["收货"]) > 3:
            raise ValueError("单箱超过三口")
    c = normalize_core(p)
    if c and (sum(r["数"] for r in c["收货"]) > 14 or not core_options(p)):
        raise ValueError("核心端口分配不存在")
    # Invalid contracts must never teach the upper solver a geometric cut.
    bal = Counter()
    for name, n in p["规格"].items():
        for io, sign in [("进货", -1), ("出货", 1)]:
            for item, q, _ in SPECS[name][io]:
                bal[item] += sign * q * n
    for r in p["过界带"]:
        bal[r["货"]] += (1 if r["向"] == "进" else -1) * r["速"]
    for r in p.get("墙口", []):
        bal[r["矿"]] += 20 * r.get("数", 1)
    for r in (c or {}).get("出矿", []):
        bal[r["矿"]] += 20 * r["数"]
    for store in boxes + ([c] if c else []):
        for item, q in demand_rows(store["收货"]):
            bal[item] -= q
    if any(bal.values()):
        raise ValueError(f"物料收支不等 {dict(bal)}")


def core_options(p):
    c = normalize_core(p)
    if not c:
        return [(None, ())]
    ores = [(r.get("边"), r["矿"]) for r in c["出矿"] for _ in range(r["数"])]
    if len(ores) > 6:
        return []
    options = []
    for axis in ([c["出矿轴"]] if "出矿轴" in c else ["左右", "上下"]):
        for sides in product(*[(s,) if s else axis for s, _ in ores]):
            if all(s in axis for s in sides) and all(sides.count(s) <= 3 for s in axis):
                options.append((axis, tuple(zip(sides, [i for _, i in ores]))))
    return list(dict.fromkeys(options))


def geometry(p):
    fixed = []
    for r in p.get("墙口", []):
        for j in range(r.get("数", 1)):
            a, b = edge(p["框"], r["边"], r["起"] + 3 * j)
            fixed.append(("仓库取货口", [a, b, 1, 3] if r["边"] == "左" else [a, b, 3, 1]))
    if c := normalize_core(p):
        fixed.append(("协议核心", [*c["位置"], 9, 9]))
    for rect in reserved_rects(p):
        fixed.append(("禁放区", list(rect)))
    return fixed


def core_bound(p, option):
    c = normalize_core(p)
    if not c:
        return []
    x, y, w, h = p["框"]
    a, b = c["位置"]
    direct_mode = p.get("边界规则", {}).get("direct_mode", "both")
    out = []
    for side in option[0]:
        gap, lo, hi, extent = {
            "上": (b - y, a - x, a - x + 9, w),
            "下": (y + h - b - 9, a - x, a - x + 9, w),
            "左": (a - x, b - y, b - y + 9, h),
            "右": (x + w - a - 9, b - y, b - y + 9, h),
        }[side]
        # On a strip narrower than every receiving facility, ore escapes via an end or an
        # ore export on the facing boundary (including direct seam outlets when gap == 0).
        req = Counter(i for s, i in option[1] if s == side)
        if not req or gap > 2:
            continue
        exits = Counter()
        for r in p["过界带"]:
            if r["向"] == "出" and r["货"] in req and r["边"] == side:
                exits[r["货"]] += r["速"]
        lateral = ("左", "右") if side in "上下" else ("上", "下")
        ends = sum(
            inside or any(r["边"] == s and r["向"] == "出" and r["货"] in req for r in p["过界带"])
            for s, inside in zip(lateral, (lo > 0, hi < extent))
        )
        direct_cap = 0 if (gap == 0 and direct_mode == "none") else sum(
            min(q * 20, exits[i]) for i, q in req.items()
        )
        cap = gap * ends * 20 + direct_cap
        if sum(req.values()) * 20 > cap:
            out.append(
                {"边": side, "间隙": gap, "出矿速20": 20 * sum(req.values()), "容量上界20": cap}
            )
    return out


def _can_fixed_facility_port(p, cell, side, io, item):
    """Check whether cell inside a fixed core or wall port can serve a direct boundary pin."""
    direct_mode = p.get("边界规则", {}).get("direct_mode", "both")
    if (io == "出" and direct_mode == "none") or (io == "进" and direct_mode != "both"):
        return False
    for r in p.get("墙口", []):
        out_side = SIDES[(SIDES.index(r["边"]) + 2) % 4]
        for j in range(r.get("数", 1)):
            mouth = edge(p["框"], r["边"], r["起"] + 3 * j + 1)
            if cell == mouth and io == "出" and side == out_side and item == r["矿"]:
                return True
    if c := normalize_core(p):
        crect = [*c["位置"], 9, 9]
        for axis, feeds in core_options(p):
            if side in axis:
                if (
                    io == "出"
                    and any(cell == edge(crect, side, t) for t in (1, 4, 7))
                    and (side, item) in feeds
                ):
                    return True
            else:
                if (
                    io == "进"
                    and any(cell == edge(crect, side, t) for t in range(1, 8))
                    and any(it == item for it, _ in demand_rows(c["收货"]))
                ):
                    return True
    return False


def precheck(p, free):
    root_w, root_h = p.get("根框", [70, 70])
    x, y, w, h = p["框"]
    body = sum(
        n * SIZES[SPECS[k]["机型"]][0] * SIZES[SPECS[k]["机型"]][1] for k, n in p["规格"].items()
    )
    if body > w * h:
        return {"原因": "机身面积超框", "机身面积": body, "框面积": w * h}
    fixed = set()
    reserved = set()
    frame = rect_cells(p["框"])
    for kind, rect in geometry(p):
        occ = rect_cells(rect)
        if not occ <= frame or fixed & occ:
            return {"原因": "固定设施出框或重叠", "种类": kind, "矩形": rect}
        fixed.update(occ)
        if kind == "禁放区":
            reserved.update(occ)
    box_count = len(p.get("成品箱", []))
    direct_mode = p.get("边界规则", {}).get("direct_mode", "both")
    power_mode = p.get("供电", {}).get("mode", "self_contained")
    in_pins = sum(1 for r in p["过界带"] if r["向"] == "进")
    out_pins = len(p["过界带"]) - in_pins
    if direct_mode == "both":
        min_tracks = 0
    elif direct_mode == "out_only":
        min_tracks = in_pins
    else:
        min_tracks = len(p["过界带"])
    need_pole = 4 * bool((body or box_count) and power_mode == "self_contained")
    required = body + len(fixed) + 9 * box_count + min_tracks + need_pole
    if required > w * h:
        return {"原因": "最低占格超框", "最低占格": required, "框面积": w * h}
    for k, n in p["规格"].items():
        if not n:
            continue
        a, b = SIZES[SPECS[k]["机型"]]
        if not ((w >= a and h >= b) or (w >= b and h >= a)):
            return {"原因": "机身两种朝向均超框", "规格": k}
    used_faces = set()
    unknown = Counter()
    for i, r in enumerate(p["过界带"]):
        side = r["边"]
        length = h if side in "左右" else w
        if {"左": x == 0, "右": x + w == root_w, "上": y == 0, "下": y + h == root_h}[side]:
            return {"原因": "过界带朝基地外", "线": i}
        if free or r.get("格") is None:
            unknown[side] += 1
            continue
        cell = edge(p["框"], side, r["格"])
        blocked_cell = cell in reserved or (
            cell in fixed and not _can_fixed_facility_port(p, cell, side, r["向"], r["货"])
        )
        if r["格"] >= length or blocked_cell or (cell, side) in used_faces:
            return {"原因": "指定格越界、被固定件或另一带占用", "线": i, "位置": cell}
        used_faces.add((cell, side))
    for side, n in unknown.items():
        available = sum(
            (edge(p["框"], side, t), side) not in used_faces
            and (
                edge(p["框"], side, t) not in fixed
                or (
                    edge(p["框"], side, t) not in reserved
                    and any(
                        _can_fixed_facility_port(p, edge(p["框"], side, t), side, r["向"], r["货"])
                        for r in p["过界带"]
                        if r["边"] == side and (free or r.get("格") is None)
                    )
                )
            )
            for t in range(h if side in "左右" else w)
        )
        if n > available:
            return {"原因": "边可用格少于带数", "边": side, "需要": n, "可用": available}
