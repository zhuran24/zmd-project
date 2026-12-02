from common import *


def obj(props, required):
    return dict(type="object", properties=props, required=required, additionalProperties=False)


def array(items):
    return dict(type="array", items=items)


def integer(lo, hi):
    return dict(type="integer", minimum=lo, maximum=hi)


def seq(*items):
    return dict(type="array", prefixItems=list(items), minItems=len(items), maxItems=len(items))


def enum(items):
    return dict(enum=sorted(items))


coord = integer(0, 69)
qty = integer(0, 219)
pos = seq(coord, coord)
lane = obj({"货": enum(PRODUCTS), "速": integer(1, 20), "数": integer(1, 14)}, ["货", "速", "数"])


def speed_rule(item, rates):
    return {
        "if": {"properties": {"货": {"const": item}}},
        "then": {"properties": {"速": enum(rates)}},
    }


lane["allOf"] = [speed_rule(i, lane_rates(i)) for i in PRODUCTS]
pin = obj(
    {"边": enum(SIDES), "货": enum(ITEMS), "速": integer(1, 20), "向": enum("进出"), "格": coord},
    ["边", "向", "货", "速"],
)
pin["allOf"] = [speed_rule(i, lane_rates(i)) for i in ITEMS]
wall = obj(
    {"边": enum("左下"), "起": coord, "数": integer(1, 23), "矿": enum(ORES)},
    ["边", "起", "数", "矿"],
)
feed = obj({"边": enum(SIDES), "矿": enum(ORES), "数": integer(1, 6)}, ["矿", "数"])
core = obj(
    {"位置": pos, "出矿轴": enum(["上下", "左右"]), "出矿": array(feed), "收货": array(lane)},
    ["位置", "出矿", "收货"],
)
box = obj({"收货": array(lane)}, ["收货"])
schema = obj(
    {
        "版本": {"const": 1},
        "框": seq(coord, coord, integer(1, 70), integer(1, 70)),
        "规格": dict(type="object", propertyNames=enum(SPECS), additionalProperties=qty),
        "过界带": array(pin),
        "墙口": array(wall),
        "核心": core,
        "空地": pos,
        "成品箱": array(box),
    },
    ["版本", "框", "规格", "过界带"],
)
schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
schema["description"] = (
    "屏幕绝对零基 [左,上,宽,高]；位置为绝对左上格；格、起为块边零基偏移（左右从上往下、上下从左往右）。过界带数组下标即接口 ID；速为每 tick 件数乘 20。墙口每只沿边占 3 格。空地为 6×6。缺格表示由寻路选择。"
)
if __name__ == "__main__":
    run = Path(os.environ.get("LOWER_RUN_DIR", Path.home() / "zmd-work/runs/下层"))
    output(run / "题目.schema.json", schema)
