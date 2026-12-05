"""从原机身矩形和原线路独立复数几何交叠、原带跨线及最后写入合同的进出货。"""

from collections import Counter
from itertools import pairwise
from settings import ROOT, read, output
from common import rect_cells
from plans import owners
from 读账 import features


def check(d):
    p, m = read(d / "分法.json"), read(d / "读图.json")
    src = ROOT / "原图" / m["来源"]
    raw, formal = read(src / "结果.json"), read(src / "原图零步.json")
    who = owners(p)
    assert set(who) == rect_cells(p["父"]["框"])
    ext = {r["名"]: r["边"] for r in raw["实际格位"]}
    owner = dict(ext)
    by = {k: Counter() for k in p["叶"]}
    cuts = 0
    for obj, row in zip(raw["施工清单"]["施工"], formal["摆件"]):
        kind = obj["种类"][0]
        if kind not in ("制造", "仓库取货口"):
            continue
        name = obj["名"]
        occupied = Counter(who[c] for c in rect_cells(row["矩形"]))
        if kind == "制造":
            assigned = m["机器归属"][name]
            assert occupied[assigned] == max(occupied.values())
            cuts += len(occupied) > 1
            by[assigned][name.split("/")[-1].split(".")[0]] += 1
        else:
            assert len(occupied) == 1
            assigned = next(iter(occupied))
        owner[name] = assigned
    assert cuts == m["压机"]
    for k, q in p["叶"].items():
        assert by[k] == Counter(q["规格"])
        assert features(q)["group"] == m["整组分类"][k]
    physical = affected = extra = relay = passers = 0
    flow = Counter()
    for line, trace in zip(raw["线路"], m["逐线"], strict=True):
        own_from, own_to = owner[line["从"]], owner[line["到"]]
        assert (
            trace["从"] == line["从"]
            and trace["到"] == line["到"]
            and trace["货"] == line["货"]
        )
        pts = list(map(tuple, line["路径"]))
        natural = []
        for a, b in pairwise(pts):
            u = who.get(a, own_from)
            v = who.get(b, own_to)
            if u != v:
                natural.append([u, v, list(a), list(b)])
        # Majority ownership adds a prefix or a suffix inside the two terminal
        # bodies. All physical crossings must survive as one contiguous subsequence.
        joins = trace["接口"]
        assert any(
            joins[i : i + len(natural)] == natural
            for i in range(len(joins) - len(natural) + 1)
        )
        seq = [own_from]
        for u, v, a, b in joins:
            assert seq[-1] == u and u != v and abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1
            assert who.get(tuple(a), own_from) == u and who.get(tuple(b), own_to) == v
            seq.append(v)
            flow[u, v, line["货"]] += 1
        assert seq[-1] == own_to and seq == trace["经过"]
        n = sum(u in by and v in by for u, v, _, _ in natural)
        assert n == trace["原线过缝"]
        physical += n
        affected += n > 0
        extra += len(joins) - len(natural)
        transit = sum(k in by for k in seq[1:-1])
        relay += transit
        passers += bool(transit)
    assert (affected, physical, extra, passers, relay) == tuple(
        m[k] for k in ("原线被切", "原线过缝", "归属补缝", "路过原线", "路过段")
    )
    assert flow == Counter({(a, b, it): n for a, b, it, n in p["线路"]})
    return dict(
        编号=d.name,
        原线=len(raw["线路"]),
        分叶=len(by),
        压机=cuts,
        原线过缝=physical,
        补缝=extra,
        路过段=relay,
    )


if __name__ == "__main__":
    rows = [check(d) for d in sorted((ROOT / "分法").iterdir())]
    output(ROOT / "复核/原图分法核对.json", rows)
    print(len(rows), "张读图合同核对通过")
