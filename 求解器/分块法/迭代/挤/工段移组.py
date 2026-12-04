"""等面积邻域的补充。移动有上下游关系的整组，或平移丁字相交处的一段完整公边。"""

import time
from collections import Counter
from copy import deepcopy
from leaf import output, read
from plans import FRONT, BACK, PLANT, SPECS, compact, loads, neighbours, rebuild
from squeeze import Experiment, cli


def groups(p):
    for src, q in p["叶"].items():
        packs = [
            {"炼蓝铁块": 1, "碎蓝铁块": 1},
            FRONT,
            BACK,
            PLANT,
            {**FRONT, **BACK},
            q["规格"],
        ]
        seen = set()
        for pack in packs:
            sig = tuple(sorted(pack.items()))
            if len(pack) < 2 or Counter(pack) - Counter(q["规格"]) or sig in seen:
                continue
            seen.add(sig)
            for dst, _ in neighbours(p, src):
                if dst not in p["叶"]:
                    continue
                trial = deepcopy(p)
                a, b = [trial["叶"][k]["规格"] for k in (src, dst)]
                for k, n in pack.items():
                    a[k] -= n
                    if not a[k]:
                        del a[k]
                    b[k] = b.get(k, 0) + n
                    for io, u, v in (("进货", src, dst), ("出货", dst, src)):
                        for it, rate in loads(SPECS[k][io]):
                            assert rate == 20
                            trial["线路"].append([u, v, it, n])
                trial["线路"] = compact(trial["线路"])
                yield "整组 " + src + "→" + dst + " " + ",".join(
                    f"{k}×{n}" for k, n in pack.items()
                ), rebuild(trial)


def shared_edges(p):
    qs = p["叶"]
    for axis in (0, 1):
        if axis == 1 and p["父"].get("墙口"):
            continue
        stops = {q["框"][axis] for q in qs.values()}
        for c in sorted(stops):
            left = [k for k, q in qs.items() if q["框"][axis] + q["框"][axis + 2] == c]
            right = [k for k, q in qs.items() if q["框"][axis] == c]
            graph = {}
            for a in left:
                for b in right:
                    f, g = qs[a]["框"], qs[b]["框"]
                    if min(f[1 - axis] + f[3 - axis], g[1 - axis] + g[3 - axis]) > max(
                        f[1 - axis], g[1 - axis]
                    ):
                        graph.setdefault(a, set()).add(b)
                        graph.setdefault(b, set()).add(a)
            comps = []
            unseen = set(graph)
            while unseen:
                comp = set()
                todo = [min(unseen)]
                while todo:
                    a = todo.pop()
                    if a in comp:
                        continue
                    comp.add(a)
                    todo.extend(graph[a] - comp)
                comps.append(comp)
                unseen -= comp
            candidates = [s for s in comps if len(s) > 2]
            if len(comps) > 1:
                candidates.append(set(graph))
            for comp in candidates:
                for v in (-1, 1):
                    t = deepcopy(p)
                    for k in comp:
                        f = t["叶"][k]["框"]
                        if k in left:
                            f[2 + axis] += v
                        else:
                            f[axis] += v
                            f[axis + 2] -= v
                    if any(q["框"][axis + 2] < 1 for q in t["叶"].values()):
                        continue
                    try:
                        rebuild(t)
                    except ValueError:
                        continue
                    yield "合挪公边 " + ",".join(sorted(comp)) + f" {v:+d}", t


def measure(a):
    ex = Experiment(a)
    ex.setup()
    while time.monotonic() < ex.end:
        progress = False
        for label, t in [*shared_edges(ex.p), *groups(ex.p)]:
            if time.monotonic() >= ex.end:
                break
            tmp, _ = ex.attempt(label, t, ex.p, ex.ss, "等面积调整")
            if tmp and ex.shrink(t, tmp, label + " 后 ", "调整后缩框"):
                progress = True
                break
        if not progress:
            break
    state = read(ex.base / "停止.json")
    state.update(
        混合移组与合挪公边=(
            "墙钟预算到" if time.monotonic() >= ex.end else "本次邻域已试完"
        ),
        末框=ex.p["父"]["框"],
        接受数=ex.step,
        试验数=ex.count,
    )
    output(ex.base / "停止.json", state)


if __name__ == "__main__":
    measure(cli())
