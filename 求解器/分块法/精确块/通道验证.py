"""用正式模拟器读取贴边粉碎机的三个出口，不推进生产。"""

from pathlib import Path
import argparse
import subprocess

from config import external_work, output, read
from common import SIM


def run(work):
    work = external_work(work)
    box = {"名": "接货箱", "位置": [24, 20], "种类": ["协议储存箱", "右"]}
    cases = [
        ("侧向带", ["传送带", "上", "下"], [23, 21], [], []),
        ("机器进货面", ["制造", "精炼炉", "右"], [23, 20], [], []),
        ("约定接货带", ["传送带", "左", "右"], [23, 21], [box], [[22, 21]]),
    ]
    for name, kind, pos, tail, expected in cases:
        folder = work / name
        path = folder / "problem.json"
        output(
            path,
            {
                "版本": 1,
                "开局": [],
                "施工": [
                    {
                        "名": "供货机",
                        "位置": [20, 20],
                        "种类": ["制造", "粉碎机", "右"],
                    },
                    {"名": "邻件", "位置": pos, "种类": kind},
                    {"名": "电", "位置": [19, 17], "种类": ["供电桩"]},
                    *tail,
                ],
            },
        )
        result = folder / "sim.json"
        with result.open("wb") as f:
            subprocess.run([SIM, path, "--走", "0"], check=True, stdout=f)
        machine = next(r for r in read(result)["摆件"] if r["名"] == "供货机")
        ports = [p for p in machine["端口"] if p["出"]]
        assert sorted(p["格"] for p in ports) == [[22, 20], [22, 21], [22, 22]]
        connected = [p["格"] for p in ports if p["接通"]]
        assert connected == expected
        print(name, connected)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "work",
        type=Path,
        nargs="?",
        default=Path.home() / "zmd-work/runs/精确块-规矩代价/通道",
    )
    run(ap.parse_args().work)
