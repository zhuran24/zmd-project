"""在已经落盘的封口施工上直接调用正式零步，逐张核对时限内计入的起点、接受图和终图。"""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import subprocess
from grouping import HERE, NAMES, read, output, key
from contracts import cases, external_work, normalized, area_account
from measure import rows, trace_whole
from joint_power import physical
from fit import good_segments
from geometry import tree_for
from plans import cuts


def cut_coverage(folder, ledger):
    base = folder / "基本"
    last = rows(base / "接受.jsonl")[-1]
    p = read(base / last["目录"] / "分法.json")
    w, h = p["父"]["框"][2:]
    assumed = (
        ledger.get("末图机身", {}).get("逐刀", [])
        if ledger["末次"]["框"] == p["父"]["框"]
        else []
    )
    body = {v["一刀"] for v in assumed if v["已证挡叶"]}
    trial = {key(q): label for label, q in cuts(p)}
    hits = defaultdict(list)
    for r in rows(base / "尝试.jsonl"):
        if r["宽高"] not in ([w - 1, h], [w, h - 1]):
            continue
        token = key(read(base / r["目录"] / "提案.json"))
        if token in trial:
            hits[token].append([r["目录"], r["结果"]])
    out = [
        dict(动作=label, 裸机身已证挡=label in body, 相同提案各次=hits[token])
        for token, label in trial.items()
    ]
    output(
        folder / "末刀覆盖.json",
        dict(来源=last["目录"], 框=p["父"]["框"], 逐直接刀=out),
    )
    return [v["动作"] for v in out if not v["裸机身已证挡"] and not v["相同提案各次"]]


def replay(root, batches):
    binary = HERE.parents[3] / "规则模拟器/target/release/endfield-sim"
    result = []
    unchecked = {}
    catalog = dict(cases())
    for b in batches:
        for folder in sorted((root / b).glob("*")):
            report = folder / "实测总账.json"
            if not report.exists():
                continue
            data = read(report)
            if not data["首次"]:
                continue
            unchecked[str(folder.relative_to(root))] = cut_coverage(folder, data)
            limit = read(folder / "分组.json")["叶上限"]
            n = int(folder.name[:-1])
            original = catalog[NAMES[n]]
            stages = [folder / data["首次"]["目录"]] + [
                folder / "基本" / r["目录"] for r in rows(folder / "基本/接受.jsonl")
            ]
            stages.append(folder / data["末次"]["目录"])
            for d in dict.fromkeys(stages):
                laid = read(d / "封口.json")
                doc = read(d / "施工.json")
                assert (
                    laid["施工"][: len(doc["施工"])] == doc["施工"]
                    and laid["开局"] == doc["开局"]
                )
                proc = subprocess.run(
                    [binary, d / "封口.json", "--走", "0"],
                    capture_output=True,
                    timeout=120,
                )
                if proc.returncode:
                    raise RuntimeError(
                        f"{d.name} 正式零步退出 {proc.returncode} {proc.stderr.decode()}"
                    )
                assert json.loads(proc.stdout) == read(d / "零步.json")
                p = read(d / "分法.json")
                ss = read(d / "叶见证.json")
                assert normalized(p["父"]) == normalized(
                    dict(original, 框=p["父"]["框"])
                )
                assert all(sum(q["规格"].values()) <= limit for q in p["叶"].values())
                assert tree_for(p["叶"]) is not None
                assert all(good_segments(p, k, s) for k, s in ss.items())
                types = Counter(
                    v["名"].rsplit("/", 1)[-1].split("@")[0].split(".")[0]
                    for v in doc["施工"]
                    if v["种类"][0] == "制造"
                )
                assert types == Counter(original["规格"]) and sum(types.values()) == n
                phys = physical(d, p, ss, True)
                tr = trace_whole(p, ss)
                if n == 44:
                    assert p["父"]["框"][:2] == [0, 0] and p["父"]["框"][3] == 36
                    assert sum(u["种类"][0] == "仓库取货口" for u in doc["施工"]) == 12
                    stock = [u for u in doc["开局"] if u[0] == "放货"]
                    assert len(stock) == 4 and all(
                        u[2:] == ["砂叶种子", 40] for u in stock
                    )
                acc = area_account(p["父"], doc)
                assert (
                    sum(acc[k] for k in ("机身", "固定及预留", "带桥", "桩", "空格"))
                    == acc["框面积"]
                )
                result.append(
                    dict(
                        批=b,
                        题=folder.name,
                        阶段=str(d.relative_to(folder)),
                        框=p["父"]["框"],
                        净施工SHA256=sha256((d / "施工.json").read_bytes()).hexdigest(),
                        封口SHA256=sha256((d / "封口.json").read_bytes()).hexdigest(),
                        实物规格=dict(types),
                        叶上限=limit,
                        最多机数=max(sum(q["规格"].values()) for q in p["叶"].values()),
                        逐路核对段=phys["逐路核对段"],
                        孤立运输环数=len(tr["孤立运输环"]),
                        占格=acc,
                    )
                )
    out = dict(
        正式程序SHA256=sha256(binary.read_bytes()).hexdigest(),
        逐张=result,
        未问又无裸机身否证的直接刀=unchecked,
        通过图数=len(result),
    )
    output(root / "全批根复放核对.json", out)
    return out


if __name__ == "__main__":
    from matrix import BATCHES

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=external_work)
    ap.add_argument("--batches", nargs="+", default=BATCHES)
    a = ap.parse_args()
    print("完全复放一致", replay(a.root, a.batches)["通过图数"])
