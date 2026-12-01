"""把 endfield-sim 的图面 JSON 渲染成 PNG。"""

import argparse
import json
import sys
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

ASSETS = Path(__file__).resolve().parents[2] / "IndustrialPlanner/public"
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
# Screened over a tray, this gives the orange of the game's connected ports.
BELT_GLOW = (205, 122, 38)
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
    def __init__(self, units, cell, assets):
        self.units = units
        self.assets = assets
        self.missing = set()
        rects = [sprite_rect(u) for u in units] or [[0, 0, 0, 0]]
        self.left = min(x for x, y, w, h in rects) - 1
        self.top = min(y for x, y, w, h in rects) - 1
        self.cols = max(x + w for x, y, w, h in rects) + 1 - self.left
        self.rows = max(y + h for x, y, w, h in rects) + 1 - self.top
        self.cell = min(cell or 128, 4096 // max(self.cols, self.rows))
        self.image = Image.new(
            "RGB", (self.cols * self.cell, self.rows * self.cell), "#202a30"
        )
        self.d = ImageDraw.Draw(self.image)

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
        key, turns, flip = sprite(u)
        im = load(self.assets / "3d-top-view/sprites" / (key + ".webp"))
        if im is None:
            # No sprite on this machine: leave a plain box so the layout
            # still reads; main() reports what was missing.
            self.missing.add(key)
            self.box(*u["矩形"], "#365d60", "#98b4b3")
            return
        if flip:
            im = ImageOps.flip(im)
        self.paste(im.rotate(-90 * (turns % 4), expand=True), *sprite_rect(u))

    def pixels(self, x, y, w, h):
        x0, y0 = self.point(x, y)
        x1, y1 = self.point(x + w, y + h)
        return x0, y0, max(x0, x1 - 1), max(y0, y1 - 1)

    def ports(self, u):
        k = u["种类"]
        if k == "传送带":
            return
        inset = {"协议核心": 0.23, "仓库取货口": 0.08}.get(k, 0)
        for p in u["端口"]:
            # An idle port is already in the sprite: tray, chevron, edge bar.
            if not p["接通"]:
                continue
            dx, dy = DELTA[p["边"]]
            x, y = p["格"]

            def strip(near, far, lo, hi, slide=0):
                """Rectangle `near..far` cells in from the footprint edge and
                `lo..hi` across the port cell."""
                mid = 0.5 - inset - (near + far) / 2
                off = (lo + hi) / 2 - 0.5
                cx = x + 0.5 + dx * mid + dy * slide + (off if dy else 0)
                cy = y + 0.5 + dy * mid + dx * slide + (off if dx else 0)
                w, h = (far - near, hi - lo) if dx else (hi - lo, far - near)
                return self.pixels(cx - w / 2, cy - h / 2, w, h)

            if k in LOGISTICS or inset:
                # These sprites carry their own port marks; a short strip on
                # the connected edge is enough. Bridge input and output
                # share an edge, so each takes half of it.
                slide = (0.20 if p["出"] else -0.20) if k == "桥接器" else 0
                near, far, half = (
                    (0, 0.08, 0.175) if k in LOGISTICS else (0, 0.19, 0.395)
                )
                self.d.rectangle(
                    strip(near, far, 0.5 - half, 0.5 + half, slide),
                    fill="#ffad45",
                    outline="#ffe2a7",
                )
                continue
            # In the game a connected belt simply runs on over the tray: the
            # tray's chevron goes, and the edge bar shows through the belt's
            # glow. The sprites' chevron sits 0.22-0.38 cells in; the belt
            # rails run at 0.10 and 0.90 across.
            self.d.rectangle(strip(0.21, 0.39, 0.30, 0.70), fill="#27292b")
            x0, y0, x1, y1 = strip(0, 0.42, 0.085, 0.915)
            box = (x0, y0, x1 + 1, y1 + 1)
            tray = self.image.crop(box)
            glow = Image.new("RGB", tray.size, BELT_GLOW)
            self.image.paste(ImageChops.screen(tray, glow), box)
            for lo, hi in ((0.085, 0.115), (0.885, 0.915)):
                self.d.rectangle(strip(0, 0.42, lo, hi), fill="#ffd766")

    def icon(self, item, cx, cy, size, count=None, setting=False):
        """An item on its tile: square for goods, as in the game; round for
        a gate's filter setting, so the two are not mistaken."""
        im = load(
            self.assets / "item-icons" / ("item_" + ITEMS.get(item, "") + ".webp")
        )
        tile = [
            self.point(cx - size / 2, cy - size / 2),
            self.point(cx + size / 2, cy + size / 2),
        ]
        if setting:
            self.d.ellipse(
                tile, fill="#252928", outline="#dbca9e", width=max(1, self.cell // 48)
            )
        else:
            # The game carries goods on dark crates with a faint rim.
            self.d.rounded_rectangle(
                tile,
                radius=round(size * self.cell * 0.10),
                fill="#2a2c30",
                outline="#50555d",
                width=max(1, round(size * self.cell * 0.05)),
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
                setting=True,
            )
        if not small:
            # The unit's own name always shows; a given name follows it.
            given = u["名"]
            name = (
                k
                if not given or given in k
                else given if k in given else f"{k} {given}"
            )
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
                    # As in the game, goods on a belt ride on the seam to the
                    # next cell, midway between the sprites' centre arrows.
                    dx, dy = DELTA[u["朝向"][1]] if k == "传送带" else (0, 0)
                    size = 0.50 if k == "传送带" else 0.55
                    self.icon(item, x + 0.5 + dx * 0.5, y + 0.5 + dy * 0.5, size)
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
        for u in self.units:
            self.ports(u)
        # Belt goods overhang the next cell, so whatever stands there is
        # drawn after them.
        for u in sorted(self.units, key=lambda u: u["种类"] != "传送带"):
            if u["种类"] in ("分流器", "汇流器", "桥接器"):
                self.junction_marks(u)
            self.overlay(u)
        return self.image


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("图面", type=Path)
    p.add_argument("--格宽", type=int)
    p.add_argument("--素材", type=Path, default=ASSETS)
    p.add_argument("--输出", type=Path)
    args = p.parse_args()
    if args.格宽 is not None and args.格宽 < 1:
        p.error("格宽至少为 1")
    units = json.loads(args.图面.read_text())["摆件"]
    output = args.输出 or DEST / (args.图面.stem + ".png")
    output.parent.mkdir(parents=True, exist_ok=True)
    diagram = Diagram(units, args.格宽, args.素材)
    diagram.render().save(output, format="PNG")
    if diagram.missing:
        print(
            "缺贴图，画成了灰框：" + "、".join(sorted(diagram.missing)), file=sys.stderr
        )
    print(output)


if __name__ == "__main__":
    main()
