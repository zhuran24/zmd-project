"""按零步图面的格子重画起点和终点。每对图的每格像素相同。"""

import argparse
import json
import subprocess
from PIL import Image, ImageDraw, ImageFont
from leaf import RUN, read
from contracts import external_work

COLORS = {
    "精炼炉": "#d69e58",
    "粉碎机": "#b27eae",
    "研磨机": "#6596b0",
    "种植机": "#75a579",
    "采种机": "#a0b766",
    "供电桩": "#daa92e",
    "仓库取货口": "#6e7985",
    "传送带": "#cbd0d0",
    "桥接器": "#93a4ab",
}
D = {"上": (0, -1), "下": (0, 1), "左": (-1, 0), "右": (1, 0)}


def fonts():
    match = (
        subprocess.check_output(
            ["fc-match", "-f", "%{file}\n%{index}", "Noto Sans CJK SC:charset=4e00"]
        )
        .decode()
        .splitlines()
    )
    return tuple(
        ImageFont.truetype(match[0], z, index=int(match[1] or 0)) for z in (27, 19, 15)
    )


def panel(draw, d, offx, offy, scale, heading, fs):
    p = read(d / "分法.json")
    x, y, w, h = p["父"]["框"]
    doc = read(d / "施工.json")
    rows = read(d / "零步.json")["摆件"]
    acc = read(d / "用地.json")["占格"]
    draw.text(
        (offx, offy), f"{heading}  {w}×{h}  ·  {w*h} 格", fill="#222b31", font=fs[1]
    )
    draw.text(
        (offx, offy + 28),
        f"机身 {acc['机身']}    带桥 {acc['带桥']}    桩格 {acc['桩']}    空格 {acc['空格']}",
        fill="#39464a",
        font=fs[2],
    )
    offy += 63

    def pt(a, b):
        return (round(offx + (a - x) * scale), round(offy + (b - y) * scale))

    def rect(f):
        a, b, i, j = f
        return (*pt(a, b), *pt(a + i, b + j))

    draw.rectangle(rect([x, y, w, h]), fill="#f9f8f3")
    for i in range(w + 1):
        draw.line([pt(x + i, y), pt(x + i, y + h)], fill="#e1e0d8")
    for j in range(h + 1):
        draw.line([pt(x, y + j), pt(x + w, y + j)], fill="#e1e0d8")
    for obj, u in zip(doc["施工"], rows):
        body = u["矩形"]
        a, b, i, j = body
        kind = u["种类"]
        color = COLORS.get(kind, "#859baa")
        l, t, r, bottom = rect(body)
        draw.rectangle((l + 1, t + 1, r - 1, bottom - 1), fill=color)
        if kind == "传送带":
            _, inc, out = obj["种类"]
            cx, cy = pt(a + 0.5, b + 0.5)
            u1, v1 = D[inc]
            u2, v2 = D[out]
            sp = scale * 0.37
            draw.line(
                [(cx + u1 * sp, cy + v1 * sp), (cx, cy), (cx + u2 * sp, cy + v2 * sp)],
                fill="#4e6066",
                width=1,
            )
            ex, ey = cx + u2 * sp, cy + v2 * sp
            draw.polygon(
                [
                    (ex, ey),
                    (ex - u2 * 3 + v2 * 2, ey - v2 * 3 - u2 * 2),
                    (ex - u2 * 3 - v2 * 2, ey - v2 * 3 + u2 * 2),
                ],
                fill="#4e6066",
            )
        elif kind == "桥接器":
            draw.line(
                [pt(a + 0.1, b + 0.5), pt(a + 0.9, b + 0.5)], fill="#35494e", width=2
            )
            draw.line(
                [pt(a + 0.5, b + 0.1), pt(a + 0.5, b + 0.9)], fill="#fbfcfa", width=3
            )
            draw.line(
                [pt(a + 0.5, b + 0.1), pt(a + 0.5, b + 0.9)], fill="#35494e", width=1
            )
        elif obj["种类"][0] == "制造":
            dx, dy = D[obj["种类"][2]]
            cx, cy = pt(a + i / 2, b + j / 2)
            draw.line(
                [(cx - dx * 4, cy - dy * 4), (cx + dx * 4, cy + dy * 4)],
                fill="#273035",
                width=2,
            )
            draw.polygon(
                [
                    (cx + dx * 7, cy + dy * 7),
                    (cx + dy * 3, cy - dx * 3),
                    (cx - dy * 3, cy + dx * 3),
                ],
                fill="#273035",
            )
    for leaf in p["叶"].values():
        draw.rectangle(rect(leaf["框"]), outline="#333e41", width=1)
    draw.rectangle(rect(p["父"]["框"]), outline="#172125", width=2)


def draw_case(root, name):
    rows = [
        json.loads(z)
        for z in (root / name / "基本/接受.jsonl").read_text().splitlines()
    ]
    fs = fonts()
    scale = 16
    dirs = []
    for r in (rows[0], rows[-1]):
        d = root / name / "严格重放" / r["目录"]
        if not (d / "用地.json").exists():
            d = root / name / "基本" / r["目录"]
        dirs.append(d)
    w1, h1 = rows[0]["父框"][2:]
    w2, h2 = rows[-1]["父框"][2:]
    width = max(850, (w1 + w2) * scale + 100)
    height = max(h1, h2) * scale + 210
    image = Image.new("RGB", (width, height), "#ffffff")
    draw = ImageDraw.Draw(image)
    draw.text((24, 13), name + "  ·  正式零步图面", fill="#182227", font=fs[0])
    panel(draw, dirs[0], 24, 68, scale, "起点", fs)
    panel(draw, dirs[1], 56 + w1 * scale, 68, scale, "终点", fs)
    pos = 24
    for k in (
        "精炼炉",
        "粉碎机",
        "研磨机",
        "种植机",
        "采种机",
        "供电桩",
        "仓库取货口",
        "传送带",
        "桥接器",
    ):
        if name != "44台" and k in ("种植机", "采种机", "仓库取货口"):
            continue
        y = height - 45
        draw.rectangle((pos, y + 3, pos + 14, y + 17), fill=COLORS[k])
        draw.text((pos + 20, y), k, fill="#344145", font=fs[2])
        pos += 32 + int(draw.textlength(k, font=fs[2]))
    out = root / name / "起终点.png"
    image.save(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name", nargs="+")
    ap.add_argument("--root", type=external_work, default=RUN)
    a = ap.parse_args()
    for n in a.name:
        draw_case(a.root, n)
