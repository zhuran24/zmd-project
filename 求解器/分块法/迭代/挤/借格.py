"""在一条公共边上给相邻叶让出矩形小片，原分叶的台数、供电与边线数保持。"""

import argparse
import json
import time
from collections import Counter, defaultdict
from itertools import zip_longest
from leaf import RUN, SIDES, output, read, record, rect_cells, step
from common import direction
from contracts import external_work
from fit import Fit
from plans import cuts, owners
from relax import merges, merge_witness
from territory import regions, territory


def check(d, p, t, k, v, members, ss, extra_ownership=None):
    f = t["叶"][k]["框"]
    reg = regions(*f[:2], v)
    own = owners(p)
    if extra_ownership:
        own.update(extra_ownership)
    own.update({c: members[i] for c, i in reg.items()})
    root = read(d / "零步.json")["摆件"]
    doc = read(d / "施工.json")["施工"]
    bins = defaultdict(Counter)
    counts = defaultdict(Counter)
    poles = defaultdict(list)
    power = []
    for piece, obj in zip(doc, root):
        cells = rect_cells(obj["矩形"])
        ids = {own[c] for c in cells}
        assert len(ids) == 1
        a = ids.pop()
        kind = piece["种类"][0]
        if kind == "制造":
            counts[a][piece["名"].split("/")[-1].split("@")[0]] += 1
            power.append((a, cells))
        if kind == "供电桩":
            poles[a].append(piece["位置"])
        measure = {
            "传送带": "带桥",
            "桥接器": "带桥",
            "供电桩": "桩",
            "仓库取货口": "墙口",
        }.get(kind, "机身")
        bins[a][measure] += len(cells)
    assert all(counts[a] == Counter(q["规格"]) for a, q in p["叶"].items())
    assert all(
        any(
            any(i - 5 <= x <= i + 6 and j - 5 <= y <= j + 6 for x, y in cells)
            for i, j in poles[a]
        )
        for a, cells in power
    )
    contacts = {
        (tuple(port["格"]), port["边"], port["出"])
        for row in root
        for port in row["端口"]
        if port["接通"]
    }
    real = set()
    cross = []
    wanted = Counter()
    for row in ss[k]["线路"]:
        for a, b in zip(row["路径"], row["路径"][1:]):
            a, b = tuple(a), tuple(b)
            di = direction(a, b)
            assert (a, SIDES[di], True) in contacts and (
                b,
                SIDES[(di + 2) % 4],
                False,
            ) in contacts
            if a in reg and b in reg and reg[a] != reg[b]:
                real.add((a, b))
                cross.append([a[0] - f[0], a[1] - f[1], di, row["货"]])
                wanted[members[reg[a]], members[reg[b]], row["货"]] += 1
    actual = {
        (a, step(a, SIDES.index(s)))
        for a, s, out in contacts
        if out
        and a in reg
        and step(a, SIDES.index(s)) in reg
        and reg[a] != reg[step(a, SIDES.index(s))]
    }
    assert actual == real
    target = Counter()
    for a, b, it, n in p["线路"]:
        if a in members and b in members:
            target[a, b, it] += n
    assert wanted == target
    # Check *which* of the two owners each exterior line belongs to as well.
    for r in ss[k]["实际格位"]:
        c = tuple(r["位置"])
        n = step(c, SIDES.index(r["边"]))
        a = members[reg[c]]
        b = own.get(n, r["边"])
        wanted[(a, b, r["货"]) if r["向"] == "出" else (b, a, r["货"])] += 1
    target.clear()
    for a, b, it, n in p["线路"]:
        if a in members or b in members:
            target[a, b, it] += n
    assert wanted == target
    areas = Counter(own.values())
    for a, dic in bins.items():
        dic["空格"] = areas[a] - sum(dic.values())
    return cross, dict(bins)


