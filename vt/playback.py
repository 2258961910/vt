"""单句试听的播放窗口：点一行字幕，只把这一句播完就停。

核对译文时最怕"点一下就一直播下去"，得再回头找播放键。所以点行等于
给播放器画一个窗口 [start, end]，越过终点就自动暂停。

单独成模块是为了能脱离 Qt 测：喂进播放器上报的位置，它只回答"该不该停"。
"""

from __future__ import annotations


class SegmentWindow:
    """一句字幕的播放窗口。

    播放器上报的位置并不总是可信：seek 还没生效时会先报上一段的位置，
    可能比终点还晚。所以先等位置落进窗口（arm），再守终点。
    """

    TAIL_MS = 120        # 句尾多留一点，最后一个音节不至于被切掉
    MIN_MS = 300         # 极短的句子至少给 0.3s，否则点一下只听见"咔"
    LEAD_MS = 60         # 起点前留一点，别吞掉开头的辅音
    SLACK_MS = 200       # 判定"位置已进窗口"的容差

    def __init__(self) -> None:
        self.start_ms: int | None = None
        self.end_ms: int | None = None
        self._armed = False

    @property
    def active(self) -> bool:
        return self.end_ms is not None

    def arm(self, start_sec: float, end_sec: float) -> tuple[int, int]:
        """画好窗口，返回 (起点 ms, 终点 ms) 供播放器 seek。"""
        start_ms = max(0, int(round(float(start_sec) * 1000)) - self.LEAD_MS)
        end_ms = int(round(float(end_sec) * 1000)) + self.TAIL_MS
        end_ms = max(end_ms, start_ms + self.MIN_MS)
        self.start_ms, self.end_ms = start_ms, end_ms
        self._armed = False
        return start_ms, end_ms

    def disarm(self) -> None:
        self.start_ms = self.end_ms = None
        self._armed = False

    def feed(self, ms: int) -> bool:
        """喂当前位置，True 表示这一句播完了，该暂停。"""
        if self.end_ms is None:
            return False
        if self._armed:
            return ms >= self.end_ms
        # 还没进窗口：seek 可能尚未生效，播放器仍在报旧位置
        if ms < self.start_ms - self.SLACK_MS or ms > self.end_ms:
            return False
        self._armed = True
        return False        # 刚进窗口的这一帧不判，避免一进来就停

    def __repr__(self) -> str:      # pragma: no cover - 调试用
        return (f"SegmentWindow({self.start_ms}, {self.end_ms}, "
                f"armed={self._armed})")
