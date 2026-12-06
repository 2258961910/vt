"""界面缩放（dpi.py / style.stylesheet）的单元测试。

这些测试跑在 offscreen 平台，devicePixelRatio 固定为 1，所以默认缩放是 1.0；
需要别的档位时用 set_scale() 或 VT_UI_SCALE 显式指定。
"""

import os
import re
import sys
import unittest

# 必须在建 QApplication 之前定：真屏幕上 dpr 是 2，自动档会变 1.08，
# 断言就跟着机器跑了
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from vt.gui import dpi  # noqa: E402
from vt.gui.style import stylesheet  # noqa: E402

APP = QApplication.instance() or QApplication([])


def setUpModule() -> None:
    os.environ.pop("VT_UI_SCALE", None)
    dpi.set_scale(None)


def tearDownModule() -> None:
    os.environ.pop("VT_UI_SCALE", None)
    dpi.set_scale(None)


class ScaleTest(unittest.TestCase):
    def setUp(self) -> None:
        os.environ.pop("VT_UI_SCALE", None)
        dpi.set_scale(None)

    def tearDown(self) -> None:
        os.environ.pop("VT_UI_SCALE", None)
        dpi.set_scale(None)

    def test_offscreen_is_one_to_one(self) -> None:
        """offscreen 的 dpr 是 1，不该凭空放大，否则跑测试和截图全乱。"""
        self.assertAlmostEqual(dpi.ui_scale(), 1.0)
        self.assertEqual(dpi.px(13), 13)
        self.assertEqual(dpi.px(304), 304)

    def test_manual_scale_moves_every_size(self) -> None:
        dpi.set_scale(1.08)
        self.assertAlmostEqual(dpi.ui_scale(), 1.08)
        self.assertEqual(dpi.px(13), 14)      # 14.04
        self.assertEqual(dpi.px(12), 13)      # 12.96
        self.assertEqual(dpi.px(304), 328)    # 328.3

    def test_scale_is_clamped(self) -> None:
        dpi.set_scale(9.0)
        self.assertAlmostEqual(dpi.ui_scale(), dpi.MAX_SCALE)
        dpi.set_scale(0.1)
        self.assertAlmostEqual(dpi.ui_scale(), dpi.MIN_SCALE)

    def test_env_overrides_config(self) -> None:
        dpi.set_scale(1.5)
        os.environ["VT_UI_SCALE"] = "1.15"
        dpi.set_scale(None)                   # 清缓存后重新算
        self.assertAlmostEqual(dpi.ui_scale(), 1.15, places=2)

    def test_bad_env_falls_back_to_auto(self) -> None:
        os.environ["VT_UI_SCALE"] = "big"
        dpi.set_scale(None)
        self.assertAlmostEqual(dpi.ui_scale(), 1.0)

    def test_px_never_below_one(self) -> None:
        dpi.set_scale(0.75)
        self.assertGreaterEqual(dpi.px(1), 1)

    def test_font_uses_pixel_size(self) -> None:
        dpi.set_scale(1.08)
        f = dpi.font(13)
        self.assertEqual(f.pixelSize(), dpi.px(13))
        self.assertFalse(f.bold())
        self.assertTrue(dpi.font(13, bold=True).bold())


class StylesheetTest(unittest.TestCase):
    def _sizes(self, css: str, prop: str) -> list[int]:
        return [int(v) for v in re.findall(rf"{prop}:\s*(\d+)px", css)]

    def test_scale_one_matches_design(self) -> None:
        css = stylesheet(1.0)
        self.assertIn("font-size: 13px", css)
        self.assertIn("padding: 7px 14px", css)

    def test_scale_one_point_zero_eight_steps_up_fonts(self) -> None:
        css = stylesheet(1.08)
        self.assertIn("font-size: 14px", css)      # 正文 13 → 14
        self.assertIn("font-size: 13px", css)      # 次要 12 → 13

    def test_every_font_size_scales(self) -> None:
        one = self._sizes(stylesheet(1.0), "font-size")
        big = self._sizes(stylesheet(1.08), "font-size")
        self.assertEqual(len(one), len(big))
        for a, b in zip(one, big):
            self.assertEqual(b, max(1, round(a * 1.08)))

    def test_paddings_scale_too(self) -> None:
        """字号变大而内边距不变，按钮会被文字顶变形。"""
        css = stylesheet(1.08)
        self.assertIn("padding: 8px 15px", css)

    def test_scrollbar_and_radius_scale(self) -> None:
        css = stylesheet(1.5)
        self.assertIn("width: 15px", css)          # 滚动条 10 → 15
        self.assertIn("border-radius: 15px", css)  # 卡片 10 → 15


class FontEngineTest(unittest.TestCase):
    """Windows 上默认走 FreeType：DirectWrite 在 200% 下把中文画得太细。"""

    def setUp(self) -> None:
        self._saved = {k: os.environ.get(k) for k in ("QT_QPA_PLATFORM", "VT_FONT_ENGINE")}
        for k in ("QT_QPA_PLATFORM", "VT_FONT_ENGINE"):
            os.environ.pop(k, None)

    def tearDown(self) -> None:
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    @unittest.skipUnless(sys.platform == "win32", "只有 Windows 有这两个引擎")
    def test_defaults_to_freetype(self) -> None:
        dpi._prefer_freetype()
        self.assertEqual(os.environ["QT_QPA_PLATFORM"], "windows:fontengine=freetype")

    @unittest.skipUnless(sys.platform == "win32", "只有 Windows 有这两个引擎")
    def test_can_opt_out(self) -> None:
        os.environ["VT_FONT_ENGINE"] = "directwrite"
        dpi._prefer_freetype()
        self.assertNotIn("QT_QPA_PLATFORM", os.environ)

    def test_offscreen_is_left_alone(self) -> None:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        dpi._prefer_freetype()
        self.assertEqual(os.environ["QT_QPA_PLATFORM"], "offscreen")

    def test_explicit_engine_wins(self) -> None:
        os.environ["QT_QPA_PLATFORM"] = "windows:fontengine=gdi"
        dpi._prefer_freetype()
        self.assertEqual(os.environ["QT_QPA_PLATFORM"], "windows:fontengine=gdi")


if __name__ == "__main__":
    unittest.main()
