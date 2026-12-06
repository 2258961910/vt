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

    def test_playhead_outside_viewport_is_not_pulled_back(self) -> None:
        """播放中把视口滚到别处：播放头在视口外就不该被拽回来。"""
        p = page()
        p.follow_playhead(True)
        bar = p.scroll.horizontalScrollBar()
        before = bar.value()
        p.set_position(55.0, follow=True)     # 视口在 20~37 秒处
        _app.processEvents()
        self.assertEqual(bar.value(), before)

    def test_show_playhead_scrolls_only_when_offscreen(self) -> None:
        p = page()
        bar = p.scroll.horizontalScrollBar()
        p.set_position(55.0, follow=False)
        _app.processEvents()
        p.show_playhead()                     # 开始播放：看不见才滚过去
        _app.processEvents()
        view = p.scroll.viewport().width()
        x = p.track.x_of(55.0)
        self.assertLessEqual(bar.value(), x)
        self.assertGreaterEqual(bar.value() + view, x)

        kept = bar.value()
        p.set_position(p.track.sec_at(bar.value() + 100), follow=False)
        p.show_playhead()                     # 已经看得见：别动
        _app.processEvents()
        self.assertEqual(bar.value(), kept)

    def test_edge_follow_still_pushes(self) -> None:
        """播放头正常推进到右边缘时还是要跟着滚，否则会自己滑出屏幕。"""
        p = page()
        p.follow_playhead(True)
        bar = p.scroll.horizontalScrollBar()
        bar.setValue(0)
        view = p.scroll.viewport().width()
        p.set_position(p.track.sec_at(view - 30))
        _app.processEvents()
        self.assertGreater(bar.value(), 0)

    def test_manual_pan_holds_off_follow_for_a_moment(self) -> None:
        """刚滚过滚轮/滚动条时，播放头别立刻把视口抢回去。"""
        p = page()
        p.follow_playhead(True)
        bar = p.scroll.horizontalScrollBar()
        bar.setValue(0)
        view = p.scroll.viewport().width()
        sec = p.track.sec_at(view - 30)
        p._pan(0)                              # 模拟用户滚了一下
        p.set_position(sec)
        _app.processEvents()
        self.assertEqual(bar.value(), 0)

        p._manual.invalidate()                 # 冷却结束：恢复贴边跟随
        p.set_position(sec)
        _app.processEvents()
        self.assertGreater(bar.value(), 0)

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
