"""边识别边断句：把逐块到货的原始段落，增量地变成"已定稿"的字幕条。

ASR 是分块跑的，一块识别完其实就能断句、就能翻。但 `build_cues` 末尾有
"短句合并"和"去重"，最后几条随时可能跟下一块的首条并起来，所以这里
留 HOLD 条先不认，等下一块到货再定 —— 已定稿的部分就可以立刻送去翻译。

这样做的收益是墙钟时间：识别（GPU）和翻译（网络）本来就是两条腿，
以前是串行，现在能重叠。24 分钟一集实测识别 60s、翻译 55s。
"""

from __future__ import annotations

from .config import SubtitleConfig
from .cues import Cue, RawSegment
from .segment import build_cues

HOLD = 2          # 末尾留几条不认：够覆盖一次"短句合并"的影响

__all__ = ["CueStream", "HOLD"]


class CueStream:
    """把 ASR 的分块结果喂进来，拿回可以立刻翻译/显示的新句子。"""

    def __init__(self, cfg: SubtitleConfig | None = None, hold: int = HOLD):
        self.cfg = cfg or SubtitleConfig()
        self.hold = max(0, int(hold))
        self.segments: list[RawSegment] = []
        self.cues: list[Cue] = []
        self.committed = 0            # 已定稿条数（== self.cues[:committed]）

    def feed(self, segments: list[RawSegment] | None = None) -> list[Cue]:
        """追加刚识别出的段落，返回本次新定稿的句子（可能为空）。"""
        if segments:
            self.segments.extend(segments)
        if not self.segments:
            return []
        cues = build_cues(self.segments, self.cfg)
        self._carry(cues)             # 重建会生成新对象，已译的译文要搬回来
        stable = max(0, len(cues) - self.hold)
        new = cues[self.committed:stable] if stable > self.committed else []
        self.committed = max(self.committed, stable)
        self.cues = cues
        return new

    def finish(self) -> list[Cue]:
        """识别结束：把留着的尾巴也定下来，返回完整字幕。"""
        if not self.segments:
            return []
        cues = build_cues(self.segments, self.cfg)
        self._carry(cues)
        self.cues = cues
        self.committed = len(cues)
        return cues

    def _carry(self, cues: list[Cue]) -> None:
        """新的 cues 里，和旧的完全对得上的那几条，把译文/标记继承过来。"""
        if not self.cues:
            return
        old = {(round(c.start, 3), round(c.end, 3), c.text): c for c in self.cues}
        for cue in cues:
            prev = old.get((round(cue.start, 3), round(cue.end, 3), cue.text))
            if prev is not None:
                cue.translation = prev.translation
                cue.flags = list(prev.flags)
