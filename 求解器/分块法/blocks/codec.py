"""中文 JSON 的唯一读写入口。不同字段的单位和坐标在这里固定。"""

from collections import Counter
from dataclasses import asdict
import json

from .contract import BlockContract, Rect, Pin, Wall, Core, Box, Power, Rules, Restrictions
from .catalog import BASE_SIDE, ORES, SPECS
from .contract import CoreOutput, Count, Lane, GridLayout, Contact, Unit, Net, Port
from .validate import check_inlet_count, validate, validate_layout


def _keys(value, allowed, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} 应为对象")
    unknown = value.keys() - set(allowed)
    if unknown:
        raise ValueError(f"{label} 未定义的字段 {sorted(unknown)}")


def integer(value, label, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{label} 需要不小于 {minimum} 的整数，收到 {value!r}")
    return value


def _coordinates(values, count=2):
    if len(values) != count:
        raise ValueError(f"坐标维数有误 {values}")
    return tuple(integer(v, "坐标") for v in values)


def _core(raw):
    if raw is None:
        return None
    _keys(raw, ("左上", "取货轴", "出矿", "收货"), "核心")
    xy = raw.get("左上")
    outputs = Counter()
    for source in raw.get("出矿", ()):
        if not isinstance(source, dict):
            raise ValueError("核心出矿须用带有矿种和数量的对象")
        _keys(source, ("边", "矿", "数"), "核心出矿")
        outputs[source.get("边"), source["矿"]] += integer(source["数"], "核心出矿数量")
    inputs = []
    for sink in raw.get("收货", ()):
        if not isinstance(sink, dict):
            raise ValueError("核心收货须用带有货种和带速的对象")
        _keys(sink, ("货", "速", "数"), "核心收货")
        count = integer(sink.get("数", 1), "核心收货数量")
        check_inlet_count(len(inputs) + count)
        inputs.extend([Lane(sink["货"], integer(sink["速"], "核心带速", 1))] * count)
    return Core(
        None if xy is None else _coordinates(xy),
        raw["取货轴"],
        tuple(CoreOutput(sd, ore, n) for (sd, ore), n in outputs.items() if n),
        tuple(inputs),
    )


def _box(raw):
    _keys(raw, ("品", "带"), "成品箱")
    item = raw["品"]
    rates = []
    for label, speed in raw["带"]:
        if label != item:
            raise ValueError("专箱的收货物料不一致")
        rates.append(integer(speed, "箱带速", 1))
    return Box(item, tuple(rates))


def _pins(frame, rows):
    for i, row in enumerate(rows):
        _keys(row, ("id", "边", "向", "货", "速", "段", "格"), "过界带")
        side = row["边"]
        lo, hi = _coordinates(row.get("段", frame.span(side)))
        slot = row.get("格")
        yield Pin(
            integer(row.get("id", i), "口编号"),
            side,
            row["向"],
            row["货"],
            integer(row["速"], "带速", 1),
            lo,
            hi,
            None if slot is None else integer(slot, "定格"),
        )


_FIELDS = frozenset(
    (
        "根框",
        "框",
        "规格",
        "墙口",
        "墙口配额",
        "核心",
        "空地",
        "成品箱",
        "过界带",
        "供电",
        "边界规则",
        "临时限制",
    )
)


def _environment(raw):
    walls = []
    for row in raw.get("墙口", ()):
        _keys(row, ("边", "起", "矿"), "墙口")
        walls.append(Wall(row["边"], integer(row["起"], "墙口起点"), row.get("矿")))
    pw = raw.get("供电", {})
    _keys(pw, ("mode", "fixed_poles", "forbidden_poles"), "供电")
    power = Power(
        pw.get("mode", "relaxed_shared_pool"),
        tuple(sorted(_coordinates(v) for v in pw.get("fixed_poles", ()))),
        tuple(sorted(_coordinates(v) for v in pw.get("forbidden_poles", ()))),
    )
    rules = dict(raw.get("边界规则", {}))
    quota = raw.get("墙口配额")
    if quota is not None:
        if set(quota) - set(ORES):
            raise ValueError("墙口配额含未知矿种")
        quota = tuple(Count(ore, integer(quota.get(ore, 0), ore)) for ore in ORES)
    for field in ("forbid_bridge_cells", "forbid_mouth_cells"):
        rules[field] = tuple(sorted(tuple(v) for v in rules.get(field, ())))
    temporary = raw.get("临时限制", {})
    t = Restrictions(**{key: tuple(map(tuple, values)) for key, values in temporary.items()})
    return tuple(walls), quota, power, Rules(**rules), t


def _read(raw) -> BlockContract:
    _keys(raw, _FIELDS, "子题")
    frame = Rect(*_coordinates(raw["框"], 4))
    specs = []
    for name, n in raw.get("规格", {}).items():
        if name not in SPECS:
            raise ValueError(f"未知配方 {name}")
        if integer(n, name):
            specs.append(Count(name, n))
    reserves, target = [], None
    for r in raw.get("空地", ()):
        if len(r) == 2:
            if target is not None:
                raise ValueError("只能有一个待选址目标")
            target = _coordinates(r)
        else:
            reserves.append(Rect(*_coordinates(r, 4)))
    walls, quota, power, rules, origin = _environment(raw)
    return BlockContract(
        frame=frame,
        root=_coordinates(raw.get("根框", (BASE_SIDE, BASE_SIDE))),
        specs=tuple(sorted(specs)),
        pins=tuple(_pins(frame, raw.get("过界带", ()))),
        walls=walls,
        quota=quota,
        core=_core(raw.get("核心")),
        boxes=tuple(_box(b) for b in raw.get("成品箱", ())),
        reserves=tuple(reserves),
        power=power,
        rules=rules,
        temporary=origin,
        target=target,
    )


def read_contract(data: dict) -> BlockContract:
    try:
        q = _read(data)
        validate(q)
    except (KeyError, AttributeError, TypeError, IndexError) as exc:
        raise ValueError(f"子题格式错误 {exc}") from exc
    return q


def write_contract(q: BlockContract) -> dict:
    raw = {
        "根框": q.root,
        "框": q.frame,
        "规格": dict(q.specs),
        "墙口": [dict(边=w.side, 起=w.start, 矿=w.ore) for w in q.walls],
        "成品箱": [dict(品=b.item, 带=[(b.item, rate) for rate in b.rates]) for b in q.boxes],
        "空地": [*q.reserves, *([q.target] if q.target else [])],
        "过界带": [
            dict(id=p.id, 边=p.side, 向=p.io, 货=p.item, 速=p.rate, 段=(p.lo, p.hi), 格=p.slot)
            for p in q.pins
        ],
        "供电": dict(
            mode=q.power.mode, fixed_poles=q.power.fixed, forbidden_poles=q.power.forbidden
        ),
        "边界规则": asdict(q.rules),
    }
    if q.core:
        outputs = [
            dict(矿=ore, 数=n, **({"边": side} if side else {})) for side, ore, n in q.core.outputs
        ]
        inputs = [dict(货=it, 速=s, 数=n) for (it, s), n in Counter(q.core.inputs).items()]
        raw["核心"] = dict(左上=q.core.xy, 取货轴=q.core.axis, 出矿=outputs, 收货=inputs)
    if q.quota is not None:
        raw["墙口配额"] = dict(q.quota)
    if q.temporary:
        raw["临时限制"] = asdict(q.temporary)
    return json.loads(json.dumps(raw, ensure_ascii=False))


def manifest(layout: GridLayout) -> dict:
    units = []
    for u in layout.units:
        entry = {"种类": list(u.kind), "位置": list(u.xy)}
        if u.name:
            entry["名"] = u.name
        units.append(entry)
    return {"版本": 1, "施工": units, "开局": [list(row) for row in layout.opening]}


def write_layout(layout: GridLayout) -> dict:
    """可重验的图保留配方和接线。官方清单只是它面向模拟器的一种导出。"""
    return {
        "units": [u._asdict() for u in layout.units],
        "pins": [p._asdict() for p in layout.pins],
        "nets": [n._asdict() for n in layout.nets],
        "poles": layout.poles,
        "new_poles": layout.new_poles,
        "occupied_cells": layout.occupied_cells,
        "exposed_ports": [p._asdict() for p in layout.exposed_ports],
        "engine": layout.engine,
        "opening": layout.opening,
    }


def _array(value):
    if not isinstance(value, (list, tuple)):
        raise ValueError("图的序列字段应为数组")
    return tuple(value)


def _decode_layout(data):
    _keys(data, GridLayout.__annotations__, "交付图")

    def rows(key, record):
        for row in _array(data[key]):
            _keys(row, record._fields, key)
            yield row

    def points(raw):
        return tuple(_array(p) for p in _array(raw))

    return GridLayout(
        units=tuple(
            Unit(_array(u["kind"]), _array(u["xy"]), u["name"], u["spec"])
            for u in rows("units", Unit)
        ),
        pins=tuple(Contact(**p) for p in rows("pins", Contact)),
        nets=tuple(
            Net(n["src"], n["dst"], n["item"], n["rate"], points(n["path"]))
            for n in rows("nets", Net)
        ),
        poles=points(data["poles"]),
        new_poles=points(data["new_poles"]),
        occupied_cells=points(data["occupied_cells"]),
        exposed_ports=tuple(
            Port(_array(p["xy"]), p["side"], p["io"], p["kind"], p["declared"])
            for p in rows("exposed_ports", Port)
        ),
        engine=data["engine"],
        opening=tuple(_array(row) for row in _array(data["opening"])),
    )


def read_layout(data: dict) -> GridLayout:
    try:
        layout = _decode_layout(data)
    except (KeyError, TypeError) as exc:
        raise ValueError(f"交付图格式错误 {exc}") from exc
    validate_layout(layout)
    return layout
