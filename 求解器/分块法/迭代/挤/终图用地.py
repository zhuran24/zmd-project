"""在同一张端图逐格数路过道，再只撤已有实桩并正式重放。"""

import argparse
import json
from collections import Counter
from copy import deepcopy
from leaf import RUN, output, read, rect_cells
from contracts import external_work
from fit import seal
from plans import owners
from model import cp
from joint_power import physical
from 起图 import original, TAGS


def transit(ss):
    rows = {}
    for k, s in ss.items():
        pins = {r["名"] for r in s["实际格位"]}
        passing = set()
        own = set()
        n = 0
        for r in s["线路"]:
            through = r["从"] in pins and r["到"] in pins
            (passing if through else own).update(map(tuple, r["路径"][1:-1]))
            n += through
        rows[k] = dict(
            边到边线数=n,
            路过格=len(passing),
            只供路过=len(passing - own),
            兼用=len(passing & own),
        )
    return rows


def cover(d, dst, p, ss, local):
    own = owners(p)
    root = read(d / "零步.json")["摆件"][: len(read(d / "施工.json")["施工"])]
    m = cp.CpModel()
    poles = {
        tuple(r["矩形"][:2]): m.new_bool_var("") for r in root if r["种类"] == "供电桩"
    }
    for u in root:
        if u["有电"] is not True:
            continue
        body = rect_cells(u["矩形"])
        k = own[next(iter(body))]
        opts = [
            z
            for (x, y), z in poles.items()
            if (not local or own[x, y] == k)
            and any(x - 5 <= i <= x + 6 and y - 5 <= j <= y + 6 for i, j in body)
        ]
        m.add_bool_or(opts)
    m.minimize(sum(poles.values()))
    sol = cp.CpSolver()
    sol.parameters.num_workers = 1
    st = sol.solve(m)
    assert st == cp.OPTIMAL
    keep = {c for c, z in poles.items() if sol.value(z)}
    news = deepcopy(ss)
    for s in news.values():
        doc = s["施工清单"]
        doc["施工"] = [
            u
            for u in doc["施工"]
            if u["种类"][0] != "供电桩" or tuple(u["位置"]) in keep
        ]
    dst.mkdir(parents=True, exist_ok=True)
    acc = seal(dst, p, news)
    phys = physical(dst, p, news, local)
    return dict(
        原桩=len(poles), 留桩=len(keep), 父框=p["父"]["框"], 占格=acc["占格"], **phys
    )


def measure(root, name):
    if name in TAGS:
        p, s = original(name)
        d = root / name / "原起图复放"
        d.mkdir(exist_ok=True)
        res = seal(d, p, s)
        physical(d, p, s, True)
        output(d / "用地.json", res)
    base = root / name / "基本"
    hist = [json.loads(s) for s in (base / "接受.jsonl").read_text().splitlines()]
    for r in (hist[0], hist[-1]):
        stage = r["目录"]
        d = root / name / "严格重放" / stage
        if not (d / "用地.json").exists():
            d = base / stage
        p = read(d / "分法.json")
        ss = read(d / "叶见证.json")
        out = root / name / "端图用地" / stage
        local = transit(ss)
        total = sum((Counter(v) for v in local.values()), Counter())
        power = {
            label: cover(d, out / label, p, ss, flag)
            for label, flag in [("块内实桩", True), ("跨块实桩", False)]
        }
        output(
            out / "比较.json",
            dict(原图=str(d.relative_to(root)), 逐叶=local, 全图=dict(total), 桩=power),
        )
        print(name, stage, dict(total), [v["留桩"] for v in power.values()], flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name", nargs="+")
    ap.add_argument("--root", type=external_work, default=RUN)
    a = ap.parse_args()
    for n in a.name:
        measure(a.root, n)
