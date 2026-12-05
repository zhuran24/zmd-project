"""沿每条叶内有向线追过接缝，定位未通向机器或外口的纯运输圈。"""

import json
from collections import Counter
from settings import ROOT, output, read
from leaf import translate
from common import SIDES, step
from plans import owners
from fit import pin_rows


def cycles(plan, ss):
    successor = {}
    for k, s in ss.items():
        pins = {r["名"]: (nb, r) for nb, r in pin_rows(plan, k, s)}
        for r in s["线路"]:
            if r["从"] not in pins or r["到"] not in pins:
                continue
            a, pr = pins[r["从"]]
            b, nr = pins[r["到"]]
            if a not in ss or b not in ss:
                continue
            path = list(map(tuple, r["路径"]))
            src = (path[0], path[1], r["货"])
            dst = (path[-2], path[-1], r["货"])
            assert src not in successor
            successor[src] = (dst, k, pr, nr)
    seen = set()
    found = []
    for src in successor:
        path = []
        local = {}
        while src in successor and src not in seen:
            if src in local:
                found.append(
                    [
                        dict(
                            叶=successor[k][1],
                            入口=successor[k][2],
                            出口=successor[k][3],
                        )
                        for k in path[local[src] :]
                    ]
                )
                break
            local[src] = len(path)
            path.append(src)
            src = successor[src][0]
        seen.update(path)
    return found


def recover(d):
    if (d / "待验见证.json").exists():
        return read(d / "待验见证.json")
    plan = read(d / "提案.json")
    own = owners(plan)
    doc = read(d / "施工.json")

    def signature(rows):
        return Counter(json.dumps(u, sort_keys=True) for u in rows)

    groups = {
        k: signature([u for u in doc["施工"] if own[tuple(u["位置"])] == k])
        for k in plan["叶"]
    }
    expected = {k: set() for k in plan["叶"]}
    for cross in read(d / "接缝.json"):
        u = tuple(cross["发送格"])
        v = next(tuple(v) for v in cross["格"] if tuple(v) != u)
        for pos, face, out in ((u, v, True), (v, u, False)):
            expected[own[pos]].add((pos, face, out, cross["货"], cross["速"]))
    ss = {}
    for l in (d / "协商.jsonl").read_text().splitlines():
        row = json.loads(l)
        if row.get("状态", row.get("结果")) != "摆出" or not row.get("记录"):
            continue
        where = ROOT / row["记录"]
        k = row["叶"]
        if k in ss or not (where / "见证.json").exists():
            continue
        q = read(where / "题目.json")
        s = translate(read(where / "见证.json"), q["框"], plan["叶"][k]["框"])
        actual = {
            (
                tuple(r["位置"]),
                step(tuple(r["位置"]), SIDES.index(r["边"])),
                r["向"] == "出",
                r["货"],
                r["速"],
            )
            for nb, r in pin_rows(plan, k, s)
            if nb in expected
        }
        if actual == expected[k] and signature(s["施工清单"]["施工"]) == groups[k]:
            ss[k] = s
    assert ss.keys() == plan["叶"].keys(), (ss.keys(), groups.keys())
    return ss


if __name__ == "__main__":
    import sys

    for name in sys.argv[1:]:
        d = ROOT / "再对格" / name / "轮-00"
        ss = recover(d)
        result = cycles(read(d / "提案.json"), ss)
        output(d / "接口圈.json", result)
        print(name, [[z["叶"] for z in path] for path in result])
