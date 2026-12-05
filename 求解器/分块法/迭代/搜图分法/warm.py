"""把上轮同一叶的实物按新宽高投影，只向下一轮的可行性模型递交初值。"""

from collections import Counter
from common import edge
from fit import Fit
from leaf import FIELDS


def project(old, new, c):
    result = []
    for a in (0, 1):
        u = c[a] - old[a]
        before, after = old[a + 2], new[a + 2]
        if u < 0:
            t = u
        elif u >= before:
            t = after + u - before
        else:
            t = round(u * (after - 1) / max(1, before - 1))
        result.append(new[a] + t)
    return result


def warm_solution(q, old, s):
    f, g = old["框"], q["框"]
    required = Counter(tuple(v[a] for a in FIELDS[:4]) for v in q["过界带"])
    available = Counter(tuple(v[a] for a in FIELDS[:4]) for v in s["实际格位"])
    if required != available or old["规格"] != q["规格"]:
        return None
    rows = list(s["实际格位"])
    pins = []
    for row in sorted(q["过界带"], key=lambda v: "格" not in v):
        j = next(
            j
            for j, oldpin in enumerate(rows)
            if all(oldpin[k] == row[k] for k in FIELDS[:4])
        )
        r = rows.pop(j)
        pos = project(f, g, r["位置"])
        axis = int(row["边"] in "左右")
        slot = row.get("格", pos[axis] - g[axis])
        pins.append(dict(row, 格=slot, 位置=list(edge(g, row["边"], slot))))
    pieces = [dict(u, 位置=project(f, g, u["位置"])) for u in s["施工清单"]["施工"]]
    lines = []
    for line in s["线路"]:
        path = [project(f, g, line["路径"][0])]
        for pt in line["路径"][1:]:
            target = project(f, g, pt)
            for a in (0, 1):
                while path[-1][a] != target[a]:
                    nxt = path[-1].copy()
                    nxt[a] += 1 if nxt[a] < target[a] else -1
                    path.append(nxt)
        if len(path) >= 2:
            lines.append(dict(line, 路径=path))
    return dict(施工清单=dict(施工=pieces, 开局=[]), 线路=lines, 实际格位=pins)


def with_old(previous, solutions):
    class WarmFit(Fit):
        def ask(self, p, k, q, phase, **kw):
            if k in solutions and "incumbent" not in kw and not kw.get("minimize"):
                kw["incumbent"] = warm_solution(q, previous["叶"][k], solutions[k])
            return super().ask(p, k, q, phase, **kw)

    return WarmFit
