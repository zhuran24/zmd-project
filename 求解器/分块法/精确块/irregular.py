"""精确块扩展契约。旧格式及物料守恒沿用下层校验。"""

from common import rect_cells, step, SIDES
from problem import validate as validate_rectangle, reserved_rects

FIELDS = {"禁用格", "内部口", "现有桩", "允许新桩"}
POWER_MODES = {
    "self_contained",
    "fixed_shared",
    "relaxed_ignore",
    "relaxed_shared_pool",
    "outside_strip",
}
DIRECT_MODES = {"none", "out_only", "both"}


def interfaces(p):
    return p["过界带"] + p.get("内部口", [])


def validate(p):
    root_w, root_h = p.get("根框", [70, 70])
    if "供电" in p:
        pwr = p["供电"]
        if not isinstance(pwr, dict):
            raise ValueError("供电须为对象")
        mode = pwr.get("mode", "self_contained")
        if mode not in POWER_MODES - {"outside_strip"}:
            raise ValueError(f"非法供电模式 {mode}")
        for key in ("fixed_poles", "forbidden_poles"):
            for pt in pwr.get(key, []):
                if (
                    not isinstance(pt, (list, tuple))
                    or len(pt) != 2
                    or any(type(v) is not int for v in pt)
                    or not (0 <= pt[0] <= root_w - 2 and 0 <= pt[1] <= root_h - 2)
                ):
                    raise ValueError(f"{key} 坐标无效 {pt}")
    if "边界规则" in p:
        br = p["边界规则"]
        if not isinstance(br, dict):
            raise ValueError("边界规则须为对象")
        dm = br.get("direct_mode", "none")
        if dm not in DIRECT_MODES:
            raise ValueError(f"非法 direct_mode {dm}")
        for entry in br.get("forbid_mouth_cells", []):
            if (
                not isinstance(entry, (list, tuple))
                or len(entry) != 3
                or type(entry[0]) is not int
                or type(entry[1]) is not int
                or entry[2] not in tuple(SIDES)
            ):
                raise ValueError(f"forbid_mouth_cells 项无效 {entry}")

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
        if not (0 <= x <= root_w - 2 and 0 <= y <= root_h - 2) or body & (available | occupied):
            raise ValueError("现有桩越界、重叠或占用了可用格")
        occupied |= body
    if type(p.get("允许新桩", True)) != bool:
        raise ValueError("允许新桩须是布尔值")


def occupancy(p, bodies, nets, *, power_mode=None, direct_mode=None, allow_boundary_bridge=None):
    """按解码路径核对切口、占地和供电。整图的物理连接由放回或拼缝入口复查。"""
    from common import cells, direction, edge

    root_w, root_h = p.get("根框", [70, 70])
    pwr = p.get("供电", {})
    br = p.get("边界规则", {})
    eff_power = power_mode or pwr.get("mode", "self_contained")
    eff_direct = direct_mode or br.get("direct_mode", "none")
    eff_bridge = (
        bool(br.get("allow_boundary_bridge", False))
        if allow_boundary_bridge is None
        else bool(allow_boundary_bridge)
    )
    blocked = set(map(tuple, p.get("禁用格", [])))
    reserved = {pt for r in reserved_rects(p) for pt in rect_cells(r)}
    frame = rect_cells(p["框"])
    grid = frame - blocked
    fixed_poles = [] if eff_power == "relaxed_ignore" else [
        *map(tuple, p.get("现有桩", [])),
        *map(tuple, pwr.get("fixed_poles", [])),
    ]
    fixed_poles = list(dict.fromkeys(fixed_poles))
    poles = list(fixed_poles)
    occupied = set()
    global_pole_cells = set()
    for px, py in fixed_poles:
        pbody = rect_cells([px, py, 2, 2])
        if global_pole_cells & pbody or (pbody & reserved):
            raise ValueError("固定桩重叠或侵入保留空地")
        global_pole_cells |= pbody
        occupied |= pbody & grid

    new_poles = 0
    for u in bodies:
        if not u.get("active", True) or u.get("virtual") or u["kind"] == "核口":
            continue
        body = set(cells(u))
        if u["kind"] == "供电桩":
            pt = (u["x"], u["y"])
            if pt in fixed_poles:
                continue
            if not (0 <= pt[0] <= root_w - 2 and 0 <= pt[1] <= root_h - 2):
                raise ValueError("新立桩越出根框")
            if eff_power in ("self_contained", "fixed_shared") and not body <= grid:
                raise ValueError("解码内桩越界")
            if (body & (blocked | reserved)) or (body & global_pole_cells) or ((body & grid) & occupied):
                raise ValueError("解码桩重叠或占用了禁用/保留格")
            poles.append(pt)
            new_poles += 1
            global_pole_cells |= body
            occupied |= body & grid
            continue
        if not body <= grid or body & reserved or occupied & body:
            raise ValueError("解码机身越界、侵入空地或重叠")
        occupied |= body

    if eff_power != "relaxed_ignore":
        for u in bodies:
            if not u.get("active", True):
                continue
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
                if r.get("格") is not None:
                    if "段" in r and "局段" not in r:
                        g_coord = inner[1] if side in "左右" else inner[0]
                        if g_coord != r["格"]:
                            raise ValueError("解码的过界口未命中指定全局格")
                        expected = inner
                    else:
                        expected = edge(p["框"], side, r["格"])
                else:
                    expected = edge(p["框"], side, t)
                if "段" in r and r["段"] is not None:
                    g_coord = inner[1] if side in "左右" else inner[0]
                    if not (r["段"][0] <= g_coord <= r["段"][1]):
                        raise ValueError("解码的过界口超出段区间")
                if "局段" in r and r["局段"] is not None:
                    if not (r["局段"][0] <= t <= r["局段"][1]):
                        raise ValueError("解码的过界口超出局段区间")
            if (
                i in used
                or (io, item, q) != (r["向"], r["货"], r["速"])
                or inner != expected
                or inner not in grid
                or outer != step(inner, SIDES.index(side))
                or outer in grid
                or outer in global_pole_cells
            ):
                raise ValueError("解码的过界口与题目不符")
            if len(path) == 2:
                peer_body = bodies[dst] if io == "进" else bodies[src]
                if peer_body.get("kind") not in ("分流器", "汇流器"):
                    if (io == "出" and eff_direct not in ("out_only", "both")) or (
                        io == "进" and eff_direct != "both"
                    ):
                        raise ValueError("未授权方向的零运输格顶线")
            used.add(i)
        for a, c, b in zip(path, path[1:], path[2:]):
            dirs = {direction(c, a), direction(c, b)}
            if len(dirs) != 2 or c not in grid or c in occupied or c in reserved:
                raise ValueError("解码的运输格折返、越界或与机身重叠")
            if c in axes and (axes[c] & dirs or sum(dirs) % 2 or sum(axes[c]) % 2):
                raise ValueError("解码的桥轴冲突")
            axes.setdefault(c, set()).update(dirs)
    if not eff_bridge:
        for c, dirs in axes.items():
            if len(dirs) > 2:
                for d in range(4):
                    n = step(c, d)
                    if n not in grid and (0 <= n[0] < root_w and 0 <= n[1] < root_h):
                        raise ValueError("公共边出现未授权的桥接器")
    if len(used) != len(pins):
        raise ValueError("解码结果缺少接口")
    return {
        "通过": True,
        "占用格": len(occupied) + len(axes),
        "运输格": len(axes),
        "新立桩": new_poles,
        "接口数": len(used),
    }
