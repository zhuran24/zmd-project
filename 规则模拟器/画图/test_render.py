"""用临时纯色素材核对外接框、坐标、图层及缺图回退。"""

import json
from pathlib import Path
import tempfile
import unittest
from PIL import Image, ImageChops
from 画图 import Diagram, sprite_rect


class RenderTest(unittest.TestCase):
    def test_geometry_ports_and_frame_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp)
            sprites = assets / "3d-top-view/sprites"
            sprites.mkdir(parents=True)
            Image.new("RGB", (8, 8), "blue").save(
                sprites / "item_port_grinder_1.webp", lossless=True
            )
            effects = sprites.parent / "port-effects"
            effects.mkdir()
            Image.new("RGB", (4, 4), "lime").save(effects / "zero.png")
            Image.new("RGB", (4, 4), "red").save(effects / "one.png")
            key = "v1.5/fx/P_interactive_large_pipeon_in_01"
            pages = [{"file": n + ".png"} for n in ["zero", "one"]]
            frames = [dict(page=i, x=0, y=0, width=4, height=4) for i in range(2)]
            (effects / "manifest.json").write_text(
                json.dumps({"effects": {key: dict(frames=frames, pages=pages)}})
            )
            # Synthetic dimensions/ports differ from the game's grinder.
            unit = {
                "种类": "粉碎机",
                "名": "磨",
                "朝向": "右",
                "矩形": [9, 12, 7, 2],
                "端口": [
                    {"格": [10, 12], "边": "上", "出": False, "接通": True},
                    {"格": [13, 12], "边": "上", "出": False, "接通": False},
                ],
            }
            d = Diagram([unit], "实图", 64, assets)
            im = d.render()
            self.assertEqual(im.size, (9 * 64, 4 * 64))
            self.assertEqual(im.getpixel(d.point(10.5, 12.1)), (0, 255, 0))
            self.assertEqual(im.getpixel(d.point(13.5, 12.1)), (69, 72, 73))
            self.assertEqual(im.getpixel(d.point(9.5, 13)), (0, 0, 255))
            bare = Diagram([unit], "实图", 1, assets / "无素材").render()
            self.assertEqual(bare.size, (9, 4))

    def test_rotated_sprite_overhang(self):
        for side, footprint, expected in [
            ("下", [8, 9, 3, 1], (8, 8, 3, 2)),
            ("上", [8, 9, 3, 1], (8, 9, 3, 2)),
            ("右", [8, 9, 1, 3], (7, 9, 2, 3)),
            ("左", [8, 9, 1, 3], (8, 9, 2, 3)),
            ("左右", [8, 9, 9, 9], (7, 9, 11, 9)),
            ("上下", [8, 9, 9, 9], (8, 8, 9, 11)),
        ]:
            kind = "协议核心" if len(side) == 2 else "仓库取货口"
            self.assertEqual(
                sprite_rect(dict(种类=kind, 矩形=footprint, 朝向=side)), expected
            )

    def test_loaded_gate_badge_and_cargo_inside_cell(self):
        unit = dict(
            种类="物品准入口",
            朝向="右",
            矩形=[0, 0, 1, 1],
            端口=[],
            名=None,
            有电=None,
            放行="砂叶种子",
            状态=dict(开机=True, 堵塞=False, 物品格=[[1, ["格", 0], [["砂叶", 1]]]]),
        )
        with tempfile.TemporaryDirectory() as tmp:
            for style in ["实图", "粗略图"]:
                diagram = Diagram([unit], style, 100, Path(tmp))
                # Compare just the overlay against the same empty canvas.
                before = diagram.image.copy()
                diagram.overlay(unit)
                diff = ImageChops.difference(before, diagram.image)
                x0, y0, x1, y1 = diff.getbbox()
                self.assertTrue(100 < x0 < 110 and 100 < y0 < 110)
                self.assertTrue(175 < x1 < 200 and 175 < y1 < 200)
                self.assertIsNotNone(diff.crop((140, 140, 160, 160)).getbbox())

    def test_unpowered_unit_without_state_has_disconnected_plug(self):
        unit = dict(
            种类="粉碎机", 朝向="右", 矩形=[0, 0, 3, 3], 端口=[], 名=None, 有电=False
        )
        with tempfile.TemporaryDirectory() as tmp:
            for style in ["实图", "粗略图"]:
                with self.subTest(style=style):
                    diagram = Diagram([unit], style, 64, Path(tmp))
                    unpowered = diagram.render()
                    powered = Diagram([dict(unit, 有电=True)], style, 64, Path(tmp)).render()
                    diff = ImageChops.difference(unpowered, powered)
                    x0, y0, x1, y1 = diff.getbbox()
                    self.assertGreaterEqual(x0, 64)
                    self.assertGreaterEqual(y0, 64)
                    self.assertLess(x1, 128 + 16)
                    self.assertLess(y1, 128)
                    self.assertEqual(unpowered.getpixel(diagram.point(0.72, 0.56)), (255, 172, 76))

    def test_missing_item_falls_back_in_both_styles(self):
        with tempfile.TemporaryDirectory() as tmp:
            unit = {
                "种类": "物品准入口",
                "名": None,
                "朝向": "上",
                "矩形": [0, 0, 1, 1],
                "端口": [],
                "放行": "砂叶种子",
                "有电": None,
            }
            for style in ["实图", "粗略图"]:
                d = Diagram([unit], style, 64, Path(tmp))
                im = d.render()
                other = Diagram(
                    [dict(unit, 放行="荞花")], style, 64, Path(tmp)
                ).render()
                changed = ImageChops.difference(im, other).getbbox()
                self.assertIsNotNone(changed)
                self.assertTrue(all(64 < v < 128 for v in changed))


if __name__ == "__main__":
    unittest.main()
