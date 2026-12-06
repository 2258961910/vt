"""块上的悬停提示：只在换块/改字时重弹，不能每帧 showText。

早先两套提示打架：控件自带 toolTip（快捷说明）和手写的 QToolTip（原文/译文）
轮流冒出来，鼠标一动就闪；而且每帧 showText 会让 Qt 反复隐藏重建提示。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QEvent, QPoint                       # noqa: E402
from PyQt6.QtWidgets import QApplication, QToolTip            # noqa: E402

from vt.cues import Cue                                       # noqa: E402
from vt.gui.timeline import TimelinePage, TimelineWidget       # noqa: E402

_app = QApplication.instance() or QApplication([])

CUES = [Cue(i, (i - 1) * 4.0, (i - 1) * 4.0 + 3.2, f"en {i}", f"中{i}")
        for i in range(1, 6)]


def widget() -> TimelineWidget:
    w = TimelineWidget()
    w.set_viewport_width(900)
    w.set_cues(CUES, 20.0)
    return w


class TooltipTest(unittest.TestCase):
    def test_track_has_no_builtin_tooltip(self) -> None:
        """轴上不能再挂控件自带 tooltip，否则会和原文提示抢着显示。"""
        self.assertEqual(widget().toolTip(), "")

    def test_quick_help_moved_to_caption(self) -> None:
        page = TimelinePage()
        self.assertIn("Enter", page.caption.toolTip())
        self.assertEqual(page.track.toolTip(), "")

    def test_same_cue_moving_does_not_reshow(self) -> None:
        w = widget()
        with mock.patch("vt.gui.timeline.QToolTip") as tip:
            w._show_cue_tip(1, QPoint(10, 10))
            w._show_cue_tip(1, QPoint(40, 10))
            w._show_cue_tip(1, QPoint(90, 10))
            self.assertEqual(tip.showText.call_count, 1)

    def test_switching_cue_reshows(self) -> None:
        w = widget()
        with mock.patch("vt.gui.timeline.QToolTip") as tip:
            w._show_cue_tip(1, QPoint(10, 10))
            w._show_cue_tip(2, QPoint(200, 10))
            self.assertEqual(tip.showText.call_count, 2)
            shown = tip.showText.call_args.args[1]
            self.assertIn("en 2", shown)

    def test_translation_arriving_updates_tip(self) -> None:
        """是同一条，但译文刚回来：文字变了要重弹一次。"""
        w = widget()
        w.cues[0].translation = ""
        with mock.patch("vt.gui.timeline.QToolTip") as tip:
            w._show_cue_tip(1, QPoint(10, 10))
            w.cues[0].translation = "后来的译文"
            w._show_cue_tip(1, QPoint(10, 10))
            self.assertEqual(tip.showText.call_count, 2)
            self.assertIn("后来的译文", tip.showText.call_args.args[1])

    def test_leaving_hides_and_clears(self) -> None:
        w = widget()
        with mock.patch("vt.gui.timeline.QToolTip") as tip:
            w._show_cue_tip(1, QPoint(10, 10))
            QApplication.sendEvent(w, QEvent(QEvent.Type.Leave))
            self.assertEqual(w._tip_idx, 0)
            self.assertEqual(tip.hideText.call_count, 1)

    def test_blank_area_clears_tip(self) -> None:
        w = widget()
        with mock.patch("vt.gui.timeline.QToolTip") as tip:
            w._show_cue_tip(1, QPoint(10, 10))
            w._hide_cue_tip()                     # 鼠标移到块之间/空白处
            self.assertEqual(w._tip_idx, 0)
            self.assertEqual(tip.hideText.call_count, 1)


if __name__ == "__main__":
    unittest.main()
