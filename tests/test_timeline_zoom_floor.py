"""缩放的底线：缩到最小就是"适应"，不该缩到比一屏还小、右边留白。

再小下去只是把内容挤到左边、多出一块空白，既没有信息，还会让滚动条
突然消失/出现，手感很怪。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication                     # noqa: E402

from vt.cues import Cue                                      # noqa: E402
from vt.gui.timeline import PAD, TimelinePage, TimelineWidget  # noqa: E402

_app = QApplication.instance() or QApplication([])

CUES = [Cue(i, (i - 1) * 2.0, (i - 1) * 2.0 + 1.8, f"en {i}", f"中{i}")
        for i in range(1, 31)]


def widget(viewport: int = 900, duration: float = 60.0) -> TimelineWidget:
    w = TimelineWidget()
    w.set_viewport_width(viewport)
    w.set_cues(CUES, duration)
    return w


class ZoomFloorTest(unittest.TestCase):
    def test_zoom_out_stops_at_fit(self) -> None:
        w = widget()
        for _ in range(30):
            w.zoom(1 / 1.5)
        self.assertAlmostEqual(w.pps, (900 - PAD * 2) / 60.0, places=6)
        self.assertEqual(w.width(), 900)          # 画布正好一屏，右边没留白

    def test_floor_equals_fit_button(self) -> None:
        w = widget()
        for _ in range(30):
            w.zoom(1 / 1.5)
        floored = w.pps
        w.fit()
        self.assertAlmostEqual(floored, w.pps, places=9)

    def test_after_floor_viewport_resize_keeps_filling(self) -> None:
        """缩到底之后就是"适应"状态：窗口变宽也要重新铺满。"""
        w = widget()
        for _ in range(30):
            w.zoom(1 / 1.5)
        w.set_viewport_width(1400)
        self.assertAlmostEqual(w.pps, (1400 - PAD * 2) / 60.0, places=6)
        self.assertEqual(w.width(), 1400)

    def test_zoom_in_still_works_after_floor(self) -> None:
        w = widget()
        for _ in range(30):
            w.zoom(1 / 1.5)
        base = w.pps
        w.zoom(1.5)
        self.assertAlmostEqual(w.pps, min(90.0, base * 1.5), places=6)

    def test_page_scrollbar_gone_at_floor(self) -> None:
        p = TimelinePage()
        p.resize(900, 420)
        p.show()
        p.set_cues(CUES, 60.0)
        p.track.set_pps(60.0)
        _app.processEvents()
        bar = p.scroll.horizontalScrollBar()
        self.assertGreater(bar.maximum(), 0)

        for _ in range(30):
            p._zoom_center(1 / 1.5)
        _app.processEvents()
        self.assertEqual(bar.maximum(), 0)        # 全览：没有横向滚动
        self.assertEqual(bar.value(), 0)


if __name__ == "__main__":
    unittest.main()