def patterns(p, k, t, prior=None):
    fs = [p["叶"][x]["框"] for x in p["叶"] if x not in t["叶"]]
    vertical = fs[0][1::2] == fs[1][1::2]
    span = t["叶"][k]["框"][3 if vertical else 2]
    lengths = sorted({3, 4, 5, min(6, span - 2)}, key=lambda l: abs(l - 3))
    if prior:
        yield prior
    for delta in (1, -1, 2, -2, 3, -3):
        for n in lengths:
            for a in sorted({1, span - n - 1, (span - n) // 2}):
                if 0 < a and a + n < span:
                    yield a, n, delta


def run_bent(name, root, budget, sec, nlimit):
    base = root / name / "基本"
    d = root / name / "阶梯边"
    d.mkdir(parents=True, exist_ok=True)
    prev = json.loads((base / "接受.jsonl").read_text().splitlines()[-1])
    orig = base / prev["目录"]
    p, ss = read(orig / "分法.json"), read(orig / "叶见证.json")
    output(d / "起图.json", dict(基本末图=prev["目录"], 宽高=p["父"]["框"][2:]))
    end = time.monotonic() + budget
    count = 0
    roundno = 1
    locked = None
    prior = None
    while time.monotonic() < end and count < nlimit:
        jobs = []
        for label, new in cuts(p):
            pairs = dict(merges(new))
            for tag, t in pairs.items():
                k = tag.split(" ", 1)[1]
                if locked and locked != k:
                    continue
                old = dict(merges(p)).get(tag)
                if not old:
                    continue
                if not any(
                    p["叶"][a]["框"][2:] != new["叶"][a]["框"][2:]
                    for a in set(new["叶"]) - set(t["叶"])
                ):
                    continue
                jobs.append((label, new, k, old, t))
        # Interleave shapes and directions. The flat trial uses the very same
        # joint model and serves as the control for the shape change.
        options = [
            iter([(0, 0, 0), *patterns(new, k, t, prior)])
            for label, new, k, old, t in jobs
        ]
        progress = False
        for group in zip_longest(*options):
            for job, pattern in zip(jobs, group):
                if pattern is None:
                    continue
                if time.monotonic() >= end or count >= nlimit:
                    break
                label, new, k, old, t = job
                oldsol = ss if locked else merge_witness(p, old, ss)
                try:
                    v, members = territory(new, t, k, *pattern)
                except ValueError:
                    continue
                count += 1
                a = d / f"试验-{count:05d}"
                output(a / "提案.json", t)
                output(a / "原叶.json", new)
                output(a / "分区.json", v)
                fit = Fit(
                    root, a, sec, free_seconds=min(sec, 5), min_seconds=max(90, sec)
                )
                fit.electric = {k: dict(territory=v)}
                sol, res = fit.test(t, old, oldsol, changed_extra=[k], max_orders=1)
                row = dict(
                    轮=roundno,
                    动作=label,
                    类别="阶梯边" if pattern[-1] else "直边联合对照",
                    叶=members,
                    让格=pattern,
                    宽高=new["父"]["框"][2:],
                    目录=a.name,
                    **res,
                )
                output(a / "过程.json", dict(**row, 叶步=fit.steps))
                record(d / "尝试.jsonl", row)
                print(
                    count, row["类别"], label, members, pattern, res["结果"], flush=True
                )
                if not sol:
                    continue
                cross, local = check(a, new, t, k, v, members, sol)
                vd = dict(v, 定格=cross)
                fit.electric = {k: dict(territory=vd)}
                acc = fit.minimize(t, sol)
                cross, local = check(a, new, t, k, vd, members, sol)
                output(a / "阶梯分叶用地.json", local)
                record(
                    d / "接受.jsonl", dict(**row, 占格=acc["占格"], 原分叶用地=local)
                )
                p, ss = new, sol
                locked, prior = k, pattern
                roundno += 1
                progress = True
                break
            if progress or time.monotonic() >= end or count >= nlimit:
                break
        if not progress:
            break
    output(
        d / "停止.json",
        dict(
            末框=p["父"]["框"],
            试验数=count,
            接受数=roundno - 1,
            原因=(
                "墙钟预算到"
                if time.monotonic() >= end
                else "本次形状枚举预算到" if count >= nlimit else "本次形状均已试过"
            ),
        ),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=12)
    ap.add_argument("--budget", type=float, default=1800)
    ap.add_argument("--limit", type=int, default=120)
    a = ap.parse_args()
    run_bent(a.name, a.root, a.budget, a.seconds, a.limit)
