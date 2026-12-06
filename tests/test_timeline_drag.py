"""时间轴上的鼠标操作：拖色块改时间、拖边缘改起止、拖空白平移、滚轮缩放。

QTest.mouseMove 发出去的 move 事件不带按键状态，这里自己造事件，否则
widget 会把它当 hover 而不是拖动。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt         # noqa: E402
from PyQt6.QtGui import QMouseEvent, QWheelEvent             # noqa: E402
from PyQt6.QtWidgets import QApplication                     # noqa: E402

from vt.cues import Cue                                      # noqa: E402
from vt.gui.timeline import MIN_CUE, TimelineWidget          # noqa: E402

_app = QApplication.instance() or QApplication([])

LEFT = Qt.MouseButton.LeftButton
Y = 20                                    # 落在色块那一行


def track() -> TimelineWidget:
    w = TimelineWidget()
    w.set_viewport_width(900)
    w.set_cues([Cue(i, (i - 1) * 4.0, (i - 1) * 4.0 + 3.2, f"en {i}", f"中{i}")
                for i in range(1, 4)], 12.0)
    return w


def mouse(w: TimelineWidget, kind, x: float, *, buttons=LEFT, y: int = Y) -> None:
    pos = QPointF(x, y)
    ev = QMouseEvent(kind, pos, QPointF(w.mapToGlobal(QPoint(int(x), y))),
                     LEFT if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton,
                     buttons, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(w, ev)


def drag(w: TimelineWidget, from_x: float, to_x: float) -> list:
    """按下去挪到 to_x 再松手，返回 cueTimesChanged 收到的编号。"""
    got: list[int] = []
    w.cueTimesChanged.connect(got.append)
    mouse(w, QEvent.Type.MouseButtonPress, from_x)
    mouse(w, QEvent.Type.MouseMove, (from_x + to_x) / 2, buttons=LEFT)
    mouse(w, QEvent.Type.MouseMove, to_x, buttons=LEFT)
    mouse(w, QEvent.Type.MouseButtonRelease, to_x, buttons=Qt.MouseButton.NoButton)
    return got


class DragMoveTest(unittest.TestCase):
    def test_drag_body_shifts_whole_cue(self) -> None:
        w = track()
        cue = w.cues[1]                        # 4.0 ~ 7.2
        span = cue.end - cue.start
        got = drag(w, w.x_of(5.5), w.x_of(5.5) + 40)
        self.assertEqual(got, [2])
        self.assertAlmostEqual(cue.end - cue.start, span, places=2)   # 时长不变
        self.assertGreater(cue.start, 4.0)
        self.assertAlmostEqual(cue.start, 4.0 + 40 / w.pps, places=2)

    def test_drag_body_cannot_go_before_zero(self) -> None:
        w = track()
        cue = w.cues[0]                        # 0.0 ~ 3.2
        drag(w, w.x_of(1.5), w.x_of(1.5) - 400)
        self.assertGreaterEqual(cue.start, 0.0)
        self.assertAlmostEqual(cue.start, 0.0, places=3)

    def test_drag_right_edge_changes_only_end(self) -> None:
        w = track()
        cue = w.cues[1]
        start0 = cue.start
        r = w._seg_rect(cue)
        drag(w, r.right() - 2, r.right() + 30)
        self.assertAlmostEqual(cue.start, start0, places=3)
        self.assertGreater(cue.end, 7.2)

    def test_drag_left_edge_changes_only_start(self) -> None:
        w = track()
        cue = w.cues[1]
        end0 = cue.end
        r = w._seg_rect(cue)
        drag(w, r.left() + 2, r.left() + 40)
        self.assertAlmostEqual(cue.end, end0, places=3)
        self.assertGreater(cue.start, 4.0)

    def test_left_edge_cannot_cross_the_end(self) -> None:
        """把起点往右拖过终点时，至少留 MIN_CUE，别变成负时长。"""
        w = track()
        cue = w.cues[1]
        r = w._seg_rect(cue)
        drag(w, r.left() + 2, r.left() + 4000)
        self.assertLessEqual(cue.start, cue.end - MIN_CUE + 1e-6)


class ClickAndPanTest(unittest.TestCase):
    def test_click_without_moving_selects(self) -> None:
        w = track()
        got: list[int] = []
        w.cueClicked.connect(got.append)
        mouse(w, QEvent.Type.MouseButtonPress, w.x_of(5.5))
        mouse(w, QEvent.Type.MouseButtonRelease, w.x_of(5.5), buttons=Qt.MouseButton.NoButton)
        self.assertEqual(got, [2])

    def test_click_on_empty_seeks(self) -> None:
        w = track()
        got: list[float] = []
        w.seekRequested.connect(got.append)
        x = w.x_of(11.6)          # 最后一条 8.0~11.2 之后
        mouse(w, QEvent.Type.MouseButtonPress, x)
        mouse(w, QEvent.Type.MouseButtonRelease, x, buttons=Qt.MouseButton.NoButton)
        self.assertEqual(len(got), 1)
        self.assertAlmostEqual(got[0], 11.6, places=1)

    def test_drag_on_empty_pans_instead_of_seeking(self) -> None:
        w = track()
        pans: list[int] = []
        seeks: list[float] = []
        w.panRequested.connect(pans.append)
        w.seekRequested.connect(seeks.append)
        drag(w, w.x_of(11.6), w.x_of(11.6) - 60)
        self.assertTrue(pans)
        self.assertEqual(seeks, [])
        self.assertGreater(sum(pans), 0)       # 往左拖 → 往右滚


class WheelTest(unittest.TestCase):
    def _wheel(self, w: TimelineWidget, x: float, dy: int, mods) -> None:
        ev = QWheelEvent(QPointF(x, Y), QPointF(w.mapToGlobal(QPoint(int(x), Y))),
                         QPoint(0, 0), QPoint(0, dy), Qt.MouseButton.NoButton, mods,
                         Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(w, ev)

    def test_plain_wheel_pans(self) -> None:
        w = track()
        pans: list[int] = []
        w.panRequested.connect(pans.append)
        self._wheel(w, 400, 120, Qt.KeyboardModifier.NoModifier)
        self.assertEqual(pans, [-120])         # 往前滚 → 往右走

    def test_ctrl_wheel_zooms_anchored(self) -> None:
        w = track()
        zooms: list[tuple] = []
        w.zoomRequested.connect(lambda f, a: zooms.append((f, a)))
        x = w.x_of(6.0)
        self._wheel(w, x, 120, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(zooms), 1)
        factor, anchor = zooms[0]
        self.assertGreater(factor, 1.0)
        self.assertAlmostEqual(anchor, 6.0, places=1)   # 锚在光标下的那句


if __name__ == "__main__":
    unittest.main()
