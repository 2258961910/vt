"""单句试听窗口：点一行字幕只播这一句，播完就停。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vt.playback import SegmentWindow   # noqa: E402


def test_window_has_tail_and_lead() -> None:
    seg = SegmentWindow()
    start_ms, end_ms = seg.arm(10.0, 12.0)
    assert start_ms == 10_000 - SegmentWindow.LEAD_MS
    assert end_ms == 12_000 + SegmentWindow.TAIL_MS
    assert seg.active


def test_stop_at_end() -> None:
    """正常走一遍：起点前不停，进窗口后停在句尾（含尾巴）。"""
    seg = SegmentWindow()
    _, end_ms = seg.arm(2.0, 3.0)
    assert seg.feed(1_500) is False        # 还没到起点
    assert seg.feed(2_000) is False        # 刚进窗口，先武装
    assert seg.feed(2_600) is False        # 句中
    assert seg.feed(end_ms - 40) is False  # 差一点
    assert seg.feed(end_ms + 30) is True   # 越过终点
    seg.disarm()
    assert seg.feed(9_999) is False


def test_stale_position_ignored() -> None:
    """seek 还没生效时播放器会报旧位置（在句尾之后），不能当成播完。"""
    seg = SegmentWindow()
    seg.arm(0.0, 1.0)
    assert seg.feed(8_000) is False        # 旧位置，等 seek
    assert seg.feed(60_000) is False
    assert seg.feed(500) is False          # 位置回到窗口内，武装
    assert seg.feed(1_200) is True         # 现在才真的播完


def test_short_sentence_min_length() -> None:
    """0.1 秒的句子也至少给 0.3 秒，不然点一下只听见一声"咔"。"""
    seg = SegmentWindow()
    start_ms, end_ms = seg.arm(5.0, 5.1)
    assert end_ms - start_ms >= SegmentWindow.MIN_MS


def test_arm_resets_previous_window() -> None:
    """连点别的行：旧窗口作废，按新句子重新等位置。"""
    seg = SegmentWindow()
    seg.arm(0.0, 1.0)
    seg.feed(500)                          # 已武装
    _, end_ms = seg.arm(30.0, 31.0)
    assert seg.feed(1_200) is False        # 旧位置不该触发暂停
    assert seg.feed(30_200) is False
    assert seg.feed(31_200) is True


def test_disarm_is_idempotent() -> None:
    seg = SegmentWindow()
    seg.disarm()
    assert seg.feed(42) is False
    seg.arm(1.0, 2.0)
    seg.disarm()
    assert seg.feed(2_500) is False


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("全部通过")
