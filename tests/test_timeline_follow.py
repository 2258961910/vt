"""缩放/刷新时的视口行为：翻译过程中刷数据不该把滚动条拽回开头。

识别与翻译过程中每 40ms 会刷一遍 cues 并顺手同步播放头，此时播放头还停在 0；
早先这条路径会触发"跟随播放头"，把用户正翻看的后半段一次次拉回 0 秒。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication                      # noqa: E402

from vt.cues import Cue                                       # noqa: E402
from vt.gui.timeline import TimelinePage                      # noqa: E402

_app = QApplication.instance() or QApplication([])

CUES = [Cue(i, (i - 1) * 2.0, (i - 1) * 2.0 + 1.8, f"en {i}", f"中{i}")
        for i in range(1, 31)]


def page() -> TimelinePage:
    """铺到 60 秒、放大到有滚动条，再把视口挪到中间。"""
    p = TimelinePage()
    p.resize(900, 420)
    p.show()
    p.set_cues(CUES, 60.0)
    p.track.set_pps(60.0)                    # 60fps 60s → 3600px，肯定要滚
    _app.processEvents()
    bar = p.scroll.horizontalScrollBar()
    bar.setValue(bar.maximum() // 2)
    _app.processEvents()
    return p


class RefreshKeepsViewportTest(unittest.TestCase):
    def test_refresh_does_not_jump_to_start(self) -> None:
        p = page()
        bar = p.scroll.horizontalScrollBar()
        before = bar.value()
        self.assertGreater(before, 0)

        # 翻译回来一批：多一条 cue + 播放头同步（还没播，位置 0）
        p.set_cues(CUES + [Cue(31, 60.0, 61.8, "en 31", "中31")], 61.8)
        p.set_position(0.0, follow=False)
        _app.processEvents()
        self.assertEqual(bar.value(), before)

    def test_zoom_on_refreshed_track_keeps_anchor(self) -> None:
        p = page()
        bar = p.scroll.horizontalScrollBar()
        p.set_cues(CUES + [Cue(31, 60.0, 61.8, "en 31", "中31")], 61.8)
        p.set_position(0.0, follow=False)

        anchor = p.track.sec_at(bar.value() + 300)
        p._zoom_at(1.25, anchor)
        _app.processEvents()
        # 锚点那一秒仍停在视口里的同一处
        self.assertAlmostEqual(p.track.x_of(anchor) - bar.value(), 300, delta=2)

    def test_position_with_follow_still_scrolls_when_playing(self) -> None:
        p = page()
        p.follow_playhead(True)               # 播放中
        bar = p.scroll.horizontalScrollBar()
        far = 55.0                            # 视口在后面看不到的远处
        p.set_position(far, follow=True)
        _app.processEvents()
        x = p.track.x_of(far)
        self.assertLessEqual(bar.value(), x)
        self.assertGreaterEqual(bar.value() + p.scroll.viewport().width(), x)

    def test_paused_position_does_not_scroll(self) -> None:
        p = page()                            # 默认暂停 → 不跟随
        bar = p.scroll.horizontalScrollBar()
        before = bar.value()
        p.set_position(0.0, follow=True)
        _app.processEvents()
        self.assertEqual(bar.value(), before)

    def test_follow_off_overrides_position(self) -> None:
        p = page()
        p.follow_playhead(True)
        p.follow_playhead(False)              # 来了又停
        bar = p.scroll.horizontalScrollBar()
        before = bar.value()
        p.set_position(58.0)
        _app.processEvents()
        self.assertEqual(bar.value(), before)


if __name__ == "__main__":
    unittest.main()
