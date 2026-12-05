"""把大账压成每轮可读的一行；原始见证、题号、所有对格顺序仍在轮目录。"""

import argparse
import grouping  # 装载既有求解器的导入路径
from contracts import external_work
from measure import rows


def write(case):
    lines = [
        "# 上层逐轮",
        "",
        "|轮|树号及根框|叶框变动|自由表改动|对格暂避或父级回话|",
        "|---:|---|---|---|---|",
    ]
    previous = None
    for r in sorted(rows(case / "逐轮.jsonl"), key=lambda u: u["轮"]):
        changes = (
            " ".join(
                f"{k}={v[0]},{v[1]}·{v[2]}×{v[3]}" for k, v in r["分法变动"].items()
            )
            or "同前"
        )
        free = []
        pins = []
        for c in r["改表"]:
            w, h = c["宽高"]
            if c["范围"] == "自由合同":
                free.append(f"{c['叶']} {w}×{h} {c['原']}→{c['新']}")
            else:
                pins.append(f"{c['叶']} {w}×{h} {c['格组回话']['状态']}，本档暂避")
        if not pins and r["失败"]:
            pins = [f"{v.get('叶','父')} {v['状态']}" for v in r["失败"]]
        if r["结果"] == "正式零步通过":
            pins.append(r["结果"])
        shape = "×".join(map(str, r["父框"]))
        desc = f"{r['树号']} · {shape}"
        if previous and previous["档"] != r["档"]:
            desc += " 撤回上档暂避"
        if previous and previous["树"] != r["树"]:
            desc += " 换树"
        if r["线路变化"]:
            desc += " 换线路" if previous else " 初发"
        lines.append(
            f"|{r['轮']}|{desc}|{changes}|{'；'.join(free) or '复用'}|{'；'.join(pins)}|"
        )
        previous = r
    lines += [
        "",
        "## 缩框与等面积调整",
        "",
        "|轮|试验|动作|根框|结果|",
        "|---:|---|---|---|---|",
    ]
    for r in rows(case / "基本/尝试.jsonl"):
        shape = "×".join(map(str, r["宽高"]))
        lines.append(
            f"|{r['轮']}|{r['目录']}|{r['动作']}|{shape}|{r['结果']} {r.get('挡叶','')}|"
        )
    (case / "逐轮.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("case", nargs="+", type=external_work)
    for folder in ap.parse_args().case:
        write(folder)
