"""只检查输入是否表达了一道明确的题。放不下、接不上是求解结论。"""

from collections import Counter
from .catalog import CORE_OUTLET_OFFSETS, MIN_EMPTY_SIDE
from .contract import BlockContract, Contact, GridLayout, Net, Port, Rect, Unit, parse_pin_name, pole_body
from .catalog import BASE_SIDE, CORE_OUTPUTS_MAX, BOX_SIDE, CORE_INPUTS_MAX
from .catalog import ITEMS, ORES, RATE, PRODUCTS, SPECS


def require(value, msg):
    if not value:
        raise ValueError(msg)


def check_inlet_count(n):
    require(n <= CORE_INPUTS_MAX, "核心存货口不足")


def _check_quota(q):
    if q.quota is None:
        return
    require(all(w.ore is None for w in q.walls), "指定到单口的矿种与整块配额不能并存")
    require(len(dict(q.quota)) == len(q.quota), "墙口配额矿种重复")
    for ore, n in q.quota:
        require(ore in ORES and type(n) is int and n >= 0, "矿种或数量无效")
    require(sum(n for _, n in q.quota) <= len(q.walls), "取矿配额超过墙口数量")


def _check_origin(q):
    # 临时字段只记生效约束的出处。不能依靠来源元数据修改实际条件。
    t = q.temporary
    if not t:
        return
    for origin, active in (
        (t.pinned, tuple((p.id, p.slot) for p in q.pins)),
        (t.forbidden_mouths, q.rules.forbid_mouth_cells),
        (t.forbidden_bridges, q.rules.forbid_bridge_cells),
        (t.forbidden_poles, q.power.forbidden),
        (t.required_poles, q.power.fixed),
    ):
        require(set(origin) <= set(active), "试探记录与生效条件不一致")


def _integers(values):
    return all(type(v) is int for v in values)


def _speed(v):
    return type(v) is int and 0 < v <= RATE


def _geometry(q):
    require(len(q.root) == 2 and _integers((*q.root, *q.frame)), "场地坐标须为整数")
    require(0 < min(q.root) and max(q.root) <= BASE_SIDE, "根框超出基地")
    field = Rect(0, 0, *q.root)
    f = q.frame
    require(field.intersect(f) == f, "块越界或面积为零")
    for rect in q.reserves:
        require(_integers(rect) and f.intersect(rect) == rect, "保留地越界或为空")
    if q.target is not None:
        if q.is_factory:
            require(min(q.target) >= MIN_EMPTY_SIDE, "整厂目标短边小于六格")
        require(
            len(q.target) == 2 and _integers(q.target) and min(q.target) > 0, "待选址目标不合法"
        )
    require(
        q.power.mode in ("self_contained", "fixed_shared", "relaxed_shared_pool", "relaxed_ignore"),
        "供电约定未知",
    )
    for pt in q.power.fixed + q.power.forbidden:
        require(
            len(pt) == 2 and _integers(pt) and field.intersect(pole_body(pt)) == pole_body(pt),
            "供电桩坐标无效或越界",
        )
    require(len(q.power.fixed) == len(set(q.power.fixed)), "固定供电桩重复")
    require(not set(q.power.fixed).intersection(q.power.forbidden), "固定桩与禁桩冲突")


def _interfaces(q):
    f = q.frame
    require(q.rules.direct_mode in ("both", "out_only", "none"), "顶线约定未知")
    for flag in (
        q.rules.allow_boundary_bridge,
        q.rules.allow_product_merge,
        q.rules.half_leaf_three_way,
    ):
        require(type(flag) is bool, "边界开关须为布尔值")
    for x, y, side in q.rules.forbid_mouth_cells:
        require(_integers((x, y)) and f.on_edge((x, y, side)), "禁口必须在指定边上")
    require(
        all(len(p) == 2 and _integers(p) and f.contains(p) for p in q.rules.forbid_bridge_cells),
        "禁桥越界",
    )
    require(len({pin.id for pin in q.pins}) == len(q.pins), "边口编号重复")
    for p in q.pins:
        require(all(type(v) is int and v >= 0 for v in (p.id, p.lo, p.hi)), "口编号与区间无效")
        require(p.slot is None or type(p.slot) is int, "定格须为整数")
        lo, hi = f.span(p.side)
        require(lo <= p.lo <= p.hi <= hi, "口位区间超出边界")
        require(p.slot is None or p.lo <= p.slot <= p.hi, "钉格超出区间")
        require(p.io in ("进", "出") and p.item in ITEMS, "货种或进出方向错误")
        require(type(p.rate) is int and 1 <= p.rate <= RATE, "带速超出范围")


