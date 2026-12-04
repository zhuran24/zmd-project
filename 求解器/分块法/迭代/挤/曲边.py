"""在已拼通的合块图上逐行选分界。机器、桩、货运线和正式清单全部固定。"""

import argparse
import json
from collections import defaultdict
from leaf import RUN, SIDES, output, read, record, rect_cells, step
from contracts import external_work
from common import direction
from model import cp
from plans import cuts, owners
from relax import merges
from territory import territory
from 借格 import check
from fit import seal


def partition(p, t, k, ss, d, seconds):
    v, members = territory(p, t, k, 0, 0, 0)
    f = t["叶"][k]["框"]
    x, y, w, h = f
    axis = v["轴"]
    m = cp.CpModel()
    home = {}
    size = (w, h)[axis]
    span = (h, w)[axis]
    div = [m.new_int_var(1, size - 1, "") for _ in range(span)]
    for c in rect_cells(f):
        i, j = c[axis] - f[axis], c[1 - axis] - f[1 - axis]
        z = home[c] = m.new_bool_var("")
        m.add(div[j] <= i).only_enforce_if(z)
        m.add(div[j] > i).only_enforce_if(~z)
    image = read(d / "零步.json")["摆件"][: len(read(d / "施工.json")["施工"])]
    kinds = {}
    units = defaultdict(list)
    poles = []
    for row in image:
        body = rect_cells(row["矩形"])
        if not body.intersection(home):
            continue
        assert body <= home.keys()
        c = min(body)
        z = home[c]
        for a in body:
            m.add(home[a] == z)
            kinds[a] = row["种类"]
        if row["种类"] == "供电桩":
            poles.append((z, row["矩形"][:2]))
        elif row["有电"] is True:
            spec = row["名"].split("/")[-1].split("@")[0]
            units[spec].append((z, body))
        if row["种类"] == "桥接器":
            for a in body:
                for di in range(4):
                    n = step(a, di)
                    if n in home:
                        m.add(home[n] == z)
    for spec, items in units.items():
        m.add(sum(z for z, body in items) == v["内容"][1].get(spec, 0))
        for z, body in items:
            available = [
                q
                for q, (i, j) in poles
                if any(i - 5 <= a <= i + 6 and j - 5 <= b <= j + 6 for a, b in body)
            ]
            m.add_bool_or(available).only_enforce_if(z)
            m.add_bool_or([~q for q in available]).only_enforce_if(~z)
    flux = defaultdict(list)
    wanted = {(a, b, it): n for a, b, it, n in v["线路"]}
    for r in ss[k]["线路"]:
        pts = list(map(tuple, r["路径"]))
        it = r["货"]
        for a, b in zip(pts, pts[1:]):
            if a not in home or b not in home:
                continue
            di = direction(a, b)
            if di % 2 != 1 - axis or kinds[b] != "传送带":
                m.add(home[a] == home[b])
                continue
            for aa, bb, left, right in ((a, b, "甲叶", "乙叶"), (b, a, "乙叶", "甲叶")):
                z = m.new_bool_var("")
                m.add(z <= 1 - home[aa])
                m.add(z <= home[bb])
                m.add(z >= home[bb] - home[aa])
                flux[left, right, it].append(z)
    own = owners(p)
    for r in ss[k]["实际格位"]:
        c = tuple(r["位置"])
        other = own.get(step(c, SIDES.index(r["边"])), r["边"])
        for a, flag in (("甲叶", 1 - home[c]), ("乙叶", home[c])):
            sig = (a, other, r["货"]) if r["向"] == "出" else (other, a, r["货"])
            flux[sig].append(flag)
    for sig in wanted.keys() | flux.keys():
        m.add(sum(flux[sig]) == wanted.get(sig, 0))
    difference = []
    for t0 in div:
        z = m.new_int_var(0, size, "")
        m.add_abs_equality(z, t0 - v["分割"])
        difference.append(z)
    m.minimize(sum(difference))
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = seconds
    st = s.solve(m)
    if st not in (cp.FEASIBLE, cp.OPTIMAL):
        return dict(CP=s.status_name(st), 结果="未找到曲边")
    return dict(
        CP=s.status_name(st),
        结果="已按原合同分回",
        分区=dict(v, 曲线=[s.value(i) for i in div]),
        叶=members,
    )


def fit_saved(root, name):
    base = root / name / "基本"
    row = json.loads((base / "接受.jsonl").read_text().splitlines()[-1])
    p = read(base / row["目录"] / "分法.json")
    src = root / name / "并块联合" / row["目录"]
    dest = root / name / "曲边复分" / row["目录"]
    saved = src / "接受.jsonl"
    if not saved.exists():
        return
    for i, line in enumerate(saved.read_text().splitlines()):
        r = json.loads(line)
        d = src / r["目录"]
        t = read(d / "分法.json")
        ss = read(d / "叶见证.json")
        rem = [
            (trial, k)
            for label, trial in cuts(p)
            for tag, q in merges(trial)
            if q == t
            for k in [tag.split(" ", 1)[1]]
        ]
        if len(rem) != 1:
            break
        trial, k = rem[0]
        out = dest / f"试验-{i+1:04d}"
        res = partition(trial, t, k, ss, d, 30)
        output(out / "复分.json", res)
        res.update(
            轮=i + 1,
            宽高=t["父"]["框"][2:],
            几何来源=str(d.relative_to(root)),
            目录=out.name,
        )
        if res["结果"] == "已按原合同分回":
            acc = seal(out, t, ss)
            _, bins = check(out, trial, t, k, res["分区"], res["叶"], ss)
            res.update(占格=acc["占格"], 原分叶用地=bins)
            output(out / "原叶.json", trial)
            record(dest / "接受.jsonl", res)
            p = trial
        record(dest / "尝试.jsonl", res)
        print(name, i + 1, res["结果"], res.get("分区", {}).get("曲线"), flush=True)
        if res["结果"] != "已按原合同分回":
            break


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--root", type=external_work, default=RUN)
    a = ap.parse_args()
    fit_saved(a.root, a.name)
