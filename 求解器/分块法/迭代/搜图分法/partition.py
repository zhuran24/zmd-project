"""从正式图面读取机器和有向路径，对候选直切树比较压机身与断带代价。"""

import argparse
import subprocess
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import pairwise
from math import ceil
from settings import ROOT, output, read
from common import SIM, SIDES, direction
from plans import owners, rebuild
from 读账 import features


def overlap(f, g):
    return max(0, min(f[0] + f[2], g[0] + g[2]) - max(f[0], g[0])) * max(
        0, min(f[1] + f[3], g[1] + g[3]) - max(f[1], g[1])
    )


def contains(f, c):
    return all(f[a] <= c[a] < f[a] + f[a + 2] for a in (0, 1))


def source(directory):
    p, s = (read(directory / name) for name in ("题目.json", "结果.json"))
    assert s["状态"] == "摆通" and s["静态检查"]["通过"]
    doc = s["施工清单"]
    if "墙口" in p:
        plants = {
            u["名"]
            for u in doc["施工"]
            if u["种类"][0] == "制造" and u["种类"][1] == "种植机"
        }
        assert len(plants) == 4
        stock = [a for a in doc["开局"] if a[:1] == ["放货"] and a[1] in plants]
        assert len(stock) == len(plants) and all(a[2] == "砂叶种子" for a in stock)
        for a in stock:
            a[3] = 40
    f = directory / "原图封口.json"
    output(f, dict(doc, 施工=doc["施工"] + s["静态检查"]["临时施工"]))
    with (directory / "原图零步.json").open("w") as out:
        subprocess.run([SIM, f, "--走", "0"], check=True, stdout=out)
    rows = read(directory / "原图零步.json")["摆件"][: len(doc["施工"])]
    bodies = {}
    for u, r in zip(doc["施工"], rows, strict=True):
        if u["种类"][0] == "制造":
            assert r["名"] == u["名"] and r["有电"]
            bodies[u["名"]] = (u["名"].split("/")[-1].split(".")[0], tuple(r["矩形"]))
    assert Counter(spec for spec, _ in bodies.values()) == Counter(p["规格"])
    return p, s, bodies


