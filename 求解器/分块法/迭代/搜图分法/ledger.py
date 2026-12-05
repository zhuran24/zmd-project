"""从保存的原图、合同、叶证据及经复放的接受图生成逐张账本和报告数据。"""

from collections import Counter, defaultdict
from statistics import median
from settings import ROOT, read, output
from verify import accepted, first

REF = {24: (456, 432), 18: (324, 306), 44: (1332, 936)}


def dimensions(frame):
    return "×".join(map(str, frame[-2:]))


def cut_tree(meta, frame):
    cuts = {tuple(f): (a, t) for f, a, t in meta["切树"]}

    def fmt(f):
        node = cuts.get(tuple(f))
        if node is None:
            return "·"
        a, t = node
        left, right = f.copy(), f.copy()
        left[a + 2], right[a + 2], right[a] = t - f[a], f[a] + f[a + 2] - t, t
        return f"{'xy'[a]}{t-frame[a]}({fmt(left)},{fmt(right)})"

    return fmt(frame)


def rows():
    audits_file = ROOT / "复核/末轮动作.json"
    audits = read(audits_file) if audits_file.exists() else {}
    verified = {v["目录"]: v for v in read(ROOT / "复核/图册.json")}
    out = []
    for d in sorted((ROOT / "分法").iterdir()):
        name = d.name
        n = int(name.split("-")[0])
        m = read(d / "读图.json")
        p = read(d / "分法.json")
        orig = p["父"]["框"]
        src = read(ROOT / "原图" / m["来源"] / "结果.json")
        group = Counter(m["整组分类"].values())
        whole = sum(
            v
            for label, v in group.items()
            if label not in ("拆散", "整机数但有非净过界")
        )
        nonnet = group["整机数但有非净过界"]
        row = dict(
            编号=name,
            题=n,
            来源=m["来源"],
            种子=src["种子"],
            读自=orig,
            标准=m["标准"],
            切树=cut_tree(m, orig),
            块数=len(p["叶"]),
            原线被切=m["原线被切"],
            真实过缝=m["原线过缝"],
            补缝=m["归属补缝"],
            路过线=m["路过原线"],
            路过段=m["路过段"],
            压机=m["压机"],
            整组=whole,
            仅整机数=nonnet,
            其余拆散=len(p["叶"]) - whole - nonnet,
            手工=REF[n][0],
            不分块=REF[n][1],
        )
        root = ROOT / "重摆" / name
        if not (root / "结论.json").exists():
            out.append(dict(row, 状态="待重摆"))
            continue
        state = read(root / "结论.json")
        for stage in ("再对格", "补接", "变框改接"):
            repair = ROOT / stage / name
            if (repair / "结论.json").exists():
                state = read(repair / "结论.json")
                root = repair
        row.update(最后试框=state["框"], 增加=state["增加"])
        d0 = first(name)
        if not d0:
            fail = read(root / state["目录"] / "过程.json")
            blocks = fail.get("挡叶", [])
            q = read(root / state["目录"] / "提案.json")
            row.update(
                状态=state["结果"],
                挡叶={k: q["叶"][k] for k in blocks},
                证据目录=str((root / state["目录"]).relative_to(ROOT)),
            )
            out.append(row)
            continue
        origin = verified[str(d0.relative_to(ROOT))]
        row.update(
            首拼=origin["框"],
            首拼用地=origin["用地"],
            首拼目录=origin["目录"],
            首拼落盘时间=(d0 / "零步.json").stat().st_mtime,
        )
        hist = accepted(name)
        if not hist:
            out.append(dict(row, 状态="待缩框"))
            continue
        base = ROOT / name / "基本"
        stop = read(base / "停止.json") if (base / "停止.json").exists() else {}
        summary = (
            read(base / "末轮核账.json") if (base / "末轮核账.json").exists() else {}
        )
        last = hist[-1]
        final = verified[str((base / last["目录"]).relative_to(ROOT))]
        assert last["父框"] == final["框"]
        if summary.get("末框") != final["框"]:
            summary = {}
        w, h = final["框"][2:]
        row.update(
            状态="已拼",
            末框=final["框"],
            末面积=w * h,
            最后用地=final["用地"],
            末图目录=final["目录"],
            缩框次数=len(hist) - 1,
            直接缩法=summary.get("不同直接缩法"),
            已试=summary.get("已试"),
            证堵=summary.get("证堵"),
            停因=stop.get("原因", "进行中"),
        )
        audit = audits.get(name, {})
        if audit.get("末框") == final["框"]:
            row.update(
                等面积动作总数=audit["等面积动作总数"],
                等面积未试=len(audit["未试动作"]),
                后续缺刀=sum(len(v["未试缩法"]) for v in audit["调整后尚缺的缩法"]),
            )
        out.append(row)
    return out


