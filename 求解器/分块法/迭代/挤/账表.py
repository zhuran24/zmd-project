"""从不可改写的逐次回话和零步图面生成报告的逐轮表，默认落在运行根的交付目录。"""

import argparse
import json
from collections import Counter, defaultdict
from leaf import RUN, output, read
from contracts import external_work

NAMES = ("整线横排", "前后工段", "工序纵列", "18台", "44台")
DIMS = lambda s: "×".join(str(v) for v in s[-2:])


def rows(f):
    return [json.loads(s) for s in f.read_text().splitlines()] if f.exists() else []


def mini(d):
    v = Counter(d)
    return "、".join(f"{k} {n}" for k, n in v.items() if n) or "0"


def tab(s):
    return str(s).replace("|", "／").replace("\n", " ")


def rel(p):
    return "/".join(p.split("/")[1:]) if p.startswith("叶缓存/") else p


def mark(e):
    return (
        "/".join(s[:8] for s in e.split("/")[1:])
        if e and e.startswith("叶缓存/")
        else e or "—"
    )


def area(v):
    return v["框面积"]


def options(q):
    return "、".join(f"{k}×{n}" for k, n in q["规格"].items()) or "纯运输"


def lanes(q):
    c = Counter((r["边"], r["向"], r["货"]) for r in q["过界带"])
    return (
        "、".join(f"{s}{io}{it}×{n}" for (s, io, it), n in sorted(c.items()))
        or "无边线"
    )


def reuse(d):
    counts = Counter()
    unique = set()
    hard = set()
    for f in sorted(d.rglob("*叶调用.jsonl")):
        for r in rows(f):
            if "复用" not in r:
                continue
            counts["调用"] += 1
            if r["结果"] == "没结论":
                counts["叶调用未判"] += 1
            unique.add(r["题号"])
            if r["结果"] == "证无解":
                hard.add(r["题号"])
            if r["复用"]:
                counts["复用"] += 1
                counts["由较严实物得到放格见证"] += bool(r.get("依据较严正例"))
                counts[r["结果"]] += 1
                if r.get("下界") is not None and r.get("下界") == r.get("上界"):
                    counts["带最优证"] += 1
                # The original result's frame is also recorded on every cache entry.
                src = next((p for p in f.parents if (p / "叶缓存").is_dir()), None)
                if src is not None:
                    old = read(src / r["记录"] / "结果.json")["框"]
                    if old[:2] != r["框"][:2]:
                        counts["异地平移"] += 1
    return dict(counts, 不同键=len(unique), 不同否证题=len(hard))


def strict_states(root, n):
    base = root / n / "基本"
    origin = rows(base / "接受.jsonl")
    replay = rows(root / n / "严格重放/接受.jsonl")
    sens = []
    for r in origin:
        d = base / r["目录"]
        cert = [a for a in replay if a["轮"] == r["轮"]]
        if cert:
            v = cert[0]
        elif (d / "加时最优/用地.json").exists():
            v = read(d / "加时最优/用地.json")
        else:
            v = r
        gaps = {k: b for k, b in v["附加占格界"].items() if b[0] != b[1]}
        sens.append(
            dict(
                轮=r["轮"],
                动作=r["动作"],
                框=r["父框"],
                读数=v["占格"],
                最优=not gaps,
                独立顺序重放=bool(cert),
                区间=gaps,
                现场=r["占格"],
                原未证齐=sum(lo != hi for lo, hi in r["附加占格界"].values()),
                分叶空格={k: q["空格"] for k, q in v["分叶"].items()},
                目录=r["目录"],
            )
        )
    return sens


