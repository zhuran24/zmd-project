"""精确块扩展契约。旧格式及物料守恒沿用下层校验。"""

from common import rect_cells, step, SIDES
from problem import validate as validate_rectangle

FIELDS = {"禁用格", "内部口", "现有桩", "允许新桩"}


def interfaces(p):
    return p["过界带"] + p.get("内部口", [])


def validate(p):
    if not FIELDS.intersection(p):
        return validate_rectangle(p)
    base = {k: v for k, v in p.items() if k not in FIELDS}
    base["过界带"] = list(base["过界带"])
    for key in ("禁用格", "内部口", "现有桩"):
        if key in p and not isinstance(p[key], list):
            raise ValueError(f"{key}须为数组")

    def point(pt):
        if (
            not isinstance(pt, (list, tuple))
            or len(pt) != 2
            or any(type(x) != int for x in pt)
        ):
            raise ValueError(f"坐标无效 {pt}")
        return tuple(pt)

    for r in p.get("内部口", []):
        if set(r) != {"位置", "边", "向", "货", "速"} or r["边"] not in tuple(SIDES):
            raise ValueError("内部口需要位置、边、向、货、速")
        base["过界带"].append({k: v for k, v in r.items() if k != "位置"})
    validate_rectangle(base)
    frame = rect_cells(base["框"])
    blocked = {point(pt) for pt in p.get("禁用格", [])}
    if not blocked <= frame:
        raise ValueError("禁用格须在框内")
    available = frame - blocked
    for r in p.get("内部口", []):
        c = point(r["位置"])
        if c not in available or step(c, SIDES.index(r["边"])) in available:
            raise ValueError("内部口必须从可用格指向禁用格或框外")
    occupied = set()
    for pt in p.get("现有桩", []):
        x, y = point(pt)
        body = rect_cells([x, y, 2, 2])
        if not (0 <= x <= 68 and 0 <= y <= 68) or body & (available | occupied):
            raise ValueError("现有桩越界、重叠或占用了可用格")
        occupied |= body
    if type(p.get("允许新桩", True)) != bool:
        raise ValueError("允许新桩须是布尔值")


def occupancy(p, bodies, nets):
    """按解码路径核对切口、占地和供电。整图的物理连接由放回入口复查。"""
    from common import cells, direction, edge

    grid = rect_cells(p["框"]) - set(map(tuple, p.get("禁用格", [])))
    poles = [*p.get("现有桩", [])]
    occupied = set()
    for u in bodies:
        if u.get("virtual") or u["kind"] == "核口":
            continue
        if u["kind"] == "供电桩":
            poles.append((u["x"], u["y"]))
        body = set(cells(u))
        if not body <= grid or occupied & body:
            raise ValueError("解码机身或内桩越界、重叠")
        occupied |= body
    for u in bodies:
        if "spec" in u or "box" in u:
            if not any(
                px - 5 <= x <= px + 6 and py - 5 <= y <= py + 6
                for x, y in cells(u)
                for px, py in poles
            ):
                raise ValueError("解码机器无电")
    pins = interfaces(p)
    used = set()
    axes = {}
    for src, dst, item, q, path in nets:
        for unit, inner, outer, io in [
            (bodies[src], path[1], path[0], "进"),
            (bodies[dst], path[-2], path[-1], "出"),
        ]:
            if not unit.get("virtual"):
                continue
            i = unit["pin"]
            r = pins[i]
            side = r["边"]
            if "位置" in r:
                expected = tuple(r["位置"])
            else:
                t = inner[1] - p["框"][1] if side in "左右" else inner[0] - p["框"][0]
                expected = edge(p["框"], side, r.get("格", t))
            if (
                i in used
                or (io, item, q) != (r["向"], r["货"], r["速"])
                or inner != expected
                or inner not in grid
                or outer != step(inner, SIDES.index(side))
                or outer in grid
            ):
                raise ValueError("解码的过界口与题目不符")
            used.add(i)
        for a, c, b in zip(path, path[1:], path[2:]):
            dirs = {direction(c, a), direction(c, b)}
            if len(dirs) != 2 or c not in grid or c in occupied:
                raise ValueError("解码的运输格折返、越界或与机身重叠")
            if c in axes and (axes[c] & dirs or sum(dirs) % 2 or sum(axes[c]) % 2):
                raise ValueError("解码的桥轴冲突")
            axes.setdefault(c, set()).update(dirs)
    if len(used) != len(pins):
        raise ValueError("解码结果缺少接口")
    return {
        "占用格": len(occupied) + len(axes),
        "运输格": len(axes),
        "新立桩": len(poles) - len(p.get("现有桩", [])),
        "接口数": len(used),
    }
