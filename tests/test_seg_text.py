"""语音段里内嵌的原文：够宽才画字、待译段用深色字、超窄时干脆不画。

字画在色块上，只能落到像素上断言：整块渲染出来数字色像素。
统计时避开块四周的圆角，那里露出来的是窗口白底，会被误当成白字。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtGui import QColor, QImage                     # noqa: E402
from PyQt6.QtWidgets import QApplication                   # noqa: E402

from vt.cues import Cue                                    # noqa: E402
from vt.gui.timeline import TimelineWidget                 # noqa: E402

_app = QApplication.instance() or QApplication([])

WHITEISH = lambda c: c.red() > 225 and c.green() > 225 and c.blue() > 225   # noqa: E731
DARKISH = lambda c: c.red() < 90 and c.green() < 90 and c.blue() < 90       # noqa: E731


def render(text: str = "Good evening, and thank you for coming.",
           translation: str = "晚上好，感谢各位今晚前来。", pps: float = 90.0):
    """渲染一条 3.7 秒的字幕，返回 (图, 块矩形)。"""
    w = TimelineWidget()
    cue = Cue(1, 0.0, 3.7, text, translation)
    w.set_cues([cue], 3.7)
    w.set_pps(pps)
    # 选中并让播放头落在同一条：两者不同时 current 那条会盖一层白蒙版，颜色全糊了
    w.set_selected(1)
    w.set_position(1.0)
    img = QImage(w.width(), w.height(), QImage.Format.Format_ARGB32)
    img.fill(QColor("#ffffff"))
    w.render(img)
    return img, w._seg_rect(cue)


def body(rect):
    """块的内芯：切掉 3.5px 圆角那一圈，免得把背景白算成字。"""
    return rect.toRect().adjusted(6, 5, -6, -5)


def count(img: QImage, rect, pred) -> int:
    r = body(rect)
    if r.isEmpty():
        return 0
    return sum(1 for y in range(r.top(), r.bottom() + 1)
               for x in range(r.left(), r.right() + 1)
               if pred(img.pixelColor(x, y)))


class SegTextTest(unittest.TestCase):
    def test_wide_segment_draws_source_text(self) -> None:
        """放大到能放下字时，蓝块里该出现白字。"""
        img, rect = render(pps=90.0)         # 3.7s * 90 ≈ 330px
        self.assertGreater(count(img, rect, WHITEISH), 60)

    def test_pending_segment_uses_dark_ink(self) -> None:
        """还没译文 → 灰块，字必须是深色，白字在灰底上看不清。"""
        img, rect = render(translation="", pps=90.0)
        self.assertLess(count(img, rect, WHITEISH), 20)
        self.assertGreater(count(img, rect, DARKISH), 60)

    def test_narrow_segment_left_plain(self) -> None:
        """缩到全览时一句只有十几像素：只留纯色，别画出一堆省略号。"""
        img, rect = render(pps=2.0)          # 3.7s * 2 ≈ 7px，远低于画字阈值
        self.assertLess(rect.width(), 44)
        self.assertEqual(count(img, rect, WHITEISH), 0)

    def test_newlines_do_not_break_single_line(self) -> None:
        """SRT 里带换行的原文不能把块里的字顶成两行。"""
        img, rect = render(text="first line\nsecond line", pps=90.0)
        core = body(rect)
        rows = [y for y in range(core.top(), core.bottom() + 1)
                if any(WHITEISH(img.pixelColor(x, y))
                       for x in range(core.left(), core.right() + 1))]
        self.assertGreater(len(rows), 4)                      # 确实画了字
        # 单行居中 → 上下都留白；两行会从块顶铺到块底
        self.assertGreater(min(rows), core.top() + 1, rows)
        self.assertLess(max(rows), core.bottom() - 1, rows)


if __name__ == "__main__":
    unittest.main()
