"""局部重新识别：只重听一句，而不是为了改几个字把整片再跑一遍。

做法很直白：裁出这一句（前后各留一点余量）的音频，单独喂给 faster-whisper，
再把结果的时间轴平移回原位。裁剪走 ffmpeg，所以这个模块既不依赖 Qt、
也不依赖具体的识别器实现，便于单测。
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .cues import Cue, RawSegment, Word, normalize_space

PAD = 0.12          # 两侧各留一点，避免把句首/句尾的辅音削掉
MIN_SPAN = 0.35     # 太短的句子也给够音频，否则模型容易听成一片杂音
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")


def span_for(cue: Cue, next_start: float | None = None, pad: float = PAD
             ) -> tuple[float, float]:
    """这一句要裁哪一段音频。止点别越过下一句的开头，省得听进别人的话。"""
    start = max(0.0, cue.start - pad)
    end = cue.end + pad
    if next_start is not None and next_start > cue.end:
        end = min(end, next_start - 0.01)
    if end - start < MIN_SPAN:
        start = max(0.0, end - MIN_SPAN)
        end = max(end, start + MIN_SPAN)
    return round(start, 3), round(end, 3)


def cut(src: Path, start: float, end: float, dst: Path, ffmpeg: str = "") -> Path:
    """裁一段 16k 单声道 wav。重编码而不是 -c copy：wav 里 copy 切不准帧边界。"""
    from .media import find_bin

    exe = find_bin("ffmpeg", ffmpeg)
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        exe, "-nostdin", "-y", "-loglevel", "error",
        "-ss", f"{start:.3f}", "-t", f"{max(0.05, end - start):.3f}",
        "-i", str(src), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        str(dst),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not dst.exists():
        raise RuntimeError(f"裁剪音频失败: {(proc.stderr or '').strip()[-300:]}")
    return dst


def shift(segments: list[RawSegment], offset: float) -> list[RawSegment]:
    """片段里的时间是相对裁剪起点的，平移回整片的绝对时间。"""
    out: list[RawSegment] = []
    for seg in segments:
        out.append(RawSegment(
            start=seg.start + offset,
            end=seg.end + offset,
            text=seg.text,
            words=[Word(w.start + offset, w.end + offset, w.text) for w in seg.words],
            lang=seg.lang,
        ))
    return out


def merge_text(segments: list[RawSegment]) -> str:
    """短片段可能被切成两三段，拼回一句。中日韩不加空格，拉丁文加。"""
    parts = [normalize_space(s.text.strip()) for s in segments if s.text.strip()]
    if not parts:
        return ""
    joiner = "" if all(_CJK.search(p) for p in parts) else " "
    return joiner.join(parts)


def local_cue(cue: Cue, segments: list[RawSegment],
              clip_start: float, clip_end: float,
              next_start: float | None = None) -> Cue | None:
    """把识别结果变成新的一条：文本用新的，时间收在裁剪窗口里。

    时间轴仍以原句为中心 —— 用户改的是"这句听错了"，不是想挪时间。
    只有模型压根没给时间（或给到窗口外）时才退回原来的起止。
    """
    text = merge_text(segments)
    if not text:
        return None
    starts = [s.start for s in segments if s.text.strip()]
    ends = [s.end for s in segments if s.text.strip()]
    start = max(clip_start, min(starts)) if starts else cue.start
    end = min(clip_end, max(ends)) if ends else cue.end
    if next_start is not None:
        end = min(end, next_start - 0.01)
    if end - start < 0.2:                 # 模型给了个零长度的时间，保持原样
        start, end = cue.start, cue.end
    # 只回收到一半以内：多半是模型漏听了后半句，它给的止点不可信，
    # 这时候宁可保留原来的时间轴，字幕别突然一闪而过。
    if cue.end - cue.start > 0.2 and (end - start) < 0.5 * (cue.end - cue.start):
        start, end = cue.start, cue.end
    return Cue(idx=cue.idx, start=round(start, 3), end=round(end, 3), text=text)


def redo_cue(cfg, audio: Path, cue: Cue, next_start: float | None, asr,
             language: str, workdir: Path, log=None) -> Cue:
    """裁音频 → 单独识别 → 平移时间轴 → 得到这一句的新版本。"""
    log = log or (lambda _m: None)
    clip_start, clip_end = span_for(cue, next_start)
    workdir.mkdir(parents=True, exist_ok=True)
    clip = workdir / f"redo-{cue.idx}.wav"
    cut(audio, clip_start, clip_end, clip, ffmpeg=cfg.media.ffmpeg)
    log(f"重识第 {cue.idx} 条：裁 {clip_start:.2f}~{clip_end:.2f}s "
        f"({clip_end - clip_start:.2f}s) → 单独识别")
    result = asr.transcribe(clip, language or "auto", workdir / f"redo-{cue.idx}.json",
                            log_path=workdir / f"redo-{cue.idx}.log")
    new = local_cue(cue, shift(result.segments, clip_start), clip_start, clip_end,
                    next_start)
    if new is None:
        raise ValueError("这一段没听出文字")
    log(f"  → {new.text[:60]}")
    return new