def _facilities(q):
    f = q.frame
    reserved = set()
    for wall in q.walls:
        require(type(wall.start) is int, "墙口起点须为整数")
        body = wall.rect(q.root)
        require(body.intersect(f) == body, "墙口超出子题")
        require(not reserved.intersection(body.cells()), "墙口槽声明重复或重叠")
        reserved.update(body.cells())
        require(wall.ore in (*ORES, None), "墙口矿种错误")
    _check_quota(q)
    for box in q.boxes:
        require(
            box.item in PRODUCTS
            and 1 <= len(box.rates) <= BOX_SIDE
            and all(_speed(v) for v in box.rates),
            "成品专箱条件无效",
        )
    if q.core is not None:
        _core(q.core, f)


def _core(c, f):
    require(c.axis in ("左右", "上下"), "核心轴未知")
    if c.xy is not None:
        require(
            len(c.xy) == 2 and _integers(c.xy) and f.intersect(c.rect) == c.rect,
            "核心位置无效或越界",
        )
    per_face = Counter()
    for side, ore, n in c.outputs:
        require(type(n) is int and 0 < n <= CORE_OUTPUTS_MAX and ore in ORES, "核心出矿条件无效")
        if side is not None:
            require(side in tuple(c.axis), "核心出矿面与轴不符")
            per_face[side] += n
            require(per_face[side] <= len(CORE_OUTLET_OFFSETS), "核心单面取货口不足")
    require(sum(n for _, _, n in c.outputs) <= CORE_OUTPUTS_MAX, "核心取货口不足")
    check_inlet_count(len(c.inputs))
    require(all(it in ITEMS and _speed(r) for it, r in c.inputs), "核心收货条件无效")


def validate(q: BlockContract) -> None:
    require(len({k for k, _ in q.specs}) == len(q.specs), "配方编号重复")
    for name, n in q.specs:
        require(name in SPECS and type(n) is int and n > 0, "规格或数量无效")
    _geometry(q)
    _interfaces(q)
    _facilities(q)
    _check_origin(q)


def _point(value, *, external=False):
    return (
        isinstance(value, tuple) and len(value) == 2 and _integers(value)
        and (external or min(value) >= 0)
    )


def _records(rows, record_type, label):
    require(isinstance(rows, tuple), f"{label} 应为序列")
    for i, row in enumerate(rows):
        require(isinstance(row, record_type), f"{label} #{i} 类型错误")
        yield row


def validate_layout(layout: GridLayout) -> None:
    """文件解码和内存验图共用同一套字段类型。物理意义由 verify 检查。"""
    require(isinstance(layout, GridLayout), "应为 GridLayout")
    require(isinstance(layout.engine, str), "引擎名必须是字符串")
    for unit in _records(layout.units, Unit, "摆件"):
        require(_point(unit.xy), "摆件坐标非法")
        require(isinstance(unit.name, str) and isinstance(unit.spec, str), "摆件名和配方须为字符串")
        require(isinstance(unit.kind, tuple) and unit.kind, "摆件种类为空或格式非法")
        require(all(isinstance(v, str) for v in unit.kind), "摆件种类必须是字符串序列")
    for pin in _records(layout.pins, Contact, "落口"):
        require(_integers((pin.id, pin.slot)) and min(pin.id, pin.slot) >= 0, "口编号和格位须为非负整数")
        require(isinstance(pin.kind, str), "落口种类须为字符串")
    for net in _records(layout.nets, Net, "接线"):
        require(all(isinstance(s, str) for s in (net.src, net.dst, net.item)), "接线端点和货种须为字符串")
        for endpoint in (net.src, net.dst):
            if endpoint.startswith("pin:"):
                parse_pin_name(endpoint)
        require(_speed(net.rate), "接线带速须为合法整数")
        # 路径可包含根框以外的虚拟端点，例如最左列的外邻格 x=-1。
        require(isinstance(net.path, tuple) and net.path, "接线路径不能为空")
        require(all(_point(xy, external=True) for xy in net.path), "接线路径坐标非法")
    for port in _records(layout.exposed_ports, Port, "外露端口"):
        require(_point(port.xy) and type(port.declared) is bool, "外露端口坐标或声明标记非法")
        require(all(isinstance(s, str) for s in (port.side, port.io, port.kind)), "外露端口字段须为字符串")
    for cells in (layout.poles, layout.new_poles, layout.occupied_cells):
        require(isinstance(cells, tuple) and all(_point(c) for c in cells), "电桩或占格坐标非法")
    for row in _records(layout.opening, tuple, "开局指令"):
        require(all(v is None or type(v) in (str, int, bool) for v in row), "开局指令参数类型错误")
