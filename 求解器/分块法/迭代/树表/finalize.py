"""按顺序复试末刀、压占格、复放每张接受图，落盘汇总与逐轮人读账。"""

import argparse
import os
from pathlib import Path
from grouping import output
from contracts import external_work
from finish import finish, polish
from measure import summarize, rows
from ledger import write
from query import confirmed


def render(folder, r):
    from PIL import Image, ImageDraw
    from 画图 import fonts, panel, COLORS

    scale = 18
    first, last = r["首次"], r["末次"]
    width = max(980, (first["框"][2] + last["框"][2]) * scale + 120)
    height = max(first["框"][3], last["框"][3]) * scale + 190
    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    fs = fonts()
    draw.text(
        (22, 8),
        f"{folder.name[:-1]} 台 · 标准 {folder.name[-1]}",
        font=fs[0],
        fill="#172125",
    )
    for s, x, label in (
        (first, 24, "首次拼成"),
        (last, 80 + first["框"][2] * scale, "末图"),
    ):
        d = folder / "独立复算" / Path(s["目录"]).name
        output(d / "用地.json", dict(占格=s["占格"]))
        panel(draw, d, x, 52, scale, label, fs)
    x = 24
    kinds = (
        COLORS
        if folder.name.startswith("44")
        else [k for k in COLORS if k not in ("种植机", "采种机", "仓库取货口")]
    )
    for k in kinds:
        y = height - 35
        draw.rectangle((x, y + 3, x + 14, y + 17), fill=COLORS[k])
        draw.text((x + 19, y), k, font=fs[2], fill="#172125")
        x += 32 + int(draw.textlength(k, font=fs[2]))
    img.save(folder / "起终图.png")


if __name__ == "__main__":
    from fixture_budget import install

    install()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=external_work)
    ap.add_argument("case")
    ap.add_argument("--broad", action="store_true")
    ap.add_argument(
        "--pool", action="store_true", help="直接对接同批多个已验实物，或只补一片叶"
    )
    ap.add_argument("--pool-budget", type=float, default=600)
    ap.add_argument("--pool-tries", type=int, default=10)
    ap.add_argument(
        "--deep",
        action="store_true",
        help="已有末图后复试未判叶，并追加一轮不限制调整数的基本挤压",
    )
    ap.add_argument("--deep-free", type=float, default=480)
    ap.add_argument("--deep-adjust", type=float, default=720)
    ap.add_argument("--budget", type=float, default=1050)
    ap.add_argument("--seconds", type=float, default=15)
    ap.add_argument("--per-cut", type=float, default=110)
    ap.add_argument("--polish", type=float, default=80)
    a = ap.parse_args()
    folder = a.root / a.case
    if (folder / "首次.json").exists():
        if not (folder / "基本/停止.json").exists():
            raise SystemExit("基本挤压仍有在算的试验")
        if a.deep:
            from deepen import deepen
            from unittest.mock import patch

            with patch.dict(os.environ, SQUEEZE_FLOW_FEAS="1", SQUEEZE_LP="1"):
                deepen(a)
        if a.pool:
            from witness_pool import sweep

            if not sweep(a):
                a.budget = a.polish = 0
        if a.budget > 0:
            finish(a)
        if a.polish > 0:
            os.environ.update(SQUEEZE_FLOW="1", SQUEEZE_LP="1")
            polish(a.root, a.case, a.polish, 1200)
    else:
        if not (folder / "搜索停止.json").exists():
            raise SystemExit("仍在搜索首图")
    r = summarize(a.root, a.case)
    output(folder / "已问根表.json", confirmed(a.root, a.case, a.broad))
    rejected = [
        v["轮"]
        for v in rows(folder / "逐轮.jsonl")
        if v["结果"] != "正式零步通过"
        and any(f["状态"] == "拼验未过" for f in v["失败"])
        and (folder / f"轮-{v['轮']:05d}" / "封口.json").exists()
    ]
    if rejected:
        from rejection import inspect

        for i in sorted({rejected[0], rejected[-1]}):
            inspect(a.root, a.case, i)
    write(folder)
    if r["首次"]:
        render(folder, r)
    print(a.case, r["末次"] and r["末次"]["占格"], flush=True)
