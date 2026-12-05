"""读已独立核账的批次，写九格和各批原数。代表批按给定优先级选，不按面积选。"""

import argparse
from collections import Counter
from grouping import output, read
from contracts import external_work
from measure import tally

BATCHES = [
    "首批",
    "宽框复试",
    "消环回接",
    "原组整界",
    "原组复配",
    "原组消环",
    "回话换组",
    "等行复试",
]
REFERENCE = {18: (324, 306), 24: (456, 432), 44: (1332, 936)}


def collect(root, batch, name):
    folder = root / batch / name
    if not (folder / "实测总账.json").exists():
        return None
    s = read(folder / "实测总账.json")
    record = dict(
        批=batch,
        题=name,
        初图轮=s["首次"]["轮"] if s["首次"] else None,
        数块=s["组数"],
        切断=s["切断"],
        过缝=s["过缝"],
        合同路过=s["路过"],
        独立自由题=s["不同自由宽高合同"],
        首图问答=s["上层问答"],
        挤问答=s["挤问答"],
        退出=s["停止"],
        总轮=s["轮数"],
    )
    if s.get("过滤前挤问答"):
        record["其中过滤前挤问答"] = s["过滤前挤问答"]
        record["挤问答"] = dict(Counter(record["挤问答"]) + Counter(s["过滤前挤问答"]))
    if not s["末次"]:
        record["最后失败"] = s["末轮失败"]
        return record
    first, last = s["首次"], s["末次"]
    b = s["末图机身"]
    lohi = s["占格界"]
    undecided = sum((hi - (lo or 0)) for lo, hi in lohi.values())
    z = last["占格"]["空格"]
    blocked = b["任一直接刀裸机身已证挡叶"]
    record.update(
        首框=first["框"][2:],
        末框=last["框"][2:],
        用地=last["占格"],
        挡叶空格=b["挡叶内现有空格"],
        挡叶=blocked,
        机身挡刀=b["有机身阻挡刀数"],
        已证直接刀数=len(
            {v["一刀"] for v in b["逐刀"] if v["已证挡叶"]}
            | {v["动作"] for v in s["停止"].get("逐刀", []) if "证无解" in v["结果"]}
        ),
        全部直接刀=len(b["逐刀"]),
        定格最大空格界=[z, z + undecided],
        挡叶定格最大空格界=[
            b["挡叶内现有空格"],
            b["挡叶内现有空格"] + sum(lohi[k][1] - (lohi[k][0] or 0) for k in blocked),
        ],
        初图实物路过线=first["实测路过"].get("边到边线数", 0),
        实测路过线=last["实测路过"].get("边到边线数", 0),
        只供路过格=last["实测路过"].get("只供路过", 0),
        初图实物切断=first.get("实物切断机间线"),
        末图实物切断=last.get("实物切断机间线"),
        初图只供路过格=first["实测路过"].get("只供路过", 0),
        末图目录=last["目录"],
        逐段核对=last["逐路核对段"],
        运输环=last["孤立运输环数"],
    )
    if (folder / "取题.json").exists():
        src = read(folder / "取题.json")
        source = root / src["来源批"] / src["来源题"]
        use = read(folder / ("轮-%05d" % s["首次"]["轮"]) / "回话.json")["来源轮"]
        groups = [d for d in source.glob("轮-*") if int(d.name.split("-")[1]) <= use]
        earlier = tally(
            [
                d
                for d in source.glob("轮-*")
                if int(d.name.split("-")[1]) <= src["截至轮"]
            ]
        )
        record["依赖"] = dict(
            **src,
            首次所用来源轮=use,
            来源至该轮问答=tally(groups),
            启动时已有问答=earlier,
        )
        record["消环阶段问答"] = record["首图问答"]
        record["首图问答"] = dict(Counter(record["首图问答"]) + Counter(earlier))
    elif (group := read(folder / "分组.json")).get("分组回话"):
        record["依赖"] = group["分组回话"]
    return record


def fmt_shape(shape):
    return "×".join(map(str, shape))


