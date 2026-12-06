"""时间轴的快捷操作：← → 切句、空格播放、Enter 试听、右键菜单。

焦点在轴上才生效（浮层输入框里按 ←/→ 是挪光标，不该切句），所以这里都直接
把键投给轴控件本身。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QPoint, Qt                        # noqa: E402
from PyQt6.QtGui import QContextMenuEvent                  # noqa: E402
from PyQt6.QtTest import QTest                             # noqa: E402
from PyQt6.QtWidgets import QApplication                   # noqa: E402

from vt.cues import Cue                                    # noqa: E402
from vt.gui.timeline import TimelinePage, TimelineWidget   # noqa: E402

_app = QApplication.instance() or QApplication([])

CUES = [Cue(i, (i - 1) * 4.0, (i - 1) * 4.0 + 3.2, f"en {i}", f"中{i}")
        for i in range(1, 6)]


def track(selected: int = 0) -> TimelineWidget:
    w = TimelineWidget()
    w.set_viewport_width(900)
    w.set_cues(CUES, 20.0)
    w.set_selected(selected)
    return w


class StepTest(unittest.TestCase):
    def test_step_forward_and_back(self) -> None:
        w = track(selected=2)
        self.assertEqual(w.step_idx(1), 3)
        self.assertEqual(w.step_idx(-1), 1)

    def test_step_stops_at_ends(self) -> None:
        """到头就停住，别绕回去 —— 连按会回到开头太容易让人迷路。"""
        w = track(selected=1)
        self.assertEqual(w.step_idx(-1), 1)
        w.set_selected(5)
        self.assertEqual(w.step_idx(1), 5)

    def test_step_without_selection_follows_playhead(self) -> None:
        w = track(selected=0)
        w.set_position(8.5)                     # 落在第 3 条（8.0~11.2）
        self.assertEqual(w.current, 3)
        self.assertEqual(w.step_idx(1), 4)


class KeysTest(unittest.TestCase):
    def test_left_right_emit_delta(self) -> None:
        w = track(selected=2)
        got: list[int] = []
        w.stepRequested.connect(got.append)
        QTest.keyClick(w, Qt.Key.Key_Right)
        QTest.keyClick(w, Qt.Key.Key_Left)
        QTest.keyClick(w, Qt.Key.Key_Left)
        self.assertEqual(got, [1, -1, -1])

    def test_space_asks_for_play_toggle(self) -> None:
        w = track()
        hits: list[int] = []
        w.playToggleRequested.connect(lambda: hits.append(1))
        QTest.keyClick(w, Qt.Key.Key_Space)
        self.assertEqual(hits, [1])

    def test_enter_plays_selected(self) -> None:
        w = track(selected=3)
        got: list[int] = []
        w.playCueRequested.connect(got.append)
        QTest.keyClick(w, Qt.Key.Key_Return)
        self.assertEqual(got, [3])

    def test_enter_without_selection_does_nothing(self) -> None:
        w = track(selected=0)
        got: list[int] = []
        w.playCueRequested.connect(got.append)
        QTest.keyClick(w, Qt.Key.Key_Return)
        self.assertEqual(got, [])


class MenuTest(unittest.TestCase):
    def _right_click(self, w: TimelineWidget, x: float) -> list:
        got: list = []
        w.cueMenuRequested.connect(lambda i, p: got.append((i, p)))
        ev = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(int(x), 12),
                               w.mapToGlobal(QPoint(int(x), 12)))
        QApplication.sendEvent(w, ev)
        return got

    def test_right_click_on_segment_reports_that_cue(self) -> None:
        w = track()
        x = w.x_of(5.0)                        # 第 2 条 4.0~7.2
        self.assertEqual([i for i, _ in self._right_click(w, x)], [2])

    def test_right_click_on_empty_area_reports_zero(self) -> None:
        w = track()
        x = w.x_of(19.7)                       # 最后一条 16.0~19.2 之后
        self.assertEqual([i for i, _ in self._right_click(w, x)], [0])


class PageStepTest(unittest.TestCase):
    def test_page_step_selects_and_notifies(self) -> None:
        page = TimelinePage()
        page.set_cues(CUES, 20.0)
        got: list[int] = []
        page.cueSelected.connect(got.append)
        page._on_step(1)
        self.assertEqual(page.track.selected, 2)
        self.assertEqual(got, [2])
        self.assertEqual(page.card.tag.text(), "#2")


if __name__ == "__main__":
    unittest.main()
