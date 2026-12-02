"""Replay four contract cases, physical fixtures, and isolated single-thread timings."""

import copy, json, os, hashlib, subprocess, tempfile, time
from pathlib import Path
from common import *
from problem import validate
from solve import phase, DIRECT, TIMEOUT


def check(value, message):
    if not value:
        raise RuntimeError(message)


def command(*args):
    return subprocess.run([str(a) for a in args], check=True, capture_output=True, text=True).stdout


def replay(p, v, scratch, fixed):
    pins = v["实际格位"]
    audit = v["静态检查"]
    doc = v["施工清单"]
    frame = rect_cells(p["框"])
    check(
        audit["通过"]
        and audit["模拟步数"] == 0
        and len(pins) == audit["封到试箱路数"] == len(p["过界带"]),
        "静态检查/封口数不符",
    )
    for i, (r, pin) in enumerate(zip(p["过界带"], pins, strict=True)):
        check(
            i == pin["线"] and all(r[k] == pin[k] for k in ("边", "货", "向", "速")),
            "过界带合同不符",
        )
        check(edge(p["框"], r["边"], pin["格"]) == tuple(pin["位置"]), "过界格坐标不符")
        if fixed and "格" in r:
            check(r["格"] == pin["格"], "固定口移动")
    sealed = {**doc, "施工": doc["施工"] + audit["临时施工"]}
    path = scratch / "replay.json"
    write(path, sealed)
    data = json.loads(command(SIM, path, "--走", "0"))
    check(data["版本"] == 1 and len(data["摆件"]) == audit["正式摆件总数"], "重放图面缺行")
    count = 0
    for j, u in enumerate(data["摆件"]):
        occ = rect_cells(u["矩形"])
        if j < len(doc["施工"]):
            check(occ <= frame and u["有电"] is not False, "块内几何或电力失败")
            if u["种类"] in {s["机型"] for s in SPECS.values()}:
                count += 1
        else:
            check(not occ & frame, "封口占块")
    check(count == sum(p["规格"].values()), "制造设备数不符")
    return {
        "制造台数": count,
        "完整线路数": audit["完整线路数"],
        "有电设备数": audit["有电设备数"],
        "过界带数": len(pins),
        "封口后正式摆件数": len(data["摆件"]),
        "独立零步重放": True,
    }


