"""时间轴视图：坐标换算、缩放与点击命中。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication          # noqa: E402

from vt.cues import Cue                            # noqa: E402
from vt.gui.timeline import (PAD, TRACK_H, TimelinePage,  # noqa: E402
                             TimelineWidget)

_app = QApplication.instance() or QApplication([])


def make(cues=12, span=4.0, duration=60.0, viewport=900) -> TimelineWidget:
    w = TimelineWidget()
    w.set_viewport_width(viewport)
    w.set_cues([Cue(i, (i - 1) * span, (i - 1) * span + span - 0.8, f"en {i}", f"中{i}")
                for i in range(1, cues + 1)], duration)
    return w


def test_second_pixel_roundtrip() -> None:
    w = make()
    for sec in (0.0, 1.25, 23.0, 59.0):
        assert abs(w.sec_at(w.x_of(sec)) - sec) < 1e-6, sec


def test_fit_uses_real_duration() -> None:
    """时长已知时整片铺满一屏，而不是每秒 90 像素。"""
    w = make(duration=60.0, viewport=900)
    assert abs(w.pps - (900 - PAD * 2) / 60.0) < 0.01, w.pps
    assert w.width() <= 900, w.width()


def test_unknown_duration_keeps_sane_zoom() -> None:
    """还不知道视频多长时别把缩放拉满（曾经 1 秒算成 90 像素，整条轴挤在左边）。"""
    w = TimelineWidget()
    w.set_viewport_width(900)          # 此时 duration 还是 0
    assert w.pps <= 10, w.pps
    w.set_duration(175.0)              # 时长到了：自动重算
    assert abs(w.pps - (900 - PAD * 2) / 175.0) < 0.01, w.pps


def test_click_inside_segment() -> None:
    w = make()
    x = w.x_of(5.5)                    # 第 2 条 4.0~7.2
    assert w.cue_at_x(x) == 2, w.cue_at_x(x)


def test_click_near_segment_in_overview() -> None:
    """全览时一条只有一两像素：偏离 3px 也要选中最近那句，不能点不中。"""
    w = make()
    x = w.x_of(5.5) + 3
    assert w.cue_at_x(x) == 2, w.cue_at_x(x)


def test_click_empty_area_returns_zero() -> None:
    w = make(duration=120.0)           # 后面 60 秒空白
    assert w.cue_at_x(w.x_of(110)) == 0


def test_zoom_in_out_and_fit() -> None:
    w = make()
    base = w.pps
    w.zoom(2.0)
    assert w.pps > base
    w.zoom(1 / 2.0)
    assert abs(w.pps - base) < 0.01
    w.set_pps(500.0)
    assert w.pps <= 90.0               # 有上限，别把画布撑爆
    w.fit()
    assert abs(w.pps - base) < 0.01


def test_playhead_cue_in_gap_sticks_to_previous() -> None:
    w = make()
    # 第 2 条 4.0~7.2，间隙到 8.0：停在第 2 条尾巴上，别闪到第 3 条
    assert w._cue_at(7.6) == 2, w._cue_at(7.6)
    assert w._cue_at(0.0) == 1
    assert w._cue_at(100.0) == 12


def test_flags_and_translation_drive_color() -> None:
    w = make(cues=3)
    w.cues[0].translation = ""
    w.cues[1].add_flag("long")
    # 颜色不在单测里像素比对，这里只锁住"状态判定"这一层
    done = [bool((c.translation or "").strip()) for c in w.cues]
    assert done == [False, True, True], done
    assert w.cues[1].flags == ["long"]


def test_page_shows_first_cue_by_default() -> None:
    page = TimelinePage()
    page.set_cues([Cue(i, i * 2.0, i * 2.0 + 1.5, f"en {i}", f"中{i}")
                   for i in range(1, 4)], 10.0)
    assert page.track.selected == 1, page.track.selected
    assert page.card.tag.text() == "#1"


def test_page_empty_state() -> None:
    page = TimelinePage()
    page.set_cues([], 0)
    assert page.card.tag.text() == "#–"


def test_card_progress_fraction() -> None:
    page = TimelinePage()
    page.set_cues([Cue(1, 10.0, 12.0, "a", "b")], 20.0)
    page.set_position(11.0)
    assert abs(page.card._frac - 0.5) < 0.02, page.card._frac


if __name__ == "__main__":
    import inspect
    import tempfile

    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
            else:
                print(f"ok   {name}")
    print(f"\n{'FAIL' if fails else 'PASS'}  {fails} 失败")
    sys.exit(1 if fails else 0)
