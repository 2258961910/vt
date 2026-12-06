"""播放中点了别的一条：卡片要钉住，不跟播放位置来回抢。

以前的 bug：点一下别的语音段，卡片先切过去，40ms 后播放位置回调又把卡片换回
正在播的那句，来回闪；用户点了等于白点，字幕永远显示播放中的那条。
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


def advance(p: TimelinePage, to: float, step: float = 0.1) -> None:
    """按播放的样子一点点推进位置（一次跨太大会被当成跳转）。"""
    cur = p.track.position
    while cur < to - 1e-9:
        cur = min(to, cur + step)
        p.set_position(cur)
        _app.processEvents()


class PinTest(unittest.TestCase):
    def test_click_while_playing_sticks(self) -> None:
        p = page()
        p.follow_playhead(True)
        advance(p, 1.0)
        self.assertEqual(p.card._idx, 1)

        p.track.cueClicked.emit(6)          # 播放中点第 6 句
        advance(p, 2.5)                     # 播放继续往前走
        self.assertEqual(p.card._idx, 6)    # 卡片钉住，不被抢回去
        self.assertEqual(p._pinned, 6)

    def test_catch_up_releases_pin(self) -> None:
        p = page()
        p.follow_playhead(True)
        advance(p, 1.0)
        p.track.cueClicked.emit(3)          # 钉在第 3 句（4.0–5.8s）
        advance(p, 5.0)                     # 播放真的走到这句了
        self.assertEqual(p._pinned, 0)
        self.assertEqual(p.card._idx, 3)
        advance(p, 7.0)                     # 再往后就正常跟随
        self.assertEqual(p.card._idx, 4)

    def test_follow_button_jumps_back(self) -> None:
        p = page()
        p.follow_playhead(True)
        advance(p, 1.0)
        p.track.cueClicked.emit(10)
        advance(p, 3.0)
        self.assertTrue(p.card.btn_follow.isVisibleTo(p.card))

        p.card.btn_follow.click()
        _app.processEvents()
        self.assertEqual(p._pinned, 0)
        self.assertEqual(p.card._idx, 2)    # 3.0s 落在第 2 句（2.0–3.8s）
        self.assertFalse(p.card.btn_follow.isVisibleTo(p.card))

    def test_pause_releases_pin(self) -> None:
        p = page()
        p.follow_playhead(True)
        advance(p, 1.0)
        p.track.cueClicked.emit(8)
        p.follow_playhead(False)            # 暂停
        self.assertEqual(p._pinned, 0)
        self.assertFalse(p.card._pinned)

    def test_seek_releases_pin(self) -> None:
        p = page()
        p.follow_playhead(True)
        advance(p, 1.0)
        p.track.cueClicked.emit(8)
        got = []
        p.seekRequested.connect(got.append)
        p.track.seekRequested.emit(40.0)    # 点空白处跳转
        self.assertEqual(got, [40.0])
        self.assertEqual(p._pinned, 0)

    def test_jump_in_position_releases_pin(self) -> None:
        """拖进度条那种大跳：位置一次跨过好几秒，也算跳转。"""
        p = page()
        p.follow_playhead(True)
        advance(p, 1.0)
        p.track.cueClicked.emit(9)
        p.set_position(30.0)
        self.assertEqual(p._pinned, 0)
        self.assertEqual(p.card._idx, 16)   # 30s → 第 16 句（30.0–31.8s）

    def test_paused_click_does_not_pin(self) -> None:
        p = page()
        p.track.cueClicked.emit(5)          # 没在播放
        self.assertEqual(p._pinned, 0)
        self.assertEqual(p.card._idx, 5)

    def test_pinned_viewport_stays(self) -> None:
        """钉住某条时视口别跟着播放头跑，不然刚点的那一段会被滚出屏幕。"""
        p = page()
        p.track.set_pps(60.0)
        p.follow_playhead(True)
        advance(p, 1.0)
        p.track.cueClicked.emit(20)         # 点的是前面还没播到的句子
        bar = p.scroll.horizontalScrollBar()
        before = bar.value()
        advance(p, 30.0)
        self.assertEqual(bar.value(), before)


if __name__ == "__main__":
    unittest.main()
