"""按已测的内容族选择叶规模。时限是调度预算，超时保持 UNKNOWN。"""

from contracts import SPECS, loads

STEEL = {"炼蓝铁块", "碎蓝铁块", "研致密蓝铁", "炼钢块"}
PLANTS = {"砂叶满载采种", "砂叶整圈种植", "砂叶满载粉碎"}


def resource_class(p):
    names = {k for k, n in p["规格"].items() if n}
    if not names:
        return "零机"
    if any(p.get(k) for k in ("墙口", "核心", "空地", "成品箱")):
        return "带设施"
    inputs = {(r["货"], r["速"]) for r in p["过界带"] if r["向"] == "进"}
    outputs = {(r["货"], r["速"]) for r in p["过界带"] if r["向"] == "出"}
    tags = {
        tag
        for k in names
        for field in ("进货", "出货")
        for tag in loads(SPECS[k][field])
    }
    if inputs & outputs or (inputs | outputs) - tags:
        return "带借道或双向同货"
    if names <= STEEL:
        return "纯炼钢"
    if names <= PLANTS:
        return "纯砂叶植物"
    return "混合或未标定"


def choose(p, args):
    if getattr(args, "policy", "fixed") == "fixed":
        return "固定上限", args.threshold, args.seconds
    kind = resource_class(p)
    size = sum(p["规格"].values())
    if kind == "纯炼钢":
        limit = 7
        seconds = 150 if size == 7 else 45
    elif kind == "纯砂叶植物":
        limit = 10
        seconds = 480 if size >= 9 else 150 if size >= 7 else 45
    elif kind == "零机":
        limit = 0
        seconds = 45
    else:
        limit = 6
        seconds = 75 if size >= 5 else 45
    if args.phase_cap is not None:
        seconds = min(seconds, args.phase_cap)
    return kind, limit, seconds


def max_descendant(p, args):
    """子题即使混合，下一层也可能拆出纯植物，桩数下界须允许这种更大的叶。"""
    if getattr(args, "policy", "fixed") == "fixed":
        return args.threshold
    return max(
        6,
        min(7, sum(p["规格"].get(k, 0) for k in STEEL)),
        min(10, sum(p["规格"].get(k, 0) for k in PLANTS)),
    )
