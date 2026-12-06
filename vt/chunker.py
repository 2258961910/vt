"""VAD 结果 → 识别块规划（纯标准库，可单测）。

为什么不能"每个停顿就切一块"：whisper 在 1~2 秒的碎片上极易产生幻觉
（"Thank you."、"字幕由...提供"这类），而且失去上下文后指代、语气都断。
所以这里按「累积到目标时长再切」处理，只在长静音或超窗口时才强制断开。

输入输出都是秒，区间左闭右开语义不敏感（只用于切片位置）。
"""

from __future__ import annotations

from typing import Callable, Iterable, Sequence

Span = tuple[float, float]
Quiet = Callable[[float, float, float], float] | None


def merge_regions(spans: Iterable[Span], join_gap: float = 0.35) -> list[Span]:
    """合并靠得很近的语音区间（同一句话被词间停顿劈开的情况）。"""
    out: list[Span] = []
    for s, e in sorted((float(s), float(e)) for s, e in spans):
        if e <= s:
            continue
        if out and s - out[-1][1] <= join_gap:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _split_long(start: float, end: float, max_sec: float, quiet: Quiet) -> list[Span]:
    """超过单块上限时切开；有 quiet 回调就落在能量低谷。"""
    if end - start <= max_sec:
        return [(start, end)]

    out: list[Span] = []
    cur = start
    while end - cur > max_sec:
        target = cur + max_sec - 0.4
        cut = target
        if quiet is not None:
            try:
                cut = float(quiet(max(cur + 0.8, start), min(cur + max_sec, end), target))
            except Exception:
                cut = target
        if not (cut > cur + 0.5):
            cut = target
        cut = min(cut, cur + max_sec)
        out.append((cur, cut))
        cur = cut
    if end - cur > 0.15:
        out.append((cur, end))
    elif out:
        out[-1] = (out[-1][0], end)
    return out


def build_chunks(
    spans: Sequence[Span],
    max_sec: float = 25.0,
    target: float = 12.0,
    hard_gap: float = 1.8,
    min_sec: float = 0.6,
    quiet: Quiet = None,
) -> list[Span]:
    """把语音区间规划成识别块。

    规则（按优先级）：
    1. 间隙 >= hard_gap：一定切开（通常是换场景，语气与说话人都会变）
    2. 并入后会超过 max_sec：切开（不能碰 whisper 的 30 秒窗口）
    3. 已累积 >= target 且遇到 >= 0.25s 的停顿：切开
    4. 其余：继续累积，保住上下文
    """
    spans = [(max(0.0, float(s)), max(float(s), float(e))) for s, e in spans]
    spans = [(s, e) for s, e in spans if e - s >= min_sec]
    if not spans:
        return []

    chunks: list[Span] = []
    cur_s, cur_e = spans[0]
    for s, e in spans[1:]:
        gap = s - cur_e
        if gap >= hard_gap or max(cur_e, e) - cur_s > max_sec or (cur_e - cur_s >= target and gap >= 0.25):
            chunks.append((cur_s, cur_e))
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    chunks.append((cur_s, cur_e))

    drafted: list[Span] = []
    for s, e in chunks:
        drafted.extend(_split_long(s, e, max_sec, quiet))

    merged: list[Span] = []
    for s, e in drafted:
        if merged and e - s < min_sec and s - merged[-1][1] <= 0.6:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return [(round(s, 3), round(e, 3)) for s, e in merged]


def speech_stats(spans: Sequence[Span], duration: float) -> dict:
    """语音覆盖率，用来判断这片子是否 BGM 过重 / VAD 阈值是否合适。"""
    total = sum(e - s for s, e in spans)
    return {
        "duration": round(float(duration), 2),
        "regions": len(spans),
        "speech_sec": round(total, 2),
        "speech_ratio": round(total / duration, 3) if duration else 0.0,
    }
