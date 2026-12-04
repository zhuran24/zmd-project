"""纯运输叶的截线容量证词。整条公边只限邻居段，段内每一格都自由。"""

import argparse
import json
from collections import defaultdict
from leaf import RUN, edge, output, read, run
from contracts import external_work
from fit import line_counts
from plans import neighbours, segments


def cut_bound(p, k):
    q = p["叶"][k]
    if q["规格"] or q.get("墙口") or q.get("核心") or q.get("成品箱"):
        return []
    f = q["框"]
    segs = neighbours(p, k)
    groups = []
    for (a, b, it), n in line_counts(p).items():
        if k not in (a, b):
            continue
        nb = b if a == k else a
        side, ts = next((s, ts) for (other, s), ts in segs.items() if other == nb)
        groups.append((nb, side, "出" if a == k else "进", it, n, ts))
    hits = []
    for axis in (0, 1):
        capacity = f[3 - axis]
        for t in range(1, f[2 + axis]):
            amounts = defaultdict(lambda: {"进": [0, 0], "出": [0, 0]})
            details = []
            for nb, side, io, it, n, ts in groups:
                inside = sum(edge(f, side, s)[axis] < f[axis] + t for s in ts)
                lo = max(0, n - (len(ts) - inside))
                hi = min(n, inside)
                amounts[it][io][0] += lo
                amounts[it][io][1] += hi
                details.append(
                    dict(
                        对面=nb,
                        边=side,
                        向=io,
                        货=it,
                        总数=n,
                        段=[min(ts), max(ts)],
                        截线前数界=[lo, hi],
                    )
                )
            need = {}
            for it, rate in amounts.items():
                a = max(0, rate["进"][0] - rate["出"][1])
                b = max(0, rate["出"][0] - rate["进"][1])
                if a:
                    need[it + " 向后"] = a
                if b:
                    need[it + " 向前"] = b
            if sum(need.values()) > capacity:
                hits.append(
                    dict(
                        叶=k,
                        宽高=f[2:],
                        方向="横" if axis else "竖",
                        截在相对格之间=[t - 1, t],
                        至少通过=need,
                        合计=sum(need.values()),
                        截面格边数=capacity,
                        分段=details,
                    )
                )
    return sorted(hits, key=lambda z: z["截面格边数"] - z["合计"])


def verify(root, name):
    base = root / name / "基本"
    stage = json.loads((base / "接受.jsonl").read_text().splitlines()[-1])["目录"]
    d = root / name / "终局诊断" / stage
    rows = read(d / "逐刀.json")
    allproof = []
    for r in rows:
        p = read(base / r["试验"] / "提案.json")
        c = []
        for k in p["叶"]:
            hits = cut_bound(p, k)
            if not hits:
                continue
            # The count itself proves the cut. CP below independently rechecks
            # the complete leaf with these same neighboring segments and no pins.
            rr, _ = run(
                root, d / "叶调用.jsonl", k, p["叶"][k], 25, segments=segments(p, k)
            )
            if rr["状态"] == "摆出":
                raise AssertionError("截面计数与见证矛盾")
            c.append(dict(**hits[0], 独立CP=rr["CP"], 证据=rr["记录"]))
        if c:
            r["截面证词"] = c
            r["归因"] = "路过道（只定边段）"
            allproof.append(dict(动作=r["动作"], 证词=c))
            print(
                name,
                r["动作"],
                [(z["叶"], z["合计"], z["截面格边数"], z["独立CP"]) for z in c],
                flush=True,
            )
    output(d / "截面证词.json", allproof)
    output(d / "逐刀.json", rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--root", type=external_work, default=RUN)
    a = ap.parse_args()
    verify(a.root, a.name)