def line(r):
    n = int(r["题"][:-1])
    hand, whole = REFERENCE[n]
    left = r["首图问答"]
    right = r["挤问答"]
    query = lambda c: f"{c.get('实际',0)}+{c.get('取表',0)}"

    def compared(planned, actual):
        return (
            str(planned)
            if actual is None or planned == actual
            else f"{planned}→{actual}"
        )

    cells = "／".join(
        (
            str(r["数块"]),
            compared(r["切断"], r.get("初图实物切断")),
            str(r["过缝"]),
            compared(r["合同路过"], r.get("初图实物路过线")),
        )
    )
    prefix = (
        f"|{r['题']}|{r['批']}|{cells}|{query(left)}|{r['独立自由题']}|{query(right)}|"
    )
    if r["初图轮"] is None:
        return prefix + f"未成（{r['总轮']} 轮）|—|—|{hand}|{whole}|"
    first_round = str(r["初图轮"])
    if "启动时已有问答" in r.get("依赖", {}):
        first_round = f"{r['依赖']['截至轮']}+{first_round}"
    land = r["用地"]
    counts = "／".join(str(land[k]) for k in ("机身", "带桥", "桩", "空格"))
    return (
        prefix
        + f"{first_round} · {fmt_shape(r['首框'])}|{fmt_shape(r['末框'])} ({land['框面积']})|{counts}|{hand}|{whole}|"
    )


def extra_tables(table):
    active = {r["题"]: r for r in table if r["初图轮"] is not None}
    lines = [
        "## 末图空格与机身挡叶",
        "",
        "|台数|甲 总空格／挡叶空格|乙 总空格／挡叶空格|丙 总空格／挡叶空格|挡叶空格极差|",
        "|---:|---:|---:|---:|---:|",
    ]
    for n in (24, 18, 44):
        cols = []
        blocked = []
        for m in "甲乙丙":
            r = active.get(f"{n}{m}")
            cols.append(f"{r['用地']['空格']}／{r['挡叶空格']}" if r else "—")
            if r:
                blocked.append(r["挡叶空格"])
        gap = str(max(blocked) - min(blocked)) if len(blocked) == 3 else "—"
        lines.append(f"|{n}|" + "|".join(cols) + f"|{gap}|")
    lines += [
        "",
        "## 44 台的只供路过格",
        "",
        "|标准|首次图只供路过格|末图边到边实线数|末图只供路过格|比手工 373 格少|",
        "|---|---:|---:|---:|---:|",
    ]
    for m in "甲乙丙":
        r = active.get("44" + m)
        if r:
            lines.append(
                f"|{m}|{r['初图只供路过格']}|{r['实测路过线']}|{r['只供路过格']}|{373-r['只供路过格']}|"
            )
    return lines


def matrix(root, batches):
    table = []
    all_rows = []
    for n in (24, 18, 44):
        for m in "甲乙丙":
            name = f"{n}{m}"
            options = [v for b in batches if (v := collect(root, b, name))]
            all_rows.extend(options)
            selected = next((v for v in options if v["初图轮"] is not None), None)
            if selected or options:
                table.append(selected or options[0])
    output(root / "九格.json", dict(代表优先级=batches, 代表=table, 各批=all_rows))
    head = [
        "|题与标准|批|块／切断／过缝／路过|首图前实问+取表|本批不同自由题|挤实问+取表|首次轮 · 根框|末框（面积）|机身／带桥／桩格／空格|手工|不分块|",
        "|---|---|---|---:|---:|---:|---|---|---|---:|---:|",
    ]
    txt = [
        "# 九格实测",
        "",
        "代表次序为 " + " → ".join(batches) + "。同一题取首个有根见证的批。",
        "",
        "## 代表批",
        "",
        *head,
        *map(line, table),
        "",
        *extra_tables(table),
        "",
        "## 所有已核批",
        "",
        *head,
        *map(line, all_rows),
    ]
    (root / "九格.md").write_text("\n".join(txt) + "\n")
    return table


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=external_work)
    ap.add_argument("--batches", nargs="+", default=BATCHES)
    a = ap.parse_args()
    print("已入九格", len(matrix(a.root, a.batches)))
