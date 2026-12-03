"""从同一题的已验收线路提取提示。跨约定使用时，让新模型决定供电。"""

from common import SIDES, direction


def hint(block, witness):
    pieces = witness["施工清单"]["施工"]
    machines = {
        (
            tuple(u["位置"]),
            u["种类"][2],
            u["名"].split("/")[-1].split("@")[0].split(".")[0],
        )
        for u in pieces
        if u["种类"][0] == "制造"
    }
    # A mixed half-load crop group can have two candidate roles at one pose.
    # Original traces identify which plants actually use two outlets.
    starts = {
        (tuple(a), direction(a, b)) for r in witness["线路"] for a, b in [r["路径"][:2]]
    }
    for v, u, src, _ in block.places:
        if "spec" in u:
            key = (u["x"], u["y"]), SIDES[u["d"]], u["spec"]
            chosen = key in machines
            if chosen and "新立桩" in witness and "半圈种植" in u["spec"]:
                dual = sum(a in starts for a, _ in src) == 2
                chosen = dual == u["name"].split("@")[0].endswith("双口")
            block.m.add_hint(v, int(chosen))
    if "新立桩" in witness:
        poles = set(map(tuple, witness["新立桩"]))
        for c, v in block.poles.items():
            block.m.add_hint(v, int(c in poles))
    lanes = set()
    arcs = set()
    uses = {}
    for r in witness["线路"]:
        path = list(map(tuple, r["路径"]))
        for a, b in zip(path, path[1:]):
            d = direction(a, b)
            arcs.add((a, d))
            for c in (a, b):
                if c in path[1:-1]:
                    uses[c, d % 2] = block.tags[r["货"], r["速"]]
        lanes.update(path[1:-1])
    bridges = {tuple(u["位置"]) for u in pieces if u["种类"][0] == "桥接器"}
    for a, v in block.arc.items():
        block.m.add_hint(v, int(a in arcs))
    for c in block.grid:
        block.m.add_hint(block.track[c], int(c in lanes))
        block.m.add_hint(block.belt[c], int(c in lanes and c not in bridges))
        block.m.add_hint(block.bridge[c], int(c in bridges))
    for a, tag in uses.items():
        block.m.add_hint(block.layers[a], tag)
    pins = witness["实际格位"]
    for ids, c, d, io, label, v in block.pins:
        block.m.add_hint(v, int(any(tuple(pins[i]["位置"]) == c for i in ids)))
