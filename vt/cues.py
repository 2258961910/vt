"""字幕数据结构与 SRT 读写。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)
INDEX_RE = re.compile(r"^\s*(\d+)\s*$")
SOUND_RE = re.compile(r"^[\[\(（【][^\]\)）】]{0,40}[\]\)）】]$")


@dataclass
class Cue:
    idx: int
    start: float
    end: float
    text: str
    translation: str = ""
    flags: list[str] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def add_flag(self, flag: str) -> None:
        if flag not in self.flags:
            self.flags.append(flag)

    @property
    def is_sound(self) -> bool:
        return bool(SOUND_RE.match(self.text.strip()))


@dataclass
class Word:
    start: float
    end: float
    text: str


@dataclass
class RawSegment:
    """ASR 原始输出：可能很长（10~30 秒），需要二次断句才能当字幕。"""

    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)
    lang: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


def compute_cap(cue: Cue, cps: float, max_line_chars: int) -> int:
    """该条字幕译文建议的最大字数（按停留时长和阅读速度估算）。"""
    by_time = int(round(max(cue.duration, 0.6) * cps))
    return max(4, min(int(max_line_chars) * 2, by_time))


def fmt_ts(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_srt(raw: str) -> list[Cue]:
    text = raw.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = re.split(r"\n\s*\n", text.strip())
    cues: list[Cue] = []
    for block in blocks:
        lines = [ln for ln in block.split("\n")]
        if not lines:
            continue
        time_pos = -1
        match = None
        for i, line in enumerate(lines):
            m = TIME_RE.search(line)
            if m:
                time_pos, match = i, m
                break
        if not match or time_pos < 0:
            continue

        idx = None
        if time_pos > 0:
            m = INDEX_RE.match(lines[time_pos - 1])
            if m:
                idx = int(m.group(1))
        if idx is None:
            idx = len(cues) + 1

        h1, m1, s1, f1, h2, m2, s2, f2 = match.groups()
        start = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(f1.ljust(3, "0")[:3]) / 1000
        end = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(f2.ljust(3, "0")[:3]) / 1000

        body = " ".join(ln.strip() for ln in lines[time_pos + 1:] if ln.strip())
        if not body:
            continue
        cues.append(Cue(idx=idx, start=start, end=end, text=normalize_space(body)))
    return cues


def normalize_space(s: str) -> str:
    return re.sub(r"[ \t\u3000]+", " ", s).strip()


def wrap_text(s: str, width: int) -> str:
    """对译文做软换行：CJK 按字符数，拉丁按词边界。"""
    if width <= 0 or len(s) <= width:
        return s
    if re.search(r"[\u4e00-\u9fff]", s):
        mid = (len(s) + 1) // 2
        # 尽量在两行中找一个标点或空格断开
        for offset in range(0, min(8, mid)):
            for pos in (mid - offset, mid + offset):
                if 0 < pos < len(s):
                    return s[:pos].rstrip() + "\n" + s[pos:].lstrip()
        return s[:mid] + "\n" + s[mid:]
    words = s.split(" ")
    lines: list[str] = []
    cur = ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return "\n".join(lines[:3])


def render_srt(
    cues: list[Cue],
    include_original: bool = True,
    order: str = "orig_first",
    wrap: int = 0,
    use_translation_only: bool = False,
    original_only: bool = False,
) -> str:
    out: list[str] = []
    for i, cue in enumerate(cues, 1):
        out.append(str(i))
        out.append(f"{fmt_ts(cue.start)} --> {fmt_ts(cue.end)}")
        trans = cue.translation.strip()
        orig = cue.text
        if original_only:
            # source.srt 用：只写原文，别把已经译好的中文也塞进去
            out.append(wrap_text(orig, wrap))
        elif not trans or cue.is_sound:
            out.append(wrap_text(orig if not trans else trans, wrap))
        elif use_translation_only or not include_original:
            out.append(wrap_text(trans, wrap))
        elif order == "trans_first":
            out.append(wrap_text(trans, wrap))
            out.append(orig)
        else:
            out.append(orig)
            out.append(wrap_text(trans, wrap))
        out.append("")
    return "\n".join(out)
