"""单击语音段只选中，不许动缩放和视口。

以前全览时点一句会自动放大并滚过去，看着像「点一下就跳」，校对时很打断：
手里正对着整条时间轴找位置，点一下就得重新缩回去。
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
from vt.gui.timeline import TimelinePage                     # noqa: E402

_app = QApplication.instance() or QApplication([])

CUES = [Cue(i, (i - 1) * 2.0, (i - 1) * 2.0 + 1.8, f"en {i}", f"中{i}")
        for i in range(1, 31)]


def page() -> TimelinePage:
    p = TimelinePage()
    p.resize(900, 420)
    p.show()
    p.set_cues(CUES, 60.0)
    _app.processEvents()
    return p


class ClickNoZoomTest(unittest.TestCase):
    def test_click_in_overview_keeps_zoom(self) -> None:
        p = page()
        for _ in range(30):
            p.track.zoom(1 / 1.5)
        _app.processEvents()
        pps = p.track.pps
        bar = p.scroll.horizontalScrollBar()
        before = bar.value()

        p.track.cueClicked.emit(8)          # 全览时点一句：只选中
        _app.processEvents()

        self.assertAlmostEqual(p.track.pps, pps, places=6)
        self.assertEqual(bar.value(), before)
        self.assertEqual(p.track.selected, 8)

    def test_click_while_scrolled_does_not_jump(self) -> None:
        p = page()
        p.track.set_pps(90.0)
        _app.processEvents()
        bar = p.scroll.horizontalScrollBar()
        bar.setValue(bar.maximum() // 2)
        _app.processEvents()
        pps, before = p.track.pps, bar.value()
        self.assertGreater(before, 0)

        p.track.cueClicked.emit(1)          # 点开头那句，视口不许被拽回去
        _app.processEvents()

        self.assertAlmostEqual(p.track.pps, pps, places=6)
        self.assertEqual(bar.value(), before)
        self.assertEqual(p.track.selected, 1)

    def test_card_follows_click(self) -> None:
        p = page()
        p.track.cueClicked.emit(5)
        _app.processEvents()
        self.assertEqual(p.card._idx, 5)


if __name__ == "__main__":
    unittest.main()
