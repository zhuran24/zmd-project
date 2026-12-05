"""逐图重新走正式零步，从摆件、实际格位与逐线见证独立核对三道题。"""

import argparse
import fcntl
import json
from collections import Counter
from hashlib import sha256
from settings import BASE, CASES, ROOT, output, read
from common import SPECS, rect_cells
from fit import good_segments
from joint_power import physical
from 复账 import replay
from seam_cycles import cycles


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def lane(r):
    return tuple(r[k] for k in ("边", "向", "货", "速"))


def verify(name, d):
    n = int(name.split("-")[0])
    base = BASE[CASES[n]]
    plan, ss, doc = (read(d / f) for f in ("分法.json", "叶见证.json", "施工.json"))
    parent = plan["父"]
    assert parent["规格"] == base["规格"]
    assert Counter(map(lane, parent["过界带"])) == Counter(map(lane, base["过界带"]))
    assert parent.get("墙口") == base.get("墙口")
    if n == 44:
        assert parent["框"][:2] == [0, 0] and parent["框"][3] == 36
        assert [a[2:] for a in doc["开局"] if a[0] == "放货"] == [["砂叶种子", 40]] * 4
    rel = d.relative_to(ROOT)
    check = ROOT / "复核" / rel
    data = replay(d / "封口.json", check / "正式零步.json")
    assert data == read(d / "零步.json")
    specs, covered, areas, walls = Counter(), set(), Counter(), []
    for obj, row in zip(doc["施工"], data["摆件"]):
        cells = rect_cells(row["矩形"])
        assert row["有电"] is not False and covered.isdisjoint(cells)
        covered.update(cells)
        kind = obj["种类"][0]
        if kind == "制造":
            sp = obj["名"].split("/")[-1].split("@")[0].split(".")[0]
            assert SPECS[sp]["机型"] == row["种类"]
            specs[sp] += 1
            label = "机身"
        else:
            label = {
                "仓库取货口": "墙口",
                "供电桩": "桩",
                "桥接器": "带桥",
                "传送带": "带桥",
            }[kind]
            if label == "墙口":
                assert row["矩形"][0] == 0 and row["矩形"][2:] == [1, 3]
                walls.append(row["矩形"][1])
        areas[label] += len(cells)
    assert specs == Counter(base["规格"]) and sum(specs.values()) == n
    assert sorted(walls) == [v["起"] for v in base.get("墙口", [])]
    if n == 44:
        directs = [a for a in doc["开局"] if a[0] == "指向"]
        assert len(directs) == 12 and all(a[2:] == [1, "蓝铁矿"] for a in directs)
    plot = rect_cells(parent["框"])
    assert covered <= plot
    areas["空格"] = len(plot - covered)
    outer = []
    from fit import pin_rows

    for k, s in ss.items():
        assert good_segments(plan, k, s)
        for nb, r in pin_rows(plan, k, s):
            if nb not in ss:
                outer.append(r)
    assert Counter(map(lane, outer)) == Counter(map(lane, base["过界带"]))
    routes = physical(d, plan, ss, local=True)
    assert not cycles(plan, ss), "闭合纯中转线路未接源汇"
    routes["叶间纯运输圈"] = 0
    return dict(
        分法=name,
        目录=str(rel),
        框=parent["框"],
        台数=n,
        规格=dict(specs),
        外边=outer,
        墙口=walls,
        用地=dict(areas),
        封口摘要=digest(d / "封口.json"),
        **routes
    )


def first(name):
    work = ROOT / "重摆" / name
    if not (work / "结论.json").exists():
        return None
    row = read(work / "结论.json")
    if row["结果"] == "零步通过":
        return work / row["目录"]
    for stage in ("再对格", "补接", "变框改接"):
        rescue = ROOT / stage / name / "结论.json"
        if rescue.exists():
            row = read(rescue)
            if row["结果"] == "零步通过":
                return rescue.parent / row["目录"]
    return None


def accepted(name):
    f = ROOT / name / "基本" / "接受.jsonl"
    return [json.loads(s) for s in f.read_text().splitlines()] if f.exists() else []


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("names", nargs="*")
    a = ap.parse_args()
    entries = []
    for name in a.names or sorted(d.name for d in (ROOT / "分法").iterdir()):
        d = first(name)
        if d:
            entries.append(verify(name, d))
        for row in accepted(name):
            check = verify(name, ROOT / name / "基本" / row["目录"])
            assert all(
                check["用地"].get(k, 0) == row["占格"][k]
                for k in ("机身", "桩", "带桥", "空格")
            )
            entries.append(check)
    index = ROOT / "复核" / "图册.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    with index.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        keep = (
            [r for r in read(index) if r["分法"] not in a.names]
            if a.names and index.exists()
            else []
        )
        output(index, keep + entries)
    print(len(entries), "张通过", flush=True)


if __name__ == "__main__":
    main()
