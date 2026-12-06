"""浮层编辑态的键盘操作：输入框里的 Esc / Ctrl+S / Ctrl+Enter。

QPlainTextEdit 会自己吃掉 Esc（键事件不冒到父控件），所以浮层用事件过滤器兜住；
这三条路径最容易在改动布局后悄悄失效，单独看着。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import Qt                           # noqa: E402
from PyQt6.QtTest import QTest                         # noqa: E402
from PyQt6.QtWidgets import QApplication               # noqa: E402

from vt.cues import Cue                                # noqa: E402
from vt.gui.overlay import CueOverlay                  # noqa: E402

_app = QApplication.instance() or QApplication([])


class OverlayKeysTest(unittest.TestCase):
    def make(self):
        ov = CueOverlay()
        ov.resize(600, 200)
        saved: list[tuple[int, str, str]] = []
        closed: list[int] = []
        ov.saved.connect(lambda i, a, b: saved.append((i, a, b)))
        ov.closed.connect(lambda: closed.append(1))
        ov.set_cue(Cue(1, 0.0, 1.5, "hello", "你好"), editing=True)
        return ov, saved, closed

    def test_ctrl_s_saves_but_stays_editing(self) -> None:
        ov, saved, closed = self.make()
        ov.ed_tr.setPlainText("改过的译文")
        ov.ed_tr.setFocus()
        QTest.keyClick(ov.ed_tr, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(saved, [(1, "hello", "改过的译文")])
        self.assertTrue(ov.editing)
        self.assertFalse(closed)

    def test_ctrl_enter_saves_but_stays_editing(self) -> None:
        ov, saved, closed = self.make()
        ov.ed_tr.setPlainText("回车保存")
        ov.ed_tr.setFocus()
        QTest.keyClick(ov.ed_tr, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual([s[2] for s in saved], ["回车保存"])
        self.assertTrue(ov.editing)
        self.assertFalse(closed)

    def test_escape_in_textbox_commits_and_closes(self) -> None:
        """焦点在输入框里时 Esc 也得能收起，否则用户只能去点 ✕。"""
        ov, saved, closed = self.make()
        ov.ed_src.setPlainText("hand edited")
        ov.ed_tr.setFocus()
        QTest.keyClick(ov.ed_tr, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        self.assertTrue(saved)
        self.assertEqual(saved[-1][1], "hand edited")
        self.assertFalse(ov.editing)
        self.assertTrue(closed)

    def test_escape_without_textbox_focus_still_closes(self) -> None:
        ov, saved, closed = self.make()
        QTest.keyClick(ov, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        self.assertFalse(ov.editing)
        self.assertTrue(closed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