def controls(root, n, stage):
    d = root / n
    localarea = stage["读数"]["框面积"]
    orig = stage["目录"]
    result = {}
    for key, modes in [
        ("跨块供电", ("跨桩", "跨桩联合", "跨桩调整")),
        ("合并一对", ("并块", "并块联合", "并块冷搜", "并块回接", "大叶定口")),
        ("阶梯分界", ("阶梯边", "曲边联合", "曲边复分")),
    ]:
        history = []
        logs = []
        runs = []
        for mode in modes:
            branch = d / mode
            if mode not in ("跨桩", "并块", "阶梯边"):
                branch = branch / orig
            if not branch.exists():
                continue
            # Earlier pilot controls have their own starting picture and are not pooled.
            if (
                mode == "阶梯边"
                and (branch / "起图.json").exists()
                and read(branch / "起图.json").get("基本末图") != orig
            ):
                continue
            track = rows(branch / "接受.jsonl")
            if mode in ("跨桩", "并块") and (
                not track
                or (
                    track[0].get("占格", {}).get("框面积") != localarea
                    or read(branch / "接受-00/分法.json")
                    != read(d / "基本" / orig / "分法.json")
                )
            ):
                continue
            tries = rows(branch / "尝试.jsonl")
            if not tries:
                continue
            logs.extend(tries)
            runs.append(str(branch.relative_to(d)))
            for r in track:
                if r.get("动作") == "基本分支末图":
                    continue
                history.append((r["占格"]["框面积"], r, branch))
        if key == "阶梯分界":
            for branch in sorted((d / "整界曲边" / orig).glob("*")):
                tries = rows(branch / "尝试.jsonl")
                if tries:
                    logs.extend(tries)
                    runs.append(str(branch.relative_to(d)))
                    for r in rows(branch / "接受.jsonl"):
                        history.append((r["占格"]["框面积"], r, branch))
        best = min(history, key=lambda x: x[0]) if history else None
        result[key] = dict(
            面积=best[0] if best else localarea if logs else None,
            节省=localarea - best[0] if best else 0 if logs else None,
            尝试=len(logs),
            现场结果=dict(Counter(x.get("结果", "未报") for x in logs)),
            分支=runs,
            接受=len(history),
            最好图=str((best[2] / best[1]["目录"]).relative_to(root)) if best else None,
            末次=best[1] if best else None,
        )
    return result


