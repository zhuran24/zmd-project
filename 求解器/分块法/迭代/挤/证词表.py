"""把终局逐刀证词翻译为可读的原合同；保留尺寸、设施、边段与假定格位。"""

import argparse
from collections import Counter, defaultdict
from leaf import RUN, output, read
from contracts import external_work, key
from 账表 import DIMS, NAMES, lanes, options, rows


def showpins(sig):
    by = defaultdict(list)
    for side, io, it, rate, t in sig:
        by[side, io, it, rate].append(t)
    return (
        "，".join(
            f"{s}{io}{it}（{rate}/20）在 " + ",".join(map(str, sorted(ts)))
            for (s, io, it, rate), ts in sorted(by.items())
        )
        or "任意格位"
    )


def walls(q):
    return (
        "，".join(
            f"{r['边']}墙 {r['矿']}，相对起点 {r['起']}，{r['数']} 口"
            for r in q.get("墙口", [])
        )
        or ""
    )


def compile_cuts(root):
    lines = [
        "# 终局直接缩线的证词",
        "",
        "范围是一刀删除后生成的具体父分法。同一合同平移可复用，贴基地边类别、左墙矿口和丁字公边的邻居段保持不变。每种填法先列叶的定边结论，再列确实证否的格组。格组只指定表列出的肯定格位，其余格位自由。速率以每 tick 的二十分之一计。",
        "",
    ]
    summary = {}
    for n in NAMES:
        base = root / n / "基本"
        hist = rows(base / "接受.jsonl")
        if not hist:
            continue
        last = hist[-1]
        diag = root / n / "终局诊断" / last["目录"] / "逐刀.json"
        if not diag.exists():
            continue
        terminals = read(diag)
        attempted = {z["目录"]: z for z in rows(base / "尝试.jsonl")}
        proofset = {}
        modes = Counter()
        rootresults = Counter()
        minimum = (
            read(diag.parent / "最小框.json")
            if (diag.parent / "最小框.json").exists()
            else {}
        )
        lines += [f'## {n} · {DIMS(last["父框"])}', ""]
        for z in terminals:
            row = attempted[z["试验"]]
            d = base / row["目录"]
            flows = read(d / "提案.json")
            mode = z["归因"]
            strong = None
            # A joint local-power proof on the identical geometry also quantifies over every common slot.
            for branch in ("直边联合", "跨桩联合"):
                jd = root / n / branch / last["目录"]
                for jr in rows(jd / "尝试.jsonl"):
                    if jr.get("对格") != "联合选格" or jr["结果"] != "联合合同证无解":
                        continue
                    geom = read(jd / jr["目录"] / "提案.json")
                    if geom == flows:
                        strong = (branch, jr["证据"])
                        break
                if strong:
                    break
            rkind = (
                "纯运输截面证无解"
                if z.get("截面证词")
                else (
                    "定边证无解"
                    if z.get("证据")
                    else (
                        "接口全域证无解"
                        if row["结果"] == "公共边格组证无解" or strong
                        else "只有特定格位证词" if z.get("定格证词") else "只有未判"
                    )
                )
            )
            rootresults[rkind] += 1
            lines += [
                f"### {z['动作']} → {DIMS(z['框'])}",
                "",
                f"现场 `{row['目录']}`。{mode}。父分法结论为{rkind}。"
                + (f" {strong[0]}的同几何补证在 `{strong[1]}`。" if strong else ""),
                "",
            ]
            if z.get("截面证词"):
                for c in z["截面证词"]:
                    lines.append(
                        f"{c['叶']} 的{c['方向']}截面在相对格 {c['截在相对格之间']} 之间，需要 "
                        + "、".join(
                            f"{it} {num} 路" for it, num in c["至少通过"].items()
                        )
                        + f"，合计 {c['合计']} 路，截面只有 {c['截面格边数']} 个单位边。全放格的边段模型为 {c['独立CP']}。"
                    )
                lines.append("")
            pool = []
            if z.get("证据"):
                pool = [(z["挡叶"], z["证据"], None)]
            else:
                pool = [
                    (v["挡叶"], v["证据"], v.get("回话"))
                    for v in row.get("对格", [])
                    if v["结果"] == "证无解" and v.get("证据")
                ]
            if not pool:
                lines += ["本次没有可抄作叶禁令的否证。", ""]
                continue
            sections = defaultdict(list)
            localsigs = set()
            for k, ref, core in pool:
                q = read(root / ref / "题目.json")
                ctx = read(root / ref / "条件.json")
                pins = (
                    core
                    if core is not None
                    else [
                        [v["边"], v["向"], v["货"], v["速"], v["格"]]
                        for v in q["过界带"]
                        if "格" in v
                    ]
                )
                source = canonical(ctx, pins)
                if source in localsigs:
                    continue
                localsigs.add(source)
                keys = proofset.setdefault(
                    source, dict(归因=set(), 最小框=False, 叶=set(), 纯借道=False)
                )
                keys["归因"].add(mode)
                keys["叶"].add(k)
                keys["纯借道"] |= not q["规格"] and bool(q["过界带"])
                keys["最小框"] |= minimum.get(k, {}).get("结论") == "现框已证面积最小"
                bounds = "，".join(
                    f"{s}{io}{it} [{lo},{hi}]={num}"
                    for s, io, it, lo, hi, num in ctx["分段"]
                )
                border = "".join(
                    side
                    for side, flag in zip(("左", "上", "右", "下"), ctx["题"]["基地边"])
                    if flag
                )
                desc = f"{k}，{DIMS(q['框'])}，{options(q)}。{lanes(q)}。"
                if walls(q):
                    desc += walls(q) + "。"
                if border:
                    desc += "贴基地" + border + "边。"
                if bounds:
                    desc += "逐段线数 " + bounds + "。"
                sections[desc].append((pins, ref))
            for desc, examples in sections.items():
                lines += [
                    desc,
                    "",
                    "|序号|足以证无解的格位|证据目录（叶缓存内）|",
                    "|---:|---|---|",
                ]
                for i, (pins, ref) in enumerate(examples, 1):
                    lines.append(
                        f"|{i}|{showpins(pins)}|`{'/'.join(ref.split('/')[1:])}`|"
                    )
                lines.append("")
            modes[mode] += len(localsigs)
        summary[n] = dict(
            逐刀结论=dict(rootresults),
            按刀证词数=dict(modes),
            不同证词=len(proofset),
            原叶已证最小=sum(v["最小框"] for v in proofset.values()),
            全为路过=sum(v["纯借道"] for v in proofset.values()),
            归因按不同证词=dict(
                Counter("/".join(sorted(v["归因"])) for v in proofset.values())
            ),
        )
    out = root / "交付"
    out.mkdir(exist_ok=True)
    (out / "终局证词.md").write_text("\n".join(lines))
    output(out / "证词统计.json", summary)


def canonical(ctx, pins):
    shape = dict(ctx["题"])
    shape["过界带"] = [
        {k: v for k, v in r.items() if k != "格"} for r in shape["过界带"]
    ]
    shape["过界带"].sort(key=lambda r: (r["边"], r["向"], r["货"], r["速"]))
    return key([dict(ctx, 题=shape), sorted(pins)])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=external_work, default=RUN)
    compile_cuts(ap.parse_args().root)