def tables(data):
    out = []
    for n in (24, 18, 44):
        subset = [r for r in data if r["题"] == n]
        out += [
            f"### {n} 台",
            "",
            "|原框·种子|切法|块|断线／过缝＋补缝|路过线／段|压机|首拼（增地）|末框／面积|机身／带桥／桩格／空格|手工／不分块|停处|",
            "|---|---|---:|---:|---:|---:|---|---|---|---:|---|",
        ]
        for r in subset:
            orig = r["读自"]
            start = last = areas = "—"
            if "首拼" in r:
                w, h = r["首拼"][2:]
                start = f"{w}×{h}（{w*h-orig[2]*orig[3]:+d}）"
            if r["状态"] == "已拼":
                a = r["最后用地"]
                areas = "/".join(
                    str(a.get(k, 0)) for k in ("机身", "带桥", "桩", "空格")
                )
                last = f'{dimensions(r["末框"])}／{r["末面积"]}'
                why = f'直缩 {r["证堵"]}/{r["已试"]}/{r["直接缩法"]}'
                if "等面积动作总数" in r:
                    total = r["等面积动作总数"]
                    why += f'，调 {total-r["等面积未试"]}/{total}'
                    if r["后续缺刀"]:
                        why += f'，调整后缺{r["后续缺刀"]}刀'
                if r["停因"] == "墙钟预算到":
                    why += "，墙钟到"
                elif r["停因"] == "本次调整预算用完":
                    why += "，调整到上限"
            else:
                blockers = "、".join(
                    f'{k}({dimensions(q["框"])})' for k, q in r.get("挡叶", {}).items()
                )
                why = (
                    f'{dimensions(r["最后试框"])}，{r["状态"]} {blockers}'
                    if "最后试框" in r
                    else r["状态"]
                )
            out.append(
                f'|{dimensions(orig)}·{r["种子"]}|{r["标准"]}|{r["块数"]}|{r["原线被切"]}/{r["真实过缝"]}＋{r["补缝"]}|'
                f'{r["路过线"]}/{r["路过段"]}|{r["压机"]}|{start}|{last}|{areas}|{r["手工"]}/{r["不分块"]}|{why}|'
            )
        out.append("")
    out += [
        "### 原图松紧与缩框结果",
        "",
        "|题|原框／面积|分法数|拼成数|末图面积（从小到大）|中位数|",
        "|---|---|---:|---:|---|---:|",
    ]
    for n in (24, 18, 44):
        per = defaultdict(list)
        for r in data:
            if r["题"] == n:
                per[tuple(r["读自"][2:])].append(r)
        for (w, h), rs in sorted(per.items(), key=lambda z: z[0][0] * z[0][1]):
            aa = sorted(r["末面积"] for r in rs if "末面积" in r)
            out.append(
                f'|{n}|{w}×{h}／{w*h}|{len(rs)}|{len(aa)}|{", ".join(map(str,aa)) or "—"}|{median(aa) if aa else "—"}|'
            )
    out += [
        "",
        "最紧与最松原框再按同种子、同切法配对，只列两边都取得末图者。",
        "",
        "|题|种子·切法|紧框所得|松框所得|紧减松（格）|",
        "|---|---|---:|---:|---:|",
    ]
    for n in (24, 18, 44):
        cases = [r for r in data if r["题"] == n]
        sizes = sorted({tuple(r["读自"][2:]) for r in cases}, key=lambda f: f[0] * f[1])

        def by_seed(frame):
            return {
                (r["种子"], r["标准"]): r
                for r in cases
                if tuple(r["读自"][2:]) == frame and "末面积" in r
            }

        tight, loose = by_seed(sizes[0]), by_seed(sizes[-1])
        pairs = sorted(tight.keys() & loose.keys())
        if not pairs:
            out.append(f"|{n}|无可配对末图|—|—|—|")
        for pair in pairs:
            a, b = tight[pair]["末面积"], loose[pair]["末面积"]
            out.append(f"|{n}|{pair[0]}·{pair[1]}|{a}|{b}|{a-b:+d}|")
    out += [
        "",
        "### 叶的内容",
        "",
        "|题|叶计次|整组|整机数但有非净过界|其他拆散|",
        "|---|---:|---:|---:|---:|",
    ]
    for n in (24, 18, 44):
        values = [
            sum(r[k] for r in data if r["题"] == n)
            for k in ("块数", "整组", "仅整机数", "其余拆散")
        ]
        out.append("|" + "|".join(map(str, [n, *values])) + "|")
    out += [
        "",
        "### 切线与增地",
        "",
        "切线位置从原父框左、上数零。括号内先左后右或先上后下，点表示叶。按点出现顺序编号 L01、L02……。加地按试验顺序记录，坐标为当轮父框内的列或行。整组栏依次为整组、仅整机数、其余拆散。",
        "",
        "|原图和标准|切树|加地|整组栏|",
        "|---|---|---|---:|",
    ]
    for r in data:
        moves = " ".join(
            z["轴"] + str(z["原坐标"] - r["读自"][int(z["轴"] == "行")])
            for z in r.get("增加", [])
        )
        out.append(
            f'|{r["编号"]}|`{r["切树"]}`|{moves or "0"}|{r["整组"]}/{r["仅整机数"]}/{r["其余拆散"]}|'
        )
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    data = rows()
    output(ROOT / "复核/逐张账.json", data)
    (ROOT / "复核/报告表.md").write_text(tables(data))
