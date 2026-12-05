"""从复放的正式格子图绘制三题各自最小实物及其原图切线。"""

from PIL import Image, ImageDraw
from settings import ROOT, output, read
from contracts import area_account
from 画图 import COLORS, fonts, panel


def main():
    root = ROOT / "复核"
    data = read(root / "逐张账.json")
    for n in (24, 18, 44):
        successes = [r for r in data if r["题"] == n and "末面积" in r]
        if not successes:
            continue
        r = min(successes, key=lambda z: (z["末面积"], z["编号"]))
        name = r["编号"]
        source = ROOT / "原图" / r["来源"]
        orig = root / "画图材料" / name / "原图"
        input_doc = read(source / "结果.json")["施工清单"]
        # Real construction rows precede the temporary fixtures in the sealed map.
        output(orig / "分法.json", read(ROOT / "分法" / name / "分法.json"))
        output(orig / "施工.json", input_doc)
        output(
            orig / "用地.json",
            dict(占格=area_account(read(source / "题目.json"), input_doc)),
        )
        output(orig / "零步.json", read(source / "原图零步.json"))
        initial = ROOT / r["首拼目录"]
        first = root / "画图材料" / name / "首拼"
        for file in ("分法.json", "施工.json", "零步.json"):
            output(first / file, read(initial / file))
        output(
            first / "用地.json",
            dict(
                占格=area_account(
                    read(initial / "分法.json")["父"], read(initial / "施工.json")
                )
            ),
        )
        last = ROOT / r["末图目录"]
        frames = [read(d / "分法.json")["父"]["框"] for d in (orig, first, last)]
        scale = 18
        widths = [max(265, f[2] * scale) for f in frames]
        height = 195 + scale * max(f[3] for f in frames)
        img = Image.new("RGB", (sum(widths) + 112, height), "white")
        draw = ImageDraw.Draw(img)
        fs = fonts()
        draw.text(
            (24, 12),
            f"{n} 台　{name}　原框切线与正式零步摆放",
            font=fs[0],
            fill="#172125",
        )
        x = 24
        for d, title, width in zip(
            (orig, first, last), ("搜图与切线", "首次拼成", "末张接受图"), widths
        ):
            panel(draw, d, x, 60, scale, title, fs)
            x += width + 32
        x = 24
        for kind, color in COLORS.items():
            if n != 44 and kind in ("种植机", "采种机", "仓库取货口"):
                continue
            draw.rectangle((x, height - 36, x + 14, height - 22), fill=color)
            draw.text((x + 20, height - 42), kind, font=fs[2], fill="#344145")
            x += 36 + int(draw.textlength(kind, font=fs[2]))
        img.save(root / f"{n}台最小实物.png")


if __name__ == "__main__":
    main()