def main():
    ex = ROOT / "例题"
    tests = ROOT / "测试"
    out = Path(os.environ["LOWER_RUN_DIR"]) / "验收"
    reference = Path(os.environ["LOWER_REFERENCE_DIR"])
    src = reference / "电池线/清单.json"
    if not src.is_file():
        src = reference / "电池线/最佳方案/清单.json"
    result = {"通过": False, "四题": [], "补充": [], "24台测量": []}
    with tempfile.TemporaryDirectory(dir=os.environ["LOWER_RUN_DIR"]) as scratch:
        scratch = Path(scratch)
        cut = scratch / "电池线切块-题目.json"
        small_file = scratch / "缩框-题目.json"
        blocked_file = scratch / "堵口-题目.json"
        command(ROOT / "切块", src, 30, 0, 35, 11, cut, "--reserve", 45, 5)
        orig = read(cut)
        small = copy.deepcopy(orig)
        small["框"][2:] = [7, 7]
        output(small_file, small)
        blocked = copy.deepcopy(orig)
        blocked["过界带"][0]["格"] = 15
        output(blocked_file, blocked)

        def case(name, file, status, seed=17):
            path = out / (name + ".json")
            p = read(file)
            cmd = command(ROOT / "摆块", file, path, "--seconds", 10, "--seed", seed)
            r = read(path)
            check(json.loads(cmd)["状态"] == r["状态"] == status, f'{name} 状态 {r["状态"]}')
            row = {k: r[k] for k in ("状态", "阶段", "总秒", "尝试次数")}
            row["题"] = name
            if status in ("口位割", "摆通"):
                v = r.get("放口见证", r)
                row.update(replay(p, v, scratch, status == "摆通"))
                row["实际格位"] = [t["格"] for t in v["实际格位"]]
            return r, row

        r, row = case("电池切块", cut, "摆通")
        result["四题"].append(row)
        r, row = case("缩框", small_file, "宽割")
        check(
            r["判定"] == DIRECT
            and r["阶段"][-1]["证据"]["机身面积"] == 75
            and r["割"]["宽至多"] == 7,
            "面积割证据",
        )
        result["四题"].append(row)
        r, row = case("堵口", blocked_file, "口位割")
        check(
            r["割"]["精确题目"] == blocked
            and r["实际格位"][0]["格"] != 15
            and r["阶段"][0]["判定"] == DIRECT,
            "堵口割证据",
        )
        result["四题"].append(row)
        r, row = case("半载", ex / "半载研磨.json", "摆通")
        check(sorted(v["速"] for v in r["线路"]) == [10, 10, 20], "半载逐线负荷")
        result["四题"].append(row)
        for name, file, kind, n, seed in [
            ("半圈分流", tests / "半圈砂叶.json", "分流器", 1, 17),
            ("半圈双口", tests / "半圈砂叶.json", "分流器", 0, 18),
            ("汇流", tests / "汇流.json", "汇流器", 1, 17),
            ("设施", ex / "设施.json", "协议储存箱", 1, 17),
        ]:
            r, row = case(name, file, "摆通", seed)
            check(sum(u["种类"][0] == kind for u in r["施工清单"]["施工"]) == n, "设施计数 " + name)
            if name == "设施":
                check(
                    {"协议核心", "仓库取货口"} <= {u["种类"][0] for u in r["施工清单"]["施工"]},
                    "核心/墙口缺失",
                )
                check(
                    any(v["货"] == "高容谷地电池" and v["到"].endswith("/核心") for v in r["线路"]),
                    "核心没有收成品",
                )
            result["补充"].append(row)
        r, row = case("核心引矿", tests / "核心引矿.json", "核心引矿割")
        check(
            r["判定"] == DIRECT and r["割"]["各朝向证据"][0]["瓶颈"][0]["容量上界20"] == 40,
            "核心割容量",
        )
        result["补充"].append(row)
        r, row = case("密排封口", tests / "密排封口.json", "摆通")
        check(r["静态检查"]["封到试箱路数"] == 8, "密排逐口封箱")
        result["补充"].append(row)
        from cutter import Factory

        battery_box = Factory(src).cut([27, 32, 3, 3])
        check(
            sorted(r["速"] for r in battery_box["成品箱"][0]["收货"]) == [4, 8],
            "旧线合流后物理路数",
        )
        capsule_file = reference / "胶囊线/清单.json"
        if not capsule_file.is_file():
            capsule_file = reference / "胶囊线/最佳/清单.json"
        capsule = Factory(capsule_file).cut([49, 65, 3, 3])
        check(capsule["规格"] == {"炼蓝铁块": 1} and len(capsule["过界带"]) == 2, "旧胶囊线切题")
        result["切块附测"] = {"旧电池箱": battery_box, "旧胶囊线精炼炉": capsule}
        command(ROOT / "摆块", tests / "24台.json", out / "限时宽割.json", "--seconds", 0.002)
        miss = read(out / "限时宽割.json")
        check(
            miss["状态"] == "宽割" and miss["判定"] == TIMEOUT and len(miss["阶段"]) == 2,
            "双阶段共享时限",
        )
        result["补充"].append(
            {"题": "极短时限", "状态": miss["状态"], "判定": miss["判定"], "阶段": miss["阶段"]}
        )
        result["环境"] = {
            k: os.environ[k]
            for k in ["LOWER_BUILD_DIR", "LOWER_RUN_DIR", "LOWER_CATALOG", "ENDFIELD_SIM"]
        }
        for key, path in [
            ("搜索器", Path(os.environ["LOWER_BUILD_DIR"]) / "bin/router"),
            ("模拟器", SIM),
        ]:
            result["环境"][key + " SHA256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        problem = read(tests / "24台.json")
        validate(problem)
        # Both independent cold-start modes receive the same per-phase budget.
        for free in (False, True):
            passed = []
            for seed in (17, 31, 53):
                with tempfile.TemporaryDirectory(
                    dir=Path(os.environ["LOWER_RUN_DIR"]) / "search"
                ) as search:
                    tag = ("放口" if free else "定口") + str(seed)
                    t = phase(
                        problem,
                        free,
                        time.monotonic() + 15,
                        seed,
                        scratch / tag,
                        Path(search) / tag,
                    )
                v = t.pop("见证", None)
                if v:
                    t["核对"] = replay(problem, v, scratch, not free)
                    if not passed:
                        output(
                            out / ("24台-" + t["阶段"] + ".json"),
                            {
                                "状态": "摆通",
                                **v,
                                "阶段": [t],
                                "时限秒": 15,
                                "总秒": t["秒"],
                                "尝试次数": t["尝试次数"],
                                "种子": seed,
                            },
                        )
                    passed.append(t["秒"])
                row = {**t, "种子": seed, "时限秒": 15}
                result["24台测量"].append(row)
                print(
                    json.dumps(
                        {k: row[k] for k in ("阶段", "种子", "成功", "秒", "尝试次数")},
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
        result["通过"] = True
        output(out / "验收汇总.json", result)
        print(
            json.dumps(
                {
                    "通过": True,
                    "四题": [r["状态"] for r in result["四题"]],
                    "24台成功数": sum(r["成功"] for r in result["24台测量"]),
                },
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
