"""按面积递增扫描，输出每个有向宽高及零步验收见证。"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from itertools import groupby
from pathlib import Path
import subprocess

from config import HERE, external_work, output, problem_cases, read, SPECS, SIZES

RUNS = Path.home() / "zmd-work/runs"
DEFAULT = RUNS / "精确块-规矩代价"
HISTORY = RUNS / "精确块-形状扫描"
CASES = {n.split("-")[0]: p for n, p in problem_cases() if n.endswith("-2.0")}
MODES = {
    "基线": [],
    "甲": ["--direct"],
    "乙": ["--outside"],
    "甲乙": ["--direct", "--outside"],
}


def dimensions(p):
    machines = [(SIZES[SPECS[k]["机型"]], n) for k, n in p["规格"].items()]
    return sum(w * h * n for (w, h), n in machines), max(min(s) for s, _ in machines)


def run_one(p, work, seconds, flags):
    work = external_work(work)
    result = work / "exact.json"
    if result.exists():
        old = read(result)
        if (
            read(work / "problem.json") != p
            or old["时限秒"] != seconds
            or any(
                old[key] != (flag in flags)
                for flag, key in [
                    ("--direct", "机器顶线"),
                    ("--outside", "框外供电"),
                    ("--minimize", "最少占格"),
                ]
            )
        ):
            raise ValueError(f"缓存参数不同 {work.name}")
        return old
    output(work / "problem.json", p)
    with (work / "exact.log").open("w") as log:
        subprocess.run(
            [
                HERE / "求解",
                work / "problem.json",
                work,
                "--seconds",
                str(seconds),
                *flags,
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )
    return read(result)


def scan(
    family, mode, root, cap, seconds, jobs, reference=None, reuse=None, all_shapes=False
):
    seed = CASES[family]
    area, side = dimensions(seed)
    base = root / mode / family
    expected = (
        {(r["宽"], r["高"]): r["状态"] for r in read(reference)} if reference else {}
    )
    shapes = sorted(
        expected
        or (
            (w, h)
            for w in range(side, 71)
            for h in range(side, 71)
            if area <= w * h <= cap
        ),
        key=lambda z: (z[0] * z[1], z),
    )

    def one(shape):
        w, h = shape
        p = deepcopy(seed)
        p["框"] = [(70 - w) // 2, (70 - h) // 2, w, h]
        folder = base / f"{w}x{h}"
        if reuse:
            archived = reuse / family / f"{w}x{h}" / "exact.json"
            if archived.exists():
                r = read(archived)
                if (
                    r["状态"] in ("摆出", "证无解")
                    and read(archived.parent / "problem.json") == p
                ):
                    if r["状态"] == "摆出":
                        assert r["静态检查"]["通过"] and r["静态检查"]["模拟步数"] == 0
                    return {
                        "宽": w,
                        "高": h,
                        "面积": w * h,
                        "状态": r["状态"],
                        "来源": "全关已核对",
                    }
        busy = not ended()
        r = run_one(p, folder, seconds, MODES[mode])
        if r["状态"] == "超时" and (busy or (folder / "待复测").exists()):
            (folder / "待复测").touch()
            if ended():
                r = run_one(p, folder / "复测", seconds, MODES[mode])
        return {"宽": w, "高": h, "面积": w * h, "状态": r["状态"], "秒": r["求解秒"]}

    rows = []
    for _, group in groupby(shapes, key=lambda z: z[0] * z[1]):
        with ThreadPoolExecutor(jobs if ended() else 1) as pool:
            batch = list(pool.map(one, group))
        rows.extend(batch)
        output(base / "汇总.json", rows)
        if not (reference or all_shapes) and any(r["状态"] == "摆出" for r in batch):
            break
    if reference and any(expected[r["宽"], r["高"]] != r["状态"] for r in rows):
        raise RuntimeError("与主持人逐题状态不符")
    return rows


def ended():
    return not HISTORY.exists() or (HISTORY / "炼钢2-汇总.json").exists()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("family", choices=["植物1", "植物2", "炼钢1", "炼钢2"])
    ap.add_argument("mode", choices=MODES)
    ap.add_argument("--root", type=Path, default=DEFAULT)
    ap.add_argument("--cap", type=int, help="面积上限（格）")
    ap.add_argument("--seconds", type=int)
    ap.add_argument("--jobs", type=int, choices=[1, 2, 3], default=3)
    ap.add_argument("--reference", type=Path, help="重跑所列全部宽高，逐题对照状态")
    ap.add_argument("--reuse-baseline", type=Path, help="已核对基线的逐题目录")
    ap.add_argument("--all", action="store_true", help="扫完面积上限内的全部有向宽高")
    ap.add_argument("--minimize", action="store_true", help="逐个优化并列最小见证框")
    ap.add_argument(
        "--loose", action="store_true", help="只做本族约两倍机身的宽松框占格参照"
    )
    a = ap.parse_args()
    if (a.cap is not None and a.cap <= 0) or (a.seconds is not None and a.seconds <= 0):
        ap.error("面积上限和时限必须为正数")
    if a.reuse_baseline and a.mode != "基线":
        ap.error("只能引用基线")

    area, _ = dimensions(CASES[a.family])
    seconds = a.seconds or (120 if a.family.endswith("1") else 300)
    if a.loose:
        if a.mode != "甲乙" or a.cap or a.reference or a.all or a.reuse_baseline:
            ap.error("宽松参照使用甲乙，并直接取两倍框")
        seed = CASES[a.family]
        archived = RUNS / "精确块" / (a.family + "-2.0")
        flags = [*MODES[a.mode], "--minimize"]
        if (archived / "problem.json").exists() and read(
            archived / "problem.json"
        ) == seed:
            for name in ("exact.json", "search.json"):
                path = archived / name
                if path.exists() and read(path)["状态"] in ("摆出", "摆通"):
                    flags.extend(["--hint", str(path)])
                    break
        r = run_one(seed, a.root / "宽松" / a.family, seconds, flags)
        print(
            a.family,
            "宽松",
            r["状态"],
            "附加占格下界",
            r.get("附加占格下界"),
            "总占格上界",
            r.get("占格上界"),
        )
        raise SystemExit
    rows = scan(
        a.family,
        a.mode,
        external_work(a.root),
        a.cap or (area * 135 // 100 if a.family == "炼钢2" else 2 * area),
        seconds,
        a.jobs,
        a.reference,
        a.reuse_baseline,
        a.all,
    )

    print(a.family, a.mode, dict(Counter(row["状态"] for row in rows)))
    wins = [r for r in rows if r["状态"] == "摆出"]
    if wins:
        target = min(r["面积"] for r in wins)
        print(
            "最小摆出",
            target,
            [(r["宽"], r["高"]) for r in wins if r["面积"] == target],
        )
    else:
        target = max((r["面积"] for r in rows), default=0)
    print(
        "至该面积未判定",
        [
            (r["宽"], r["高"])
            for r in rows
            if r["面积"] <= target and r["状态"] == "超时"
        ],
    )

    if a.minimize:
        for row in wins:
            if row["面积"] != target:
                continue
            part = Path(a.family) / f"{row['宽']}x{row['高']}"
            base = (a.reuse_baseline if row.get("来源") else a.root / a.mode) / part
            if (base / "复测/exact.json").exists():
                base = base / "复测"
            r = run_one(
                read(base / "problem.json"),
                a.root / "最少" / a.mode / part,
                seconds,
                [*MODES[a.mode], "--minimize", "--hint", str(base / "exact.json")],
            )
            print(
                part.name,
                r["状态"],
                "附加占格下界",
                r.get("附加占格下界"),
                "总占格上界",
                r.get("占格上界"),
            )
