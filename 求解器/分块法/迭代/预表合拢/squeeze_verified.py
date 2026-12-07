"""按一列收缩已验施工，复核实体及端口连接图。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from common_u import read, output, step, SIDES, assemble, RUN, bounded
from physical_u import FAILED


def connections(parts, indices):
    contacts = {}
    for index, part in zip(indices, parts, strict=True):
        for p in part["端口"]:
            if p["接通"]:
                contacts[tuple(p["格"]), p["边"], p["出"]] = index
    result = []
    for (pos, side, out), name in contacts.items():
        d = SIDES.index(side)
        sink = contacts.get((step(pos, d), SIDES[(d + 2) % 4], False))
        if out and sink is not None:
            result.append((name, sink))
    return sorted(result)


def squeeze(q, seen, source, dest):
    data = read(source / "零步.json")["摆件"][: len(seen["施工清单"]["施工"])]
    pieces = seen["施工清单"]["施工"]
    links = connections(data, range(len(pieces)))
    X, Y, w, h = q["框"]
    target = dict(q, 框=[X, Y, w - 1, h])
    for col in range(X + 1, X + w - 1):
        gone = set()
        for index, part in enumerate(data):
            x, y, a, b = part["矩形"]
            if x <= col < x + a:
                sides = {p["边"] for p in part["端口"] if p["接通"]}
                if (
                    a != 1
                    or b != 1
                    or sides != {"左", "右"}
                    or pieces[index]["种类"][0] != "传送带"
                ):
                    break
                gone.add(index)
        else:
            expected = list(links)
            for name in gone:
                ins = [a for a, b in expected if b == name]
                outs = [b for a, b in expected if a == name]
                if len(ins) != 1 or len(outs) != 1:
                    break
                expected.remove((ins[0], name))
                expected.remove((name, outs[0]))
                expected.append((ins[0], outs[0]))
            else:

                def move(obj):
                    x, y = obj["位置"]
                    return dict(obj, 位置=[x - int(x > col), y])

                if any(p["位置"][0] == col for p in seen["实际格位"]):
                    continue
                kept = [i for i in range(len(pieces)) if i not in gone]
                witness = dict(
                    施工清单=dict(
                        seen["施工清单"],
                        施工=[move(pieces[i]) for i in kept],
                    ),
                    实际格位=[
                        dict(
                            move(p),
                            格=p["格"] - int(p["边"] in "上下" and p["位置"][0] > col),
                        )
                        for p in seen["实际格位"]
                    ],
                )
                with TemporaryDirectory(dir=RUN / "临时") as tmp:
                    tmp = Path(tmp)
                    try:
                        new = bounded(assemble.join, 4)(
                            target, [target], [witness], tmp
                        )
                    except FAILED:
                        continue
                    if connections(
                        read(tmp / "零步.json")["摆件"][: len(kept)], kept
                    ) != sorted(expected):
                        continue
                    output(tmp / "见证.json", new)
                    output(tmp / "合同.json", target)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp.rename(dest)
                    return target, new
    return None
