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
    for v, u, _, _ in block.places:
        if "spec" in u:
            key = (u["x"], u["y"]), SIDES[u["d"]], u["spec"]
            block.m.add_hint(v, int(key in machines))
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
