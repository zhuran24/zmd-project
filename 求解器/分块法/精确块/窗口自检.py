"""在独立运行目录重跑历史算例、端口割与供电对照。"""

import argparse
import subprocess
from pathlib import Path
from config import HERE, output, read, external_work
from windows import RUN


def replay(problem, target, flags, expected):
    target.mkdir(parents=True, exist_ok=True)
    output(target / "problem.json", problem)
    with (target / "求解.log").open("w") as log:
        subprocess.run(
            [HERE / "求解", target / "problem.json", target, *flags],
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )
    result = read(target / "exact.json")
    if result["状态"] != expected:
        raise RuntimeError(f"{target.name} {result['状态']}（预期 {expected}）")
    return result


def controls(work):
    for name, cut in [
        ("电池线02", [48, 57]),
        ("电池线08", [24, 57]),
        ("胶囊线01", [61, 62]),
    ]:
        p = read(work / name / "problem.json")
        p["禁用格"].append(cut)
        flags = ["--direct"] if read(work / name / "cut.json")["顶线"] else []
        replay(
            p,
            work / "挖格" / name,
            ["--minimize", "--seconds", "300", *flags],
            "证无解",
        )
    # Remove the reference supply to isolate the switch.
    p = read(work / "胶囊线06" / "problem.json")
    p["现有桩"] = []
    replay(p, work / "供电对照" / "无桩", ["--minimize", "--seconds", "300"], "证无解")
    # Make room for a pole on an empty rectangle in a standalone power test.
    p = {
        "版本": 1,
        "框": [20, 20, 7, 6],
        "规格": {"炼蓝铁块": 1},
        "过界带": [
            {"边": "左", "向": "进", "货": "蓝铁矿", "速": 20},
            {"边": "右", "向": "出", "货": "蓝铁块", "速": 20},
        ],
        "禁用格": [[20, 20]],
        "现有桩": [],
        "允许新桩": True,
    }
    r = replay(
        p, work / "供电对照" / "新桩", ["--minimize", "--seconds", "300"], "摆出"
    )
    data = read(work / "供电对照" / "新桩" / "candidate.json")
    poles = [u for u in data["bodies"] if u["kind"] == "供电桩"]
    tracks = {tuple(c) for *_, path in data["nets"] for c in path[1:-1]}
    assert len(poles) == 1 and len(tracks) + 4 == r["附加占格上界"]


def interface_regression(work):
    # Two exposed faces of a single belt. Counting both as cells would prove UNSAT.
    ports = [
        dict(位置=[10, 10], 边=side, 向=io, 货="蓝铁矿", 速=20)
        for side, io in [("左", "进"), ("下", "出")]
    ]
    p = dict(
        版本=1,
        框=[9, 9, 3, 3],
        规格={},
        过界带=[],
        内部口=ports,
        禁用格=[[9, 10], [10, 11]],
    )
    flags = ["--minimize", "--seconds", "15"]
    r = replay(p, work / "同格折带", flags, "摆出")
    assert r["附加占格下界"] == r["附加占格上界"] == 1
    ports[1]["边"] = "左"
    replay(p, work / "同面折返", flags, "证无解")

    p = dict(
        版本=1,
        框=[20, 20, 5, 3],
        规格={"炼蓝铁块": 1},
        禁用格=[[20, 20]],
        过界带=[
            dict(边="左", 格=1, 向="进", 货="蓝铁矿", 速=20),
            dict(边="右", 格=1, 向="出", 货="蓝铁块", 速=20),
        ],
    )
    replay(p, work / "十四格开outside", [*flags, "--outside"], "证无解")
    p["框"] = [20, 20, 7, 6]
    r = replay(p, work / "宽框开outside", [*flags, "--outside"], "摆出")
    check = r["静态检查"]
    assert not r["框外供电"] and check["新立桩"] == 1
    assert r["附加占格下界"] == r["附加占格上界"] == check["运输格"] + 4


def historical(work):
    first = RUN.parent / "精确块"
    second = RUN.parent / "精确块-规矩代价"
    sample = sorted(first.glob("*/*exact.json"))
    first_cases = [f for f in sample if f.parent.name.startswith(("炼钢", "植物"))]
    first_cases.sort(key=lambda f: read(f)["求解秒"])
    second_cases = []
    for mode in ["乙", "甲", "甲乙", "最少/甲乙", "最少/乙"]:
        candidates = sorted(
            (second / mode).glob("*/*/exact.json"), key=lambda f: read(f)["求解秒"]
        )
        good = [f for f in candidates if read(f)["状态"] == "摆出"]
        bad = [f for f in candidates if read(f)["状态"] == "证无解"]
        second_cases.extend((bad[:1] + good)[:3])
    assert len(second_cases) == 15
    rows = []
    for label, source, cases in [
        ("首轮", first, first_cases[:15]),
        ("次轮", second, second_cases),
    ]:
        for f in cases:
            r = read(f)
            flags = [
                key
                for key, k in [
                    ("--direct", "机器顶线"),
                    ("--outside", "框外供电"),
                    ("--minimize", "最少占格"),
                ]
                if r.get(k)
            ]
            key = f.parent.relative_to(source)
            got = replay(
                read(f.parent / "problem.json"),
                work / "回归" / label / key,
                ["--seconds", str(r["时限秒"]), *flags],
                r["状态"],
            )
            rows.append([label, str(key), r["状态"], got["状态"]])
            output(work / "回归.json", rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["回归", "挖格", "接口回归"])
    ap.add_argument("work", type=Path, nargs="?", default=RUN)
    a = ap.parse_args()
    action = {"回归": historical, "挖格": controls, "接口回归": interface_regression}
    action[a.mode](external_work(a.work))
