"""浮层的 ✕ 收起之后必须还能叫回来。

以前的 bug：跟随模式下点 ✕ 只把卡片 hide 掉并把 _muted 置真，之后不管点哪
一段、按 ←/→、点表格，set_cue 里那句 `setVisible(not _muted or editing)`
都把它按住 —— 等于收起来就再也回不来了。现在「用户点名」的路径会清掉
_muted，播放自动跟句则保持收起状态。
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


class CardMuteTest(unittest.TestCase):
    def test_close_hides_card(self) -> None:
        p = page()
        self.assertFalse(p.card.isHidden())
        p.card.btn_close.click()
        _app.processEvents()
        self.assertTrue(p.card.isHidden())
        self.assertTrue(p.card._muted)

    def test_click_cue_brings_it_back(self) -> None:
        p = page()
        p.card.btn_close.click()
        p.track.cueClicked.emit(5)
        _app.processEvents()
        self.assertFalse(p.card.isHidden())
        self.assertFalse(p.card._muted)
        self.assertEqual(p.card._idx, 5)

    def test_keyboard_step_brings_it_back(self) -> None:
        p = page()
        p.card.btn_close.click()
        p._on_step(1)
        _app.processEvents()
        self.assertFalse(p.card.isHidden())
        self.assertEqual(p.card._idx, 2)

    def test_playback_keeps_it_hidden(self) -> None:
        """收起来之后播放走到下一句，卡片不许自己冒出来。"""
        p = page()
        p.card.btn_close.click()
        p.set_position(5.0)          # 落在第 3 条里
        _app.processEvents()
        self.assertTrue(p.card.isHidden())
        self.assertEqual(p.card._idx, 3)   # 内容跟着换，但仍收着
        self.assertEqual(p.card._cue.idx, 3)

    def test_close_in_editing_keeps_card(self) -> None:
        """编辑态的 ✕/Esc 只是退出编辑，不是收起。"""
        p = page()
        p.show_cue(4, editing=True)
        _app.processEvents()
        p.card.btn_close.click()
        _app.processEvents()
        self.assertFalse(p.card._muted)
        self.assertFalse(p.card.isHidden())
        self.assertFalse(p.card.editing)


if __name__ == "__main__":
    unittest.main()
