"""把 endfield-sim 的图面 JSON 渲染成 PNG。"""

import argparse
import json
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageEnhance, ImageOps

ASSETS = Path(__file__).resolve().parents[2] / "模拟器/public"
DEST = Path.home() / ".local/share/zmd-local/图"
FONT = "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"
SIDES = "上右下左"
DELTA = dict(zip(SIDES, [(0, -1), (1, 0), (0, 1), (-1, 0)]))
LOGISTICS = {
    "分流器": "splitter",
    "汇流器": "converger",
    "桥接器": "connector",
    "物品准入口": "admission",
}
FACILITIES = {
    "采种机": "seedcol_1",
    "种植机": "planter_1",
    "粉碎机": "grinder_1",
    "精炼炉": "furnance_1",
    "配件机": "cmpt_mc_1",
    "塑形机": "shaper_1",
    "研磨机": "thickener_1",
    "封装机": "tools_asm_mc_1",
    "灌装机": "filling_pd_mc_1",
    "协议储存箱": "storager_1",
    "仓库取货口": "unloader_1",
    "供电桩": "power_diffuser_1",
    "协议核心": "sp_hub_1",
}
ITEMS = {
    "荞花": "plant_moss_1",
    "砂叶": "plant_moss_3",
    "荞花种子": "plant_moss_seed_1",
    "砂叶种子": "plant_moss_seed_3",
    "细磨荞花粉末": "plant_moss_enr_powder_1",
    "砂叶粉末": "plant_moss_powder_3",
    "荞花粉末": "plant_moss_powder_1",
    "源矿": "originium_ore",
    "源石粉末": "originium_powder",
    "致密源石粉末": "originium_enr_powder",
    "蓝铁矿": "iron_ore",
    "蓝铁块": "iron_nugget",
    "蓝铁粉末": "iron_powder",
    "致密蓝铁粉末": "iron_enr_powder",
    "钢块": "iron_enr",
    "钢质瓶": "iron_enr_bottle",
    "钢制零件": "iron_enr_cmpt",
    "高容谷地电池": "proc_battery_3",
    "精选荞愈胶囊": "bottled_rec_hp_3",
}


@lru_cache(maxsize=80)
def load(path):
    try:
        with Image.open(path) as image:
            return image.convert("RGBA")
    except (FileNotFoundError, OSError):
        return None


@lru_cache(maxsize=128)
def font(size):
    return ImageFont.truetype(FONT, max(1, size), index=2)


def sprite(unit):
    k, d = unit["种类"], unit["朝向"]
    if k == "传送带":
        a, b = map(SIDES.index, d)
        if (a - b) % 4 == 2:
            return "belt_straight_1x1", b - 1, False
        # Published turning sprites use E→N (CW) and N→E (CCW).
        cw = (b - a) % 4 == 3
        return "belt_turn_" + ("cw" if cw else "ccw") + "_1x1", a - int(cw), False
    if k in LOGISTICS:
        base = {"分流器": "上", "汇流器": "下", "桥接器": "上", "物品准入口": "右"}[k]
        return "item_log_" + LOGISTICS[k], SIDES.index(d) - SIDES.index(base), False
    if k == "协议核心":
        turns = int(d == "上下")
    else:
        turns = SIDES.index(d) - 2 if d else 0
    # entity-definition.ts uses south-facing outputs at zero rotation.
    # Of the published production sprites, these two have north-pointing
    # chevrons. Flip only them to match the reference seed collector.
    return "item_port_" + FACILITIES[k], turns, k in ("采种机", "种植机")


def sprite_rect(u):
    x, y, w, h = u["矩形"]
    # Rotated topView spriteOffset from the community entity registry.
    if u["种类"] == "协议核心":
        if u["朝向"] == "左右":
            return x - 1, y, w + 2, h
        return x, y - 1, w, h + 2
    if u["种类"] == "仓库取货口":
        dx, dy = DELTA[u["朝向"]]
        return x - max(dx, 0), y - max(dy, 0), w + abs(dx), h + abs(dy)
    return x, y, w, h