def choose(p, s, bodies, mode, excluded=(), limit=6):
    """本地候选每节点保留八刀，递归最小化累计代价；格坐标是绝对坐标。"""
    centers = {
        name: tuple(box[a] + (box[a + 2] - 1) // 2 for a in (0, 1))
        for name, (_, box) in bodies.items()
    }
    seam = Counter()
    for line in s["线路"]:
        for u, v in pairwise(line["路径"]):
            a = int(u[1] != v[1])
            seam[a, max(u[a], v[a]), u[1 - a]] += 1
    body_weight, line_weight = (24, 1) if mode == "护机" else (4, 4)

    @lru_cache(None)
    def solve(f):
        names = [k for k, c in centers.items() if contains(f, c)]
        n = len(names)
        w, h = f[2:]
        area = sum(bodies[k][1][2] * bodies[k][1][3] for k in names)
        wall = h if p.get("墙口") and f[0] == 0 else 0
        if n <= limit:
            # 避免名义上给了足够的面积，实际却是一条过细或过密的带。
            penalty = 2 * max(0, 1.45 * area + wall + 4 - w * h) + 3 * max(
                0, 5 - min(w, h)
            )
            return penalty + 4, (f,), ()
        candidates = []
        for a in (0, 1):
            b = 1 - a
            lo, hi = f[a], f[a] + f[a + 2]
            for t in range(lo + 3, hi - 2):
                if a == 1 and wall and t % 3:
                    continue
                n1 = sum(centers[k][a] < t for k in names)
                if n1 == 0 or n1 == n:
                    continue
                cut = sum(seam[a, t, j] for j in range(f[b], f[b] + f[b + 2]))
                hit = sum(
                    g[a] < t < g[a] + g[a + 2]
                    and max(f[b], g[b]) < min(f[b] + f[b + 2], g[b] + g[b + 2])
                    for _, g in bodies.values()
                )
                charge = body_weight * hit + line_weight * cut + 4
                rank = (
                    charge
                    + 5 * (ceil(n1 / limit) + ceil((n - n1) / limit))
                    + 0.5 * abs(2 * n1 - n)
                )
                if f == tuple(p["框"]) and (a, t) in excluded:
                    continue
                candidates.append((rank, charge, a, t))
        best = (float("inf"), (), ())
        for _, charge, a, t in sorted(candidates)[:8]:
            l, r = list(f), list(f)
            l[a + 2], r[a + 2], r[a] = t - f[a], f[a] + f[a + 2] - t, t
            c0, leaves0, lines0 = solve(tuple(l))
            c1, leaves1, lines1 = solve(tuple(r))
            cost = c0 + c1 + charge
            if cost < best[0]:
                best = (cost, leaves0 + leaves1, ((f, a, t),) + lines0 + lines1)
        return best

    cost, leaves, cuts = solve(tuple(p["框"]))
    if not leaves:
        raise ValueError("未取得合法直切树")
    return leaves, cuts, round(cost, 2)


def to_owner(c, box, tile):
    """从落在少数侧的机口，到机身与多数侧叶交集中最近的一格，先横后竖。"""
    end = [
        max(
            max(box[a], tile[a]),
            min(c[a], box[a] + box[a + 2] - 1, tile[a] + tile[a + 2] - 1),
        )
        for a in (0, 1)
    ]
    result = [tuple(c)]
    for a in (0, 1):
        while result[-1][a] != end[a]:
            pt = list(result[-1])
            pt[a] += 1 if pt[a] < end[a] else -1
            result.append(tuple(pt))
    return result


def extract(p, s, bodies, leaves):
    qs = {
        f"L{i+1:02d}": dict(版本=1, 框=list(f), 规格=Counter())
        for i, f in enumerate(leaves)
    }
    plan = dict(父=p, 叶=qs, 线路=[])
    own = owners(plan)
    assigns, hits = {}, {}
    for name, (spec, box) in bodies.items():
        areas = {k: overlap(box, q["框"]) for k, q in qs.items()}
        k = max(areas, key=areas.get)
        assigns[name] = k
        qs[k]["规格"][spec] += 1
        if areas[k] < box[2] * box[3]:
            hits[name] = {k: v for k, v in areas.items() if v}
    ext = {r["名"]: r["边"] for r in s["实际格位"]}
    flows, pins = Counter(), defaultdict(list)
    raw_nets = raw_events = supplement = relay = pass_nets = 0
    traces = []
    for i, line in enumerate(s["线路"]):
        path = list(map(tuple, line["路径"]))
        tags = [own.get(c) for c in path]
        for j, field in ((0, "从"), (-1, "到")):
            if tags[j] is None:
                tags[j] = ext[line[field]]
        assert all(tags) and line["速"] == 20
        rc = sum(a in qs and b in qs and a != b for a, b in pairwise(tags))
        raw_nets += int(rc > 0)
        raw_events += rc
        for j, field in ((0, "从"), (-1, "到")):
            name = line[field]
            if name not in assigns or own[path[j]] == assigns[name]:
                continue
            tile = qs[assigns[name]]["框"]
            extension = to_owner(path[j], bodies[name][1], tile)[1:]
            if j == 0:
                extension = extension[::-1]
                path = extension + path
                tags = [own[c] for c in extension] + tags
            else:
                path.extend(extension)
                tags.extend(own[c] for c in extension)
        changes = []
        for a, b, u, v in zip(tags, tags[1:], path, path[1:]):
            if a == b:
                continue
            side = SIDES[direction(u, v)]
            flows[a, b, line["货"]] += 1
            changes.append((a, b, u, v))
            for k, face, io, pt in (
                (a, side, "出", u),
                (b, SIDES[(SIDES.index(side) + 2) % 4], "进", v),
            ):
                if k in qs:
                    f = qs[k]["框"]
                    axis = int(face in "左右")
                    pins[k].append(
                        dict(
                            边=face, 向=io, 货=line["货"], 速=20, 格=pt[axis] - f[axis]
                        )
                    )
        sequence = [tags[0]] + [b for a, b, _, _ in changes]
        n_pass = sum(k in qs for k in sequence[1:-1])
        relay += n_pass
        pass_nets += int(n_pass > 0)
        supplement += sum(a in qs and b in qs for a, b, _, _ in changes) - rc
        traces.append(
            dict(
                线=i,
                从=line["从"],
                到=line["到"],
                货=line["货"],
                经过=sequence,
                原线过缝=rc,
                接口=changes,
            )
        )
    plan["线路"] = [[*k, n] for k, n in sorted(flows.items())]
    rebuild(plan)
    groups = {k: features(q)["group"] for k, q in qs.items()}
    return plan, dict(
        原线被切=raw_nets,
        原线过缝=raw_events,
        归属补缝=supplement,
        路过原线=pass_nets,
        路过段=relay,
        压机=len(hits),
        压机明细=hits,
        机器归属=assigns,
        整组分类=groups,
        原位建议=dict(pins),
        逐线=traces,
    )


def prepare(d):
    p, s, b = source(d)
    prior = None
    for mode in ("护机", "少断"):
        leaves, cuts, score = choose(p, s, b, mode)
        if prior and set(leaves) == set(prior[0]):
            leaves, cuts, score = choose(p, s, b, mode, excluded=[prior[1][0][1:]])
        plan, m = extract(p, s, b, leaves)
        for cap in (5, 4):
            if max(sum(q["规格"].values()) for q in plan["叶"].values()) <= 6:
                break
            leaves, cuts, score = choose(p, s, b, mode, limit=cap)
            plan, m = extract(p, s, b, leaves)
        assert all(sum(q["规格"].values()) <= 6 for q in plan["叶"].values())
        prior = leaves, cuts
        dest = ROOT / "分法" / (d.name + "-" + mode)
        output(dest / "分法.json", plan)
        output(
            dest / "读图.json", dict(来源=d.name, 标准=mode, 切树=cuts, 代价=score, **m)
        )
        print(dest.name, len(leaves), m["原线过缝"], m["压机"], flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("sources", nargs="*")
    a = ap.parse_args()
    dirs = sorted((ROOT / "原图").iterdir())
    for d in dirs:
        if (
            (not a.sources or d.name in a.sources)
            and (d / "结果.json").exists()
            and read(d / "结果.json")["状态"] == "摆通"
        ):
            prepare(d)
