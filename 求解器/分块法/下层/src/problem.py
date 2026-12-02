from collections import Counter, defaultdict
from itertools import product, combinations
from random import Random
from common import *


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
    validate_schema(p, read(ROOT / "题目.schema.json"))
    x, y, w, h = p["框"]
    if x + w > 70 or y + h > 70:
        raise ValueError("框超出基地")
    for r in p.get("墙口", []):
        if (r["边"] == "左" and x != 0) or (r["边"] == "下" and y + h != 70):
            raise ValueError("取货口未贴基地墙")
    for b in p.get("成品箱", []):
        if sum(r["数"] for r in b["收货"]) > 3:
            raise ValueError("单箱超过三口")
    c = p.get("核心")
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
    for r in p.get("墙口", []) + (c or {}).get("出矿", []):
        bal[r["矿"]] += 20 * r["数"]
    for store in p.get("成品箱", []) + ([c] if c else []):
        for item, q in demand_rows(store["收货"]):
            bal[item] -= q
    if any(bal.values()):
        raise ValueError(f"物料收支不等 {dict(bal)}")


def core_options(p):
    c = p.get("核心")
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
    x, y, w, h = p["框"]
    for r in p.get("墙口", []):
        for j in range(r["数"]):
            a, b = edge(p["框"], r["边"], r["起"] + 3 * j)
            fixed.append(("仓库取货口", [a, b, 1, 3] if r["边"] == "左" else [a, b, 3, 1]))
    if c := p.get("核心"):
        fixed.append(("协议核心", [*c["位置"], 9, 9]))
    if "空地" in p:
        fixed.append(("禁放区", [*p["空地"], 6, 6]))
    return fixed


def core_bound(p, option):
    if not p.get("核心"):
        return []
    x, y, w, h = p["框"]
    a, b = p["核心"]["位置"]
    out = []
    for side in option[0]:
        gap, lo, hi, extent = {
            "上": (b - y, a - x, a - x + 9, w),
            "下": (y + h - b - 9, a - x, a - x + 9, w),
            "左": (a - x, b - y, b - y + 9, h),
            "右": (x + w - a - 9, b - y, b - y + 9, h),
        }[side]
        # On a strip narrower than every receiving facility, ore escapes via an end or an
        # ore export on the facing boundary (including lateral corner exits).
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
        cap = (
            0 if gap == 0 else gap * ends * 20 + sum(min(q * 20, exits[i]) for i, q in req.items())
        )
        if sum(req.values()) * 20 > cap:
            out.append(
                {"边": side, "间隙": gap, "出矿速20": 20 * sum(req.values()), "容量上界20": cap}
            )
    return out


def precheck(p, free):
    x, y, w, h = p["框"]
    body = sum(
        n * SIZES[SPECS[k]["机型"]][0] * SIZES[SPECS[k]["机型"]][1] for k, n in p["规格"].items()
    )
    if body > w * h:
        return {"原因": "机身面积超框", "机身面积": body, "框面积": w * h}
    fixed = set()
    frame = rect_cells(p["框"])
    for kind, rect in geometry(p):
        occ = rect_cells(rect)
        if not occ <= frame or fixed & occ:
            return {"原因": "固定设施出框或重叠", "种类": kind, "矩形": rect}
        fixed.update(occ)
    box_count = len(p.get("成品箱", []))
    required = body + len(fixed) + 9 * box_count + len(p["过界带"]) + 4 * bool(body or box_count)
    if required > w * h:
        return {"原因": "最低占格超框", "最低占格": required, "框面积": w * h}
    for k, n in p["规格"].items():
        if not n:
            continue
        a, b = SIZES[SPECS[k]["机型"]]
        if not ((w >= a and h >= b) or (w >= b and h >= a)):
            return {"原因": "机身两种朝向均超框", "规格": k}
    used = set()
    unknown = Counter()
    for i, r in enumerate(p["过界带"]):
        side = r["边"]
        length = h if side in "左右" else w
        if {"左": x == 0, "右": x + w == 70, "上": y == 0, "下": y + h == 70}[side]:
            return {"原因": "过界带朝基地外", "线": i}
        if free or "格" not in r:
            unknown[side] += 1
            continue
        cell = edge(p["框"], side, r["格"])
        if r["格"] >= length or cell in fixed | used:
            return {"原因": "指定格越界、被固定件或另一带占用", "线": i, "位置": cell}
        used.add(cell)
    for side, n in unknown.items():
        available = sum(
            edge(p["框"], side, t) not in fixed | used for t in range(h if side in "左右" else w)
        )
        if n > available:
            return {"原因": "边可用格少于带数", "边": side, "需要": n, "可用": available}