class Diagram:
    def __init__(self, units, style, cell, assets):
        self.units = units
        self.real = style == "实图"
        self.assets = assets
        rects = [sprite_rect(u) if self.real else u["矩形"] for u in units] or [
            [0, 0, 0, 0]
        ]
        self.left = min(x for x, y, w, h in rects) - 1
        self.top = min(y for x, y, w, h in rects) - 1
        self.cols = max(x + w for x, y, w, h in rects) + 1 - self.left
        self.rows = max(y + h for x, y, w, h in rects) + 1 - self.top
        self.cell = min(
            cell or (128 if self.real else 64), 4096 // max(self.cols, self.rows)
        )
        self.image = Image.new(
            "RGB", (self.cols * self.cell, self.rows * self.cell), "#202a30"
        )
        self.d = ImageDraw.Draw(self.image)
        self.effects = assets / "3d-top-view/port-effects"
        manifest = self.effects / "manifest.json"
        self.manifest = (
            json.loads(manifest.read_text())["effects"]
            if self.real and manifest.exists()
            else {}
        )

    def point(self, x, y):
        return (round((x - self.left) * self.cell), round((y - self.top) * self.cell))

    def text(self, x, y, value, size, width, color="white"):
        value = str(value)
        f = font(round(size * self.cell))
        if f.getlength(value) > width * self.cell:
            f = font(int(f.size * width * self.cell / f.getlength(value)))
        self.d.text(
            self.point(x, y),
            value,
            font=f,
            anchor="mm",
            fill=color,
            stroke_width=max(1, f.size // 13),
            stroke_fill="#202a30",
        )

    def paste(self, img, x, y, w, h):
        size = (max(1, round(w * self.cell)), max(1, round(h * self.cell)))
        tile = img.resize(size, Image.Resampling.LANCZOS)
        self.image.paste(tile, self.point(x, y), tile)

    def box(self, x, y, w, h, color, edge):
        x0, y0 = self.point(x, y)
        x1, y1 = self.point(x + w, y + h)
        self.d.rectangle(
            (x0, y0, max(x0, x1 - 1), max(y0, y1 - 1)),
            fill=color,
            outline=edge,
            width=max(1, self.cell // 32),
        )

    def grid(self):
        for horizontal, start, length in [
            (True, self.left, self.cols),
            (False, self.top, self.rows),
        ]:
            for i in range(length):
                k = i + start
                if horizontal:
                    self.d.line(
                        (i * self.cell, 0, i * self.cell, self.image.height),
                        fill="#344047",
                    )
                    x, y = k + 0.5, self.top + 0.38
                else:
                    self.d.line(
                        (0, i * self.cell, self.image.width, i * self.cell),
                        fill="#344047",
                    )
                    x, y = self.left + 0.38, k + 0.5
                if k % 5 == 0:
                    self.text(x, y, k, 0.30, 0.8, "#b1c1c7")

    def arrow(self, x, y, a, b):
        ax, ay = DELTA[a]
        bx, by = DELTA[b]
        self.d.line(
            [
                self.point(x + ax * 0.5, y + ay * 0.5),
                self.point(x, y),
                self.point(x + bx * 0.36, y + by * 0.36),
            ],
            fill="#f7cd79",
            width=max(2, self.cell // 12),
        )
        triangle = [
            (x + bx * 0.45, y + by * 0.45),
            (x + bx * 0.18 - by * 0.14, y + by * 0.18 + bx * 0.14),
            (x + bx * 0.18 + by * 0.14, y + by * 0.18 - bx * 0.14),
        ]
        self.d.polygon([self.point(*p) for p in triangle], fill="#ffe1a5")

    def belt_mark(self, x, y, side):
        dx, dy = DELTA[side]
        # Open chevron beside the central cargo disk, with a translucent
        # outline for contrast on both the light and dark belt textures.
        points = [
            self.point(
                x + 0.5 + dx * along - dy * across, y + 0.5 + dy * along + dx * across
            )
            for along, across in ((0.13, -0.32), (0.42, 0), (0.13, 0.32))
        ]
        pen = ImageDraw.Draw(self.image, "RGBA")
        for color, width in [((31, 27, 20, 210), 0.13), ((255, 225, 153, 225), 0.078)]:
            pen.line(
                points,
                fill=color,
                width=max(1, round(width * self.cell)),
                joint="curve",
            )

    def junction_marks(self, u):
        for p in u["端口"]:
            x, y = p["格"]
            dx, dy = DELTA[p["边"]]
            shift = (0.17 if p["出"] else -0.17) if u["种类"] == "桥接器" else 0
            cx = x + 0.5 + dx * 0.365 - dy * shift
            cy = y + 0.5 + dy * 0.365 + dx * shift
            sign = 1 if p["出"] else -1
            points = [
                self.point(cx + dx * a * sign - dy * b, cy + dy * a * sign + dx * b)
                for a, b in ((0.115, 0), (-0.09, -0.105), (-0.09, 0.105))
            ]
            self.d.polygon(points, fill="#ffe0a0" if p["出"] else "#a4e5fa")

    def body(self, u):
        k, d = u["种类"], u["朝向"]
        x, y, w, h = u["矩形"]
        if self.real:
            key, turns, flip = sprite(u)
            im = load(self.assets / "3d-top-view/sprites" / (key + ".webp"))
            if im is not None:
                if flip:
                    im = ImageOps.flip(im)
                self.paste(im.rotate(-90 * (turns % 4), expand=True), *sprite_rect(u))
                if k == "传送带":
                    self.belt_mark(x, y, d[1])
                return
        if k == "传送带":
            self.box(x, y, w, h, "#414247", "#797570")
            self.arrow(x + 0.5, y + 0.5, *d)
        elif k in LOGISTICS:
            color, mark = {
                "分流器": ("#386650", "分"),
                "汇流器": ("#4b527f", "汇"),
                "桥接器": ("#71557d", "桥"),
                "物品准入口": ("#335d71", "准"),
            }[k]
            self.box(x, y, w, h, color, "#b4c3c2")
            if not u.get("放行"):
                self.text(x + 0.5, y + 0.5, mark, 0.41, 0.56)
        else:
            color = {
                "协议核心": "#324956",
                "供电桩": "#685b39",
                "协议储存箱": "#555064",
            }.get(k, "#365d60")
            self.box(x, y, w, h, color, "#98b4b3")

    @lru_cache(maxsize=16)
    def effect(self, on, output, side):
        role = "out" if output else "in"
        key = f"v1.5/fx/P_interactive_large_pipe{'on' if on else 'off'}_{role}_01"
        info = self.manifest.get(key)
        if not info:
            return None
        frame = info["frames"][0]
        atlas = load(self.effects / info["pages"][frame["page"]]["file"])
        if atlas is None:
            return None
        x, y, w, h = (frame[k] for k in ("x", "y", "width", "height"))
        tile = atlas.crop((x, y, x + w, y + h))
        if not on:
            tile = ImageEnhance.Color(tile).enhance(0.12)
            tile = ImageEnhance.Brightness(tile).enhance(0.55)
        # The effect manifest uses yaw zero for a west input / east output.
        return tile.rotate(
            -90 * (SIDES.index(side) - (1 if output else 3)), expand=True
        )

    def ports(self, u):
        for p in u["端口"]:
            side, on = p["边"], p["接通"]
            dx, dy = DELTA[side]
            compact = u["种类"] in LOGISTICS or u["种类"] == "传送带"
            depth, length = (0.08, 0.35) if compact else (0.19, 0.79)
            x, y = p["格"]
            inset = {"协议核心": 0.23, "仓库取货口": 0.08}.get(u["种类"], 0)
            radius = 0.5 - depth / 2 - inset
            cx, cy = x + 0.5 + dx * radius, y + 0.5 + dy * radius
            if u["种类"] == "传送带":
                # Keep the connection tick clear of the chevron at the exit.
                length = 0.16
                cx -= dy * 0.32
                cy += dx * 0.32
            w, h = (depth, length) if dx else (length, depth)
            # Bridge input and output share an edge. Give each half the strip.
            if u["种类"] == "桥接器":
                slide = 0.20 if p["出"] else -0.20
                cx += dy * slide
                cy += dx * slide
            self.box(
                cx - w / 2,
                cy - h / 2,
                w,
                h,
                "#ffad45" if on else "#454849",
                "#ffe2a7" if on else "#54575a",
            )
            effect = self.effect(on, p["出"], side)
            if effect:
                self.paste(effect, cx - w * 0.44, cy - h * 0.44, w * 0.88, h * 0.88)

    def icon(self, item, cx, cy, size, count=None):
        im = load(
            self.assets / "item-icons" / ("item_" + ITEMS.get(item, "") + ".webp")
        )
        self.d.ellipse(
            [
                self.point(cx - size / 2, cy - size / 2),
                self.point(cx + size / 2, cy + size / 2),
            ],
            fill="#252928",
            outline="#dbca9e",
            width=max(1, self.cell // 48),
        )
        if im:
            self.paste(im, cx - size * 0.46, cy - size * 0.46, size * 0.92, size * 0.92)
        else:
            self.text(cx, cy, item, size * 0.47, size * 0.96)
        if count is not None:
            self.text(
                cx + size * 0.32, cy + size * 0.33, count, size * 0.40, size * 0.72
            )

    def overlay(self, u):
        x, y, w, h = u["矩形"]
        k = u["种类"]
        small = k in LOGISTICS or k == "传送带"
        state = u.get("状态")
        stacks = [
            (slot, item, n)
            for _, slot, items in (state or {}).get("物品格", [])
            if slot != "缓存"
            for item, n in items
        ]
        if u.get("放行"):
            self.icon(
                u["放行"],
                x + (0.19 if stacks else 0.5),
                y + (0.19 if stacks else 0.5),
                0.30 if stacks else 0.72,
            )
        if not small:
            name = u["名"] or k
            if not self.real and u["名"]:
                name += "／" + k
            name_y = 0.30 if stacks and k == "协议储存箱" else 0.5
            self.text(x + w / 2, y + h * name_y, name, 0.46, w - 0.25)
        if small:
            for i, (_, item, _) in enumerate(stacks):
                if len(stacks) > 1:
                    self.icon(
                        item,
                        x + 0.26 + 0.47 * (i % 2),
                        y + 0.26 + 0.47 * (i // 2),
                        0.45,
                    )
                else:
                    dx, dy = DELTA[u["朝向"][1]] if k == "传送带" else (0, 0)
                    self.icon(item, x + 0.5 - dx * 0.11, y + 0.5 - dy * 0.11, 0.55)
        elif stacks:
            cols = min(3, len(stacks))
            rows = (len(stacks) + cols - 1) // cols
            box = k == "协议储存箱"
            top = y + h * (0.42 if box else 0.57)
            bottom = y + h - 0.33
            row_height = (bottom - top) / rows
            size = min(0.82, (w - 0.76) / cols, row_height * (0.92 if box else 0.62))
            for i, (slot, item, n) in enumerate(stacks):
                cx = x + w / 2 + (i % cols - (cols - 1) / 2) * size
                cy = top + (i // cols + (0.50 if box else 0.33)) * row_height
                self.icon(item, cx, cy, size * 0.93, n)
                if not box:
                    self.text(
                        cx,
                        cy + size * 0.73,
                        "取" if slot == "取货" else "存",
                        min(0.49, row_height * 0.35),
                        size,
                    )
        if state and state["堵塞"]:
            cx, cy, r = x + w / 2, y + h * 0.24, min(0.37, w * 0.16)
            thick = max(2, self.cell // 13)
            self.d.ellipse(
                [self.point(cx - r, cy - r), self.point(cx + r, cy + r)],
                outline="#ff5a60",
                width=thick,
            )
            self.d.line(
                [
                    self.point(cx - r * 0.67, cy + r * 0.67),
                    self.point(cx + r * 0.67, cy - r * 0.67),
                ],
                fill="#ff5a60",
                width=thick,
            )
        if u.get("有电") is False or (state and not state["开机"]):
            # Draw the disconnected plug in grid units; the CJK font lacks ⚡.
            cx, cy = x + w * 0.24, y + h * 0.18
            amber = "#ffac4c"
            self.box(cx - 0.18, cy - 0.08, 0.32, 0.22, amber, "#603b22")
            for px in (cx - 0.12, cx + 0.06):
                self.d.line(
                    [self.point(px, cy - 0.23), self.point(px, cy - 0.08)],
                    fill=amber,
                    width=max(1, self.cell // 18),
                )
            self.d.line(
                [
                    self.point(cx - 0.02, cy + 0.12),
                    self.point(cx - 0.02, cy + 0.24),
                    self.point(cx + 0.13, cy + 0.24),
                ],
                fill=amber,
                width=max(1, self.cell // 18),
            )
            self.text(cx + 0.24, cy - 0.10, "×", 0.36, 0.4, "#ff675a")

    def render(self):
        self.grid()
        for u in self.units:
            self.body(u)
        if self.real:
            for u in self.units:
                self.ports(u)
        for u in self.units:
            if u["种类"] in ("分流器", "汇流器", "桥接器"):
                self.junction_marks(u)
            self.overlay(u)
        return self.image


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("图面", type=Path)
    p.add_argument("--画风", choices=["粗略图", "实图"], default="粗略图")
    p.add_argument("--格宽", type=int)
    p.add_argument("--素材", type=Path, default=ASSETS)
    p.add_argument("--输出", type=Path)
    args = p.parse_args()
    if args.格宽 is not None and args.格宽 < 1:
        p.error("格宽至少为 1")
    units = json.loads(args.图面.read_text())["摆件"]
    output = args.输出 or DEST / (args.图面.stem + "-" + args.画风 + ".png")
    output.parent.mkdir(parents=True, exist_ok=True)
    Diagram(units, args.画风, args.格宽, args.素材).render().save(output, format="PNG")
    print(output)


if __name__ == "__main__":
    main()