def individual(root, n, search, out):
    base = root / n / "基本"
    attempts = rows(base / "尝试.jsonl")
    attempts.extend(read(f) for f in base.glob("试验-*/中断.json"))
    attempts.sort(key=lambda x: int(x["目录"].split("-")[-1]))
    states = strict_states(root, n)
    last = states[-1]
    stage = last["目录"]
    diagdir = root / n / "终局诊断" / stage
    diag = read(diagdir / "逐刀.json") if (diagdir / "逐刀.json").exists() else []
    boxes = read(diagdir / "最小框.json") if (diagdir / "最小框.json").exists() else {}
    comp = controls(root, n, last)
    cache = reuse(base)
    head = [
        f"# {n}逐轮账",
        "",
        "每行的机身、带桥、桩、墙口和空格都按物理格计，一根桩占四格。缩线区间是父框内从零开始的闭区间，穿过同一组叶的连续格合成一种缩法。见证目录相对运行根。",
        "",
        "|轮|被接受的更新|父框|面积|机身|带桥|桩格|墙口|空格|分叶空格|最少占格|",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for r in states:
        a = r["读数"]
        complete = "全叶已证" if r["最优"] else "未闭合 " + str(r["区间"])
        head.append(
            f"|{r['轮']}|{r['动作']}|{DIMS(r['框'])}|{area(a)}|{a['机身']}|{a['带桥']}|{a['桩']}|{a['固定及预留']}|{a['空格']}|"
            + "、".join(f"{k}={v}" for k, v in r["分叶空格"].items())
            + f"|{complete}|"
        )
    stop = read(base / "停止.json")
    head += [
        "",
        f"基本续跑停止于“{stop['原因']}”。"
        + (
            f"整组和公边补测记录为“{stop['混合移组与合挪公边']}”。"
            if "混合移组与合挪公边" in stop
            else ""
        ),
    ]
    incom = [r for r in states if r["原未证齐"]]
    head += [
        "",
        "接受图的首轮读数和加时证明分别保留。"
        + (
            "现场尚有占格区间的轮为 "
            + "、".join(
                f"{r['轮']}（{r['原未证齐']} 叶，现场空 {r['现场']['空格']}）"
                for r in incom
            )
            + "。"
            if incom
            else "现场各轮均已证到最优。"
        )
        + f"严格顺序重放完成 {sum(r['独立顺序重放'] for r in states)}/{len(states)} 轮。清单见 `{n}/基本/接受-编号/` 和 `{n}/严格重放/接受-编号/`。",
        "",
        "## 终局的每种直接缩法",
        "",
        "|缩法与试框|证词所及|叶合同和直接结果|放宽复验|现场记录|",
        "|---|---|---|---|---|",
    ]
    for z in diag:
        k = z.get("挡叶")
        if z.get("证据"):
            q = read(root / z["证据"] / "题目.json")
            leaf = f"{k}，{DIMS(q['框'])}，{options(q)}。{lanes(q)}"
        else:
            cc = Counter()
            note = read(base / z["试验"] / "过程.json")
            speaker = {v.get("证据"): v.get("挡叶", "") for v in note.get("对格", [])}
            for f in z.get("定格证词", []):
                q = read(root / f / "题目.json")
                cc[f"{speaker.get(f,'')} {DIMS(q['框'])} {options(q)}"] += 1
            leaf = (
                "、".join(f"{a}（{b}句）" for a, b in cc.items())
                or "该轮无可复用的否证"
            )
        details = []
        if "裸机身" in z:
            details.append("裸机身 " + z["裸机身"])
        if z.get("必经"):
            details.append("必经 " + mini(z["必经"]))
        if "免桩" in z:
            details.append("免桩 " + z["免桩"]["CP"])
        if z.get("去借道"):
            details.append("去借道 " + mini(Counter(a["去路过"] for a in z["去借道"])))
        if k in boxes:
            details.append(
                boxes[k]["结论"]
                + (" " + DIMS(boxes[k]["较小见证"]) if boxes[k]["较小见证"] else "")
            )
        if z.get("截面证词"):
            cc = z["截面证词"][0]
            details.append(
                f"必须过 {cc['合计']} 路，截面只有 {cc['截面格边数']} 条格边"
            )
        if z.get("格组数"):
            details.append(f"整组穷尽 {z['格组数']} 组")
        head.append(
            "|"
            + "|".join(
                map(
                    tab,
                    [
                        z["动作"] + " → " + DIMS(z["框"]),
                        z["归因"],
                        leaf,
                        "，".join(details) or z["结果"],
                        z["试验"],
                    ],
                )
            )
            + "|"
        )
    head += [
        "",
        "完整的固定格位、边段和叶缓存地址见[终局证词](终局证词.md)。局部免桩复验允许机器无条件有电。去借道复验只移去从逐货收支能证明一定路过的进出配对。原叶是否已到最小面积，另在同墙面类别、相同边线数下枚举更小的有向长方形。其余形状的证词只管表中这一刀。",
        "",
        "## 放开一条规矩",
        "",
        "|规矩|基本终点面积|再挤到|少多少|记录数|最好清单目录|",
        "|---|---:|---:|---:|---:|---|",
    ]
    for tag, v in comp.items():
        head.append(
            f"|{tag}|{area(last['读数'])}|{v['面积'] if v['面积'] is not None else '未测'}|{v['节省'] if v['节省'] is not None else '—'}|{v['尝试']}|{v['最好图'] or '本次未取得更小清单'}|"
        )
    head += [
        "",
        f"基本分支共登记 {len(attempts)} 次上层提案，归一化叶键 {cache['不同键']} 个。{cache.get('复用',0)} 次调用直接使用已存结论，其中 {cache.get('异地平移',0)} 次迁到不同坐标。",
        "",
        "## 按发出顺序的全部提案",
        "",
        "每项保留实际试验号。定边证无解对应不定格的原叶，定格证无解只约束实际下发的格组。等面积调整的零步通过只说明可提交下一刀。不同时间用更长时限、回退或格组主问题复试的提案分别列出。",
        "",
        "|试验|轮|动作|试框|结果|挡叶、对格次数和回话|",
        "|---:|---:|---|---:|---|---|",
    ]
    for r in attempts:
        passes = r.get("对格", [])
        if r.get("证据"):
            detail = f"{r.get('挡叶','')}，证词 {mark(r['证据'])}"
        elif r.get("叶回话"):
            detail = "、".join(
                f"{a['叶']} {a['阶段']} {a['结果']}" for a in r["叶回话"]
            )
        elif passes:
            tally = Counter((p.get("挡叶", "整图"), p["结果"]) for p in passes)
            detail = (
                f"{len(passes)} 条"
                + ("逐叶回退记录，" if "回退节点" in r else "选格记录，")
                + "、".join(f"{k} {a}×{n}" for (k, a), n in tally.items())
            )
        elif r.get("复测"):
            detail = "保留原中断，已在 " + r["复测"] + " 重试"
        else:
            detail = "见逐叶记录"
        outcome = r["结果"]
        if outcome == "零步通过":
            outcome = "等面积通过" if r["类别"] == "等面积调整" else "接受"
        head.append(
            "|"
            + "|".join(
                map(
                    tab,
                    [
                        r["目录"].split("-")[-1],
                        r["轮"],
                        r["动作"],
                        DIMS(r["宽高"]),
                        outcome,
                        detail,
                    ],
                )
            )
            + "|"
        )
    head += [
        "",
        f"各提案的合同、每次下层调用和证明地址在 `{n}/基本/试验-编号/`。需要区分时间和证明时，以 `过程.json`、`叶调用.jsonl` 和对应叶缓存内的 `结果.json` 为准。",
        "",
    ]
    (out / f"逐轮-{n}.md").write_text("\n".join(head))
    return dict(
        案例=n,
        逐轮=states,
        缓存=cache,
        对照=comp,
        终局=diag,
        最小框={
            k: {a: b for a, b in v.items() if a != "逐宽高"} for k, v in boxes.items()
        },
        上层提案=len(attempts),
        实际调整=dict(Counter(r["类别"] for r in attempts)),
    )


def create(root):
    out = root / "交付"
    out.mkdir(exist_ok=True)
    search = read(root / "独立复账/不分块.json")
    answer = [
        individual(root, n, search, out)
        for n in NAMES
        if (root / n / "基本/接受.jsonl").exists()
    ]
    output(out / "概要.json", answer)
    first = {}
    for n in ("18台", "24台"):
        good = [r for r in search if r["案例"] == n and r["状态"] == "摆通"]
        if good:
            first[n] = min(r["面积"] for r in good)
    lines = [
        "# 不分块冷搜",
        "",
        "每个宽高两个独立种子。每次至多 300 秒，放格，原下层找到后立即返回。宽割的搜索超时计未判。面积由父框宽高相乘，正式零步只验静态组装。",
        "",
        "|台数|父框|面积|种子 17|种子 53|",
        "|---:|---:|---:|---|---|",
    ]
    groups = defaultdict(dict)
    for z in search:
        groups[z["案例"], z["宽"], z["高"]][z["种子"]] = z
    for (n, w, h), vs in sorted(
        groups.items(), key=lambda it: (it[0][0], -it[0][1] * it[0][2], it[0][1])
    ):
        vals = [
            f"{vs[s]['状态']}，{vs[s]['秒']:.1f} 秒" if s in vs else "未完成"
            for s in (17, 53)
        ]
        lines.append("|" + "|".join([n, DIMS([w, h]), str(w * h), *vals]) + "|")
    lines += [
        "",
        "已验收的最小扫描面积为"
        + "、".join(f"{n} {v} 格" for n, v in first.items())
        + "。所有正例的独立零步在运行根的 `独立复账/不分块/`。",
        "",
    ]
    (out / "不分块对照.md").write_text("\n".join(lines))
    return answer


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=external_work, default=RUN)
    create(ap.parse_args().root)
